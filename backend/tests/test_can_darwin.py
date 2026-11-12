"""macOS CAN — robot/piper_robot/can_darwin.py (feature/mac-host.md §4-2).

USB 장치와 버스를 흉내 내서 Linux 에서 돈다. 실기(어댑터 하나, 팔 없음)는 2026-11-05 Mac mini 에서 열거·SDK 연결·
다시 열기를 확인했다.

1. 이름은 어댑터 시리얼로 붙고, 뽑았다 꽂아도·자리를 바꿔도 그대로다
2. 시리얼을 못 읽는 어댑터(굳은 어댑터)는 이름을 받지 않는다 — 표에 엉뚱한 `canN` 이 남지 않게
3. 우리가 보낸 프레임의 메아리는 SDK 에 안 가고 tx 로만 센다 — 가면 팔로워가 마스터로 판정된다
4. 여는 실패는 `CanError` 가 아니다 — SDK 가 삼키고 "연결 성공" 으로 보인다
5. Darwin 에서 `can.py` 의 함수가 이 모듈 것으로 바뀐다
6. 열 때 USB 리셋을 안 한다 — macOS 에서 한 번 시작했던 어댑터를 리셋하면 수신이 굳는다(11-11 실측, 팔 하나)
7. 오류 프레임은 트래픽이 아니고 컨트롤러 상태다 — 꺼진 팔이 응답하는 마스터로 보이지 않게, 버스 가드가 Linux 처럼 걸리게
8. 1ms 밑의 기다림을 0(= libusb 의 무한)으로 넘기지 않는다
9. 닫기는 도는 읽기를 기다리고, 닫은 뒤에는 USB 를 안 읽는다 — SDK 가 수신 스레드를 안 기다리고 닫는다
"""

import json
import os
import subprocess
import sys
import threading
import time
import types

import pytest

can = pytest.importorskip("can")

from piper_robot import can as C  # noqa: E402
from piper_robot import can_darwin as D  # noqa: E402


class FakeDev:
    def __init__(self, serial, address=4, port=(1, 4, 3), bus=2):
        self._serial, self.bus, self.address, self.port_numbers = serial, bus, address, port

    @property
    def serial_number(self):
        if self._serial is None:
            raise ValueError("The device has no langid")    # 굳은 어댑터에서 본 것
        return self._serial


class FakeGsUsb:
    devs: list = []

    def __init__(self, dev):
        self.gs_usb = dev

    @classmethod
    def scan(cls):
        return [cls(d) for d in cls.devs]


class FakeBus(can.BusABC):
    def __init__(self, msgs=()):
        self._msgs = list(msgs)
        super().__init__(channel="can0")

    def _recv_internal(self, timeout):
        return (self._msgs.pop(0) if self._msgs else None), False

    def send(self, msg, timeout=None):
        pass


@pytest.fixture
def usb(monkeypatch, tmp_path):
    monkeypatch.setattr(D, "NAMES_PATH", tmp_path / "can_names.json")
    monkeypatch.setattr(D, "_usb", lambda: FakeGsUsb)
    for name, value in (("_serials", {}), ("_warned", set()), ("_buses", {}), ("_bitrate", {}),
                        ("_rx", D.Counter()), ("_tx", D.Counter()), ("_listeners", {}),
                        ("_ctrl", {}), ("_seen", {})):
        monkeypatch.setattr(D, name, value)
    FakeGsUsb.devs = []
    return FakeGsUsb.devs


def _names():
    return json.loads(D.NAMES_PATH.read_text())


def _ifaces():
    return [x["iface"] for x in D.scan_can_interfaces()]


# ── 1·2. 이름 ──


def test_adapters_are_named_by_serial_and_keep_their_names(usb):
    usb[:] = [FakeDev("BBB", address=5), FakeDev("AAA", address=4)]
    assert _ifaces() == ["can0", "can1"]
    assert _names() == {"AAA": "can0", "BBB": "can1"}, "시리얼 순서로 붙는다 — 꽂힌 순서가 아니다"

    usb[:] = [FakeDev("BBB", address=5), FakeDev("CCC", address=6)]         # AAA 를 뽑고 새 것을 꽂았다
    assert _ifaces() == ["can1", "can2"], "뽑힌 어댑터의 이름은 비워 두지 않는다 — 다시 꽂으면 돌아온다"

    usb[:] = [FakeDev("AAA", address=9, port=(1, 2)), FakeDev("BBB", address=5)]   # 다른 포트로 다시
    assert _ifaces() == ["can0", "can1"]
    assert D.adapter_serial("can0") == "AAA"
    assert D.scan_can_interfaces()[0]["bus_info"] == "usb-2.1.2"


def test_an_adapter_that_cannot_tell_its_serial_gets_no_name(usb):
    usb[:] = [FakeDev("AAA")]
    assert _ifaces() == ["can0"]
    usb[:] = [FakeDev(None)]            # 같은 어댑터가 그 자리에서 굳었다 — USB 에는 보이는데 시리얼을 못 읽는다
    assert _ifaces() == ["can0"], "같은 USB 주소면 같은 장치다 — 아까 읽은 시리얼로 이름을 지킨다"
    D._serials.clear()                  # robotd 가 다시 떴다 — 굳은 어댑터를 처음 본다
    assert _ifaces() == []
    assert _names() == {"AAA": "can0"}, "자리로 지은 이름이 표에 남으면 원래 팔이 영영 '어댑터 없음' 이 된다"
    assert not D.iface_exists("can0")


def test_init_checks_the_adapter_is_there(usb, monkeypatch):
    monkeypatch.setattr(D, "_patch_sdk", lambda: None)
    usb[:] = [FakeDev("AAA")]
    assert D.init_can_interface("can0", 500_000) == (True, "OK")
    assert D._bitrate["can0"] == 500_000
    ok, msg = D.init_can_interface("can1")
    assert not ok and "can1" in msg


# ── 3. 메아리 ──


def test_echoes_never_reach_the_sdk_and_count_as_tx(usb):
    bus = FakeBus([can.Message(arbitration_id=0x2A1, is_rx=True),
                   can.Message(arbitration_id=0x155, is_rx=False),     # 우리가 보낸 지령의 메아리
                   can.Message(arbitration_id=0x2A2, is_rx=True)])
    D._tap("can0", bus)
    got = [bus.recv(0), bus.recv(0), bus.recv(0)]
    assert [m.arbitration_id if m else None for m in got] == [0x2A1, None, 0x2A2]
    assert (D._rx["can0"], D._tx["can0"]) == (2, 1)


def test_sniffing_an_open_bus_does_not_read_our_own_commands_as_a_master(usb, monkeypatch):
    """팔로워에게 0x155 지령을 보내는 중이다. 메아리를 세면 `master_ctrl` 이 차서 마스터로 판정된다."""
    usb[:] = [FakeDev("AAA")]
    bus = FakeBus([can.Message(arbitration_id=0x2A1, is_rx=True),
                   can.Message(arbitration_id=0x155, is_rx=False),
                   can.Message(arbitration_id=0x2A5, is_rx=True)])
    D._tap("can0", bus)
    D._buses["can0"] = bus
    # 듣는 동안 SDK 수신 스레드가 읽는 것을 흉내 낸다
    monkeypatch.setattr(D.time, "sleep", lambda s: [bus.recv(0) for _ in range(3)])
    got = D.sniff_can_ids("can0", 0.5)
    assert got["master_detected"] is False
    assert got["groups"]["slave_fb"] == 2 and got["groups"]["master_ctrl"] == 0
    assert got["ids"] == ["2A1", "2A5"]
    assert D._listeners["can0"] == (), "다 들은 카운터가 남으면 영영 센다"


def test_both_ways_of_listening_share_one_rule():
    got = C.sniff_result("can0", {0x2A1: 3, 0x2B1: 1, 0x155: 1, 0x251: 2, 0x999: 1})
    assert got["groups"] == {"slave_fb": 3, "master_fb": 1, "master_ctrl": 1, "driver": 2, "other": 1}
    assert got["total"] == 8 and got["master_detected"] is True
    assert C.sniff_result("can0", {}, error="x")["has_traffic"] is False


# ── 4. 여는 실패 ──


def test_open_failures_are_not_can_errors(usb, monkeypatch):
    """SDK 의 `Init()` 은 CanError 를 삼키고 버스 없이 이어 간다 — 연결은 성공, 프레임은 영영 없음."""
    with pytest.raises(RuntimeError) as e:
        D.open_bus("can0")                  # 어댑터가 없다
    assert not isinstance(e.value, can.CanError)

    usb[:] = [FakeDev("AAA")]

    def refuse(**kw):
        raise can.CanInitializationError("Cannot find device can0")

    monkeypatch.setattr(can, "Bus", refuse)
    with pytest.raises(RuntimeError) as e:
        D.open_bus("can0")
    assert not isinstance(e.value, can.CanError) and "can0" in str(e.value)


# ── 이름 바꾸기 ──


def test_rename_edits_the_table_but_not_under_a_connected_arm(usb):
    usb[:] = [FakeDev("AAA", address=4), FakeDev("BBB", address=5)]
    assert _ifaces() == ["can0", "can1"]
    assert D.rename_can_interface("can0", "can_follower1") == (True, "OK")
    assert _ifaces() == ["can1", "can_follower1"]
    assert D.rename_can_interface("can1", "can_follower1")[0] is False, "이미 있는 이름"
    D._buses["can1"] = FakeBus()
    assert D.rename_can_interface("can1", "can_leader1")[0] is False, "연결된 팔의 이름은 못 바꾼다"


# ── 5. 갈아 끼우기 ──


def test_darwin_swaps_every_can_function_for_the_usb_one():
    """macOS 에서는 `can.py` 를 import 하는 쪽(hub·arm·publish·bus_watch)이 전부 이 모듈 함수를 받는다.
    `can_darwin` 에 함수를 더하고 `can.py` 의 목록에 안 넣으면 Mac 에서 Linux 함수(`ip`·sysfs)가 돈다."""
    code = """
import sys
sys.platform = "darwin"
from piper_robot import can, can_darwin, arm, publish, bus_watch
public = {n for n, v in vars(can_darwin).items() if callable(v) and not n.startswith("_")
          and getattr(v, "__module__", "") == "piper_robot.can_darwin"} - {"open_bus"}
assert public, public
missing = sorted(n for n in public if getattr(can, n) is not getattr(can_darwin, n))
assert not missing, missing
assert arm.init_can_interface is can_darwin.init_can_interface
assert arm.sniff_can_ids is can_darwin.sniff_can_ids
assert publish.iface_exists is can_darwin.iface_exists
assert bus_watch.scan_can_interfaces is can_darwin.scan_can_interfaces
print(len(public))
"""
    out = subprocess.run([sys.executable, "-c", code], env=dict(os.environ), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert int(out.stdout) >= 11


def test_linux_keeps_its_own_functions():
    assert C.scan_can_interfaces is not D.scan_can_interfaces
    assert C.init_can_interface.__module__ == "piper_robot.can"


# ── 6. 열 때 리셋하지 않는다 ──

def test_starting_the_adapter_skips_the_usb_reset():
    calls = []

    class Dev:
        def reset(self):
            calls.append("reset")

        def ctrl_transfer(self, *args):
            calls.append("start")

    class GsUsb:                          # gs_usb 0.3.1 의 start() 모양: 리셋 → 모드
        def __init__(self):
            self.gs_usb = Dev()

        def start(self, flags=0):
            self.gs_usb.reset()
            self.gs_usb.ctrl_transfer(0x41, 2, 0, 0, flags)

    D._start_without_reset(GsUsb)
    g = GsUsb()
    g.start()
    g.start()
    assert calls == ["start", "start"]
    g.gs_usb.reset()                      # start 밖의 리셋은 그대로다
    assert calls[-1] == "reset"


# ── 7. 오류 프레임 ──

def _error_frame(crtl=0x30, flags=0x24):
    """팔이 꺼진 버스에서 실측한 모양(11-11): ACK 오류 + 컨트롤러 RX·TX 수동, 송신 오류 128."""
    return can.Message(arbitration_id=flags, is_error_frame=True, is_rx=True,
                       data=[0, crtl, 0, 0, 0, 0, 0x80, 0])


def test_error_frames_are_neither_traffic_nor_sdk_input(usb, monkeypatch):
    usb[:] = [FakeDev("AAA")]
    bus = FakeBus([_error_frame() for _ in range(6)])
    D._tap("can0", bus)
    D._buses["can0"] = bus
    assert bus.recv(0) is None, "SDK 수신 스레드에 넘기지 않는다"
    monkeypatch.setattr(D.time, "sleep", lambda s: [bus.recv(0) for _ in range(5)])
    got = D.sniff_can_ids("can0", 0.5)
    assert got["has_traffic"] is False and got["master_detected"] is False, "꺼진 팔이 응답하는 마스터가 된다"
    assert D._rx["can0"] == 0


def test_error_frames_tell_the_controller_state_like_linux_ip_does(usb, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(D.time, "monotonic", lambda: clock[0])
    bus = FakeBus([_error_frame(), can.Message(arbitration_id=0x2A1, is_rx=True),
                   _error_frame(crtl=0, flags=0x40)])
    D._tap("can0", bus)
    assert D.can_state("can0") is None, "안 열린 버스"
    D._buses["can0"] = bus
    assert D.can_state("can0") is None, "아무것도 안 왔으면 모른다"

    bus.recv(0)
    assert D.can_state("can0") == "ERROR-PASSIVE"
    monkeypatch.setattr(C, "can_state", D.can_state)       # Darwin 의 갈아 끼우기
    assert "ERROR-PASSIVE" in C.can_unhealthy_reason("can0"), "Linux 와 같은 가드가 조작 시작을 막는다"
    assert D.bus_stats("can0")["healthy"] is False

    clock[0] += 0.1
    bus.recv(0)                                             # 팔이 돌아와 데이터가 온다
    assert D.can_state("can0") == "ERROR-ACTIVE" and C.can_unhealthy_reason("can0") is None
    assert D.bus_stats("can0")["healthy"] is True

    clock[0] += 2
    assert D.can_state("can0") is None, "낡은 것은 말하지 않는다"
    bus.recv(0)
    assert D.can_state("can0") == "BUS-OFF"


# ── 8. 짧은 기다림 ──

def test_a_sub_millisecond_wait_is_not_handed_down_as_zero(usb):
    seen = []
    bus = FakeBus()
    inner = bus._recv_internal

    def spy(timeout):
        seen.append(timeout)
        return inner(timeout)

    bus._recv_internal = spy
    D._tap("can0", bus)
    bus._recv_internal(0.0003)
    bus._recv_internal(0.2)
    bus._recv_internal(None)
    assert seen == [0.001, 0.2, None]


# ── 9. 닫기와 읽기 ──

def test_closing_waits_for_the_read_in_flight_and_reads_no_more(usb, monkeypatch):
    """꺼진 팔에서 끊고 내려가다 segfault 했다(11-11) — SDK 수신 스레드가 닫힌 버스를 읽어 pyusb 가 장치를 다시 열었다."""
    disposed = []
    fake_usb, fake_util = types.ModuleType("usb"), types.ModuleType("usb.util")
    fake_util.dispose_resources = lambda dev: disposed.append(dev)
    fake_usb.util = fake_util
    monkeypatch.setitem(sys.modules, "usb", fake_usb)
    monkeypatch.setitem(sys.modules, "usb.util", fake_util)
    entered, release = threading.Event(), threading.Event()
    reads = []

    class SlowBus(FakeBus):
        gs_usb = types.SimpleNamespace(gs_usb="handle")

        def _recv_internal(self, timeout):
            reads.append(timeout)
            entered.set()
            release.wait(2)
            return None, False

    bus = SlowBus()
    D._tap("can0", bus)
    reader = threading.Thread(target=bus._recv_internal, args=(1.0,))
    reader.start()
    assert entered.wait(1)
    closer = threading.Thread(target=bus.shutdown)
    closer.start()
    time.sleep(0.1)
    assert disposed == [], "도는 읽기 밑에서 USB 핸들을 놓았다"
    release.set()
    reader.join(1)
    closer.join(1)
    assert disposed == ["handle"]
    n = len(reads)
    assert bus._recv_internal(0.05) == (None, False)
    assert len(reads) == n, "닫은 뒤에 읽으면 pyusb 가 장치를 다시 연다"


# ── 10. 받은 시각 ──

def test_received_frames_carry_wall_time_not_the_adapter_counter(usb):
    """gs_usb 는 어댑터의 µs 카운터(32비트, 71.6분마다 0)를 준다 — 리더의 지령·피드백 시각 비교와 피드백 나이가 그걸 쓴다."""
    bus = FakeBus([can.Message(arbitration_id=0x2A5, is_rx=True, timestamp=1362.979728)])
    D._tap("can0", bus)
    before = time.time()
    msg = bus.recv(0)
    assert before <= msg.timestamp <= time.time()
