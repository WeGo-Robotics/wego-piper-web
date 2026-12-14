"""외부 그리퍼 흉내 — 장치 확장이 지켜야 할 것(`piper_shm.grip` 머리말)을 그대로 하는 최소 구현.

테스트와 장비 없는 E2E 가 같이 쓴다(`python tests/fake_grip.py <id>` 로 혼자 돈다).
"""

from __future__ import annotations

import threading
import time

from piper_shm import grip as G


class FakeGripper:
    MAX_MM = 98.0

    def __init__(self, gid: str, *, opening: float = 50.0, speed_mm_s: float = 400.0, hz: float = 100.0,
                 block_mm: float | None = None) -> None:
        self.id, self.opening, self.speed, self.hz = gid, opening, speed_mm_s, hz
        self.block_mm = block_mm                 # 여기서 물건에 걸린다(이보다 안 닫힌다)
        self.enabled, self.powered, self.error, self.voltage = False, True, False, 23.8
        self.halted = False                      # E-stop 을 직접 듣고 잠갔다
        self._halt_epoch: int | None = None
        self.goal: float | None = None
        self.history: list[float] = []           # 모터로 나간 목표
        self.state = G.GripStateWriter(gid)
        self._action: G.GripActionReader | None = None
        self._seen = 0                           # 마지막으로 따른 지령의 시각(번호는 robotd 가 다시 뜨면 1 부터다)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "FakeGripper":
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.tick(1.0 / self.hz)
            time.sleep(1.0 / self.hz)

    def tick(self, dt: float) -> None:
        self._take()
        if self.enabled and self.powered and self.goal is not None:
            d = self.goal - self.opening
            step = min(abs(d), self.speed * dt)
            self.opening += step if d > 0 else -step
            if self.block_mm is not None:
                self.opening = max(self.opening, self.block_mm)
        self.state.publish(self.opening, max_mm=self.MAX_MM, voltage=self.voltage if self.powered else 0.0,
                           enabled=self.enabled, powered=self.powered, error=self.error,
                           halted=self.halted)

    def _take(self) -> None:
        a = self._action
        if a is not None and a.orphaned:
            a.close()
            a = self._action = None
        if a is None:
            try:
                a = self._action = G.GripActionReader(self.id)
            except (G.GripSegmentError, OSError):
                return
        rec = a.read()
        if rec is None:
            return
        if self.halted and rec["epoch"] != self._halt_epoch:
            self.halted = False
        if not rec["enable"]:                    # 끄는 것은 낡았어도 따른다
            self.enabled, self._seen = False, rec["wall_ns"]
            return
        if self.halted:
            return
        if rec["wall_ns"] == self._seen or a.is_stale():
            return
        self._seen = rec["wall_ns"]
        self.enabled = True
        self.goal = rec["opening_mm"]
        self.history.append(self.goal)

    def halt(self) -> None:
        self._take()
        rec = self._action.read() if self._action is not None else None
        self.halted, self.enabled, self._halt_epoch = True, False, rec["epoch"] if rec else None

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        if self._action is not None:
            self._action.close()
            self._action = None
        self.state.close(unlink_segment=not self.state.orphaned)


if __name__ == "__main__":
    import signal
    import sys

    g = FakeGripper(sys.argv[1], block_mm=float(sys.argv[2]) if len(sys.argv) > 2 else None).start()
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    # SIGUSR1 = 24V 를 뽑았다 꽂는다
    signal.signal(signal.SIGUSR1, lambda *_: setattr(g, "powered", not g.powered))
    last = 0.0
    while not done.wait(0.05):
        if time.monotonic() - last > 1.0:
            last = time.monotonic()
            print(f"{time.time():.2f} opening={g.opening:.1f} goal={g.goal} enabled={g.enabled} "
                  f"n={len(g.history)} powered={g.powered}", flush=True)
    g.stop()
