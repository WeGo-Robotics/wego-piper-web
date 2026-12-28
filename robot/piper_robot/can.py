"""CAN 인터페이스·USB 복구 — robotd 의 하드웨어 바닥층.

게이트웨이(`backend/`)를 import 하지 않는다. `backend/app/services/robot_manager.py`
에서 그대로 옮겨왔다 (refactor/daemon-inventory.md #2).

## 왜 호스트 배포가 강제되는가

`recover_usb_controllers` 가 `/sys/bus/pci/drivers/xhci_hcd/{unbind,bind}` 에 쓴다.
컨테이너에서 이걸 하려면 사실상 호스트 권한을 다 줘야 하므로, robotd 는
컨테이너가 아니라 호스트 systemd 유닛으로 간다.

## USB 컨트롤러가 통째로 사라지는 일이 있다

xHCI 컨트롤러가 죽으면 CAN 어댑터와 카메라가 **함께** 사라진다. 개별 장치를
다시 열어봐야 소용없고, 컨트롤러를 리바인딩해야 돌아온다.
"""

import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_BITRATE = 1_000_000


def _is_root() -> bool:
    """이미 root면 sudo가 불필요하다 (컨테이너 실행 시 sudo 자체가 미설치)."""
    return os.geteuid() == 0


def _run_cmd(cmd: list[str], sudo: bool = False, timeout: float = 8,
             input_text: str | None = None) -> tuple[int, str, str]:
    """명령을 돌리고 `(returncode, stdout, stderr)`. **타임아웃 뒤에는 기다리지 않는다.**

    ⚠ `subprocess.run(timeout=)` 은 시간이 지나면 죽이고 **`wait()` 로 끝나기를 기다린다.**
    커널 안에서 멈춘 USB(`lsusb`·`tee unbind` 가 D 상태로 걸린다)에서는 SIGKILL 로도 안 끝나서,
    이 함수를 부른 **robotd 의 RPC 스레드가 영영 안 돌아온다** — 안전 데몬이 진단 버튼 하나로
    멈춘다. 그래서 죽이고 바로 돌아오며, 회수는 뒷전 스레드에 맡긴다.
    """
    import threading

    if sudo and not _is_root():
        cmd = ["sudo", "-n"] + cmd
    try:
        p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE if input_text is not None else None,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except Exception as exc:
        return -1, "", str(exc)
    try:
        out, err = p.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        threading.Thread(target=p.wait, daemon=True, name="reap-cmd").start()
        return -1, "", f"Command {cmd!r} timed out after {timeout:g} seconds"
    except Exception as exc:
        p.kill()
        threading.Thread(target=p.wait, daemon=True, name="reap-cmd").start()
        return -1, "", str(exc)
    return p.returncode, (out or "").strip(), (err or "").strip()


def slot_to_can_name(slot: str) -> str:
    role, num = slot.rsplit("_", 1)
    return f"can_{role}{num}"


# ── CAN 포트 스캔 ──

def iface_exists(iface: str) -> bool:
    """이 CAN 인터페이스가 아직 커널에 있는가.

    **USB-CAN 어댑터를 뽑으면 커널이 즉시 지운다** — 카메라의 `/dev/videoN` 과
    같은 결정적 신호다. 읽기 실패는 버스가 조용한 것일 수도 있어 그것만으로는
    "없어졌다"고 못 하지만, 이건 다르다.

    sysfs 조회라 사실상 공짜고 네트워크 네임스페이스 안에서만 뜻이 있다 —
    robotd 는 호스트에서 도므로 맞다 (게이트웨이 컨테이너는 브리지 네트워크라
    이걸 못 본다. 그래서 판정이 **데몬 쪽**에 있어야 한다).
    """
    return Path(f"/sys/class/net/{iface}").exists()


def _read_can_rx(iface: str) -> int:
    """sysfs에서 CAN RX 패킷 수 읽기 (non-blocking)."""
    try:
        return int(Path(f"/sys/class/net/{iface}/statistics/rx_packets").read_text().strip())
    except Exception:
        return 0


# 버스가 건강한 상태. 이거 말고는 프레임이 안 나가거나 곧 안 나간다.
CAN_HEALTHY = "ERROR-ACTIVE"


def can_state(iface: str) -> str | None:
    """버스 상태(`ERROR-ACTIVE` / `ERROR-PASSIVE` / `BUS-OFF`). 못 읽으면 None.

    ⚠ **이게 필요한 이유: SDK 가 전송 실패를 예외로 안 준다.** 팔 전원이 꺼져
    있어도 `JointCtrl`·`EndPoseCtrl` 은 조용히 돌아오고 로그에만
    `SEND_MESSAGE_FAILED` 가 남는다 — 화면에는 "성공"으로 보인다. 실기에서
    그렇게 5번을 성공으로 보고했다.

    아무도 ACK 하지 않으면 컨트롤러가 `ERROR-PASSIVE` 로 내려간다. 그게 "팔이
    안 듣고 있다"의 결정적 증거다 — `tx_errors` 는 그때도 0 이었다.

    sysfs 에는 없다(netlink 속성이라 `ip` 를 거쳐야 한다). 3~4ms 라 명령마다는
    괜찮지만 **프레임마다 부르면 안 된다.**
    """
    try:
        out = subprocess.run(["ip", "-details", "link", "show", iface],
                             capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return None
    m = re.search(r"can state (\S+)", out)
    return m.group(1) if m else None


#: `ip -details -statistics` 의 오류 카운터 이름 (그 줄의 순서 그대로).
ERROR_COUNTERS = ("restarts", "bus_errors", "arbitration_lost",
                  "error_warning", "error_passive", "bus_off")


def error_counters(iface: str) -> dict[str, int]:
    """CAN 오류 카운터. 못 읽으면 빈 dict.

    ⚠ **`can_state()` 와 다른 것을 본다.** 그쪽은 *지금* 나쁜지 보고, 이건
      *얼마나 자주* 나빴는지 본다. 순간값만 보면 잠깐 error-passive 로
      내려갔다 돌아오는 버스를 영영 못 잡는다 — 실측(can3)에서 누적
      **34,794회**였는데 물어보는 순간에는 늘 ERROR-ACTIVE 였다.

      카운터는 인터페이스를 다시 열 때 0 으로 돌아간다. 그래서 **절대값끼리
      비교하면 안 된다** — 같은 시각에 올라온 것끼리만 뜻이 있다(실측: can2 와
      can3 이 1초 차이로 올라왔고 각각 0 과 34,794였다).
    """
    try:
        out = subprocess.run(["ip", "-details", "-statistics", "link", "show", iface],
                             capture_output=True, text=True, timeout=2).stdout
    except Exception:
        return {}
    m = re.search(r"re-started bus-errors arbit-lost error-warn error-pass bus-off\s*\n\s*"
                  r"(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", out)
    if not m:
        return {}
    return dict(zip(ERROR_COUNTERS, (int(g) for g in m.groups())))


def _stat(iface: str, name: str) -> int | None:
    try:
        return int(Path(f"/sys/class/net/{iface}/statistics/{name}").read_text().strip())
    except Exception:
        return None


def adapter_serial(iface: str) -> str | None:
    """이 인터페이스를 만드는 **USB 어댑터의 시리얼.**

    ⚠ **팔의 시리얼이 아니다.** PIPER 는 CAN 으로 시리얼을 신고하지 않는다 —
    SDK 프로토콜에 그런 필드가 없다. 이것은 "어느 케이블에 물려 있었나" 이고,
    배선을 안 바꾸는 한 그 팔을 가리킨다. 팔 자체의 식별은 사람이 적어야 한다.
    """
    try:
        dev = Path(f"/sys/class/net/{iface}/device").resolve()
        return (dev.parent / "serial").read_text().strip() or None
    except Exception:
        return None


def bus_stats(iface: str) -> dict:
    """이 버스의 지금 상태 + 누적 오류 + 트래픽. 화면의 버스 상태 탭이 쓴다.

    ⚠ **`ip` 를 한 번만 부른다.** 예전에는 상태·비트레이트·카운터를 따로 물어
    인터페이스마다 세 번이었다 — 데몬이 2초마다 네 버스를 재면 초당 여섯 번의
    프로세스 생성이다. 한 출력에 셋이 다 들어 있으므로 나눌 이유가 없었다.

    ⚠ **카운터만 보여주면 오독한다.** 인터페이스를 다시 열면 0 으로 돌아가므로
    절대값끼리 비교하면 안 된다 — 실측: can2 와 can3 이 1초 차이로 올라왔는데
    각각 0 과 34,794 였다. 그래서 **트래픽(rx_packets)을 같이 낸다.** 백만
    프레임당 오류로 환산하면 가동 시간이 달라도 비교가 된다.
    """
    try:
        out = subprocess.run(["ip", "-details", "-statistics", "link", "show", iface],
                             capture_output=True, text=True, timeout=2).stdout
    except Exception:
        out = ""
    m = re.search(r"can state (\S+)", out)
    state = m.group(1) if m else None
    # 링크 상태(UP/DOWN)는 컨트롤러 상태(ERROR-ACTIVE 등)와 **다른 층**이다.
    # 내린 인터페이스는 can state 줄 자체가 없어지므로, 첫 줄의 operstate 를
    # 따로 읽어야 "DOWN" 이라고 말할 수 있다 — 스캔 캐시는 누른 순간 낡는다.
    ml = re.search(r"qdisc \S+ state (\S+)", out)
    link = ml.group(1) if ml else None
    mb = re.search(r"bitrate (\d+)", out)
    mc = re.search(r"re-started bus-errors arbit-lost error-warn error-pass bus-off\s*\n\s*"
                   r"(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", out)
    counters = dict(zip(ERROR_COUNTERS, (int(g) for g in mc.groups()))) if mc else {}
    return {
        "iface": iface,
        "state": state,
        "link": link,
        "healthy": state == CAN_HEALTHY,
        "bitrate": int(mb.group(1)) if mb else None,
        "counters": counters,
        "errors_total": sum(counters.values()) if counters else None,
        "rx_packets": _stat(iface, "rx_packets"),
        "tx_packets": _stat(iface, "tx_packets"),
        "rx_errors": _stat(iface, "rx_errors"),
        "tx_errors": _stat(iface, "tx_errors"),
        "rx_dropped": _stat(iface, "rx_dropped"),
        "tx_dropped": _stat(iface, "tx_dropped"),
    }


def can_unhealthy_reason(iface: str) -> str | None:
    """버스가 나쁘면 사람이 읽을 사유, 괜찮으면 None."""
    state = can_state(iface)
    if state is None or state == CAN_HEALTHY:
        return None
    if state == "BUS-OFF":
        return f"{iface} 버스가 꺼졌습니다(BUS-OFF) — 팔 전원과 CAN 케이블을 보세요"
    return (f"{iface} 버스가 {state} 입니다 — 명령이 안 나가고 있습니다. "
            "팔 전원과 CAN 케이블을 보세요")


def sniff_can_ids(iface: str, duration: float = 1.2) -> dict:
    """raw CAN 소켓으로 버스를 잠깐 청취해 CAN ID 그룹별 빈도와 마스터/슬레이브 정황을 반환.

    PIPER CAN ID 규약:
      - 0x2A1~0x2A8 : 슬레이브/standby 팔의 주기 피드백 (기본)
      - 0x2B1~0x2C8 : 마스터(示教输入臂)의 오프셋 피드백 (MasterSlaveConfig feedback_offset)
      - 0x150~0x15F : 마스터가 송신하는 관절 제어지령 (위치 변화 시)
      - 0x251~0x266 : 드라이버 고속/저속 피드백
    마스터 정황 = 0x2Bx/0x2Cx 피드백 또는 0x15x 제어지령 관측.
    """
    import socket
    import struct
    ids: dict[int, int] = {}
    try:
        s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        s.bind((iface,))
        s.settimeout(0.2)
        end = time.time() + duration
        while time.time() < end:
            try:
                frame = s.recv(16)
            except socket.timeout:
                continue
            cid = struct.unpack("=I", frame[:4])[0] & 0x1FFFFFFF
            ids[cid] = ids.get(cid, 0) + 1
        s.close()
    except Exception as exc:
        return sniff_result(iface, {}, error=str(exc))
    return sniff_result(iface, ids)


def joint_feedback_arrives(iface: str, timeout_s: float = 0.05) -> bool:
    """**지금** 이 버스에 관절 피드백(0x2A5)이 들어오고 있는가. 새 소켓으로 직접 듣는다.

    SDK 가 들고 있는 피드백이 낡은 까닭은 둘이고 겉으로는 똑같다 — 팔이 조용해졌거나, **우리가 읽기를 밀렸거나.**
    새 소켓에는 붙은 뒤에 온 프레임만 들어오므로 밀린 것과 섞이지 않는다. 살아 있는 팔이면 5ms 안에 돌아온다(200Hz).

    못 들으면(소켓이 없는 macOS 포함) False — 팔이 조용한 것으로 보고 멈추는 쪽이 안전하다.
    """
    import socket
    import struct

    try:
        with socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW) as s:
            s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, struct.pack("=II", 0x2A5, 0x7FF))
            s.bind((iface,))
            s.settimeout(timeout_s)
            return len(s.recv(16)) == 16
    except (OSError, AttributeError):
        return False


def id_group(cid: int) -> str:
    """PIPER CAN ID 의 무리 — `sniff_can_ids` 의 규약."""
    if 0x2A1 <= cid <= 0x2A8:
        return "slave_fb"
    if 0x2B1 <= cid <= 0x2C8:
        return "master_fb"
    if 0x150 <= cid <= 0x15F:
        return "master_ctrl"
    if 0x251 <= cid <= 0x266:
        return "driver"
    return "other"


def sniff_result(iface: str, ids: dict[int, int], error: str | None = None) -> dict:
    """ID 별 수신 수 → `sniff_can_ids` 의 답. 듣는 길이 달라도(raw 소켓·macOS 탭) 판정은 여기 하나다."""
    groups = {"slave_fb": 0, "master_fb": 0, "master_ctrl": 0, "driver": 0, "other": 0}
    for cid, n in ids.items():
        groups[id_group(cid)] += n
    if error is not None:
        return {"iface": iface, "error": error, "total": 0,
                "groups": groups, "ids": [], "master_detected": False, "has_traffic": False}
    master = groups["master_fb"] > 0 or groups["master_ctrl"] > 0
    return {
        "iface": iface,
        "total": sum(ids.values()),
        "has_traffic": bool(ids),
        "master_detected": master,
        "groups": groups,
        "ids": [f"{x:03X}" for x in sorted(ids)],
    }


def check_can_active(iface: str, interval: float = 0.3) -> bool:
    """CAN 포트에 실제 데이터가 오고 있는지 확인. (interval 초 간격으로 rx 증가 여부)"""
    rx1 = _read_can_rx(iface)
    import time
    time.sleep(interval)
    rx2 = _read_can_rx(iface)
    return rx2 > rx1


#: iface → bus-info. **장치가 꽂혀 있는 동안 불변**이라 한 번만 묻는다.
# ⚠ 전엔 스캔마다 `sudo ethtool -i` 를 인터페이스마다 불렀다 — bus_watch 가 2초마다
#   스캔하니 초당 2번 sudo 를 포크했고, pam 이 sudo 한 번에 저널 3줄을 남겨 robotd
#   저널이 6시간에 13.5만 줄(초당 6줄)이 됐다. 웹 [로그] 의 "오류만" 이 그 더미를 훑느라
#   7초씩 걸렸다(실측 2026-09-10). `ethtool -i` 는 sudo 가 필요 없다(확인).
_bus_info_cache: dict[str, str] = {}


def _bus_info(iface: str) -> str:
    if iface in _bus_info_cache:
        return _bus_info_cache[iface]
    bus_info = ""
    rc, out, _ = _run_cmd(["ethtool", "-i", iface])
    if rc == 0:
        for ln in out.splitlines():
            if ln.strip().startswith("bus-info:"):
                bus_info = ln.split(":", 1)[1].strip()
                break
    if bus_info:                      # 못 읽었으면 다음에 다시 묻는다
        _bus_info_cache[iface] = bus_info
    return bus_info


def scan_can_interfaces() -> list[dict]:
    rc, out, _ = _run_cmd(["ip", "-br", "link", "show", "type", "can"])
    if rc != 0 or not out.strip():
        _bus_info_cache.clear()
        return []
    result = []
    seen: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        iface, state = parts[0], parts[1]
        seen.add(iface)
        rx = _read_can_rx(iface) if state == "UP" else 0
        result.append({"iface": iface, "bus_info": _bus_info(iface), "state": state, "rx_packets": rx})
    # 사라진 인터페이스의 캐시는 버린다 — 다시 꽂히면 다른 포트일 수 있다
    for gone in [k for k in _bus_info_cache if k not in seen]:
        _bus_info_cache.pop(gone, None)
    return result


def _sudo_hint(err: str) -> str:
    """sudo 가 비밀번호를 묻고 있으면 원인이 아니라 **처방**을 말한다.

    ⚠ 실기(2026-09-15): 다른 기계에서 로봇 등록 [UP] 이 "set bitrate failed: sudo: a password
    is required" 로 끝났다. 데몬은 사용자 유닛이라 CAP_NET_ADMIN 이 없고, 설치가 만든
    sudoers 허용(`/etc/sudoers.d/piper-can`)이 그 기계엔 없었다. 이 문구만 보고는 어디를
    고칠지 알 수 없었다."""
    err = (err or "").strip()
    if "password is required" in err or "a terminal is required" in err:
        return (f"{err} — robotd 가 비밀번호 없이 `ip link` 를 못 씁니다. "
                "설치 번들에서 ./apply.sh 를 다시 돌려 안내되는 sudo 명령(sudoers.d/piper-can)을 실행하세요")
    return err


def init_can_interface(iface: str, bitrate: int = DEFAULT_BITRATE) -> tuple[bool, str]:
    _run_cmd(["modprobe", "gs_usb"], sudo=True)
    _run_cmd(["ip", "link", "set", iface, "down"], sudo=True)
    rc, _, err = _run_cmd(
        ["ip", "link", "set", iface, "type", "can", "bitrate", str(bitrate)], sudo=True
    )
    if rc != 0:
        return False, f"set bitrate failed: {_sudo_hint(err)}"
    rc, _, err = _run_cmd(["ip", "link", "set", iface, "up"], sudo=True)
    if rc != 0:
        return False, f"bring-up failed: {_sudo_hint(err)}"
    return True, "OK"


def down_can_interface(iface: str) -> tuple[bool, str]:
    """CAN 인터페이스를 내린다. 포트 카드의 [DOWN] — 안 쓰는 버스를 조용히
    세워 두거나, 꼬인 컨트롤러를 손으로 내렸다 올릴 때 쓴다."""
    rc, _, err = _run_cmd(["ip", "link", "set", iface, "down"], sudo=True)
    if rc != 0:
        return False, f"bring-down failed: {_sudo_hint(err)}"
    return True, "OK"


def reset_bus(iface: str, bitrate: int = DEFAULT_BITRATE) -> dict:
    """CAN 버스를 내렸다 올려 컨트롤러를 다시 세운다.

    ⚠ **오류 카운터는 안 지워진다.** gs_usb 에서 down/up 을 해도 누적값이
    그대로다(실측: 130,730,379 → 130,730,379). 그래서 "초기화" 가 카운터를
    0 으로 만든다고 말하면 거짓말이다 — 대신 부르는 쪽이 **기준선**을 잡아
    "이 시점 이후" 로 보게 한다.

    ⚠ **`restart-ms` 도 못 쓴다.** 이 어댑터는 BUS-OFF 자동 복구를 지원하지
    않는다(`Device doesn't support restart from Bus Off`). 그래서 BUS-OFF 가
    나면 사람이 이 버튼을 눌러야 한다 — 그게 이 기능이 있는 이유의 절반이다.

    ⚠ **연결이 끊긴다.** 이 인터페이스를 쥔 SDK 핸들은 낡은 것이 되므로, 부르는
    쪽이 팔을 다시 연결해야 한다.
    """
    ok, msg = init_can_interface(iface, bitrate)
    return {"ok": ok, "error": None if ok else msg, "iface": iface,
            "state": can_state(iface), "counters": error_counters(iface)}


def rename_can_interface(old_name: str, new_name: str) -> tuple[bool, str]:
    _run_cmd(["ip", "link", "set", old_name, "down"], sudo=True)
    rc, _, err = _run_cmd(["ip", "link", "set", old_name, "name", new_name], sudo=True)
    if rc != 0:
        return False, f"rename failed: {err}"
    rc, _, err = _run_cmd(["ip", "link", "set", new_name, "up"], sudo=True)
    if rc != 0:
        return False, f"bring-up failed: {err}"
    return True, "OK"


# ── USB 진단 / 복구 ──

XHCI_DRIVER_DIR = Path("/sys/bus/pci/drivers/xhci_hcd")


def get_usb_info() -> dict:
    """lsusb 출력(목록 + 트리) + **USB 가 커널에서 멈췄는지**. root 권한 불필요.

    멈춘 것을 **먼저** 본다. 멈춘 USB 에서는 `lsusb` 가 타임아웃(8초)까지 걸려 응답이 느려지고,
    눌러 볼 때마다 멈춘 프로세스가 하나씩 쌓인다 — 그래서 멈춘 것으로 판정되면 돌리지 않는다.
    """
    from piper_robot import usbstuck

    tasks = usbstuck.stuck_now()
    rep = usbstuck.report(tasks, usbstuck.kernel_hints() if tasks else [])
    if tasks:
        skipped = "(건너뜀 — USB 가 커널에서 멈춰 있어 lsusb 가 응답하지 않습니다)"
        return {"flat": skipped, "tree": skipped,
                "controllers": list_xhci_controllers(), **rep}
    rc1, flat, err1 = _run_cmd(["lsusb"])
    rc2, tree, err2 = _run_cmd(["lsusb", "-t"])
    return {
        "flat": flat if rc1 == 0 else f"(lsusb 실패: {err1})",
        "tree": tree if rc2 == 0 else f"(lsusb -t 실패: {err2})",
        "controllers": list_xhci_controllers(),
        **rep,
    }


def list_xhci_controllers() -> list[str]:
    """xhci_hcd 드라이버에 바인딩된 PCI 컨트롤러 주소 목록."""
    try:
        return sorted(
            n for n in (p.name for p in XHCI_DRIVER_DIR.iterdir())
            if n[:4].isalnum() and ":" in n and "." in n
        )
    except Exception:
        return []


def _sysfs_write(path: str, value: str) -> tuple[int, str, str]:
    """sudo tee로 sysfs에 기록 (값은 stdin으로 전달). root면 직접 쓴다."""
    if _is_root():
        try:
            Path(path).write_text(value)
            return 0, "", ""
        except Exception as exc:
            return -1, "", str(exc)
    return _run_cmd(["sudo", "-n", "/usr/bin/tee", path], input_text=value)


def recover_usb_controllers(pci_addrs: list[str] | None = None) -> tuple[bool, str, list[str]]:
    """xHCI 컨트롤러를 unbind→bind 하여 강제 재열거.

    'HC died'로 USB 트리가 통째로 사라졌을 때 재부팅 없이 복구한다.
    pci_addrs 미지정 시 바인딩된 모든 xhci_hcd 컨트롤러 대상.
    반환: (성공여부, 메시지, 처리된 주소 목록)
    """
    # ⚠ **커널에서 멈춘 USB 는 재바인딩으로 안 풀린다.** unbind 가 같은 mutex 에 걸려 그 쓰기가
    # D 상태로 들어가고, 부른 쪽(robotd)의 RPC 스레드가 거기서 멈춘다 — 안전 데몬이다.
    # 해법은 재부팅뿐이므로 시도하지 않고 그렇게 말한다.
    from piper_robot import usbstuck

    tasks = usbstuck.stuck_now()
    if tasks:
        return False, usbstuck.describe(tasks), []

    addrs = pci_addrs or list_xhci_controllers()
    if not addrs:
        return False, "xhci_hcd 컨트롤러를 찾을 수 없습니다", []
    done, errors = [], []
    for addr in addrs:
        rc, _, err = _sysfs_write(str(XHCI_DRIVER_DIR / "unbind"), addr)
        if rc != 0:
            errors.append(f"{addr} unbind: {err or 'failed'}")
            continue
        time.sleep(1.0)
        rc, _, err = _sysfs_write(str(XHCI_DRIVER_DIR / "bind"), addr)
        if rc != 0:
            errors.append(f"{addr} bind: {err or 'failed'}")
            continue
        done.append(addr)
        logger.info("USB controller rebound: %s", addr)
    if errors:
        return bool(done), "; ".join(errors), done
    return True, "OK", done


# ── macOS — socketcan·sysfs·`ip` 이 없다. gs_usb 어댑터를 libusb 로 직접 여는 쪽으로 갈아 끼운다 ──
# (can_darwin.py, feature/mac-host.md §4-2). 이 모듈을 import 하는 쪽은 아래 이름을 그대로 쓴다.
if sys.platform == "darwin":
    from piper_robot.can_darwin import (  # noqa: E402,F401
        adapter_serial,
        bus_stats,
        can_state,
        check_can_active,
        down_can_interface,
        error_counters,
        iface_exists,
        init_can_interface,
        rename_can_interface,
        scan_can_interfaces,
        sniff_can_ids,
    )
