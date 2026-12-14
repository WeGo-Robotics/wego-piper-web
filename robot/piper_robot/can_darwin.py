"""macOS CAN — gs_usb 어댑터를 libusb 로 직접 연다 (feature/mac-host.md §4-2).

Linux 는 커널이 gs_usb 어댑터를 `canN` 네트워크 인터페이스로 올리고 SDK 가 socketcan 으로 연다. macOS 에는
socketcan·sysfs·`ip` 가 없다. python-can 의 `gs_usb` 백엔드가 USB 로 직접 말하고, piper_sdk 0.6.2 의 Darwin
분기가 그 버스 하나로 보내고 받는다. `can.py` 가 Darwin 에서 이 모듈의 함수로 갈아 끼운다 — 부르는 쪽은 그대로
`can0` 을 말한다.

- **이름**: `can0`·`can1` 을 그대로 쓴다. 팔 세그먼트(`piper.arm.can0`)·robotd 의 소유 판정·게이트웨이 설정이 전부
  그 이름이다. 이름 ↔ 어댑터 USB 시리얼 표를 `PIPER_CONFIG_DIR/can_names.json` 에 둔다 — Linux 의 udev 규칙 자리다.
  처음 보는 어댑터는 비어 있는 가장 작은 `canN` 을 받는다. USB 버스·주소·허브 포트는 꽂는 자리마다 바뀌어(실측
  위치 ID 02111000 → 02143000) 키로 못 쓴다.
- **버스는 한 프로세스가 독점한다**(USB claim). Linux 처럼 옆에서 raw 소켓으로 엿들을 수 없어서, SDK 가 연 버스의
  수신을 여기서 탭해 rx·tx 수와 ID 를 센다 — `sniff_can_ids`·`check_can_active`·`bus_stats` 가 그걸 읽는다.
  버스가 안 열려 있으면 잠깐 열어 듣고 닫는다.
- ⚠ **우리가 보낸 프레임의 메아리를 버린다.** gs_usb 장치는 보낸 프레임을 되돌려 주고 python-can 은 그걸
  `is_rx=False` 로 올린다. Linux 는 커널이 걸러 준다. 그대로 두면 우리가 보낸 0x15x 지령이 SDK 에 "지령 피드백" 으로
  들어가고 마스터/슬레이브 판정은 팔로워를 마스터로 읽는다. 메아리는 버스에 실제로 나갔다는 뜻이라 tx 로 센다.
- ⚠ **오류 프레임은 트래픽이 아니다.** 아무도 ACK 하지 않는 버스(팔 전원이 꺼짐)에 보내면 어댑터가 그 프레임을 끝없이
  다시 보내며 ACK 오류를 초당 수천 개 올린다(실측 2026-11-11). 그걸 수신으로 세면 꺼진 팔이 "응답하는 마스터" 가 된다.
  SDK 에도 안 넘기고, 대신 컨트롤러 상태(`can_state`)로 읽는다 — Linux 의 `ip … can state` 자리다.
- 오류 카운터는 없다 — 빈 값("모름")으로 답한다. 링크 UP/DOWN 도 없다: 어댑터가 꽂혀 있으면 UP 이다.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

NAMES_PATH = Path(os.environ.get("PIPER_CONFIG_DIR", "~/.piper")).expanduser() / "can_names.json"

_lock = threading.RLock()
_usb_ready = False
_sdk_ready = False
_warned: set[str] = set()
_serials: dict[tuple[int, int], str] = {}   # (USB 버스, 주소) → 시리얼. 주소는 다시 꽂으면 바뀌므로 꽂혀 있는 동안만 맞다
_bitrate: dict[str, int] = {}               # init_can_interface 가 정한 값 — SDK 가 버스를 열 때 쓴다
_buses: dict[str, object] = {}              # 이름 → 연 버스. 어댑터 하나는 한 번만 열린다
# 받은·보낸 프레임 수. 다시 열어도 이어 센다 — Linux 의 rx_packets 처럼 누적이다(절대값 비교는 원래 금물)
_rx: Counter = Counter()
_tx: Counter = Counter()
# 이름 → 듣는 동안 ID 를 세는 카운터들 (sniff). 튜플을 통째로 갈아 끼운다 — 수신 스레드가 도는 중에 바뀐다
_listeners: dict[str, tuple[Counter, ...]] = {}
# 이름 → (마지막 오류 프레임이 말한 컨트롤러 상태, 그때 monotonic) · 마지막 데이터 프레임을 받은 monotonic
_ctrl: dict[str, tuple[str, float]] = {}
_seen: dict[str, float] = {}
# 오류 프레임·데이터 프레임이 이만큼 안에 왔을 때만 상태를 말한다. 오래된 것은 "모름" 이다
STATE_FRESH_S = 1.0

# python-can 의 오류 프레임은 SocketCAN 규약이다 (linux/can/error.h)
_ERR_BUSOFF = 0x40                    # arbitration_id 의 플래그
_ERR_CRTL_WARNING = 0x04 | 0x08       # data[1] — RX·TX 경고
_ERR_CRTL_PASSIVE = 0x10 | 0x20       # data[1] — RX·TX 수동


def _can():
    """can.py — 공통 상수·판정. 맨 위에서 import 하면 순환이다(can.py 가 Darwin 에서 이 모듈을 import 한다)."""
    from piper_robot import can

    return can


def _warn_once(msg: str) -> None:
    if msg not in _warned:
        _warned.add(msg)
        logger.warning(msg)


def _usb():
    """libusb 를 쓸 준비를 한 번 하고 `GsUsb` 를 돌려준다."""
    global _usb_ready
    with _lock:
        if not _usb_ready:
            import functools

            import libusb_package
            import usb.core
            from usb.backend import libusb1

            # gs_usb 는 `libusb1.get_backend()` 를 인자 없이 부른다 — macOS 에는 시스템 libusb 가 없어
            # NoBackendError 다. libusb-package 휠에 든 것을 쓰게 한다
            libusb1.get_backend = functools.partial(libusb1.get_backend, find_library=libusb_package.find_library)
            # ⚠ `gs_usb.start()` 가 reset() 직후 `is_kernel_driver_active(0)` 을 묻는다. 리셋 뒤 약 0.5초 동안
            #   True 가 나오고, 그걸 맞으면 `detach_kernel_driver` 가 root 를 요구해 `Access denied` 로 터진다
            #   (실측 2026-11-04). macOS 에는 이 어댑터에 붙는 커널 드라이버가 없다
            usb.core.Device.is_kernel_driver_active = lambda self, interface: False
            from gs_usb.gs_usb import GsUsb

            _start_without_reset(GsUsb)
            _usb_ready = True
    from gs_usb.gs_usb import GsUsb

    return GsUsb


def _start_without_reset(GsUsb) -> None:
    """`GsUsb.start()` 가 맨 먼저 하는 USB 리셋을 뺀다 — 모드·플래그를 거르는 나머지는 라이브러리 그대로.

    ⚠ **macOS 에서 한 번 시작했던 어댑터를 리셋하면 수신이 굳는다(실측 2026-11-11).** gs_usb 0.3.1 은 열 때마다
      리셋한다("다시 시작을 지원하려고"). 굳은 어댑터는 USB 에 보이고 시리얼도 읽히는데 프레임이 영영 안 오고,
      정지·재시작·`clear_halt` 로도 안 풀려 뽑았다 꽂아야 풀린다. 그래서 팔을 끊었다 다시 연결하거나 robotd 가
      다시 뜨면 팔이 조용해졌다 — 팔은 멀쩡했다(새로 꽂은 어댑터가 리슨 온리로 바로 받았다). 리셋 없이는 새 어댑터·
      같은 핸들로 정지 후 재시작·핸들을 닫고 다시 열기가 다 된다. Linux 커널 드라이버도 열 때 리셋하지 않는다.
    """
    start = GsUsb.start

    def _start(self, *args, **kwargs):
        dev = self.gs_usb
        dev.reset = lambda: None          # 이 호출 동안 이 장치에서만 — 다른 곳의 reset 은 그대로다
        try:
            return start(self, *args, **kwargs)
        finally:
            del dev.reset

    GsUsb.start = _start


def _patch_sdk() -> None:
    """piper_sdk 가 버스를 열 때 여기서 연다 — 0.6.2 의 `C_STD_CAN._create_bus` 훅. 한 번만."""
    global _sdk_ready
    with _lock:
        if _sdk_ready:
            return
        from piper_sdk.hardware_port import C_STD_CAN

        if not hasattr(C_STD_CAN, "_create_bus"):
            raise RuntimeError("piper_sdk 0.6.2 이상이 필요합니다 (Darwin 분기·_create_bus 훅)")
        # SDK 는 늘 자기 기본값(1Mbit/s)을 들고 온다 — robotd 가 `init_can_interface` 로 정한 값이 먼저다
        C_STD_CAN._create_bus = lambda sdk: open_bus(
            sdk.channel_name, _bitrate.get(sdk.channel_name) or sdk.expected_bitrate)
        _sdk_ready = True


def _serial(dev) -> str | None:
    """어댑터 시리얼. 못 읽으면 None — 캐시하지 않고 다음에 다시 묻는다."""
    key = (dev.bus, dev.address)
    if key in _serials:
        return _serials[key]
    try:
        s = dev.serial_number or None
    except Exception:
        s = None
    if s:
        _serials[key] = s
    return s


def _adapters() -> list[dict]:
    """꽂혀 있는 gs_usb 어댑터 — 시리얼·USB 버스·주소·허브 포트. 장치에 말을 걸지 않는다(시리얼은 처음 한 번)."""
    try:
        devs = _usb().scan()
    except Exception as exc:
        _warn_once(f"gs_usb 어댑터를 찾을 수 없습니다: {exc}")
        return []
    present = {(d.gs_usb.bus, d.gs_usb.address) for d in devs}
    for gone in [k for k in _serials if k not in present]:
        _serials.pop(gone)
    out = []
    for d in devs:
        dev = d.gs_usb
        port = tuple(dev.port_numbers or ())
        serial = _serial(dev)
        if serial is None:
            # ⚠ 시리얼을 못 읽는 어댑터는 **이름을 주지 않는다.** 자리로 이름을 지으면 표에 새 `canN` 이 영영 남고,
            #   원래 이름의 팔은 "어댑터 없음" 이 된다. 실측(2026-11-04·05): 제어 전송이 STALL 로 굳은 어댑터가
            #   이렇다 — USB 에는 보이는데 시리얼부터 못 읽고, 전원을 완전히 뺐다 꽂아야 풀렸다
            _warn_once(f"USB {'.'.join(str(n) for n in (dev.bus, *port))} 의 CAN 어댑터가 응답하지 않습니다 "
                       "(시리얼을 못 읽음) — 어댑터를 뽑았다가 다시 꽂으세요")
            continue
        out.append({"serial": serial, "bus": dev.bus, "address": dev.address, "port": port})
    return out


def _load_names() -> dict[str, str]:
    try:
        d = json.loads(NAMES_PATH.read_text())
    except FileNotFoundError:
        return {}
    except Exception as exc:
        _warn_once(f"{NAMES_PATH} 를 못 읽습니다({exc}) — 어댑터 이름을 새로 붙입니다")
        return {}
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}


def _save_names(names: dict[str, str]) -> None:
    NAMES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = NAMES_PATH.with_name(NAMES_PATH.name + ".tmp")
    tmp.write_text(json.dumps(names, indent=2, sort_keys=True))
    os.replace(tmp, NAMES_PATH)


def _named() -> dict[str, dict]:
    """이름 → 꽂혀 있는 어댑터. 처음 보는 어댑터는 비어 있는 가장 작은 `canN` 을 받아 표에 남는다."""
    with _lock:
        names = _load_names()
        present = _adapters()
        new = [a for a in sorted(present, key=lambda a: a["serial"]) if a["serial"] not in names]
        for a in new:
            taken = set(names.values())
            n = 0
            while f"can{n}" in taken:
                n += 1
            names[a["serial"]] = f"can{n}"
            logger.info("새 CAN 어댑터 %s → %s", a["serial"], names[a["serial"]])
        if new:
            _save_names(names)
        return {names[a["serial"]]: a for a in present}


def _bus_info(a: dict) -> str:
    return "usb-" + ".".join(str(n) for n in (a["bus"], *a["port"]))


def open_bus(name: str, bitrate: int | None = None):
    """이름의 어댑터를 연다 — 탭이 달린 python-can 버스. 이미 열려 있으면 닫고 다시 연다.

    ⚠ 실패는 `CanError` 로 던지지 않는다. SDK 의 `Init()` 은 `CanError` 를 삼키고 버스 없이 이어 가서, 연결은 성공으로
      보이고 프레임은 영영 안 온다. 다른 예외면 `CreateCanBus` 가 `ConnectionError` 로 올려 `Arm.connect` 가 실패를 말한다."""
    import can

    with _lock:
        a = _named().get(name)
        if a is None:
            raise RuntimeError(f"{name} 어댑터가 없습니다 — USB-CAN 어댑터 연결을 보세요")
        old = _buses.pop(name, None)
        if old is not None:
            # 이름 하나에 버스 하나 — 남은 핸들은 먼저 닫는다. SDK 가 끊지 않고 버스를 다시 만들 때 남는다
            old.shutdown()
        _usb()
        try:
            bus = can.Bus(interface="gs_usb", channel=name, bus=a["bus"], address=a["address"],
                          bitrate=bitrate or _bitrate.get(name) or _can().DEFAULT_BITRATE)
        except can.CanError as exc:
            raise RuntimeError(f"{name} 를 열지 못했습니다: {exc}") from exc
        _tap(name, bus)
        _buses[name] = bus
        return bus


def _tap(name: str, bus) -> None:
    """버스의 수신에 끼어 수를 세고 메아리를 버린다. 닫을 때 USB 핸들을 놓는다.

    ⚠ **닫기와 읽기를 줄 세운다.** piper_sdk 0.6.2 의 `DisconnectPort()` 는 수신 스레드를 기다리지 않고 버스를 닫는다(join
      조건이 `hasattr(self, 'can_deal_th')` 라 이름이 안 맞아 늘 거짓이다). Linux 소켓은 닫히면 예외를 던지고 끝나지만, 여기서는
      도는 USB 읽기 밑에서 핸들을 놓게 되고, 닫은 뒤의 읽기는 pyusb 가 장치를 **몰래 다시 연다** — 꺼진 팔에서 끊고 내려가다
      segfault 했다(실측 2026-11-10·11). 팔이 켜져 있으면 프레임이 곧 와서 스레드가 바로 빠져나가 드러나지 않았다.
    """
    recv = bus._recv_internal
    io = threading.Lock()                 # 도는 읽기 하나 — 닫기가 이게 끝나기를 기다린다
    closed = threading.Event()

    def _recv_internal(timeout):
        # ⚠ 1ms 밑의 시간 제한은 python-can 이 0ms 로 반올림하고, pyusb·libusb 는 0 을 **무한**으로 읽는다. python-can 의
        #   `recv()` 는 여기서 버린 메아리 뒤에 남은 시간으로 다시 부르므로 그런 값이 실제로 온다 — 조용한 버스면 영영 안 돌아온다
        if timeout is not None:
            timeout = max(timeout, 0.001)
        with io:
            if closed.is_set():
                msg = None
            else:
                msg, filtered = recv(timeout)
        if closed.is_set() and msg is None:
            # 닫힌 버스 — python-can 의 recv() 가 남은 시간 동안 헛돌지 않게 조금 쉰다. SDK 스레드는 시간이 다 되면 빠져나간다
            time.sleep(min(timeout if timeout is not None else 0.01, 0.01))
            return None, False
        if msg is not None:
            if msg.is_error_frame:
                # 모듈 설명 — 트래픽도 SDK 의 입력도 아니다. 컨트롤러 상태만 남긴다
                _ctrl[name] = (_error_state(msg), time.monotonic())
                return None, False
            if not msg.is_rx:
                # 우리가 보낸 프레임의 메아리(모듈 설명). recv() 는 None 을 시간 초과로 읽고 SDK 는 다시 읽는다
                _tx[name] += 1
                return None, False
            _rx[name] += 1
            _seen[name] = time.monotonic()
            # ⚠ **받은 시각을 실제 시각으로 바꾼다.** gs_usb 는 어댑터의 µs 카운터를 주는데(실측: 켜진 지 1362초), 32비트라
            #   71.6분마다 0 으로 돈다. SDK 는 이걸 그대로 `time_stamp` 로 쓰고 robotd 는 리더의 지령·피드백 시각을 견주고
            #   (`Arm._CTRL_FRESHER_S`) 피드백 나이를 지금과 견준다(`feedback_age_s`). Linux 소켓이 주는 것과 같게 맞춘다
            msg.timestamp = time.time()
            for c in _listeners.get(name, ()):
                c[msg.arbitration_id] += 1
        return msg, filtered

    bus._recv_internal = _recv_internal
    shutdown = bus.shutdown

    def _shutdown():
        with _lock:
            if _buses.get(name) is bus:
                _buses.pop(name)
        with io:                          # 도는 읽기(SDK 는 최대 1초)가 끝난 뒤에 닫는다 — 함수 설명
            closed.set()
        try:
            shutdown()
        finally:
            import usb.util

            # python-can 은 닫아도 USB 핸들을 쥐고 있다. 그동안 다른 프로세스가 열면
            # `[Errno 19] No such device` 로 실패한다 — 장치가 빠진 것처럼 읽힌다(실측 2026-11-05)
            usb.util.dispose_resources(bus.gs_usb.gs_usb)

    bus.shutdown = _shutdown


def _error_state(msg) -> str:
    """오류 프레임 하나 → Linux `ip` 와 같은 이름의 컨트롤러 상태."""
    if msg.arbitration_id & _ERR_BUSOFF:
        return "BUS-OFF"
    crtl = msg.data[1] if len(msg.data) > 1 else 0
    if crtl & _ERR_CRTL_PASSIVE:
        return "ERROR-PASSIVE"
    if crtl & _ERR_CRTL_WARNING:
        return "ERROR-WARNING"
    return "ERROR-ACTIVE"


# ── can.py 와 같은 이름 — Darwin 에서 그쪽을 갈아 끼운다 ──

def scan_can_interfaces() -> list[dict]:
    return [{"iface": name, "bus_info": _bus_info(a), "state": "UP", "rx_packets": _rx[name]}
            for name, a in sorted(_named().items())]


def iface_exists(iface: str) -> bool:
    """어댑터가 꽂혀 있는가 — 뽑으면 USB 열거에서 바로 빠진다(Linux 의 `can0` 이 사라지는 것과 같은 신호)."""
    return iface in _named()


def adapter_serial(iface: str) -> str | None:
    a = _named().get(iface)
    return a["serial"] if a else None


def init_can_interface(iface: str, bitrate: int | None = None) -> tuple[bool, str]:
    """macOS 에는 올릴 링크가 없다 — 어댑터가 있는지 보고 비트레이트를 기억한다. 버스는 SDK 가 열 때 이 값으로 연다.

    ⚠ 이미 열린 버스의 비트레이트는 바뀌지 않는다. 팔을 다시 연결하면 그때 먹는다."""
    if iface not in _named():
        return False, f"{iface} 어댑터가 없습니다 — USB-CAN 어댑터 연결을 보세요"
    try:
        _patch_sdk()
    except Exception as exc:
        return False, f"piper_sdk 를 준비하지 못했습니다: {exc}"
    _bitrate[iface] = int(bitrate or _can().DEFAULT_BITRATE)
    return True, "OK"


def down_can_interface(iface: str) -> tuple[bool, str]:
    """macOS 에는 내릴 링크가 없다. 버스를 열고 닫는 것은 팔 연결이 한다 — SDK 가 쥔 버스를 여기서 닫으면 안 된다."""
    return True, "OK"


def can_state(iface: str) -> str | None:
    """열린 버스의 컨트롤러 상태 — 1초 안에 온 것으로만 말한다. 둘 다 없으면 모름(`None`, `can_unhealthy_reason` 은 안 막는다).

    gs_usb 에는 물어볼 길이 없고, 어댑터가 오류 프레임으로 알려 준다: 팔이 꺼진 버스에 보낸 프레임이 남아 있는 동안 ACK
    오류가 계속 오고(ERROR-PASSIVE), 팔이 돌아와 데이터가 오면 건강하다. ⚠ 보낸 것 없이 조용하기만 한 버스는 오류도
    데이터도 없어 모름이다 — 꺼진 팔에 첫 명령을 보내기 전까지는 Linux 처럼 미리 알 수 없다.
    """
    if iface not in _buses:
        return None
    now = time.monotonic()
    state, at = _ctrl.get(iface, (None, float("-inf")))
    seen = _seen.get(iface, float("-inf"))
    if now - at < STATE_FRESH_S and at >= seen:
        return state
    if now - seen < STATE_FRESH_S:
        return _can().CAN_HEALTHY
    return None


def error_counters(iface: str) -> dict[str, int]:
    return {}


def bus_stats(iface: str) -> dict:
    a = _named().get(iface)
    bus = _buses.get(iface)
    state = can_state(iface)
    return {
        "iface": iface,
        "state": state,
        "link": "UP" if a else None,
        "healthy": state == _can().CAN_HEALTHY,
        "bitrate": getattr(bus, "_bitrate", None),
        "counters": {},
        "errors_total": None,
        "rx_packets": _rx[iface] if a else None,
        "tx_packets": _tx[iface] if a else None,
        "rx_errors": None,
        "tx_errors": None,
        "rx_dropped": None,
        "tx_dropped": None,
    }


def sniff_can_ids(iface: str, duration: float = 1.2) -> dict:
    """버스가 열려 있으면(팔 연결 중) 그 수신을 듣고, 아니면 잠깐 열어 듣고 닫는다."""
    ids: Counter = Counter()
    try:
        with _lock:
            bus = _buses.get(iface)
            if bus is not None:
                _listeners[iface] = (*_listeners.get(iface, ()), ids)
        if bus is not None:
            try:
                time.sleep(duration)
            finally:
                with _lock:
                    _listeners[iface] = tuple(c for c in _listeners[iface] if c is not ids)
        else:
            bus = open_bus(iface)
            try:
                end = time.monotonic() + duration
                while (left := end - time.monotonic()) > 0:
                    msg = bus.recv(min(0.2, left))
                    if msg is not None:
                        ids[msg.arbitration_id] += 1
            finally:
                bus.shutdown()
    except Exception as exc:
        return _can().sniff_result(iface, {}, error=str(exc))
    return _can().sniff_result(iface, dict(ids))


def check_can_active(iface: str, interval: float = 0.3) -> bool:
    """이 버스에 프레임이 오고 있나."""
    return sniff_can_ids(iface, interval)["has_traffic"]


def rename_can_interface(old_name: str, new_name: str) -> tuple[bool, str]:
    """이름 표만 고친다. 연결된 팔의 이름은 못 바꾼다 — 열린 버스·팔 세그먼트가 옛 이름을 쥐고 있다."""
    with _lock:
        names = _load_names()
        serial = next((s for s, n in names.items() if n == old_name), None)
        if serial is None:
            return False, f"rename failed: {old_name} 어댑터가 없습니다"
        if new_name in names.values():
            return False, f"rename failed: {new_name} 은 이미 있습니다"
        if old_name in _buses:
            return False, f"rename failed: {old_name} 에 연결된 팔이 있습니다 — 먼저 연결을 끊으세요"
        names[serial] = new_name
        _save_names(names)
        _rx[new_name], _tx[new_name] = _rx.pop(old_name, 0), _tx.pop(old_name, 0)
    return True, "OK"
