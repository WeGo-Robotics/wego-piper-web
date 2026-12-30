"""목표 리더 — 말단 목표를 검사하고, 길을 풀고, 가고, 멈춘다 (feature/llm-direct-control.md §4·§5).

지키는 것 셋: 범위 밖이면 **아무것도 안 움직인다**(자르지 않는다), 못 따라오면 그 자리에 선다,
연 쪽이 죽으면 브라우저가 떠 있어도 선다.
"""

import threading
import time
from dataclasses import replace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services import goal_leader as G
from app.services.estop_bridge import estop_bridge

from piper_robot import kinematics as K
from piper_robot.armmodel import ArmModel

PARKED = {"joint1": 0.0, "joint2": -100.0, "joint3": 100.0, "joint4": 0.0, "joint5": 0.0, "joint6": 0.0, "gripper": 0.0}
#: 위에서 내려다보는 자세 — 집게 중심이 (300, 0, 110)
OVER = {"x": 300, "y": 0, "z": 110, "orient": "down"}


#: 가짜 팔(`arm`)이 카메라를 숨기기 전의 것
REAL_NAMES = G._Cameras.names


def _rad(values):
    return K.norm_to_rad(np.array([[values[j] for j in K.ARM_JOINTS]], float))[0]


@pytest.fixture(scope="module")
def over_q():
    """작업 자세의 관절값 — 접힌 자세에서 실제로 걸어가서 얻는다."""
    m = G.GoalMotion(ArmModel.load("piper"), _rad(PARKED), 0.0)
    _go(m, [{"x": 220, "y": 0, "z": 160, "orient": "down"}, dict(OVER)])
    assert m.outcome == ("ok", "", 2)
    return m.q.copy()


@pytest.fixture
def motion(over_q):
    return G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, floor_cm=-4.0)


def _go(m, specs, follow=lambda goal: dict(goal), limit_s=60.0):
    """팔로워를 흉내 내며 끝까지. 낸 목표를 전부 돌려준다."""
    m.begin(m.plan(specs))
    now, actual, out = 0.0, m.goal(), []
    while m.moving and now < limit_s:
        now += 1 / G.HZ
        out.append(m.step(now, actual))
        actual = follow(out[-1])
    return out


def _reject(m, *specs) -> G.Rejected:
    q, grip = m.q.copy(), m.gripper
    with pytest.raises(G.Rejected) as e:
        m.plan(list(specs))
    assert np.array_equal(m.q, q) and m.gripper == grip and not m.moving, "거절했는데 무언가 바뀌었다"
    return e.value


# ── 거절 — 자르지 않는다 ──

def test_targets_out_of_range_are_refused_with_a_code_and_nothing_moves(motion):
    assert _reject(motion, {"x": 480}).code == "too_far"
    assert _reject(motion, {"x": 520}).code == "out_of_box"
    assert _reject(motion, {"z": 90}, {"z": -5}).code == "out_of_box"
    assert _reject(motion, {"dyaw": 40}).code == "too_far"
    assert _reject(motion, {"x": 310, "dy": 5}).code == "bad_request"
    assert _reject(motion, {}).code == "bad_request"
    assert _reject(motion, {"gripper": 120}).code == "bad_request"
    assert _reject(motion, {"x": float("nan")}).code == "bad_request"
    assert _reject(motion, *[{"dz": 1}] * 5).code == "bad_request"


def test_one_bad_pose_in_the_path_stops_the_whole_path(motion):
    r = _reject(motion, {"y": 60}, {"z": 60}, {"x": 90}, {"z": 110})
    assert (r.at, r.code) == (3, "out_of_box")


def test_the_step_cap_is_measured_from_the_previous_pose(motion):
    assert _reject(motion, {"y": -150}).code == "too_far"
    assert len(motion.plan([{"y": -80}, {"y": -150}])) == 2


def test_looking_down_too_high_says_how_low_it_must_go():
    m = G.GoalMotion(ArmModel.load("piper"), _rad(PARKED), 0.0)
    r = _reject(m, {"x": 225, "y": 0, "z": 200, "orient": "down"})
    assert r.code == "unreachable"
    z = int(r.reason.split("z ")[1].split("mm")[0])
    assert m.plan([{"x": 225, "y": 0, "z": z, "orient": "down"}]), "말해 준 높이로도 못 간다"


def test_the_height_hint_comes_with_an_inherited_direction_too(motion):
    """방향을 안 적고 이어받은 채 올라가도 같은 말을 듣는다. 옆으로 돌린 채여도."""
    for spec in ({"z": 190}, {"z": 190, "yaw": 115}):
        r = _reject(motion, spec)
        assert r.code == "unreachable" and "이하면 닿습니다" in r.reason
        z = int(r.reason.split("z ")[1].split("mm")[0])
        assert 110 <= z < 190 and motion.plan([{**spec, "z": z}])


def test_a_refusal_names_everything_wrong_in_the_path(motion):
    """들고 가는 길 — 하나를 고치면 다음이 걸리는 일이 없게, 한 번 듣고 다 고칠 수 있어야 한다."""
    path = [{"z": 190}, {"x": 340, "y": -80, "z": 190}, {"x": 350, "y": -170, "z": 190}]
    r = _reject(motion, *path)
    assert (r.at, r.code) == (1, "unreachable")
    told = {1: r.reason, **{a["at"]: a["reason"] for a in r.more["also"]}}
    assert set(told) == {1, 2, 3} and {a["code"] for a in r.more["also"]} == {"unreachable"}
    motion.plan([{**p, "z": int(told[i].split("z ")[1].split("mm")[0])} for i, p in enumerate(path, 1)])


def test_a_refusal_also_says_the_other_things_wrong_with_that_pose(motion):
    r = _reject(motion, {"z": 30}, {"z": 190}, {"gripper": 0}, {"x": 600})
    assert (r.at, r.code) == (2, "too_far")
    assert [(a["at"], a["code"]) for a in r.more["also"]] == [(2, "unreachable"), (4, "out_of_box")]


def test_one_thing_wrong_says_nothing_more(motion):
    assert "also" not in _reject(motion, {"y": 60}, {"x": 90}, {"x": 300, "far": True}).more
    assert "also" not in _reject(motion, {"y": -150}).more


def test_looking_down_can_be_turned_in_the_same_pose(motion):
    """`yaw` 는 자세에서 읽히는 그 값이다 — 기운 것은 그대로 두고 수직 축만 돈다."""
    base = motion.fk(motion.q)
    plain = G.pose_dict(motion.target({"orient": "down"}, base, 1))
    assert round(plain["yaw"]) == 93, "도구 설명에 적힌 숫자다 (mcp.py MOVE_DESCRIPTION)"
    T = motion.target({"orient": "down", "yaw": 123}, base, 1)
    assert G.pose_dict(T) == {**plain, "yaw": 123.0}
    assert G.step_size(motion.target({"orient": "down", "yaw": plain["yaw"]}, base, 1), motion.target({"orient": "down"}, base, 1))[1] < 0.1
    assert motion.plan([{"orient": "down", "yaw": 120}])
    for bad in ({"orient": "down", "dyaw": 10}, {"orient": "down", "yaw": 100, "roll": 180}, {"orient": "demo1", "yaw": 100}):
        assert _reject(motion, bad).code == "bad_request"


def test_a_written_turn_keeps_the_angle_cap_once_looking_down(motion):
    r = _reject(motion, {"orient": "down", "yaw": 140})
    assert r.code == "too_far" and "far 로" in r.reason
    assert motion.plan([{"orient": "down", "yaw": 140, "far": True}]), "말해 준 대로 했는데 안 된다"
    folded = G.GoalMotion(ArmModel.load("piper"), _rad(PARKED), 0.0, floor_cm=-1.5)
    [leg] = folded.plan([{"x": 220, "y": 0, "z": 120, "orient": "down", "yaw": 140, "far": True}])
    assert G.pose_dict(folded.fk(leg.q[-1]))["yaw"] == pytest.approx(140, abs=1.5), "접힌 팔에서는 한 번에 간다"


def test_an_angle_the_wrist_cannot_make_comes_back_half_a_turn_away():
    m = G.GoalMotion(ArmModel.load("piper"), _rad(PARKED), 0.0, floor_cm=-1.5)
    spec = {"x": 220, "y": 0, "z": 120, "orient": "down", "yaw": -37, "far": True}
    r = _reject(m, spec)
    assert r.code == "unreachable" and "yaw 143 " in r.reason
    z = int(r.reason.split("z ")[1].split("mm")[0])
    assert z <= 120 and m.plan([{**spec, "yaw": 143, "z": z}])


def test_the_floor_is_checked_along_the_way(over_q):
    m = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, floor_cm=5.0)
    r = _reject(m, {"z": 105}, {"z": 80})
    assert r.code == "floor"


def test_the_floor_refusal_says_how_much_higher(motion):
    r = _reject(motion, {"z": 60}, {"z": 15})
    up = int(r.reason.split("집게를 ")[1].split("mm")[0])
    assert (r.code, r.at) == ("floor", 2) and len(motion.plan([{"z": 60}, {"z": 15 + up}])) == 2
    assert 5 <= up <= 20, "시뮬에서 40mm 큐브를 쥘 수 있는 높이여야 한다"


def test_the_lowest_looking_down_height_is_true_everywhere(motion):
    """모델에게 말해 주는 숫자다(`down_min_z_mm`). 그 높이는 어디서나 되고, 조금만 낮아도 안 된다."""
    z = motion.down_min_z()
    assert 20 <= z <= 35, "시뮬에서 40mm 큐브를 쥘 수 있는 높이여야 한다"
    for x, y in ((230, 0), (300, 90), (380, 0), (300, -90)):
        above = {"x": x, "y": y, "z": 90, "orient": "down"}
        assert motion.plan([above, {"z": z}])
        r = _reject(motion, above, {"z": z - 3})
        assert (r.code, r.at) == ("floor", 2)
    motion.floor_cm = None
    assert motion.down_min_z() is None


@pytest.mark.parametrize("follower, tip", [("sim_follower1", 90.0), ("can1", 145.0)])
def test_the_tool_point_is_the_fingertip_of_that_arm(over_q, follower, tip):
    """시뮬 그리퍼는 90mm, 실물은 145mm 다. 같은 관절이면 link6 은 같고 집게 중심만 다르다."""
    model = ArmModel.load("piper")
    tool, boxes = G.tool_for(follower, model), G.boxes_for(follower, model)
    m = G.GoalMotion(model, over_q, 0.0, tool=tool, boxes=boxes, floor_cm=-4.0)
    assert np.linalg.norm(m.fk(over_q)[:3, 3] - model.fk(over_q)[:3, 3]) * 1000 == pytest.approx(tip)
    assert m.space()["tip_mm"] == tip and set(m.space()["boxes_mm"]) == {"down", "slanted", "any"}


def test_an_external_gripper_already_ends_at_its_own_centre():
    class Held:
        tool = object()
    tool, boxes = G.tool_for("can1", Held()), G.boxes_for("can1", Held())
    assert np.array_equal(tool, np.eye(4)) and boxes == {}, "실물 값을 또 더하면 두 번 더하는 것이다"


@pytest.mark.parametrize("follower, floor", [("sim_follower1", -4.0), ("can1", 0.0)])
def test_everywhere_in_the_looking_down_box_is_reached(follower, floor):
    """모델에게 말해 주는 상자다(`boxes_mm`). 모서리까지 `orient="down"` 과 말해 준 yaw 로 닿아야 한다."""
    model = ArmModel.load("piper")
    tool, boxes = G.tool_for(follower, model), G.boxes_for(follower, model)
    m = G.GoalMotion(model, _rad(PARKED), 0.0, tool=tool, boxes=boxes, floor_cm=floor)
    b = m.space()["boxes_mm"]["down"]
    for x in np.linspace(*b["x"], 4):
        for y in np.linspace(*b["y"], 7):
            for z in b["z"]:
                T = np.eye(4)
                T[:3, :3], T[:3, 3] = m.down(G.DOWN_YAWS["left" if y > 0 else "right"]), np.array([x, y, z]) / 1000
                sol = m.model.ik_far(T @ m.tool_inv, m.q)
                assert sol.ok, f"({x:.0f}, {y:.0f}, {z:.0f}) 에 못 닿는다"
                assert m.full.lowest_z(sol.q) * 100 >= m.floor_cm


def test_a_high_floor_raises_the_boxes(over_q):
    low = lambda cm: G.GoalMotion(ArmModel.load("piper"), over_q, 0.0, tool=G.REAL_TOOL, boxes=G.REAL_BOXES,   # noqa: E731
                                  floor_cm=cm).space()
    assert {b["z"][0] for b in low(0.0)["boxes_mm"].values()} == {13.0}
    high = low(3.0)
    assert {b["z"][0] for b in high["boxes_mm"].values()} == {high["down_min_z_mm"]} and high["down_min_z_mm"] > 30
    assert G.REAL_BOXES["down"]["z"][0] == 13.0, "상수를 고쳐 쓰면 다음 세션이 틀린다"


def test_outside_the_box_only_the_way_back_is_open(over_q, monkeypatch):
    m = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0)
    monkeypatch.setattr(m, "box", type(m.box)(x=(350.0, 500.0)))
    assert _reject(m, {"x": 280}).code == "out_of_box"
    assert m.plan([{"x": 330}]), "돌아오는 쪽까지 막으면 못 빠져나온다"


# ── 가는 길 ──

def test_from_the_folded_pose_it_can_get_to_looking_down():
    """파킹 자세는 손목이 1축 위라 직선으로는 첫 걸음부터 안 풀린다 — 관절 길로 넘어가야 한다."""
    m = G.GoalMotion(ArmModel.load("piper"), _rad(PARKED), 0.0, floor_cm=-1.5)
    base, T = m.fk(m.q), m.target({"x": 220, "y": 0, "z": 160, "orient": "down"}, m.fk(m.q), 1)
    assert m._straight(m.q, base, T, *G.step_size(base, T)) is None
    _go(m, [{"x": 220, "y": 0, "z": 160, "orient": "down"}])
    p = m.report()["pose"]
    assert m.outcome[0] == "ok" and (p["x"], p["y"], p["z"]) == pytest.approx((220, 0, 160), abs=1.0)


def test_the_gripper_centre_keeps_to_the_speed_limit_and_the_line(motion):
    goals = _go(motion, [{"x": 340, "y": 80}])
    pts = np.array([motion.fk(_rad(g))[:3, 3] * 1000 for g in goals])
    assert np.linalg.norm(np.diff(pts, axis=0), axis=1).max() * G.HZ <= motion.limits.speed_mm * 1.05
    d = np.array([40, 80, 0]) / np.hypot(40, 80)
    off = (pts - [300, 0, 110]) - np.outer((pts - [300, 0, 110]) @ d, d)
    assert np.linalg.norm(off, axis=1).max() < 1.0, "직선에서 벗어난다"
    assert all(abs(g[j]) <= 100.0 + 1e-6 for g in goals for j in K.ARM_JOINTS), "명령할 수 없는 관절값을 냈다"


def test_the_gripper_moves_only_after_arriving_and_closes_over_two_seconds(motion):
    goals = _go(motion, [{"z": 30, "gripper": 0}, {"z": 110}])
    shut = next(i for i, g in enumerate(goals) if g["gripper"] < 100)
    assert motion.fk(_rad(goals[shut]))[2, 3] * 1000 == pytest.approx(30, abs=1.0)
    closed = next(i for i, g in enumerate(goals) if g["gripper"] == 0)
    assert (closed - shut) / G.HZ == pytest.approx(2.0, abs=0.1)
    assert motion.fk(_rad(goals[closed]))[2, 3] * 1000 == pytest.approx(30, abs=1.0), "다 닫기 전에 올라갔다"


def test_holding_is_the_gap_left_when_told_to_close(motion):
    grab = lambda g: {**g, "gripper": max(g["gripper"], 55.0)}      # 물건이 끼어 55 에서 멈춘다
    _go(motion, [{"gripper": 0}], grab)
    assert motion.report()["gripper"] == {"commanded": 0.0, "opening_mm": 37.4, "holding": True}
    _go(motion, [{"gripper": 100}]); _go(motion, [{"gripper": 0}])
    assert motion.report()["gripper"]["holding"] is False


def test_an_arm_that_does_not_follow_stops_where_it_is_and_drops_the_rest(motion):
    stuck = motion.goal()
    _go(motion, [{"y": 80}, {"y": 150}], lambda g: dict(stuck))
    code, _why, at = motion.outcome
    assert (code, at, motion.done) == ("tracking", 1, 0)
    assert np.allclose(motion.q, _rad(stuck), atol=1e-3), "목표를 실제 자리로 당기지 않으면 막힌 것을 계속 민다"


def test_silence_from_the_arm_is_not_arrival(motion):
    _go(motion, [{"y": 80}], lambda g: None)
    assert motion.outcome[0] == "tracking"


# ── 세션 ──

class _Relays:
    def __init__(self):
        self.live = {}

    def start(self, leader, follower, *a):
        self.live[leader] = type("R", (), {"follower": follower})

    def by_leader(self, leader):
        return self.live.get(leader)

    def stop(self, follower=None):
        self.live = {k: v for k, v in self.live.items() if follower and v.follower != follower}


FOLLOWER = "sim_goaltest"


# ── 먼 이동과 사람이 쓴 방향 (feature/ai-ik-solver.md §6 의 2단계) ──

@pytest.fixture(scope="module")
def human():
    """시연이 자주 있었던 자세 중 작업 공간 안의 것들."""
    m = ArmModel.load("piper")
    g = G.GoalMotion(m, m.home(), 0.0)
    top = m.prior.anchors[np.argsort(-m.prior.counts)]
    return [q for q in top[:400] if g.box.contains(*(g.fk(q)[:3, 3] * 1000))[0]]


def _pairs(human, n):
    rng, g, out = np.random.default_rng(3), G.GoalMotion(ArmModel.load("piper"), human[0], 0.0, floor_cm=-4.0), []
    while len(out) < n:
        a, b = (human[i] for i in rng.integers(len(human), size=2))
        if G.step_size(g.fk(a), g.fk(b))[0] > 150:
            out.append((a, g.fk(b)))
    return out


def test_a_far_move_has_to_be_asked_for(human):
    a, T = _pairs(human, 1)[0]
    m = G.GoalMotion(ArmModel.load("piper"), a, 0.0, floor_cm=-4.0)
    assert _reject(m, G.pose_dict(T)).code == "too_far"
    assert _reject(m, {**G.pose_dict(T), "far": False}).code == "too_far"
    assert _reject(m, {"x": 900, "far": True}).code == "out_of_box"
    assert _reject(m, {"far": True}).code == "bad_request"
    assert m.plan([{**G.pose_dict(T), "far": True}])


def test_far_moves_reach_where_people_went_and_keep_every_other_guard(human):
    m, via, fast = ArmModel.load("piper"), [], []
    for a, T in _pairs(human, 30):
        g = G.GoalMotion(m, a, 0.0, floor_cm=-4.0)
        [leg] = g.plan([{**G.pose_dict(T), "far": True}])
        via.append(leg.via)
        pts = np.array([g.fk(q)[:3, 3] * 1000 for q in leg.q])
        assert np.linalg.norm(pts[-1] - T[:3, 3] * 1000) < 1.0
        speed = np.linalg.norm(np.diff(pts, axis=0), axis=1).max() * G.HZ
        assert speed <= g.limits.far_speed_mm * 1.05
        fast.append(speed > g.limits.speed_mm * 1.05)
        assert max(g.box.excursion(*p) for p in pts) <= max(g.box.excursion(*pts[0]), 0) + G.BULGE_MM
        assert leg.via != "joint" or leg.note, "길 모델을 못 쓴 까닭이 없다"
    assert sum(fast) > 25, "먼 이동이 가까운 이동의 빠르기로 간다"
    from piper_robot import goaltraj
    if goaltraj.load("piper") is not None:
        assert via.count("demo") >= 27, via


def test_without_the_path_model_far_moves_still_go_and_say_so(human, monkeypatch):
    monkeypatch.setattr("piper_robot.goaltraj.load", lambda name: None)
    a, T = _pairs(human, 1)[0]
    [leg] = G.GoalMotion(ArmModel.load("piper"), a, 0.0, floor_cm=-4.0).plan([{**G.pose_dict(T), "far": True}])
    assert (leg.via, leg.note) == ("joint", "길 모델이 없습니다")


def test_far_changes_nothing_within_one_step(motion):
    [a], [b] = motion.plan([{"x": 340, "y": 60}]), motion.plan([{"x": 340, "y": 60, "far": True}])
    assert a.via == b.via == "line" and np.array_equal(a.q, b.q)


def test_human_directions_are_named_and_reachable(motion):
    T = motion.target({"x": 330, "y": 80, "z": 200}, motion.fk(motion.q), 1)
    found = [i for i, _ in motion.orients(T)]
    assert [i["orient"] for i in found] == [f"demo{n}" for n in range(1, len(found) + 1)] and found
    assert [i["used"] for i in found] == sorted((i["used"] for i in found), reverse=True)
    for i in found:
        [leg] = motion.plan([{"x": 330, "y": 80, "z": 200, "orient": i["orient"], "far": True}])
        assert {k: G.pose_dict(leg.T)[k] for k in ("roll", "pitch", "yaw")} == {k: i[k] for k in ("roll", "pitch", "yaw")}
    assert _reject(motion, {"dz": 5, "orient": "demo9"}).code == "bad_request"


def test_an_unreachable_direction_comes_back_with_the_ones_that_reach(motion):
    r = _reject(motion, {"x": 300, "y": 0, "z": 200, "orient": "down"})
    assert r.code == "unreachable" and r.more["orients"], "아래를 볼 수 없는 높이인데 대신할 방향을 안 준다"
    motion.plan([{"x": 300, "y": 0, "z": 200, "orient": r.more["orients"][0]["orient"]}])


@pytest.fixture
def arm(over_q, monkeypatch, tmp_path):
    """상태를 발행하는 가짜 시뮬 팔 — 가상 리더가 내는 목표를 그대로 따라간다."""
    from piper_shm import arm as shm_arm

    relays = _Relays()
    monkeypatch.setattr("app.services.relay.relays", relays)
    monkeypatch.setattr("app.services.robot_manager._call", lambda *a, **k: None)
    monkeypatch.setattr("app.services.end_effector.get", lambda iface: None)
    monkeypatch.setattr(settings, "log_dir", tmp_path)
    monkeypatch.setattr(G._Cameras, "names", lambda self: [])
    synced = []
    monkeypatch.setattr(estop_bridge, "sync_activities", lambda: synced.append(G.goal_leaders.is_running))
    monkeypatch.setattr(estop_bridge, "_bus", None)
    from app.services.relay import _norm_from_rad

    now = {**_norm_from_rad(over_q), "gripper": 100.0}
    w = shm_arm.StateWriter(FOLLOWER)
    w.publish(now)
    stop = threading.Event()

    def run():
        r = None
        while not stop.wait(1 / 60):
            if relays.by_leader(G.leader_name(FOLLOWER)):
                try:
                    r = r or shm_arm.StateReader(G.leader_name(FOLLOWER))
                    now.update(r.read()["values"])
                except Exception:
                    r = None
            w.publish(now)
        if r:
            r.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    yield type("Arm", (), {"relays": relays, "synced": synced, "values": now})
    G.goal_leaders.close()
    G.goal_leaders._sessions.clear()
    stop.set(); t.join(1); w.close()


@pytest.fixture
def beating():
    """외부 박동을 대신 보낸다. `stop()` 이 에이전트의 죽음이다."""
    ev = threading.Event()

    def run():
        while not ev.wait(0.1):
            estop_bridge.heartbeat(external=True)

    threading.Thread(target=run, daemon=True).start()
    yield ev
    ev.set()


def _wait(cond, timeout=6.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_a_session_moves_reports_and_leaves_a_journal_without_pictures(arm, beating, tmp_path):
    st = G.goal_leaders.start(FOLLOWER, "external")
    assert st["pose"]["x"] == pytest.approx(300, abs=1) and arm.synced[-1] is True, "감시를 켜지 않았다"
    s = G.goal_leaders.get(None, "external")
    no = s.move([{"z": 90}, {"x": 700}])
    assert (no["ok"], no["code"], no["at"], no["done"]) == (False, "out_of_box", 2, 0)
    ok = s.move([{"y": 20, "gripper": 0}])
    assert ok["ok"] and ok["pose"]["y"] == pytest.approx(20, abs=1) and ok["moves_left"] == G.MAX_MOVES - 1
    assert "images" in ok and "jpeg" not in (tmp_path / "motion_sessions" / f"{s.id}.jsonl").read_text()
    done = G.goal_leaders.close(owner="external")
    assert done[0]["summary"] | {"seconds": 0} == {"moves": 1, "seconds": 0, "rejected": {"out_of_box": 1},
                                                   "paths": {"line": 1}, "empty_grasps": 1, "stops": 0}
    assert arm.synced[-1] is False and not arm.relays.live
    [row] = G.sessions_log()
    assert row["summary"]["moves"] == 1 and [c["code"] for c in G.session_calls(row["id"])] == ["out_of_box", "ok"]
    assert G.session_calls("../secrets") is None


def test_answers_say_which_path_was_taken_and_what_reaches_instead(arm, beating):
    G.goal_leaders.start(FOLLOWER, "external")
    s = G.goal_leaders.get(None, "external")
    no = s.move([{"z": 200, "orient": "down"}], look=False)
    assert no["code"] == "unreachable" and no["orients"][0]["orient"] == "demo1"
    ok = s.move([{"z": 130}, {"gripper": 40}], look=False)
    assert ok["via"] == ["line", ""] and "note" not in ok and s.summary()["paths"] == {"line": 1}
    assert s.calls[-1]["via"] == ["line", ""] and s.calls[-2]["orients"]
    assert isinstance(G.goal_leaders.status()["path_model"], bool)


def test_the_arm_stops_when_the_agent_dies_even_if_a_browser_is_open(arm, beating, monkeypatch):
    monkeypatch.setattr(settings, "estop_timeout_ms", 500)
    G.goal_leaders.start(FOLLOWER, "external")
    s = G.goal_leaders.get(None, "external")
    got = {}
    t = threading.Thread(target=lambda: got.update(s.move([{"y": 80}, {"y": 0}, {"y": 80}, {"y": 0}], look=False)))
    t.start()
    assert _wait(lambda: s.motion.moving)
    beating.set()                                        # 에이전트가 죽는다
    t0 = time.monotonic()
    browser = threading.Event()
    threading.Thread(target=lambda: [estop_bridge.heartbeat({"via": "ws"}) for _ in iter(lambda: browser.wait(0.1), True)],
                     daemon=True).start()
    t.join(5)
    browser.set()
    assert got["code"] == "heartbeat" and time.monotonic() - t0 < 1.0
    assert _wait(lambda: not s.running, 2.0) and "heartbeat" in s.ended


def test_a_session_closed_by_a_person_says_so_to_the_next_call(arm, beating):
    G.goal_leaders.start(FOLLOWER, "external")
    s = G.goal_leaders.get(None, "external")
    got = {}
    t = threading.Thread(target=lambda: got.update(s.move([{"y": 90}], look=False)))
    t.start()
    assert _wait(lambda: s.motion.moving)
    G.goal_leaders.close(why="사람이 화면에서 닫았다")
    t.join(3)
    assert got["code"] == "closed" and "사람이" in got["reason"]
    with pytest.raises(G.GoalError, match="사람이 화면에서 닫았다"):
        G.goal_leaders.get(None, "external")


def test_a_closed_session_lets_go_of_the_cameras(arm, beating, monkeypatch):
    """세션은 카메라의 **소비자**다. 안 놓으면 그 카메라는 영원히 안 닫힌다."""
    import piper_shm

    class Sub:
        orphaned, closed = False, 0

        def __init__(self, name):
            pass

        def wall_ns(self):
            return time.time_ns()

        def count(self):
            return 9

        def close(self):
            Sub.closed += 1

    monkeypatch.setattr(piper_shm, "Subscriber", Sub)
    monkeypatch.setattr(G._Cameras, "names", lambda self: ["sim_top", "sim_front"])
    G.goal_leaders.start(FOLLOWER, "internal")
    s = G.goal_leaders.get(None, "internal")
    assert _wait(lambda: len(s.cameras._subs) == 2)
    G.goal_leaders.stop()
    assert Sub.closed == 2 and not s.cameras._subs


def test_a_picture_left_by_a_scan_is_not_a_camera(tmp_path, monkeypatch):
    """스캔은 썸네일 한 장을 shm 에 남긴다. 연결한 적 없는 카메라의 그 화면이 `look` 에 섞여 나갔다(2026-12-22)."""
    from piper_shm import Publisher
    from piper_shm import segment as S

    monkeypatch.setattr(S, "SHM_DIR", tmp_path)
    img = np.zeros((48, 64, 3), np.uint8)
    pubs = {n: Publisher(n, 64, 48) for n in ("sim_top", "sim_front", "sim_wrist")}
    pubs["sim_front"].publish(img)                                   # 방금 스캔했다 — 나이로는 못 가른다
    for _ in range(5):
        pubs["sim_wrist"].publish(img, time.time_ns() - 60 * 10**9)   # 데몬이 죽으며 남긴 것
        pubs["sim_top"].publish(img)
    cams = G._Cameras(FOLLOWER)
    try:
        assert [s["camera"] for s in cams.shots(None, 768, 0)] == ["sim_top"] == cams.live()
        pubs["sim_front"].publish(img)                               # 연결하면 이어서 찍힌다
        pubs["sim_top"].publish(img, time.time_ns() - 60 * 10**9)     # 보던 것이 멎으면 놓지 않고 나이로 말한다
        got = {s["camera"]: s["age_s"] for s in cams.shots(None, 768, 0)}
        assert set(got) == {"sim_top", "sim_front"} and got["sim_top"] > 50
    finally:
        cams.close()
        for p in pubs.values():
            p.close()


def _eye(x: float) -> dict:
    """(x, 0, 0.5) 에서 똑바로 내려다보는 카메라. 화면 오른쪽이 +x, 위가 +y."""
    return {"pos": [x, 0.0, 0.5], "mat": [1, 0, 0, 0, 1, 0, 0, 0, 1], "fovy": 90.0}


def _flat(x: float, z: float):
    """`_eye(x)` 와 같은 자리에서 본, 높이 `z` 의 평평한 면."""
    from app.services import sight

    T = np.diag([1.0, -1.0, -1.0, 1.0])
    T[:3, 3] = x, 0.0, 0.5
    return sight.Depth(np.full((100, 100), 0.5 - z), 50, 50, 49.5, 49.5, T)


def test_a_point_is_measured_from_where_the_camera_was_when_it_saw_it(arm, beating, monkeypatch, tmp_path):
    """손목 카메라는 팔과 같이 움직인다. 화면을 준 뒤에 팔이 갔어도 그 화면의 화소는 그때의 자세로 재야 맞다."""
    from piper_shm import Publisher
    from piper_shm import segment as S

    monkeypatch.setattr(S, "SHM_DIR", tmp_path)      # 이름이 진짜 시뮬 카메라의 것이다 — 안 가르면 떠 있는 simd 의 것을 덮는다
    pubs = {n: Publisher(n, 100, 100) for n in ("sim_top", "sim_wrist")}
    stop, frozen = threading.Event(), set()

    def film():
        while not stop.wait(0.02):
            for n, p in pubs.items():
                if n not in frozen:
                    p.publish(np.zeros((100, 100, 3), np.uint8))

    t = threading.Thread(target=film, daemon=True)
    t.start()
    now = {"sim_top": _eye(0.0), "sim_wrist": _eye(0.3)}
    deep = {"sim_wrist": _flat(0.3, 0.1)}              # 카메라에서 40cm 앞에 평평한 것 — 높이 100mm
    monkeypatch.setattr(G, "camera_views", lambda follower: dict(now))
    monkeypatch.setattr(G, "camera_depth", lambda follower, n, view, after: deep.get(n, "깊이가 없습니다"))
    monkeypatch.setattr(G._Cameras, "names", lambda self: list(pubs))
    try:
        G.goal_leaders.start(FOLLOWER, "internal")
        s = G.goal_leaders.get(None, "internal")
        assert s.locate("sim_wrist", 50, 50)["code"] == "no_view", "보여 준 적 없는 화면을 쟀다"
        assert _wait(lambda: len(s.look()["images"]) == 2)
        now["sim_wrist"] = _eye(0.9)                    # 화면을 준 뒤에 팔이 움직였다
        deep["sim_wrist"] = _flat(0.9, 0.3)
        read = s.locate("sim_wrist", 75, 50)
        assert (read["source"], read["x"], read["z"]) == ("depth", 500, 100), "높이를 안 주면 그 화면과 같이 든 깊이로 읽는다"
        no = s.locate("sim_top", 50, 50)
        assert no["code"] == "no_depth" and "깊이가 없습니다" in no["reason"] and "x" not in no, "못 읽은 높이를 지어냈다"
        got = s.locate("sim_wrist", 50, 50, z=0)
        assert got["ok"] and (got["x"], got["y"], got["z"]) == (300, 0, 0)
        # (0.2, 0, 0.1) 이 두 화면에 찍히는 곳
        two = s.locate("sim_top", 75, 50, cam2="sim_wrist", u2=37.5, v2=50)
        assert (two["source"], two["x"], two["z"], two["gap_mm"]) == ("two_view", 200, 100, 0)
        for bad in ({"cam": "sim_top", "u": 101, "v": 5}, {"cam": "sim_top", "u": 5, "v": 5, "cam2": "sim_top", "u2": 5, "v2": 5},
                    {"cam": "sim_top", "u": 5, "v": 5, "cam2": "sim_wrist"}):
            assert s.locate(**bad)["code"] == "bad_request"
        lens = {"width": 1000, "height": 1000, "fx": 500.0, "fy": 500.0, "cx": 400.0, "cy": 500.0}
        now["sim_top"] = {k: v for k, v in _eye(0.0).items() if k != "fovy"} | {"lens": lens}      # 실물의 모양 — 화면은 줄어서 나간다
        assert _wait(lambda: len(s.look()["images"]) == 2)
        assert (s.locate("sim_top", 40, 50, z=0)["x"], s.locate("sim_top", 50, 50, z=0)["x"]) == (0, 100)
        now["sim_top"]["lens"] = lens | {"height": 500}
        s.look()
        cut = s.locate("sim_top", 50, 50)
        assert cut["code"] == "no_view" and "비율" in cut["reason"], "잘린 화면을 쟀다"
        assert s.moves == 0 and s.summary()["rejected"] == {}, "재기는 동작이 아니다"
        assert [c["found"]["x"] for c in s.calls if c["call"] == "locate" and c["code"] == "ok"] == [500, 300, 200, 0, 100]
        frozen.add("sim_wrist")
        s.look()
        assert "멎어" in s.locate("sim_wrist", 50, 50)["reason"], "멎은 화면은 언제의 자세인지 모른다"
        now.clear()
        s.look(["sim_top"])
        assert s.locate("sim_top", 50, 50)["code"] == "no_view", "자세를 모르는 카메라(실물)로는 안 잰다"
    finally:
        stop.set()
        t.join(1)
        G.goal_leaders.close()
        for p in pubs.values():
            p.close()


def test_the_budget_closes_the_session(arm, beating, monkeypatch):
    monkeypatch.setattr(G, "MAX_MOVES", 2)
    G.goal_leaders.start(FOLLOWER, "external")
    s = G.goal_leaders.get(None, "external")
    assert s.move([{"z": 105}, {"z": 100}, {"z": 105}], look=False)["code"] == "budget"
    assert s.move([{"z": 108}, {"z": 110}], look=False)["ok"]
    assert not s.running and "예산" in s.ended


def test_one_side_cannot_drive_what_the_other_opened(arm, beating):
    G.goal_leaders.start(FOLLOWER, "external")
    with pytest.raises(G.GoalError):
        G.goal_leaders.get(FOLLOWER, "web")
    with pytest.raises(G.GoalError, match="이미"):
        G.goal_leaders.start(FOLLOWER, "web")


def test_estop_closes_goal_sessions(arm, beating):
    import asyncio

    from app.services import exclusivity as ex

    G.goal_leaders.start(FOLLOWER, "external")
    asyncio.run(ex._stop_teleop())
    assert not G.goal_leaders.is_running


def test_real_arms_stay_shut_unless_a_person_opened_the_gate(monkeypatch):
    for value in ("off", "sim"):
        monkeypatch.setattr(settings, "ext_motion", value)
        with pytest.raises(G.GoalError, match="PIPER_EXT_MOTION=on"):
            G.goal_leaders.start("can0", "web")


def test_a_running_session_arms_the_watchdog(monkeypatch):
    """PID 가 없어도 감시를 켠다 — 안 그러면 에이전트가 죽어도 estopd 는 아무것도 안 본다."""
    class Bus:
        armed = None
        def set_activity_pid(self, *a): pass
        def set_armed(self, v, hold=False): self.armed, self.hold = v, hold
        def beat(self): pass

    bus = Bus()
    monkeypatch.setattr(estop_bridge, "_bus", bus)
    monkeypatch.setattr(type(G.goal_leaders), "is_running", property(lambda self: True))
    estop_bridge.sync_activities()
    assert bus.armed is True and bus.hold is True          # 끊겨도 세워 둔 팔의 힘은 남긴다
    from app.services import estop_bridge as E
    monkeypatch.setattr(E, "_pid_of", lambda activity: 1234)
    estop_bridge.sync_activities()
    assert bus.armed is True and bus.hold is False         # 다른 것도 돌면 예전대로 끊는다


def test_a_held_stop_closes_the_session_and_says_the_arm_is_holding(arm, beating, monkeypatch):
    class Bus:
        def last_estop(self): return {"at": time.time() + 1, "reason": "heartbeat_timeout", "hold": True}
        def __getattr__(self, _): return lambda *a, **k: None

    G.goal_leaders.start(FOLLOWER, "external")
    s = G.goal_leaders.get(None, "external")
    monkeypatch.setattr(estop_bridge, "_bus", Bus())
    assert _wait(lambda: not s.running, 2.0) and "그 자리에 있다" in s.ended


# ── 문 ──

TOKEN = "goal-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
EXT = "/api/ext/v1/motion"


@pytest.fixture
def ext(monkeypatch):
    monkeypatch.setattr(settings, "api_token", TOKEN)
    monkeypatch.setattr(settings, "ext_motion", "off")
    return TestClient(app)


def test_the_gate_is_closed_by_default_and_says_who_opens_it(ext):
    r = ext.post(f"{EXT}/start", headers=AUTH, json={"follower": FOLLOWER})
    assert r.status_code == 403 and "PIPER_EXT_MOTION" in r.json()["detail"]
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"z": 100}).status_code == 403
    assert ext.get(f"{EXT}/look", headers=AUTH).status_code == 403
    # 보는 것과 세우는 것은 문과 무관하다
    assert ext.get(f"{EXT}/status", headers=AUTH).json()["gate"]["open"] is False
    assert ext.post(f"{EXT}/stop", headers=AUTH).status_code == 200
    assert ext.post(f"{EXT}/start").status_code == 401


@pytest.mark.parametrize("value,opened", [("sim", True), ("on", True), ("SIM ", True), ("off", False), ("", False), ("yes", False)])
def test_only_known_values_open_the_gate_and_only_on_opens_real_arms(ext, monkeypatch, value, opened):
    monkeypatch.setattr(settings, "ext_motion", value)
    monkeypatch.setattr("app.services.auth.enabled", lambda: False)
    assert G.gate()["open"] is opened and G.gate()["real"] is (value == "on")
    r = ext.post(f"{EXT}/start", headers=AUTH, json={"follower": "can0"})
    assert r.status_code == (409 if opened else 403)


def test_the_external_door_drives_and_the_page_can_close_it(arm, ext, beating, monkeypatch):
    monkeypatch.setattr(settings, "ext_motion", "sim")
    st = ext.post(f"{EXT}/start", headers=AUTH, json={"follower": FOLLOWER})
    assert st.status_code == 200, st.text
    r = ext.post(f"{EXT}/move", headers=AUTH, json={"path": [{"z": 100}, {"z": 100, "x": 20}], "look": False}).json()
    assert (r["code"], r["at"]) == ("out_of_box", 2)
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"z": 105, "look": False}).json()["ok"]
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"z": 105, "path": []}).status_code == 400
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"q": 1}).status_code == 422
    page = ext.get("/api/leader/goal/status").json()["sessions"][0]
    assert page["owner"] == "external" and [c["code"] for c in page["calls"]] == [r["code"], "ok"]
    assert ext.post("/api/leader/goal/stop", json={"follower": FOLLOWER}).json()["stopped"]
    gone = ext.post(f"{EXT}/move", headers=AUTH, json={"z": 110})
    assert gone.status_code == 409 and "사람이 화면에서 닫았다" in gone.json()["detail"]


# ── 조작판 — 안 기다리는 걸음과 멈춤 (§4-1·§4-4) ──

def _web(arm):
    G.goal_leaders.start(FOLLOWER, "web")
    return G.goal_leaders.get(None, "web")


def _last(s):
    return s.status()["calls"][-1]


def test_a_click_does_not_wait_and_its_record_fills_in_later(arm, beating, tmp_path):
    s = _web(arm)
    t0 = time.monotonic()
    out = s.push({"dy": 50})
    assert out["ok"] and out["code"] == "going" and time.monotonic() - t0 < 0.5
    assert _last(s)["code"] == "going" and s.status()["ahead"]["mm"] > 20
    assert _wait(lambda: _last(s)["code"] == "ok") and _last(s)["pose"]["y"] == pytest.approx(50, abs=2)
    assert s.moves == 1 and s.status()["ahead"]["mm"] == 0
    G.goal_leaders.close()
    assert [c["code"] for c in G.session_calls(s.id)] == ["ok"], "저널에는 끝난 줄 하나만 남는다"


def test_fast_clicks_stack_up_to_one_step_and_no_further(arm, beating):
    s = _web(arm)
    codes = [s.push({"dy": 20})["code"] for _ in range(12)]
    going = codes.count("going")
    assert going >= 2 and "busy" in codes, codes
    # 받은 것은 전부 간다 — 더도 덜도 아니다
    assert _wait(lambda: s.status()["state"] == "still" and s.moves == going, 12)
    assert s.motion.report()["pose"]["y"] == pytest.approx(20 * going, abs=2)


def test_the_stack_is_measured_along_the_way_not_as_the_crow_flies(motion):
    """갔다 오는 걸음도 쌓인 것이다 — 직선거리로 재면 앞뒤로 번갈아 끝없이 쌓인다."""
    for d in (40, -40):
        motion.check_room({"dy": d})
        motion.append(motion.plan([{"dy": d}], motion.end_q()))
    with pytest.raises(G.Rejected) as e:
        motion.check_room({"dy": 40})
    assert e.value.code == "busy" and motion.ahead()[0] == pytest.approx(80, abs=2)


def test_opening_in_place_is_taken_while_turning_far(motion):
    """[작업 자세]로 도는 동안의 [집게 열기] — 거리를 안 늘리므로 받는다(실측: 거절돼 닫힌 채 내려갔다)."""
    motion.append(motion.plan([{"dy": 95}]))
    motion.check_room({"gripper": 0})
    with pytest.raises(G.Rejected):
        motion.check_room({"dy": 20})


def test_halt_stops_there_drops_the_stack_and_keeps_the_session(arm, beating):
    s = _web(arm)
    s.push({"dy": 50}); s.push({"dy": 40})
    assert _wait(lambda: s.motion.report()["pose"]["y"] > 8)
    G.goal_leaders.halt(FOLLOWER)
    y = s.motion.report()["pose"]["y"]
    st = s.status()
    assert st["state"] == "still" and y < 40 and [c["code"] for c in st["calls"]] == ["halted", "halted", "ok"]
    assert st["summary"]["stops"] == 1 and s.moves == 0
    time.sleep(0.4)
    assert s.motion.report()["pose"]["y"] == pytest.approx(y, abs=4), "멈춘 뒤에 더 갔다"
    assert s.push({"dy": -5})["ok"], "세션이 끝났다"


def test_a_step_still_being_solved_when_halted_is_dropped(arm, beating, monkeypatch):
    s = _web(arm)
    real = s.motion.plan

    def slow(*a, **k):
        out = real(*a, **k)
        G.goal_leaders.halt(FOLLOWER)
        return out

    monkeypatch.setattr(s.motion, "plan", slow)
    assert s.push({"dy": 50})["code"] == "halted" and not s.motion.moving


def test_a_person_can_halt_what_an_agent_is_moving(arm, beating):
    G.goal_leaders.start(FOLLOWER, "external")
    s, got = G.goal_leaders.get(None, "external"), {}
    th = threading.Thread(target=lambda: got.update(s.move([{"dy": 80}], look=False)))
    th.start()
    assert _wait(lambda: s.motion.moving)
    r = TestClient(app).post("/api/leader/goal/halt", json={"follower": FOLLOWER})
    th.join(3)
    assert r.json() == {"halted": [FOLLOWER]} and (got["ok"], got["code"]) == (False, "halted") and s.running


def test_clicks_spend_the_budget_and_close_the_session(arm, beating, monkeypatch):
    monkeypatch.setattr(G, "MAX_MOVES", 2)
    s = _web(arm)
    s.push({"dy": 10}); s.push({"dy": 10})
    assert s.push({"dy": 10})["code"] == "budget"
    assert _wait(lambda: not s.running) and "예산" in s.ended


def test_a_click_cannot_ask_for_a_far_move(arm, beating):
    s = _web(arm)
    assert s.push({"dx": 150, "far": True})["code"] == "bad_request" and not s.motion.moving


def test_a_click_that_closes_on_nothing_is_an_empty_grasp(arm, beating):
    s = _web(arm)
    s.push({"gripper": 0})
    assert _wait(lambda: _last(s)["code"] == "ok") and s.summary()["empty_grasps"] == 1


def test_the_step_route_drives_only_the_web_session(arm, beating):
    c = TestClient(app)
    G.goal_leaders.start(FOLLOWER, "external")
    assert c.post("/api/leader/goal/step", json={"dy": 10}).status_code == 409
    assert c.post("/api/leader/goal/step", json={"dy": 10, "wait": False}).status_code == 422


def test_camera_axes_come_from_where_three_pixels_land(monkeypatch):
    """위 카메라는 앞이 화면 위쪽, 정면 카메라는 앞이 아래쪽이다. 손목은 늘 바뀌어 안 준다."""
    from app.services import sim_robot_client as sim

    def ray(_m, cam, u, v, *_):
        x, y = (0.25 - 0.6 * (v - .5), -0.8 * (u - .5)) if cam == "sim:top" else (2.0 * (v - .5), 1.5 * (u - .5))
        return {"ok": True, "point": [x, y, 0.0]}

    monkeypatch.setattr(sim, "call_strict", ray)
    got = G.camera_axes(["sim_top", "sim_front", "sim_wrist"])
    assert set(got) == {"sim_top", "sim_front"}
    assert got["sim_top"]["x"] == pytest.approx([0, -1]) and got["sim_top"]["y"] == pytest.approx([-1, 0])
    assert got["sim_front"]["x"] == pytest.approx([0, 1]) and got["sim_front"]["y"] == pytest.approx([1, 0])


def test_a_real_camera_pose_comes_from_the_bus(monkeypatch):
    """보정한 쪽이 알린 자세로 잰 답이, 따로 적은 투영과 맞는다. 못 믿는 카메라는 그 까닭이 그대로 온다."""
    from piper_bus import Bus
    from piper_bus import contract as C

    from app.services import sight

    bus = Bus()
    try:
        bus.r.ping()
    except Exception:
        pytest.skip("Redis 가 없다")
    # 60cm 위에서 내려다본다 — 화면 오른쪽이 팔의 -y, 아래가 -x 이고 조금 기울었다
    c, s = np.cos(0.2), np.sin(0.2)
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = np.array([[0, -1, 0], [-1, 0, 0], [0, 0, -1.0]]) @ [[1, 0, 0], [0, c, -s], [0, s, c]], (0.3, 0.05, 0.6)
    lens = {"width": 640, "height": 480, "fx": 614.1, "fy": 612.6, "cx": 310.3, "cy": 235.3}
    p = np.array([0.36, -0.04, 0.0])
    x, y, z = T[:3, :3].T @ (p - T[:3, 3])
    u, v = lens["fx"] * x / z + lens["cx"] + 0.5, lens["fy"] * y / z + lens["cy"] + 0.5       # 왼쪽 위 모서리가 (0,0)
    assert 0 < u < 640 and 0 < v < 480
    monkeypatch.setattr(C, "CAM_VIEWS_TTL_MS", 400)
    try:
        bus.put_cam_views("can_t", {"top": {"T_arm_cam": T.tolist(), "lens": lens}, "side": {"why": "카메라가 밀렸습니다"}}, "시험")
        got = TestClient(app).get("/api/leader/goal/views", params={"follower": "can_t"}).json()["views"]
        assert got["side"] == "카메라가 밀렸습니다" and G.camera_views("can_other") == {}, "자세는 팔마다 다르다"
        for k in (1.0, 0.8):                                         # 줄여 보낸 화면도
            at = sight.plane(sight.ray(got["top"], u * k, v * k, int(640 * k), int(480 * k)), 0)
            assert (at["x"], at["y"]) == pytest.approx((360, -40), abs=0.1)
        assert _wait(lambda: G.camera_views("can_t") == {}), "알리던 쪽이 죽었는데 자세가 남았다"
        bus.put_cam_views("can_t", {"top": {"lens": lens}}, "시험")
        assert G.camera_views("can_t") == {}, "모양이 틀린 것 때문에 화면까지 막히면 안 된다"
    finally:
        bus.r.delete(C.cam_views_key("can_t"))


def test_a_real_height_is_read_from_depth_only_when_it_is_corrected(monkeypatch, tmp_path):
    """깊이 원본을 버스가 준 값으로 바로잡아 읽는다. 바로잡는 값이 없거나 깊이가 멎었으면 까닭을 준다 — 그대로 읽으면 12mm 틀린다."""
    from piper_shm import depth as D
    from piper_shm import segment as S

    from app.services import sight

    monkeypatch.setattr(S, "SHM_DIR", tmp_path)
    w, h, lens = 320, 240, {"fx": 200.0, "fy": 200.0, "cx": 160.0, "cy": 118.0}
    color = {"width": 640, "height": 480, "fx": 600.0, "fy": 600.0, "cx": 310.0, "cy": 236.0}
    X = np.eye(4)
    X[0, 3] = 0.015                                                  # 컬러가 깊이의 15mm 옆에 있다
    T = np.diag([1.0, -1.0, -1.0, 1.0])
    T[:3, 3] = 0.3, 0.0, 0.8
    meta = {"width": w, "height": h, **lens, "model": "none", "coeffs": [0.0] * 5, "units_m": 0.0001, "fps": 30, "serial": "1", "device": "D435I",
            "color": {**color, "segment": "top", "T_depth_color": X.tolist()}}
    fix = [-0.02, 0.01, 0.005]
    s, t = (np.arange(w) + 0.5) / w * 2 - 1, (np.arange(h) + 0.5) / h * 2 - 1
    true = np.full((h, w), 0.76)                                     # 높이 40mm 의 평평한 것
    raw = (1 / (1 / true + fix[0] + fix[1] * s[None] + fix[2] * t[:, None]) / 0.0001).round().astype(np.uint16)
    assert abs(raw[120, 160] * 0.1 - 760) > 8
    view = G._real_view({"T_arm_cam": (T @ X).tolist(), "lens": color, "depth": {"inv_m": fix}})
    out = D.DepthWriter("top_depth", meta)
    try:
        assert "멎어" in G.camera_depth("can1", "top", view, 0)
        out.publish(raw, 1000)
        assert "멎어" in G.camera_depth("can1", "top", view, 2000), "화면보다 먼저 찍힌 깊이는 다른 때의 것이다"
        got = G.camera_depth("can1", "top", view, 500)
        for u, v in ((320, 240), (100, 400), (600, 50)):
            assert sight.height(view, got, u, v, 640, 480) == pytest.approx(40, abs=0.3)
        assert "꺼져" in G.camera_depth("can1", "side", view, 0)
        assert "바로잡아" in G.camera_depth("can1", "top", view | {"depth": G._real_view({"T_arm_cam": T.tolist(), "lens": color})["depth"]}, 0)
        assert G.camera_depth("can1", "top", view | {"depth": {"why": "탁자가 안 보입니다"}}, 0) == "탁자가 안 보입니다"
        assert "실패" in G.camera_depth("can1", "top", view | {"depth": {"inv_m": [1]}}, 0), "모양이 틀려도 화면은 나가야 한다"
    finally:
        out.close()


# ── 실물 규칙 — 허락과 접촉 정지 (§5-9·10, §8-3) ──

PASSWORD = "1234"
CALM = dict.fromkeys(("joint1", "joint2", "joint3", "joint4", "joint5", "joint6"), 0.0)


@pytest.fixture
def guarded(arm, monkeypatch, tmp_path):
    """비밀번호가 있고 토크가 오는 팔. `torque` 를 바꾸면 닿은 것이다. None 이면 토크가 끊긴 것이다."""
    from app.services import auth, contact_stop

    monkeypatch.setattr(auth, "_file", lambda: tmp_path / "auth.json")
    auth._cache_clear()
    auth.set_password(PASSWORD)
    arm.torque = dict(CALM)
    monkeypatch.setattr(contact_stop, "read_torque", lambda f: arm.torque and (time.time(), dict(arm.torque)))
    yield arm
    auth._cache_clear()


def _rehearse(owner="external"):
    G.goal_leaders.start(FOLLOWER, owner, real_rules=True)
    return G.goal_leaders.get(None, owner)


def test_nothing_reaches_the_arm_until_a_person_allows_it(guarded, ext, beating, monkeypatch):
    monkeypatch.setattr(settings, "ext_motion", "sim")
    monkeypatch.setattr("app.services.exclusivity.require_idle", lambda *a, **k: None)
    st = ext.post(f"{EXT}/start", headers=AUTH, json={"follower": FOLLOWER, "real_rules": True}).json()
    assert (st["state"], st["real"], st["limits"]) == ("waiting", True, {"step_mm": 40.0, "step_deg": 15.0, "path": 1, "far": False})
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"dz": 10}).json()["code"] == "waiting"
    look = ext.get(f"{EXT}/look", headers=AUTH).json()
    assert look["code"] == "waiting" and look["images"] == []
    from piper_shm import arm as shm_arm
    assert not guarded.relays.live and not shm_arm.segment_path(shm_arm.segment_name(G.leader_name(FOLLOWER), shm_arm.KIND_STATE)).exists()

    # 외부 토큰으로는 허락하는 길이 없다
    assert ext.post(f"{EXT}/approve", headers=AUTH, json={"follower": FOLLOWER, "password": PASSWORD}).status_code in (404, 405)
    body = {"follower": FOLLOWER, "password": PASSWORD}
    assert ext.post("/api/leader/goal/approve", json=body).status_code == 401, "로그인 없이 허락됐다"
    from app.services import auth
    ext.cookies.set(auth.COOKIE, auth.issue())
    assert ext.post("/api/leader/goal/approve", json={**body, "password": "0000"}).status_code == 403
    assert not guarded.relays.live
    assert ext.post("/api/leader/goal/approve", json=body).json()["state"] == "still" and guarded.relays.live
    assert ext.post("/api/leader/goal/approve", json=body).status_code == 409
    assert ext.post(f"{EXT}/move", headers=AUTH, json={"dz": 10, "look": False}).json()["ok"]


def test_the_allowed_session_starts_from_where_the_arm_is_now(guarded, beating):
    """기다리는 동안 사람이 팔을 옮겼다 — 열 때의 자세로 되돌아가면 안 된다."""
    s = _rehearse()
    guarded.values["joint1"] += 12.0
    time.sleep(0.1)
    s.approve()
    assert s.motion.goal()["joint1"] == pytest.approx(guarded.values["joint1"], abs=0.2)


def test_waiting_ends_when_the_caller_dies(guarded, beating, monkeypatch):
    monkeypatch.setattr(settings, "estop_timeout_ms", 300)
    s = _rehearse()
    beating.set()
    assert _wait(lambda: not s.running, 3.0) and "heartbeat" in s.ended
    with pytest.raises(G.GoalError):
        s.approve()


def test_real_rules_need_a_password_and_a_torque_reading(guarded, monkeypatch):
    guarded.torque = None
    with pytest.raises(G.GoalError, match="토크"):
        _rehearse()
    assert not G.goal_leaders.is_running
    monkeypatch.setattr("app.services.auth.enabled", lambda: False)
    with pytest.raises(G.GoalError, match="비밀번호"):
        _rehearse()


def test_the_real_tool_is_the_tip_of_the_drawn_fingers():
    from piper_robot import kinematics as K

    g = K.geometry()
    T = K.link_transforms(np.zeros((1, 6)), g)[0]
    to_wrist = np.linalg.inv(T[g.tip_index])
    tips = [((p @ T[i][:3, :3].T + T[i][:3, 3]) @ to_wrist[:3, :3].T + to_wrist[:3, 3])[:, 2].max()
            for i, p in g.by_link if i >= len(T) - 2]
    assert G.REAL_TOOL[2, 3] == pytest.approx(max(tips), abs=0.002)
    m = ArmModel.load("piper")
    assert G.tool_for("can1", m) is G.REAL_TOOL and G.tool_for("sim_follower1", m) is G.TOOL


def _low(m, qs):
    return np.array([m.full.lowest_z(q) for q in qs]) * 1000.0


def test_a_real_arm_comes_down_slowly_near_the_table(over_q):
    """알아채고 서기까지 0.1초다 — 40mm/s 면 4mm 를 더 눌러 단단한 것에서는 관절이 걸릴 수 있다."""
    real = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, tool=G.REAL_TOOL, floor_cm=0.0, limits=G.REAL)
    fast = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, tool=G.REAL_TOOL, floor_cm=0.0,
                        limits=replace(G.REAL, slow_below_mm=None))
    fast.q = real.q = real.plan([{"dz": round(66 - _low(real, [real.q])[0], 1)}])[0].q[-1]
    [slow], [was] = real.plan([{"dz": -38}]), fast.plan([{"dz": -38}])
    z = _low(real, slow.q)
    v = -np.diff(z) * G.HZ
    assert z[-1] < 30 and v[z[1:] < 50].max() < G.REAL.slow_mm * 1.1
    assert (-np.diff(_low(fast, was.q)) * G.HZ).max() > 30, "안 늦추면 빠른 길이다"
    assert v[z[1:] > 58].max() > 20, "높은 데서까지 늦추면 안 된다"
    assert np.abs(np.diff(v)).max() < 12, "한 틱에 뚝 느려지면 팔이 흔들린다"
    assert np.allclose(slow.q[-1], was.q[-1]) and np.allclose(slow.q[0], was.q[0])
    real.q = fast.q = slow.q[-1]
    for step in ({"dz": 38}, {"dy": 20}):
        a, b = real.plan([step])[0].q, fast.plan([step])[0].q
        assert len(a) <= len(b) * 1.3, f"올라가거나 옆으로 가는 것은 그대로다: {step}"


def test_it_backs_off_by_distance_not_by_time(over_q):
    """느리게 내려가다 닿아도 떨어져야 한다 — 틱으로 세면 4mm 만 물러난다."""
    m = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, tool=G.REAL_TOOL, floor_cm=0.0, limits=G.REAL)
    m.q = m.plan([{"dz": round(48 - _low(m, [m.q])[0], 1)}])[0].q[-1]
    [leg] = m.plan([{"dz": -30}])
    m.begin([leg])
    m._i, m.actual_q = int(len(leg.q) * 0.8), leg.q[int(len(leg.q) * 0.8)]
    z = m.fk(m.actual_q)[2, 3] * 1000
    m.contact("닿았다")
    ups = [m.fk(q)[2, 3] * 1000 - z for q in m._back]
    assert len(ups) == G.BACK_TICKS and ups == sorted(ups) and ups[-1] == pytest.approx(G.BACK_MM, abs=1.0)


def test_real_rules_are_tighter(over_q):
    m = G.GoalMotion(ArmModel.load("piper"), over_q, 100.0, limits=G.REAL)
    assert _reject(m, {"dy": 45}).code == "too_far" and _reject(m, {"dyaw": 20}).code == "too_far"
    assert _reject(m, {"orient": "down", "yaw": 150}).code == "too_far"
    for _ in range(3):
        m.q = m.plan([{"dz": -30}])[0].q[-1]                 # 높은 데서는 아래를 보는 자세가 안 풀린다
    m.q = m.plan([{"dpitch": 12}])[0].q[-1]
    assert m.plan([{"orient": "down"}]), "기운 것을 바로 세우는 것은 받는다"
    m.q = m.plan([{"dpitch": 12}])[0].q[-1]
    assert _reject(m, {"orient": "down"}).code == "too_far", "이름 붙은 방향도 각도 상한을 받는다"
    m.q = over_q
    assert _reject(m, {"dy": 5}, {"dy": 5}).code == "bad_request"
    assert _reject(m, {"dy": 5, "far": True}).code == "bad_request"
    out = _go(m, [{"dy": 40}])
    ps = [m.fk(_rad(g))[:3, 3] for g in out]
    assert max(np.linalg.norm(b - a) for a, b in zip(ps, ps[1:])) * 1000 * G.HZ < 43


def test_touching_something_stops_backs_off_and_closes_on_the_third(guarded, beating, tmp_path):
    s = _rehearse()
    s.approve()
    for n in range(1, G.MAX_CONTACTS + 1):
        guarded.torque = dict(CALM)
        time.sleep(0.45)
        y0 = s.motion.report()["pose"]["y"]
        got = {}
        t = threading.Thread(target=lambda: got.update(s.move([{"dy": 40}], look=False)))
        t.start()
        assert _wait(lambda: s.motion.report()["pose"]["y"] > y0 + 15)
        guarded.torque = {**CALM, "joint1": -4.0}
        t.join(3)
        assert got["code"] == "contact" and "joint1" in got["reason"] and got["torque"]["change_nm"] == 4.0
        stopped = got["pose"]["y"]
        assert _wait(lambda: s.motion.report()["pose"]["y"] < stopped - 2, 1.0), "왔던 길로 안 물러났다"
        assert s.motion.report()["pose"]["y"] > y0 - 1
    assert _wait(lambda: not s.running, 2.0) and "3번 닿았다" in s.ended
    assert s.summary()["contacts"] == 3 and s.summary()["stops"] == 3
    rows = [r for r in G._rows(tmp_path / "motion_sessions" / f"{s.id}.jsonl") if r["kind"] == "contact"]
    assert len(rows) == 3 and len(rows[0]["torque"][0]) == 7


@pytest.fixture
def again(guarded, beating):
    """이어서 허락을 켠 세션 하나. `reopen(ended)` 는 그것이 그 까닭으로 끝난 뒤 다시 연 세션이다."""
    s = _rehearse()
    G.goal_leaders.approve(FOLLOWER, again=True)

    def reopen(ended=G.TOUCHED, owner="external"):
        for x in G.goal_leaders.sessions():
            x.stop(ended)
        return _rehearse(owner)

    reopen.first, reopen.arm = s, guarded
    return reopen


def test_one_approval_carries_over_sessions_that_ended_by_touching(again):
    """R1 은 일부러 열 번 누른다 — 세 번 닿을 때마다 닫히므로 허락이 네 번이었다."""
    assert G.goal_leaders.status()["again"][0]["left"] == G.AGAIN_N
    for left in reversed(range(G.AGAIN_N)):
        s = again()
        assert not s.waiting and again.arm.relays.live
        assert f"{left}번 남음" in s.calls[-1]["reason"]
    assert again().waiting, "다 썼으면 다시 묻는다"
    assert G.goal_leaders.status()["again"] == []


@pytest.mark.parametrize("ended", ["연 쪽이 닫았다", "사람이 화면에서 닫았다", "E-stop (manual)", G.HALTED])
def test_any_other_ending_asks_again(again, ended):
    assert again(ended).waiting
    assert again().waiting, "한 번 거둔 것은 안 살아난다"


@pytest.mark.parametrize("what", ["halt", "close", "late", "gap", "err", "errs", "estop", "owner"])
def test_what_takes_the_approval_back(again, monkeypatch, what):
    s, owner = again.first, "external"
    if what == "halt":
        G.goal_leaders.halt(FOLLOWER)
    elif what == "close":
        s.stop(G.TOUCHED)
        G.goal_leaders.close(FOLLOWER)          # 세션 사이에 사람이 거둔다
    elif what == "late":
        G.goal_leaders._again[FOLLOWER].until = time.monotonic() - 1
    elif what == "gap":
        s.stop(G.TOUCHED)
        s._t_end -= G.AGAIN_GAP_S + 1
    elif what == "err":
        real = G.GoalSession.start

        def start(self):
            real(self)
            rec = self._reader.read()
            monkeypatch.setattr(self._reader, "read", lambda: {**rec, "err_code": 16})
        monkeypatch.setattr(G.GoalSession, "start", start)
    elif what == "errs":
        s._errs = 1                             # 지금은 나았어도
    elif what == "estop":
        monkeypatch.setattr("app.services.estop_bridge.estop_bridge.tripped_since", lambda t: "manual")
    elif what == "owner":
        owner = "web"
    s.stop(G.TOUCHED)
    assert _wait(lambda: not s.running)
    monkeypatch.setattr(G.GoalSession, "_why_end", lambda *a: "")
    assert _rehearse(owner).waiting


def test_the_outside_cannot_ask_for_it(guarded, ext, beating, monkeypatch):
    monkeypatch.setattr(settings, "ext_motion", "sim")
    monkeypatch.setattr("app.services.exclusivity.require_idle", lambda *a, **k: None)
    assert ext.post(f"{EXT}/start", headers=AUTH, json={"follower": FOLLOWER, "real_rules": True, "again": True}).status_code == 422
    assert ext.post(f"{EXT}/start", headers=AUTH, json={"follower": FOLLOWER, "real_rules": True}).json()["state"] == "waiting"
    from app.services import auth
    ext.cookies.set(auth.COOKIE, auth.issue())
    body = {"follower": FOLLOWER, "again": True}
    assert ext.post("/api/leader/goal/approve", json={**body, "password": "0000"}).status_code == 403
    assert G.goal_leaders.status()["again"] == [], "틀린 비밀번호로 켜졌다"
    assert ext.post("/api/leader/goal/approve", json={**body, "password": PASSWORD}).json()["state"] == "still"
    assert G.goal_leaders.status()["again"][0]["left"] == G.AGAIN_N


def test_a_push_while_standing_is_not_counted(guarded, beating):
    """서 있는 팔은 세울 것이 없다. 이것까지 세면 물러난 뒤 힘이 풀리는 것만으로 세션이 닫힌다."""
    s = _rehearse()
    s.approve()
    time.sleep(0.5)
    guarded.torque = {**CALM, "joint1": -4.0}
    time.sleep(0.6)
    st = s.status()
    assert st["summary"]["contacts"] == 0 and st["feel"] == {"nm": guarded.torque, "err": 0}


def test_it_does_not_move_without_torque(guarded, beating):
    s = _rehearse()
    s.approve()
    guarded.torque = None
    time.sleep(0.6)
    no = s.move([{"dy": 30}], look=False)
    assert no["code"] == "tracking" and "토크" in no["reason"]


def test_a_real_arm_waits_and_shows_only_the_listed_cameras(guarded, beating, monkeypatch):
    """문이 열린 실물 팔. 바닥 한계를 모르면 열지 않고, 다른 실물 팔과 같이 못 연다."""
    from piper_shm import arm as shm_arm

    monkeypatch.setattr(settings, "ext_motion", "on")
    monkeypatch.setattr(settings, "ext_cameras", "top, wrist_right")
    monkeypatch.setattr("piper_shm.segment.list_segments", lambda: ["front", "sim_top", "top", "wrist_right"])
    pubs = [shm_arm.StateWriter(n) for n in ("cantest1", "cantest2")]
    stop = threading.Event()

    def run():
        while not stop.wait(0.02):
            for w in pubs:
                w.publish(dict(guarded.values), err_code=err[0])

    err = [0]
    threading.Thread(target=run, daemon=True).start()
    time.sleep(0.1)
    try:
        with pytest.raises(G.GoalError, match="바닥"):
            G.goal_leaders.start("cantest1", "external")
        monkeypatch.setattr("app.services.robot_manager.get_safety", lambda: {"enabled": True, "min_z_cm": -4.0})
        st = G.goal_leaders.start("cantest1", "external")
        assert st["state"] == "waiting" and st["real"] and st["tip_mm"] == 145.0
        with pytest.raises(G.GoalError, match="한 팔만"):
            G.goal_leaders.start("cantest2", "external")
        s = G.goal_leaders.get(None, "external")
        wrist = s.motion.full.fk(s.motion.q)
        assert np.linalg.norm(s.motion.fk(s.motion.q)[:3, 3] - wrist[:3, 3]) == pytest.approx(0.145), "실물 손가락은 시뮬보다 길다"
        assert s.motion.floor_cm == 0.0 and st["down_min_z_mm"] >= 10, "벌린 손가락이 테이블을 누른다"
        assert REAL_NAMES(s.cameras) == ["top", "wrist_right"]
        monkeypatch.setattr(settings, "ext_cameras", "")
        assert REAL_NAMES(s.cameras) == [], "안 적었으면 하나도 안 나간다"
        err[0] = 1 << 4
        assert _wait(lambda: not s.running, 2.0) and "통신" in s.ended
    finally:
        G.goal_leaders.close()
        stop.set()
        time.sleep(0.05)
        for w in pubs:
            w.close()
