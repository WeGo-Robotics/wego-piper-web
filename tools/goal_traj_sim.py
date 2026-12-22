"""길 모델과 관절 직선으로 **같은 집어 옮기기**를 돌려 견준다 (feature/ai-ik-solver.md §6 의 3단계 측정).

    python tools/goal_traj_sim.py [-n 100] [--model 길모델.npz]

판마다 블럭과 상자 셋(높이 60~140mm)을 무작위로 놓고, 파킹 → 블럭 위 → (곧게 내려가 쥐고 들기) → 통 위 → 놓기 → 파킹을
간다. `ArmModel.plan_to` 를 쓰는 세 이동에서 팔이나 든 블럭이 상자·통·테이블을 건드렸는지, 블럭이 통에 들어갔는지, 이동에
걸린 시간을 센다. 물리는 MuJoCo 를 화면·데몬 없이 직접 돌린다 — 게이트웨이도 시뮬 데몬도 필요 없다.

손목 방향은 **시연 사전에서** 고른다 — 그 자리에서 사람이 가장 많이 쓴, 아래를 보는 방향. 시뮬 시연(`sim_demo`)의 방향은
손으로 찾은 것이라 사람이 쓴 적이 없고, 그러면 길 모델이 아예 안 쓰인다.

⚠ 둘 다 장면을 모른다. 재는 것은 "사람처럼 가는 것이 덜 부딪히나" 이지 장애물 회피가 아니다.
"""

from __future__ import annotations

import argparse
import copy
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
_ROOT = Path(__file__).resolve().parents[1]
for _p in ("robot", "sim", "backend"):
    sys.path.insert(0, str(_ROOT / _p))

import numpy as np  # noqa: E402

BIN = (0.32, -0.20)
#: 옮기는 높이 (link6, m) — 든 블럭 밑이 테이블에서 6cm 쯤이다
LIFT = 0.175
WAYS = ("demo", "joint")


def wrist(m, x: float, y: float, z: float) -> np.ndarray:
    """(x, y) 위에서 사람이 가장 많이 쓴, 아래를 보는 회전. 손끝이 그 자리에 오는 것 중에서."""
    from piper_robot import ikprior

    from app.services import sim_demo as D

    T = ikprior.flange(m.prior.anchors, m.geom)
    tip = T[:, :3, 3] + D.FINGER_REACH * T[:, :3, 2]
    near = (np.linalg.norm(tip[:, :2] - (x, y), axis=1) < 0.05) & (np.abs(tip[:, 2] - z) < 0.06) & (T[:, 2, 2] < -0.96)
    if not near.any():
        raise LookupError("시연이 아래를 보고 간 적 없는 자리")
    R = T[np.flatnonzero(near)[m.prior.counts[near].argmax()], :3, :3]
    # 사람은 조금 기울여 쥔다 — 비교가 그 기울기에 걸리지 않게 곧게 세우고 돌림만 남긴다
    fwd = R[:, 0] * (1, 1, 0)
    X, Z = fwd / np.linalg.norm(fwd), np.array([0.0, 0.0, -1.0])
    return np.stack([X, np.cross(Z, X), Z], axis=1)


def scene(rng, cube, yaw_deg: float) -> dict:
    from piper_sim import scene_spec

    s = copy.deepcopy(scene_spec.default())
    s["objects"][0]["pos"][:2] = cube.tolist()
    s["objects"][0]["euler_deg"] = [0.0, 0.0, yaw_deg]
    s["objects"][1]["pos"][:2] = list(BIN)
    put = [cube, np.array(BIN)]
    while len(put) < 5:
        p = np.array([rng.uniform(0.24, 0.48), rng.uniform(-0.18, 0.22)])
        if min(np.linalg.norm(p - o) for o in put) < 0.10:
            continue
        put.append(p)
        h = rng.uniform(0.03, 0.07)
        s["objects"].append({"id": f"box{len(put)}", "label": "상자", "shape": "box", "size": [0.02, 0.02, h],
                             "pos": [*p.tolist(), h], "rgba": [0.6, 0.6, 0.6, 1.0], "mass": 0.2, "movable": True})
    return s


def pose_at(R, x, y, z) -> np.ndarray:
    T = np.eye(4)
    T[:3, :3], T[:3, 3] = R, (x, y, z)
    return T


def one(job) -> dict:
    import mujoco
    from piper_robot import goaltraj
    from piper_robot import kinematics as K
    from piper_robot.armmodel import ArmModel
    from piper_sim.world import World

    from app.services import sim_demo as D
    from app.services.relay import _norm_from_rad

    seed, way, file = job
    rng = np.random.default_rng(seed)
    m = ArmModel.load("piper").commandable()
    while True:                                         # 사람이 아래를 보고 간 적 있는 자리에서만
        try:
            cube = np.array([rng.uniform(0.24, 0.42), rng.uniform(-0.05, 0.15)])
            R, R_bin = wrist(m, *cube, 0.02), wrist(m, *BIN, 0.10)
        except LookupError:
            continue
        ends = [pose_at(R, *cube, z) for z in (D.GRASP_Z, LIFT)] + [pose_at(R_bin, *BIN, z) for z in (LIFT, D.DROP_Z)]
        if all(m.ik_far(T, m.home()).ok for T in ends):
            break
    w = World(scene(rng, cube, float(np.degrees(np.arctan2(R[1, 0], R[0, 0])))))
    paths = goaltraj.GoalTraj(dict(np.load(file))) if file else None
    q = K.norm_to_rad(np.array([[D.PARKING[j] for j in D.JOINTS]], float))[0]
    park = q.copy()
    w.reset(dict(D.PARKING))
    body = [mujoco.mj_id2name(w.model, mujoco.mjtObj.mjOBJ_BODY, b) for b in w.model.geom_bodyid]
    obstacle = {i for i, b in enumerate(body) if b.startswith("box") or b in ("bin", "world")}
    out = {"via": [], "hit": [], "sec": 0.0, "put": False, "note": []}
    grip = [0.0]
    ticks = int(round(1 / 30 / w.model.opt.timestep))

    def walk(path, to=None, mine=frozenset()) -> bool:
        """30Hz 로 걷는다. `mine` 의 것이 장애물에 닿았나."""
        hit, g0 = False, grip[0]
        to = g0 if to is None else to
        for i, x in enumerate(path):
            pose = _norm_from_rad(x)
            pose["gripper"] = g0 + (to - g0) * (i + 1) / len(path)
            for _ in range(ticks):
                w.jm.write_ctrl(w.data, pose)
                mujoco.mj_step(w.model, w.data)
            for c in w.data.contact[: w.data.ncon]:
                a, b = body[c.geom1], body[c.geom2]
                if (a in mine and c.geom2 in obstacle) or (b in mine and c.geom1 in obstacle):
                    hit = True
        grip[0] = to
        return hit

    arm = {b for b in body if b not in ("world", "cube", "bin", "piper_base") and not b.startswith("box")}

    def go(T, carry=False) -> bool:
        nonlocal q
        t = m.plan_to(T, q, shape=way, paths=paths)
        out["note"].append(t.note or t.reason)
        if not t.ok:
            return False
        out["via"].append(t.via)
        out["sec"] += t.seconds
        out["hit"].append(walk(t.q, mine=arm | ({"cube"} if carry else set())))
        q = t.q[-1]
        return True

    def down(T, sec) -> bool:
        nonlocal q
        a = m.fk(q)
        n, path, x = int(sec * 30), [], q
        for i in range(1, n + 1):
            P = T.copy()
            P[:3, 3] = a[:3, 3] + (T[:3, 3] - a[:3, 3]) * i / n
            s = m.settle(P, x)
            if not s.ok:
                return False
            x = s.q
            path.append(x)
        walk(path)
        q = x
        return True

    x, y = w.object_pos("cube")[:2]
    walk([q] * 15, D.GRIPPER_OPEN)
    if go(pose_at(R, x, y, LIFT)):
        x, y = w.object_pos("cube")[:2]                 # 가다가 밀었으면 지금 자리로 간다
        if down(pose_at(R, x, y, D.GRASP_Z), 1.0):
            walk([q] * 45, D.GRIPPER_CLOSED)
            if down(pose_at(R, x, y, LIFT), 1.0) and go(pose_at(R_bin, *BIN, LIFT), carry=True):
                down(pose_at(R_bin, *BIN, D.DROP_Z), 0.7)
                walk([q] * 20, D.GRIPPER_OPEN)
                down(pose_at(R_bin, *BIN, LIFT), 0.7)
                go(m.fk(park))
    c = w.object_pos("cube")
    out["put"] = bool(abs(c[0] - BIN[0]) < 0.05 and abs(c[1] - BIN[1]) < 0.05 and c[2] < 0.08)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("-n", type=int, default=100)
    ap.add_argument("--model", default="")
    ap.add_argument("--workers", type=int, default=max((os.cpu_count() or 2) // 2, 1))
    a = ap.parse_args()
    with ProcessPoolExecutor(a.workers) as ex:
        got = {way: list(ex.map(one, [(i, way, a.model) for i in range(a.n)])) for way in WAYS}
    print(f"{a.n}판, 이동은 판마다 셋 (블럭으로 · 든 채 통으로 · 파킹으로)")
    for way, r in got.items():
        hit = [sum(x["hit"][k] for x in r if len(x["hit"]) > k) for k in range(3)]
        via = [v for x in r for v in x["via"]]
        full = [x["sec"] for x in r if len(x["via"]) == 3]
        print(f"  {way:<5} 통에 넣음 {sum(x['put'] for x in r)} · 건드린 판 {sum(any(x['hit']) for x in r)}"
              f" (이동마다 {hit}) · 이동 시간 합 중앙 {np.median(full):.1f}초 · via=demo {100 * np.mean([v == 'demo' for v in via]):.0f}%")
        why = sorted({n.split("(")[0] for x in r for n in x["note"] if n})
        if way == "demo" and why:
            print("        물러선 까닭:", " / ".join(f"{k} {sum(n.startswith(k) for x in r for n in x['note'])}" for k in why))
    both = [(any(d["hit"]), any(j["hit"])) for d, j in zip(*got.values())]
    print(f"  한쪽만 건드린 판: demo 만 {sum(d and not j for d, j in both)} · joint 만 {sum(j and not d for d, j in both)}")


if __name__ == "__main__":
    main()
