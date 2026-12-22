"""시험 창 — 길을 내 보는 것과 가상환경에서 걷는 것 (feature/ai-ik-solver.md §5-6).

팔과 릴레이는 가짜다. 실제 시뮬로 걷는 것은 화면으로 확인했고(§6-5), 여기는 멈춤 · 가드 · 재는 식을 지킨다.
"""

import os
import subprocess
import sys
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from piper_robot import ikprior
from piper_robot import kinematics as K
from piper_robot.armmodel import ArmModel

from app.main import app
from app.services import goal_models as GM
from app.services import goal_sim as GS
from app.services import goal_trial as GT
from app.services import sim_robot_client
from app.services.relay import _norm_from_rad

pytestmark = pytest.mark.skipif(not (ikprior.DATA_DIR / "piper_goal_traj.npz").is_file(), reason="구운 길 모델이 이 기계에 없다")

A = np.radians([0.0, 60.0, -60.0, 0.0, 30.0, 0.0])
B = np.radians([25.0, 75.0, -55.0, 5.0, 35.0, 10.0])


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(GM.settings, "goal_models_dir", tmp_path / "gm")
    # 두 에피소드짜리 시연 하나
    move = lambda a, b: a + (b - a) * np.linspace(0, 1, 40)[:, None]                     # noqa: E731
    got = {"": {0: move(A, B), 1: move(B, A)}}
    monkeypatch.setattr(GT, "frames", lambda name: got if name == "org/d" else (_ for _ in ()).throw(LookupError("데이터셋이 없습니다")))
    return TestClient(app)


def frame(i, ep=0):
    return {"kind": "frame", "frame": {"dataset": "org/d", "episode": ep, "frame": i}}


def plan(api, start, target, model="default"):
    return api.post("/api/goal-models/plan", json={"model": model, "start": start, "target": target})


# ── 길 내기 ──


def test_one_target_is_drawn_every_way_from_the_same_start(api):
    r = plan(api, frame(0), frame(39)).json()
    assert [p["key"] for p in r["paths"]] == ["model", "joint", "demo"], "쓰는 중인 것과 같은 모델이면 두 번 그리지 않는다"
    first = [np.array(p["sticks"][0]) for p in r["paths"]]
    assert all(np.allclose(x, first[0], atol=0.2) for x in first), "출발이 다르면 견줄 수 없다"
    for p in r["paths"]:
        assert np.array(p["sticks"]).shape[1:] == (6, 3)
        assert np.allclose(p["sticks"][-1], r["paths"][0]["sticks"][-1], atol=1.5), p["key"]
    m, j, _ = r["paths"]
    assert j["via"] == "joint" and j["land_deg"] == 0 and m["end_mm"] <= 0.5
    assert m["via"] == "demo" and m["land_deg"] > 0, "끝을 얼마나 옮겼는지 안 말하면 끝 오차만 보고 모델이 정확한 줄 안다"
    # 다른 에피소드로 가는 이동에는 견줄 시연이 없다
    assert [p["key"] for p in plan(api, frame(0), frame(39, ep=1)).json()["paths"]] == ["model", "joint"]


def test_the_target_reads_back_as_the_same_coordinates(api):
    """화면은 프레임으로 고른 목표를 좌표 칸에 채운다 — 그 숫자로 다시 내면 같은 자리여야 한다."""
    a = plan(api, {"kind": "park"}, frame(20)).json()
    b = plan(api, {"kind": "park"}, {"kind": "pose", "pose": a["target"]}).json()
    assert b["target"] == pytest.approx(a["target"], abs=0.2)
    assert np.allclose(a["paths"][0]["sticks"][-1], b["paths"][0]["sticks"][-1], atol=1.0)


@pytest.mark.parametrize("start,target,code", [
    (frame(400), frame(0), 400), (frame(0, ep=9), frame(0), 404), ({"kind": "frame"}, frame(0), 400),
    ({"kind": "arm", "arm": "nope"}, frame(0), 404)])
def test_what_cannot_be_read_is_refused_with_a_reason(api, start, target, code):
    r = plan(api, start, target)
    assert r.status_code == code and r.json()["detail"]


def test_a_target_out_of_reach_comes_back_as_no_path(api):
    far = {"kind": "pose", "pose": {"x": 2000, "y": 0, "z": 300, "rx": 180, "ry": 0, "rz": 0}}
    r = plan(api, frame(0), far)
    assert r.status_code == 200
    assert all(not p["ok"] and p["reason"] and p["sticks"] == [] for p in r.json()["paths"])


def test_the_compared_targets_stay_the_same_ten(api, monkeypatch):
    monkeypatch.setattr(GT, "TRIED", 15)
    monkeypatch.setattr(GT, "_case_sets", lambda _rid: [])
    assert api.get("/api/goal-models/default/cases").json()["compare"] == []
    monkeypatch.setattr(GT, "_case_sets", lambda _rid: ["org/d"])
    got = api.get("/api/goal-models/default/cases").json()
    assert len(got["compare"]) == GT.COMPARE, "데이터셋이 없던 때의 빈 목록이 굳으면 안 된다"
    assert {c["inside"] for c in got["compare"]} == {True, False}
    assert api.get("/api/goal-models/default/cases").json() == got
    assert all(plan(api, {"kind": "frame", "frame": c["start"]}, {"kind": "frame", "frame": c["target"]}).status_code == 200
               for c in got["compare"][:2])


# ── 재는 식 ──


def test_lagging_is_not_straying_but_stopping_short_is():
    path = A + (B - A) * np.linspace(0, 1, 60)[:, None]
    late = np.vstack([np.repeat(path[:1], 10, axis=0), path])
    assert GS.off_path(path, late) < 1e-6
    assert GS.off_path(path, path[:30]) > 10, "가다 만 것이 안 벌어진 것으로 나오면 안 된다"
    bent = path.copy()
    bent[20:40, 3] += np.radians(3)
    assert 2 < GS.off_path(path, bent) <= 3


def test_only_the_arm_and_what_it_carries_can_touch():
    things = {"world", "bin", "box"}
    pairs = [["box", "world"], ["piper_base", "world"], ["cube", "world"], ["cube", "finger_l"]]
    assert GS.touching(pairs, things, ignore="cube") == set(), "놓여 있는 물체는 건드린 것이 아니다"
    assert GS.touching(pairs, things, carried="cube", ignore="cube") == {"world"}, "든 블럭이 끌리면 건드린 것이다"
    assert GS.touching([["bin", "finger_l"]], things) == {"bin"}


def test_the_simulator_remembers_a_touch_that_already_ended():
    pytest.importorskip("mujoco")
    from piper_sim.world import World

    w = World()
    w.start()
    try:
        assert w.contacts() == []
        time.sleep(0.2)
        assert ["cube", "world"] in w.contacts()
        w.place("cube", 0.35, 0.1, z=0.3, yaw_deg=30)        # 공중 — 지금은 안 닿아 있다
        w.contacts()
        w.place("cube", 0.35, 0.1)
        time.sleep(0.1)
        w.place("cube", 0.35, 0.1, z=0.5)
        assert ["cube", "world"] in w.contacts(False), "부른 순간의 접촉만 주면 스친 것을 놓친다"
        time.sleep(0.05)
        assert w.contacts(False) == [], "끄면 안 센다"
    finally:
        w.stop()


# ── 가상환경에서 걷기 ──


class Arm:
    """시킨 자리에 바로 가 있는 팔 하나와 릴레이 하나."""

    def __init__(self):
        self.values, self.linked = {**_norm_from_rad(A), "gripper": 0.0}, False

    # 상태 세그먼트
    def reader(self, _name):
        return self

    def read(self):
        return {"values": dict(self.values), "can_wall_ns": time.time_ns()}

    def writer(self, _name):
        return self

    def publish(self, values):
        self.values = dict(values)

    def close(self):
        pass

    # 릴레이
    def start(self, *_a):
        self.linked = True

    def stop(self, *_a):
        self.linked = False

    def get(self, _f):
        return self if self.linked else None


@pytest.fixture
def arm(monkeypatch):
    from piper_shm import arm as shm

    from app.services import relay

    a = Arm()
    monkeypatch.setattr(shm, "StateReader", a.reader)
    monkeypatch.setattr(shm, "StateWriter", a.writer)
    monkeypatch.setattr(relay, "relays", a)
    monkeypatch.setattr(sim_robot_client, "sim_available", lambda: True)
    monkeypatch.setattr(sim_robot_client, "call", lambda _m, *_a, default=None, **_k: default)
    yield a
    GS.goal_sim.stop()


def walk(api):
    return api.post("/api/goal-models/sim/start", json={"kind": "walk", "model": "default", "start": frame(0), "target": frame(39)})


def finish():
    t = time.time()
    while GS.goal_sim.is_running and time.time() - t < 15:
        time.sleep(0.02)
    assert not GS.goal_sim.is_running


def test_a_walk_goes_where_the_window_showed_and_is_recorded(api, arm):
    want = plan(api, frame(0), frame(39)).json()["paths"][0]
    assert walk(api).status_code == 200
    finish()
    s = api.get("/api/goal-models/sim").json()
    assert s["error"] == "" and s["off_deg"] < 0.1 and s["via"] == want["via"]
    end = K.norm_to_rad(np.array([[arm.values[j] for j in GT.JOINTS]]))[0]
    assert np.degrees(end) == pytest.approx(want["q"][-1], abs=0.1)
    assert not arm.linked, "릴레이를 놓지 않으면 수집 · 추론이 수동 조작 중으로 막힌다"
    row = api.get("/api/goal-models/default/trials").json()["items"][0]
    assert row["kind"] == "walk" and row["off_deg"] == s["off_deg"]


def test_an_estop_ends_the_walk_and_leaves_no_result(api, arm):
    assert walk(api).status_code == 200
    time.sleep(0.4)
    arm.linked = False                                      # E-stop 은 릴레이를 닫는다 (`exclusivity._stop_teleop`)
    time.sleep(0.15)
    assert not GS.goal_sim.is_running
    held = dict(arm.values)
    time.sleep(0.15)
    assert arm.values == held
    assert api.get("/api/goal-models/sim").json()["error"]
    assert api.get("/api/goal-models/default/trials").json()["items"] == [], "가다 만 것은 시험이 아니다"


def test_one_arm_has_one_driver(api, arm, monkeypatch):
    """조종 창 · 시연 · 시험은 같은 리더 세그먼트를 쓴다. 가드가 한쪽에만 있으면 나중에 연 것이 뺏는다."""
    from app.services import sim_demo, web_leader

    assert walk(api).status_code == 200
    assert walk(api).status_code == 409
    with pytest.raises(sim_demo.DemoError, match="길 모델 시험"):
        sim_demo.SimDemo().start()
    with pytest.raises(RuntimeError, match="길 모델 시험"):
        web_leader.web_leader.start("sim_follower1")
    api.post("/api/goal-models/sim/stop")
    assert not GS.goal_sim.is_running and not arm.linked
    for owner in (sim_demo.SimDemo, type(web_leader.web_leader)):
        with monkeypatch.context() as mp:
            mp.setattr(owner, "is_running", property(lambda _s: True))
            assert walk(api).status_code == 409


def test_an_old_simulator_is_named_before_anything_moves(api, arm, monkeypatch):
    objs = [{"id": "b", "label": "블럭", "movable": True, "pos": [0.3, 0, 0.02]}, {"id": "t", "label": "통", "movable": False, "pos": [0.35, -0.25, 0]}]
    monkeypatch.setattr(sim_robot_client, "call", lambda m, *_a, default=None, **_k: objs if m == "objects" else default)

    def old(method, *_a, **_k):
        raise RuntimeError(f"알 수 없는 메서드: {method}")
    monkeypatch.setattr(sim_robot_client, "call_strict", old)
    r = api.post("/api/goal-models/sim/start", json={"kind": "pick", "model": "default", "rounds": 2})
    assert r.status_code == 409 and "다시 시작" in r.json()["detail"]
    assert not arm.linked


def test_the_block_goes_where_people_reached_down(monkeypatch):
    """기본 가상환경의 통은 손목을 곧게 세우면 안 닿는다 — 사람이 기울인 대로 간다 (2026-12-22)."""
    m, _ = GT.kit("default")
    tray = {"id": "bin", "pos": [0.35, -0.25, 0.0]}
    x, y, R, R_bin = GS.goal_sim._spot(m, tray, [], np.random.default_rng(0))
    assert np.allclose(R[:, 2], [0, 0, -1]) and R_bin[2, 2] < -0.96
    for P in (GS.pose_at(R, x, y, GS.GRASP_Z), GS.pose_at(R_bin, 0.35, -0.25, GS.DROP_Z)):
        assert m.ik_far(P, m.home()).ok
    with pytest.raises(GS.DemoError):
        GS.goal_sim._spot(m, {"id": "bin", "pos": [0.9, 0.0, 0.0]}, [], np.random.default_rng(0))


# ── 게이트웨이의 numpy ──


def test_numpy_runs_single_threaded_here_but_children_choose_for_themselves():
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    code = "import app, os, sys; print('OPENBLAS_NUM_THREADS' in os.environ, 'numpy' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert out.stdout.split() == ["False", "True"]


def test_the_shared_arm_model_is_left_alone():
    before = ArmModel.load("piper").prior
    GT.kit("default")
    assert ArmModel.load("piper").prior is before
