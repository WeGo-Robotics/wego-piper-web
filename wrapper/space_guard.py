"""밖의 감시가 도는 추론을 세운다 (feature/space-middleware.md).

감시(Elbowroom 등)가 버스에 임대를 쓰고, 여기서 읽어 `held` 로 낸다. 메인 루프는 `held` 인 동안 마지막으로 **보낸** 명령을
다시 보내고(쥔 그리퍼의 지령도 그대로), 풀리면 정책을 처음부터 다시 돌린다 — 서 있는 동안의 예측은 낡았다.

- 감시가 손을 대다 끊기면 선다. 손을 댄 적이 없으면 아무 일도 없다.
- 버스를 못 읽으면 마지막으로 읽은 뒤 임대 시간이 지났을 때 — 손을 대고 있었다면 — 선다.
- 추론을 시작할 때 이미 끊겨 있던 감시는 지운다. 어제 죽은 감시가 오늘의 추론을 못 뜨게 하면 안 된다.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from piper_bus.contract import GUARD_TTL_MS

logger = logging.getLogger(__name__)

POLL_S = 0.02
BEAT_S = 0.3          # reader 키를 새로 쓰는 주기
GREET_S = 0.6         # 추론이 뜬 것을 감시가 알아채고 손을 댈 시간 — 첫 이동 전에 기다린다


RELEASE_S = 1.0       # 풀린 뒤 이 동안 선 자리에서 정책의 목표로 옮겨 간다


def ease(sent: dict[str, float], goal: dict[str, float], since: float) -> dict[str, float]:
    """선 자리 `sent` 에서 `goal` 로 — 새 청크의 첫 목표는 선 자리에서 떨어져 있어, 그대로 보내면 막 비킨 것 앞에서 팔이 튄다.
    그리퍼는 그대로 둔다: 쥐는 지령은 늦추지 않는다."""
    x = min(max(since / RELEASE_S, 0.0), 1.0)
    x = x * x * (3 - 2 * x)
    return {k: v if "gripper" in k or k not in sent else sent[k] + (v - sent[k]) * x for k, v in goal.items()}


class SpaceGuard:
    def __init__(self, bus: Any, arms: list[str]):
        self.bus, self.arms = bus, [a for a in arms if a]
        self.now: dict | None = None         # 지금 세우고 있는 것 {why, by, stale, arm}
        self._touched = False                # 마지막으로 읽었을 때 감시가 손을 대고 있었나
        self._read = time.monotonic()
        self._born = time.monotonic()
        self._end = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def held(self) -> bool:
        return self.now is not None

    def start(self) -> "SpaceGuard":
        try:
            for a in self.arms:
                g = self.bus.guard(a)
                if g is not None and g["stale"]:
                    logger.warning("%s 의 감시(%s)가 끊긴 채였다 — 지우고 감시 없이 시작한다", a, g["by"])
                    self.bus.drop_guard(a)
        except Exception as e:
            logger.warning("감시를 못 읽었다: %s", e)
        self._born = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="space-guard", daemon=True)
        self._thread.start()
        return self

    def _run(self) -> None:
        beat = 0.0
        while not self._end.is_set():
            self.poll()
            if time.monotonic() - beat >= BEAT_S:
                try:
                    for a in self.arms:
                        self.bus.put_guard_reader(a, {"can": "hold", "held": self.held})
                    beat = time.monotonic()
                except Exception:
                    pass
            self._end.wait(POLL_S)

    def poll(self) -> None:
        try:
            got = [(a, self.bus.guard(a)) for a in self.arms]
        except Exception as e:
            if self._touched and time.monotonic() - self._read > GUARD_TTL_MS / 1000:
                self._set({"why": "감시가 끊겼습니다", "by": "", "stale": True, "arm": self.arms[0]}, f" ({e})")
            return
        self._read, self._touched = time.monotonic(), any(g is not None for _, g in got)
        self._set(next(({"why": g["why"], "by": g["by"], "stale": g["stale"], "arm": a} for a, g in got if g and g["hold"]), None))

    def _set(self, now: dict | None, more: str = "") -> None:
        if (now is None) != (self.now is None):
            logger.info("Guard %s%s", f"HOLD — {now['by']}: {now['why']}" if now else "released", more)
        self.now = now

    def move(self, go: Callable[[Callable[[], bool]], Any], walk: Callable[[Callable[[], dict | None]], Any],
             running: Callable[[], bool]) -> Any:
        """초기 자세·원위치 같은 큰 이동. 감시가 손을 대고 있으면 처음부터 `walk`(천천히, 걸리면 섰다가 이어 간다)로 간다 —
        `go` 는 팔의 제 빠르기라 감시가 큰 여유를 두고, 섰다 다시 떠나기만 되풀이하며 못 닿는다(시뮬 실측 12-25).
        가는 도중에 세우면 거기서부터 걷는다."""
        while self._thread is not None and not self._touched and time.monotonic() - self._born < GREET_S:
            time.sleep(0.02)
        if not self._touched:
            hit = []

            def stop() -> bool:
                if self.held:
                    hit.append(1)
                return not running() or self.held

            got = go(stop)
            if not hit or not running():
                return got
        return walk(lambda: self.now)

    def close(self) -> None:
        """이제 못 세운다 — 종료 파킹은 세우지 않는다(바로 뒤에 토크를 끄므로 중간에 서면 팔이 떨어진다)."""
        self._end.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        self.now = None
        try:
            for a in self.arms:
                self.bus.drop_guard_reader(a)
        except Exception:
            pass
