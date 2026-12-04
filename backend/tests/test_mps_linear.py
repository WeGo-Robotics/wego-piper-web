"""MPS 추론 — wrapper/mps_linear.py 와 lerobot_wrapper (feature/mac-host.md §2·§4-6).

1. 펴서 곱한 linear 가 원래 linear 와 같은 값을 낸다 — CPU 로 같은 경로를 밟는다
2. 다른 장치의 입력은 원래 forward 를 탄다
3. wrapper 는 장치가 mps 일 때만 걸고, 청크는 CPU 로 한 번 옮긴 뒤 후처리한다
"""

import re
import sys
from pathlib import Path

import pytest

from conftest import code_only

torch = pytest.importorskip("torch")

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "wrapper"))
from mps_linear import flatten_linear  # noqa: E402

_WRAPPER = (_REPO / "wrapper" / "lerobot_wrapper.py").read_text()


@pytest.fixture
def restore_linear(monkeypatch):
    # 클래스의 forward 를 바꾸는 패치다 — 테스트가 끝나면 되돌린다
    monkeypatch.setattr(torch.nn.Linear, "forward", torch.nn.Linear.forward)


@pytest.mark.parametrize("bias", [True, False])
@pytest.mark.parametrize("shape", [(602, 1, 512), (2, 3, 5, 512)])
def test_flattened_linear_gives_the_same_values(restore_linear, bias, shape):
    torch.manual_seed(0)
    lin = torch.nn.Linear(512, 64, bias=bias)
    x = torch.randn(*shape)
    with torch.no_grad():
        want = lin(x)
        flatten_linear(device_type="cpu")
        got = lin(x)
    assert got.shape == want.shape == (*shape[:-1], 64)
    torch.testing.assert_close(got, want)


def test_other_devices_keep_the_original_forward(restore_linear):
    lin = torch.nn.Linear(4, 3)
    seen = []
    original = torch.nn.Linear.forward

    def spy(self, x):
        seen.append(tuple(x.shape))
        return original(self, x)

    torch.nn.Linear.forward = spy
    flatten_linear()                 # mps 만 편다 — CPU 입력은 spy(= 원래 forward)로 간다
    lin(torch.randn(5, 1, 4))
    assert seen == [(5, 1, 4)]


def test_wrapper_flattens_only_on_mps():
    src = code_only(_WRAPPER)
    assert "from mps_linear import flatten_linear" in src
    assert re.search(r'if device\.type == "mps":\s*\n\s*flatten_linear\(\)', src)


def test_wrapper_moves_the_chunk_to_cpu_once_before_postprocessing():
    src = code_only(_WRAPPER)
    moved = src.index("action_chunk = action_chunk.float().cpu()")
    loop = src.index("for i in range(action_chunk.shape[0]):")
    assert moved < loop
    # RTC 원본은 사본이다 — 후처리와 메모리를 같이 쓰지 않는다
    assert "raw_chunk = action_chunk.numpy().copy()" in src
