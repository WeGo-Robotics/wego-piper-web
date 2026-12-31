"""텔레옵의 명령 문에 감시를 듣는 자리를 둔다 (feature/space-middleware.md "세우기").

릴레이(PIPER 마스터 · SO-101 · 웹 리더 · 자세 조종 · 목표 리더)와 조그가 모두 `teleop.open_action_writer` 로 이 문을 받는다.
부르는 쪽은 예전처럼 `publish(목표)` 만 한다.

- 감시가 손을 안 댔으면 목표를 **그대로** 낸다. 첫 명령만 많아야 GREET_S 늦다.
- 손을 대고 있으면 보낸 자리에서 목표로 **걸음을 재어** 낸다: 사람이 끄는 빠르기 + CATCH, 거기에 감시의 배율. 그래서 늦추기가 된다.
- 가까운 벽을 말해 주면 그쪽으로 가는 만큼만 덜어 낸다 — 리더가 벽 속에 들어가 있어도 팔은 서지 않고 벽을 따라간다.
- 세우면 마지막으로 보낸 것을 다시 보낸다(쥔 그리퍼째로). 그동안 사람은 리더를 계속 옮긴다 — 풀리면 그 차이를 한 번에
  따라가지 않고 CATCH 로 걸어간다. 감시를 끈 뒤에도 다 따라잡을 때까지는 그렇다.
- 부르는 쪽이 조용해지면(리더가 끊김) 여기도 조용하다 — robotd 의 데드맨이 세운다.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque

from piper_bus.guard import GuardReader, slide

logger = logging.getLogger(__name__)

GREET_S = 0.45          # 감시가 알아챌 시간. 데드맨(500ms)보다 짧게
CATCH = 25.0            # 따라잡는 빠르기 (정규화 눈금/초 — joint1 38°/초). 추론이 감시 곁에서 걷는 빠르기와 같다
VMAX = 100.0            # 사람이 아무리 빨리 끌어도
SPAN_S = 0.2            # 사람이 끄는 빠르기는 이 사이의 차이로 잰다
FRESH_S = 0.25          # 목표가 이보다 낡았으면 내지 않는다 (조그의 재발행이 100ms)
LATENCY_MS = 170.0      # 세우라고 쓰고 팔이 서기까지 (Elbowroom docs/gates.md)

_live: dict[str, "GuardedWriter"] = {}


class GuardedWriter:
    def __init__(self, inner, iface: str, at: dict[str, float] | None, bus) -> None:
        """`at` 은 지금 자세 — 첫 걸음의 출발점. 모르면 첫 목표가 출발점이다."""
        self._inner, self.iface = inner, iface
        self._sent = dict(at) if at else None
        self._goal: dict[str, float] | None = None
        self._goals: deque = deque()              # (시각, 목표) — 사람이 끄는 빠르기
        self._last = self._came = time.monotonic()
        self._share = 1.0                         # 벽 때문에 덜어 내고 남은 몫
        self._behind = self._closed = False       # 아직 목표를 못 따라잡았다 · 닫았다
        self._lock = threading.Lock()
        self.guard = GuardReader(bus, [iface], "slow+hold+walls", LATENCY_MS, self._tick)
        self.guard.start()
        _live[iface] = self

    def publish(self, goal: dict[str, float]) -> int | None:
        with self._lock:
            now = self._came = time.monotonic()
            self._goal = dict(goal)
            self._goals.append((now, self._goal))
            self.guard.goal = {j: round(float(v), 2) for j, v in goal.items() if j != "gripper"}
            while now - self._goals[0][0] > SPAN_S and len(self._goals) > 2:
                self._goals.popleft()
            if self.guard.greeting(GREET_S):
                return None
            return self._put(self._goal, now) if self._free() else self._step(now)

    def _tick(self) -> None:
        """20ms 마다 — 부르는 쪽의 주기(10~30Hz)를 기다리지 않고 서고, 걸음도 잘게 낸다."""
        with self._lock:
            now = time.monotonic()
            if self._closed or self._goal is None or self._free() or now - self._came > FRESH_S:
                self._last = now
                return
            self._step(now)

    def _free(self) -> bool:
        return not (self.guard.touched or self.guard.held or self._behind)

    def _put(self, q: dict[str, float], now: float) -> int:
        self._sent, self._last = dict(q), now
        return self._inner.publish(q)

    def _step(self, now: float) -> int | None:
        dt, goal = min(now - self._last, 0.1), self._goal
        self._last = now
        if self.guard.held:
            self._behind = True
            return None if self._sent is None else self._inner.publish(self._sent)
        if self._sent is None:
            return self._put(goal, now)
        walls, at = self.guard.walls
        if walls and dt > 0:
            return self._along(goal, dt, walls, at, now)
        far, self._share = _apart(goal, self._sent), 1.0
        room = self.guard.scale * min(self._pulled() + CATCH, VMAX) * dt
        k = 1.0 if far <= room else room / far
        self._behind = k < 1.0
        # 관절을 같은 비율로 — 따로 자르면 팔이 엉뚱한 길로 돈다. 그리퍼는 늦추지 않는다
        return self._put({j: v if j == "gripper" or j not in self._sent else self._sent[j] + (v - self._sent[j]) * k
                          for j, v in goal.items()}, now)

    def _along(self, goal: dict[str, float], dt: float, walls: list[dict], at: dict[str, float], now: float) -> int:
        """벽을 지키며 한 걸음. 먼저 벽 밖에서 목표에 가장 가까운 자리를 찾고 그리로 걷는다 — 벽 속의 목표로 걸으면 막힌 관절이 늘 멀어
        다른 관절까지 느려진다."""
        gone = {j: self._sent[j] - x for j, x in at.items() if j in self._sent}
        want = {j: v - self._sent[j] for j, v in goal.items() if j != "gripper" and j in self._sent}
        full, room = max(map(abs, want.values()), default=0.0), self.guard.scale * min(self._pulled() + CATCH, VMAX) * dt
        way = slide(want, [{**w, "within": 1.0} for w in walls], gone)
        far = max(map(abs, way.values()), default=0.0)
        k = (1.0 if far <= room else room / far) / dt
        v = slide({j: x * k for j, x in way.items()}, walls, gone)
        top = max(map(abs, v.values()), default=0.0) * dt
        less = min(1.0, room / top) if top > 0 else 1.0           # 비켜 가느라 더 빨라지지는 않는다
        q = {j: self._sent[j] + v[j] * less * dt if j in v else x for j, x in goal.items()}
        left = _apart(goal, q)
        self._share = 1.0 if full < 1.0 or far > 0.9 * full else far / full
        self._behind = left > 1e-6
        return self._put(q, now)

    def _pulled(self) -> float:
        (t0, a), (t1, b) = self._goals[0], self._goals[-1]
        return _apart(b, a) / (t1 - t0) if t1 - t0 > 0.03 else 0.0

    def state(self) -> dict | None:
        """감시가 지금 하고 있는 일 — 화면용. 아무것도 안 하면 None."""
        if (n := self.guard.now) is not None:
            return {**n, "hold": True, "scale": 0.0}
        if (scale := self.guard.scale * max(self._share, 0.0)) < 0.95:
            why, by = self.guard.slow_why
            return {"why": why, "by": by, "stale": False, "arm": self.iface, "hold": False, "scale": round(scale, 2)}
        return None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._inner.close()
        if _live.get(self.iface) is self:
            del _live[self.iface]
        # E-stop 이 지나는 길이다 — 버스를 기다리지 않는다
        threading.Thread(target=self.guard.close, name="guard-close", daemon=True).start()


def _apart(a: dict[str, float], b: dict[str, float]) -> float:
    return max((abs(v - b[j]) for j, v in a.items() if j != "gripper" and j in b), default=0.0)


def states() -> dict[str, dict]:
    """감시가 늦추거나 세우고 있는 팔들."""
    return {i: s for i, w in list(_live.items()) if (s := w.state()) is not None}


def held(iface: str | None) -> bool:
    w = _live.get(iface or "")
    return w is not None and w.guard.held
