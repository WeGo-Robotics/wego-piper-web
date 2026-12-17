"""
레코딩 프로세스 관리.
lerobot-record subprocess + 에피소드 상태 파싱 + 키 주입.

## 왜 systemd 유닛이 **아닌가** (ROADMAP 3b-7)

학습·정책서버·xferd 는 유닛으로 갔는데(3b-6) 녹화와 추론은 자식 프로세스로 남는다.
유닛의 값은 "게이트웨이가 죽어도 산다"인데, **이 둘은 게이트웨이가 죽으면 죽는 게
설계된 동작이다** — heartbeat 가 끊기면 estopd 가 SIGKILL 한다(실측 2.5초,
`stopped: ['recording']`). 유닛으로 감싸도 estopd 가 MainPID 를 죽이므로 결과가 같다.

즉 유닛화는 복잡도만 늘리고 수명은 하나도 안 늘린다. `ESTOP_TARGETS` 에서 녹화를
빼기로 결정한다면 그때 다시 볼 일이다 — 그 결정이 먼저다.
"""

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.services.systemd_process import make_process, ProcessState

logger = logging.getLogger(__name__)

# stdout 파싱 패턴
_RE_EPISODE = re.compile(r"Recording episode (\d+)")
_RE_SAVED = re.compile(r"Saved episode (\d+)")
_RE_RESET = re.compile(r"Reset")
_RE_DONE = re.compile(r"Done recording|Recording complete|Finalize")
# wrapper 가 찍는다 (start_record._install_dataset_guards) — 에피소드는 다 저장됐고 허브에 올리는 중
_RE_UPLOAD = re.compile(r"\[start_record\] hub upload started")
# wrapper 가 찍는다 (start_record._Scenario.saved) — 계획의 시도 하나가 성공으로 저장됐다
_RE_TRIAL_DONE = re.compile(r"\[start_record\] scenario trial=\S+ episode=\d+ outcome=success")


@dataclass
class RecordStatus:
    current_episode: int = 0
    total_episodes: int = 0
    phase: str = "idle"  # idle, recording, resetting, saving, uploading, done
    #: 지금(또는 마지막으로) 찍는 에피소드의 **데이터셋** 번호 — LeRobot 이 말하는 N 그대로
    episode_index: int | None = None
    #: 리셋이 시작된 시각(time.time) — 리셋 중일 때만
    reset_started: float | None = None


def _session_path():
    """녹화 세션 표 — 게이트웨이가 재시작돼 유닛에 다시 붙을 때 데이터셋 이름을 되찾는다."""
    from app.core.config import settings
    return settings.config_dir / "record_session.json"


class RecordManager:
    def __init__(self) -> None:
        # ⚠ **게이트웨이의 자식으로 두면 안 된다.** 예전에는 `ProcessManager()` 였고,
        #   그래서 게이트웨이를 재시작할 때마다 **돌고 있던 녹화가 같이 죽었다.**
        #   에피소드 메타는 10개씩 모아 쓰고 영상은 종료 때 마무리되므로, 그렇게
        #   죽으면 parquet 은 푸터 없이 잘리고 mp4 는 moov 없이 남아 **되살릴
        #   방법이 없다** — 실제로 13에피소드를 그렇게 잃었다.
        #
        #   학습·정책서버·업로드는 이미 유닛으로 돈다. 녹화만 빠져 있었다.
        #   (`PIPER_PROCESS_RUNNER=local` 이면 `make_process` 가 예전 동작을 준다.)
        self.pm = make_process("piper-record")
        self.status = RecordStatus()
        self._done_before = 0
        self._first_index: int | None = None
        self._by_trial = False
        #: 이번(또는 마지막) 녹화의 데이터셋 — 다음 녹화 전까지 남는다. 끝난 녹화의 사본을 만드는 쪽이 읽는다
        self.dataset: str | None = None
        self.reset_time_s: float = 0.0
        #: 유닛에 다시 붙었다 — 로그를 처음부터 다시 읽으므로 리셋이 **언제** 시작됐는지는 모른다
        self._restored = False
        self._on_status: Callable[[dict], None] | None = None
        self._original_log_cb: Callable[[str], None] | None = None

    @property
    def state(self) -> ProcessState:
        return self.pm.state

    @property
    def is_running(self) -> bool:
        return self.pm.state in (ProcessState.RUNNING, ProcessState.STARTING)

    def set_status_callback(self, cb: Callable[[dict], None]) -> None:
        self._on_status = cb

    def set_log_callback(self, cb: Callable[[str], None]) -> None:
        self._original_log_cb = cb
        self.pm.set_log_callback(self._intercept_log)

    def set_state_callback(self, cb: Callable[[ProcessState], None]) -> None:
        self.pm.set_state_callback(cb)

    def _intercept_log(self, line: str) -> None:
        self._try_parse_status(line)
        if self._original_log_cb:
            self._original_log_cb(line)

    def _try_parse_status(self, line: str) -> None:
        changed = False

        m = _RE_EPISODE.search(line)
        if m:
            # ⚠ N 은 **데이터셋의** 에피소드 번호다 — 이어 찍으면 이미 있던 수부터 시작한다.
            #   그대로 쓰면 300개 계획을 120개 찍고 이어 찍을 때 "120 / 180" 이 됐다.
            #   처음 본 N 을 이번 세션의 0 으로 보고 시작 때 이미 찍은 수를 더한다.
            n = int(m.group(1))
            if self._first_index is None:
                self._first_index = n
            if not self._by_trial:
                self.status.current_episode = self._done_before + n - self._first_index
            self.status.phase = "recording"
            self.status.episode_index = n
            self.status.reset_started = None
            changed = True

        # 시나리오는 시도를 센다 — 실패로 표시한 에피소드는 저장돼도 그 시도는 큐에 남는다
        if self._by_trial and _RE_TRIAL_DONE.search(line):
            self.status.current_episode += 1
            changed = True

        m = _RE_SAVED.search(line)
        if m:
            self.status.phase = "saving"
            changed = True

        if _RE_RESET.search(line):
            self.status.phase = "resetting"
            self.status.reset_started = time.time()
            changed = True

        if _RE_DONE.search(line):
            self.status.phase = "done"
            self.status.reset_started = None
            changed = True

        if _RE_UPLOAD.search(line):
            self.status.phase = "uploading"
            self.status.reset_started = None
            changed = True

        if changed and self._on_status:
            self._on_status(self.get_status())

    async def start(
        self, cmd: list[str], total_episodes: int = 0,
        env_extra: dict[str, str] | None = None,
        done: int = 0, by_trial: bool = False,
        dataset: str = "", reset_time_s: float = 0.0,
    ) -> None:
        """`done` 은 `total_episodes` 중 이번 세션 전에 이미 찍은 수(시나리오 이어 찍기).
        `by_trial` 이면 계획의 시도가 성공으로 저장될 때만 센다.
        `dataset`·`reset_time_s` 는 상태에 싣는다 — 플러그인이 어느 데이터셋인지, 다시 찍을 시간이 얼마나
        남았는지 짐작하지 않게 (wego-piper-web#9)."""
        self.status = RecordStatus(current_episode=done, total_episodes=total_episodes)
        self._done_before, self._first_index, self._by_trial = done, None, by_trial
        self.dataset, self.reset_time_s, self._restored = dataset or None, float(reset_time_s or 0), False
        try:
            _session_path().parent.mkdir(parents=True, exist_ok=True)
            _session_path().write_text(json.dumps({"dataset": self.dataset, "reset_time_s": self.reset_time_s}))
        except OSError as e:
            logger.warning("녹화 세션 표를 못 썼다 (재부착 때 데이터셋 이름을 잃는다): %s", e)
        await self.pm.start(cmd, env_extra=env_extra)

    async def stop(self) -> None:
        await self.pm.stop()

    def send_key(self, key: str) -> None:
        """에피소드 제어 명령 전송.

        `right`=지금 마감하고 저장 → 다음 (**건너뛰기가 아니다**),
        `left`=폐기 후 재녹화, `escape`=저장하고 종료.

        헤드리스라 pynput 키 주입은 불가하므로, 버스 제어 채널로 wrapper 에 명령을
        보내 LeRobot events dict 를 직접 set 한다."""
        from app.services.control_bridge import control_bridge
        if control_bridge.send(key):
            logger.info("Sent control command: %s", key)
        else:
            logger.warning("Control command not delivered: %s", key)

    def restore_running_process(self) -> bool:
        """게이트웨이가 재시작됐을 때 **아직 도는 녹화 유닛에 다시 붙는다.**

        상태만 잃으면 화면은 "녹화 안 함" 인데 팔은 계속 움직이고, 배타 가드가
        헛돌아 그 위에 학습·추론을 얹을 수 있게 된다.
        """
        reattach = getattr(self.pm, "reattach", None)   # 자식 러너에는 없다
        if not (reattach and reattach()):
            return False
        self._restored = True
        try:
            sess = json.loads(_session_path().read_text())
            self.dataset = sess.get("dataset") or None
            self.reset_time_s = float(sess.get("reset_time_s") or 0)
        except (OSError, ValueError, TypeError, AttributeError) as e:
            logger.warning("녹화 세션 표를 못 읽었다 — 데이터셋 이름 없이 붙는다: %s", e)
        return True

    def reset_left_s(self) -> float | None:
        """리셋 중이면 남은 초(0 이상), 아니면 None. 다시 붙은 녹화는 리셋 시작 시각을 모르므로 None.

        ⚠ 게이트웨이가 리셋 줄을 **본** 시각부터 잰다 — 로그 전달 지연(1초 안쪽)만큼 실제보다 길게 나온다.
        사람이 [→] 로 리셋을 건너뛰면 다음 "Recording episode" 줄이 올 때 None 이 된다."""
        t0 = self.status.reset_started
        if self._restored or t0 is None or self.status.phase != "resetting" or self.reset_time_s <= 0:
            return None
        return round(max(0.0, self.reset_time_s - (time.time() - t0)), 1)

    def get_status(self) -> dict:
        progress = 0.0
        if self.status.total_episodes > 0:
            progress = self.status.current_episode / self.status.total_episodes
        return {
            "state": self.pm.state.value,
            "current_episode": self.status.current_episode,
            "total_episodes": self.status.total_episodes,
            "phase": self.status.phase,
            "progress": round(progress, 4),
            # 플러그인이 읽는 것 (plugins/README.md "녹화 상태") — 화면은 아직 안 쓴다
            "dataset": self.dataset,
            "episode_index": self.status.episode_index,
            "reset_time_s": self.reset_time_s,
            "reset_left_s": self.reset_left_s(),
        }


record_manager = RecordManager()
