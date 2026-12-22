"""길 모델 시험 — 출발과 목표를 골라 길을 내 본다. 팔을 움직이지 않는다 (feature/ai-ik-solver.md §5-6 의 시험 창).

같은 출발 · 목표로 네 길을 낸다: 보는 모델 · 쓰는 중인 모델 · 관절 직선 · (한 에피소드 안의 두 시점이면) 시연이 실제로 간 길.
가상환경에서 실제로 걷는 것은 `goal_sim.py` 다.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
from piper_robot import goaltraj, ikprior
from piper_robot import kinematics as K
from piper_robot.armmodel import ArmModel
from piper_robot.trajectory import KNOWN, Trajectory

from app.services import goal_models as GM
from app.services.sim_demo import FINGER_REACH, JOINTS, PARKING

logger = logging.getLogger(__name__)

#: 그림에 그리는 마디 — 여섯째는 집게 끝이다 (link6 에서 90mm 앞)
STICK_LINKS = ("base_link", "link2", "link3", "link5", "link6")
#: 견줄 목표의 수. 확인 항목("같은 목표 10개")과 같은 수다
COMPARE = 10
#: 물러선 것을 이만큼 찾거나, 이동을 이만큼 보면 그만 찾는다
FALLBACKS, TRIED = 12, 600
#: 목록을 뽑는 데이터셋 수 — 전부 읽으면 오래 걸린다
CASE_SETS = 6
#: 시연 속 이동으로 치는 것 — 길 모델의 청크 길이 안, 지나온 길이 곧은 거리의 이 배 안 (`tools/build_goal_traj.py` 와 같다)
CHUNK, STRAIGHT, SLACK_M = 60, 1.3, 0.02
#: 이보다 낡은 관절값은 지금 자세가 아니다
FRESH_S = 1.0
#: 게이트웨이가 발행하는 가상 리더 — 팔이 아니다
_VIRTUAL = ("web_leader", "goal_", "pose_", "so101_")


# ── 모델 ──────────────────────────────────────────────────────────────────────


@lru_cache(maxsize=3)
def _load(folder: str, _stamp: int) -> tuple[ArmModel, goaltraj.GoalTraj]:
    m = ArmModel.load(GM.ARM)
    read = lambda what: dict(np.load(Path(folder) / f"{GM.ARM}_{what}.npz", allow_pickle=False))     # noqa: E731
    return m.commandable().with_prior(ikprior.IkPrior(read("ik_prior"), m.geom)), goaltraj.GoalTraj(read("goal_traj"))


def kit(rid: str) -> tuple[ArmModel, goaltraj.GoalTraj]:
    """그 기록의 사전을 단 팔과 길 모델. 쓰는 중인 것을 안 바꾼다."""
    folder = ikprior.DATA_DIR if rid == GM.DEFAULT else GM._dir(rid)
    why = GM.unusable(folder)
    if why:
        raise PermissionError(f"쓸 수 없는 모델입니다: {why}")
    return _load(str(folder), (folder / f"{GM.ARM}_goal_traj.npz").stat().st_mtime_ns)


def using_id() -> str:
    """실제로 쓰는 것. 고른 것이 낡았으면 기본이다."""
    cur = GM.current_id()
    return GM.DEFAULT if cur != GM.DEFAULT and GM.unusable(GM.root() / cur) else cur


# ── 시연 프레임 ───────────────────────────────────────────────────────────────


@lru_cache(maxsize=CASE_SETS + 2)
def _frames(path: str, _stamp: int) -> dict[str, dict[int, np.ndarray]]:
    """`{팔: {에피소드: 관절각 (N,6) 라디안}}`. 팔 하나면 이름이 빈 문자열이다."""
    import pyarrow.parquet as pq

    info = json.loads((Path(path) / "meta" / "info.json").read_text())
    feat = (info.get("features") or {}).get("observation.state") or {}
    if "piper" not in str(info.get("robot_type", "")) or (feat.get("shape") or [0])[0] < 7:
        raise ValueError("PIPER 팔의 데이터셋이 아닙니다")
    two = str((feat.get("names") or [""])[0]).startswith("left_")
    st, ep = [], []
    for f in sorted(Path(path).glob("data/*/*.parquet")):
        t = pq.read_table(f, columns=["observation.state", "episode_index"])
        st.append(np.stack(t["observation.state"].to_numpy(zero_copy_only=False)).astype(float))
        ep.append(t["episode_index"].to_numpy())
    if not st:
        raise ValueError("데이터셋에 프레임이 없습니다")
    st, ep = np.concatenate(st), np.concatenate(ep)
    return {side: {int(e): K.norm_to_rad(st[ep == e][:, off:off + 6]) for e in np.unique(ep)}
            for side, off in ((("left", 0), ("right", 7)) if two else (("", 0),))}


def frames(dataset: str) -> dict[str, dict[int, np.ndarray]]:
    from app.services.dataset_scanner import find_dataset_path

    path = find_dataset_path(dataset)
    if path is None:
        raise LookupError(f"데이터셋이 없습니다: {dataset}")
    files = [f.stat().st_mtime_ns for f in path.glob("data/*/*.parquet")]
    return _frames(str(path), max(files, default=0))


def episodes(dataset: str) -> dict:
    """프레임 고르기에 쓰는 것 — 팔 이름과 에피소드마다의 길이."""
    got = frames(dataset)
    return {"sides": list(got), "episodes": [{"episode": e, "frames": len(q)} for e, q in next(iter(got.values())).items()]}


def frame_q(ref: dict) -> np.ndarray:
    """시연 프레임 하나의 관절각."""
    got = frames(ref["dataset"])
    side = ref.get("side") or next(iter(got))
    q = got.get(side, {}).get(ref["episode"])
    if q is None:
        raise LookupError("그런 에피소드가 없습니다")
    if not 0 <= ref["frame"] < len(q):
        raise ValueError(f"프레임은 0 ~ {len(q) - 1} 입니다")
    return q[ref["frame"]]


# ── 출발과 목표 ───────────────────────────────────────────────────────────────


def park_q() -> np.ndarray:
    return K.norm_to_rad(np.array([[PARKING[j] for j in JOINTS]], float))[0]


def arm_q(name: str) -> np.ndarray:
    """팔이 지금 있는 자세. **읽기만 한다** — 실물 팔도 된다."""
    from piper_shm import arm as shm_arm

    try:
        r = shm_arm.StateReader(name)
    except Exception as e:
        raise LookupError(f"{name} 의 상태를 읽을 수 없습니다 — 연결돼 있나요?") from e
    try:
        rec = r.read()
    finally:
        r.close()
    if rec is None or time.time() - rec.get("can_wall_ns", 0) / 1e9 > FRESH_S:
        raise PermissionError(f"{name} 의 관절값이 멈춰 있습니다")
    return K.norm_to_rad(np.array([[rec["values"][j] for j in JOINTS]], float))[0]


def arms() -> list[dict]:
    """지금 자세를 읽을 수 있는 팔."""
    from piper_shm import arm as shm_arm

    out = []
    for name in sorted(n.removesuffix(".state") for n in shm_arm.list_segments() if n.endswith(".state")):
        if name.startswith(_VIRTUAL):
            continue
        try:
            arm_q(name)
        except (LookupError, PermissionError):
            continue
        out.append({"name": name, "sim": name.startswith("sim_")})
    return out


def start_q(start: dict) -> np.ndarray:
    if start["kind"] == "arm":
        return arm_q(start["arm"])
    if start["kind"] == "frame":
        return frame_q(start["frame"])
    return park_q()


def target_T(target: dict, m: ArmModel) -> np.ndarray:
    """목표 말단(link6) 자세. 좌표는 mm · 도, 팔 기준이다."""
    if target["kind"] == "frame":
        return m.fk(frame_q(target["frame"]))
    p = target["pose"]
    if not all(math.isfinite(v) for v in p.values()):
        raise ValueError("좌표가 숫자가 아닙니다")
    return K.pose_matrix({k: v * 1000.0 for k, v in p.items()})


def pose_of(T: np.ndarray) -> dict:
    x, y, z = T[:3, 3] * 1000.0
    rx, ry, rz = K.rpy_from_matrix(T[:3, :3])
    return {k: round(float(v), 1) for k, v in zip(("x", "y", "z", "rx", "ry", "rz"), (x, y, z, rx, ry, rz))}


def demo_between(start: dict, target: dict) -> np.ndarray | None:
    """둘이 한 에피소드의 앞뒤 시점이면 시연이 그 사이에 간 관절 길."""
    if start["kind"] != "frame" or target["kind"] != "frame":
        return None
    a, b = start["frame"], target["frame"]
    same = all(a.get(k) == b.get(k) for k in ("dataset", "episode")) and (a.get("side") or "") == (b.get("side") or "")
    if not same or a["frame"] >= b["frame"]:
        return None
    got = frames(a["dataset"])
    return got[a.get("side") or next(iter(got))][a["episode"]][a["frame"]:b["frame"] + 1]


# ── 길 ────────────────────────────────────────────────────────────────────────


def sticks(m: ArmModel, q: np.ndarray) -> np.ndarray:
    """관절각 (N,6) → 마디 자리 (N,6,3) mm. 마지막이 집게 끝이다."""
    tf = K.link_transforms(np.atleast_2d(q), m.geom)
    pts = tf[:, [m.geom.index(n) for n in STICK_LINKS]][:, :, :3, 3]
    end = tf[:, m.geom.tip_index]
    return np.concatenate([pts, (end[:, :3, 3] + FINGER_REACH * end[:, :3, 2])[:, None]], axis=1) * 1000.0


def _drawn(m: ArmModel, q: np.ndarray, key: str, **more) -> dict:
    return {"key": key, "sticks": np.round(sticks(m, q), 1).tolist() if len(q) else [],
            "q": np.round(np.degrees(q), 2).tolist(), **more}


def _numbers(m: ArmModel, t: Trajectory, T: np.ndarray) -> dict:
    mm, deg = m.pose_gap(t.q[-1], T) if len(t.q) else (0.0, 0.0)
    return {"ok": t.ok, "via": t.via, "note": t.note, "reason": t.reason, "seconds": round(t.seconds, 2),
            "land_deg": round(t.land_deg, 1), "end_mm": round(float(mm), 2), "end_deg": round(float(deg), 2)}


def plan(rid: str, start: dict, target: dict) -> dict:
    """같은 출발 · 목표로 낸 길들. `familiar` 는 가장 가까운 시연 자세까지의 거리(mm 상당) — `known` 안이어야 길 모델을 쓴다."""
    m, paths = kit(rid)
    q0, T = start_q(start), target_T(target, m)
    use = using_id()
    got = [_drawn(m, t.q, "model", model=rid, **_numbers(m, t, T)) for t in [m.plan_to(T, q0, paths=paths)]]
    if use != rid:
        m2, paths2 = kit(use)
        t = m2.plan_to(T, q0, paths=paths2)
        got.append(_drawn(m, t.q, "using", model=use, **_numbers(m, t, T)))
    t = m.plan_to(T, q0, shape="joint")
    got.append(_drawn(m, t.q, "joint", **_numbers(m, t, T)))
    demo = demo_between(start, target)
    if demo is not None:
        got.append(_drawn(m, demo, "demo", ok=True, seconds=round((len(demo) - 1) / goaltraj.FPS, 2)))
    near = m.prior.familiarity
    return {"start": pose_of(m.fk(q0)), "target": pose_of(T), "paths": got, "known": KNOWN,
            "familiar": {"start": round(near(m.fk(q0))), "target": round(near(T))}}


# ── 견줄 목표와 물러선 것 ─────────────────────────────────────────────────────

_finding = threading.Lock()


def _case_sets(rid: str) -> list[str]:
    """목록을 뽑을 데이터셋 — 검증에 남긴 것이 먼저다. 이 기계에 없는 것은 건너뛴다."""
    from app.services.dataset_scanner import find_dataset_path

    d = GM.detail(rid)
    names = d["held"] or [s["id"] for s in d["sets"]]
    return [n for n in names if find_dataset_path(n) is not None][:CASE_SETS]


def _moves(sets: list[str], rng):
    """`(출발, 목표)` 프레임 짝을 끝없이 낸다 — 시연 속 이동과 다른 에피소드로 가는 이동을 번갈아. 5cm 넘게 떨어진 것만.

    ⚠ `tools/build_goal_traj.py` 의 `pairs` 와 같은 뜻이지만 같은 표본은 아니다. 검증 숫자를 여기서 다시 내지 않는다.
    """
    m = ArmModel.load(GM.ARM)
    pool = [(n, side, e, q) for n in sets for side, eps in frames(n).items() for e, q in eps.items() if len(q) > 30]
    if not pool:
        return
    tip = lambda q: m.fk(q)[:3, 3]                                                       # noqa: E731
    i = 0
    while True:
        n, side, e, q = pool[rng.integers(len(pool))]
        a = int(rng.integers(len(q) - 16))
        ref = {"dataset": n, "side": side, "episode": e, "frame": a}
        if i % 2 == 0:
            b = min(a + int(rng.integers(15, CHUNK + 1)), len(q) - 1)
            goal, end = {**ref, "frame": b}, q[b]
            gone = np.linalg.norm(np.diff(K.link_transforms(q[a:b + 1], m.geom)[:, m.geom.tip_index, :3, 3], axis=0), axis=1).sum()
        else:
            n2, side2, e2, q2 = pool[rng.integers(len(pool))]
            b = int(rng.integers(len(q2)))
            goal, end, gone = {"dataset": n2, "side": side2, "episode": e2, "frame": b}, q2[b], 0.0
        far = float(np.linalg.norm(tip(q[a]) - tip(end)))
        if far > 0.05 and gone <= STRAIGHT * far + SLACK_M:             # 돌아다니다 온 것은 한 번의 이동이 아니다
            yield {"start": ref, "target": goal, "inside": i % 2 == 0}
            i += 1


def cases(rid: str) -> dict:
    """`{compare, fallbacks, tried}` — 견줄 목표 열과, 관절 직선으로 물러선 이동들.

    기록마다 한 번 뽑아 파일로 남긴다. 다시 열어도 같은 열 개라야 "봤다" 가 뜻이 있다.
    """
    m, paths = kit(rid)
    folder = GM.root() if rid == GM.DEFAULT else GM._dir(rid)
    stamp = (ikprior.DATA_DIR if rid == GM.DEFAULT else folder).joinpath(f"{GM.ARM}_goal_traj.npz").stat().st_mtime_ns
    file = folder / ("default_cases.json" if rid == GM.DEFAULT else "cases.json")
    with _finding:
        old = GM._read(file)
        if old and old["stamp"] == stamp:
            return old
        out: dict = {"stamp": stamp, "compare": [], "fallbacks": [], "tried": 0}
        for c in _moves(_case_sets(rid), np.random.default_rng(0)):
            if len(out["compare"]) < COMPARE:
                out["compare"].append(c)
            t = m.plan_to(m.fk(frame_q(c["target"])), frame_q(c["start"]), paths=paths)
            out["tried"] += 1
            if t.via != "demo":
                out["fallbacks"].append({**c, "note": t.note})
            if len(out["fallbacks"]) >= FALLBACKS or out["tried"] >= TRIED:
                break
        if out["tried"]:                            # 데이터셋이 없어서 빈 것은 남기지 않는다 — 나중에 받으면 뽑혀야 한다
            GM._write(file, out)
    return out
