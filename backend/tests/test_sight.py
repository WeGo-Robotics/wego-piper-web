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


#: .117 위 카메라의 컬러 렌즈 (2026-12-29). 중심이 화면 한가운데에서 (-9, -4) 화소 비켜 있다
LENS = {"width": 640, "height": 480, "fx": 614.127, "fy": 612.625, "cx": 310.815, "cy": 235.818}


def real(views, cam="top"):
    return {k: v for k, v in views[cam].items() if k != "fovy"} | {"lens": LENS}


def shown(view, p, size) -> tuple[float, float]:
    """점(m)이 `size` 로 줄인 화면의 어느 화소인가 — `ray` 와 따로 적는다."""
    x, y, z = np.array(view["mat"]).reshape(3, 3).T @ (np.asarray(p) - view["pos"])
    n = view["lens"]
    return (n["cx"] - n["fx"] * x / z) * size[0] / n["width"], (n["cy"] + n["fy"] * y / z) * size[1] / n["height"]


@pytest.mark.parametrize("size", [(640, 480), (512, 384), (300, 225)])
def test_a_real_lens_is_not_centred_and_the_picture_may_be_shrunk(views, size):
    v = real(views)
    got = sight.plane(sight.ray(v, *shown(v, (0.36, 0.05, 0.04), size), *size), 40)
    assert [got[k] for k in "xyz"] == pytest.approx([360, 50, 40], abs=0.2)


def test_ignoring_where_the_lens_is_centred_misses_by_centimetres(views):
    """렌즈 값을 화각 하나로 줄이면 얼마나 틀리나 — 이 칸이 있는 까닭."""
    v = real(views)
    f = {"pos": v["pos"], "mat": v["mat"], "fovy": math.degrees(2 * math.atan(LENS["height"] / 2 / LENS["fy"]))}
    got = sight.plane(sight.ray(f, *shown(v, (0.36, 0.05, 0.0), SIZE), *SIZE), 0)
    assert 7 < math.hypot(got["x"] - 360, got["y"] - 50) < 20


def test_a_cropped_picture_is_refused_not_measured_wrong(views):
    with pytest.raises(ValueError, match="비율"):
        sight.ray(real(views), 10, 10, 640, 360)
    sight.ray(real(views), 10, 10, 301, 225)       # 줄이며 반올림한 만큼은 괜찮다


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


def test_a_height_is_read_where_the_other_lens_sees_it(views):
    """깊이 카메라는 컬러와 다른 자리·다른 렌즈다. 상자의 윗면·탁자·모서리·못 읽은 자리."""
    v = real(views)
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = np.reshape(v["mat"], (3, 3)) * (1, -1, -1), np.array(v["pos"]) + (0.0, 0.05, 0.0)
    b, a = np.mgrid[:400, :640]
    d = np.stack([(a - 320) / 400, (b - 200) / 400, np.ones(a.shape)], -1) @ T[:3, :3].T
    top, floor = ((z - T[2, 3]) / d[..., 2] for z in (0.04, 0.0))
    p = T[:3, 3] + d * top[..., None]
    box = (np.abs(p[..., 0] - 0.36) < 0.02) & (np.abs(p[..., 1] - 0.05) < 0.02)
    z = np.where(box, top, floor)
    p = T[:3, 3] + d * z[..., None]
    z[np.hypot(p[..., 0] - 0.30, p[..., 1] + 0.1) < 0.03] = 0
    depth = sight.Depth(z, 400, 400, 320, 200, T)

    def at(*p, size=(640, 480)):
        return sight.height(v, depth, *shown(v, p, size), *size)
    assert at(0.36, 0.05, 0.04) == at(0.36, 0.05, 0.04, size=(512, 384)) == pytest.approx(40, abs=0.1)
    assert at(0.45, -0.05, 0.0) == pytest.approx(0, abs=0.1)
    assert at(0.36, 0.0685, 0.04) == pytest.approx(40, abs=0.1), "물건의 끝을 눌렀는데 뒤의 탁자를 읽었다"
    assert at(0.30, -0.1, 0.0) is None
