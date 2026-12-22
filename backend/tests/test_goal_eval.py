"""`tools/goal_eval.py` 의 계산 — 좌표 재기와 저널 세기 (feature/llm-direct-control.md §7).

모델도 데몬도 안 부른다. 재는 도구가 틀리면 표가 통째로 거짓이 되므로 여기서 따로 본다.
"""

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import goal_eval as G  # noqa: E402

pytest.importorskip("mujoco")

POSE = [3.0, 95.0, -70.0, 0.0, 50.0, 85.0]
SIZE = (640, 480)


@pytest.fixture(scope="module")
def rays():
    return G.Rays()


def pixel(rays, cam: str, p) -> tuple[float, float]:
    """점(m)이 그 화면의 어느 화소인가 — 핀홀을 `ray` 와 따로 적는다."""
    rays.ray(cam, 0, 0, *SIZE, POSE)                       # 관절을 놓는다
    c = rays.mj.mj_name2id(rays.m, rays.mj.mjtObj.mjOBJ_CAMERA, cam.replace("sim_", ""))
    x, y, z = rays.d.cam_xmat[c].reshape(3, 3).T @ (np.asarray(p) - rays.d.cam_xpos[c])
    f = SIZE[1] / 2 / math.tan(math.radians(rays.m.cam_fovy[c]) / 2)
    return SIZE[0] / 2 - f * x / z, SIZE[1] / 2 + f * y / z


@pytest.mark.parametrize("cam", ["sim_top", "sim_front", "sim_wrist"])
def test_plane_finds_the_point_it_was_shown(rays, cam):
    p = (0.36, 0.05, 0.04)
    got = rays.plane(*rays.ray(cam, *pixel(rays, cam, p), *SIZE, POSE), 40)
    assert [got[k] for k in "xyz"] == pytest.approx([360, 50, 40], abs=0.2)


def test_two_views_find_the_height_too(rays):
    p = (0.33, -0.04, 0.025)
    a, b = (rays.ray(c, *pixel(rays, c, p), *SIZE, POSE) for c in ("sim_top", "sim_wrist"))
    got = rays.two(*a, *b)
    assert [got[k] for k in "xyz"] == pytest.approx([330, -40, 25], abs=0.2) and got["gap_mm"] < 0.2


def test_two_views_of_different_points_show_a_gap(rays):
    a = rays.ray("sim_top", *pixel(rays, "sim_top", (0.33, -0.04, 0.02)), *SIZE, POSE)
    b = rays.ray("sim_wrist", *pixel(rays, "sim_wrist", (0.37, 0.03, 0.02)), *SIZE, POSE)
    assert rays.two(*a, *b)["gap_mm"] > 10


def test_a_ray_that_never_meets_the_plane_says_so(rays):
    o = np.array([0.0, 0.0, 0.5])
    assert not rays.plane(o, np.array([0.0, 0.0, 1.0]), 0)["ok"]
    assert not rays.two(o, np.array([0.0, 0.0, -1.0]), o + 0.1, np.array([0.0, 0.0, -1.0]))["ok"]


def test_spots_do_not_move_when_more_are_asked_for():
    assert G.spots(20)[:5] == G.spots(5)
    assert all(0.28 <= x <= 0.42 and -0.12 <= y <= 0.12 for x, y in G.spots(50))


def test_journal_counts(tmp_path):
    rows = [{"kind": "start"},
            {"kind": "call", "call": "look", "args": {}, "code": "ok"},
            {"kind": "call", "call": "move", "args": {"path": [{"x": 1, "orient": "down"}, {"dz": -5}]}, "code": "ok"},
            {"kind": "call", "call": "move", "args": {"path": [{"x": 1}, {"dz": -90}]}, "code": "floor", "at": 2},
            {"kind": "call", "call": "move", "args": {"path": [{"gripper": 0}]}, "code": "ok"},
            {"kind": "stop", "summary": {"moves": 3, "empty_grasps": 1, "stops": 0}}]
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    got = G.read_journal([p])
    assert (got["moves"], got["empty"], got["rejected"]) == (3, 1, {"floor": 1})
    assert got["path_sizes"] == {"1": 1, "2": 2}
    assert got["kinds"] == {"abs": 2, "rel": 2, "rel_no": 1}     # 집게만 움직인 자세는 어느 쪽도 아니다


def test_a_run_that_never_reached_the_model_is_not_a_failure(tmp_path):
    p = tmp_path / "run.jsonl"
    p.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "limit",
                             "duration_ms": 1000, "total_cost_usd": 0, "num_turns": 1}))
    assert G.read_stream(p)["api_error"]


def test_wilson_stays_inside_zero_and_one():
    assert G.wilson(20, 20)[1] <= 1.0 + 1e-9 and G.wilson(0, 20)[0] >= -1e-9
    assert G.wilson(20, 20)[0] == pytest.approx(0.839, abs=0.001)
