"""게이트웨이 ↔ estopd 연결.

E-stop 감시 자체는 **독립 프로세스**(`daemons/estopd.py`)가 한다. 게이트웨이는 두 가지만 한다:

1. heartbeat 와 활동 PID 를 버스에 **올린다** (estopd 가 읽는다)
2. estopd 가 죽인 결과를 **읽어** UI 에 표시한다

정지 자체는 estopd 가 PID 를 직접 kill 하므로 **게이트웨이가 멈춰 있어도 팔은 선다.**
이게 in-process 워치독과의 결정적 차이다 (refactor/daemon-inventory.md #1).

버스가 없어도 게이트웨이는 떠야 한다 — Redis 미실행 시 조용히 비활성으로 동작하고
`bus_available=False` 로 알린다.

⚠ **`bus_available` 은 지금 값이다.** 한동안 기동 때 한 번 본 값이라, 도는 중에 버스가 끊겨도
대시보드는 "정상" 이고 비상 정지는 성공이라 답했다 — 팔의 힘을 끊는 것은 버스 알림을 듣는
robotd 라 실제로는 아무도 못 들었다(.117 의 2026-12-08 고장을 재현해 확인).
"""

import asyncio
import logging
import time
import os
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import settings
from app.services import exclusivity
from app.services.exclusivity import Activity

logger = logging.getLogger(__name__)

# estopd 가 죽일 대상 = 로봇을 물리적으로 움직이는 활동
_TRACKED: tuple[Activity, ...] = tuple(exclusivity.ESTOP_TARGETS)

#: 박동이 끊겼지만 힘은 남은 정지 — 목표 리더의 세션이 닫히며 남기는 까닭
HELD = "부르는 쪽의 heartbeat 가 끊겼다 — 팔은 힘을 쥔 채 그 자리에 있다"


class EstopBridge:
    def __init__(self) -> None:
        self._bus = None
        self._available = False
        self._last_beat: float | None = None
        #: 외부 API(`/api/ext/v1/heartbeat`)로 온 것만. 목표 리더가 "연 쪽이 살아 있나" 를 이걸로 본다
        self._last_ext_beat: float | None = None
        self._last_seq: int | None = None
        self._log_next = False
        self._gap_seq: int | None = None

    def connect(self) -> bool:
        try:
            from piper_bus import Bus

            bus = Bus()
            if not bus.ping():
                raise RuntimeError("ping 실패")
            self._bus, self._available = bus, True
            logger.info("E-stop 버스 연결됨 — 감시는 estopd 가 한다")
        except Exception as e:
            self._bus, self._available = None, False
            logger.warning(
                "E-stop 버스에 연결할 수 없습니다 (%s). "
                "estopd 가 없으면 heartbeat 타임아웃 정지가 동작하지 않는다.", e
            )
        return self._available

    @property
    def available(self) -> bool:
        return self._available

    def probe(self) -> bool:
        """지금 버스가 답하나. 기동 때 못 붙었으면 여기서 다시 붙는다 (`device_watch` 가 2초마다 부른다)."""
        if self._bus is None:
            if self.connect():
                self.sync_activities()
            return self._available
        ok = self._bus.ping()
        if ok != self._available:
            self._available = ok
            if ok:
                logger.info("버스가 돌아왔습니다")
                self.sync_activities()      # 끊긴 동안 바뀐 PID·armed 를 다시 올린다
            else:
                logger.error("버스가 끊겼습니다 — 비상 정지로 팔의 힘을 끊을 수 없습니다")
        return ok

    # ── 게이트웨이 → 버스 ──

    # heartbeat 가 이 간격보다 벌어지면 남긴다. estopd 한도(2.0s)보다 낮게 잡아
    # **터지기 전의 조짐**까지 본다 — 실측 실패가 2.1s 였으므로 2.0s 로는 늦다.
    GAP_WARN_S = 1.0

    def heartbeat(self, client: dict | None = None, *, external: bool = False) -> None:
        """브라우저 생존 신호. **도착 간격을 잰다.**

        게이트웨이는 이 요청에 0.3s 넘게 걸린 적이 없는데도 estopd 가 2.1s 공백을
        봤다. 그렇다면 늦은 것은 여기가 아니라 **보내는 쪽**이므로, 서버가 본
        간격과 클라이언트가 스스로 잰 간격을 나란히 남겨 어디서 벌어졌는지 가른다:

        - 둘 다 크다 → 브라우저 타이머가 멎었다 (탭 throttle, 메인 스레드 정체)
        - 서버만 크다 → 전송 구간 (네트워크, 프록시, 서버 큐)
        - `hidden=True` → 탭이 백그라운드였다
        """
        now = time.monotonic()
        prev, self._last_beat = self._last_beat, now
        if external:
            self._last_ext_beat = now
        info = client or {}
        seq = info.get("seq")
        prev_seq, self._last_seq = self._last_seq, seq if seq is not None else self._last_seq

        if prev is not None and (now - prev) >= self.GAP_WARN_S:
            # 빠진 번호 = 그 사이 요청이 **아예 안 왔다**. 번호가 이어지는데 간격만
            # 벌어졌다면 늦게 온 것이다 — 둘은 고칠 곳이 다르다.
            missed = ""
            if seq is not None and prev_seq is not None:
                lost = seq - prev_seq - 1
                missed = f", 유실 {lost}건" if lost > 0 else ", 유실 없음"
            logger.warning(
                "heartbeat 간격 %.2fs (%s, 타이머 %sms, 왕복 %sms, hidden=%s%s)",
                now - prev, info.get("via", "?"), info.get("gap", "?"),
                info.get("rtt", "?"), info.get("hidden", "?"), missed,
            )
            # ⚠ 위 `왕복` 은 **직전** 요청 것이다 — 방금 늦은 그 요청의 왕복은
            #   클라이언트가 아직 모른다(보낸 뒤에야 안다). 그래서 바로 다음 비트를
            #   한 줄 더 찍는다. 거기 실려 오는 값이 **늦은 요청 자신의 왕복**이다.
            self._log_next = True
            self._gap_seq = seq
        elif self._log_next:
            self._log_next = False
            # ⚠ 짝이 맞을 때만 의미가 있다. 겹친 요청 때문에 다른 순번의 왕복이
            #   실려 오면 그건 늦었던 그 요청의 값이 아니다 — 그걸 모른 채 읽어서
            #   같은 숫자를 두 번 찍고 있었다.
            got, want = info.get("rttSeq"), self._gap_seq
            if got is not None and want is not None and got != want:
                logger.warning("  ↑ 늦었던 요청(#%s)의 왕복을 못 받았다 (받은 것: #%s)",
                               want, got)
            else:
                logger.warning("  ↑ 늦었던 요청(#%s)의 왕복 %sms",
                               want, info.get("rtt", "?"))

        if self._bus:
            try:
                self._bus.beat()
            except Exception as e:
                logger.debug("heartbeat 전송 실패: %s", e)

    def beat_age(self, *, external: bool, since: float) -> float:
        """마지막 박동이 몇 초 전인가(monotonic). `since` 뒤로 온 것이 없으면 `since` 부터 잰다."""
        last = self._last_ext_beat if external else self._last_beat
        return time.monotonic() - max(since, last or 0.0)

    def tripped_since(self, at: float) -> str:
        """`at`(벽시계) 뒤에 E-stop 이 걸렸으면 그 이유, 아니면 빈 문자열.

        목표 리더는 게이트웨이 안의 스레드라 estopd 가 죽일 PID 가 없다 — 알림을 보고 스스로 닫는다."""
        if not self._bus:
            return ""
        try:
            last = self._bus.last_estop() or {}
        except Exception:
            return ""
        if float(last.get("at") or 0.0) <= at:
            return ""
        return HELD if last.get("hold") is True else str(last.get("reason") or "E-stop")

    def sync_activities(self) -> None:
        """지금 실행 중인 활동의 PID 를 버스에 올린다.

        estopd 는 이 PID 를 직접 죽인다. 상태가 바뀔 때마다 부른다.
        """
        if not self._bus:
            return
        try:
            any_running = False
            for activity in _TRACKED:
                if activity is Activity.PLUGIN:
                    continue          # 아래에서 플러그인마다 따로 올린다
                pid = _pid_of(activity)
                self._bus.set_activity_pid(activity.value, pid)
                any_running = any_running or pid is not None
            # 플러그인은 여럿이라 키가 `plugin:<name>` 이다. estopd 는 키를 가리지 않고
            # 버스의 PID 를 전부 죽이므로 데몬은 모른 채로 된다 (feature/plugins.md §3-7).
            from app.services.plugins import registry as _plugins

            for key, pid in _plugins.estop_pids().items():
                self._bus.set_activity_pid(key, pid)
                any_running = any_running or pid is not None
            # 목표 리더는 PID 가 없지만 감시는 받는다 — 부르는 쪽이 화면 밖의 에이전트라 죽어도 아무도
            # 모른다. 조그·자세 조종은 손을 떼면 서므로 예전대로 감시하지 않는다 (feature/llm-direct-control.md)
            from app.services.goal_leader import goal_leaders

            # 도는 것이 그것뿐이면 박동이 끊겨도 힘은 남긴다 — 세우는 것은 세션과 데드맨이 한다 (contract.ESTOP_HOLD)
            hold = goal_leaders.is_running and not any_running
            any_running = any_running or goal_leaders.is_running
            # 로봇을 움직이는 게 하나도 없으면 감시를 끈다 (오탐 방지)
            self._bus.set_armed(any_running, hold=hold)
            if any_running:
                self._bus.beat()  # arm 직후 즉시 타임아웃 나지 않도록
        except Exception as e:
            logger.debug("활동 동기화 실패: %s", e)

    # ── 버스 → 게이트웨이 ──

    def status(self) -> dict:
        armed, last = False, None
        if self._bus:
            try:
                armed = self._bus.is_armed()
                last = self._bus.last_estop()
                self._available = True
            except Exception:
                self._available = False
        return {
            "bus_available": self._available,
            "armed": armed,
            "last_trigger": last,
            "timeout_ms": settings.estop_timeout_ms,
            "heartbeat_interval_ms": settings.estop_heartbeat_interval_ms,
        }

    async def trigger_manual(self) -> dict:
        """수동 E-stop. `{status, stopped, torque_off, error}`.

        게이트웨이가 살아 있는 경우이므로 여기서 바로 죽인다 (버스 왕복을 기다리지 않는다).
        **팔의 힘은 여기서 못 끊는다** — 버스 알림을 들은 robotd 가 끊는다. 그래서 알림이 못 나갔으면
        `torque_off=False` 로 말한다. 프로세스만 멎고 팔은 힘을 쥔 채인데 성공이라 답하면 사람이 믿는다.
        """
        stopped = [a.value for a in await exclusivity.estop_all()]
        error = await asyncio.to_thread(self._announce_estop, stopped)
        if error:
            logger.error("비상 정지: %s", error)
        return {"status": "incomplete" if error else "stopped", "stopped": stopped,
                "torque_off": error is None, "error": error}

    def _announce_estop(self, stopped: list[str]) -> str | None:
        """버스에 알린다. 못 알렸으면 사람이 읽을 이유."""
        from piper_bus import contract as C

        # 두 번 — Redis 가 막 다시 떴으면 쥐고 있던 연결의 첫 명령만 실패한다. 알림은 겹쳐도 해가 없다.
        for _ in range(2):
            try:
                if self._bus is None and not self.connect():
                    continue
                self._bus.record_estop(C.ESTOP_REASON_MANUAL, stopped, [])
                break
            except Exception as e:
                logger.warning("E-stop 알림 실패: %s", e)
        else:
            self._available = False
            return ("비상 정지 신호가 로봇팔에 전달되지 않았습니다 — Redis 연결이 끊겨 있습니다. "
                    "팔에 힘이 그대로 들어가 있을 수 있습니다 — 위험하면 팔을 받치고 전원을 직접 끄세요.")
        self._available = True
        self.sync_activities()
        if _can_arms_without_robotd():
            return ("비상 정지 신호를 받을 로봇 데몬(piper-robotd)이 떠 있지 않습니다. "
                    "팔에 힘이 그대로 들어가 있을 수 있습니다 — 위험하면 팔을 받치고 전원을 직접 끄세요.")
        return None


def _can_arms_without_robotd() -> bool:
    """실물 팔을 쓰기로 해 뒀는데 그 팔의 힘을 끊을 robotd 가 없나."""
    from app.services import robot_manager as rm

    if not any(a.ready and a.transport == "can" for a in rm.robot_manager.arms.values()):
        return False
    return not rm.robotd_available()


def bus_mount_is_stale() -> bool:
    """컨테이너가 **지워진 옛 소켓 폴더**를 쥐고 있나.

    Redis 가 다시 뜨면 systemd 가 `/run/redis` 를 지우고 새로 만든다. 바인드 마운트는 옛 폴더에
    묶인 채라 새 소켓이 영영 안 보인다 — 게이트웨이 프로세스만 다시 띄워서는 안 풀리고 컨테이너를
    다시 띄워야 한다. 지워진 폴더는 링크 수가 0 이다."""
    from piper_bus import client

    u = urlsplit(client.url())
    if u.scheme != "unix":
        return False
    try:
        return os.stat(Path(u.path).parent).st_nlink == 0
    except OSError:
        return False


def _pid_of(activity: Activity) -> int | None:
    """활동이 실행 중이면 그 subprocess PID."""
    if not exclusivity.is_running(activity):
        return None
    from app.services.process_manager import process_manager
    from app.services.record_manager import record_manager

    pm = {Activity.INFERENCE: process_manager, Activity.RECORDING: record_manager.pm}.get(activity)
    return pm.pid if pm else None


def env_for_daemon() -> dict[str, str]:
    """estopd 에 넘길 환경변수 — 타임아웃이 두 곳에서 갈리지 않게 한다."""
    return {
        "PIPER_ESTOP_TIMEOUT_S": str(settings.estop_timeout_ms / 1000.0),
        "PIPER_ESTOP_POLL_S": str(
            max(0.05, settings.estop_heartbeat_interval_ms / 1000.0 / 2)
        ),
        **({"PIPER_REDIS_URL": os.environ["PIPER_REDIS_URL"]}
           if "PIPER_REDIS_URL" in os.environ else {}),
    }


estop_bridge = EstopBridge()
