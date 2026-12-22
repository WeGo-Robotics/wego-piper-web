"""역기구학 풀이와 가는 길을 **실제 시연 자세로** 잰다 (feature/ai-ik-solver.md §6 · §10).

    python tools/ik_probe.py                     # 전부 (1분쯤)
    python tools/ik_probe.py solve [-n 2000]     # ik(지금 시드) 와 ik_far 의 성공률·시간
    python tools/ik_probe.py path [-n 1000]      # plan_to 의 길 — 속도·가속·끝점·바닥
    python tools/ik_probe.py accel               # 시연의 관절 속도·가속 (상한의 근거)

표본은 `~/.cache/huggingface/lerobot` 의 PIPER 데이터셋 전부다(`--root`). 관절값만 읽는다 — 영상은 안 연다.
손질한 사본(_delta · _trim · 자르기)은 내용으로 걸러 한 번만 센다. 로봇·게이트웨이·torch 없이 돈다.

- **짝** = 같은 에피소드의 두 시점(시연 속 이동) 반, 아무 두 자세(시연에 없는 이동) 반. 앞의 것이 지금 관절, 뒤의
  것의 말단이 목표다.
- `ik` 의 답이 안 바뀌었는지는 여기서 안 본다 — `backend/tests/test_ik_far.py` 가 본다.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")       # 6×6 짜리에 스레드를 풀면 일꾼끼리 싸운다
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "robot"))

import numpy as np  # noqa: E402

from piper_robot import kinematics as K  # noqa: E402
from piper_robot import trajectory as TR  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402
from piper_robot.joints import JOINT_CALIBRATION  # noqa: E402

ROOT = os.path.expanduser("~/.cache/huggingface/lerobot")
#: 학습에서 빼 두는 데이터셋 — 모델(1단계)을 견줄 때 쓰는 같은 표본이다
HELD = {"wego-mink/singlearm_apple_random", "wego-hansu/two_arm_bolt_2", "wego-hansu/min_jenga_071511",
        "wego-hansu/sim_two_box", "wego-hansu/yeonwonju-0709-team4"}


def load(root: str, skip: tuple[str, ...] = (), sets: dict[str, str] | None = None,
         hold: set[str] = HELD) -> tuple[dict, list[str]]:
    """데이터셋 → `q`(라디안) · `ep`(데이터셋·팔·에피소드마다 다른 번호) · `held` · `fps` 와 쓴 데이터셋 이름.

    `skip` 은 이름에 들어 있으면 뺄 글자들이다. `sets`(이름 → 폴더)를 주면 뿌리를 훑지 않고 그것만 읽는다.
    `hold` 는 `held` 로 표시할 데이터셋 — 하나도 없으면 에피소드 다섯에 하나를 표시한다.
    """
    import pyarrow.parquet as pq

    cal = np.array([JOINT_CALIBRATION[j] for j in K.ARM_JOINTS], float)
    out: dict[str, list] = {"q": [], "ep": [], "held": [], "fps": []}
    seen, used, base, copies = set(), [], 0, 0
    if sets is None:
        dirs = [os.path.dirname(os.path.dirname(p)) for p in glob.glob(f"{root}/*/*/meta/info.json")]
        sets = {os.path.relpath(d, root): d for d in dirs}
        sets = {n: d for n, d in sets.items() if not any(x in n for x in skip)}
    for name, d in sorted(sets.items()):
        info = json.load(open(f"{d}/meta/info.json"))
        feat = info["features"].get("observation.state") or {}
        dim = (feat.get("shape") or [0])[0]
        if "piper" not in str(info.get("robot_type", "")) or dim < 7:
            continue
        st, ep = [], []
        for f in sorted(glob.glob(f"{d}/data/*/*.parquet")):
            try:
                t = pq.read_table(f, columns=["observation.state", "episode_index"])
            except Exception as e:
                print(f"  못 읽음 {name}/{os.path.relpath(f, d)} ({type(e).__name__})")
                continue
            st.append(np.stack(t["observation.state"].to_numpy(zero_copy_only=False)).astype(float))
            ep.append(t["episode_index"].to_numpy())
        if not st:
            continue
        st, ep = np.concatenate(st), np.concatenate(ep)
        key = hashlib.sha1(np.round(st[:2000, :7], 2).tobytes()).hexdigest()
        if key in seen:
            copies += 1
            continue
        seen.add(key)
        used.append(name)
        two = str((feat.get("names") or [""])[0]).startswith("left_")
        for off in (0, 7) if two else (0,):
            raw = cal[:, 0] + (st[:, off:off + 6] + 100.0) / 200.0 * (cal[:, 1] - cal[:, 0])
            out["q"].append(np.radians(raw / K.MILLIDEG_PER_DEG))
            out["ep"].append(base + ep)
            out["held"].append(np.full(len(ep), name in hold))
            out["fps"].append(np.full(len(ep), float(info["fps"])))
            base += int(ep.max()) + 1
    if not out["q"]:
        sys.exit(f"PIPER 데이터셋이 없습니다: {root}")
    s = {k: np.concatenate(v) for k, v in out.items()}
    if not s["held"].any():
        s["held"] = s["ep"] % 5 == 0
    print(f"표본 {len(s['q']):,} 팔·프레임 · 데이터셋 {len(seen)}개 (사본 {copies}개 제외) · 에피소드·팔 {base:,}")
    return s, used


class Progress:
    """굽는 도구가 어디까지 왔나를 파일로 남긴다 — 화면(feature/ai-ik-solver.md §5-6)이 읽는다. 폴더가 없으면 아무것도 안 한다."""

    def __init__(self, folder: Path | None, stage: str) -> None:
        self.dir, self.stage = folder, stage

    def at(self, done: int, total: int) -> None:
        if self.dir:
            tmp = self.dir / f"progress.{os.getpid()}"
            tmp.write_text(json.dumps({"stage": self.stage, "done": done, "total": total}))
            tmp.replace(self.dir / "progress.json")

    def loss(self, what: str, step: int, value: float) -> None:
        if self.dir:
            with open(self.dir / "curve.jsonl", "a") as f:
                f.write(json.dumps({"stage": self.stage, "what": what, "step": step, "loss": round(value, 5)}) + "\n")


def request(path: Path | None) -> dict:
    """화면이 고른 것 — `load` 에 넘길 `sets` · `hold`. 안 주면 뿌리 전부다."""
    if path is None:
        return {}
    r = json.loads(path.read_text())
    return {"sets": r["datasets"], "hold": set(r["held"])}


def pairs(s: dict, n: int, rng) -> tuple[np.ndarray, np.ndarray]:
    """`(지금, 목표)` 번호 n 쌍 — 앞의 반은 같은 에피소드(0.3~4초 뒤), 뒤의 반은 아무 둘."""
    a = rng.integers(0, len(s["q"]), n)
    b = rng.integers(0, len(s["q"]), n)
    h = n // 2
    later = a[:h] + (rng.uniform(0.3, 4.0, h) * s["fps"][a[:h]]).astype(int)
    first = np.r_[0, np.flatnonzero(np.diff(s["ep"])) + 1]
    end = np.r_[first[1:], len(s["ep"])] - 1
    b[:h] = np.minimum(later, end[np.searchsorted(first, a[:h], side="right") - 1])
    return a, b


def _solve(job):
    q0, qg = job
    m = ArmModel.load("piper")
    target, out = m.fk(qg), []
    for fn in (m.ik, m.ik_far):
        t = time.perf_counter()
        r = fn(target, q0)
        out.append((r.ok, r.via, r.iters, (time.perf_counter() - t) * 1e3))
    return out


def _path(job):
    q0, qg = job
    m = ArmModel.load("piper")
    target = m.fk(qg)
    t = time.perf_counter()
    r = m.plan_to(target, q0, shape="joint")
    ms = (time.perf_counter() - t) * 1e3
    if not r.ok:
        return r.ok, r.reason.split("(")[0].strip(), ms, 0, 0, 0, 0, 0, 0
    z = K.lowest_z(r.q, m.geom)
    v, a = TR.peak_rates(r.q, r.hz)
    # 끝점은 `check` 와 따로 잰다 — 같은 식을 두 번 부르면 확인이 아니다
    pos, rot = K._pose_error(m.fk(r.q[-1]), target)[:3], K._pose_error(m.fk(r.q[-1]), target)[3:]
    return (r.ok, r.seed, ms, np.degrees(v), np.degrees(a), np.linalg.norm(pos) * 1e3,
            np.degrees(np.linalg.norm(rot)), (z.min() - min(z[0], z[-1])) * 1e3, r.seconds)


def run(fn, s, n, rng, workers):
    a, b = pairs(s, n, rng)
    with ProcessPoolExecutor(workers) as ex:
        return list(ex.map(fn, zip(s["q"][a], s["q"][b]), chunksize=16))


def pct(x, *ps) -> str:
    return " / ".join(f"{v:.1f}" for v in np.percentile(np.asarray(x, float), ps))


def solve(s, n, rng, workers):
    print(f"\n── 풀이: 짝 {n}개. 목표는 전부 시연이 실제로 간 자세다")
    for label, sub in (("전체", s), ("남긴 데이터셋", {k: v[s["held"]] for k, v in s.items()})):
        if not len(sub["q"]):
            continue
        rows = run(_solve, sub, n, rng, workers)
        for j, name in enumerate(("ik (지금 시드만)", "ik_far")):
            col = [r[j] for r in rows]
            ok = np.array([c[0] for c in col])
            line = f"  {label:<8} {name:<14} 전체 {100 * ok.mean():5.1f}%  (에피소드 안 {100 * ok[:n // 2].mean():.1f} · 아무 둘 " \
                   f"{100 * ok[n // 2:].mean():.1f})  ms 중앙/p95/p99 {pct([c[3] for c in col], 50, 95, 99)}"
            if j:
                line += "  시드 " + " · ".join(f"{k or '못 품'} {v}" for k, v in Counter(c[1] for c in col).most_common())
            print(line)


def path(s, n, rng, workers):
    print(f"\n── 가는 길: 짝 {n}개. 상한 {TR.VMAX_DEG:.0f}°/초 · {TR.AMAX_DEG:.0f}°/초², 경유점 {TR.HZ:.0f}Hz")
    rows = run(_path, s, n, rng, workers)
    good = [r for r in rows if r[0]]
    print(f"  길이 나옴 {len(good)}/{n}   ms 중앙/p95/p99 {pct([r[2] for r in rows], 50, 95, 99)}")
    for why, c in Counter(r[1] for r in rows if not r[0]).most_common():
        print(f"    거절 {c:4d}  {why}")
    v, a, pos, rot, dip, sec = (np.array([r[i] for r in good]) for i in range(3, 9))
    print(f"  최고 속도 {v.max():.2f}°/초 · 최고 가속 {a.max():.1f}°/초² · 끝점 최대 {pos.max():.3f}mm · {rot.max():.3f}°")
    print(f"  걸리는 시간 중앙/p95/최대 {pct(sec, 50, 95, 100)}초 · 양 끝보다 1cm 넘게 내려감 {(dip < -10).sum()}개 (가장 많이 {dip.min():.0f}mm)")


def accel(s):
    q, ep = np.degrees(s["q"]), s["ep"]
    i = np.arange(2, len(q) - 2)
    i = i[ep[i + 2] == ep[i - 2]]
    fps = s["fps"][i]
    v = np.abs(q[i + 1] - q[i - 1]).max(1) * fps / 2
    go = v > 5.0
    print(f"\n── 시연의 가장 빠른 관절 (5°/초 넘게 움직이는 순간 {go.sum():,}개) — 중앙/p90/p99/p99.9")
    print(f"  속도 °/초           {pct(v[go], 50, 90, 99, 99.9)}")
    for k in (1, 2):
        a = np.abs(q[i + k] - 2 * q[i] + q[i - k]).max(1) * (fps / k) ** 2
        print(f"  가속 °/초² ({k}프레임)  {pct(a[go], 50, 90, 99, 99.9)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", nargs="?", choices=["all", "solve", "path", "accel"], default="all")
    ap.add_argument("-n", type=int, default=1000, help="짝의 수")
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=max((os.cpu_count() or 2) // 2, 1))
    a = ap.parse_args()
    s, _ = load(a.root)
    rng = np.random.default_rng(a.seed)
    if a.what in ("all", "accel"):
        accel(s)
    if a.what in ("all", "solve"):
        solve(s, a.n, rng, a.workers)
    if a.what in ("all", "path"):
        path(s, a.n, rng, a.workers)


if __name__ == "__main__":
    main()
