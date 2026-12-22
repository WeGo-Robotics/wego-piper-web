"""시연 사전 (`piper_robot.ikprior`) — `ik_far` 의 시드와 익숙함 (feature/ai-ik-solver.md §6 의 1단계).

표본은 사전 파일에 같이 구운 `probe_q` 다 — 굽는 데 쓰지 않은 에피소드의 자세라 어느 기계에서나 같은 것을 잰다.
"""

import logging
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "robot"))

from piper_robot import ikprior  # noqa: E402
from piper_robot import kinematics as K  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402
from piper_robot.end_effector import Tool  # noqa: E402

pytestmark = pytest.mark.skipif(not K.available(), reason="지오메트리 없음")

FILE = ikprior.DATA_DIR / "piper_ik_prior.npz"


@pytest.fixture(scope="module")
def model():
    return ArmModel.load("piper")


@pytest.fixture(scope="module")
def baked():
    with np.load(FILE, allow_pickle=False) as z:
        return dict(z)


@pytest.fixture()
def put(baked, tmp_path, monkeypatch):
    """고친 사전을 제자리에 놓고 읽어 본다."""
    monkeypatch.setattr(ikprior, "DATA_DIR", tmp_path)

    def _put(**change):
        np.savez(tmp_path / FILE.name, **{**baked, **change})
        return ikprior.load("piper", K.geometry())

    return _put


def test_the_shipped_prior_fits_this_arm(model):
    """지오메트리나 캘리브레이션을 고치고 다시 안 구우면 여기서 걸린다 — `python tools/build_ik_prior.py`."""
    assert model.prior is not None
    assert model.commandable().prior is model.prior, "사본을 만들며 사전을 잃으면 조용히 느려진다"
    assert FILE.stat().st_size < 3e6, "git 에 들어가는 파일이다"
    assert not [d for d in model.prior.meta["datasets"] if "/sim_" in d or d.startswith("e2e/")]


def test_demonstrated_goals_are_solved_from_the_prior(model):
    q = model.prior.probe_q
    got = [model.ik_far(model.fk(b), a) for a, b in zip(q, np.roll(q, 1, axis=0))]
    assert np.mean([s.ok for s in got]) >= 0.98
    assert np.median([s.iters for s in got if s.via == "prior"]) <= 2
    assert np.mean([s.via == "prior" for s in got]) > 0.6
    for s, b in zip(got, np.roll(q, 1, axis=0)):
        if s.ok:                            # 사전이 무엇을 내든 답은 FK 로 맞다
            assert model.pose_gap(s.q, model.fk(b))[0] <= K.IK_TOL_MM + 1e-6


def test_a_wrong_prior_cannot_make_a_wrong_answer(model, baked, put):
    bad = put(w3=-baked["w3"], b3=baked["b3"] + 1)
    m = model.with_prior(bad)
    q = model.prior.probe_q[:40]
    for a, b in zip(q[:-1], q[1:]):
        s = m.ik_far(model.fk(b), a)
        assert s.ok and model.pose_gap(s.q, model.fk(b))[0] <= K.IK_TOL_MM + 1e-6


def test_a_short_move_off_the_demos_does_not_spin_the_wrist(model):
    """사전을 늘 먼저 쓰면 시연 밖에서 5° 옆으로 가는 데 관절이 170° 돌았다 — 같은 자세의 다른 해다."""
    m = model.commandable()
    rng = np.random.default_rng(0)
    a = rng.uniform(*m.limits.T, (150, 6))
    b = (a + np.radians(rng.normal(0, 5, a.shape))).clip(*m.limits.T)
    turn = [np.degrees(np.abs(m.ik_far(m.fk(y), x).q - x)).max() for x, y in zip(a, b)]
    assert max(turn) < 60


def test_the_prior_sees_the_flange_not_the_gripper(model):
    q = model.prior.probe_q
    m = model.with_tool(Tool(tcp=(0.0, 0.0, 0.19), stroke_m=0.08))
    bare = [model.ik_far(model.fk(b), a) for a, b in zip(q[:30], q[30:60])]
    tool = [m.ik_far(m.fk(b), a) for a, b in zip(q[:30], q[30:60])]
    assert sum(s.via == "prior" for s in tool) >= 15
    for x, y in zip(bare, tool):
        if x.via == y.via == "prior":
            assert np.allclose(x.q, y.q, atol=1e-6)


def test_familiarity_tells_a_demonstrated_place_from_a_new_one(model):
    seen = [model.prior.familiarity(model.fk(q)) for q in model.prior.probe_q]
    away = [model.prior.familiarity(model.fk(q)) for q in np.random.default_rng(0).uniform(*model.limits.T, (100, 6))]
    assert np.percentile(seen, 95) < model.FAMILIAR < np.median(away) / 2
    assert model.prior.familiarity(model.fk(model.prior.anchors[0])) < 0.1


def test_directions_people_used_near_a_spot(model):
    p = model.prior
    q = p.anchors[int(np.argmax(p.counts))]
    here = model.fk(q)
    got = p.orientations_near(here[:3, 3], 3)
    assert 1 <= len(got) <= 3 and [n for _, n in got] == sorted((n for _, n in got), reverse=True)
    turn = lambda A, B: np.degrees(np.arccos(np.clip((np.trace(A.T @ B) - 1) / 2, -1, 1)))
    assert min(turn(R, here[:3, :3]) for R, _ in got) < ikprior.SAME_DEG
    assert all(turn(a, b) > ikprior.SAME_DEG for i, (a, _) in enumerate(got) for b, _ in got[:i]), "같은 방향이 두 번"
    # 말단을 90mm 앞으로 잡으면 그 말단의 자리로 찾는다
    tip = np.eye(4); tip[2, 3] = 0.09
    assert p.orientations_near((here @ tip)[:3, 3], 3, tip)
    assert p.orientations_near(np.array([0.0, 0.0, 2.0])) == []


# ── 없거나 낡으면 0단계로 돈다 ──

def test_without_the_file_the_solver_is_the_one_before_it(model, tmp_path, monkeypatch):
    monkeypatch.setattr(ikprior, "DATA_DIR", tmp_path)
    assert ikprior.load("piper", K.geometry()) is None
    q = model.prior.probe_q[:60]
    got = [model.with_prior(None).ik_far(model.fk(b), a) for a, b in zip(q[:-1], q[1:])]
    assert np.mean([s.ok for s in got]) >= 0.96 and "prior" not in {s.via for s in got}


@pytest.mark.parametrize("change, why", [
    (lambda z: {"calibration": z["calibration"] * 1.1}, "calibration changed"),
    (lambda z: {"check_T": z["check_T"] + 0.001}, "geometry changed"),
    (lambda z: {"layers": 9}, "unreadable"),
])
def test_a_stale_or_broken_prior_is_refused_out_loud(baked, put, caplog, change, why):
    """조용히 쓰면 느려지기만 해서 아무도 모른다."""
    assert put() is not None
    with caplog.at_level(logging.WARNING):
        assert put(**change(baked)) is None
    assert why in caplog.text and "build_ik_prior" in caplog.text
