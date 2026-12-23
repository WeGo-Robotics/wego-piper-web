"""`wrapper/goal_bake.py` 를 멈추면 굽는 도구의 일꾼까지 멈춘다 — 컨테이너에는 대신 정리해 줄 systemd 가 없다."""

import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="/proc 로 살아 있는지 본다")

REPO = Path(__file__).resolve().parents[2]
TOOL = """
import os, pathlib, sys, time
from concurrent.futures import ProcessPoolExecutor
def work(d):
    pathlib.Path(d, f"{os.getpid()}.pid").touch()
    time.sleep(60)
if __name__ == "__main__":
    here = str(pathlib.Path(__file__).parent)
    pathlib.Path(here, f"{os.getpid()}.pid").touch()
    with ProcessPoolExecutor(2) as ex:
        list(ex.map(work, [here, here]))
"""


def _alive(pid: int) -> bool:
    """좀비는 끝난 것이다."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def _until(cond, sec: float = 10.0) -> bool:
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_stopping_a_bake_stops_its_workers_too(tmp_path):
    for d in ("wrapper", "tools", "rec"):
        (tmp_path / d).mkdir()
    shutil.copy(REPO / "wrapper" / "goal_bake.py", tmp_path / "wrapper")
    (tmp_path / "tools" / "build_ik_prior.py").write_text(TOOL)
    (tmp_path / "rec" / "request.json").write_text("{}")
    p = subprocess.Popen([sys.executable, str(tmp_path / "wrapper" / "goal_bake.py"), str(tmp_path / "rec")])
    pids = lambda: [int(f.stem) for f in (tmp_path / "tools").glob("*.pid")]           # noqa: E731
    try:
        assert _until(lambda: len(pids()) == 3)
        p.terminate()
        assert p.wait(5) == -signal.SIGTERM, "신호로 끝난 것으로 남아야 systemd 가 실패로 안 본다"
        assert _until(lambda: not any(map(_alive, pids()))), "굽기는 끝났는데 일꾼이 돈다"
        assert not (tmp_path / "rec" / "error.json").exists()
    finally:
        p.kill()
        subprocess.run(["kill", "-9", *map(str, pids())], capture_output=True)
