"""학습용 데이터셋 → 시연 사전 `robot/piper_robot/data/piper_ik_prior.npz` (feature/ai-ik-solver.md §5-4).

    python tools/build_ik_prior.py              # 굽고 검증하고 쓴다 (CPU, 몇 분)
    python tools/build_ik_prior.py --dry-run    # 쓰지 않는다

관절값만 읽는다(영상은 안 연다). 관절값에 FK 를 대면 말단 자세가 나오므로 (좌표, 관절) 짝에는 라벨 잡음이 없다.
GPU 를 안 쓴다 — 학습이 도는 중에 돌려도 된다. **시뮬·E2E 데이터는 뺀다**: "사람이 쓴 자세" 가 사전의 뜻이다.

두 번 배운다(동시에).

- **검증용** — 데이터셋 몇 개(`ik_probe.HELD`)를 통째로 빼고 배워 본 적 없는 과제에서 잰다. 파일에는 수치만 남는다.
- **싣는 것** — 전부로 배우되 에피소드의 10% 를 뺀다. 프레임이 아니라 에피소드로 나눈다 — 이웃 프레임이 새면
  수치가 부풀려진다.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "robot"))

import ik_probe  # noqa: E402
import numpy as np  # noqa: E402

from piper_robot import ikprior  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402

OUT = ikprior.DATA_DIR / "piper_ik_prior.npz"
NOT_DEMOS = ("e2e/", "/sim_")
WIDTH, LAYERS, BATCH = 512, 4, 2048
#: 앵커 칸 — 위치 20mm × 방향 약 30°(익숙함의 눈금으로 52mm)
CELL_M, CELL_ROT_M = 0.020, 0.052


def fit(q: np.ndarray, steps: int, threads: int, what: str, prog: ik_probe.Progress) -> dict:
    """말단 자세 → 관절(한계로 −1~1). 매 걸음 시연 반, 한계 안 균등 표본 반."""
    import torch
    from torch import nn

    torch.set_num_threads(threads)
    torch.manual_seed(0)
    rng = np.random.default_rng(1)
    m = ArmModel.load("piper")
    lo, hi = m.limits.T
    mid, half = (lo + hi) / 2, (hi - lo) / 2
    dims = [9] + [WIDTH] * (LAYERS - 1) + [6]
    net = nn.Sequential(*[x for i in range(LAYERS) for x in (nn.Linear(dims[i], dims[i + 1]), nn.SiLU())][:-1])
    opt = torch.optim.AdamW(net.parameters(), 1e-3, weight_decay=1e-5)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 2e-3, total_steps=steps)

    def pair(a):
        return (torch.tensor(ikprior.features(ikprior.flange(a, m.geom)), dtype=torch.float32),
                torch.tensor((a - mid) / half, dtype=torch.float32))

    X, Y = pair(q)
    for step in range(steps):
        i = torch.randint(0, len(X), (BATCH,))
        x, y = pair(rng.uniform(lo, hi, (BATCH, 6)))
        loss = nn.functional.smooth_l1_loss(net(torch.cat([X[i], x])), torch.cat([Y[i], y]), beta=0.02)
        opt.zero_grad()
        loss.backward()
        opt.step()
        sched.step()
        if step % 100 == 99:
            prog.loss(what, step + 1, loss.item())
            if what == "ship":
                prog.at(step + 1, steps)
    lin = [x for x in net if isinstance(x, nn.Linear)]
    out = {"layers": LAYERS, "mid": mid, "half": half}
    for i, x in enumerate(lin):
        out[f"w{i}"] = x.weight.detach().numpy().T.astype(np.float16)
        out[f"b{i}"] = x.bias.detach().numpy().astype(np.float16)
    return out


def anchors(q: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """시연 자세를 칸으로 뭉쳐 `(칸마다 가운데에 가장 가까운 자세, 프레임 수)`. 많이 쓴 칸부터."""
    x = ikprior.IkPrior._scaled(ikprior.flange(q, ArmModel.load("piper").geom)).astype(float)
    step = np.r_[[CELL_M] * 3, [CELL_ROT_M] * 6]
    _, cell, n = np.unique(np.floor(x / step).astype(np.int32), axis=0, return_inverse=True, return_counts=True)
    cell = cell.ravel()
    mean = np.stack([np.bincount(cell, x[:, k]) for k in range(9)], axis=1) / n[:, None]
    order = np.lexsort((((x - mean[cell]) ** 2).sum(1), cell))
    first = order[np.r_[0, np.cumsum(n)[:-1]]]
    top = np.argsort(-n, kind="stable")
    return q[first][top], n[top]


def pack(net: dict, q: np.ndarray, probe_q: np.ndarray, meta: dict) -> dict:
    a, n = anchors(q)
    a = a.astype(np.float32)
    z = {**net, "anchors": a, "counts": n.astype(np.int32), "probe_q": probe_q.astype(np.float32),
         "meta": json.dumps(meta, ensure_ascii=False)}
    return {**z, **ikprior.fingerprint(a, ArmModel.load("piper").geom)}


def _measure(job) -> list:
    z, now, goal = job
    m = ArmModel.load("piper")
    prior = ikprior.IkPrior(z, m.geom)
    rows = []
    for q0, g in zip(now, goal):
        T, row = m.fk(g), []
        s = prior.seed(T)
        for arm in (m.with_prior(None), m.with_prior(prior)):
            t = time.perf_counter()
            r = arm.ik_far(T, q0)
            ms = (time.perf_counter() - t) * 1e3
            row += [r.ok, r.ok and np.abs(np.degrees(r.q - g)).max() < 5.0, r.iters, ms,
                    np.abs(np.degrees(r.q - q0)).max() if r.ok else np.nan]
        rows.append(row + [*m.pose_gap(s, T), prior.familiarity(T)])
    return rows


def measure(ex, label: str, z: dict, now: np.ndarray, goal: np.ndarray, jobs: int) -> dict:
    k = np.array_split(np.arange(len(goal)), jobs)
    r = np.array([x for part in ex.map(_measure, [(z, now[i], goal[i]) for i in k]) for x in part], float)
    p = ik_probe.pct
    print(f"\n── {label} ({len(goal)}개)  시드만: 위치 중앙/p95 {p(r[:, 10], 50, 95)}mm · 자세 {p(r[:, 11], 50, 95)}°"
          f"  익숙함 중앙/p95 {p(r[:, 12], 50, 95)}mm")
    for name, c in (("사전 없이", 0), ("사전", 5)):
        print(f"  {name:<6} 성공 {100 * r[:, c].mean():5.1f}%  시연과 같은 해 {100 * r[:, c + 1].mean():5.1f}%"
              f"  반복 중앙/p95 {p(r[:, c + 2], 50, 95)}  ms 중앙/p95/p99 {p(r[:, c + 3], 50, 95, 99)}"
              f"  지금에서 가장 많이 도는 관절 중앙/p95 {p(r[:, c + 4][r[:, c] > 0], 50, 95)}°")
    return {"n": len(goal), "ok": round(float(r[:, 5].mean()), 4), "same": round(float(r[:, 6].mean()), 4),
            "iters_p50": float(np.median(r[:, 7])), "iters_p95": round(float(np.percentile(r[:, 7], 95))), "ms_p95": round(float(np.percentile(r[:, 8], 95)), 1),
            "seed_mm_p50": round(float(np.median(r[:, 10])), 1), "familiarity_p95": round(float(np.percentile(r[:, 12], 95)))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=ik_probe.ROOT)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--steps", type=int, default=6000)
    ap.add_argument("-n", type=int, default=2000, help="검증 표본 수 (묶음마다)")
    ap.add_argument("--workers", type=int, default=max((os.cpu_count() or 2) // 2, 2))
    ap.add_argument("--request", type=Path, help="고른 데이터셋 (화면이 쓴다)")
    ap.add_argument("--progress", type=Path, help="진행을 남길 폴더")
    ap.add_argument("--keep", type=Path, help="검증용 사전도 여기에 trial_prior.npz 로 남긴다 — build_goal_traj --prior 가 쓴다")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    s, names = ik_probe.load(a.root, skip=NOT_DEMOS, **ik_probe.request(a.request))
    q, held = s["q"], s["held"]
    rng = np.random.default_rng(0)
    eps = np.unique(s["ep"])
    out10 = np.isin(s["ep"], rng.choice(eps, max(len(eps) // 10, 1), replace=False))
    prog = ik_probe.Progress(a.progress, "prior")

    with ProcessPoolExecutor(a.workers) as ex:
        t = time.time()
        jobs = [ex.submit(fit, q[k], a.steps, max(a.workers // 2, 1), what, prog)
                for what, k in (("trial", ~held), ("ship", ~out10))]
        trial, final = (j.result() for j in jobs)
        print(f"배움 {time.time() - t:.0f}초")
        probe_q = q[rng.choice(np.flatnonzero(out10), min(200, int(out10.sum())), replace=False)]
        meta = {"baked": datetime.date.today().isoformat(), "frames": int((~out10).sum()), "episodes": len(eps),
                "datasets": names}
        trial = pack(trial, q[~held], probe_q, meta)
        final = pack(final, q[~out10], probe_q, meta)
        print(f"앵커 {len(final['anchors']):,}칸")
        if a.keep:
            a.keep.mkdir(parents=True, exist_ok=True)
            np.savez(a.keep / "trial_prior.npz", **trial)

        m = ArmModel.load("piper")
        far = rng.uniform(*m.limits.T, (4 * a.n, 6))
        far = far[[m.lowest_z(x) > 0 for x in far]][: a.n]
        pick = lambda k: q[rng.choice(np.flatnonzero(k), a.n)]                          # noqa: E731
        meta["unseen_datasets"] = measure(ex, "통째로 뺀 데이터셋", trial, pick(~held), pick(held), a.workers)
        meta["unseen_episodes"] = measure(ex, "뺀 에피소드", final, pick(~out10), pick(out10), a.workers)
        meta["off_demo"] = measure(ex, "시연 밖 — 한계 안 균등, 바닥 위", final, pick(~out10), far, a.workers)
    final["meta"] = json.dumps(meta, ensure_ascii=False)
    if a.dry_run:
        return
    np.savez_compressed(a.out, **final)
    print(f"\n{a.out} — {a.out.stat().st_size / 1e6:.2f}MB")


if __name__ == "__main__":
    main()
