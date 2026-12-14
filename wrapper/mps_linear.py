"""MPS 에서 `nn.Linear` 를 2차원으로 펴서 곱한다 (feature/mac-host.md §2).

MPS 는 3차원 이상 입력의 linear 를 느린 커널로 돈다. ACT 인코더는 시퀀스 우선 `(602, 1, 512)` 라
FFN linear 하나가 12.4ms 인데, 같은 곱을 `(1, 602, 512)` 로 하면 0.48ms 다(26배). 앞 차원을 펴서
곱하고 되접는 것은 같은 연산이고 출력은 CPU 와 비트 단위로 같다. ACT 청크 추론 134ms → 42.6ms
(Mac mini M6, 2026-11-04). SmolVLA 는 배치 우선이라 효과가 없다 — 걸어도 안 해친다.

클래스의 forward 를 바꾸므로 그 프로세스의 모든 Linear 에 닿는다 — 추론 프로세스 안에서만 건다.
"""

from __future__ import annotations


def flatten_linear(device_type: str = "mps") -> None:
    """`device_type` 장치에 있는 3차원 이상 입력만 편다. 나머지는 원래 forward 그대로다.

    `device_type` 은 테스트가 CPU 로 펴는 경로를 밟으려고 연다."""
    import torch
    import torch.nn.functional as F

    original = torch.nn.Linear.forward

    def forward(self, x):
        if x.dim() > 2 and x.device.type == device_type:
            return F.linear(x.reshape(-1, x.shape[-1]), self.weight, self.bias).reshape(*x.shape[:-1], self.out_features)
        return original(self, x)

    torch.nn.Linear.forward = forward
