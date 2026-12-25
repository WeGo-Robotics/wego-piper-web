"""밖의 감시가 도는 추론을 세운다 (feature/space-middleware.md). 버스를 읽는 것은 `piper_bus.guard`, 여기는 추론이 서고 이어 가는 법.

메인 루프는 `held` 인 동안 마지막으로 **보낸** 명령을 다시 보내고(쥔 그리퍼의 지령도 그대로), 풀리면 정책을 처음부터 다시
돌린다 — 서 있는 동안의 예측은 낡았다. 종료 파킹은 세우지 않는다(바로 뒤에 토크를 끄므로 중간에 서면 팔이 떨어진다) — 그 전에 `close`.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from piper_bus.guard import GuardReader

GREET_S = 0.6         # 추론이 뜬 것을 감시가 알아채고 손을 댈 시간 — 첫 이동 전에 기다린다
RELEASE_S = 1.0       # 풀린 뒤 이 동안 선 자리에서 정책의 목표로 옮겨 간다


def ease(sent: dict[str, float], goal: dict[str, float], since: float) -> dict[str, float]:
    """선 자리 `sent` 에서 `goal` 로 — 새 청크의 첫 목표는 선 자리에서 떨어져 있어, 그대로 보내면 막 비킨 것 앞에서 팔이 튄다.
    그리퍼는 그대로 둔다: 쥐는 지령은 늦추지 않는다."""
    x = min(max(since / RELEASE_S, 0.0), 1.0)
    x = x * x * (3 - 2 * x)
    return {k: v if "gripper" in k or k not in sent else sent[k] + (v - sent[k]) * x for k, v in goal.items()}


class SpaceGuard(GuardReader):
    def move(self, go: Callable[[Callable[[], bool]], Any], walk: Callable[[Callable[[], dict | None]], Any],
             running: Callable[[], bool]) -> Any:
        """초기 자세·원위치 같은 큰 이동. 감시가 손을 대고 있으면 처음부터 `walk`(천천히, 걸리면 섰다가 이어 간다)로 간다 —
        `go` 는 팔의 제 빠르기라 감시가 큰 여유를 두고, 섰다 다시 떠나기만 되풀이하며 못 닿는다(시뮬 실측 12-25).
        가는 도중에 세우면 거기서부터 걷는다."""
        while self.greeting(GREET_S):
            time.sleep(0.02)
        if not self.touched:
            hit = []

            def stop() -> bool:
                if self.held:
                    hit.append(1)
                return not running() or self.held

            got = go(stop)
            if not hit or not running():
                return got
        return walk(lambda: self.now)
