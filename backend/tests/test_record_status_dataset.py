"""녹화 상태에 데이터셋 이름·데이터셋 번호·리셋 남은 시간 (wego-piper-web#9).

플러그인(episode-check)은 이게 없어서 녹화 전후로 늘어난 에피소드 수와 info.json 시각으로 데이터셋을
**짐작했다** — 다시 찍기 직후 정지처럼 수가 어긋나면 사본을 아예 못 만들었다. 리셋 남은 시간도 몰라서
[다시 찍기] 가 아직 먹히는지 알 수 없었다.
"""

from __future__ import annotations

import asyncio
import json

from app.services import record_manager as RM


def _started(monkeypatch, **kw):
    rm = RM.RecordManager()

    async def _start(cmd, env_extra=None):
        pass

    monkeypatch.setattr(rm.pm, "start", _start)
    asyncio.run(rm.start([], **kw))
    return rm


def test_status_carries_the_dataset_and_its_episode_index(monkeypatch):
    rm = _started(monkeypatch, total_episodes=10, dataset="user/apple", reset_time_s=20)
    s = rm.get_status()
    assert (s["dataset"], s["episode_index"], s["reset_time_s"]) == ("user/apple", None, 20.0)

    rm._try_parse_status("Recording episode 30")      # 이어 찍기 — 데이터셋의 31번째
    s = rm.get_status()
    assert (s["current_episode"], s["episode_index"]) == (0, 30), "화면 카운터는 0, 데이터셋 번호는 30"
    rm._try_parse_status("Recording episode 31")
    assert rm.get_status()["episode_index"] == 31


def test_reset_left_counts_down_only_while_resetting(monkeypatch):
    rm = _started(monkeypatch, total_episodes=10, dataset="user/apple", reset_time_s=20)
    now = [1000.0]
    monkeypatch.setattr(RM.time, "time", lambda: now[0])

    rm._try_parse_status("Recording episode 0")
    assert rm.get_status()["reset_left_s"] is None, "녹화 중에는 리셋 시간이 없다"
    rm._try_parse_status("Reset the environment")
    assert rm.get_status()["reset_left_s"] == 20.0
    now[0] += 7.5
    assert rm.get_status()["reset_left_s"] == 12.5
    now[0] += 60
    assert rm.get_status()["reset_left_s"] == 0.0, "넘겨도 음수가 아니다"
    rm._try_parse_status("Recording episode 1")      # [→] 로 건너뛰었거나 끝났다
    assert rm.get_status()["reset_left_s"] is None


def test_no_reset_time_means_no_countdown(monkeypatch):
    rm = _started(monkeypatch, total_episodes=10, dataset="user/apple", reset_time_s=0)
    rm._try_parse_status("Reset the environment")
    assert rm.get_status()["reset_left_s"] is None


def test_the_dataset_stays_after_the_recording_ends_until_the_next_start(monkeypatch):
    """끝난 녹화의 사본을 만드는 쪽이 읽는다 — 정지하자마자 지우면 쓸모가 없다."""
    rm = _started(monkeypatch, total_episodes=2, dataset="user/apple", reset_time_s=5)
    rm._try_parse_status("Finalize")
    assert rm.get_status()["dataset"] == "user/apple"
    async def _start(cmd, env_extra=None):
        pass
    monkeypatch.setattr(rm.pm, "start", _start)
    asyncio.run(rm.start([], total_episodes=3, dataset="user/pear", reset_time_s=5))
    s = rm.get_status()
    assert (s["dataset"], s["episode_index"]) == ("user/pear", None)


def test_reattach_recovers_the_dataset_but_not_the_reset_clock(monkeypatch):
    """게이트웨이가 재시작돼 유닛에 다시 붙으면 로그를 처음부터 다시 읽는다 — 리셋 줄을 **지금** 본 것처럼
    보이므로 남은 시간을 믿을 수 없다. 데이터셋 이름은 세션 표에서 되찾는다."""
    _started(monkeypatch, total_episodes=10, dataset="user/apple", reset_time_s=20)
    sess = json.loads(RM._session_path().read_text())
    assert (sess["dataset"], sess["reset_time_s"], sess["finished"]) == ("user/apple", 20.0, False)

    rm = RM.RecordManager()                         # 새 게이트웨이
    monkeypatch.setattr(rm.pm, "reattach", lambda: True, raising=False)
    assert rm.restore_running_process()
    rm._try_parse_status("Recording episode 4")
    rm._try_parse_status("Reset the environment")
    s = rm.get_status()
    assert (s["dataset"], s["episode_index"], s["reset_left_s"]) == ("user/apple", 4, None)


def test_reattach_without_a_session_file_still_attaches(monkeypatch):
    RM._session_path().unlink(missing_ok=True)
    rm = RM.RecordManager()
    monkeypatch.setattr(rm.pm, "reattach", lambda: True, raising=False)
    assert rm.restore_running_process(), "표를 못 읽어도 녹화에는 붙어야 한다 — 안 그러면 배타 가드가 헛돈다"
    assert rm.get_status()["dataset"] is None


def test_the_route_passes_the_dataset_and_reset_time():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "app" / "routers" / "recording.py").read_text()
    call = src.split("await record_manager.start(", 1)[1][:300]
    assert "dataset=body.repo_id" in call and "reset_time_s=" in call


# ── 녹화 마무리(사이드카) — 정지 버튼 없이 끝나도, 게이트웨이가 재시작돼도 (wego-piper-web#11) ──

from app.services.process_manager import ProcessState  # noqa: E402

SIDE = {"camera_mapping": {"top": "/dev/video0"}, "title": "사과", "description": "", "sim_scene": None}


def _hooked(rm):
    calls = []
    done = __import__("threading").Event()

    def hook(sess):
        calls.append(sess)
        done.set()
    rm.set_finish_hook(hook)
    return calls, done


def _settled(rm, done):
    """마무리 스레드가 표까지 다 쓸 때까지 — 훅은 표를 쓰기 전에 불린다."""
    assert done.wait(2), "마무리를 안 했다"
    with rm._finish_lock:
        pass


def test_a_recording_that_ends_on_its_own_still_writes_the_sidecars(monkeypatch):
    """정한 수를 다 찍으면 LeRobot 이 스스로 끝나고 아무도 `/recording/stop` 을 안 부른다."""
    rm = _started(monkeypatch, total_episodes=2, dataset="user/apple", reset_time_s=5, sidecars=SIDE)
    calls, done = _hooked(rm)
    rm._on_pm_state(ProcessState.RUNNING)
    rm._on_pm_state(ProcessState.IDLE)
    _settled(rm, done)
    assert calls[0]["dataset"] == "user/apple" and calls[0]["camera_mapping"] == {"top": "/dev/video0"}
    assert json.loads(RM._session_path().read_text())["finished"] is True


def test_stop_and_the_process_end_finish_only_once(monkeypatch):
    rm = _started(monkeypatch, total_episodes=2, dataset="user/apple", sidecars=SIDE)
    calls, done = _hooked(rm)
    rm._on_pm_state(ProcessState.RUNNING)
    assert rm.finish() is True                      # 정지 버튼 (업로드 중이면 프로세스는 아직 돈다)
    rm._on_pm_state(ProcessState.IDLE)              # 그 뒤 프로세스가 끝남
    assert rm.finish() is False
    assert len(calls) == 1


def test_a_recording_that_never_ran_has_nothing_to_finish(monkeypatch):
    rm = _started(monkeypatch, total_episodes=2, dataset="user/apple", sidecars=SIDE)
    calls, _ = _hooked(rm)
    rm._on_pm_state(ProcessState.ERROR)             # 시작하다 죽음
    assert rm.finish() is False and calls == []


def test_the_state_callback_still_reaches_the_screen(monkeypatch):
    rm = _started(monkeypatch, total_episodes=2, dataset="user/apple")
    seen = []
    rm.set_state_callback(seen.append)
    rm._on_pm_state(ProcessState.RUNNING)
    assert seen == [ProcessState.RUNNING], "마무리 훅이 화면으로 가는 상태 콜백을 가로챘다"


def test_after_a_gateway_restart_the_end_still_writes_the_sidecars(monkeypatch):
    """도중에 재시작하면 예전에는 매핑이 게이트웨이 메모리에만 있어 정지해도 아무것도 안 썼다."""
    _started(monkeypatch, total_episodes=10, dataset="user/apple", sidecars=SIDE)
    rm = RM.RecordManager()                          # 새 게이트웨이
    calls, done = _hooked(rm)
    monkeypatch.setattr(rm.pm, "reattach", lambda: True, raising=False)
    assert rm.restore_running_process()
    rm._on_pm_state(ProcessState.IDLE)
    assert done.wait(2)
    assert calls[0]["camera_mapping"] == {"top": "/dev/video0"} and calls[0]["title"] == "사과"


def test_a_recording_that_ended_while_the_gateway_was_down_is_finished_at_startup(monkeypatch):
    _started(monkeypatch, total_episodes=10, dataset="user/apple", sidecars=SIDE)
    rm = RM.RecordManager()
    calls, done = _hooked(rm)
    monkeypatch.setattr(rm.pm, "reattach", lambda: False, raising=False)
    assert rm.restore_running_process() is False
    _settled(rm, done)                               # 꺼진 동안 끝난 녹화를 마무리한다

    again = RM.RecordManager()                       # 그다음 재시작 — 이미 했다
    calls2, _ = _hooked(again)
    monkeypatch.setattr(again.pm, "reattach", lambda: False, raising=False)
    again.restore_running_process()
    assert again.finish() is False and calls2 == []


def test_the_hook_writes_the_camera_sidecar_and_skips_a_dataset_that_was_never_made(tmp_path, monkeypatch):
    from app.routers import recording

    monkeypatch.setattr(recording.settings, "lerobot_dir", tmp_path)
    recording.write_record_sidecars({**SIDE, "dataset": "user/none"})
    assert not (tmp_path / "user" / "none").exists(), "없는 데이터셋 자리에 폴더를 만들었다"

    (tmp_path / "user" / "apple" / "meta").mkdir(parents=True)
    (tmp_path / "user" / "apple" / "meta" / "info.json").write_text("{}")
    recording.write_record_sidecars({**SIDE, "dataset": "user/apple"})
    assert (tmp_path / "user" / "apple" / "meta" / "piper_cameras.json").is_file()


def test_the_gateway_reads_recording_logs_without_any_browser(monkeypatch):
    """게이트웨이가 재시작된 뒤 아무도 화면을 안 열었어도 녹화 로그를 읽는다.

    예전엔 로그 콜백이 첫 `/ws` 접속 때에야 걸려서, 외부 API·스크립트로 돈 녹화는 에피소드를 다 찍고도
    상태가 끝까지 phase=idle·episode_index=null 이었다 (.117 실측 2026-12-17)."""
    from app.routers import ws

    rm = RM.RecordManager()
    monkeypatch.setattr(ws, "record_manager", rm)

    async def boot_then_log():
        ws.setup_callbacks()                       # main.lifespan 이 부르는 것 — /ws 접속은 없다
        rm.pm._on_log("INFO 2026-12-17 07:59:29 ls/utils.py:227 Recording episode 4")

    asyncio.run(boot_then_log())
    s = rm.get_status()
    assert (s["phase"], s["episode_index"]) == ("recording", 4)


def test_startup_wires_the_callbacks_before_reattaching_the_recording():
    """재부착은 유닛 로그를 처음부터 다시 읽는다 — 콜백이 그 뒤에 걸리면 그 줄들은 아무도 안 읽는다."""
    import inspect

    from app import main

    src = inspect.getsource(main.lifespan)
    assert "setup_callbacks()" in src
    assert src.index("setup_callbacks()") < src.index("record_manager.restore_running_process()")
