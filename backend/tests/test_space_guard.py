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


# ── 텔레옵 (services/guarded_writer.py) ──

Q = {f"joint{i}": 0.0 for i in range(1, 7)} | {"gripper": 50.0}


class _Inner:
    def __init__(self):
        self.got, self.closed = [], False

    def publish(self, q):
        self.got.append((time.monotonic(), dict(q)))
        return len(self.got)

    def close(self):
        self.closed = True


@pytest.fixture
def teleop(bus, monkeypatch):
    from app.services import guarded_writer as G

    monkeypatch.setattr(G, "GREET_S", 0.0)
    w = G.GuardedWriter(_Inner(), ARM, dict(Q), bus)
    yield w
    w.close()


def _until(f, s=1.0):
    end = time.monotonic() + s
    while not f() and time.monotonic() < end:
        time.sleep(0.005)
    return f()


def _pull(w, goal, s):
    """30Hz 릴레이처럼 끈다."""
    end = time.monotonic() + s
    while time.monotonic() < end:
        w.publish(goal)
        time.sleep(1 / 30)


def _fastest(got, j="joint1", over=0.1):
    t, x = [a for a, _ in got], [q[j] for _, q in got]
    return max((abs(x[k] - x[i]) / (t[k] - t[i]) for i in range(len(t)) for k in range(i + 1, len(t)) if over <= t[k] - t[i] < 2 * over), default=0.0)


def test_teleop_without_a_watch_passes_every_goal_untouched(teleop, bus):
    far = Q | {"joint1": 80.0}
    teleop.publish(far)
    assert [q for _, q in teleop._inner.got] == [far] and teleop.state() is None
    assert _until(lambda: bus.guard_reader(ARM)) and bus.guard_reader(ARM)["can"] == "slow+hold+walls"


def test_teleop_holds_and_then_walks_to_where_the_leader_went(teleop, bus):
    """세운 동안 사람은 리더를 계속 옮긴다 — 풀리는 순간 그 차이를 한 번에 따라가면 팔이 튄다."""
    bus.put_guard(ARM, True, "팔뚝 ↔ 주변 12mm", "E", ttl_ms=5000)
    assert _until(lambda: teleop.guard.held)
    far = Q | {"joint1": 60.0, "gripper": 0.0}
    _pull(teleop, far, 0.3)
    assert {q["joint1"] for _, q in teleop._inner.got} == {0.0} and {q["gripper"] for _, q in teleop._inner.got} == {50.0}, "쥔 그리퍼째로 선다"
    assert teleop.state()["hold"] and teleop.state()["why"] == "팔뚝 ↔ 주변 12mm"
    for let_go in (lambda: bus.put_guard(ARM, False, "", "E", ttl_ms=5000), lambda: bus.drop_guard(ARM)):      # 풀든 감시를 끄든
        bus.put_guard(ARM, True, "", "E", ttl_ms=5000)
        assert _until(lambda: teleop.guard.held)
        _pull(teleop, far, 0.1)
        n = len(teleop._inner.got)
        let_go()
        _pull(teleop, far, 0.6)
        v = _fastest(teleop._inner.got[n:])
        assert 10 < v < 40, v


def test_teleop_keeps_up_with_the_leader_while_the_watch_says_fine(teleop, bus):
    bus.put_guard(ARM, False, "", "E", ttl_ms=5000)
    assert _until(lambda: teleop.guard.touched)
    t0 = time.monotonic()
    while (x := (time.monotonic() - t0) * 50) < 50:
        teleop.publish(Q | {"joint1": x})
        time.sleep(1 / 30)
    assert abs(teleop._inner.got[-1][1]["joint1"] - x) < 5, "감시가 켜져 있다고 뒤처지면 안 된다"


def test_teleop_slows_by_the_scale_along_a_straight_way(teleop, bus):
    bus.put_guard(ARM, False, "가깝다", "E", ttl_ms=5000, scale=0.4)
    assert _until(lambda: teleop.guard.scale < 1)
    _pull(teleop, Q | {"joint1": 60.0, "joint2": -30.0}, 0.6)
    got = teleop._inner.got
    assert 5 < _fastest(got) < 16
    assert all(abs(q["joint2"] + q["joint1"] / 2) < 1e-6 for _, q in got), "관절을 같은 비율로"
    assert teleop.state() == {"why": "가깝다", "by": "E", "stale": False, "arm": ARM, "hold": False, "scale": 0.4}


def test_sliding_takes_away_only_the_part_that_goes_into_the_wall():
    from piper_bus.guard import slide

    wall = lambda room=0.0, **pull: {"pull": pull, "room": room, "within": 0.25}      # noqa: E731
    go = {"a": 1.0, "b": -1.0}
    assert slide(go, [wall(b=1)], {}) == pytest.approx({"a": 1, "b": 0})
    assert slide({"a": 1.0, "b": 1.0}, [wall(b=1)], {}) == pytest.approx({"a": 1, "b": 1}), "물러나는 것은 그대로"
    assert slide(go, [wall(0.05, b=1)], {})["b"] == pytest.approx(-0.2)
    assert slide(go, [wall(0.05, b=1)], {"b": -0.05})["b"] == pytest.approx(0, abs=1e-3), "잰 뒤로 옮긴 만큼 뺀다"
    assert slide({"a": 0.0, "b": 0.0}, [wall(-0.01, b=1)], {}) == {"a": 0, "b": 0}, "벽이 팔을 밀지는 않는다"
    assert slide(go, [wall(b=1), wall(a=-1)], {}) == pytest.approx({"a": 0, "b": 0}, abs=1e-3), "구석"


def test_teleop_slides_along_a_wall_the_leader_went_into(teleop, bus):
    """벽 속으로 30, 옆으로 30 — 서지 않고 벽 앞에서 옆으로 간다."""
    bus.put_guard(ARM, False, "집게 ↔ 주변 20mm", "E", ttl_ms=5000, walls=[{"pull": {"joint1": -0.005, "joint2": 0.0}, "room": 0.05, "within": 0.25}],
                  at={j: 0.0 for j in Q if j != "gripper"})
    assert _until(lambda: teleop.guard.walls[0])
    _pull(teleop, Q | {"joint1": 30.0, "joint2": 30.0, "gripper": 0.0}, 1.6)
    q = teleop._inner.got[-1][1]
    assert 8 < q["joint1"] <= 10.01 and q["joint2"] == pytest.approx(30) and q["gripper"] == 0.0
    s = teleop.state()
    assert s["hold"] is False and s["scale"] < 0.5 and s["why"] == "집게 ↔ 주변 20mm"
    n = len(teleop._inner.got)
    _pull(teleop, Q, 0.8)                                          # 물러난다
    assert teleop._inner.got[-1][1]["joint1"] == pytest.approx(0, abs=0.01) and _fastest(teleop._inner.got[n:]) < 80


def test_teleop_goes_quiet_with_its_leader_so_the_deadman_still_works(teleop, bus):
    bus.put_guard(ARM, False, "", "E", ttl_ms=5000)
    assert _until(lambda: teleop.guard.touched)
    teleop.publish(Q | {"joint1": 90.0})
    time.sleep(0.5)
    n = len(teleop._inner.got)
    time.sleep(0.2)
    assert len(teleop._inner.got) == n


def test_teleop_stops_when_the_watch_dies_and_closing_never_waits_for_the_bus(teleop, bus, monkeypatch):
    bus.put_guard(ARM, False, "", "E", ttl_ms=60)
    assert _until(lambda: teleop.guard.touched)
    assert _until(lambda: teleop.guard.held) and teleop.state()["stale"]
    monkeypatch.setattr(teleop.guard, "close", lambda: time.sleep(1))
    t0 = time.monotonic()
    teleop.close()
    assert time.monotonic() - t0 < 0.1 and teleop._inner.closed, "E-stop 이 지나는 길이다"


def test_every_teleop_path_goes_through_the_guarded_door():
    for f in ("relay", "jog"):
        src = code_only((_REPO / "backend" / "app" / "services" / f"{f}.py").read_text())
        assert "ActionWriter(" not in src and "open_action_writer(" in src
