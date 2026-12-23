"""화면의 한 점이 팔 기준으로 어디인가 — 시선 하나는 평면과, 시선 둘은 서로 만나는 곳 (feature/llm-direct-control.md §4-3).

순수 계산이다. 카메라의 자세(`view`)는 부르는 쪽이 준다 — 지금 그것을 아는 곳은 시뮬뿐이다(`World.camera_poses`).

`view` 는 `{"pos": [x,y,z], "mat": [9], "fovy": 세로 화각(도)}`, 길이는 m. 카메라는 자기 -z 를 보고 +x 가 화면 오른쪽,
+y 가 위다(MuJoCo 의 규칙). 화소는 왼쪽 위가 (0,0)이다. 답은 mm.
"""

from __future__ import annotations

import math

import numpy as np

Ray = tuple[np.ndarray, np.ndarray]

#: 두 시선이 이보다 나란하면 만나는 곳을 믿을 수 없다 (사이 각의 sin, 약 3°)
MIN_SPREAD = 0.05


def ray(view: dict, u: float, v: float, w: int, h: int) -> Ray:
    """화소 → (카메라 자리, 단위 방향)."""
    t = math.tan(math.radians(float(view["fovy"])) / 2)
    d = np.asarray(view["mat"], float).reshape(3, 3) @ np.array([(u / w * 2 - 1) * t * w / h, (1 - v / h * 2) * t, -1.0])
    return np.asarray(view["pos"], float), d / np.linalg.norm(d)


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
