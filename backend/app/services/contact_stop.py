"""접촉 정지 — 무언가에 닿아 밀기 시작하면 관절 토크로 알아챈다 (feature/llm-direct-control.md §5-9).

Piper 는 기구 한계나 물건에 세게 부딪히면 관절이 스스로 끊고(래치), `0x150` 리셋 전에는 안 움직인다. 에이전트에게는
그것을 풀 길이 없다 — 그래서 **잠기기 전에 선다.**

## 크기가 아니라 변화를 본다

처음 생각은 grasp-guard 처럼 "6N·m 를 넘으면" 이었다. 시뮬에서 탁자를 눌러 보니 안 맞았다(2026-12-30): 팔을 뻗으면
가만히 있어도 2번 관절이 5.9N·m 이고(중력), 위에서 누르는 힘은 그 중력을 **거꾸로 덜어** 토크가 0 을 지나 반대로
커진다. 그래서 임계를 넘을 때는 이미 40~57N 으로 누르고 있었다.

그래서 **조금 전의 자기 값**과 견준다. 중력은 팔이 천천히 가는 동안 천천히 바뀌고 접촉은 0.1초 만에 바뀐다. 팔의 무게
모형을 안 쓰는 이유는 실물의 눈금을 모르기 때문이다(쉬는 자세의 5번 관절이 모형 0.2, 실측 1.15N·m — 카메라와 케이블).

## 조금씩 눌러도 안다

무른 것을 10mm 씩 누르면 걸음마다의 변화가 임계를 안 넘는다 — 시뮬에서 39N 이 되도록 안 섰다. 그래서 **지난번에 서 있던
자리들의 값**과도 견준다. 그 사이의 중력 변화는 간 거리만큼 봐준다(`DRIFT_NM`).

⚠ 누른 채 선 자리를 "안 닿은 자리" 로 받아들이면 기준이 따라 올라가 끝내 안 선다. 실물의 첫 누르기가 그랬다(2026-12-30,
티슈 봉지를 10mm 씩): 걸음마다 1N·m 이 안 되게 바뀌어 다 받아들였고, 2번 관절이 4.9N·m 바뀌도록 안 섰다. 그래서 새 자리는
**가까운 자리 모두**와 견준다(`_free`). 그 기록이 `tests/data/soft_press_real.json` 이다.

기준은 세션이 닫혀도 남는다(`leave` · `pick_up`). 세 번 닿으면 세션이 닫히는데, 그때 팔은 누른 채 서 있다. 빈손으로 이어 열면 그
자리를 안 닿은 것으로 믿고, 떼며 힘이 풀리는 것을 접촉으로 읽는다(2026-12-30 실물, `release_real.json`).

## 숫자는 팔이 **보고하는** N·m 이다

실물은 J1~3 을 실제의 1/3~1/4 로 보고한다 — SDK 의 계수가 그렇고(제조사의 새 SDK 는 같은 전류를 4배로 읽는다), 2번 관절이 접히는
길의 중력을 모형의 0.33배로 보고했다(2026-12-30). 시뮬의 N·m 로 정한 2.5 는 실물에서 8N·m 쯤이어서, 고친 뒤에도 두 번째 누르기가
안 섰다(`soft_press_real_2.json`). 그래서 시뮬의 토크를 실물이 보고하는 눈금으로 낮춰 읽고(`SIM_SHARE`), 숫자는 실물 기록으로 정했다.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np

from app.services.pose_leader import step_size

logger = logging.getLogger(__name__)

JOINTS = ("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")

#: 토크를 읽는 빈도 — robotd 가 20Hz 로 잰다
FEED_HZ = 20.0
#: 견줄 "조금 전" (초 전부터, 초 전까지)
BASE_S = (0.75, 0.25)
#: 표본 간격이 이보다 벌어지면 처음부터 다시 센다
MAX_GAP_S = 0.5
#: 출발하고 이만큼은 임계를 이만큼 곱한다. 살짝 누른 채 멈춰 있다가 떨어질 때도 토크가 바뀐다 — 누르던 만큼이라
#: 임계를 못 넘지만 출발의 관성이 얹힌다. 이걸 접촉으로 읽으면 물러나려는 팔을 도로 눌러 앉힌다.
#: 안 닿은 때의 값을 알면(`FREE_NM`) 떨어지는 것을 가려내므로 안 쓴다
EASE_S, EASE = 0.6, 1.6
#: 서 있던 자리의 토크를 이만큼 든다. 거리(mm)와 돈 각도(°) 하나마다 이만큼은 중력이 바뀐 것으로 친다
STOPS, DRIFT_NM = 8, 0.008
#: 서 있던 자리의 토크와 이만큼 안이면 안 닿은 것이다. 두 번의 실물 누르기에서 닿은 첫 자리가 0.5~0.9 달랐다
FREE_NM = 0.45
#: 새 자리를 받아들일 때 이 안(mm + °)의 자리는 모두 견준다 — 하나씩만 견주면 조금씩 따라 올라간다
NEAR = 60.0
#: 누른 채 출발하면 그 자리보다 이만큼 더 눌러야 닿은 것이다. 떼려는 팔이 첫 틱에 걸리면 도로 눌러 앉는다. 안 닿은 자리에서
#: `DEEPER`(mm + °) 넘게 더 멀어졌으면 떼는 것이 아니라 더 누르는 것이라 안 봐준다
MORE_NM, DEEPER = 0.6, 1.0
#: 위아래로 누르면 J2·3·5 가 같이 바뀐다. 셋의 합에 이것을 곱해 한 관절의 변화처럼 친다 — 한 관절씩 볼 때보다
#: 3~5mm 먼저 안다(실물 기록 셋). 옆에서 닿으면 J1·4·6 이라 한 관절도 따로 본다
PRESS, PRESS_SHARE = [1, 2, 4], 0.65
#: 시뮬의 토크를 실물이 보고하는 눈금으로 — J1~3 만. 예행이 실물보다 예민하면 예행의 합격은 아무것도 아니다
SIM_SHARE = dict.fromkeys(("joint1", "joint2", "joint3"), 1.0 / 3.0)
#: 닫힌 세션의 기준을 이만큼 뒤까지 물려준다(초). 집게가 이만큼(0~100) 넘게 달라졌으면 든 것이 바뀌었을 수 있어 버린다
KEEP_S, KEEP_GRIP = 600.0, 3.0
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


def size(d: np.ndarray) -> float:
    """토크 변화의 크기(N·m) — 가장 많이 바뀐 관절, 또는 누름을 같이 받는 셋의 합."""
    a = np.abs(d)
    return float(max(a.max(), a[PRESS].sum() * PRESS_SHARE))


class ContactWatch:
    """부호가 있는 관절 토크 → 닿았나. **순수 로직이다** — 시각을 받으므로 녹화해 둔 토크에 다시 돌려 볼 수 있다."""

    def __init__(self, rise_nm: float, hard_nm: float, samples: int = 1) -> None:
        self.rise_nm, self.hard_nm, self.samples = float(rise_nm), float(hard_nm), int(samples)
        self._seen: deque = deque()
        self._over = 0
        self._ease_until = self._deaf_until = 0.0
        self.at: np.ndarray | None = None        # 지금 집게의 자세(4×4, m). 가는 동안만 — 서 있으면 None
        self._stops: deque = deque(maxlen=STOPS)                  # 안 닿은 채 서 있던 자리의 (토크, 자세)
        self._from = self._far = 0.0             # 이 걸음이 출발할 때 이미 누르고 있던 만큼, 안 닿은 자리까지의 거리
        self.rise = np.zeros(len(JOINTS))        # 마지막 표본의 변화
        self.top = (0.0, "")                     # `mark()` 뒤로 가장 컸던 변화 — 임계를 고를 근거

    def clear(self, deaf_s: float = 0.0) -> None:
        """처음부터 다시 본다. `deaf_s` 동안은 판정하지 않는다 — 닿아서 물러나는 동안 토크가 되돌아온다."""
        self._deaf_until = (self._seen[-1][0] if self._seen else 0.0) + deaf_s
        self._seen.clear()
        self._over = 0

    def mark(self, t: float, at: np.ndarray | None = None) -> None:
        """새 걸음이 `t` 에 `at` 에서 출발한다. 서 있던 자리의 토크를 적어 두되, 누른 채 서 있던 것은 뺀다 — 거기에
        견주면 떨어지는 것이 접촉으로 보인다."""
        self._from = 0.0
        if at is not None and self._seen:
            v = np.median([v for _, v in list(self._seen)[-4:]], axis=0)
            if self._free(v, at):
                if len(self._seen) >= 3:         # 한두 표본으로는 기준을 안 삼는다
                    self._stops.append((v, at))
            else:
                self._from = size(self._drift(v, at))
                self._far = min(d for d, _ in self._ranked(at))
        self.top = (0.0, "")
        self._ease_until = t + EASE_S

    def forget(self) -> None:
        """집게를 여닫았다 — 든 것의 무게가 바뀌니 전의 자리들과 못 견준다."""
        self._stops.clear()

    def _drift(self, v: np.ndarray, at: np.ndarray | None) -> np.ndarray | None:
        """안 닿은 채 서 있던 자리와의 차이 — 여기서 가장 가까운 자리와."""
        if at is None or not self._stops:
            return None
        return self._apart(v, *min(self._ranked(at), key=lambda s: s[0]))

    def _pressed(self, v: np.ndarray, at: np.ndarray | None) -> np.ndarray | None:
        """가까운 자리(`NEAR`) 모두와 견준 차이 가운데 가장 큰 것. 가장 가까운 자리는 벌써 살짝 눌린 자리일 수 있다
        (`FREE_NM` 까지는 받아들인다) — 천천히 누르면 거기하고만 견줘서는 그만큼 늦게 안다."""
        if at is None or not self._stops:
            return None
        ranked = sorted(self._ranked(at), key=lambda s: s[0])
        near = [s for s in ranked if s[0] <= NEAR] or ranked[:1]
        return max((self._apart(v, *s) for s in near), key=size)

    def _free(self, v: np.ndarray, at: np.ndarray) -> bool:
        """여기 서 있는 것이 안 닿은 것인가. 처음 선 자리는 믿는 수밖에 없다."""
        d = self._pressed(v, at)
        return d is None or size(d) <= FREE_NM

    def _ranked(self, at: np.ndarray) -> list[tuple[float, np.ndarray]]:
        return [(sum(step_size(T0, at)), v0) for v0, T0 in self._stops]

    @staticmethod
    def _apart(v: np.ndarray, far: float, v0: np.ndarray) -> np.ndarray:
        """그 자리와의 차이. 떨어진 거리만큼은 중력으로 봐준다."""
        d = v - v0
        return np.sign(d) * np.maximum(0.0, np.abs(d) - DRIFT_NM * far)

    def feed(self, t: float, nm: dict[str, float]) -> Contact | None:
        v = np.array([float(nm.get(j, 0.0)) for j in JOINTS])
        if self._seen and not 0.0 <= t - self._seen[-1][0] <= MAX_GAP_S:
            self.clear()
        base = [x for at, x in self._seen if t - at >= BASE_S[1]]
        self._seen.append((t, v))
        while t - self._seen[0][0] > BASE_S[0]:
            self._seen.popleft()
        self.rise = v - np.median(base, axis=0) if len(base) >= 3 else np.zeros(len(JOINTS))
        drift = self._drift(v, self.at)
        if drift is not None:
            self.rise = np.where(np.abs(drift) <= FREE_NM, 0.0, self.rise)      # 안 닿았던 때의 값으로 돌아가는 것이다
            most = self._pressed(v, self.at)
            if size(most) > size(self.rise):
                self.rise = most
        i, much = int(np.abs(self.rise).argmax()), size(self.rise)
        if much > self.top[0]:
            self.top = (round(much, 2), JOINTS[i])
        if t < self._deaf_until:
            return None
        k = int(np.abs(v).argmax())
        if abs(v[k]) >= self.hard_nm:
            return Contact(JOINTS[k], float(abs(v[k])), "hard")
        need = self.rise_nm * (EASE if drift is None and t < self._ease_until else 1.0)
        if self._from and not (drift is not None and min(d for d, _ in self._ranked(self.at)) > self._far + DEEPER):
            need = max(need, min(self._from, self.rise_nm) + MORE_NM)      # 위를 막는다 — 안 그러면 걸음마다 봐주게 된다
        self._over = self._over + 1 if much >= need else 0
        return Contact(JOINTS[i], much, "rise") if self._over >= self.samples else None

    def trace(self) -> list[list[float]]:
        """들고 있는 표본 — 저널에 남긴다. `[몇 초 전, 관절 여섯]`."""
        end = self._seen[-1][0] if self._seen else 0.0
        return [[round(t - end, 3), *(round(float(x), 2) for x in v)] for t, v in self._seen]


#: 팔 → (닫힌 때(monotonic), 집게, 안 닿은 자리들). 게이트웨이가 다시 뜨면 비어 있다
_left: dict[str, tuple[float, float, list]] = {}


def leave(follower: str, watch: ContactWatch, grip: float | None) -> None:
    """세션이 닫힌다 — 안 닿은 자리들을 다음 세션에 남긴다."""
    if grip is not None and watch._stops:
        _left[follower] = (time.monotonic(), float(grip), list(watch._stops))


def pick_up(follower: str, watch: ContactWatch, grip: float | None) -> None:
    """앞 세션이 남긴 자리들로 시작한다. 오래됐거나 집게가 달라졌으면 빈손이다."""
    got = _left.pop(follower, None)
    if got and grip is not None and time.monotonic() - got[0] <= KEEP_S and abs(got[1] - grip) <= KEEP_GRIP:
        watch._stops.extend(got[2])


def read_torque(follower: str) -> tuple[float, dict[str, float]] | None:
    """`(잰 시각(벽시계), 관절 → 부호 있는 N·m)`. 못 읽으면 None. 옛 데몬은 부호를 안 준다 — 그것도 None 이다."""
    if follower.startswith("sim_"):
        from app.services import sim_robot_client as sim

        got, share = sim.call("load_status", follower, default=None, timeout=1), SIM_SHARE
    else:
        from app.services.robot_manager import load_status

        got, share = load_status(follower), {}
    try:
        return float(got["t"]), {j: float(got["joints"][j]["signed_nm"]) * share.get(j, 1.0) for j in JOINTS}
    except (KeyError, TypeError):
        return None


class TorqueFeed:
    """토크를 따로 읽는 스레드. RPC 가 늦어도 30Hz 발행이 안 밀리게 한다."""

    def __init__(self, follower: str, watch: ContactWatch) -> None:
        self.follower, self.watch = follower, watch
        self.hit: Contact | None = None
        self.hit_trace: list = []
        self.now: dict[str, float] = {}     # 마지막 표본 — 상태에 싣는다(R1 이 이걸로 누른 힘을 본다)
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

    def mark(self, at: np.ndarray) -> None:
        with self._lock:
            self.watch.mark(time.time(), at)
            self.hit = None                 # 서 있는 동안의 것은 이 걸음의 것이 아니다

    def _loop(self) -> None:
        seen = 0.0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                got = read_torque(self.follower)
                if got is not None and got[0] != seen:
                    seen, self._last, self.now = got[0], time.monotonic(), {j: round(v, 2) for j, v in got[1].items()}
                    with self._lock:
                        c = self.watch.feed(*got)
                        if c is not None and self.hit is None:
                            self.hit, self.hit_trace = c, self.watch.trace()
            except Exception as exc:
                logger.warning("%s 의 토크를 못 읽었다: %s", self.follower, exc)
            self._stop.wait(max(0.0, 1.0 / FEED_HZ - (time.monotonic() - t0)))
