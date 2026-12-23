"""길 모델 굽기 한 번 — `piper-goal-bake` 유닛의 몸통 (feature/ai-ik-solver.md §5-6).

    python wrapper/goal_bake.py <기록 폴더>

기록 폴더의 `request.json`(고른 데이터셋)을 읽어 굽는 도구 둘을 차례로 부른다.

    tools/build_ik_prior.py    시연 사전   (CPU)
    tools/build_goal_traj.py   길 모델     (GPU, LeRobot 의 ACT)

남기는 것은 `piper_ik_prior.npz` · `piper_goal_traj.npz` · `bake.log`, 그리고 끝나면 `result.json` 이나 `error.json` 하나다.
게이트웨이는 파일만 읽는다 — 굽는 동안 게이트웨이가 다시 떠도 잃는 것이 없다.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def stop_with(group: int) -> None:
    """멈추라는 신호를 굽는 도구와 그 일꾼들까지 보낸다.

    ⚠ 유닛으로 돌 때는 systemd 가 전부 정리하지만 **컨테이너에서는 게이트웨이가 이 프로세스에만 신호를 준다.** 넘기지
    않으면 화면은 멈췄다고 하는데 일꾼이 CPU·GPU 를 계속 쓴다(2026-12-23, 컨테이너 확인에서 찾음)."""
    def stop(*_) -> None:
        try:
            os.killpg(group, signal.SIGTERM)
        except ProcessLookupError:
            pass
        signal.signal(signal.SIGTERM, signal.SIG_DFL)      # 신호로 끝난 것으로 남는다 — systemd 가 실패로 안 본다
        os.kill(os.getpid(), signal.SIGTERM)

    signal.signal(signal.SIGTERM, stop)


def run(cmd: list[str], log) -> None:
    p = subprocess.Popen([sys.executable, "-u", *cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         start_new_session=True)
    stop_with(p.pid)
    last: list[str] = []
    for line in p.stdout:
        print(line, end="", flush=True)
        log.write(line)
        log.flush()
        last = (last + [line.strip()])[-5:] if line.strip() else last
    if p.wait():
        raise RuntimeError(last[-1] if last else f"{Path(cmd[0]).name} 이 {p.returncode} 로 끝났습니다")


def main() -> None:
    d = Path(sys.argv[1])
    began = time.time()
    trial = d / "trial"
    steps = json.loads((d / "request.json").read_text()).get("steps") or {}
    common = ["--request", str(d / "request.json"), "--progress", str(d)]
    more = lambda k: ["--steps", str(steps[k])] if k in steps else []                   # noqa: E731
    try:
        with open(d / "bake.log", "a") as log:
            run([str(TOOLS / "build_ik_prior.py"), *common, "--out", str(d / "piper_ik_prior.npz"),
                 "--keep", str(trial), *more("prior")], log)
            run([str(TOOLS / "build_goal_traj.py"), *common, "--out", str(d / "piper_goal_traj.npz"),
                 "--prior", str(trial / "trial_prior.npz"), *more("path")], log)
    except Exception as e:
        (d / "error.json").write_text(json.dumps({"error": str(e), "at": time.time()}, ensure_ascii=False))
        sys.exit(1)
    finally:
        shutil.rmtree(trial, ignore_errors=True)
    import numpy as np

    with np.load(d / "piper_ik_prior.npz") as z:
        prior = json.loads(str(z["meta"]))
    path = json.loads((d / "piper_goal_traj.json").read_text())
    out = {"at": time.time(), "seconds": round(time.time() - began), "frames": path["frames"], "episodes": path["episodes"],
           "prior": prior["unseen_datasets"], "path": path["held_out"]}
    tmp = d / "result.tmp"
    tmp.write_text(json.dumps(out, ensure_ascii=False))
    tmp.replace(d / "result.json")          # 이 파일이 있으면 다 끝난 것이다


if __name__ == "__main__":
    main()
