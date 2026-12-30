"""접촉 정지 — 무언가에 닿아 밀기 시작하면 관절 토크로 알아챈다 (feature/llm-direct-control.md §5-9).

Piper 는 기구 한계나 물건에 세게 부딪히면 관절이 스스로 끊고(래치), `0x150` 리셋 전에는 안 움직인다. 에이전트에게는
그것을 풀 길이 없다 — 그래서 **잠기기 전에 선다.**

## 크기가 아니라 변화를 본다

처음 생각은 grasp-guard 처럼 "6N·m 를 넘으면" 이었다. 시뮬에서 탁자를 눌러 보니 안 맞았다(2026-12-30): 팔을 뻗으면
가만히 있어도 2번 관절이 5.9N·m 이고(중력), 위에서 누르는 힘은 그 중력을 **거꾸로 덜어** 토크가 0 을 지나 반대로
커진다. 그래서 임계를 넘을 때는 이미 40~57N 으로 누르고 있었다.

그래서 **조금 전의 자기 값**과 견준다. 중력은 팔이 천천히 가는 동안 천천히 바뀌고 접촉은 0.1초 만에 바뀐다. 팔의 무게
모형을 안 쓰는 이유는 실물의 눈금을 모르기 때문이다(쉬는 자세의 5번 관절이 모형 0.2, 실측 1.15N·m — 카메라와 케이블).

⚠ 숫자는 시작값이다. 실물의 마찰은 시뮬에 없다 — 탁자에 천천히 대 보고 정한다(§8-3 의 R1).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np

logger = logging.getLogger(__name__)

JOINTS = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")

#: 토크를 읽는 빈도 — robotd 가 20Hz 로 잰다
FEED_HZ = 20.0
#: 견줄 "조금 전" (초 전부터, 초 전까지)
BASE_S = (0.75, 0.25)
#: 표본 간격이 이보다 벌어지면 처음부터 다시 센다
MAX_GAP_S = 0.5
#: 출발하고 이만큼은 임계를 이만큼 곱한다. 살짝 누른 채 멈춰 있다가 떨어질 때도 토크가 바뀐다 — 누르던 만큼이라
#: 임계를 못 넘지만 출발의 관성이 얹힌다. 이걸 접촉으로 읽으면 물러나려는 팔을 도로 눌러 앉힌다
EASE_S, EASE = 0.6, 1.6
#: 이보다 낡은 토크로는 안 움직인다 — 접촉을 못 보는 것이다
STALE_S = 0.5


@dataclass(frozen=True)
class Contact:
    joint: str
    nm: float        # 조금 전과의 차이 (`kind` 가 hard 면 그 값 자체)
    kind: str        # `rise` 변화 · `hard` 크기

    def text(self) -> str:
        if self.kind == "hard":
            return f"무언가에 걸렸습니다 — {self.joint} 의 토크가 {self.nm:.1f}N·m 입니다"
        return f"무언가에 닿았습니다 — {self.joint} 의 토크가 갑자기 {self.nm:.1f}N·m 바뀌었습니다"


class ContactWatch:
    """부호가 있는 관절 토크 → 닿았나. **순수 로직이다** — 시각을 받으므로 녹화해 둔 토크에 다시 돌려 볼 수 있다."""

    def __init__(self, rise_nm: float, hard_nm: float, samples: int = 1) -> None:
        self.rise_nm, self.hard_nm, self.samples = float(rise_nm), float(hard_nm), int(samples)
        self._seen: deque = deque()
        self._over = 0
        self._ease_until = self._deaf_until = 0.0
        self.rise = np.zeros(len(JOINTS))        # 마지막 표본의 변화
        self.top = (0.0, "")                     # `mark()` 뒤로 가장 컸던 변화 — 임계를 고를 근거

    def clear(self, deaf_s: float = 0.0) -> None:
        """처음부터 다시 본다. `deaf_s` 동안은 판정하지 않는다 — 닿아서 물러나는 동안 토크가 되돌아온다."""
        self._deaf_until = (self._seen[-1][0] if self._seen else 0.0) + deaf_s
        self._seen.clear()
        self._over = 0

    def mark(self, t: float) -> None:
        """새 걸음이 `t` 에 출발한다."""
        self.top = (0.0, "")
        self._ease_until = t + EASE_S

    def feed(self, t: float, nm: dict[str, float]) -> Contact | None:
        v = np.array([float(nm.get(j, 0.0)) for j in JOINTS])
        if self._seen and not 0.0 <= t - self._seen[-1][0] <= MAX_GAP_S:
            self.clear()
        base = [x for at, x in self._seen if t - at >= BASE_S[1]]
        self._seen.append((t, v))
        while t - self._seen[0][0] > BASE_S[0]:
            self._seen.popleft()
        self.rise = v - np.median(base, axis=0) if len(base) >= 3 else np.zeros(len(JOINTS))
        i = int(np.abs(self.rise).argmax())
        if abs(self.rise[i]) > self.top[0]:
            self.top = (round(float(abs(self.rise[i])), 2), JOINTS[i])
        if t < self._deaf_until:
            return None
        k = int(np.abs(v).argmax())
        if abs(v[k]) >= self.hard_nm:
            return Contact(JOINTS[k], float(abs(v[k])), "hard")
        self._over = self._over + 1 if abs(self.rise[i]) >= self.rise_nm * (EASE if t < self._ease_until else 1.0) else 0
        return Contact(JOINTS[i], float(abs(self.rise[i])), "rise") if self._over >= self.samples else None

    def trace(self) -> list[list[float]]:
        """들고 있는 표본 — 저널에 남긴다. `[몇 초 전, 관절 여섯]`."""
        end = self._seen[-1][0] if self._seen else 0.0
        return [[round(t - end, 3), *(round(float(x), 2) for x in v)] for t, v in self._seen]


def read_torque(follower: str) -> tuple[float, dict[str, float]] | None:
    """`(잰 시각(벽시계), 관절 → 부호 있는 N·m)`. 못 읽으면 None. 옛 데몬은 부호를 안 준다 — 그것도 None 이다."""
    if follower.startswith("sim_"):
        from app.services import sim_robot_client as sim

        got = sim.call("load_status", follower, default=None, timeout=1)
    else:
        from app.services.robot_manager import load_status

        got = load_status(follower)
    try:
        return float(got["t"]), {j: float(got["joints"][j]["signed_nm"]) for j in JOINTS}
    except (KeyError, TypeError):
        return None


class TorqueFeed:
    """토크를 따로 읽는 스레드. RPC 가 늦어도 30Hz 발행이 안 밀리게 한다."""

    def __init__(self, follower: str, watch: ContactWatch) -> None:
        self.follower, self.watch = follower, watch
        self.hit: Contact | None = None
        self.hit_trace: list = []
        self._last = 0.0                    # monotonic — 새 표본을 받은 때
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"contact-{follower}")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def blind(self) -> bool:
        return time.monotonic() - self._last > STALE_S

    def take(self) -> tuple[Contact, list] | None:
        """닿았으면 한 번만 준다. 가져가면 처음부터 다시 본다."""
        with self._lock:
            if self.hit is None:
                return None
            out, self.hit = (self.hit, self.hit_trace), None
            self.watch.clear(deaf_s=0.4)
            return out

    def mark(self) -> None:
        with self._lock:
            self.watch.mark(time.time())
            self.hit = None                 # 서 있는 동안의 것은 이 걸음의 것이 아니다

    def _loop(self) -> None:
        seen = 0.0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                got = read_torque(self.follower)
                if got is not None and got[0] != seen:
                    seen, self._last = got[0], time.monotonic()
                    with self._lock:
                        c = self.watch.feed(*got)
                        if c is not None and self.hit is None:
                            self.hit, self.hit_trace = c, self.watch.trace()
            except Exception as exc:
                logger.warning("%s 의 토크를 못 읽었다: %s", self.follower, exc)
            self._stop.wait(max(0.0, 1.0 / FEED_HZ - (time.monotonic() - t0)))
