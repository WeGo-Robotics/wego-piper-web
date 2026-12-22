"""길 모델 — (지금 관절, 목표 말단 자세) → 관절 청크 (feature/ai-ik-solver.md §4 · §5-2).

LeRobot 의 ACT 에서 **이미지만 뺀 것**이다. 학습용 데이터셋에서 "같은 에피소드의 뒤 프레임" 을 목표로 삼아 배웠고
(`tools/build_goal_traj.py` — torch 는 거기에만), 여기서는 그 가중치를 numpy 로 곱한다. 트랜스포머라도 토큰이
셋(잠재 · 지금 · 목표)뿐이라 1ms 대다.

⚠ **초안이다.** 끝은 중앙 5mm 어긋나고 첫 걸음은 튄다. 끝을 꽂고 시간을 다시 재고 검사하는 것은 `trajectory.plan` 이다.
⚠ **장면을 모른다.** 이미지를 안 보므로 길 위에 무엇이 있는지 모른다.

파일은 **저장소에 없다** — 릴리스 이미지에 실려 온다. 없으면 `plan` 이 관절 직선으로 간다.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache

import numpy as np

from piper_robot import ikprior

logger = logging.getLogger(__name__)

#: 청크의 시간 간격 (Hz) — 학습 데이터의 녹화 주기
FPS = 15


def path(name: str):
    return ikprior.DATA_DIR / f"{name}_goal_traj.npz"


def _norm(x: np.ndarray, w: dict, name: str) -> np.ndarray:
    m = x.mean(-1, keepdims=True)
    return (x - m) / np.sqrt(((x - m) ** 2).mean(-1, keepdims=True) + 1e-5) * w[f"{name}.weight"] + w[f"{name}.bias"]


def _linear(x: np.ndarray, w: dict, name: str) -> np.ndarray:
    return x @ w[f"{name}.weight"].T + w[f"{name}.bias"]


class GoalTraj:
    """구운 파일 하나. 이름은 LeRobot ACT 의 것을 그대로 쓴다 — 옮긴 것이 맞는지는 굽는 도구가 torch 와 대조한다."""

    def __init__(self, z) -> None:
        self.meta: dict = json.loads(str(z["meta"]))
        self._w = {k[2:]: np.asarray(z[k], np.float32) for k in z if k.startswith("w.")}
        self._mid, self._half = np.asarray(z["mid"], float), np.asarray(z["half"], float)
        self._heads = int(z["heads"])
        self._enc = 1 + max(int(k.split(".")[2]) for k in self._w if k.startswith("encoder.layers."))

    def _attend(self, q: np.ndarray, k: np.ndarray, v: np.ndarray, name: str) -> np.ndarray:
        n, d = self._heads, q.shape[-1]
        w, b = self._w[f"{name}.in_proj_weight"], self._w[f"{name}.in_proj_bias"]
        q, k, v = ((x @ w[i * d:(i + 1) * d].T + b[i * d:(i + 1) * d]).reshape(len(x), n, -1).swapaxes(0, 1)
                   for i, x in enumerate((q, k, v)))
        a = q @ k.swapaxes(1, 2) / np.sqrt(d / n)
        a = np.exp(a - a.max(-1, keepdims=True))
        a /= a.sum(-1, keepdims=True)
        return _linear((a @ v).swapaxes(0, 1).reshape(-1, d), self._w, f"{name}.out_proj")

    def _feed(self, x: np.ndarray, name: str) -> np.ndarray:
        return _linear(np.maximum(_linear(x, self._w, f"{name}.linear1"), 0.0), self._w, f"{name}.linear2")

    def chunk(self, q_now: np.ndarray, target: np.ndarray) -> np.ndarray:
        """관절 청크 (H,6) 라디안. `target` 은 **플랜지** 4x4 다. 0 번은 지금이 아니라 한 걸음 뒤다."""
        w = self._w
        state = ((q_now - self._mid) / self._half).astype(np.float32)
        goal = ikprior.features(target[None])[0].astype(np.float32)
        x = np.stack([w["encoder_latent_input_proj.bias"],                         # 추론에서 잠재는 0 이다
                      _linear(state, w, "encoder_robot_state_input_proj"),
                      _linear(goal, w, "encoder_env_state_input_proj")])
        pos = w["encoder_1d_feature_pos_embed.weight"]
        for i in range(self._enc):
            n = f"encoder.layers.{i}"
            x = _norm(x + self._attend(x + pos, x + pos, x, f"{n}.self_attn"), w, f"{n}.norm1")
            x = _norm(x + self._feed(x, n), w, f"{n}.norm2")
        n, at = "decoder.layers.0", w["decoder_pos_embed.weight"]
        y = _norm(self._attend(at, at, np.zeros_like(at), f"{n}.self_attn"), w, f"{n}.norm1")
        y = _norm(y + self._attend(y + at, x + pos, x, f"{n}.multihead_attn"), w, f"{n}.norm2")
        y = _norm(y + self._feed(y, n), w, f"{n}.norm3")
        return _linear(_norm(y, w, "decoder.norm"), w, "action_head").astype(float) * self._half + self._mid


@lru_cache(maxsize=4)
def load(name: str) -> GoalTraj | None:
    """`data/{name}_goal_traj.npz`. 없거나 낡았거나 못 읽으면 `None` 과 로그 한 줄."""
    from piper_robot.armmodel import ArmModel

    p = path(name)
    if not p.is_file():
        logger.warning("path model missing, planning straight joint paths: %s", p.name)
        return None
    try:
        with np.load(p, allow_pickle=False) as z:
            why = ikprior.stale(z, ArmModel.load(name).geom)
            if not why:
                return GoalTraj(dict(z))
    except Exception as e:                      # 길 모델 때문에 길을 못 만들게 되면 안 된다
        why = f"unreadable ({type(e).__name__}: {e})"
    logger.warning("path model ignored, planning straight joint paths: %s: %s — python3 tools/build_goal_traj.py",
                   p.name, why)
    return None
