"""화면의 점 → 팔 기준 좌표 (`app/services/sight.py`, feature/llm-direct-control.md §4-3).

카메라 자세는 진짜 세계(`World.camera_poses`)의 것을 쓴다 — 식과 카메라의 규칙(-z 를 본다, +y 가 위)이 어긋나면 여기서 걸린다.
"""

import math

import numpy as np
import pytest

from app.services import sight

pytest.importorskip("mujoco")

SIZE = (640, 480)
POSE_DEG = [3.0, 95.0, -70.0, 0.0, 50.0, 85.0]


@pytest.fixture(scope="module")
def views():
    import mujoco
    from piper_sim.scene import ARM_JOINTS
    from piper_sim.world import World

    w = World()
    for n, a in zip(ARM_JOINTS, POSE_DEG, strict=True):
        w.data.qpos[w.jm.qadr[n]] = math.radians(a)
    mujoco.mj_forward(w.model, w.data)
    return w.camera_poses()


def pixel(view, p) -> tuple[float, float]:
    """점(m)이 그 화면의 어느 화소인가 — 핀홀을 `ray` 와 따로 적는다."""
    x, y, z = np.array(view["mat"]).reshape(3, 3).T @ (np.asarray(p) - view["pos"])
    f = SIZE[1] / 2 / math.tan(math.radians(view["fovy"]) / 2)
    return SIZE[0] / 2 - f * x / z, SIZE[1] / 2 + f * y / z


def see(views, cam, p):
    return sight.ray(views[cam], *pixel(views[cam], p), *SIZE)


@pytest.mark.parametrize("cam", ["top", "front", "wrist"])
def test_plane_finds_the_point_it_was_shown(views, cam):
    got = sight.plane(see(views, cam, (0.36, 0.05, 0.04)), 40)
    assert got["source"] == "plane" and [got[k] for k in "xyz"] == pytest.approx([360, 50, 40], abs=0.2)


def test_a_point_off_the_table_is_not_pulled_back_onto_it(views):
    """시뮬 편집기의 `ray_to_table` 은 테이블 안으로 자른다. 재는 쪽이 자르면 틀린 답을 맞다고 한다."""
    got = sight.plane(see(views, "top", (1.4, 0.6, 0.0)), 0)
    assert [got["x"], got["y"]] == pytest.approx([1400, 600], abs=1)


def test_two_views_find_the_height_too(views):
    p = (0.33, -0.04, 0.025)
    got = sight.two_view(see(views, "top", p), see(views, "wrist", p))
    assert [got[k] for k in "xyz"] == pytest.approx([330, -40, 25], abs=0.2) and got["gap_mm"] < 0.2


def test_two_views_of_different_points_show_a_gap(views):
    a, b = see(views, "top", (0.33, -0.04, 0.02)), see(views, "wrist", (0.37, 0.03, 0.02))
    assert sight.two_view(a, b)["gap_mm"] > 10


def test_rays_that_meet_nothing_say_so():
    o, up, down = np.array([0.0, 0.0, 0.5]), np.array([0.0, 0.0, 1.0]), np.array([0.0, 0.0, -1.0])
    assert sight.plane((o, up), 0) is None
    assert sight.two_view((o, down), (o + 0.1, down)) is None
    behind = np.array([1.0, 0.0, 0.0])                    # 두 직선은 만나지만 한쪽 카메라의 뒤다
    assert sight.two_view((o, down), (np.array([1.0, 0.0, 0.0]), behind)) is None
