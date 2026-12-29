"""화면의 한 점이 팔 기준으로 어디인가 — 시선 하나는 평면(그 높이는 받거나 깊이로 읽는다)과, 시선 둘은 서로 만나는 곳
(feature/llm-direct-control.md §4-3).

순수 계산이다. 카메라의 자세(`view`)는 부르는 쪽이 준다(`goal_leader.camera_views` — 시뮬은 simd, 실물은 보정한 쪽이 버스에).

`view` 는 `{"pos": [x,y,z], "mat": [9], 렌즈}`, 길이는 m. 카메라는 자기 -z 를 보고 +x 가 화면 오른쪽, +y 가 위다(MuJoCo 의
규칙 — 광학 좌표(z 앞 · y 아래)의 자세는 y 와 z 열의 부호를 뒤집어 넣는다). 화소는 왼쪽 위가 (0,0)이다. 답은 mm.

렌즈는 둘 중 하나다:
- `"fovy": 세로 화각(도)` — 렌즈 중심이 화면 한가운데인 시뮬 카메라.
- `"lens": {"width","height","fx","fy","cx","cy"}` — 실물. 중심이 한가운데가 아니다: 무시하면 .117 의 위 카메라가 탁자에서
  11~15mm 틀린다(§7-4). 값은 **찍은 크기** 기준이고, 줄여 보낸 화면이면 여기서 비율을 맞춘다. 칸의 중심은 +0.5 다 —
  중심을 정수로 세는 librealsense·OpenCV 의 cx·cy 는 0.5 를 더해 넣는다. 휜 렌즈(왜곡)는 안 편다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

Ray = tuple[np.ndarray, np.ndarray]

#: 두 시선이 이보다 나란하면 만나는 곳을 믿을 수 없다 (사이 각의 sin, 약 3°)
MIN_SPREAD = 0.05
#: 깊이로 높이를 읽을 때 — 누른 자리 둘레(폭 640 화면의 화소) · 그 안에서 가장 가까운 면으로 치는 두께(m) · 적어도 이만큼은 읽혀야 한다.
#: 이 값들로 잰 오차가 §7-6 이다
AROUND_PX, NEAR_M, MIN_READ = 4, 0.015, 3


@dataclass(frozen=True)
class Depth:
    """화면이 찍힐 때의 깊이. `z` 는 **바로잡은** 거리(m, 0 = 못 읽음), 렌즈는 화소 중심이 정수(librealsense), `T` 는 팔에서 본 깊이 카메라(광학 좌표)."""

    z: np.ndarray
    fx: float
    fy: float
    cx: float
    cy: float
    T: np.ndarray


def ray(view: dict, u: float, v: float, w: int, h: int) -> Ray:
    """화소 → (카메라 자리, 단위 방향). 화면(`w`×`h`)의 비율이 렌즈의 것과 다르면 `ValueError` — 잘린 화면이면 답이 조용히 틀린다."""
    if n := view.get("lens"):
        W, H = float(n["width"]), float(n["height"])
        if abs(w / h * H / W - 1) > 0.01:        # 줄이며 반올림한 몫은 봐준다
            raise ValueError(f"화면({w}x{h})이 렌즈 값의 크기({W:g}x{H:g})와 비율이 다릅니다")
        x, y = (u * W / w - n["cx"]) / n["fx"], (n["cy"] - v * H / h) / n["fy"]
    else:
        t = math.tan(math.radians(float(view["fovy"])) / 2)
        x, y = (u / w * 2 - 1) * t * w / h, (1 - v / h * 2) * t
    d = np.asarray(view["mat"], float).reshape(3, 3) @ np.array([x, y, -1.0])
    return np.asarray(view["pos"], float), d / np.linalg.norm(d)


def height(view: dict, depth: Depth, u: float, v: float, w: int, h: int) -> float | None:
    """그 화소에 보이는 겉면의 높이(mm). 깊이와 컬러는 다른 렌즈라, 깊이를 펴서 이 화면에 다시 찍어 본다. 못 읽은 자리면 None."""
    b, a = np.nonzero(depth.z > 0)
    d = depth.z[b, a].astype(float)
    p = np.stack([(a - depth.cx) / depth.fx * d, (b - depth.cy) / depth.fy * d, d], 1) @ depth.T[:3, :3].T + depth.T[:3, 3]
    q = (p - np.asarray(view["pos"], float)) @ np.asarray(view["mat"], float).reshape(3, 3)
    far = -q[:, 2]                               # 카메라는 -z 를 본다
    p, q, far = p[far > 0], q[far > 0], far[far > 0]
    x, y = q[:, 0] / far, q[:, 1] / far
    if n := view.get("lens"):
        x, y = (x * n["fx"] + n["cx"]) * w / n["width"], (n["cy"] - y * n["fy"]) * h / n["height"]
    else:
        f = h / 2 / math.tan(math.radians(float(view["fovy"])) / 2)
        x, y = w / 2 + x * f, h / 2 - y * f
    r = AROUND_PX * w / 640
    on = (np.abs(x - u) <= r) & (np.abs(y - v) <= r)
    if on.sum() < MIN_READ:
        return None
    on &= far < np.percentile(far[on], 20) + NEAR_M          # 물건의 끝을 눌렀으면 뒤의 바닥이 아니라 물건이다
    return round(float(np.median(p[on, 2])) * 1000, 1)


def plane(r: Ray, z_mm: float) -> dict | None:
    """높이 `z_mm` 인 평면과 만나는 곳. 평행하거나 뒤로 가면 None."""
    o, d = r
    k = (z_mm / 1000 - o[2]) / d[2] if abs(d[2]) > 1e-6 else -1.0
    return None if k <= 0 else {"source": "plane", **_mm(o + k * d)}


def two_view(a: Ray, b: Ray) -> dict | None:
    """두 시선이 가장 가까워지는 곳의 가운데와, 거기서 벌어진 거리(`gap_mm`). 거의 나란하거나 카메라 뒤면 None."""
    (o1, d1), (o2, d2) = a, b
    n = np.cross(d1, d2)
    if np.linalg.norm(n) < MIN_SPREAD:
        return None
    s, t, _ = np.linalg.solve(np.column_stack([d1, -d2, n]), o2 - o1)
    if s <= 0 or t <= 0:
        return None
    p1, p2 = o1 + s * d1, o2 + t * d2
    return {"source": "two_view", **_mm((p1 + p2) / 2), "gap_mm": round(float(np.linalg.norm(p1 - p2)) * 1000, 1)}


def _mm(p) -> dict[str, float]:
    return {k: round(float(c) * 1000, 1) for k, c in zip("xyz", p, strict=True)}
