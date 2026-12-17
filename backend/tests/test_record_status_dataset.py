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
    assert json.loads(RM._session_path().read_text()) == {"dataset": "user/apple", "reset_time_s": 20.0}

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
