"""길 모델 시험 — 시험 창의 길을 가상환경에서 **실제로** 간다 (feature/ai-ik-solver.md §5-6).

`walk`  시험 창의 길 하나. 출발 자리까지 관절 직선으로 가서 그 길을 걷고, 간 자리가 길에서 얼마나 벌어졌는지 잰다.
`pick`  집어 옮기기 N회. 판마다 블럭을 다른 자리에 놓고, 길 모델로 가는 세 이동(블럭으로 · 든 채 통으로 · 파킹으로)에서
        팔이나 든 블럭이 다른 것에 닿았는지, 블럭이 통에 들어갔는지 센다.

`sim_demo` 와 같은 자리에 선다 — 리더 세그먼트를 발행하고 릴레이가 `sim_follower1` 을 민다. 그래서 수동 조작으로 잡히고
E-stop 에 걸린다. 같은 세그먼트를 쓰는 조종 창 · 시연과는 동시에 못 돈다(가드가 양쪽에 있다). **팔은 시뮬뿐이다.**

⚠ 길 모델은 장면을 모른다. 여기서 세는 것은 "사람처럼 가는 것이 덜 부딪히나" 이지 장애물 회피가 아니다.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

import numpy as np
from piper_robot import ikprior
from piper_robot import kinematics as K
from piper_robot.armmodel import ArmModel
from piper_robot.trajectory import AMAX_DEG, VMAX_DEG, retime

from app.services import goal_models as GM
from app.services import goal_trial as T
from app.services.sim_demo import (DROP_Z, FINGER_REACH, FOLLOWER, GRASP_Z, GRIPPER_CLOSED, GRIPPER_OPEN, JOINTS,
                                   DemoError, SimDemo, grasp_rotation, sim_demo)
from app.services.web_leader import LEADER_NAME

logger = logging.getLogger(__name__)

HZ = 30.0
MAX_ROUNDS = 100
#: 옮기는 높이 (link6, m) — 든 블럭 밑이 테이블에서 6cm 쯤이다
LIFT_Z = 0.175
#: 블럭을 놓는 자리 (m)
CUBE_X, CUBE_Y = (0.24, 0.42), (-0.05, 0.15)
#: 블럭을 통 · 다른 물체에서 이만큼은 띄운다 (m)
CLEAR = 0.10
#: 멈춰 서기를 기다리는 시간 — 릴레이와 시뮬 필터가 몇 틱 늦는다
SETTLE_S = 0.6
#: 통 안에 들어간 것으로 치는 범위 (m)
IN_BIN, BIN_TOP = 0.07, 0.08


def wrists(m: ArmModel, x: float, y: float, z: float) -> list[np.ndarray]:
    """(x, y) 위에서 사람이 쓴, 아래를 보는 회전들. 손끝이 그 자리에 오는 것 중에서, 많이 쓴 것부터.

    `sim_demo` 의 쥐는 방향은 표본에서 찾은 것이라 사람이 쓴 적이 없다 — 그것으로는 길 모델이 아예 안 쓰인다.
    """
    tf = ikprior.flange(m.prior.anchors, m.geom)
    tip = tf[:, :3, 3] + FINGER_REACH * tf[:, :3, 2]
    near = (np.linalg.norm(tip[:, :2] - (x, y), axis=1) < 0.05) & (np.abs(tip[:, 2] - z) < 0.06) & (tf[:, 2, 2] < -0.96)
    i = np.flatnonzero(near)
    if not len(i):
        raise LookupError("시연이 아래를 보고 간 적 없는 자리")
    return list(tf[i[np.argsort(-m.prior.counts[i], kind="stable")], :3, :3])


def level(R: np.ndarray) -> np.ndarray:
    """곧게 아래를 보게 세우고 돌림만 남긴다. 사람은 조금 기울여 쥔다 — 판마다 그 기울기가 끼지 않게."""
    fwd = R[:, 0] * (1, 1, 0)
    X, Z = fwd / np.linalg.norm(fwd), np.array([0.0, 0.0, -1.0])
    return np.stack([X, np.cross(Z, X), Z], axis=1)


def pose_at(R: np.ndarray, x: float, y: float, z: float) -> np.ndarray:
    out = np.eye(4)
    out[:3, :3], out[:3, 3] = R, (x, y, z)
    return out


def touching(pairs: list[list[str]], things: set[str], carried: str = "", ignore: str = "") -> set[str]:
    """닿은 짝들에서 팔(과 `carried`)이 닿은 `things`. 물체끼리 · 받침이 테이블에 닿은 것은 안 센다."""
    out = set()
    for a, b in pairs:
        for mine, other in ((a, b), (b, a)):
            arm = mine not in {*things, "world", "piper_base", ignore, carried}
            if other in things and (arm or (carried and mine == carried)):
                out.add(other)
    return out


def off_path(path: np.ndarray, went: np.ndarray) -> float:
    """간 자리들이 길에서 가장 많이 벌어진 관절 (도). 시간은 안 본다 — 늦게 따라온 것은 벗어난 것이 아니다.

    끝은 끝끼리 잰다. 안 그러면 가다 만 것이 "안 벌어졌다" 가 된다.
    """
    n = 8                                                   # 경유점 사이는 곧은 선이다
    fine = np.concatenate([path[:-1] + (path[1:] - path[:-1]) * k / n for k in range(n)] + [path[-1:]])
    side = np.abs(went[:, None] - fine[None]).max(axis=2).min(axis=1).max()
    return float(np.degrees(max(side, np.abs(went[-1] - path[-1]).max())))


class Halted(Exception):
    """사람이 멈췄거나(빈 문구) 밖에서 팔을 놓았다."""


class GoalSim:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._reset("", "", 0)

    def _reset(self, kind: str, model: str, rounds: int) -> None:
        self.kind, self.model, self.rounds = kind, model, rounds
        self.phase = self.error = ""
        self.done = self.put = self.touched = self.moves = self.by_model = 0
        self.off_deg: float | None = None
        self.via = ""
        #: 걷다가 닿은 물체의 이름. 길 모델은 장면을 모르므로 닿을 수 있고, 닿으면 길에서 밀려난다
        self.hits: list[str] = []
        self._went: list[np.ndarray] = []                   # 재는 길에서는 간 자리 전부, 그 밖에는 지금 자세 하나
        self._tracing = False
        self._writer = self._reader = None

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def status(self) -> dict:
        m, went = ArmModel.load(GM.ARM), list(self._went)
        return {"running": self.is_running, "kind": self.kind, "model": self.model, "phase": self.phase, "error": self.error,
                # 켜지면 `sticks` 가 재는 길에서 간 자리 전부다. 아니면 지금 자세 하나다
                "tracing": self._tracing, **self._counts(),
                "sticks": np.round(T.sticks(m, np.array(went)), 1).tolist() if went else []}

    def _counts(self) -> dict:
        if self.kind == "walk":
            return {"via": self.via, "off_deg": self.off_deg, "hits": self.hits}
        return {"rounds": self.rounds, "done": self.done, "put": self.put, "touched": self.touched,
                "moves": self.moves, "by_model": self.by_model}

    # ── 시작과 정지 ──

    def start(self, kind: str, rid: str, start: dict | None = None, target: dict | None = None, rounds: int = 20) -> dict:
        from app.services import sim_robot_client as sim
        from app.services.web_leader import web_leader

        m, paths = T.kit(rid)
        if kind == "walk":
            q0 = T.start_q(start)
            t = m.plan_to(T.target_T(target, m), q0, paths=paths)
            if not t.ok:
                raise ValueError(f"길이 안 나옵니다 — {t.reason}")
            job = lambda: self._walk(t.q)                                                # noqa: E731
        elif not 1 <= rounds <= MAX_ROUNDS:
            raise ValueError(f"한 번에 1 ~ {MAX_ROUNDS}회입니다")
        else:
            job = lambda: self._pick(m, paths)                                           # noqa: E731
        with self._lock:
            if self.is_running:
                raise PermissionError("가상환경 시험이 이미 돌고 있습니다")
            if web_leader.is_running:
                raise PermissionError("조종 창이 팔을 잡고 있습니다 — 먼저 끝내세요")
            if sim_demo.is_running:
                raise PermissionError("스크립트 시연이 돌고 있습니다 — 먼저 정지하세요")
            if not sim.sim_available():
                raise PermissionError("simd 가 응답하지 않습니다 — 시뮬 데몬이 떠 있나요?")
            try:
                T.arm_q(FOLLOWER)
            except (LookupError, PermissionError):
                raise PermissionError("시뮬 팔이 연결돼 있지 않습니다 — [로봇] 에서 연결하세요") from None
            if kind == "pick":
                try:
                    self._pair(sim)
                    sim.call_strict("contacts", False)
                except DemoError as e:
                    raise PermissionError(str(e)) from None
                except Exception as e:
                    raise PermissionError(f"시뮬 데몬이 닿음을 세지 못합니다 — 새 코드로 다시 시작해야 합니다 ({e})") from None
            self._reset(kind, rid, rounds if kind == "pick" else 0)
            if kind == "walk":
                self.via = t.via
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(job,), daemon=True, name="goal-sim")
            self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3)
        return self.status()

    def _run(self, job) -> None:
        from piper_shm import arm as shm_arm

        from app.services import sim_robot_client as sim
        from app.services.relay import _norm_from_rad, relays

        began, relaying, stopped = time.time(), False, False
        try:
            self._reader = shm_arm.StateReader(FOLLOWER)
            rec = self._reader.read()
            self._grip = float(rec["values"].get("gripper", GRIPPER_OPEN))
            self._q = self._now()
            self._writer = shm_arm.StateWriter(LEADER_NAME)
            self._writer.publish({**_norm_from_rad(self._q), "gripper": self._grip})     # 릴레이가 시작 전에 한 번 읽는다
            relays.start(LEADER_NAME, FOLLOWER, "joint", GM.ARM, GM.ARM)
            relaying = True
            job()
        except Halted as e:
            self.error, stopped = str(e), True
        except Exception as e:
            self.error = str(e)
            logger.warning("path model trial failed: %s", e)
        finally:
            if relaying:
                relays.stop(FOLLOWER)
            for x in (self._writer, self._reader):
                try:
                    if x is not None:
                        x.close()
                except Exception:
                    pass
            sim.call("contacts", False)
            self.phase = ""
            # 길을 다 걷지 못했거나 한 판도 못 마친 것은 시험이 아니다
            if self.off_deg is not None or self.done:
                log(self.model, {"at": began, "kind": self.kind, "seconds": round(time.time() - began), "stopped": stopped,
                                 "error": self.error, **self._counts()})

    # ── 걷기 ──

    def _now(self) -> np.ndarray:
        rec = self._reader.read()
        return K.norm_to_rad(np.array([[rec["values"][j] for j in JOINTS]], float))[0]

    def _follow(self, path: np.ndarray, grip: float | None = None) -> np.ndarray:
        """경유점을 30Hz 로 흘리고, 그동안 팔이 실제로 있던 자리를 돌려준다. 화면은 `_went` 를 읽는다."""
        from app.services.relay import _norm_from_rad, relays

        g0, went = self._grip, []
        grip = g0 if grip is None else grip
        due = time.monotonic()
        for i, q in enumerate(path):
            if self._stop.is_set():
                raise Halted("")
            if relays.get(FOLLOWER) is None:                    # 비상정지는 릴레이를 닫는다
                raise Halted("비상정지나 다른 조작이 팔을 놓았습니다")
            self._writer.publish({**_norm_from_rad(q), "gripper": g0 + (grip - g0) * (i + 1) / len(path)})
            due += 1.0 / HZ
            time.sleep(max(due - time.monotonic(), 0.0))
            went.append(self._now())
            if not self._tracing:
                self._went.clear()
            self._went.append(went[-1])
        self._q, self._grip = path[-1], grip
        return np.array(went)

    def _hold(self, seconds: float, grip: float | None = None) -> np.ndarray:
        return self._follow(np.repeat(self._q[None], max(int(seconds * HZ), 1), axis=0), grip)

    def _straight(self, q: np.ndarray) -> None:
        """관절 직선으로 간다 — 재는 길이 아니라 출발 자리에 세우는 것이다."""
        self._follow(retime(np.stack([self._q, q]), np.radians(VMAX_DEG), np.radians(AMAX_DEG), HZ))

    def _walk(self, path: np.ndarray) -> None:
        from app.services import sim_robot_client as sim

        self.phase = "출발 자리로"
        self._straight(path[0])
        self._hold(SETTLE_S)
        self.phase = "길을 걷는 중"
        self._went.clear()
        self._tracing = True
        labels = {"world": "테이블", **{o["id"]: o["label"] for o in sim.call("objects", default=[]) or []}}
        sim.call("contacts")                                # 옛 데몬이면 못 센다 — 걷기는 그래도 된다
        went = np.vstack([self._follow(path), self._hold(SETTLE_S)])
        self.off_deg = round(off_path(path, went), 2)
        self.hits = sorted(labels[k] for k in touching(sim.call("contacts", False, default=[]) or [], set(labels)))

    # ── 집어 옮기기 ──

    @staticmethod
    def _pair(sim) -> tuple[dict, dict, list[dict]]:
        objs = sim.call("objects", default=None)
        if not objs:
            raise DemoError("시뮬 팔이 연결돼 있지 않습니다 — [로봇] 에서 연결하세요")
        cube, tray = SimDemo._pick_objects(objs)
        return cube, tray, [o for o in objs if o["id"] not in (cube["id"], tray["id"])]

    def _pick(self, m: ArmModel, paths) -> None:
        from app.services import sim_robot_client as sim

        rng = np.random.default_rng()
        self.phase = "출발 자리로"
        self._straight(T.park_q())
        for _ in range(self.rounds):
            hit, put = self._round(m, paths, sim, rng)
            self.done += 1
            self.put += put
            self.touched += hit

    def _spot(self, m: ArmModel, tray: dict, others: list[dict], rng) -> tuple:
        """블럭을 놓을 자리와 두 손목 방향 — 사람이 아래를 보고 간 적 있고 네 높이가 다 풀리는 데서."""
        bx, by = tray["pos"][:2]
        reach = lambda R, x, y, zs: all(m.ik_far(pose_at(R, x, y, z), m.home()).ok for z in zs)      # noqa: E731
        try:
            used = wrists(m, bx, by, 0.10)[:12]
        except LookupError:
            used = []
        # 먼 통은 곧게 세우면 안 닿는다 — 그때는 사람이 기울인 대로. 사람이 간 적 없으면 시연의 방향(길 모델은 물러선다)
        R_bin = next((R for R in (*(level(R) for R in used[:1]), *used, grasp_rotation(m)) if reach(R, bx, by, (LIFT_Z, DROP_Z))), None)
        if R_bin is None:
            raise DemoError("통이 팔이 닿는 자리에 없습니다 — 가상환경에서 옮기세요")
        for _ in range(500):
            x, y = float(rng.uniform(*CUBE_X)), float(rng.uniform(*CUBE_Y))
            if any(np.hypot(o["pos"][0] - x, o["pos"][1] - y) < CLEAR for o in (tray, *others)):
                continue
            try:
                R = level(wrists(m, x, y, 0.02)[0])
            except LookupError:
                continue
            if reach(R, x, y, (GRASP_Z, LIFT_Z)):
                return x, y, R, R_bin
        raise DemoError("블럭을 놓을 자리가 없습니다 — 가상환경의 물체를 치우세요")

    def _round(self, m: ArmModel, paths, sim, rng) -> tuple[bool, bool]:
        """한 판 — `(건드렸나, 통에 넣었나)`. 못 푸는 이동이 있으면 그 판은 거기서 접고 파킹으로 간다."""
        sim.call_strict("reset_objects")
        cube, tray, others = self._pair(sim)
        x, y, R, R_bin = self._spot(m, tray, others, rng)
        sim.call_strict("place_object", cube["id"], x, y, float(np.degrees(np.arctan2(R[1, 0], R[0, 0]))))
        things = {"world", tray["id"], *(o["id"] for o in others)}
        hit = False

        def go(goal: np.ndarray, carry: bool = False) -> bool:
            nonlocal hit
            t = m.plan_to(goal, self._q, paths=paths)
            if not t.ok:
                return False
            self.moves += 1
            self.by_model += t.via == "demo"
            sim.call_strict("contacts")                     # 여기서부터 다시 센다
            self._follow(t.q)
            self._hold(0.2)
            hit |= bool(touching(sim.call_strict("contacts"), things, cube["id"] if carry else "", cube["id"]))
            return True

        def down(goal: np.ndarray, sec: float) -> bool:
            """집게를 곧게 옮긴다 — 내려가 쥐기와 놓기. 길 모델의 일이 아니다."""
            a, n, path, q = m.fk(self._q), int(sec * HZ), [], self._q
            for i in range(1, n + 1):
                P = goal.copy()
                P[:3, 3] = a[:3, 3] + (goal[:3, 3] - a[:3, 3]) * i / n
                s = m.settle(P, q)
                if not s.ok:
                    return False
                q = s.q
                path.append(q)
            self._follow(np.array(path))
            return True

        def at() -> list[float]:
            return next(o["pos"] for o in sim.call_strict("objects") if o["id"] == cube["id"])

        bx, by = tray["pos"][:2]
        self._hold(0.5, GRIPPER_OPEN)
        self.phase = "블럭으로"
        if go(pose_at(R, x, y, LIFT_Z)):
            x, y = at()[:2]                                 # 가다가 밀었으면 지금 자리로 간다
            self.phase = "쥐기"
            if down(pose_at(R, x, y, GRASP_Z), 1.0):
                self._hold(1.5, GRIPPER_CLOSED)
                if down(pose_at(R, x, y, LIFT_Z), 1.0):
                    self.phase = "통으로"
                    if go(pose_at(R_bin, bx, by, LIFT_Z), carry=True):
                        self.phase = "놓기"
                        down(pose_at(R_bin, bx, by, DROP_Z), 0.7)
                        self._hold(0.7, GRIPPER_OPEN)
                        down(pose_at(R_bin, bx, by, LIFT_Z), 0.7)
        self.phase = "파킹으로"
        if not go(m.fk(T.park_q())):
            self._straight(T.park_q())
        c = at()
        return hit, bool(abs(c[0] - bx) < IN_BIN and abs(c[1] - by) < IN_BIN and c[2] < BIN_TOP)


goal_sim = GoalSim()


# ── 시험 기록 ─────────────────────────────────────────────────────────────────


def _file(rid: str) -> Path:
    return GM.root() / "default_trials.jsonl" if rid == GM.DEFAULT else GM._dir(rid) / "trials.jsonl"


def log(rid: str, row: dict) -> None:
    try:
        with _file(rid).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except (OSError, LookupError) as e:                     # 도는 사이에 기록을 버렸을 수 있다
        logger.warning("trial not recorded for %s: %s", rid, e)


def history(rid: str) -> dict:
    """`{items, rounds, put, touched}` — 새것부터. 합은 집어 옮기기만 센다."""
    f = _file(rid)
    rows = [json.loads(line) for line in f.read_text().splitlines()] if f.is_file() else []
    picks = [r for r in rows if r["kind"] == "pick"]
    return {"items": rows[::-1], "rounds": sum(r["done"] for r in picks), "put": sum(r["put"] for r in picks),
            "touched": sum(r["touched"] for r in picks)}
