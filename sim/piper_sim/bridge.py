"""SimArmBridge — World ↔ shm 팔 세그먼트 (robotd ArmBridge 와 같은 골격).

상태 100Hz 발행, action 세그먼트 소비(데드맨 → 그 자리에 서기), 명령은
**`piper_robot.safety.filter_goal` 을 통과**한다 — 바닥·범위·변화율이 시뮬에서도
산다. 그래서 필터 자체를 위험 없이 검증할 수 있다 (feature/sim-env.md §2).
"""

import logging
import threading
import time

from piper_robot.joints import denormalize_joint, normalize_joint
from piper_robot.safety import Reason, SafetyConfig, filter_goal
from piper_shm import ActionReader, ArmSegmentError, StateWriter
from piper_shm import arm as A

logger = logging.getLogger(__name__)

STATE_HZ = 100.0
ACTION_POLL_S = 0.001
DEADMAN_CHECK_S = 0.05


def _drop_action_segment(arm_name: str) -> None:
    """남은 명령 세그먼트를 치운다. **못 치우면 말한다.**

    ⚠ 예전엔 결과를 안 봤다. 게이트웨이(컨테이너 **root**)가 만든 세그먼트는
    `/dev/shm` 이 sticky 라 사용자로 도는 이 데몬이 지울 수 없는데(EPERM),
    `unlink()` 가 False 를 조용히 돌려줘서 [해제]·[연결]도 재기동도 안 먹는
    팔을 아무 말 없이 남겼다 (.120 2026-09-21). 지금은 게이트웨이가 죽은
    lease 를 이어받아 치운다 — 여기서는 **보이게만** 한다.
    """
    name = A.segment_name(arm_name, A.KIND_ACTION)
    if not A.unlink(name) and A.segment_path(name).exists():
        logger.warning("%s: 남은 명령 세그먼트를 못 지웠습니다 — 만든 쪽이 다른 "
                       "사용자(컨테이너 root)입니다. 게이트웨이가 다음 시작 때 이어받습니다",
                       arm_name)


class SimArmBridge:
    def __init__(self, arm_name: str, world, safety: SafetyConfig | None = None) -> None:
        self.arm_name = arm_name
        self.world = world
        #: 팔 끝에 단 외부 그리퍼(`piper_robot.extgrip` — robotd 와 같은 것). 달면 그리퍼 자리의 상태는
        #: 그쪽이고, MuJoCo 그리퍼는 **같은 목표를 따라가며 그림만** 맞춘다 (feature/pika.md §6).
        self.ext = None
        self.safety = safety or SafetyConfig()
        self.published = 0
        self.sent = 0
        self.filtered = 0
        self.last_reason = Reason.OK
        self.lost_at = 0.0            # 시뮬 팔은 사라지지 않는다 — 계약상 자리만
        self.torque_on = True
        self._estopped = False
        self._deadman_held = False
        self._open_warned = False      # 명령 세그먼트 열기 실패(권한)를 한 번만 말한다
        self._running = False
        self._threads: list[threading.Thread] = []
        self._state: StateWriter | None = None

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        if self._running:
            return
        self._state = StateWriter(self.arm_name)
        self._running = True
        self._threads = [
            threading.Thread(target=self._publish_loop, daemon=True, name=f"sim-state-{self.arm_name}"),
            threading.Thread(target=self._command_loop, daemon=True, name=f"sim-cmd-{self.arm_name}"),
        ]
        for t in self._threads:
            t.start()
        logger.info("시뮬 팔 브리지 시작: %s", self.arm_name)

    def stop(self) -> None:
        self._running = False
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=2)
        self._threads = []
        if self._state is not None:
            self._state.close()
            self._state = None
        _drop_action_segment(self.arm_name)
        logger.info("시뮬 팔 브리지 정지: %s (발행 %d, 송신 %d)", self.arm_name, self.published, self.sent)

    def estop(self) -> None:
        """E-stop — 그 자리에 서고 이후 명령을 무시한다 (release 까지)."""
        self._estopped = True
        if self.ext is not None:
            self.ext.disable()
        self.world.hold()
        logger.warning("E-stop (%s): 정지·명령 무시", self.arm_name)

    def _publish_loop(self) -> None:
        period = 1.0 / STATE_HZ
        next_check = 0.0
        while self._running:
            t0 = time.monotonic()
            try:
                if self._state is not None and t0 >= next_check:
                    next_check = t0 + 1.0
                    # 누가 내 세그먼트를 unlink 하면 열린 fd 로는 계속 써져 조용히
                    # 깨진다 (so101d 가 robotd 의 기동 정리에 당했다) — 다시 만든다
                    if self._state.orphaned:
                        logger.warning("%s: 상태 세그먼트가 사라졌습니다(누가 unlink) — 다시 만듭니다",
                                       self.arm_name)
                        self._state.close(unlink_segment=False)
                        self._state = StateWriter(self.arm_name)
                if self._state is not None:
                    values, stale = self._values()
                    self._state.publish(values, flags=A.FLAG_GRIP_STALE if stale else 0)
                    self.published += 1
            except Exception as exc:
                logger.warning("상태 발행 실패 (%s): %s", self.arm_name, exc)
                time.sleep(0.1)
            time.sleep(max(0.0, period - (time.monotonic() - t0)))

    def _values(self) -> tuple[dict, bool]:
        """지금 자세와 "그리퍼 값이 낡았나". 외부 그리퍼가 달렸으면 그리퍼 자리만 바꾼다."""
        values, ext = self.world.snapshot(), self.ext
        if ext is None:
            return values, False
        um, stale = ext.read_um()
        values["gripper"] = normalize_joint("gripper", um, ext.stroke_um)
        return values, stale

    def _command_loop(self) -> None:
        reader: ActionReader | None = None
        while self._running:
            if reader is None:
                try:
                    reader = ActionReader(self.arm_name)
                    logger.info("소비자 접속 (%s)", self.arm_name)
                    self._open_warned = False
                except ArmSegmentError:
                    time.sleep(0.02)
                    continue
                except OSError as exc:
                    # ⚠ 세그먼트는 있는데 못 연다 — 권한이다(컨테이너 root 가 0600 으로 만든
                    #   경우, NUC 2026-09-11). 여기서 예외가 새면 이 스레드가 **조용히 죽어**
                    #   팔이 영영 안 움직이고 저널엔 트레이스백 한 줄뿐이다. 한 번 말하고 재시도한다.
                    if not self._open_warned:
                        logger.warning("명령 세그먼트를 못 엽니다 (%s): %s — /dev/shm 권한? 만든 쪽이 0644 로 만들어야 한다",
                                       self.arm_name, exc)
                        self._open_warned = True
                    time.sleep(1.0)
                    continue
            try:
                got = reader.read_new(timeout_s=DEADMAN_CHECK_S, poll_s=ACTION_POLL_S)
            except Exception as exc:
                logger.warning("명령 읽기 실패 (%s): %s", self.arm_name, exc)
                reader.close(); reader = None
                continue
            if got is None:
                if not A.segment_path(A.segment_name(self.arm_name, A.KIND_ACTION)).exists():
                    logger.info("소비자 종료 (%s)", self.arm_name)
                    reader.close(); reader = None
                    self._deadman_held = False
                    self.world.hold()
                    continue
                if reader.is_stale() and not self._deadman_held:
                    self._deadman_held = True
                    self.world.hold()
                    logger.warning("데드맨 (%s): %dms 동안 명령 없음 — 현재 자세로 정지",
                                   self.arm_name, reader.deadman_ms)
                continue
            if self._estopped:
                continue
            self._deadman_held = False
            self._send(got["values"])

    def _send(self, values: dict[str, float]) -> None:
        now, _stale = self._values()
        goal, reason = filter_goal(now, values, self.safety, deadman_tripped=False)
        self.last_reason = reason
        if reason is not Reason.OK:
            self.filtered += 1
        if self.ext is not None:
            self.ext.send_um(denormalize_joint("gripper", goal["gripper"], self.ext.stroke_um))
        self.world.set_goal(goal)
        self.sent += 1
