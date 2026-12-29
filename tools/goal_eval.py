"""범용 LLM 이 시뮬 팔로 큐브를 통에 넣는 것을 재다 (feature/llm-direct-control.md §7 — 2단계).

    python tools/goal_eval.py locate --out 폴더              # 좌표 재기의 오차만 (모델 안 부름)
    python tools/goal_eval.py run    --out 폴더 -n 20 -j 4   # 다섯 조건 × 20회
    python tools/goal_eval.py script --out 폴더 -n 20        # 기준선: 스크립트 시연, 같은 자리·같은 채점
    python tools/goal_eval.py oracle --out 폴더 --scene hard # 풀 수 있는 장면인가: 정답을 아는 쪽이 같은 도구로 푼다
    python tools/goal_eval.py report --out 폴더

떠 있는 유닛은 안 건드린다 — 일꾼마다 simd·estopd·게이트웨이를 따로 띄운다(포트·shm·redis DB 가 따로다).

- **자리는 조건끼리 같다.** 큐브 자리 스무 곳을 씨앗으로 정해 모든 조건이 같은 곳에서 시작한다. 차례는 자리마다
  다섯 조건을 한 번씩이라, 도중에 멈춰도 조건마다 비슷한 수가 남는다.
- **장면은 셋이다**(`--scene`). `plain` 은 반듯한 큐브 하나, `turn` 은 돌아간 큐브, `hard` 는 돌아간 큐브에 이웃 둘과 칸막이다.
  어려운 장면은 모델을 부르기 전에 `oracle` 로 풀리는지부터 본다 — 못 푸는 장면의 실패는 모델의 것이 아니다.
- **채점은 simd 가 아는 큐브 위치로 한다.** 모델의 말은 안 본다. 통 안에 놓여 있고 집게가 열려 있으면 성공이다.
  `hard` 에서는 다른 물건이 제자리에 서 있어야 한다.
- **사용 한도를 읽고 스스로 멈춘다.** `claude` 가 구독으로 로그인돼 있으면 쓰는 것은 사람과 나눠 쓰는 한도다.
  다시 부르면 끝난 회차는 건너뛰고 이어 간다.
- 조건의 차이는 제품의 도구를 **빼서** 만든다(`path` 없는 move, `piper_locate` 없음). 재는 글이 곧 제품의 글이다.

⚠ 다른 세션이 시뮬을 고치는 중이면 커밋한 것의 사본에서 돌린다 — `git archive <커밋> | tar -x -C 폴더`.
"""

from __future__ import annotations

import argparse
import atexit
import base64
import hashlib
import json
import math
import multiprocessing as mp
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PARTS = ("backend", "robot", "sim", "cam", "shm", "bus", "plugin-sdk")
sys.path[:0] = [str(REPO / d) for d in PARTS]

import numpy as np  # noqa: E402

TASK = "큐브를 집어 통 안에 넣어라. 큐브가 통 안에 놓이고 집게가 열려 있으면 끝이다. piper 도구만 써라."
SCENES = {"plain": "반듯한 큐브", "turn": "돌아간 큐브", "hard": "돌아간 큐브 + 이웃 + 칸막이"}
#: 물건이 여럿인 장면에서는 어느 것인지와 건드리지 말 것을 말해야 한다 — 채점이 그것을 센다
TASK_HARD = "빨간 " + TASK.replace("끝이다.", "끝이다. 다른 물건은 밀거나 쓰러뜨리지 마라.")
MODEL_A, MODEL_B = "claude-sonnet-5-6", "claude-opus-5-6"
CONDS = {"base": "기준", "single": "한 걸음씩", "front": "카메라 +front", "locate": "좌표 재기", "modelb": "모델 B",
         "locateb": "모델 B + 좌표 재기"}
LOCATES = ("locate", "locateb")              # 제품 그대로인 조건
SEED = 20261222
BIN_XY, BIN_HALF = (0.35, -0.25), 0.078      # 기본 가상환경의 통. 큐브 중심이 벽 안쪽에 있어야 한다
#: 칸막이와 기둥의 높이. 통 위에서 아래를 본 집게는 110mm 까지만 들리고, 문 큐브는 집게 중심 아래로 28mm 를 늘어뜨린다
TALL = 0.060
CARRY = 105                                  # 정답을 아는 쪽이 드는 높이(mm)
MOVED = 0.010                                # 다른 물건이 이보다 움직였으면 건드린 것이다
OPEN_PCT = 62.0                              # 큐브를 비스듬히 문 집게가 60% 까지 벌어진다 (반듯하게 물면 37%)
RUN_S = 900                                  # 세션 예산(600초)보다 길게
STOP_AT = {"five_hour": 0.85, "seven_day": 0.90}
FOLLOWER = "sim_follower1"


def spots(n: int) -> list[tuple[float, float]]:
    """큐브 자리 — 스크립트 시연과 같은 범위. n 을 늘려도 앞의 자리는 그대로다."""
    r = np.random.default_rng(SEED)
    return [(round(float(r.uniform(0.28, 0.42)), 4), round(float(r.uniform(-0.12, 0.12)), 4)) for _ in range(n)]


def scene(name: str, i: int, xy: tuple[float, float]) -> dict:
    """그 자리의 가상환경. 같은 자리는 언제나 같은 장면이다 — 자리마다 씨앗이 따로라 개수를 늘려도 앞의 것이 안 바뀐다."""
    from piper_sim import scene_spec

    spec = scene_spec.default()
    cube = next(o for o in spec["objects"] if o["id"] == "cube")
    x, y = xy
    rng = np.random.default_rng([SEED, i])
    yaw = float(rng.uniform(20, 70)) if name != "plain" else 0.0
    if name == "hard":
        y = round(-0.03 + (y + 0.12) * 0.6, 4)               # 칸막이의 이쪽만 — y -0.03~0.114
        near, other = [], ("block", "post")
        while len(near) < len(other):                        # 큐브 옆 85~115mm, 서로도 칸막이도 안 닿게
            a, d = rng.uniform(0, 2 * math.pi), rng.uniform(0.085, 0.115)
            p = (x + d * math.cos(a), y + d * math.sin(a))
            if 0.22 < p[0] < 0.50 and p[1] > -0.07 and all(math.dist(p, q) > 0.08 for q in near):
                near.append(p)
        thing = {"movable": True, "shape": "box", "mass": 0.1}
        spec["objects"] += [
            thing | {"id": "block", "label": "노란 블럭", "size": [0.02, 0.02, 0.02], "pos": [*near[0], 0.02],
                     "euler_deg": [0, 0, float(rng.uniform(0, 90))], "rgba": [0.9, 0.75, 0.15, 1]},
            thing | {"id": "post", "label": "초록 기둥", "shape": "cylinder", "size": [0.015, TALL / 2], "pos": [*near[1], TALL / 2],
                     "rgba": [0.2, 0.6, 0.3, 1]},
            thing | {"id": "wall", "label": "칸막이", "size": [0.09, 0.01, TALL / 2], "pos": [0.35, -0.125, TALL / 2],
                     "rgba": [0.55, 0.55, 0.6, 1], "mass": 0.3}]
    cube |= {"pos": [x, y, 0.02], "euler_deg": [0, 0, round(yaw, 1)]}
    return scene_spec.validate(spec | {"id": f"eval-{name}-{i:02d}", "name": SCENES[name]})


# ── 모델이 붙는 MCP 서버 ─────────────────────────────────────────────────────

def serve(cond: str, dump: str, task: str = TASK) -> None:
    """`claude` 가 띄우는 MCP 서버 — piper-mcp --motion 그대로에 조건의 차이만 얹는다."""
    import asyncio
    import logging

    from piper_plugin import mcp as M
    from piper_plugin.api import Api

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    core = M.PiperMcp(Api(os.environ["PIPER_API_BASE"], os.environ["PIPER_API_TOKEN"]))
    server = M.build_server(core, motion=True)
    _, ToolError, _, Ann = M._sdk()

    def run(fn, *a):
        try:
            return fn(*a)
        except (M.GatewayError, ValueError) as e:
            raise ToolError(str(e)) from e

    if cond == "single":
        drop = ("path: ", "범위 밖 목표는", "예: {\"path\"")
        lines = [ln for ln in M.MOVE_DESCRIPTION.split("\n") if not ln.startswith(drop[0]) and not ln.startswith(drop[2])]
        text = "\n".join(lines).replace("더 먼 곳은 path 로 나눈다.", "더 먼 곳은 여러 번에 나눠 부른다.")
        assert "path" not in text, text
        server.remove_tool("piper_move")

        @server.tool(name="piper_move", description=text, structured_output=False,
                     annotations=M._ann(Ann, readOnlyHint=False, destructiveHint=False, openWorldHint=False))
        def piper_move(x: float | None = None, y: float | None = None, z: float | None = None,
                       roll: float | None = None, pitch: float | None = None, yaw: float | None = None,
                       orient: str | None = None, gripper: float | None = None,
                       dx: float | None = None, dy: float | None = None, dz: float | None = None,
                       droll: float | None = None, dpitch: float | None = None, dyaw: float | None = None,
                       look: bool = True) -> list:
            body = {k: v for k, v in locals().items() if v is not None and k in M_KEYS}
            return M._with_images(run(core.move, {**body, "look": look}))

    if cond not in LOCATES:
        server.remove_tool("piper_locate")

    tools = asyncio.run(server.list_tools())
    read = {"instructions": M.INSTRUCTIONS + M.MOTION_INSTRUCTIONS, "task": task,
            "tools": {t.name: t.model_dump(mode="json") for t in tools}}
    raw = json.dumps(read, ensure_ascii=False, sort_keys=True)
    Path(dump).write_text(json.dumps({"sha": hashlib.sha256(raw.encode()).hexdigest()[:12], **read}, ensure_ascii=False))
    try:
        server.run("stdio")
    finally:
        core.close()


M_KEYS = ("x", "y", "z", "roll", "pitch", "yaw", "orient", "gripper", "dx", "dy", "dz", "droll", "dpitch", "dyaw")


# ── 일꾼 하나의 시뮬 ─────────────────────────────────────────────────────────

class Stack:
    """simd·estopd·게이트웨이 한 벌. **환경변수를 바꾸므로 프로세스마다 하나다.**"""

    def __init__(self, out: Path, k: int, db0: int = 8, port0: int = 8031) -> None:
        self.dir, self.port, self.db = out / f"stack{k}", port0 + k, db0 + k
        for d in ("shm", "config/plugins", "log"):
            (self.dir / d).mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_hex(16)
        self.base = f"http://127.0.0.1:{self.port}"
        os.environ.update(
            PIPER_SHM_DIR=str(self.dir / "shm"), PIPER_BUS_PREFIX=f"goaleval{k}",
            PIPER_REDIS_URL=f"redis://127.0.0.1:6379/{self.db}", PIPER_CONFIG_DIR=str(self.dir / "config"),
            PIPER_LOG_DIR=str(self.dir / "log"), PIPER_ROBOT_CONFIG_PATH=str(self.dir / "config/piper_config.json"),
            PIPER_PLUGINS_DIR=str(self.dir / "config/plugins"), PIPER_API_TOKEN=self.token, PIPER_EXT_MOTION="sim",
            PIPER_PORT=str(self.port), PIPER_ROBOT_TRANSPORT="shm", PIPER_PROCESS_RUNNER="local", MUJOCO_GL="egl",
            OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
            PYTHONPATH=os.pathsep.join(str(REPO / d) for d in PARTS))
        self.procs: list[subprocess.Popen] = []
        atexit.register(self.down)               # 띄우다 죽거나 밖에서 끝내도 데몬을 남기지 않는다
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    def up(self) -> None:
        import redis

        r = redis.Redis(db=self.db)
        alien = [k for k in r.keys("*") if not k.decode().startswith("goaleval")]
        if alien:
            raise SystemExit(f"redis DB {self.db} 를 다른 누가 쓴다: {alien[:3]}")
        r.flushdb()
        for f in (self.dir / "shm").iterdir():
            f.unlink()
        for name, cmd, cwd in (
                ("simd", ["daemons/simd.py"], REPO), ("estopd", ["daemons/estopd.py"], REPO),
                ("gateway", ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)], REPO / "backend")):
            self.procs.append(subprocess.Popen([sys.executable, *cmd], cwd=cwd, stderr=subprocess.STDOUT,
                                               stdout=open(self.dir / f"{name}.log", "a")))
        for _ in range(80):
            try:
                self.http("GET", "/health")
                break
            except OSError:
                time.sleep(0.5)
        self.http("GET", "/api/robots/can")
        self.http("POST", "/api/robots/attach", {"iface": FOLLOWER})
        self.http("GET", "/api/cameras/scan")

    def down(self) -> None:
        for p in reversed(self.procs):
            p.terminate()
        for p in self.procs:
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
        self.procs = []

    def http(self, method: str, path: str, body: dict | None = None, timeout: float = 60.0) -> dict:
        req = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"content-type": "application/json"} | (
                                         {"authorization": f"Bearer {self.token}"} if path.startswith("/api/ext/") else {}))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def sim(self, method: str, *args):
        from piper_bus import Bus
        from piper_bus import contract as C

        return Bus().rpc_call(C.SIMD, method, list(args), timeout=10)

    def reset(self, spec: dict, cams) -> None:
        """팔은 접힌 자세, 물건은 장면의 자리, 카메라는 조건의 것만."""
        for c in ("top", "front", "wrist"):
            self.http("POST", f"/api/cameras/{'connect' if c in cams else 'disconnect'}", {"id": f"sim:{c}"})
        # ⚠ 스캔이 썸네일 한 장을 shm 에 남긴다. 연 적 없는 카메라는 [끊기] 로 안 치워지고 멈춘 화면이 `look` 에 섞여
        #   나온다 (예행에서 봤다). 여기는 이 일꾼만 쓰는 폴더라 파일을 바로 치운다
        for p in (self.dir / "shm").glob("piper.cam.*"):
            if p.name.removeprefix("piper.cam.sim_") not in cams:
                p.unlink()
        self.sim("load_scene", spec)
        self.sim("reset", False)
        time.sleep(1.5)
        seen = {p.name.removeprefix("piper.cam.sim_") for p in (self.dir / "shm").glob("piper.cam.*")}
        if seen != set(cams):
            raise RuntimeError(f"카메라가 조건과 다르다: {seen} ≠ {set(cams)}")
        self.start = self.things()
        for o in spec["objects"]:
            if math.dist(self.start[o["id"]], o["pos"]) > 0.003:
                raise RuntimeError(f"{o['id']} 가 제자리에 없다: {self.start[o['id']]} ≠ {o['pos']}")
        self.sim("contacts")                     # 여기서부터 닿은 것을 모은다

    def things(self) -> dict[str, list[float]]:
        return {o["id"]: o["pos"] for o in self.sim("objects")}

    def cube(self) -> list[float]:
        return self.things()["cube"]

    def score(self) -> dict:
        from piper_shm import arm

        time.sleep(1.0)
        a = self.cube()
        time.sleep(0.5)
        b = self.cube()
        r = arm.StateReader(FOLLOWER)
        grip = r.read()["values"]["gripper"]
        r.close()
        inside = max(abs(b[0] - BIN_XY[0]), abs(b[1] - BIN_XY[1])) < BIN_HALF and b[2] < 0.05
        still = max(abs(p - q) for p, q in zip(a, b, strict=True)) < 0.002
        now = self.things()
        moved = {k: round(math.dist(now[k], p) * 1000) for k, p in self.start.items()
                 if k != "cube" and math.dist(now[k], p) > MOVED}
        # 닿기만 하고 안 움직인 것은 실패가 아니다 — 얼마나 스쳤나로 따로 적는다
        others = set(self.start) - {"cube", "bin"}
        touched = sorted({o for pair in self.sim("contacts", False) if "world" not in pair for o in others & set(pair)})
        return {"ok": bool(inside and still and grip > OPEN_PCT and not moved), "in_bin": bool(inside), "moved_mm": moved,
                "touched": touched, "gripper_pct": round(grip, 1), "cube": [round(c, 4) for c in b]}


# ── 한 회차 ──────────────────────────────────────────────────────────────────

def run_dir(out: Path, name: str, cond: str, i: int) -> Path:
    return out / "runs" / f"{'' if name == 'plain' else name + '-'}{cond}-{i:02d}"


def one(st: Stack, out: Path, name: str, cond: str, i: int, xy) -> dict:
    d, task = run_dir(out, name, cond, i), TASK_HARD if name == "hard" else TASK
    d.mkdir(parents=True, exist_ok=True)
    spec = scene(name, i, xy)
    (d / "scene.json").write_text(json.dumps(spec, ensure_ascii=False))
    st.reset(spec, ("top", "wrist", "front") if cond == "front" else ("top", "wrist"))
    model = MODEL_B if cond in ("modelb", "locateb") else MODEL_A
    (d / "mcp.json").write_text(json.dumps({"mcpServers": {"piper": {
        "type": "stdio", "command": sys.executable, "args": [str(Path(__file__).resolve()), "serve", cond, str(d / "texts.json"), task],
        "env": {"PIPER_API_BASE": st.base, "PIPER_API_TOKEN": st.token, "PYTHONPATH": os.environ["PYTHONPATH"]}}}}))
    cmd = ["claude", "-p", task, "--model", model, "--mcp-config", "mcp.json", "--strict-mcp-config", "--setting-sources", "",
           "--allowedTools", "mcp__piper", "--tools", "", "--max-budget-usd", "3", "--no-session-persistence",
           "--output-format", "stream-json", "--verbose"]
    # 시뮬의 환경변수와 이 세션의 것을 넘기지 않는다 — 모델 쪽은 사람이 새로 연 CLI 와 같아야 한다
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PIPER_", "CLAUDE")) and k != "PYTHONPATH"}
    before, t0, late = set((st.dir / "log").glob("motion_sessions/*.jsonl")), time.time(), False
    with open(d / "run.jsonl", "w") as f, open(d / "run.err", "w") as e:
        p = subprocess.Popen(cmd, cwd=d, stdout=f, stderr=e, stdin=subprocess.DEVNULL, env=env)
        try:
            p.wait(RUN_S)
        except subprocess.TimeoutExpired:
            late = True
            p.terminate()
            p.wait(20)
    wall = time.time() - t0
    rec = {"scene": name, "cond": cond, "i": i, "spot": xy, "model": model, "wall_s": round(wall, 1), "timeout": late, **st.score()}
    rec |= read_stream(d / "run.jsonl")
    new = sorted(set((st.dir / "log").glob("motion_sessions/*.jsonl")) - before)
    rec |= read_journal(new)
    (d / "journal.jsonl").write_text("".join(p.read_text() for p in new))
    rec["texts"] = json.loads((d / "texts.json").read_text())["sha"] if (d / "texts.json").exists() else None
    # 모델을 못 부른 회차(한도·통신)는 실패가 아니다 — 안 센다. 예산·시간을 다 쓴 것은 센다
    rec["valid"] = late or (rec["end"] is not None and not rec["api_error"])
    (d / "result.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    return rec


def read_stream(p: Path) -> dict:
    tools, end, limits, say, cli = Counter(), None, {}, "", None
    for ln in p.open():
        try:
            m = json.loads(ln)
        except ValueError:
            continue
        if m.get("type") == "assistant":
            for c in m["message"]["content"]:
                if c["type"] == "tool_use":
                    tools[c["name"].replace("mcp__piper__", "")] += 1
        elif m.get("subtype") == "init":
            cli = m.get("claude_code_version")
        elif m.get("type") == "rate_limit_event":
            limits = {k: w.get("utilization") for k, w in (m["rate_limit_info"].get("unifiedWindows") or {}).items()}
        elif m.get("type") == "result":
            end = m
    if end:
        say = str(end.get("result") or "")[:400]
    return {"cli": cli, "calls": sum(tools.values()), "tools": dict(tools), "end": end and end.get("subtype"), "say": say,
            "api_error": bool(end and end.get("is_error") and end.get("subtype") == "success"), "limits": limits,
            "agent_s": end and round(end["duration_ms"] / 1000, 1), "cost": end and round(end["total_cost_usd"], 4),
            "turns": end and end.get("num_turns")}


def read_journal(files: list[Path]) -> dict:
    """동작·거절·허공 쥐기. 자세마다 절대인지 상대인지, 몇 개씩 냈는지도 센다."""
    c, rej, sizes, kind = Counter(), Counter(), Counter(), Counter()
    for p in files:
        for ln in p.read_text().splitlines():
            r = json.loads(ln)
            if r.get("kind") == "stop":
                s = r.get("summary") or {}
                c["moves"] += s.get("moves", 0)
                c["empty"] += s.get("empty_grasps", 0)
                c["stops"] += s.get("stops", 0)
            if r.get("kind") != "call" or r.get("call") != "move":
                continue
            path = r["args"].get("path") or []
            sizes[len(path)] += 1
            bad = r["code"] != "ok"
            if bad:
                rej[r["code"]] += 1
            for n, s in enumerate(path, 1):
                rel, ab = any(k.startswith("d") for k in s), any(k in s for k in ("x", "y", "z", "roll", "pitch", "yaw"))
                if rel or ab:
                    kind["rel" if rel else "abs"] += 1
                    if bad and n == r.get("at"):
                        kind["rel_no" if rel else "abs_no"] += 1
    return {"sessions": len(files), "moves": c["moves"], "empty": c["empty"], "stops": c["stops"],
            "rejected": dict(rej), "path_sizes": {str(k): v for k, v in sorted(sizes.items())}, "kinds": dict(kind)}


# ── 돌리기 ───────────────────────────────────────────────────────────────────

def worker(k: int, out: Path, jobs, halt) -> None:
    st, fails = Stack(out, k), 0
    st.up()
    try:
        while not halt.is_set():
            try:
                name, cond, i, xy = jobs.get_nowait()
            except queue.Empty:
                return
            try:
                r = one(st, out, name, cond, i, xy)
            except Exception as exc:
                print(f"[{k}] {cond}-{i:02d} 준비 실패, 시뮬을 다시 띄운다: {exc}", flush=True)
                st.down()
                st.up()
                fails += 1
                if fails < 5:
                    jobs.put((name, cond, i, xy))
                continue
            if not r["valid"]:
                print(f"[{k}] {cond}-{i:02d} 모델을 못 불렀다 — 멈춘다: {r['say'][:120]}", flush=True)
                halt.set()
                return
            print(f"[{k}] {name} {cond}-{i:02d} {'성공' if r['ok'] else '실패'} {r['wall_s']:.0f}초 동작 {r['moves']} 호출 {r['calls']} "
                  f"${r['cost']} 거절 {r['rejected']} 허공 {r['empty']} 밀림 {r['moved_mm']} 스침 {r['touched']} 한도 {r['limits']}", flush=True)
            over = {w: u for w, u in r["limits"].items() if u is not None and u >= STOP_AT.get(w, 0.9)}
            if over:
                print(f"[{k}] 사용 한도에 가까워 멈춘다: {over}", flush=True)
                halt.set()
    finally:
        st.down()


def run(out: Path, n: int, j: int, conds: list[str], names: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    ctx = mp.get_context("spawn")
    jobs, halt, left = ctx.Queue(), ctx.Event(), 0
    for i, xy in enumerate(spots(n)):
        both = [(s, c) for s in names for c in conds]
        for s, c in both[i % len(both):] + both[:i % len(both)]:           # 앞뒤 차례도 돌아가게
            p = run_dir(out, s, c, i) / "result.json"
            if not (p.exists() and json.loads(p.read_text())["valid"]):
                jobs.put((s, c, i, xy))
                left += 1
    print(f"{left}회 남음, 일꾼 {j}", flush=True)
    time.sleep(0.5)
    ws = [ctx.Process(target=worker, args=(k, out, jobs, halt)) for k in range(min(j, left))]
    for w in ws:
        w.start()
    for w in ws:
        w.join()
    jobs.cancel_join_thread()


def script(out: Path, n: int, k: int, of: int) -> None:
    """기준선 — 스크립트 시연이 같은 스무 자리에서. 정답 좌표를 아는 쪽이다."""
    st, rows = Stack(out, k), []
    st.up()
    try:
        for i, xy in list(enumerate(spots(n)))[k % of::of]:
            st.reset(scene("plain", i, xy), ("top", "wrist"))
            t0 = time.time()
            st.http("POST", "/api/sim/demo/start", {"episodes": 1, "relay": True, "randomize": False})
            while st.http("GET", "/api/sim/demo/status")["running"]:
                st.http("POST", "/api/estop/heartbeat", {})
                time.sleep(0.3)
            r = {"i": i, "spot": xy, "wall_s": round(time.time() - t0, 1), **st.score()}
            r["ok"] = r["in_bin"]                             # 시연은 끝나면 집게를 닫고 접는다
            rows.append(r)
            print(r, flush=True)
    finally:
        st.down()
    (out / f"script{k}.json").write_text(json.dumps(rows, ensure_ascii=False))


def beating(st: Stack, stop: threading.Event) -> None:
    while not stop.wait(0.4):
        st.http("POST", "/api/ext/v1/heartbeat", {})


def oracle(out: Path, name: str, n: int, k: int, of: int) -> None:
    """정답 좌표를 아는 쪽이 **모델과 같은 도구로** 푼다. 여기서 안 풀리는 자리는 장면이 잘못된 것이다."""
    st, rows = Stack(out, k), []
    st.up()
    try:
        for i, xy in list(enumerate(spots(n)))[k % of::of]:
            spec = scene(name, i, xy)
            st.reset(spec, ("top", "wrist"))
            cube = next(o for o in spec["objects"] if o["id"] == "cube")
            t0, stop = time.time(), threading.Event()
            st.http("POST", "/api/ext/v1/motion/start", {"follower": FOLLOWER})
            threading.Thread(target=beating, args=(st, stop), daemon=True).start()
            why = solve(st, [c * 1000 for c in cube["pos"][:2]], cube["euler_deg"][2])
            shot = st.http("GET", "/api/ext/v1/motion/look")["images"][0]
            (out / f"{name}-oracle-{i:02d}.jpg").write_bytes(base64.b64decode(shot["jpeg_b64"]))
            stop.set()
            st.http("POST", "/api/ext/v1/motion/stop")
            rows.append({"i": i, "wall_s": round(time.time() - t0, 1), "why": why, **st.score()})
            print(rows[-1], flush=True)
    finally:
        st.down()
    (out / f"oracle-{name}{k}.json").write_text(json.dumps(rows, ensure_ascii=False))


def solve(st: Stack, at: list[float], yaw: float) -> str:
    """집고, 칸막이 위로 들어, 통에 놓는다. 큐브의 면은 둘이라 집게를 돌리는 쪽도 둘이다 — 앞의 것이 안 되면 다른 쪽."""
    x, y = at
    m = move(st, [{"x": 210, "y": 0, "z": 150, "orient": "down", "gripper": 100}])
    if not m["ok"]:
        return m["reason"]

    def high(to, frm) -> list[dict]:
        a, b = np.array(frm, float), np.array((*to, CARRY), float)
        n = math.ceil(np.linalg.norm(b - a) / 95)
        return [dict(zip("xyz", (a + (b - a) * s / n).tolist(), strict=True)) for s in range(1, n + 1)]

    m = move(st, high((x, y), (210, 0, 150)))
    if not m["ok"]:
        return m["reason"]
    turn = (yaw + 45) % 90 - 45                          # 가까운 면
    for a in (turn, turn - math.copysign(90, turn)):
        steps = max(1, math.ceil(abs(a) / 29))
        m = move(st, [{"dyaw": a / steps}] * steps)
        if m["ok"]:
            m = move(st, [{"z": 80}, {"z": 28, "gripper": 0}, {"z": 80}, {"z": CARRY}])
        if m["ok"] or m["done"]:
            break
        move(st, [{"orient": "down"}])
    if not m["ok"]:
        return m["reason"]
    if not m["gripper"]["holding"]:
        return "못 쥐었다"
    for path in ([{"dyaw": -a / steps}] * steps, high([c * 1000 for c in BIN_XY], (x, y, CARRY)), [{"z": 80}, {"z": 55, "gripper": 100}, {"z": 90}]):
        m = move(st, path)
        if not m["ok"]:
            return m["reason"]
    return ""


# ── 좌표 재기의 오차 ─────────────────────────────────────────────────────────

def red(img) -> tuple[float, float, int]:
    """큐브의 화소 중심 — 장면에 빨간 것은 큐브뿐이다."""
    b, g, r = (img[..., c].astype(int) for c in range(3))
    v, u = np.nonzero((r > 120) & (r - np.maximum(b, g) > 60))
    return (float(u.mean()) + .5, float(v.mean()) + .5, len(u)) if len(u) else (0.0, 0.0, 0)


def move(st: Stack, poses: list[dict]) -> dict:
    return st.http("POST", "/api/ext/v1/motion/move", {"path": poses, "look": False})


def locate(out: Path, n: int, k: int, of: int) -> None:
    import cv2

    st, rows, rng = Stack(out, k), [], np.random.default_rng(SEED + k)
    st.up()
    stop = threading.Event()

    def ask(**q) -> dict | None:
        """제품에 묻는다 — 모델이 받는 것과 같은 답이다."""
        p = st.http("GET", "/api/ext/v1/motion/locate?" + urllib.parse.urlencode(q))
        return p if p["ok"] else None
    try:
        for i, xy in list(enumerate(spots(n)))[k % of::of]:
            st.reset(scene("plain", i, xy), ("top", "front", "wrist"))
            st.http("POST", "/api/ext/v1/motion/start", {"follower": FOLLOWER})
            stop.clear()
            threading.Thread(target=beating, args=(st, stop), daemon=True).start()
            at = np.array([210.0, 0.0, 150.0])
            m = move(st, [{"x": 210, "y": 0, "z": 150, "orient": "down", "gripper": 100}])
            for z in (150, 110):
                to = np.array([*np.clip(np.array(xy) * 1000 + rng.uniform(-40, 40, 2), (220, -140), (430, 140)), z])
                k = math.ceil(np.linalg.norm(to - at) / 90)
                m = move(st, [dict(zip("xyz", (at + (to - at) * s / k).tolist(), strict=True)) for s in range(1, k + 1)]) if m["ok"] else m
                if not m["ok"]:
                    print(i, z, m["code"], m["reason"])
                    break
                at = to
                got = st.http("GET", "/api/ext/v1/motion/look")
                c, px = np.array(st.cube()) * 1000, {}
                for s in got["images"]:
                    img = cv2.imdecode(np.frombuffer(base64.b64decode(s["jpeg_b64"]), np.uint8), 1)
                    px[s["camera"]] = (*red(img), s["width"], s["height"])
                for cam, (u, v, k, w, h) in px.items():
                    if k < 200:
                        continue
                    for zz in (0, 40):
                        p = ask(cam=cam, u=u, v=v, z=zz)
                        if p:
                            rows.append((f"{cam} plane z={zz}", math.hypot(p["x"] - c[0], p["y"] - c[1]), None))
                    p = ask(cam=cam, u=u, v=v)
                    if p:
                        rows.append((f"{cam} depth", math.hypot(p["x"] - c[0], p["y"] - c[1]), p["z"] - 40))
                    eps = rng.normal(0, 5, 2)
                    p = ask(cam=cam, u=min(max(u + eps[0], 0), w), v=min(max(v + eps[1], 0), h), z=40)
                    if p:
                        rows.append((f"{cam} plane z=40, 화소 ±5", math.hypot(p["x"] - c[0], p["y"] - c[1]), None))
                for a, b in (("sim_top", "sim_wrist"), ("sim_top", "sim_front"), ("sim_front", "sim_wrist")):
                    if min(px.get(a, (0, 0, 0))[2], px.get(b, (0, 0, 0))[2]) < 200:
                        continue
                    for tag, s in (("", 0.0), (", 화소 ±5", 5.0)):
                        (u, v), (u2, v2) = (np.clip(np.array(px[x][:2]) + rng.normal(0, 1, 2) * s, 0, px[x][3:]) for x in (a, b))
                        p = ask(cam=a, u=u, v=v, cam2=b, u2=u2, v2=v2)
                        if p:
                            rows.append((f"{a}+{b} two_view{tag}", math.hypot(p["x"] - c[0], p["y"] - c[1]), p["z"] - 40))
            stop.set()
            st.http("POST", "/api/ext/v1/motion/stop")
    finally:
        stop.set()
        st.down()
    (out / f"locate{k}.json").write_text(json.dumps(rows))


def errors(out: Path) -> None:
    rows = [r for p in out.glob("locate*.json") for r in json.loads(p.read_text())]
    names = sorted({r[0] for r in rows})
    print(f"{'재는 법':42s} {'n':>3s} {'중앙 mm':>8s} {'90% mm':>8s} {'높이-윗면 중앙':>8s}")
    for k in names:
        e = np.array([r[1] for r in rows if r[0] == k])
        zs = [r[2] for r in rows if r[0] == k and r[2] is not None]
        print(f"{k:42s} {len(e):3d} {np.median(e):8.1f} {np.percentile(e, 90):8.1f} {np.median(zs) if zs else float('nan'):8.1f}")


# ── 표 ───────────────────────────────────────────────────────────────────────

def wilson(k: int, n: int) -> tuple[float, float]:
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)


def report(out: Path) -> None:
    errors(out)
    base = [r for p in out.glob("script*.json") for r in json.loads(p.read_text())]
    if base:
        print(f"\n스크립트 시연 {sum(r['ok'] for r in base)}/{len(base)}, {np.median([r['wall_s'] for r in base]):.1f}초\n")
    every = [json.loads(p.read_text()) for p in sorted((out / "runs").glob("*/result.json"))]
    for name, title in SCENES.items():
        rs = [r for r in every if r["valid"] and r.get("scene", "plain") == name]
        if rs:
            print(f"\n## {title}\n")
            table(rs)


def table(rs: list[dict]) -> None:
    ok = {(r["cond"], r["i"]): r["ok"] for r in rs}

    def med(rows, f):
        v = [f(r) for r in rows if f(r) is not None]
        return float(np.median(v)) if v else float("nan")
    print("| 조건 | 성공 | 95% 구간 | 시간(초) | 호출 | 동작 | 비용($) | 거절/회 | 허공/회 | 기준만 성공 : 이쪽만 성공 |\n|---|---|---|---|---|---|---|---|---|---|")
    for c, name in CONDS.items():
        g = [r for r in rs if r["cond"] == c]
        if not g:
            continue
        k, (lo, hi) = sum(r["ok"] for r in g), wilson(sum(r["ok"] for r in g), len(g))
        both = [i for i in range(200) if ("base", i) in ok and (c, i) in ok]
        pair = f"{sum(ok['base', i] and not ok[c, i] for i in both)} : {sum(ok[c, i] and not ok['base', i] for i in both)}"
        print(f"| {name} | {k}/{len(g)} | {lo:.0%}~{hi:.0%} | {med(g, lambda r: r['wall_s']):.0f} | {med(g, lambda r: r['calls']):.0f} | "
              f"{med(g, lambda r: r['moves']):.0f} | {np.mean([r['cost'] or 0 for r in g]):.2f} | "
              f"{np.mean([sum(r['rejected'].values()) for r in g]):.1f} | {np.mean([r['empty'] for r in g]):.2f} | {'—' if c == 'base' else pair} |")
    for c in CONDS:
        g = [r for r in rs if r["cond"] == c]
        tot = {k: sum((Counter(r[k]) for r in g), Counter()) for k in ("rejected", "path_sizes", "kinds", "tools", )}
        if g:
            print(f"\n{CONDS[c]}: 글 {sorted({r['texts'] for r in g})} 끝 {dict(Counter(r['end'] for r in g))} 세션 {dict(Counter(r['sessions'] for r in g))}")
            for k, v in tot.items():
                print(f"  {k}: {dict(v)}")
            print("  실패:", [(r["i"], r["in_bin"], r["gripper_pct"], r["cube"], r.get("moved_mm")) for r in g if not r["ok"]])
            print("  스침:", dict(Counter(o for r in g for o in r.get("touched", []))))
    print(f"\n합계 {len(rs)}회 ${sum(r['cost'] or 0 for r in rs):.2f}")


def main() -> None:
    if sys.argv[1:2] == ["serve"]:
        return serve(*sys.argv[2:5])
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("what", choices=("locate", "run", "script", "oracle", "report"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("-n", type=int, default=20, help="조건마다 몇 회 (자리 수)")
    p.add_argument("-j", type=int, default=4, help="나란히 띄울 시뮬 수")
    p.add_argument("-k", type=int, default=0, help="locate·script: 일꾼 번호 — 여럿이면 자리를 나눠 갖는다")
    p.add_argument("--of", type=int, default=1, help="locate·script: 일꾼 수")
    p.add_argument("--conds", default="base,single,front,locate,modelb")
    p.add_argument("--scene", default="plain", help="쉼표로 여럿: " + ", ".join(SCENES))
    a = p.parse_args()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if a.what == "run":
        run(out, a.n, a.j, a.conds.split(","), a.scene.split(","))
    elif a.what == "report":
        report(out)
    elif a.what == "oracle":
        oracle(out, a.scene, a.n, a.k, a.of)
    else:
        {"script": script, "locate": locate}[a.what](out, a.n, a.k, a.of)


if __name__ == "__main__":
    main()
