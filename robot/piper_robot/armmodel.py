"""팔 하나의 기구학 모델 — **리더와 팔로워가 다른 팔이어도 되게.**

## 왜 이 층이 있나

6D 자세 텔레오퍼레이션의 요점은 관절을 복제하지 않는 것이다:

    리더 관절 ──FK──▶ 말단 6D ──IK──▶ 팔로워 관절

가운데 6D 자세만 건너가므로 **양쪽 팔의 관절 구성이 달라도 된다.** SO-101 처럼
축 수도 길이도 다른 팔을 팔로워로 붙이려는 것이 이 설계의 이유다 — 그 팔에
PIPER 의 관절값을 직접 대입할 수는 없다.

그래서 FK 도 IK 도 **팔마다 다른 모델**에서 나와야 한다. 이 파일이 그 자리다.

## 새 팔을 붙이려면

1. 그 팔의 URDF 로 지오메트리를 굽는다
   (`tools/build_arm_geometry.py --urdf ... --out .../so101_geometry.npz`)
2. `ArmModel.load("so101")`
3. 끝. FK·IK·야코비안·한계가 전부 그 파일에서 나온다

## 축 수가 달라도 된다

`ik` 는 감쇠 최소자승이라 야코비안이 (6,N) 이든 정사각이 아니어도 푼다.
5축 팔이면 6D 자세를 정확히는 못 맞추지만 **가장 가까운 자세**를 준다 —
그게 5축 팔로 할 수 있는 최선이고, 얼마나 못 맞췄는지(`pos_mm`/`rot_deg`)를
같이 돌려주므로 부르는 쪽이 판단할 수 있다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from piper_robot import ikprior
from piper_robot import kinematics as K
from piper_robot.joints import JOINT_CALIBRATION

if TYPE_CHECKING:
    from piper_robot.trajectory import Trajectory

DATA_DIR = Path(__file__).resolve().parent / "data"


@dataclass(frozen=True)
class Solution:
    """IK 결과. **못 푼 것과 코드가 고장난 것을 구분해서** 돌려준다."""

    ok: bool
    q: np.ndarray
    iters: int
    pos_mm: float
    rot_deg: float
    #: `ik_far` 가 어느 시드로 풀었나 — "prior"(시연 사전) · "current" · "home" · "random". 못 풀었거나 `ik` 면 ""
    via: str = ""

    @property
    def reason(self) -> str:
        if self.ok:
            return ""
        return (f"IK 가 목표에 못 닿았습니다 "
                f"(위치 {self.pos_mm:.0f}mm, 자세 {self.rot_deg:.0f}° 남음)")


def _gap(s: Solution) -> float:
    """남은 오차 하나로 — 어느 쪽이 더 가까운지 고를 때만 쓴다 (1mm 와 1° 를 같게)."""
    return s.pos_mm + s.rot_deg


class ArmModel:
    """한 팔의 FK·IK. 지오메트리 파일 하나에서 전부 나온다."""

    def __init__(self, name: str, geom: K.Geometry, limits: np.ndarray, tool=None,
                 prior: ikprior.IkPrior | None = None) -> None:
        self.name = name
        self.geom = geom
        self.limits = limits
        #: 팔 끝에 단 외부 그리퍼(`end_effector.Tool`). 있으면 FK·IK 의 말단이 **집게 중심**이다
        self.tool = tool
        #: 시연 사전 — `ik_far` 의 시드. 없어도 풀린다
        self.prior = prior

    def with_tool(self, tool) -> "ArmModel":
        """같은 팔에 그리퍼를 단 모델. `None` 이면 자기 자신 — `load` 는 캐시라 고쳐 쓰면 모두가 바뀐다."""
        return self if tool is None else ArmModel(self.name, self.geom, self.limits, tool, self.prior)

    def with_prior(self, prior: ikprior.IkPrior | None) -> "ArmModel":
        return ArmModel(self.name, self.geom, self.limits, self.tool, prior)

    def commandable(self) -> "ArmModel":
        """한계를 **캘리브레이션 표로 좁힌** 모델 — 여기서 나온 해는 팔에 그대로 명령할 수 있다.

        기본 한계는 URDF + 5° 라 실제로 앉아 있는 자세를 *표현* 하기 위한 것이고(joint5 ±75°),
        명령은 정규화 ±100(joint5 ±65°)에서 잘린다. 그 사이의 해를 명령하면 팔이 영영 못 간다.
        PIPER 가 아니면 표가 없으므로 자기 자신이다.
        """
        if self.name != "piper":
            return self
        cal = np.radians([JOINT_CALIBRATION[j] for j in K.ARM_JOINTS]) / 1000.0
        lim = np.stack([np.maximum(self.limits[:, 0], cal[:, 0]),
                        np.minimum(self.limits[:, 1], cal[:, 1])], axis=1)
        return ArmModel(self.name, self.geom, lim, self.tool, self.prior)

    # ── 만들기 ──

    @classmethod
    @lru_cache(maxsize=4)
    def load(cls, name: str = "piper") -> "ArmModel":
        """`data/{name}_geometry.npz` 에서. `piper` 는 기존 파일을 그대로 쓴다."""
        if name == "piper":
            return cls(name, K.geometry(), K.joint_limits(), prior=ikprior.load(name, K.geometry()))
        path = DATA_DIR / f"{name}_geometry.npz"
        if not path.is_file():
            raise FileNotFoundError(
                f"{name} 지오메트리가 없습니다: {path}\n"
                f"  python3 tools/build_arm_geometry.py --urdf <그 팔 URDF> --out {path}")
        with np.load(path, allow_pickle=False) as z:
            geom = K.Geometry(z)
            lim = z["limits"] if "limits" in z else None
        if lim is None:
            raise ValueError(f"{path} 에 관절 한계(limits)가 없습니다 — 다시 구우세요")
        # PIPER 와 같은 이유로 여유를 준다 — 실제 팔은 명목 한계 밖에 앉는다.
        m = math.radians(K.IK_LIMIT_MARGIN_DEG)
        return cls(name, geom, np.asarray(lim, dtype=float) + np.array([-m, m]), prior=ikprior.load(name, geom))

    @staticmethod
    def available() -> list[str]:
        """붙일 수 있는 팔 목록. 화면이 고르게 한다."""
        # ⚠ PIPER 것은 파일명이 `arm_geometry.npz` 다 — 팔이 하나뿐이던 시절에
        #   붙인 이름이라 여기 규칙(`{팔}_geometry.npz`)에 안 맞는다. 그대로
        #   훑으면 "arm" 이라는 없는 팔이 목록에 뜬다.
        found = {"piper"} if K.available() else set()
        found |= {p.name[: -len("_geometry.npz")]
                  for p in DATA_DIR.glob("*_geometry.npz")
                  if p.name != K.DATA.name}
        return sorted(found)

    # ── 기구학 ──

    #: 허용 오차. 자유도가 모자란 팔은 자세를 다 못 맞추므로 그쪽을 풀어 준다 —
    #: 안 풀면 **닿을 수 있는 자세인데도 늘 실패**라고 답한다.
    @property
    def tol_mm(self) -> float:
        return K.IK_TOL_MM

    @property
    def tol_deg(self) -> float:
        return K.IK_TOL_DEG if self.dof >= 6 else 25.0

    @property
    def dof(self) -> int:
        return int((self.geom.qidx >= 0).sum())

    def fk(self, q_rad: np.ndarray) -> np.ndarray:
        """관절각 → 말단 4x4. 외부 그리퍼가 달려 있으면 집게 중심이다."""
        T = K.link_transforms(np.atleast_2d(q_rad), self.geom)[0, self.geom.tip_index]
        return T if self.tool is None else T @ self.tool.T

    def end_pose(self, q_rad: np.ndarray) -> dict[str, int]:
        """관절각 → SDK 단위 6D 자세."""
        return K.end_pose(q_rad, self.geom)

    def lowest_z(self, q_rad: np.ndarray) -> float:
        """이 자세에서 팔의 최저점 (m). 바닥 검사에 쓴다."""
        return float(K.lowest_z(np.atleast_2d(q_rad), self.geom, self.tool)[0])

    def near_gimbal_lock(self, q_rad: np.ndarray) -> bool:
        return K.near_gimbal_lock(q_rad, self.geom)

    #: 6D 오차의 축별 가중 (위치3 + 자세3). **자유도가 모자란 팔에서 무엇을
    #: 포기할지 정하는 자리다.** 6축이면 다 맞출 수 있으므로 균등이 맞다.
    #: 5축(SO-101)은 임의 6D 를 원리적으로 못 맞춘다 — 위치를 우선한다.
    WEIGHTS_FULL = np.ones(6)
    WEIGHTS_POSITION_FIRST = np.array([1.0, 1.0, 1.0, 0.2, 0.2, 0.2])

    @property
    def weights(self) -> np.ndarray:
        return self.WEIGHTS_FULL if self.dof >= 6 else self.WEIGHTS_POSITION_FIRST

    def ik(self, target: np.ndarray, seed: np.ndarray) -> Solution:
        """말단 4x4 → 관절각. **`seed` 에서 출발한다** — 이어짐이 거기서 나온다."""
        return self._solve(target, seed)

    def _solve(self, target: np.ndarray, seed: np.ndarray,
               damping: float = K.IK_DAMPING, max_iters: int = K.IK_MAX_ITERS) -> Solution:
        tool = self.tool
        flange = target if tool is None else target @ np.linalg.inv(tool.T)
        r = K.ik(flange, seed, self.limits, geom=self.geom, weights=self.weights,
                 damping=damping, max_iters=max_iters, tol_mm=self.tol_mm, tol_deg=self.tol_deg)
        q = np.asarray(r["q"])
        pos_mm = float(r["pos_mm"])
        if tool is not None:
            # ⚠ 잔차는 **집게 중심에서** 잰다. 플랜지에서 자세가 1° 남으면 190mm 앞에서는 3.3mm 다 —
            #   플랜지 값을 그대로 주면 부르는 쪽이 실제보다 잘 맞은 줄 안다
            pos_mm = float(np.linalg.norm(self.fk(q)[:3, 3] - target[:3, 3]) * 1000.0)
        return Solution(bool(r["ok"]), q, int(r["iters"]), pos_mm, float(r["rot_deg"]))

    #: `ik_far` 의 무작위 재시작 횟수
    RESTARTS = 8
    #: 여기까지 풀어 보고 형편을 본다 (보통은 7회면 끝난다)
    EARLY = 10
    #: "거의 다 왔다" 의 기준(mm + °)과, 거기서 이어 풀 때의 감쇠 (평소는 `K.IK_DAMPING` 0.05)
    CLOSE = 10.0
    CLOSE_DAMPING = 0.01
    #: 사전을 **먼저** 쓰는 조건 — 목표가 지금에서 이보다 멀고(mm + °), 시연이 다닌 자리에서 이보다 가깝다(mm 상당).
    #: 둘 다가 아니면 지금 자세가 먼저다. 늘 먼저 쓰면 시연 밖에서 5° 옆으로 가는 데 일곱 번에 한 번꼴로
    #: 관절이 170° 돈다 — 같은 자세의 다른 해를 고르는 것이다 (실측 2026-12-22)
    NEAR = 100.0
    FAMILIAR = 50.0

    def settle(self, target: np.ndarray, seed: np.ndarray) -> Solution:
        """시드 하나로 끝까지. `ik` 와 달리 기어가는 것을 알아채고 이어서 푼다."""
        sol = self._solve(target, seed, max_iters=self.EARLY)
        if sol.ok:
            return sol
        # 벌써 거의 다 왔는데 안 끝났으면 막힌 것이 아니라 기어가는 것이다. 접힌 자세(손목 중심이 1축 위 —
        # 시연의 시작·끝이 거기다)처럼 특이점 근처에서는 감쇠가 걸음을 잘게 만든다. 여기서는 오차가
        # 작아 감쇠를 낮춰도 폭주하지 않는다
        spent, near = sol.iters, _gap(sol) < self.CLOSE
        sol = self._solve(target, sol.q, self.CLOSE_DAMPING if near else K.IK_DAMPING)
        spent += sol.iters
        if not sol.ok and not near and _gap(sol) < self.CLOSE:
            sol = self._solve(target, sol.q, self.CLOSE_DAMPING)
            spent += sol.iters
        return replace(sol, iters=spent)

    def ik_far(self, target: np.ndarray, current: np.ndarray) -> Solution:
        """**먼** 목표의 풀이. 시드를 차례로 바꿔 가며 처음 풀린 해를 준다 (feature/ai-ik-solver.md §5-1).

        순서는 시연 사전(`ikprior` — 있으면) · 지금 자세 · 한계 가운데 · 무작위다. 목표가 가깝거나 시연이
        간 적 없는 자리면 지금 자세가 사전보다 먼저다. 사전은 빠르게 할 뿐, 없어도 같은 목표가 풀린다.

        `ik` 는 시드 = 직전 해일 때 잘 풀린다. 목표가 한 번에 멀리 뛰면 시연이 실제로 간 자세도 넷 중
        하나는 못 푼다 — 못 가는 것이 아니라 그 시드에서 못 닿는 것이다.

        ⚠ 이어지는 조종에는 쓰지 않는다. 시드가 바뀌면 같은 자세의 **다른 해**로 건너뛸 수 있다.
        같은 (목표, 지금) 이면 늘 같은 답이다 — 무작위 시드도 고정이다.
        """
        rng = np.random.default_rng(0)
        seeds = [("current", current), ("home", self.home())]
        if self.prior is not None:
            flange = target if self.tool is None else target @ np.linalg.inv(self.tool.T)
            first = sum(self.pose_gap(current, target)) > self.NEAR and self.prior.familiarity(flange) < self.FAMILIAR
            seeds.insert(0 if first else 1, ("prior", self.prior.seed(flange).clip(*self.limits.T)))
        best, spent = None, 0
        for i in range(len(seeds) + self.RESTARTS):
            via, seed = seeds[i] if i < len(seeds) else ("random", rng.uniform(*self.limits.T))
            sol = self.settle(target, seed)
            spent += sol.iters
            if sol.ok:
                return replace(sol, iters=spent, via=via)
            if best is None or _gap(sol) < _gap(best):
                best = sol
        return replace(best, iters=spent)

    def plan_to(self, target: np.ndarray, current: np.ndarray, **kw) -> "Trajectory":
        """지금 관절에서 목표 말단 자세까지의 길. 인자와 순서는 `trajectory.plan`."""
        from piper_robot import trajectory

        return trajectory.plan(self, target, current, **kw)

    def pose_gap(self, q_rad: np.ndarray, target: np.ndarray) -> tuple[float, float]:
        """이 관절값의 말단이 목표에서 얼마나 떨어졌나 `(mm, °)`."""
        T = self.fk(q_rad)
        c = (np.trace(T[:3, :3].T @ target[:3, :3]) - 1.0) / 2.0
        return (float(np.linalg.norm(T[:3, 3] - target[:3, 3]) * 1000.0),
                math.degrees(math.acos(min(1.0, max(-1.0, c)))))

    def home(self) -> np.ndarray:
        """시드가 없을 때의 출발점. 한계의 가운데다 — 어느 가지에도 안 치우친다."""
        return self.limits.mean(axis=1)


def use_baked(name: str, folder: Path | None) -> None:
    """이 프로세스가 쓰는 시연 사전과 길 모델을 `folder` 의 것으로 바꾼다. `None` 이면 실려 온 것으로 돌아간다.

    `load` 가 돌려주는 공유 모델에 바로 걸린다. 그 전에 `with_tool` 로 만들어 둔 사본은 옛 사전을 들고 있다 — 길 모델은
    길을 만들 때마다 찾으므로 바뀐다. 섞여도 끝점은 수치해가 맞춘다.
    """
    from piper_robot import goaltraj

    if folder is None:
        ikprior._FROM.pop(name, None)
    else:
        ikprior._FROM[name] = Path(folder)
    goaltraj.load.cache_clear()
    m = ArmModel.load(name)
    m.prior = ikprior.load(name, m.geom)
