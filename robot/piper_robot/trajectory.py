"""가는 길 — 지금 관절에서 목표 말단 자세까지의 관절 경유점 열 (feature/ai-ik-solver.md §5-2).

    ① 모양    생성기 하나. 지금은 `joint`(두 관절값을 곧게 잇는다)뿐이다
    ② 끝점    IK → q*. 못 풀면 거절한다 — 길을 그리지 않는다
    ③ 끝 꽂기  `land` — 생성기의 끝이 q* 와 어긋난 만큼을 도착까지 나눠 싣는다
    ④ 시간    `retime` — 길은 그대로 두고 속도·가속 상한 안으로 늘인다. 서서 출발, 서서 도착
    ⑤ 검사    `check` — 경유점마다 관절 한계·바닥·걸음, 끝점은 FK 로

③④⑤는 **생성기와 무관하다.** 무엇이 모양을 내든 끝은 정확하고, 속도는 상한 안이고, 바닥 아래로 가지 않는다.

⚠ **장면을 모른다.** 보는 것은 팔 자신(한계·바닥)뿐이다 — 물체·통·다른 팔은 이 경유점 열을 받는 쪽이 본다.
⚠ **말단은 곧게 안 간다.** 내려가 쥐기처럼 집게가 직선이어야 하는 구간은 이것으로 만들지 않는다.

numpy 만 쓴다. 팔도 데몬도 필요 없다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np

from piper_robot import kinematics as K
from piper_robot.safety import FloorConfig

if TYPE_CHECKING:
    from piper_robot.armmodel import ArmModel

#: 관절 속도 상한 (°/초). 시연에서 가장 빠른 관절의 p99 가 55~59 다.
VMAX_DEG = 60.0
#: 관절 가속 상한 (°/초²). 시연 p99 — 움직이는 순간의 가장 빠른 관절, 2프레임(0.13초) 간격 중앙차분.
#: 1프레임 간격으로 재면 407 이지만 그 차이는 15Hz 기록의 양자화 잡음이다 (`tools/ik_probe.py accel`).
AMAX_DEG = 280.0
#: 경유점 간격 (Hz)
HZ = 30.0
#: 검사가 봐주는 반올림 몫
_EPS = 1e-6


@dataclass(frozen=True)
class Trajectory:
    """경유점 열, 또는 **왜 못 만들었는지.**"""

    ok: bool
    q: np.ndarray            # (N,6) 라디안. 0 번이 지금 자세, 마지막이 목표. 실패면 검사하던 길(없으면 (0,6))
    via: str                 # 모양을 낸 생성기 — "joint"
    hz: float = HZ
    seed: str = ""           # 끝점이 어느 시드로 풀렸나 — `armmodel.Solution.via`
    reason: str = ""
    at: int | None = None    # 걸린 경유점 번호. 길을 그리기 전에 거절했으면 None

    @property
    def seconds(self) -> float:
        return max(len(self.q) - 1, 0) / self.hz


def min_jerk(s: np.ndarray) -> np.ndarray:
    """0→1. 양 끝에서 속도와 가속이 0 이다."""
    return s ** 3 * (10.0 + s * (-15.0 + 6.0 * s))


def land(path: np.ndarray, q_goal: np.ndarray, arrive: int | None = None) -> np.ndarray:
    """길의 끝을 정확한 해에 꽂는다. `arrive` 번째 점이 `q_goal` 이 되고 그 뒤는 잘린다.

    보정을 min-jerk 로 0→1 올려 더하므로 출발점은 안 움직이고 끝에서 홱 꺾이지 않는다.
    """
    p = np.asarray(path, dtype=float)
    p = p[: len(p) if arrive is None else arrive + 1]
    w = min_jerk(np.linspace(0.0, 1.0, len(p)))[:, None]
    out = p + w * (q_goal - p[-1])
    out[-1] = q_goal
    return out


def peak_rates(q: np.ndarray, hz: float) -> tuple[float, float]:
    """경유점 열의 최고 관절 속도·가속 (rad). **앞뒤로 서 있는 것까지 센다** — 첫 걸음이 튀는 것도 가속이다."""
    step = np.diff(np.vstack([q[:1], q, q[-1:]]), axis=0)
    return float(np.abs(step).max()) * hz, float(np.abs(np.diff(step, axis=0)).max()) * hz * hz


def retime(path: np.ndarray, vmax: float, amax: float, hz: float = HZ) -> np.ndarray:
    """길 위의 자리는 그대로 두고 시간만 다시 매긴다. 상한 안에서 가장 짧은 쪽으로."""
    d = np.r_[0.0, np.cumsum(np.abs(np.diff(path, axis=0)).max(axis=1))]
    length = float(d[-1])
    if length < 1e-9:
        return path[[0, -1]].copy()
    keep = np.r_[True, np.diff(d) > 0]            # 제자리 구간은 보간을 못 한다
    keep[-1] = True
    u, p = d[keep], path[keep]
    # 곧은 길이면 이 값이 답이다 (min-jerk 의 최고 속도 1.875 L/T, 최고 가속 5.7735 L/T²)
    n = max(1.875 * length / vmax, math.sqrt(5.7735 * length / amax)) * hz
    while True:
        k = max(int(math.ceil(n)), 1)
        x = min_jerk(np.linspace(0.0, 1.0, k + 1)) * length
        q = np.stack([np.interp(x, u, p[:, j]) for j in range(p.shape[1])], axis=1)
        q[0], q[-1] = path[0], path[-1]
        v, a = peak_rates(q, hz)
        over = max(v / vmax, math.sqrt(a / amax))
        if over <= 1.0 + _EPS:
            return q
        n = max(k * over, k + 1)                  # 굽은 길은 꺾이는 데서 가속이 더 든다


def check(model: "ArmModel", q: np.ndarray, target: np.ndarray, *, floor_m: float | None,
          vmax: float, amax: float, hz: float) -> tuple[str, int | None]:
    """`(사유, 경유점 번호)`. 사유가 비어 있으면 통과다."""
    if not np.isfinite(q).all():
        return "경유점에 숫자가 아닌 값이 있습니다", int(np.flatnonzero(~np.isfinite(q).all(axis=1))[0])
    # 팔은 한계 밖에 앉아 있기도 한다(접힌 자세 — `K.IK_LIMIT_MARGIN_DEG`). 지금보다 더 나가지만 않으면 된다
    lo, hi = np.minimum(model.limits[:, 0], q[0]), np.maximum(model.limits[:, 1], q[0])
    out = (q < lo - _EPS) | (q > hi + _EPS)
    if out.any():
        i = int(np.flatnonzero(out.any(axis=1))[0])
        return f"관절 {int(np.flatnonzero(out[i])[0]) + 1} 이 한계를 넘습니다", i
    if floor_m is not None:
        z = K.lowest_z(q, model.geom, model.tool)
        # 이미 아래에 있으면 올라오는 길만 연다 (`safety.floor_guard` 와 같은 뜻)
        low = z < min(floor_m, z[0]) - _EPS
        if z[0] < floor_m and z[-1] <= z[0]:
            low[-1] = True
        if low.any():
            i = int(np.flatnonzero(low)[0])
            return f"바닥 한계 아래로 내려갑니다 ({z[i] * 100:.1f}cm < {floor_m * 100:.1f}cm)", i
    v, a = peak_rates(q, hz)
    if v > vmax * (1 + 1e-3) or a > amax * (1 + 1e-3):
        return f"너무 빠릅니다 ({math.degrees(v):.0f}°/초, {math.degrees(a):.0f}°/초²)", None
    pos_mm, rot_deg = model.pose_gap(q[-1], target)
    # IK 의 허용 오차는 플랜지의 것이다. 외부 그리퍼가 달려 있으면 남은 자세 오차가 팔 길이만큼 벌어진다
    arm_mm = 0.0 if model.tool is None else float(np.linalg.norm(np.asarray(model.tool.T)[:3, 3])) * 1000.0
    if pos_mm > model.tol_mm + arm_mm * math.radians(model.tol_deg) or rot_deg > model.tol_deg:
        return f"끝점이 목표와 어긋납니다 ({pos_mm:.1f}mm, {rot_deg:.1f}°)", len(q) - 1
    return "", None


def plan(model: "ArmModel", target: np.ndarray, current: np.ndarray, *,
         floor_m: float | None = FloorConfig.min_z, vmax_deg: float = VMAX_DEG,
         amax_deg: float = AMAX_DEG, hz: float = HZ) -> Trajectory:
    """`ArmModel.plan_to` 의 몸통. `floor_m` 은 `base_link` 기준 높이, `None` 이면 바닥을 안 본다."""
    q0 = np.asarray(current, dtype=float)
    vmax, amax = math.radians(vmax_deg), math.radians(amax_deg)
    # ⚠ 끝점은 **명령할 수 있는 범위**에서 푼다. URDF 한계로 풀면 robotd 가 ±100 에서 잘라 팔이 목표에 안 선다
    model = model.commandable()
    sol = model.ik_far(target, q0)
    if not sol.ok:
        return Trajectory(False, np.empty((0, len(q0))), "joint", hz, reason=sol.reason)
    path = land(np.stack([q0, sol.q]), sol.q)     # 곧은 길은 보정이 0 이다 — 생성기가 늘어도 같은 길을 탄다
    out = Trajectory(True, retime(path, vmax, amax, hz), "joint", hz, seed=sol.via)
    reason, at = check(model, out.q, target, floor_m=floor_m, vmax=vmax, amax=amax, hz=hz)
    return replace(out, ok=False, reason=reason, at=at) if reason else out
