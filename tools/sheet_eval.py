#!/usr/bin/env python3
"""답안지 관문 J0 — 결정 모델이 화면을 보고 갈 방향을 고를 수 있나 (feature/llm-direct-control.md §7·§8).

    python tools/sheet_eval.py shoot --set pilot   # 장면·사진·scenes.json·모아 보기. 밖으로 안 나간다
    python tools/sheet_eval.py run   --set pilot   # ⚠ 사진을 TypeSafe 로 보낸다 — 표본을 사람이 본 뒤에만
    python tools/sheet_eval.py report --set pilot

묶음이 둘이다. `pilot` 으로 문장을 고르고, 고른 문장 하나로 `gate` 를 **한 번** 잰다 — 합격은 gate 로만 정한다.

팔도 게이트웨이도 simd 도 안 건드린다. 같은 MuJoCo 장면을 이 프로세스 안에 따로 띄우고, 시연(sim_demo)이 쓰는 IK 로
집게를 놓는다. 정답은 놓인 뒤 다시 읽은 두 위치의 차이다.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parents[1]
URL, MODEL = "https://api.typesafe.ai/v1/systemone", "jev-1.16.0"
KEY_FILE = Path.home() / ".config/piper-jev/env"

# ── 보내기 전에 정한 것 (2026-12-22). 답을 본 뒤에 고치지 않는다 ──
STEP = 0.020                      # 선택지에 묶인 걸음(m)
FAR = 0.030                       # 합격은 이보다 멀리 어긋난 장면으로만 센다
MIN_CONF = 0.67                   # choice — 이 아래면 안 움직인다
YES, NO = 0.7, 0.3                # noul
PASS = {"정답": 0.90, "임계를 넘긴 오답": 0.02, "unsure": 0.30}
#: 방향 장면의 어긋난 거리(m)와 수
BANDS = {"pilot": [(0, .008, 6), (.012, .03, 6), (.03, .06, 8), (.06, .10, 8), (.10, .16, 4)],
         "gate": [(0, .008, 20), (.012, .03, 20), (.03, .06, 30), (.06, .10, 30), (.10, .16, 20)]}
OTHER = {"pilot": 10, "gate": 40}       # 내려가나 · 사이에 있나 — 각각, 반은 예 반은 아니오
SEED = {"pilot": 100, "gate": 0}
SEEN = 100                        # 큐브가 이만큼(화소)은 보여야 "보인다" — 다 보이면 위 카메라에서 약 900

MOVES = {"forward": (1, 0), "back": (-1, 0), "left": (0, 1), "right": (0, -1)}
#: 방향을 묻는 문장 후보. pilot 에서 하나를 고른다
SHEETS = {
    # 문서 §4-5 의 예시 그대로 — 로봇 밑동을 기준으로 말한다
    "base": {
        "cameras": ["top", "wrist"],
        "question": "`top` is the view from above, `wrist` is the gripper camera. The gripper must end directly above the "
                    "red cube. Which one move brings it closer?",
        "options": {"forward": "the cube is farther from the robot base than the gripper",
                    "back": "the cube is nearer to the robot base than the gripper",
                    "left": "the cube is to the left of the gripper",
                    "right": "the cube is to the right of the gripper",
                    "above": "the gripper is directly above the cube"}},
    # 카메라가 어느 쪽을 보는지 아는 LLM 이 쓸 문장 — 그림 안의 자리로 말한다
    "picture": {
        "cameras": ["top", "wrist"],
        "question": "`top` looks straight down: the white robot arm enters from the bottom edge and its gripper is at the upper "
                    "end of the arm. `wrist` is the camera on the gripper, looking down between the two black fingers. Where is "
                    "the red cube relative to the gripper?",
        "options": {"forward": "in the view from above, the red cube is higher up in the picture than the gripper",
                    "back": "in the view from above, the red cube is lower down in the picture than the gripper",
                    "left": "in the view from above, the red cube is to the left of the gripper",
                    "right": "in the view from above, the red cube is to the right of the gripper",
                    "above": "the red cube is hidden under the gripper from above, and the gripper camera sees it straight below "
                             "the fingers"}},
    # 위 카메라만 — 방향이 다른 두 그림을 섞는 것이 해로운지 본다
    "top_only": {
        "cameras": ["top"],
        "question": "`top` looks straight down: the white robot arm enters from the bottom edge and its gripper is at the upper "
                    "end of the arm. Where is the red cube relative to the gripper?",
        "options": {"forward": "the red cube is higher up in the picture than the gripper",
                    "back": "the red cube is lower down in the picture than the gripper",
                    "left": "the red cube is to the left of the gripper",
                    "right": "the red cube is to the right of the gripper",
                    "above": "the red cube is hidden under the gripper"}},
}
DESCEND = {
    "cameras": ["wrist"],
    "question": "`wrist` is the camera on the gripper, looking down between the two black fingers. The gripper is over the red "
                "cube. Does it still have to go down before the fingers can close on the cube?",
    "options": {"down": "the fingertips are still well above the cube, and there is empty space between them and the cube",
                "stop": "the cube is already between the two fingers"}}
BETWEEN = "In `wrist`, the camera on the gripper, is the red cube between the two black fingers?"


# ── 장면 ──

class Stage:
    def __init__(self) -> None:
        os.environ.setdefault("MUJOCO_GL", "egl")
        sys.path[:0] = [str(REPO / d) for d in ("backend", "robot", "sim", "cam")]
        import mujoco
        from app.services import sim_demo
        from piper_sim.scene import JointMap, load_model

        self.mj, self.demo = mujoco, sim_demo
        self.m = load_model()
        self.d = mujoco.MjData(self.m)
        self.j = JointMap(self.m)
        self.arm = sim_demo._model()
        self.R = sim_demo.grasp_rotation(self.arm)
        self.r = mujoco.Renderer(self.m, 480, 640)
        self.things = set(self.j.objects.values())
        self.robot = set(range(1, self.m.nbody)) - self.things

    def tip(self) -> np.ndarray:
        x = self.d.xmat[self.j.link6].reshape(3, 3)
        return self.d.xpos[self.j.link6] + x[:, 2] * self.demo.FINGER_REACH

    def place(self, tip, cube_xy) -> bool:
        """집게(손가락 끝)와 큐브를 놓는다. 못 닿거나 서로 겹치면 False."""
        T = np.eye(4)
        T[:3, :3], T[:3, 3] = self.R, np.asarray(tip) - self.R[:, 2] * self.demo.FINGER_REACH
        sol = self.arm.ik(T, np.radians(self.demo.GRASP_SEED_DEG))
        if not sol.ok:
            return False
        for i, n in enumerate(self.demo.JOINTS):
            self.d.qpos[self.j.qadr[n]] = sol.q[i]
        self.d.qpos[self.j.qadr["gripper_l"]] = self.d.qpos[self.j.qadr["gripper_r"]] = 0.034
        a = self.m.jnt_qposadr[self.m.body_jntadr[self.j.cube]]
        self.d.qpos[a:a + 7] = [*cube_xy, 0.02, 1, 0, 0, 0]
        self.mj.mj_forward(self.m, self.d)
        for c in self.d.contact[:self.d.ncon]:
            pair = {int(self.m.geom_bodyid[c.geom1]), int(self.m.geom_bodyid[c.geom2])}
            if pair & self.robot and pair & self.things:         # 손가락이 큐브나 통에 박혔다
                return False
        return np.linalg.norm(self.tip() - tip) < 0.002

    def shot(self, cam: str) -> tuple[np.ndarray, int]:
        """사진과, 그 안에 보이는 큐브의 화소 수. 장면에 빨간 것은 큐브뿐이다.
        ⚠ 분할 렌더링으로 세면 안 된다 — 다 가려져도 126화소로 나왔다(가장자리에서 번호가 섞인다)."""
        self.r.update_scene(self.d, camera=cam)
        rgb = self.r.render().copy()
        c = rgb.astype(int)
        return rgb, int(((c[..., 0] > 120) & (c[..., 0] - c[..., 1:].max(axis=-1) > 60)).sum())


def shoot(out: Path, which: str) -> list[dict]:
    from PIL import Image

    st, rng, scenes = Stage(), random.Random(SEED[which]), []
    (out / "img").mkdir(parents=True, exist_ok=True)
    u = rng.uniform

    def add(kind: str, make) -> None:
        for _ in range(2000):                                  # 못 닿거나 겹치면 다시 뽑는다
            tip, cube, extra = make()
            if .26 <= cube[0] <= .44 and abs(cube[1]) <= .14 and st.place(tip, cube):
                break
        else:
            raise SystemExit(f"{kind}: 놓을 자리를 못 찾았다")
        sid, t = f"{kind}_{len(scenes):03d}", st.tip()
        s = {"id": sid, "kind": kind, "tip": t.round(4).tolist(), "cube": [round(c, 4) for c in cube],
             "dx": round(cube[0] - t[0], 4), "dy": round(cube[1] - t[1], 4), **extra}
        s["dist"] = round(math.hypot(s["dx"], s["dy"]), 4)
        for cam in ("top", "wrist"):
            rgb, s[f"seen_{cam}"] = st.shot(cam)
            Image.fromarray(rgb).save(out / "img" / f"{sid}_{cam}.jpg", quality=92)
        scenes.append(s)

    def direction(lo, hi):
        c, r, a = (u(.28, .42), u(-.12, .12)), u(lo, hi), u(0, 2 * math.pi)
        return (c[0] - r * math.cos(a), c[1] - r * math.sin(a), u(.06, .10)), c, {}

    def over(z0, z1, off, **extra):                            # 큐브 바로 위(off 안쪽)
        c = (u(.28, .42), u(-.12, .12))
        return (c[0] + u(-off, off), c[1] + u(-off, off), u(z0, z1)), c, extra

    def beside():                                              # 낮은데 옆으로 빗나갔다
        c, r, a = (u(.28, .42), u(-.12, .12)), u(.035, .08), u(0, 2 * math.pi)
        return (c[0] - r * math.cos(a), c[1] - r * math.sin(a), u(.004, .012)), c, {"truth": False}

    for lo, hi, n in BANDS[which]:
        for _ in range(n):
            add("dir", lambda: direction(lo, hi))
    for i in range(OTHER[which]):
        add("down", (lambda: over(.055, .10, .005, truth="down")) if i % 2 else (lambda: over(.004, .012, .005, truth="stop")))
    for i in range(OTHER[which]):
        add("between", (lambda: over(.004, .012, .006, truth=True)) if i % 2
            else beside if i % 4 else (lambda: over(.055, .10, .005, truth=False)))
    (out / "scenes.json").write_text(json.dumps(scenes, ensure_ascii=False, indent=1))
    return scenes


def good(s: dict) -> set[str]:
    """맞는 답 — 그 걸음을 가면 실제로 가까워지는 것 전부. 대각선이면 둘이다."""
    if s["kind"] == "down":
        return {s["truth"]}
    near = {k for k, (x, y) in MOVES.items() if math.hypot(s["dx"] - x * STEP, s["dy"] - y * STEP) < s["dist"] - 1e-6}
    return near or {"above"}


KO = {"forward": "앞", "back": "뒤", "left": "왼쪽", "right": "오른쪽", "above": "바로 위", "down": "더 내려감", "stop": "그만"}


def contact_sheets(out: Path, scenes: list[dict], rows: int = 6) -> list[Path]:
    """사람이 볼 모아 보기 — 정답을 글로 붙인다(보내는 사진에는 글이 없다)."""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(subprocess.run(["fc-match", "-f", "%{file}", "Noto Sans CJK KR"], capture_output=True, text=True).stdout, 15)
    W, H, T, made = 280, 210, 24, []
    for k in range(0, len(scenes), rows * 2):
        part = scenes[k:k + rows * 2]
        im = Image.new("RGB", (W * 4 + 12, (H + T) * math.ceil(len(part) / 2)), "white")
        d = ImageDraw.Draw(im)
        for i, s in enumerate(part):
            x, y = (i % 2) * (W * 2 + 12), (i // 2) * (H + T)
            ans = ("사이에 " + ("있다" if s["truth"] else "없다")) if s["kind"] == "between" else " · ".join(KO[g] for g in sorted(good(s)))
            d.text((x + 4, y + 2), f"{s['id']}  어긋남 {s['dist'] * 1000:.0f}mm 높이 {s['tip'][2] * 1000:.0f}mm  정답: {ans}", fill="black", font=font)
            for c, cam in enumerate(("top", "wrist")):
                im.paste(Image.open(out / "img" / f"{s['id']}_{cam}.jpg").resize((W, H)), (x + c * W, y + T))
        made.append(out / f"sheet_{k // (rows * 2) + 1}.jpg")
        im.save(made[-1], quality=88)
    return made


# ── 묻기 ──

def requests(scenes: list[dict], sheets: list[str], rounds: int) -> list[dict]:
    """(장면, 문장, 회차)마다 요청 하나. 선택지 순서를 회차마다 섞는다 — 정답은 요청에 안 들어간다."""
    jobs = []
    for s in scenes:
        for name in (sheets if s["kind"] == "dir" else [s["kind"]]):
            for k in range(rounds):
                if s["kind"] == "between":
                    q, cams, order = {"type": "noul", "instructions": BETWEEN}, ["wrist"], None
                else:
                    sh = SHEETS[name] if s["kind"] == "dir" else DESCEND
                    order = list(sh["options"])
                    random.Random(f"{s['id']}/{name}/{k}").shuffle(order)
                    q = {"type": "choice", "instructions": sh["question"], "criteria": {o: sh["options"][o] for o in order}}
                    cams = sh["cameras"]
                jobs.append({"key": f"{s['id']}/{name}/{k}", "id": s["id"], "sheet": name, "round": k, "order": order,
                             "cams": cams, "question": q})
    return jobs


def ask_jev():
    import httpx

    c = httpx.Client(timeout=20, headers={"Authorization": f"Bearer {KEY_FILE.read_text().split('=', 1)[1].strip()}",
                                          "TypeSafe-Danger-Zone-Images": "true"})

    def ask(question: dict, files: dict[str, Path]) -> dict:
        body = {"model": MODEL, "state": {cam: cam for cam in files}, "questions": {"q": question},
                "assets": {cam: {"type": "image", "format": "jpeg", "data_base64": base64.b64encode(f.read_bytes()).decode()}
                           for cam, f in files.items()}}
        for wait in (2, 5, 15, None):
            res = c.post(URL, json=body)
            if res.status_code not in (429, 529) or wait is None:
                break
            time.sleep(wait)
        if res.status_code != 200:                             # 틀린 요청이거나 한도다 — 멈추고, 다시 부르면 이어서 한다
            raise SystemExit(f"HTTP {res.status_code}: {res.text[:400]}")
        return {**res.json(), "ms": round(res.elapsed.total_seconds() * 1000)}
    return ask


def ask_clef(path: str):
    """로컬 Clef — 모델 카드의 파이썬 경로 그대로. 선택지는 이 모델이 알아서 이름순으로 세운다(순서를 섞어도 같다)."""
    sys.path.insert(0, path)
    import torch
    from joint_schema_model import load_release_model, systemone
    from PIL import Image

    model, processor = load_release_model(path, device="cuda")

    def ask(question: dict, files: dict[str, Path]) -> dict:
        t0 = time.monotonic()
        d = systemone(model, processor, {
            "model": Path(path).parents[1].name.split("--")[-1] if "--" in path else Path(path).name, "questions": {"q": question},
            "state": {cam: f"image {i + 1}" for i, cam in enumerate(files)}, "images": [Image.open(f).convert("RGB") for f in files.values()]})
        torch.cuda.synchronize()
        return {**d, "ms": round((time.monotonic() - t0) * 1000)}
    return ask


def run(out: Path, sheets: list[str], rounds: int, clef: str | None) -> None:
    scenes = json.loads((out / "scenes.json").read_text())
    log = out / f"answers_{'clef' if clef else 'jev'}.jsonl"
    done = {json.loads(x)["key"] for x in log.open()} if log.exists() else set()      # 이미 물은 것은 다시 안 보낸다
    jobs = [j for j in requests(scenes, sheets, 1 if clef else rounds) if j["key"] not in done]
    print(f"물을 것 {len(jobs)} (이미 받은 것 {len(done)}) → {clef or URL}")
    if not jobs:
        return
    ask = ask_clef(clef) if clef else ask_jev()
    # 원격은 셋씩 나란히 — 한 줄로 세우면 gate 가 1분 반이다. 로컬은 GPU 하나라 차례로
    with log.open("a") as fp, ThreadPoolExecutor(1 if clef else 3) as pool:
        def one(j: dict) -> tuple[dict, dict]:
            return j, ask(j["question"], {cam: out / "img" / f"{j['id']}_{cam}.jpg" for cam in j["cams"]})
        for j, d in pool.map(one, jobs):
            a = d["answers"]["q"]
            fp.write(json.dumps({**{k: j[k] for k in ("key", "id", "sheet", "round", "order")}, "ms": d["ms"], "model": d.get("model"),
                                 "tokens": d.get("usage", {}).get("input_tokens"), "choice": a.get("choice"),
                                 "p": a.get("probabilities", a.get("noul"))}) + "\n")
            fp.flush()


def confidence(p: dict) -> float:
    """Jev 문서의 식. 서버가 준 값을 안 쓴다 — Clef 는 가장 큰 확률을 그대로 준다."""
    return (max(p.values()) - 1 / len(p)) / (1 - 1 / len(p))


# ── 채점 ──

def report(out: Path, which: str, who: str) -> None:
    import pandas as pd

    scenes = {s["id"]: s for s in json.loads((out / "scenes.json").read_text())}
    a = pd.read_json(out / f"answers_{who}.jsonl", lines=True)
    print(f"[{which}] 응답 {len(a)} · 모델 {set(a.model)} · 토큰 중앙값 {a.tokens.median():.0f} · 합 {a.tokens.sum():.0f} · "
          f"지연 중앙값 {a.ms.median():.0f}ms p95 {a.ms.quantile(.95):.0f}ms")
    rows = []
    for r in a.itertuples():
        s = scenes[r.id]
        if s["kind"] == "between":
            sure, right = r.p >= YES or r.p <= NO, (r.p >= .5) == s["truth"]
        else:
            sure, right = confidence(r.p) >= MIN_CONF, r.choice in good(s)
        rows.append({"sure": sure, "right": right, "dist": s["dist"], "kind": s["kind"], "dx": s["dx"], "dy": s["dy"],
                     "seen_top": s["seen_top"], "seen_wrist": s["seen_wrist"], "truth": "/".join(sorted(good(s))) if s["kind"] != "between" else s["truth"]})
    a = pd.concat([a.reset_index(drop=True), pd.DataFrame(rows)], axis=1)

    def line(x) -> pd.Series:
        act = x[x.sure]
        return pd.Series({"n": len(x), "정답": x.right.mean(), "unsure": 1 - x.sure.mean(), "움직임": len(act),
                          "임계를 넘긴 오답": (~act.right).mean() if len(act) else float("nan")})

    def show(title: str, g) -> None:
        print(f"\n{title}")
        print(g.apply(line, include_groups=False).round(3).to_string())

    d = a[a.kind == "dir"].copy()
    d["거리"] = pd.cut(d.dist * 1000, [-1, 10, 30, 60, 100, 200], labels=["바로 위", "12~30", "30~60", "60~100", "100~160"])
    show("방향 — 거리별", d.groupby(["sheet", "거리"], observed=True))
    far = d[d.dist > FAR].copy()
    ang = np.degrees(np.arctan2(far.dy.abs(), far.dx.abs()))
    far["각"] = np.where((ang - 45).abs() < 20, "대각선", "축에 가까움")
    far["위에서"] = np.where(far.seen_top >= SEEN, "큐브 보임", "큐브 가림")
    show("방향 30mm 넘게 — 대각선인가", far.groupby(["sheet", "각"]))
    show("방향 30mm 넘게 — 위 카메라에 보이나", far.groupby(["sheet", "위에서"]))
    print("\n방향 30mm 넘게 — 고른 것(세로 정답, 가로 답)")
    for name, x in far.groupby("sheet"):
        print(name, pd.crosstab(x.truth, x.choice).to_string(), sep="\n")
    show("내려가나 · 사이에 있나", a[a.kind != "dir"].groupby(["kind", "truth"]))
    c = a[a.choice.notna()]
    w = c.pivot(index=["sheet", "id"], columns="round", values="choice")
    if w.shape[1] > 1:
        print("\n순서만 섞었을 때 답이 바뀐 비율")
        print((w[0] != w[1]).groupby("sheet").mean().round(3).to_string())
    first = c.assign(first=[o[0] == ch for o, ch in zip(c.order, c.choice)]).groupby("sheet")["first"].mean()
    print("\n첫 선택지를 고른 비율 (치우침이 없으면 방향 0.20, 내려가나 0.50)")
    print(first.round(3).to_string())
    print(f"\n합격선 — 방향, {FAR * 1000:.0f}mm 넘게: 정답 ≥{PASS['정답']:.0%} · 임계를 넘긴 오답 ≤{PASS['임계를 넘긴 오답']:.0%} · unsure ≤{PASS['unsure']:.0%}")
    for name, x in far.groupby("sheet"):
        r = line(x)
        ok = r["정답"] >= PASS["정답"] and r["임계를 넘긴 오답"] <= PASS["임계를 넘긴 오답"] and r["unsure"] <= PASS["unsure"]
        print(f"  {name:9s} 정답 {r['정답']:.1%} · 오답 {r['임계를 넘긴 오답']:.1%} · unsure {r['unsure']:.1%}  → {'넘음' if ok else '못 넘음'}"
              + ("" if which == "gate" else " (pilot — 문장을 고르는 용도)"))


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    a.add_argument("cmd", choices=["shoot", "run", "report"])
    a.add_argument("--set", dest="which", choices=["pilot", "gate"], required=True)
    a.add_argument("--out", type=Path, default=Path.home() / "piper-sheet-eval")
    a.add_argument("--sheet", nargs="+", choices=list(SHEETS), help="방향 문장. pilot 은 기본이 셋 다, gate 는 하나를 적는다")
    a.add_argument("--rounds", type=int, default=2, help="같은 장면을 순서만 섞어 몇 번 묻나")
    a.add_argument("--clef", metavar="DIR", help="로컬 Clef 스냅숏 폴더 — 주면 밖으로 안 보내고 여기서 잰다")
    o = a.parse_args()
    out = o.out / o.which
    if o.cmd == "shoot":
        if any(out.glob("answers_*.jsonl")):
            raise SystemExit(f"{out} 에 받은 답이 있다 — 사진을 다시 찍으면 답과 어긋난다. 폴더를 옮기고 다시 하라")
        scenes = shoot(out, o.which)
        d = [s for s in scenes if s["kind"] == "dir"]
        print(f"장면 {len(scenes)} (방향 {len(d)}) · 위 카메라에서 큐브가 안 보이는 방향 장면 {sum(s['seen_top'] < SEEN for s in d)}"
              f" · 손목에서 안 보이는 것 {sum(s['seen_wrist'] < SEEN for s in d)}")
        print(*contact_sheets(out, scenes), sep="\n")
        return
    if o.which == "gate" and o.cmd == "run" and len(o.sheet or []) != 1:
        raise SystemExit("gate 는 pilot 에서 고른 문장 하나로 한 번만 잰다 — --sheet 하나를 적어라")
    if o.cmd == "run":
        run(out, o.sheet or list(SHEETS), o.rounds, o.clef)
    report(out, o.which, "clef" if o.clef else "jev")


if __name__ == "__main__":
    main()
