"""게이트웨이 자신의 고장 — 버스가 끊겼거나 컨테이너가 GPU 를 잃었다.

.117 에서 두 번 겪었다(2026-12-08, 12-15). 화면은 장치가 사라진 것으로만 보였고, 버스가 끊긴 동안
비상 정지는 팔에 닿지 않으면서 성공이라 답했다.
"""

import asyncio
import shutil
import subprocess
import time

import pytest

from app.services import device_watch as W
from app.services import estop_bridge as E
from app.services import exclusivity, resources


@pytest.fixture
def own_redis(monkeypatch, tmp_path):
    """이 테스트만의 Redis — 껐다 켤 수 있어야 한다."""
    if not shutil.which("redis-server"):
        pytest.skip("redis-server 없음")
    from piper_bus import client

    sock = tmp_path / "r.sock"
    monkeypatch.setattr(client, "url", lambda: f"unix://{sock}?db=0")

    class R:
        proc = None

        def start(self):
            self.proc = subprocess.Popen(["redis-server", "--port", "0", "--unixsocket", str(sock), "--save", "",
                                          "--dir", str(tmp_path)], stdout=subprocess.DEVNULL)
            for _ in range(100):
                if client.Bus().ping():
                    return
                time.sleep(0.05)
            raise RuntimeError("redis 가 안 떴다")

        def stop(self):
            if self.proc:
                self.proc.terminate()
                self.proc.wait(timeout=5)
                self.proc = None

    r = R()
    r.start()
    yield r
    r.stop()


@pytest.fixture
def bridge(monkeypatch):
    async def nothing():
        return []

    monkeypatch.setattr(exclusivity, "estop_all", nothing)
    monkeypatch.setattr(E, "_can_arms_without_robotd", lambda: False)
    return E.EstopBridge()


def test_bus_status_is_live_not_what_startup_saw(own_redis, bridge):
    assert bridge.connect() and bridge.status()["bus_available"] is True
    own_redis.stop()
    assert bridge.status()["bus_available"] is False
    assert bridge.probe() is False
    own_redis.start()
    assert bridge.probe() is True and bridge.status()["bus_available"] is True


def test_bridge_attaches_later_when_the_bus_was_down_at_startup(own_redis, bridge):
    own_redis.stop()
    assert bridge.connect() is False
    own_redis.start()
    assert bridge.probe() is True and bridge.status()["bus_available"] is True


def test_estop_says_so_when_nobody_can_hear_it(own_redis, bridge):
    bridge.connect()
    assert asyncio.run(bridge.trigger_manual()) == {"status": "stopped", "stopped": [], "torque_off": True, "error": None}
    own_redis.stop()
    r = asyncio.run(bridge.trigger_manual())
    assert r["torque_off"] is False and r["status"] == "incomplete" and "전달되지 않았습니다" in r["error"]


def test_estop_reaches_a_bus_that_just_came_back(own_redis, bridge):
    bridge.connect()
    own_redis.stop()
    own_redis.start()
    assert asyncio.run(bridge.trigger_manual())["torque_off"] is True


def test_estop_fails_when_robotd_is_not_there_to_cut_torque(own_redis, bridge, monkeypatch):
    bridge.connect()
    monkeypatch.setattr(E, "_can_arms_without_robotd", lambda: True)
    r = asyncio.run(bridge.trigger_manual())
    assert r["torque_off"] is False and "piper-robotd" in r["error"]


def test_only_a_deleted_socket_folder_counts_as_a_stale_mount(monkeypatch, tmp_path):
    from piper_bus import client

    monkeypatch.setattr(client, "url", lambda: f"unix://{tmp_path}/r.sock?db=0")
    assert E.bus_mount_is_stale() is False
    monkeypatch.setattr(E.os, "stat", lambda p: type("S", (), {"st_nlink": 0})())
    assert E.bus_mount_is_stale() is True
    monkeypatch.setattr(client, "url", lambda: "redis://127.0.0.1:6379/0")
    assert E.bus_mount_is_stale() is False


@pytest.fixture
def watch(monkeypatch):
    state = {"bus": True, "stale": False, "gpu": None}
    monkeypatch.setattr(E.estop_bridge, "probe", lambda: state["bus"])
    monkeypatch.setattr(E, "bus_mount_is_stale", lambda: state["stale"])
    monkeypatch.setattr(resources, "gpu_fault", lambda: state["gpu"])
    w = W.DeviceWatch()
    # 버스가 끊기면 데몬이 전부 죽은 것처럼 보인다 — 그 거짓 경보를 흉내 낸다
    w._usb = w._grippers = w._cameras = lambda: []
    w._robots = lambda: [W._daemon_down("robot", "robotd")] if not state["bus"] else []
    return w, state


def test_a_dead_bus_is_one_alert_not_a_pile_of_dead_daemons(watch):
    w, state = watch
    assert w.check() == ([], [])
    state.update(bus=False, stale=True)
    assert w.check() == ([], []), "Redis 가 다시 뜨는 잠깐을 고장이라 했다"
    new, _ = w.check()
    assert [(a.kind, a.reason) for a in new] == [("gateway", "bus_stale")]
    assert "docker restart piper-web-backend" in new[0].text
    state["bus"] = True
    new, gone = w.check()
    assert new == [] and [a.ident for a in gone] == ["bus"] and w.alerts() == []


def test_a_bus_that_is_simply_down_does_not_blame_the_container(watch):
    w, state = watch
    state["bus"] = False
    w.check()
    new, _ = w.check()
    assert new[0].reason == "bus_down" and "docker" not in new[0].text


def test_a_changed_cause_is_announced_again(watch):
    """화면은 전이에서만 새 목록을 받는다 — 이유만 바뀐 것을 안 알리면 [게이트웨이 재시작] 버튼이 안 달린다."""
    w, state = watch
    state["bus"] = False
    w.check()
    w.check()
    state["stale"] = True
    new, gone = w.check()
    assert [a.reason for a in new] == ["bus_stale"] and gone == []
    assert w.check() == ([], [])


def test_gpu_fault_becomes_an_alert(watch):
    w, state = watch
    state["gpu"] = ("lost", "Failed to initialize NVML: Unknown Error")
    new, _ = w.check()
    assert [(a.kind, a.reason) for a in new] == [("gateway", "gpu_lost")]


def test_gpu_fault_needs_two_failures_and_tells_the_two_kinds_apart(monkeypatch):
    monkeypatch.setattr(resources, "_gpu_fails", 0)
    monkeypatch.setattr(resources, "_gpu_fault", None)

    def deny(*a):
        raise PermissionError(1, "Operation not permitted")

    def missing(*a):
        raise FileNotFoundError(2, "없다")

    monkeypatch.setattr(resources.os, "open", deny)
    resources._note_gpu(255, "Failed to initialize NVML: Unknown Error\n")
    assert resources.gpu_fault() is None, "한 번 실패를 고장이라 했다"
    resources._note_gpu(255, "Failed to initialize NVML: Unknown Error\n")
    assert resources.gpu_fault() == ("lost", "Failed to initialize NVML: Unknown Error")
    monkeypatch.setattr(resources.os, "open", missing)
    resources._note_gpu(18, "Failed to initialize NVML: Driver/library version mismatch\n")
    assert resources.gpu_fault() == ("error", "Failed to initialize NVML: Driver/library version mismatch")
    resources._note_gpu(0, "")
    assert resources.gpu_fault() is None


def test_a_healthy_gpu_is_never_opened(monkeypatch):
    """GPU 를 여는 것은 쉬던 GPU 를 깨울 수 있다 — nvidia-smi 가 실패했을 때만 본다."""
    def boom(*a):
        raise AssertionError("멀쩡한 GPU 를 열었다")

    monkeypatch.setattr(resources.os, "open", boom)
    resources._note_gpu(0, "")
