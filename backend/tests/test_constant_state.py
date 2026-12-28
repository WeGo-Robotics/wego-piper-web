"""학습 내내 멈춰 있던 state 칸이 추론에서 NaN 을 내지 않는다 (wrapper/constant_state.py).

12-16 학습(양팔 14칸, 8번이 늘 -100)에서 실제로 났다: 관절이 -100.11 이면 입력이 -11,000,061 이 되고 fp16 에서 액션이 NaN.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "wrapper"))
from constant_state import held_range, hold_constant_state  # noqa: E402

STATE = "observation.state"


def _stats(**kw):
    return {k: np.asarray(v, dtype=np.float32) for k, v in kw.items()}


def test_only_the_still_channel_is_held():
    lo, hi = held_range(_stats(mean=[5, -100], std=[20, 0], min=[-40, -100], max=[60, -100]), "MEAN_STD")
    assert lo.tolist() == [-np.inf, -100] and hi.tolist() == [np.inf, -100]


def test_a_still_channel_whose_std_was_rounded_up_is_found():
    """12-07 학습의 그리퍼 — 최솟값과 최댓값이 같은데 표준편차는 0.125 로 저장돼 있다."""
    lo, _ = held_range(_stats(mean=[99.68996], std=[0.1254], min=[99.69], max=[99.69]), "MEAN_STD")
    assert lo[0] == np.float32(99.69)


def test_moving_channels_are_left_alone():
    assert held_range(_stats(mean=[5], std=[0.13], min=[99.4], max=[99.6]), "MEAN_STD") is None
    assert held_range(_stats(min=[-1], max=[1]), "MIN_MAX") is None
    assert held_range(_stats(mean=[0], std=[0]), "IDENTITY") is None


def test_without_min_max_the_mean_is_held():
    lo, hi = held_range(_stats(mean=[-100], std=[0]), "MEAN_STD")
    assert lo[0] == hi[0] == -100


@pytest.mark.parametrize("mode,a,b", [("MIN_MAX", "min", "max"), ("QUANTILES", "q01", "q99"),
                                      ("QUANTILE10", "q10", "q90")])
def test_other_modes_look_at_their_own_span(mode, a, b):
    lo, hi = held_range(_stats(**{a: [-10, 7], b: [10, 7]}), mode)
    assert lo.tolist() == [-np.inf, 7] and hi.tolist() == [np.inf, 7]


def _pipelines(std):
    pytest.importorskip("lerobot")
    from lerobot.configs.types import FeatureType, NormalizationMode, PolicyFeature
    from lerobot.processor import NormalizerProcessorStep, PolicyProcessorPipeline, UnnormalizerProcessorStep

    features = {STATE: PolicyFeature(FeatureType.STATE, (2,)), "action": PolicyFeature(FeatureType.ACTION, (2,))}
    norm = {FeatureType.STATE: NormalizationMode.MEAN_STD, FeatureType.ACTION: NormalizationMode.MEAN_STD}
    stats = {STATE: _stats(mean=[5, -100], std=std, min=[-40, -100], max=[60, -100]),
             "action": _stats(mean=[5, -100], std=[20, 0])}
    return (PolicyProcessorPipeline(steps=[NormalizerProcessorStep(features, norm, stats)]),
            UnnormalizerProcessorStep(features, norm, stats))


def test_a_nudged_joint_no_longer_blows_up_the_input():
    torch = pytest.importorskip("torch")
    pre, _ = _pipelines([20.0, 0.0])
    obs = {STATE: torch.tensor([[25.0, -100.11]])}
    assert abs(pre(dict(obs))[STATE][0, 1]) > 1e7  # 고치기 전 — 문제가 재현되는지부터

    said = []
    assert hold_constant_state(pre, said.append) == {STATE: {1: -100.0}}
    out = pre(dict(obs))[STATE]
    assert out.tolist() == [[1.0, 0.0]]
    assert torch.isfinite(out.half()).all()
    assert obs[STATE][0, 1] == pytest.approx(-100.11)  # 받은 관측은 그대로 — 기록·델타 복원이 같은 값을 쓴다
    assert len(said) == 1 and "1번=-100.00" in said[0]


def test_the_still_joint_keeps_its_mean_on_the_way_out():
    """출력은 일부러 안 고친다 — 표준편차 0 이면 예측이 무엇이든 그 관절은 학습 때 자리에 머문다."""
    torch = pytest.importorskip("torch")
    from lerobot.processor.converters import create_transition
    from lerobot.processor import TransitionKey

    _, post = _pipelines([20.0, 0.0])
    out = post(create_transition(action=torch.tensor([[1.0, 0.7]])))[TransitionKey.ACTION]
    assert out.tolist() == [[25.0, -100.0]]


def test_a_healthy_checkpoint_gets_no_extra_step():
    pre, _ = _pipelines([20.0, 3.0])
    pre.steps[0].stats[STATE]["max"] = np.asarray([60, -80], dtype=np.float32)
    before, said = list(pre.steps), []
    assert hold_constant_state(pre, said.append) == {}
    assert list(pre.steps) == before and not said


def test_every_loader_guards_its_preprocessor():
    """한 곳만 빠져도 그 길로 도는 추론이 다시 NaN 을 낸다."""
    for name in ("lerobot_wrapper.py", "start_policy_server.py", "offline_eval.py"):
        src = (_REPO / "wrapper" / name).read_text()
        assert src.index("= make_pre_post_processors(") < src.index("    hold_constant_state("), name
