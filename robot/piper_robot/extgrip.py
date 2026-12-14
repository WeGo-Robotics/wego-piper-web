"""외부 그리퍼 하나 — 팔 7f 의 그리퍼 자리와 `piper.grip.<id>` 를 잇는다 (feature/pika.md §6).

robotd(CAN 팔)와 simd(시뮬 팔)가 **같은 이것**을 쓴다. 팔 하나에 하나이고, 그 팔을 쥔 프로세스만 만든다.

    읽기  piper.grip.<id>.state  → mm → (그 팔의 행정으로) 정규화 → 팔 state 의 그리퍼 자리
    쓰기  팔 action 의 그리퍼 값 → mm → piper.grip.<id>.action

## 세 가지 끊김이 다르다

| 무엇이 끊겼나 | 하는 일 |
|---|---|
| 그리퍼 상태(확장이 죽음·USB 뽑힘) | 마지막 값을 **낡았다는 표시와 함께** 낸다(`FLAG_GRIP_STALE`). 팔은 계속 간다 |
| 팔의 소비자(데드맨) | **아무것도 안 쓴다** — 모터는 마지막 목표를 쥐고 있는다 |
| E-stop | 모터를 끄고(`enable=False`) **잠근다.** 토크를 다시 켤 때까지 어떤 목표도 모터를 켜지 않는다 |

데드맨에서 "지금 벌림" 을 명령하지 않는 이유: 물건을 쥐고 있으면 지금 벌림은 목표보다 크다(물건이 막고 있다). 그
값을 목표로 주면 쥐는 힘이 사라져 **물건이 떨어진다.**

E-stop 을 잠그는 이유: PIPER 그리퍼는 명령 프레임마다 enable 이 실려서 다음 명령에 다시 켜진다. 외부 그리퍼까지
그러면 E-stop 뒤에 남은 소비자의 명령 하나가 모터를 되살린다.
"""

from __future__ import annotations

import logging
import math
import threading
import time

from piper_shm import grip as G

logger = logging.getLogger(__name__)

#: 상태가 이보다 오래되면 낡은 것이다. 확장은 50Hz 이상 낸다
STALE_S = 0.5
#: 확장에게 선언하는 데드맨 — 팔 소비자의 것(300ms)과 같다
DEADMAN_MS = 300
#: 없는 세그먼트를 다시 열어 보는 간격. 상태 루프가 100Hz 라 매번 열면 낭비다
REOPEN_S = 0.25
#: 남이 쓰고 있는 지령 세그먼트로 보는 나이
FOREIGN_LEASE_S = 1.0


class ExternalGripper:
    def __init__(self, cfg: dict) -> None:
        self.id: str = cfg["grip"]
        self.stroke_um = int(round(float(cfg["stroke_mm"]) * 1000.0))
        self._lock = threading.Lock()
        self._reader: G.GripStateReader | None = None
        self._next_open = 0.0
        self._last: dict | None = None
        self._writer: G.GripActionWriter | None = None
        self._goal_mm: float | None = None
        self._estopped = False
        self._closed = False
        #: 토크를 켤 때마다 바뀐다 — 확장의 E-stop 잠금을 푸는 번호. 시작값이 시각인 이유: 죽은 프로세스가 남긴
        #: 세그먼트를 이어 쓸 때 옛 번호와 같으면 안 풀린다
        self._epoch = time.time_ns() & 0xFFFFFFFF
        self._warned = ""
        self._was_stale: bool | None = None
        self.sent = 0

    # ── 읽기 ──

    def _read(self) -> tuple[dict | None, float]:
        """마지막 상태와 그 나이(초). 확장이 다시 떠 세그먼트가 바뀌었으면 다시 연다."""
        if self._closed:                        # 루프가 옛 객체를 한 번 더 부를 수 있다 — 다시 열면 샌다
            return self._last, math.inf
        r = self._reader
        if r is not None and r.orphaned:
            r.close()
            r = self._reader = None
        if r is None:
            now = time.monotonic()
            if now >= self._next_open:
                self._next_open = now + REOPEN_S
                try:
                    r = self._reader = G.GripStateReader(self.id)
                except (G.GripSegmentError, OSError, ValueError):
                    r = None
        if r is None:
            return self._last, math.inf
        rec = r.read()
        if rec is not None:
            self._last = rec
        return self._last, r.age_s()

    def read_um(self) -> tuple[float, bool]:
        """(벌림 µm, 낡았나). 한 번도 못 받았으면 0 이고 낡은 것이다."""
        with self._lock:
            rec, age = self._read()
        stale = rec is None or age > STALE_S
        if stale != self._was_stale:
            if stale:
                logger.warning("외부 그리퍼 %s 의 상태가 %s", self.id,
                               "오지 않습니다" if rec is None or math.isinf(age) else f"{age:.1f}초 낡았습니다")
            elif self._was_stale is not None:
                logger.info("외부 그리퍼 %s 의 상태가 돌아왔습니다", self.id)
            self._was_stale = stale
        return (float(rec["opening_mm"]) * 1000.0 if rec else 0.0), stale

    @property
    def stale(self) -> bool:
        """마지막으로 **읽었을 때** 낡았나. 상태 루프가 100Hz 로 읽으므로 그 값을 쓴다."""
        return self._was_stale is not False

    # ── 쓰기 ──

    def _open_writer(self) -> "G.GripActionWriter | None":
        w = self._writer
        if w is not None and not w.orphaned:
            return w
        if w is not None:
            w.close(unlink_segment=False)      # 이미 지워졌다 — 다시 지우면 남의 새 것을 지운다
            self._writer = None
        # 그리퍼 하나를 두 팔이 밀지 않게 — 설정이 막지만 그 파일은 데몬마다 따로다(robotd·simd)
        try:
            r = G.GripActionReader(self.id)
            try:
                age = r.age_s()
            finally:
                r.close()
            if age < FOREIGN_LEASE_S:
                self._warn(f"외부 그리퍼 {self.id} 를 다른 팔이 쓰고 있습니다 — 지령을 보내지 않습니다")
                return None
        except (G.GripSegmentError, OSError, ValueError):
            pass                                # 없거나(정상) 포맷이 다르다(덮어쓴다)
        try:
            self._writer = G.GripActionWriter(self.id, deadman_ms=DEADMAN_MS)
        except OSError as exc:
            self._warn(f"외부 그리퍼 {self.id} 의 지령 세그먼트를 못 엽니다: {exc}")
            return None
        self._warned = ""
        return self._writer

    def _warn(self, why: str) -> None:
        if why != self._warned:                 # 30Hz 로 뱉으면 로그가 묻힌다
            logger.warning("%s", why)
        self._warned = why

    def send_um(self, um: float) -> bool:
        """목표 벌림. E-stop 으로 잠겨 있으면 아무것도 안 보낸다."""
        with self._lock:
            if self._estopped or self._closed:
                return False
            w = self._open_writer()
            if w is None:
                return False
            mm = min(max(float(um), 0.0), float(self.stroke_um)) / 1000.0
            w.publish(mm, epoch=self._epoch)
            self._goal_mm = mm
            self.sent += 1
            return True

    def disable(self) -> None:
        """E-stop — 모터를 끄고 잠근다. 세그먼트가 없으면 만들어서라도 말한다."""
        with self._lock:
            self._estopped = True
            w = None if self._closed else self._open_writer()
            if w is not None:
                w.publish(self._goal_mm if self._goal_mm is not None else 0.0, enable=False, epoch=self._epoch)
        logger.warning("외부 그리퍼 %s: 모터 끔", self.id)

    def enable(self) -> None:
        """토크를 다시 켰다 — 다음 목표부터 나간다. 여기서 모터를 움직이지는 않는다.

        확장도 E-stop 을 직접 듣고 잠근다(`halted`). 번호를 바꿔 풀되, 잠겨 있을 때만 **끈 채로** 한 번 쓴다 —
        안 쓰면 첫 목표가 나갈 때까지 잠긴 것으로 보여 녹화·추론이 시작을 못 한다. 잠기지 않았을 때는 쓰지 않는다:
        조그·릴레이는 열 때마다 토크를 켜므로 그때마다 쥔 물건을 놓게 된다."""
        with self._lock:
            self._epoch = (self._epoch + 1) & 0xFFFFFFFF
            rec, _age = self._read()
            if rec is not None and rec["halted"] and not self._closed and (w := self._open_writer()) is not None:
                w.publish(self._goal_mm if self._goal_mm is not None else 0.0, enable=False, epoch=self._epoch)
            self._estopped = False

    # ── 보기 ──

    def status(self) -> dict:
        with self._lock:
            rec, age = self._read()
            return {"grip": self.id, "stroke_mm": self.stroke_um / 1000.0,
                    "age_s": None if math.isinf(age) else round(age, 3),
                    "stale": rec is None or age > STALE_S,
                    "state": rec, "goal_mm": self._goal_mm, "sent": self.sent, "estopped": self._estopped}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._writer is not None:
                # 내가 연 것만 지운다 — 지워진 뒤 남이 새로 만든 같은 이름을 지우지 않게
                self._writer.close(unlink_segment=not self._writer.orphaned)
                self._writer = None
            if self._reader is not None:
                self._reader.close()
                self._reader = None
