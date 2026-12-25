"""밖의 공간 감시가 도는 추론을 세운다 (feature/space-middleware.md "세우기").

잠그는 것: 감시가 끊기면 선다 · 손을 댄 적이 없으면 아무 일도 없다 · 사람의 일시정지와 따로 논다 · 옛 명령을 다시 보내지 않는다.
"""

import sys
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from conftest import code_only

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "wrapper"))
from policy_slots import PolicySwitch  # noqa: E402
from space_guard import RELEASE_S, SpaceGuard, ease  # noqa: E402

ARM = "sim_t"


@pytest.fixture
def bus():
    from piper_bus import Bus

    b = Bus()
    try:
        b.r.ping()
    except Exception:
        pytest.skip("Redis 가 없다")
    b.drop_guard(ARM)
    b.drop_guard_reader(ARM)
    yield b
    b.drop_guard(ARM)
    b.drop_guard_reader(ARM)


def _held(g):
    g.poll()
    return g.now


def test_untouched_means_nothing_happens(bus):
    assert _held(SpaceGuard(bus, [ARM])) is None


def test_holds_with_the_reason_and_lets_go(bus):
    g = SpaceGuard(bus, ["other", ARM])
    bus.put_guard(ARM, True, "팔뚝 ↔ 주변 12mm", "Elbowroom")
    assert _held(g) == {"why": "팔뚝 ↔ 주변 12mm", "by": "Elbowroom", "stale": False, "arm": ARM}
    bus.put_guard(ARM, False, "", "Elbowroom")
    assert _held(g) is None


@pytest.mark.parametrize("hold", [True, False])
def test_a_watch_that_goes_silent_stops_the_arm(bus, hold):
    """감시는 평소에 "괜찮다" 만 쓰다 죽는다 — 그것도 낡으면 서야 한다."""
    g = SpaceGuard(bus, [ARM])
    bus.put_guard(ARM, hold, "", "Elbowroom", ttl_ms=40)
    time.sleep(0.08)
    assert _held(g)["stale"]
    bus.drop_guard(ARM)
    assert _held(g) is None, "손을 뗐으면 풀린다"


def test_a_watch_that_died_yesterday_does_not_block_a_new_run(bus):
    bus.put_guard(ARM, False, "", "Elbowroom", ttl_ms=20)
    time.sleep(0.05)
    g = SpaceGuard(bus, [ARM]).start()
    try:
        time.sleep(0.1)
        assert g.now is None and bus.guard(ARM) is None
        assert bus.guard_reader(ARM)["can"] == "hold", "감시는 이것을 보고 세울 수 있는 줄 안다"
    finally:
        g.close()
    assert bus.guard_reader(ARM) is None, "종료 파킹 동안은 못 세운다"


def test_losing_the_bus_stops_only_a_guarded_arm():
    class Dead:
        ok = {"hold": False, "why": "", "by": "E", "stale": False}

        def guard(self, arm):
            if self.ok == "dead":
                raise ConnectionError
            return self.ok

    for touched in (True, False):
        b = Dead()
        b.ok = Dead.ok if touched else None
        g = SpaceGuard(b, [ARM])
        g.poll()
        b.ok = "dead"
        g._read -= 10
        g.poll()
        assert g.held is touched


def test_a_big_move_is_walked_once_a_watch_has_a_hand_on_it(bus):
    g = SpaceGuard(bus, [ARM])
    g.poll()
    assert g.move(lambda stop: "go", lambda held: "walk", lambda: True) == "go", "감시가 없으면 예전 그대로"

    def go(stop):
        bus.put_guard(ARM, True, "사람", "E", ttl_ms=5000)
        g.poll()
        assert stop(), "가다가 걸리면 그 자리에 선다"
        return False

    assert g.move(go, lambda held: held()["why"], lambda: True) == "사람"
    bus.put_guard(ARM, False, "", "E", ttl_ms=5000)
    g.poll()
    assert g.move(go, lambda held: held(), lambda: True) is None, "손을 대고 있으면 처음부터 걷는다"


def test_walking_waits_where_it_stopped_and_goes_on(monkeypatch):
    """처음부터 다시 가면 팔이 들었다 내렸다만 한다."""
    pytest.importorskip("lerobot_robot_piper")
    import parking_controller
    import start_pose

    class Arm:
        def __init__(self):
            self.q, self.sent = {**{f"joint{i}": 0.0 for i in range(1, 7)}, "gripper": 0.0, "joint2": -20.0}, []

        def check_healthy(self):
            return True, {}

        def read_joints(self):
            return dict(self.q)

        def move_to(self, t, hold_current=True):
            self.q = dict(t)
            self.sent.append(t["joint2"])

    arm = Arm()
    monkeypatch.setattr(parking_controller, "ParkingController", lambda robot: type("C", (), {"arms": [arm]})())
    monkeypatch.setattr(start_pose, "WALK_DT", 0.0005)
    monkeypatch.setattr(start_pose, "WALK_RATE", 4000.0)
    robot = type("R", (), {"action_features": {f"{k}.pos": float for k in arm.q}})()
    pose = {f"{k}.pos": 10.0 for k in arm.q} | {"joint2.pos": 40.0}
    n = []

    def held():
        n.append(1)
        return {"why": "x"} if 70 < len(n) < 90 else None

    assert start_pose.walk(robot, pose, held, lambda: True)
    d = [b - a for a, b in zip(arm.sent, arm.sent[1:])]
    turns = sum(1 for a, b in zip([x for x in d if x], [x for x in d if x][1:]) if a * b < 0)
    assert turns <= 1, "들고(한 번) 내린다(한 번) — 멈췄다고 다시 들지 않는다"
    assert arm.sent[70] == arm.sent[85] and arm.q["joint2"] == 40.0


def test_restart_does_not_override_a_requested_policy():
    s = PolicySwitch()
    s.attach(["a", "b"], "a")
    s.restart()
    assert s.pending() == "a"
    s.update_param("policy", "b")
    s.restart()
    assert s.pending() == "b"


def test_wrapper_never_resends_a_command_from_before_a_move():
    """리셋·일시정지(수동 조작)로 팔이 옮겨 간 뒤에 옛 명령을 다시 보내면 팔이 되돌아간다."""
    src = code_only((_REPO / "wrapper" / "lerobot_wrapper.py").read_text())
    reset = src[src.index("if _reset_requested:"):src.index("if _paused or _waiting_target:")]
    paused = src[src.index("if _paused or _waiting_target:"):src.index("obs = robot.get_observation()", src.index("if _paused or _waiting_target:"))]
    assert "guard_sent = guard_from = None" in reset and "guard_sent = guard_from = None" in paused
    end = src[src.index("ctrl = ParkingController(robot)") - 400:]
    assert end.index("guard.close()") < end.index("ctrl.run()"), "종료 파킹은 세우지 않는다"


def test_only_a_dead_guard_can_be_dropped_from_the_screen(bus):
    import asyncio

    from app.routers.params import drop_dead_guard

    bus.put_guard(ARM, True, "", "E", ttl_ms=5000)
    with pytest.raises(HTTPException) as e:
        asyncio.run(drop_dead_guard(ARM))
    assert e.value.status_code == 409
    bus.put_guard(ARM, True, "", "E", ttl_ms=20)
    time.sleep(0.05)
    asyncio.run(drop_dead_guard(ARM))
    assert bus.guard(ARM) is None


def test_release_eases_from_where_the_arm_stood_but_not_the_grip():
    sent, goal = {"joint1.pos": 10.0, "gripper.pos": 0.0}, {"joint1.pos": 20.0, "gripper.pos": 80.0}
    assert ease(sent, goal, 0.0) == {"joint1.pos": 10.0, "gripper.pos": 80.0}
    assert 10 < ease(sent, goal, RELEASE_S / 2)["joint1.pos"] < 20
    assert ease(sent, goal, RELEASE_S) == goal
