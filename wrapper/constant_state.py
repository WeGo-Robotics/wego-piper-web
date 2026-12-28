"""학습 내내 멈춰 있던 state 칸을 학습 때 값으로 붙든다 — 정규화가 터져 NaN 이 나는 것을 막는다.

학습 데이터에서 한 번도 안 움직인 관절(한 팔만 쓴 양팔 녹화가 그렇다)은 표준편차가 0 이다. LeRobot 은
`(값 - 평균) / (표준편차 + 1e-8)` 로 나누므로, 추론에서 그 관절이 0.11 만 달라도 입력이 -11,000,000 이 된다.
fp16 에서는 무한대가 되고 액션이 전부 NaN 이다. MIN_MAX·분위수도 폭이 0 이면 같은 식으로 터진다.

그 칸은 **학습 범위로 잘라** 정규화에 넣는다. 정책은 학습 때 본 값만 받는다 — 어차피 움직인 예가 없어서 그 칸에서
배운 것도 없다. 학습 범위 안의 값은 그대로라, 잘못 골라도 멀쩡한 칸의 입력이 바뀌지 않는다.

- **최솟값 = 최댓값도 본다.** 표준편차만 보면 놓친다: 늘 99.69 인 그리퍼의 표준편차가 float32 집계 오차로
  0.125 로 저장된 학습이 실제로 있다 (2026-12-07).
- **출력(action)은 건드리지 않는다.** 되돌리는 식이 `예측 x 표준편차 + 평균` 이라 0 이면 그 관절은 정확히
  평균에 머문다. 1 로 바꾸면 예측 오차만큼 움직인다.
- **체크포인트 파일은 고치지 않는다.** 올린 전처리기에만 단계를 끼우므로 이미 학습한 것도 그대로 쓴다.

정책을 올리는 세 곳(lerobot_wrapper · start_policy_server · offline_eval)이 같이 부른다.
"""

from __future__ import annotations

import numpy as np

# 이보다 작은 폭은 안 움직인 것으로 본다. state 단위는 -100~100 이라 전체의 0.005% 다.
FLOOR = 1e-2

# 정규화 방식 → 나누는 폭을 만드는 통계 둘 (MEAN_STD 는 표준편차로 나누므로 따로 본다)
_SPAN = {"MIN_MAX": ("min", "max"), "QUANTILES": ("q01", "q99"), "QUANTILE10": ("q10", "q90")}


def held_range(stats: dict, mode: str) -> tuple[np.ndarray, np.ndarray] | None:
    """통계 → (하한, 상한). 붙들지 않는 칸은 ±inf, 붙들 칸이 하나도 없으면 None."""
    def get(name):
        v = stats.get(name)
        return None if v is None else np.asarray(v, dtype=np.float32).reshape(-1)

    if mode == "MEAN_STD":
        mean, std, lo, hi = get("mean"), get("std"), get("min"), get("max")
        if mean is None or std is None:
            return None
        still = std < FLOOR
        if lo is None or hi is None:
            lo = hi = mean
        else:
            still = still | (hi - lo < FLOOR)
    elif mode in _SPAN:
        lo, hi = (get(name) for name in _SPAN[mode])
        if lo is None or hi is None:
            return None
        still = hi - lo < FLOOR
    else:
        return None
    if not still.any():
        return None
    return np.where(still, lo, -np.inf), np.where(still, hi, np.inf)


def hold_constant_state(preprocessor, log=None) -> dict[str, dict[int, float]]:
    """전처리기의 정규화 바로 앞에 붙드는 단계를 끼운다. 붙든 칸 {state 키: {번호: 값}} 을 돌려준다."""
    from lerobot.configs.types import FeatureType
    from lerobot.processor import NormalizerProcessorStep, ObservationProcessorStep

    class HoldConstantState(ObservationProcessorStep):
        def __init__(self, ranges):
            self.ranges = ranges

        def observation(self, observation):
            import torch

            for key, (lo, hi) in self.ranges.items():
                if key in observation:
                    x = torch.as_tensor(observation[key])
                    observation[key] = torch.clamp(x, torch.as_tensor(lo).to(x), torch.as_tensor(hi).to(x))
            return observation

        def transform_features(self, features):
            return features

    held: dict[str, dict[int, float]] = {}
    steps = []
    for step in preprocessor.steps:
        if isinstance(step, NormalizerProcessorStep):
            ranges = {}
            for key, feature in step.features.items():
                only = step.normalize_observation_keys
                if feature.type not in (FeatureType.STATE, FeatureType.ENV) or (only is not None and key not in only):
                    continue
                mode = step.norm_map.get(feature.type)
                found = held_range((step.stats or {}).get(key) or {}, getattr(mode, "value", ""))
                if found is not None:
                    ranges[key] = found
                    held[key] = {int(i): float(found[0][i]) for i in np.flatnonzero(np.isfinite(found[0]))}
            if ranges:
                steps.append(HoldConstantState(ranges))
        steps.append(step)
    if held:
        preprocessor.steps = steps
        if log is not None:
            for key, dims in held.items():
                log("학습 데이터에서 움직이지 않은 입력을 학습 때 값으로 고정합니다 — "
                    f"{key}: " + ", ".join(f"{i}번={v:.2f}" for i, v in dims.items()))
    return held
