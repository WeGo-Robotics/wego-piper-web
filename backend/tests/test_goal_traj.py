"""길 모델(`piper_robot.goaltraj`)과 `plan_to` 의 `demo` 생성기 (feature/ai-ik-solver.md §6 의 3단계).

구운 파일은 저장소에 없다(릴리스 이미지에 실린다). 그래서 `plan_to` 쪽은 **가짜 길 모델**로 본다 — 무엇이 모양을
내든 끝·시간·검사는 같아야 한다는 것이 설계이고, 가짜라야 모델이 낼 수 있는 이상한 길을 마음대로 만든다.
"""

import hashlib
import json
import logging
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "robot"))

from piper_robot import goaltraj, ikprior  # noqa: E402
from piper_robot import kinematics as K  # noqa: E402
from piper_robot import trajectory as TR  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402
from piper_robot.end_effector import Tool  # noqa: E402

pytestmark = pytest.mark.skipif(not K.available(), reason="지오메트리 없음")


class Fake:
    """`(지금, 목표) → 청크` 를 정해 준 길 모델."""

    def __init__(self, make):
        self.make, self.asked = make, []

    def chunk(self, q, T):
        self.asked.append(T)
        return self.make(q)


@pytest.fixture(scope="module")
def model():
    return ArmModel.load("piper")


@pytest.fixture(scope="module")
def move(model):
    """시연이 다닌 두 자세 — 손목 특이에서 떨어지고 적당히 먼 것."""
    q = np.array([p for p in model.prior.probe_q if abs(np.degrees(p[4])) > 20])
    a = q[0]
    return a, max(q[1:], key=lambda b: 40 < np.degrees(np.abs(b - a)).max() < 70)


def _bent(goal, off_deg=2.0, arrive=30, wobble=0.0):
    """`goal` 에서 `off_deg` 어긋난 데로 배부르게 가서 선다 — 진짜 모델이 내는 것의 모양이다."""
    def make(q):
        s = np.clip(np.arange(1, 61) / arrive, 0, 1)[:, None]
        end = goal + np.radians(off_deg) * np.array([1, -1, 1, 1, -1, 1]) / 2
        noise = np.radians(wobble) * np.random.default_rng(0).normal(size=(60, 6))
        return q + s * (end - q) + np.sin(np.pi * s) * np.radians([8, 0, 6, 0, 0, 0]) + noise
    return make


def _plan(model, a, b, make, **kw):
    return model.plan_to(model.fk(b), a, floor_m=None, paths=Fake(make), **kw)


def test_the_model_shapes_the_path_and_the_solver_lands_it(model, move):
    a, b = move
    t = _plan(model, a, b, _bent(b))
    assert t.ok and (t.via, t.seed, t.note) == ("demo", "chunk", "")
    assert np.array_equal(t.q[0], a)
    assert model.pose_gap(t.q[-1], model.fk(b))[0] <= K.IK_TOL_MM + 1e-6, "모델이 2° 어긋나도 끝은 정확하다"
    v, acc = (np.degrees(x) for x in TR.peak_rates(t.q, t.hz))
    assert v <= TR.VMAX_DEG * 1.001 and acc <= TR.AMAX_DEG * 1.001
    line = model.plan_to(model.fk(b), a, floor_m=None, shape="joint")
    s = np.linspace(0, 1, 50)[:, None]
    near = np.linalg.norm((a + s * (line.q[-1] - a))[:, None] - t.q[None], axis=2).min(axis=1)
    assert np.degrees(near.max()) > 4, "모델이 낸 모양이 사라졌다 — 그냥 관절 직선이다"


def test_what_the_model_does_after_arriving_is_dropped(model, move):
    """도착한 뒤 머무는 구간까지 걸으면 팔이 끝에서 2초를 떤다."""
    a, b = move
    quick = _plan(model, a, b, _bent(b, off_deg=1.0, arrive=20))
    full = _plan(model, a, b, _bent(b, off_deg=1.0, arrive=58))
    assert quick.via == full.via == "demo" and abs(quick.seconds - full.seconds) < 0.4


def test_a_goal_right_here_is_not_worth_a_detour(model, move):
    """모델의 끝 오차(5mm)보다 가까운 목표를 모델로 가면 팔이 나갔다가 돌아온다."""
    a, _ = move
    t = _plan(model, a, a + np.radians(0.3), _bent(a))
    assert t.ok and t.via == "joint" and "바로 앞" in t.note and t.seconds < 0.3


def test_jitter_does_not_slow_the_arm_down(model, move, monkeypatch):
    """다듬지 않으면 꺾이는 데마다 가속 상한에 걸려 길 전체가 느려진다."""
    a, b = move
    clean, noisy = (_plan(model, a, b, _bent(b, wobble=x)) for x in (0.0, 0.1))
    assert noisy.via == "demo" and noisy.seconds < 1.15 * clean.seconds
    monkeypatch.setattr(TR, "smooth", lambda p: p)
    assert _plan(model, a, b, _bent(b, wobble=0.1)).seconds > 1.3 * clean.seconds, "전제: 안 다듬으면 느리다"


def test_the_model_is_asked_about_the_flange(model, move):
    a, b = move
    m = model.with_tool(Tool(tcp=(0.0, 0.0, 0.19), stroke_m=0.08))
    fake = Fake(_bent(b))
    t = m.plan_to(m.fk(b), a, floor_m=None, paths=fake)
    assert t.via == "demo" and np.allclose(fake.asked[0], model.fk(b), atol=1e-9)


# ── 못 쓰면 관절 직선으로, 그리고 **왜인지 말한다** ──

@pytest.mark.parametrize("make, why", [
    (lambda b: _bent(b, off_deg=60), "끝이 목표와 멉니다"),
    (lambda b: lambda q: q + np.zeros((60, 1)), "끝이 목표와 멉니다"),
])
def test_a_bad_chunk_falls_back_to_the_straight_joint_path(model, move, make, why):
    a, b = move
    t = _plan(model, a, b, make(b))
    assert t.ok and t.via == "joint" and (why in t.note or "안 풀립니다" in t.note)
    assert np.array_equal(t.q, model.plan_to(model.fk(b), a, floor_m=None, shape="joint").q)


def test_a_chunk_that_dips_below_the_floor_falls_back(model, move):
    a, b = move
    dip = lambda q: _bent(b)(q) + np.sin(np.pi * np.clip(np.arange(1, 61) / 30, 0, 1))[:, None] * np.radians([0, 50, 0, 0, 0, 0])  # noqa: E731
    line = model.plan_to(model.fk(b), a, floor_m=None, shape="joint")
    low = float(K.lowest_z(TR.land(np.vstack([a, dip(a)[:31]]), line.q[-1]), model.geom).min())
    floor = float(K.lowest_z(line.q, model.geom).min()) - 0.005
    assert low < floor - 0.01, "전제: 가짜 길이 바닥을 뚫는다"
    t = model.plan_to(model.fk(b), a, floor_m=floor, paths=Fake(dip))
    assert t.ok and t.via == "joint" and "바닥" in t.note


def test_places_no_demo_went_are_not_asked(model):
    rng = np.random.default_rng(0)
    far = [q for q in rng.uniform(*model.commandable().limits.T, (60, 6)) if model.prior.familiarity(model.fk(q)) > 150]
    fake = Fake(lambda q: np.repeat(q[None], 60, axis=0))
    t = model.plan_to(model.fk(far[0]), model.prior.probe_q[0], floor_m=None, paths=fake)
    assert "간 적 없는" in t.note and not fake.asked


def test_without_the_file_paths_still_come_out(model, move, tmp_path, monkeypatch, caplog):
    a, b = move
    monkeypatch.setattr(ikprior, "DATA_DIR", tmp_path)
    goaltraj.load.cache_clear()
    try:
        with caplog.at_level(logging.WARNING):
            t = model.plan_to(model.fk(b), a, floor_m=None)
            model.plan_to(model.fk(b), a, floor_m=None)
        assert t.ok and t.via == "joint" and "길 모델이 없습니다" in t.note
        assert len([r for r in caplog.records if "path model" in r.message]) == 1, "길을 만들 때마다 로그가 쌓인다"
    finally:
        goaltraj.load.cache_clear()


# ── 구운 파일과 굽는 도구 ──

def test_the_manifest_is_in_the_repo_and_names_the_file_we_ship():
    f = goaltraj.path("piper")
    meta = json.loads(f.with_suffix(".json").read_text())
    assert not [d for d in meta["datasets"] if "/sim_" in d or d.startswith("e2e/")]
    if not f.is_file():
        pytest.skip("구운 길 모델이 이 기계에 없다")
    assert hashlib.sha256(f.read_bytes()).hexdigest() == meta["sha256"], "파일과 기록이 다른 굽기에서 왔다"
    goaltraj.load.cache_clear()
    assert goaltraj.load("piper") is not None


def test_numpy_gives_what_lerobot_gives():
    """LeRobot 의 ACT 가 바뀌면(정규화 순서 · 이름) 여기서 걸린다. 가중치는 무작위다.

    따로 띄운다 — 굽는 도구가 `lerobot.policies` 를 바꿔치기해서 같은 프로세스의 다른 테스트가 다친다.
    """
    pytest.importorskip("lerobot")
    code = """
import sys; sys.path[:0] = ['tools', 'robot']
import numpy as np, torch, build_goal_traj as B
from piper_robot import goaltraj, ikprior
from piper_robot.armmodel import ArmModel
m = ArmModel.load('piper'); lim = m.limits; mid, half = lim.mean(1), (lim[:, 1] - lim[:, 0]) / 2
pol = B._policy(False, 'cpu').eval(); q = m.prior.probe_q[:5]; T = ikprior.flange(q[::-1], m.geom)
z = {f'w.{k}': v.numpy() for k, v in pol.model.state_dict().items() if not k.startswith('vae_')}
g = goaltraj.GoalTraj(z | {'mid': mid, 'half': half, 'heads': B.HEADS, 'meta': '{}'})
t = lambda x: torch.tensor(x, dtype=torch.float32)
with torch.no_grad():
    want = pol.model({'observation.state': t((q - mid) / half), 'observation.environment_state': t(ikprior.features(T))})[0].numpy() * half + mid
print('off', np.degrees(np.abs(np.stack([g.chunk(a, b) for a, b in zip(q, T)]) - want).max()))
"""
    r = subprocess.run([sys.executable, "-c", code], cwd=_REPO, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    assert float(r.stdout.split("off")[-1]) < 0.01
