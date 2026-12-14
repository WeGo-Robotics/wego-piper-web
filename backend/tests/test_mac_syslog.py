"""macOS — 저널이 없어 launchd 로그 파일(~/.piper/log/piper-<유닛>.log)을 읽는다 (app/services/syslog.py).

잠그는 것: unitd 와 같은 모양의 항목·같은 허용 목록·같은 레벨 판정, 시각 없는 줄(트레이스백)은 앞줄 시각을 물려받아
"오류만" 에 같이 잡힌다, 유닛이 섞여도 시각 순, `since`. CPU 사용률은 /proc/stat 대신 psutil.
"""
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def logs(tmp_path, monkeypatch):
    from app.services import syslog

    monkeypatch.setattr(syslog, "DAEMON_LOG_DIR", tmp_path)
    (tmp_path / "piper-rsd.log").write_text(
        "2026-11-16 10:00:00,100 [INFO] rsd: 장치 3개 발견\n"
        "2026-11-16 10:00:05,000 [ERROR] rsd: 파이프라인 실패\n"
        "Traceback (most recent call last):\n"
        '  File "/x/hub.py", line 1, in start\n'
        "RuntimeError: failed to set power state\n")
    (tmp_path / "piper-camerad.log").write_text(
        "[PiperCamera] 카메라 권한: authorized\n"
        "2026-11-16 10:00:03,000 [INFO] camerad: 장치 1개 발견\n"
        "2026-11-16 10:00:04,000 [WARNING] camerad: 연결 실패\n")
    return syslog


def test_files_merge_by_time_with_the_journal_shape(logs):
    out = logs._fetch_files("all", 100, "info", None)
    assert out["source"] == "files" and not out["partial"]
    msgs = [(e["unit"], e["msg"][:30]) for e in out["entries"]]
    assert msgs.index(("camerad", "2026-11-16 10:00:03,000 [INFO]")) < msgs.index(("rsd", "2026-11-16 10:00:05,000 [ERROR"))
    assert {"t", "unit", "level", "msg", "count", "t_last"} <= set(out["entries"][0])


def test_errors_keep_the_traceback_lines_at_the_error_time(logs):
    out = logs._fetch_files("rsd", 100, "error", None)
    rows = [e["msg"] for e in out["entries"]]
    assert rows[0].endswith("파이프라인 실패") and rows[-1].startswith("RuntimeError"), rows
    assert len({e["t"] for e in out["entries"]}) == 1, "트레이스백 줄이 앞줄 시각을 안 물려받았다"


def test_since_and_unknown_unit(logs):
    assert [e["unit"] for e in logs._fetch_files("all", 100, "info", "2026-11-16 10:00:04")["entries"]] == \
        ["camerad", "rsd", "rsd", "rsd", "rsd"]
    with pytest.raises(ValueError):
        logs._fetch_files("없는유닛", 10, "info", None)
    with pytest.raises(ValueError):
        logs._fetch_files("all", 10, "info", "어제쯤")


def test_fetch_reads_files_on_macos_without_unitd(logs, monkeypatch):
    from app.services import units

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(units, "unitd_available", lambda: False)
    out = logs.fetch("camerad", 10, "warning", None)
    assert out["via"] == "local" and [e["msg"][-5:] for e in out["entries"]] == ["연결 실패"]


def test_cpu_on_macos_comes_from_psutil(monkeypatch):
    from app.services import resources

    monkeypatch.setattr(resources.sys, "platform", "darwin")
    monkeypatch.setattr(resources, "_psutil_primed", False)
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(cpu_percent=lambda interval=None: 42.04))
    assert resources.cpu_pct() is None, "첫 호출은 기준점만 — /proc/stat 길과 같은 뜻"
    assert resources.cpu_pct() == 42.0


def test_importing_the_log_parser_does_not_take_over_the_gateway_log_format():
    """게이트웨이가 unitd 의 파서를 import 하자 게이트웨이 로그가 전부 "unitd:" 로 찍혔다(Mac 실측 2026-11-30)."""
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    code = "import logging; from daemons import unitd; print(len(logging.getLogger().handlers))"
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                         env={**__import__("os").environ, "PYTHONPATH": f"{root}:{root}/bus:{root}/shm"})
    assert out.stdout.strip() == "0", out.stdout + out.stderr

