"""시연 사전 — 학습용 데이터셋에서 구운 "사람이 쓴 자세" (feature/ai-ik-solver.md §5-3).

    seed(T)          말단 자세 → 관절각 **초안**. 작은 신경망 하나를 numpy 로 곱한다
    familiarity(T)   시연이 다닌 자리에서 얼마나 먼가 (mm 상당)
    orientations_near(xyz)   그 자리에서 사람이 쓴 손목 방향들, 많이 쓴 것부터

⚠ `seed` 는 답이 아니다. 혼자서는 중앙 2~3mm 어긋난다 — 수치해(`ArmModel.ik_far`)가 거기서 출발해 마무리하고
FK 가 검산한다. 그래서 사전이 틀려도 틀린 답이 나가지 않고, **없어도 된다**: 느려질 뿐이다.

굽는 것은 `tools/build_ik_prior.py` 이고 torch 는 거기에만 있다. 말단은 **플랜지(link6)** 다 — 외부 그리퍼는
부르는 쪽이 벗긴다.
"""

from __future__ import annotations

import json
import logging
from functools import cached_property
from pathlib import Path

import numpy as np

from piper_robot import kinematics as K
from piper_robot.joints import JOINT_CALIBRATION

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data"
#: 실려 온 것 대신 쓰는 폴더 — 팔 이름 → 구운 파일이 있는 자리. `armmodel.use_baked` 가 바꾼다
_FROM: dict[str, Path] = {}
#: 익숙함에서 방향 숫자 1 의 차이를 위치 몇 m 로 치나 (30° ≈ 52mm)
ROT_M = 0.1
#: 방향 후보 — 이 안의 시연 자세를 모으고(m), 이만큼 다르면(°) 다른 방향으로 친다
NEAR_M, SAME_DEG = 0.05, 30.0


def features(T: np.ndarray) -> np.ndarray:
    """말단 4x4 (N,4,4) → 신경망 입력 (N,9): 위치 3(m) + 회전 행렬의 첫 두 열.

    오일러각·쿼터니언이 아닌 이유 — 같은 자세가 두 숫자로 적히거나 ±180° 에서 끊기는 자리가 없다.
    """
    return np.concatenate([T[:, :3, 3], T[:, :3, 0], T[:, :3, 1]], axis=1)


def calibration() -> np.ndarray:
    return np.array([JOINT_CALIBRATION[j] for j in K.ARM_JOINTS], dtype=float)


def fingerprint(q: np.ndarray, geom: K.Geometry) -> dict:
    """구울 때 같이 싣는 것 — `stale` 이 이것으로 본다. `q` 는 여러 자세 (N,6)."""
    q = np.asarray(q, float)[:: max(len(q) // 8, 1)][:8]
    return {"calibration": calibration(), "check_q": q, "check_T": flange(q, geom)}


def flange(q: np.ndarray, geom: K.Geometry) -> np.ndarray:
    """관절각 (N,6) → 플랜지 (N,4,4)."""
    return np.concatenate([K.link_transforms(q[i:i + 20000], geom)[:, geom.tip_index]
                           for i in range(0, len(q), 20000)])


class IkPrior:
    """구운 파일 하나. `z` 는 npz 나 같은 이름의 dict 다."""

    def __init__(self, z, geom: K.Geometry) -> None:
        n = int(z["layers"])
        self._w = [np.asarray(z[f"w{i}"], dtype=np.float32) for i in range(n)]
        self._b = [np.asarray(z[f"b{i}"], dtype=np.float32) for i in range(n)]
        self._mid, self._half = np.asarray(z["mid"], float), np.asarray(z["half"], float)
        #: 시연이 다닌 칸마다 대표 자세 하나 (라디안) 와 거기 머문 프레임 수
        self.anchors = np.asarray(z["anchors"], dtype=float)
        self.counts = np.asarray(z["counts"], dtype=int)
        #: 굽는 데 쓰지 않은 에피소드의 자세 — 이 사전을 검산하는 고정 표본
        self.probe_q = np.asarray(z["probe_q"], dtype=float)
        self.meta: dict = json.loads(str(z["meta"]))
        self._geom = geom

    def seed(self, target: np.ndarray) -> np.ndarray:
        x = features(target[None]).astype(np.float32)
        last = len(self._w) - 1
        for i, (w, b) in enumerate(zip(self._w, self._b)):
            x = x @ w + b
            if i < last:
                x = x / (1.0 + np.exp(-np.maximum(x, -60.0)))      # SiLU
        return x[0].astype(float) * self._half + self._mid

    @cached_property
    def _anchor_T(self) -> np.ndarray:
        return flange(self.anchors, self._geom)

    @cached_property
    def _anchor_x(self) -> np.ndarray:
        return self._scaled(self._anchor_T)

    @staticmethod
    def _scaled(T: np.ndarray) -> np.ndarray:
        x = features(T)
        x[:, 3:] *= ROT_M
        return x.astype(np.float32)

    def familiarity(self, target: np.ndarray) -> float:
        """가장 가까운 시연 자세까지의 거리 (mm 상당). 작을수록 사람이 자주 간 자리다.

        ⚠ 사유이지 관문이 아니다 — 시연이 덮는 곳은 닿는 공간의 일부다. 익숙한 자리라고 안전한 것도 아니다.
        """
        d = self._anchor_x - self._scaled(target[None])
        return float(np.sqrt(np.einsum("ij,ij->i", d, d).min()) * 1000.0)

    def orientations_near(self, xyz: np.ndarray, k: int = 3, tool: np.ndarray | None = None,
                          radius: float = NEAR_M) -> list[tuple[np.ndarray, int]]:
        """그 위치(m) 근처에서 사람이 쓴 말단 회전 `(3x3, 머문 프레임 수)`, 많이 쓴 것부터 `k` 개까지.

        평균을 내지 않고 가장 가까이 있었던 자세의 것을 준다(많이 쓴 것을 고르면 못 닿는 후보가 11% → 16%). `tool` 은
        플랜지 → 말단(4x4)이고, 주면 `xyz` 가 그 말단의 자리다. ⚠ 그 방향으로 **정확히 거기** 닿는지는 안 본다. 부르는
        쪽이 푼다.
        """
        T = self._anchor_T if tool is None else self._anchor_T @ tool
        d = np.linalg.norm(T[:, :3, 3] - np.asarray(xyz, float), axis=1)
        i = np.flatnonzero(d < radius)
        if not len(i):
            return []
        R, n = T[i, :3, :3], self.counts[i]
        flat = R.reshape(len(i), 9)
        same = flat @ flat.T > 1.0 + 2.0 * np.cos(np.radians(SAME_DEG))       # trace(AᵀB) = 1 + 2cosθ
        left, out = np.ones(len(i), bool), []
        while left.any() and len(out) < k:
            top = int(np.argmax(np.where(left, same @ (n * left), -1)))
            group = same[top] & left
            best = int(np.argmin(np.where(group, d[i], np.inf)))
            out.append((R[best].copy(), int(n[group].sum())))
            left &= ~(group | same[best])
        return out


def stale(z, geom: K.Geometry) -> str:
    """구운 파일(사전 · 길 모델)을 지금 팔에 써도 되나. 안 되면 사유.

    해시 대신 **뜻으로** 본다 — 구울 때의 관절값을 지금 FK 에 넣어 같은 자리가 나오나. 메시 점만 바뀐
    지오메트리는 그대로 쓰고, 사슬이나 원점이 바뀌면 걸린다.
    """
    if not np.array_equal(np.asarray(z["calibration"], float), calibration()):
        return "joint calibration changed"
    if not np.allclose(flange(np.asarray(z["check_q"], float), geom), z["check_T"], atol=1e-5):
        return "arm geometry changed"
    return ""


def folder(name: str) -> Path:
    """구운 파일(사전 · 길 모델)을 읽는 자리."""
    return _FROM.get(name, DATA_DIR)


def load(name: str, geom: K.Geometry) -> IkPrior | None:
    """`{name}_ik_prior.npz`. 없거나 낡았거나 못 읽으면 `None` 과 로그 한 줄 — 풀이는 사전 없이 돈다."""
    path = folder(name) / f"{name}_ik_prior.npz"
    if not path.is_file():
        return None
    try:
        with np.load(path, allow_pickle=False) as z:
            why = stale(z, geom)
            if not why:
                return IkPrior(z, geom)
    except Exception as e:                      # 사전 때문에 팔을 못 쓰게 되면 안 된다
        why = f"unreadable ({type(e).__name__}: {e})"
    # 좌표계가 달라진 사전으로 시드를 내면 조용히 느려지기만 해서 아무도 모른다
    logger.warning("IK prior ignored, solving without it: %s: %s — python3 tools/build_ik_prior.py", path.name, why)
    return None
