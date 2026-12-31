"""가드 임대를 듣는 쪽 — 팔을 움직이는 프로세스마다 하나 (feature/space-middleware.md "세우기").

감시(Elbowroom 등)가 버스에 임대를 쓰고, 여기서 읽어 `now`(세우고 있는 것)와 `scale`(늦추라는 것) · `walls`(가까운 것들)로 낸다. 어떻게 서고 어떻게
이어 가는지는 부르는 쪽의 일이다 — 추론은 `wrapper/space_guard.py`, 텔레옵은 게이트웨이의 `services/guarded_writer.py`.

- 감시가 손을 대다 끊기면 선다. 손을 댄 적이 없으면 아무 일도 없다.
- 버스를 못 읽으면 마지막으로 읽은 뒤 임대 시간이 지났을 때 — 손을 대고 있었다면 — 선다.
- 시작할 때 이미 끊겨 있던 감시는 지운다. 어제 죽은 감시가 오늘의 일을 못 뜨게 하면 안 된다.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from piper_bus.contract import GUARD_TTL_MS

logger = logging.getLogger(__name__)

POLL_S = 0.02
BEAT_S = 0.1          # reader 키를 새로 쓰는 주기


def slide(want: dict[str, float], walls: list[dict], moved: dict[str, float]) -> dict[str, float]:
    """가고 싶은 관절 속도(정규화/초)에 가장 가까우면서 벽마다 정한 빠르기보다 빨리 다가가지 않는 속도 — 벽에 비스듬히 밀면 벽을 따라간다.
    `moved` 는 벽을 잰 자세에서 그새 옮긴 만큼. 가고 싶은 데가 없으면 0 이다: 벽이 팔을 미는 일은 없다. 다 지킬 길이 없어도 0 이다."""
    v, rows = dict(want), []
    for w in walls:
        pull = {j: float(x) for j, x in w["pull"].items() if j in v}
        n2 = sum(x * x for x in pull.values())
        if n2 > 1e-12:
            room = w["room"] + sum(x * moved.get(j, 0.0) for j, x in pull.items())
            rows.append((pull, n2, -max(room, 0.0) / max(w["within"], 0.02)))
    push = [0.0] * len(rows)
    for _ in range(100):                   # Hildreth — 벽마다 번갈아 고친다
        worst = 0.0
        for i, (pull, n2, least) in enumerate(rows):
            x = max(push[i] + (least - sum(a * v[j] for j, a in pull.items())) / n2, 0.0)
            step, push[i] = x - push[i], x
            worst = max(worst, abs(step) * n2 ** 0.5)
            for j, a in pull.items():
                v[j] += step * a
        if worst < 1e-4:                   # 0.1mm/초
            return v
    ok = all(sum(a * v[j] for j, a in pull.items()) >= least - 1e-3 for pull, _, least in rows)
    return v if ok else dict.fromkeys(v, 0.0)


class GuardReader:
    def __init__(self, bus: Any, arms: list[str], can: str = "hold", latency_ms: float | None = None, tick: Callable[[], None] | None = None):
        """`can` · `latency_ms` 는 감시에게 알리는 것. `tick` 은 읽을 때마다(20ms) 부른다."""
        self._info, self._tick = {"can": can, **({} if latency_ms is None else {"latency_ms": latency_ms})}, tick
        self.scale, self.slow_why = 1.0, ("", "")          # 늦추라는 말과 (까닭, 누가)
        self.walls: tuple[list[dict], dict[str, float]] = ([], {})      # 가까운 것들과 그것을 잰 관절 — `slide` 에 넣는다
        self.goal: dict[str, float] | None = None          # 가려는 관절(정규화) — 알면 적는다. 감시가 물러나는 것을 알아본다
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

    @property
    def touched(self) -> bool:
        """감시가 손을 대고 있나 — 괜찮다고 하고 있어도 그렇다."""
        return self._touched

    def greeting(self, wait: float) -> bool:
        """감시가 이쪽이 뜬 것을 알아채고 손을 댈 시간인가 — 첫 이동 전에 기다린다."""
        return self._thread is not None and not self._touched and time.monotonic() - self._born < wait

    def start(self) -> "GuardReader":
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
            if self._tick is not None:
                try:
                    self._tick()
                except Exception:
                    logger.exception("가드가 명령을 못 냈다")
            if time.monotonic() - beat >= BEAT_S:
                try:
                    for a in self.arms:
                        self.bus.put_guard_reader(a, {**self._info, "held": self.held, **({"goal": self.goal} if self.goal else {})})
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
        slow = min((g for _, g in got if g), key=lambda g: g.get("scale", 1.0), default={})
        self.scale, self.slow_why = min(max(slow.get("scale", 1.0), 0.0), 1.0), (slow.get("why", ""), slow.get("by", ""))
        self.walls = (slow.get("walls") or [], slow.get("at") or {})
        self._set(next(({"why": g["why"], "by": g["by"], "stale": g["stale"], "arm": a} for a, g in got if g and g["hold"]), None))

    def _set(self, now: dict | None, more: str = "") -> None:
        if (now is None) != (self.now is None):
            logger.info("Guard %s%s", f"HOLD — {now['by']}: {now['why']}" if now else "released", more)
        self.now = now

    def close(self) -> None:
        """이제 못 세운다."""
        self._end.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        self.now = None
        try:
            for a in self.arms:
                self.bus.drop_guard_reader(a)
        except Exception:
            pass
