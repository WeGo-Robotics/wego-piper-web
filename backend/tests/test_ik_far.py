"""먼 목표 풀이와 가는 길 (`ArmModel.ik_far` · `plan_to`, feature/ai-ik-solver.md §6 의 0단계).

표본은 여기서 만든다 — 이 기계의 데이터셋에 기대면 다른 기계에서 다른 것을 재게 된다. 실제 시연 자세로 재는
것은 `tools/ik_probe.py` 다.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "robot"))

from piper_robot import kinematics as K  # noqa: E402
from piper_robot import trajectory as TR  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402
from piper_robot.end_effector import Tool  # noqa: E402

pytestmark = pytest.mark.skipif(not K.available(), reason="지오메트리 없음")

#: 작업 자세들이 도는 범위 (°) — 시연 관절값의 가운데 90% 를 둥글린 것
WORK = np.array([(-45, 45), (20, 130), (-110, -20), (-40, 40), (-20, 60), (-60, 60)], float)


@pytest.fixture(scope="module")
def model():
    """사전 없는 풀이 — 사전은 `test_ik_prior.py` 가 본다."""
    return ArmModel.load("piper").with_prior(None)


def _poses(n, seed=0):
    return np.radians(np.random.default_rng(seed).uniform(WORK[:, 0], WORK[:, 1], (n, 6)))


# ── ik 는 그대로 ──

def test_ik_answers_exactly_what_the_solver_answers(model):
    """부르는 쪽(자세 조종·릴레이·시뮬)이 '시드 = 직전 해' 에 기댄다. 한 자리라도 바뀌면 그 계약이 바뀐 것이다."""
    q = _poses(41)
    for a, b in zip(q[:-1], q[1:]):
        target = model.fk(b)
        want = K.ik(target, a, model.limits, geom=model.geom, weights=model.weights)
        got = model.ik(target, a)
        assert (got.ok, got.iters, got.via) == (want["ok"], want["iters"], "")
        assert np.array_equal(got.q, want["q"])


# ── ik_far ──

def test_far_goals_that_the_current_seed_misses_are_found(model):
    q = _poses(121)
    near = [model.ik(model.fk(b), a).ok for a, b in zip(q[:-1], q[1:])]
    far = [model.ik_far(model.fk(b), a) for a, b in zip(q[:-1], q[1:])]
    assert np.mean(near) < 0.9, "표본이 너무 쉽다 — 재시작을 시험하지 못한다"
    assert np.mean([s.ok for s in far]) >= 0.98
    assert {s.via for s in far} >= {"current", "home"}
    for s, b in zip(far, q[1:]):
        if s.ok:
            pos, rot = model.pose_gap(s.q, model.fk(b))
            assert pos <= K.IK_TOL_MM + 1e-6 and rot <= K.IK_TOL_DEG + 1e-4
            assert (s.q >= model.limits[:, 0]).all() and (s.q <= model.limits[:, 1]).all()


def test_the_current_seed_comes_first(model):
    """지금 자세에서 풀리면 `ik` 와 같은 해다 — 공연히 다른 자세로 건너뛰지 않는다."""
    a = _poses(1)[0]
    target = model.fk(a + np.radians(3))
    s = model.ik_far(target, a)
    assert s.via == "current" and np.array_equal(s.q, model.ik(target, a).q)


def test_a_folded_goal_is_continued_not_restarted(model):
    """접힌 자세는 걸음이 잘아 60회로는 1mm 앞에서 끝난다. 시드를 바꿀 일이 아니라 감쇠를 낮춰 이을 일이다."""
    goal = np.radians([0.0, 1.0, -1.0, 0.0, 20.0, 0.0])
    start = np.radians([30.0, 70.0, -60.0, 10.0, 30.0, 20.0])
    once = model.ik(model.fk(goal), start)
    assert not once.ok and once.pos_mm + once.rot_deg < model.CLOSE, "전제가 바뀌었다"
    s = model.ik_far(model.fk(goal), start)
    assert s.ok and s.via == "current" and s.iters < K.IK_MAX_ITERS


def test_an_unreachable_goal_says_how_far_it_fell_short_and_is_repeatable(model):
    target = np.eye(4)
    target[:3, 3] = (1.5, 0.0, 0.3)
    a, b = (model.ik_far(target, _poses(1)[0]) for _ in range(2))
    assert not a.ok and a.via == "" and a.pos_mm > 300 and "못 닿았습니다" in a.reason
    assert np.array_equal(a.q, b.q), "같은 물음에 다른 답이면 검사한 길과 가는 길이 달라진다"


def test_commandable_narrows_a_copy_not_the_shared_model(model):
    """`load` 는 캐시다. 시뮬 시연이 그 자리에서 고쳐, 한 번 돌리면 자세 조종의 한계까지 좁아졌다."""
    from app.services import sim_demo

    before = model.limits.copy()
    narrow = sim_demo._model()
    assert np.array_equal(ArmModel.load("piper").limits, before)
    assert np.allclose(np.degrees(narrow.limits[4]), (-65, 65))
    assert np.allclose(np.degrees(before[4]), (-75, 75))


# ── 가는 길 ──

def _rates(q, hz):
    """`TR.peak_rates` 를 부르지 않고 다시 잰다 (°/초, °/초²)."""
    d = np.degrees(np.concatenate([q[:1], q, q[-1:]]))
    v = (d[1:] - d[:-1]) * hz
    return np.abs(v).max(), np.abs((v[1:] - v[:-1]) * hz).max()


def test_paths_start_here_end_there_and_stay_under_the_caps(model):
    q = _poses(41, seed=3)
    made = 0
    for a, b in zip(q[:-1], q[1:]):
        target = model.fk(b)
        t = model.plan_to(target, a, floor_m=None, shape="joint")
        if not t.ok:
            continue
        made += 1
        assert np.array_equal(t.q[0], a) and t.via == "joint" and t.seed
        v, acc = _rates(t.q, t.hz)
        assert v <= TR.VMAX_DEG * 1.001 and acc <= TR.AMAX_DEG * 1.001
        assert v > 0.9 * TR.VMAX_DEG or acc > 0.85 * TR.AMAX_DEG, "상한이 남는데 느리게 간다"
        end = model.fk(t.q[-1])
        assert np.linalg.norm(end[:3, 3] - target[:3, 3]) * 1000 <= 0.5 + 1e-6
        k = int(np.abs(t.q[-1] - a).argmax())
        s = (t.q[:, k] - a[k]) / (t.q[-1, k] - a[k])
        assert np.allclose(t.q, a + s[:, None] * (t.q[-1] - a)), "관절 공간의 곧은 길이 아니다"
        assert (np.diff(s) >= 0).all(), "뒤로 갔다 온다"
    assert made >= 39


def test_lower_caps_make_it_longer(model):
    a, b = _poses(2, seed=5)
    fast = model.plan_to(model.fk(b), a, floor_m=None)
    slow = model.plan_to(model.fk(b), a, floor_m=None, vmax_deg=15)
    assert fast.ok and slow.ok and slow.seconds > 2 * fast.seconds
    assert _rates(slow.q, slow.hz)[0] <= 15.02


def test_going_nowhere_is_a_path_too(model):
    a = _poses(1)[0]
    t = model.plan_to(model.fk(a), a, floor_m=None)
    assert t.ok and len(t.q) == 2 and np.array_equal(t.q[0], t.q[1])


def test_no_path_is_drawn_to_a_goal_out_of_reach(model):
    target = np.eye(4)
    target[:3, 3] = (1.5, 0.0, 0.3)
    t = model.plan_to(target, _poses(1)[0])
    assert not t.ok and len(t.q) == 0 and t.at is None and "못 닿았습니다" in t.reason


def test_the_goal_must_be_something_the_arm_can_be_told(model):
    """joint5 70° 는 URDF 안이지만 명령은 65° 에서 잘린다 — 그 해로 길을 주면 팔이 끝에 안 선다."""
    here, goal = np.radians([[10, 60, -60, 0, 60, 0], [10, 65, -60, 0, 70, 0]]).astype(float)
    assert abs(np.degrees(model.ik_far(model.fk(goal), here).q[4])) > 65, "전제가 바뀌었다"
    t = model.plan_to(model.fk(goal), here, floor_m=None)
    assert not t.ok or np.abs(np.degrees(t.q[:, 4])).max() <= 65 + 1e-6


def test_the_floor_stops_the_path_and_names_the_waypoint(model):
    q = _poses(200, seed=2)
    z = np.array([model.lowest_z(p) for p in q])
    high, low = q[z.argmax()], q[z.argmin()]
    floor = float(z.min()) + 0.03
    t = model.plan_to(model.fk(low), high, floor_m=floor)
    assert not t.ok and "바닥" in t.reason and 0 < t.at < len(t.q)
    assert (K.lowest_z(t.q[: t.at], model.geom) >= floor - 1e-9).all(), "걸린 자리보다 앞에서 이미 뚫었다"
    # 이미 아래에 있으면 올라오는 길은 열려 있다 — 아니면 거기서 못 나온다
    assert model.plan_to(model.fk(high), low, floor_m=floor).ok
    assert not model.plan_to(model.fk(low), low, floor_m=floor).ok


def test_an_arm_resting_past_its_limit_can_still_leave(model):
    """접힌 팔의 joint3 은 명목 한계 밖 +2.9° 에 앉아 있다 (실측)."""
    rest = np.radians([0.0, -0.6, 2.9, 0.0, 0.0, 0.0])
    t = model.plan_to(model.fk(np.radians([20.0, 60.0, -60.0, 0.0, 30.0, 0.0])), rest, floor_m=None)
    assert t.ok and np.array_equal(t.q[0], rest)


def test_with_a_gripper_the_tip_that_arrives_is_the_grip_centre(model):
    m = model.with_tool(Tool(tcp=(0.0, 0.0, 0.19), stroke_m=0.08))
    a, b = _poses(2, seed=5)
    target = m.fk(b)
    t = m.plan_to(target, a, floor_m=None)
    assert t.ok
    assert np.linalg.norm(m.fk(t.q[-1])[:3, 3] - target[:3, 3]) * 1000 <= 1.5


# ── 생성기와 무관한 조각들 — 굽은 길로 시험한다 (다음 생성기가 그런 길을 낸다) ──

def _bent():
    s = np.linspace(0, 1, 40)[:, None]
    a, b = _poses(2, seed=5)
    return a + s * (b - a) + np.sin(np.pi * s) * np.radians([10, 0, 15, 0, -10, 0])


def test_land_moves_the_end_not_the_start():
    p = _bent()
    goal = p[29] + np.radians([2, -1, 3, 0, 1, -4])
    out = TR.land(p, goal, arrive=29)
    assert len(out) == 30 and np.array_equal(out[0], p[0]) and np.array_equal(out[-1], goal)
    step = np.abs(np.diff(out - p[:30], axis=0)).max(axis=1)
    assert step[0] < step.max() / 10 and step[-1] < step.max() / 10, "보정이 끝에서 꺾인다"


def test_retime_keeps_a_bent_path_and_its_ends():
    p = np.insert(_bent(), 10, _bent()[10], axis=0)      # 제자리 구간이 끼어 있어도
    q = TR.retime(p, np.radians(60), np.radians(280))
    v, a = _rates(q, TR.HZ)
    assert v <= 60.06 and a <= 280.3
    assert np.array_equal(q[0], p[0]) and np.array_equal(q[-1], p[-1])
    dense = np.concatenate([x + np.linspace(0, 1, 20)[:, None] * (y - x) for x, y in zip(p[:-1], p[1:])])
    off = np.linalg.norm(q[:, None] - dense[None], axis=2).min(axis=1)
    assert np.degrees(off.max()) < 0.2, "시간만 다시 매겨야 하는데 길이 바뀌었다"


def test_check_catches_what_a_generator_might_do(model):
    a, b = _poses(2, seed=5)
    m = model.commandable()
    good = m.plan_to(m.fk(b), a, floor_m=None).q
    kw = dict(floor_m=None, vmax=np.radians(60), amax=np.radians(280), hz=TR.HZ)
    target = m.fk(good[-1])
    assert TR.check(m, good, target, **kw) == ("", None)

    bad = good.copy()
    bad[5, 4] = np.radians(80)
    assert TR.check(m, bad, target, **kw)[1] == 5 and "관절 5" in TR.check(m, bad, target, **kw)[0]
    bad = good.copy()
    bad[7, 0] = np.nan
    assert TR.check(m, bad, target, **kw)[1] == 7
    assert "너무 빠릅니다" in TR.check(m, good[::3], target, **kw)[0]
    assert "어긋납니다" in TR.check(m, good, m.fk(good[-1] + 0.02), **kw)[0]
