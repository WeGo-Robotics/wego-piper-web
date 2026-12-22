"""학습용 데이터셋 → 길 모델 `robot/piper_robot/data/piper_goal_traj.npz` (feature/ai-ik-solver.md §4-2 · §5-4).

    python tools/build_goal_traj.py                # 배우고 검증하고 쓴다 (GPU 20분쯤)
    python tools/build_goal_traj.py --dry-run

LeRobot 의 ACT 를 이미지 없이 그대로 배운다. 입력은 지금 관절 6 과 목표 말단 자세 9, 출력은 관절 60걸음(4초).
라벨은 없다 — 프레임 t 의 목표는 같은 에피소드의 뒤 프레임 g 이고, 정답은 그 사이의 관절값이다. g 뒤는 g 로 채워
"도착하면 선다" 를 가르친다. 돌아가는 쌍은 뺀다(지난 길이 직선 거리의 1.3배 안인 것만).

⚠ GPU 를 쓴다 — 학습·추론이 도는 중에는 돌리지 않는다. 시뮬·E2E 데이터는 뺀다.
⚠ 결과는 **git 에 안 들어간다**(릴리스 이미지에 싣는다). 대신 옆의 `piper_goal_traj.json` 이 들어간다 — 무엇으로
배웠고 얼마나 맞는지와 파일의 sha256. `deploy/release.sh` 가 그 값으로 실을 파일을 확인한다.

둘을 배운다(GPU 메모리가 남으면 동시에): 데이터셋 몇 개를 통째로 뺀 것(trial, 검증용) · 싣는 것(ship, 전부로 배우되
에피소드 10% 를 뺀다). 그리퍼 값을 입력에 더한 판도 재 봤으나 나아지지 않았다(§6-3).

검증할 때의 시연 사전은 `--prior` 로 준다. 안 주면 실려 있는 것을 쓰는데, 그것은 뺀 데이터셋도 본 것이라 익숙함이
조금 후하다 — `build_ik_prior.py --keep` 이 남긴 검증용 사전을 주는 것이 맞다.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
import time
import types
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "robot"))

import ik_probe  # noqa: E402
import numpy as np  # noqa: E402
from build_ik_prior import NOT_DEMOS  # noqa: E402

from piper_robot import goaltraj, ikprior  # noqa: E402
from piper_robot import kinematics as K  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402

H, DIM, HEADS, BATCH = 60, 256, 8, 512
STRAIGHT, SLACK_M = 1.3, 0.02
#: 배우는 것 하나가 쓰는 GPU 메모리 (잰 값 5.3GB)
NEED_GB = 6


def _policy(device: str):
    # lerobot.policies.__init__ 은 groot 를 끌고 와 3.13 에서 죽는다 — wrapper 와 같은 우회
    import importlib

    if "lerobot.policies" not in sys.modules:
        root = importlib.import_module("lerobot")
        pkg = types.ModuleType("lerobot.policies")
        pkg.__path__ = [str(Path(root.__file__).parent / "policies")]
        sys.modules["lerobot.policies"] = pkg
    from lerobot.configs.types import FeatureType, PolicyFeature
    from lerobot.policies.act.configuration_act import ACTConfig
    from lerobot.policies.act.modeling_act import ACTPolicy

    f = lambda t, n: PolicyFeature(type=t, shape=(n,))                                 # noqa: E731
    return ACTPolicy(ACTConfig(
        input_features={"observation.state": f(FeatureType.STATE, 6),
                        "observation.environment_state": f(FeatureType.ENV, 9)},
        output_features={"action": f(FeatureType.ACTION, 6)},
        chunk_size=H, n_action_steps=H, dim_model=DIM, n_heads=HEADS, dim_feedforward=4 * DIM,
        device=device)).to(device)


def spans(ep: np.ndarray, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """프레임마다 `(에피소드의 마지막 프레임 번호, 에피소드 시작부터 말단이 지난 길이)`."""
    first = np.r_[True, ep[1:] != ep[:-1]]
    start = np.flatnonzero(first)
    end = np.repeat(np.r_[start[1:], len(ep)] - 1, np.diff(np.r_[start, len(ep)]))
    step = np.r_[0.0, np.linalg.norm(np.diff(p, axis=0), axis=1)]
    step[first] = 0.0
    return end, np.cumsum(step)


def fit(q, T, ep, use, steps: int, what: str, prog: ik_probe.Progress, turn: int | None) -> dict:
    """`{가중치}` — numpy 로 옮긴 것. `use` 는 배울 프레임. `turn` 은 하나씩 배울 때 몇 번째인가, 동시에 배우면 `None`."""
    import torch

    torch.manual_seed(0)
    dev = "cuda"
    m = ArmModel.load("piper")
    mid, half = m.limits.mean(1), np.diff(m.limits, axis=1)[:, 0] / 2
    t_ = lambda x: torch.tensor(x, dtype=torch.float32, device=dev)                    # noqa: E731
    x = ikprior.features(T)
    end, gone = spans(ep, x[:, :3])
    Q, P, C, E = t_((q - mid) / half), t_(x), t_(gone), torch.tensor(end, device=dev)
    pool = torch.tensor(np.flatnonzero(use), device=dev)
    ahead = torch.arange(1, H + 1, device=dev)
    pad = torch.zeros(BATCH, H, dtype=torch.bool, device=dev)

    pol = _policy(dev).train()
    opt = torch.optim.AdamW(pol.parameters(), 3e-4, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 5e-4, total_steps=steps)
    began = time.time()
    for i in range(steps):
        t = pool[torch.randint(0, len(pool), (BATCH * 4,), device=dev)]
        g = torch.minimum(t + torch.randint(1, H + 1, (len(t),), device=dev), E[t])
        ok = C[g] - C[t] <= STRAIGHT * (P[g, :3] - P[t, :3]).norm(dim=1) + SLACK_M
        t, g = t[ok][:BATCH], g[ok][:BATCH]
        loss, _ = pol.forward({"observation.state": Q[t], "observation.environment_state": P[g],
                               "action": Q[torch.minimum(t[:, None] + ahead, g[:, None])], "action_is_pad": pad[: len(t)]})
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(pol.parameters(), 10)
        opt.step()
        sched.step()
        if i % 100 == 99:
            prog.loss(what, i + 1, loss.item())
            if turn is not None:
                prog.at(turn * steps + i + 1, 2 * steps)
            elif what == "ship":
                prog.at(i + 1, steps)
        if i % 3000 == 2999:
            print(f"  {what}: {i + 1}/{steps} 손실 {loss.item():.4f} ({time.time() - began:.0f}초)", flush=True)
    pol.eval()
    z = {f"w.{k}": v.cpu().numpy().astype(np.float16) for k, v in pol.model.state_dict().items() if not k.startswith("vae_")}
    z |= {"mid": mid, "half": half, "heads": HEADS, "meta": "{}", **ikprior.fingerprint(q[use], m.geom)}
    # 옮긴 것이 torch 와 같은 답을 내나
    k = np.random.default_rng(0).choice(np.flatnonzero(use), 50)
    with torch.no_grad():
        want = pol.model({"observation.state": Q[k], "observation.environment_state": P[(k + 30).clip(max=len(q) - 1)]})[0]
    net = goaltraj.GoalTraj(z)
    got = np.stack([net.chunk(q[a], T[min(a + 30, len(q) - 1)]) for a in k])
    off = np.degrees(np.abs(got - (want.cpu().numpy() * half + mid)).max())
    print(f"  {what}: numpy 와 torch 의 차 최대 {off:.3f}°", flush=True)
    assert off < 0.3, "numpy 로 옮긴 것이 torch 와 다르다 — LeRobot 의 ACT 가 바뀌었나"
    return z


def pairs(s: dict, T: np.ndarray, use: np.ndarray, n: int, rng) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """시험할 `(지금, 목표)` 번호 — `in_demo` 시연 속 이동, `across` 다른 에피소드의 자세로. 5cm 넘게 떨어진 것만."""
    p, pool = T[:, :3, 3], np.flatnonzero(use)
    end, gone = spans(s["ep"], p)
    far = lambda a, b: np.linalg.norm(p[a] - p[b], axis=1)                             # noqa: E731
    a = rng.choice(pool, 40 * n)
    b = np.minimum(a + rng.integers(15, H + 1, len(a)), end[a])
    ok = (b - a >= 15) & (far(a, b) > 0.05) & (gone[b] - gone[a] <= STRAIGHT * far(a, b) + SLACK_M)
    c, d = rng.choice(pool, (2, 4 * n))
    ok2 = (end[c] != end[d]) & (far(c, d) > 0.05)
    return {"in_demo": (a[ok][:n], b[ok][:n]), "across": (c[ok2][:n], d[ok2][:n])}


_KIT: tuple = ()


def _start(z: dict, prior: Path | None) -> None:
    """일꾼마다 한 번. 모델을 쌍마다 새로 풀면 재는 시간의 대부분이 그것이다."""
    global _KIT
    m = ArmModel.load("piper")
    if prior is not None:
        m = m.with_prior(ikprior.IkPrior(dict(np.load(prior)), m.geom))
    _KIT = m, goaltraj.GoalTraj(z)


def _measure(job) -> list:
    """쌍 하나 — `[demo 로 갔나, 됐나, ms, 끝 mm, 끝 °, 초, 관절 직선 초, 시연과의 손목 거리 demo · joint, 말단 거리 demo · joint]`."""
    q0, goal, demo = job
    m, paths = _KIT
    T = m.fk(goal)
    t = time.perf_counter()
    d = m.plan_to(T, q0, floor_m=None, paths=paths)
    ms = (time.perf_counter() - t) * 1e3
    flat = m.plan_to(T, q0, floor_m=None, shape="joint")
    near = [np.nan] * 4
    if demo is not None and d.ok and flat.ok:
        line = lambda q: K.link_transforms(q, m.geom)[:, :, :3, 3]                     # noqa: E731
        a, b, c = line(d.q), line(flat.q), line(demo)
        near = [_apart(x[:, j], c[:, j]) for j in (4, 6) for x in (a, b)]
    end = m.commandable().pose_gap(d.q[-1], T) if d.ok else (np.nan, np.nan)
    return [d.via == "demo", d.ok, ms, *end, d.seconds, flat.seconds, *near]


def _apart(a: np.ndarray, b: np.ndarray) -> float:
    """두 길이 가장 멀리 떨어진 데 (mm, 하우스도르프)."""
    d = np.linalg.norm(a[:, None] - b[None], axis=2)
    return float(max(d.min(1).max(), d.min(0).max())) * 1000.0


def evaluate(z: dict, s: dict, T: np.ndarray, prior: Path | None = None, n: int = 1000) -> dict:
    """배울 때 뺀 데이터셋에서 길을 내 본다. 속도 상한은 `plan_to` 가 검사하므로 `ok` 가 그것까지 뜻한다.

    `demo` · `ok` 는 비율, `ms` 는 중앙과 p95, `sec` · `wrist_mm` · `tip_mm` 은 중앙값의 [길 모델, 관절 직선].
    """
    q, out = s["q"], {}
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1), mp_context=get_context("spawn"),
                             initializer=_start, initargs=(z, prior)) as ex:
        for name, (a, b) in pairs(s, T, s["held"], n, np.random.default_rng(3)).items():
            jobs = [(q[i], q[k], q[i:k + 1] if name == "in_demo" else None) for i, k in zip(a, b)]
            if not jobs:
                sys.exit("검증할 이동이 없습니다 — 데이터셋을 더 고르세요")
            x = np.array(list(ex.map(_measure, jobs, chunksize=8)), float)
            de = x[:, 0] > 0
            mid = lambda c, k: [round(float(np.nanmedian(x[k, i])), 2) for i in c] if k.any() else None   # noqa: E731
            r = {"n": len(x), "demo": round(float(de.mean()), 4), "ok": round(float(x[:, 1].mean()), 4),
                 "end_mm": round(float(np.nanmax(x[:, 3])), 3), "ms": [round(float(v), 1) for v in np.percentile(x[:, 2], (50, 95))],
                 "sec": mid((5, 6), de)}
            if name == "in_demo":
                r |= {"wrist_mm": mid((7, 8), x[:, 1] > 0), "tip_mm": mid((9, 10), x[:, 1] > 0)}
            out[name] = r
            print(f"  {name}: {json.dumps(r)}", flush=True)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=ik_probe.ROOT)
    ap.add_argument("--out", type=Path, default=goaltraj.path("piper"))
    ap.add_argument("--steps", type=int, default=12000)
    ap.add_argument("--prior", type=Path, help="검증에 쓸 시연 사전 (build_ik_prior --keep 이 남긴 것)")
    ap.add_argument("--request", type=Path, help="고른 데이터셋 (화면이 쓴다)")
    ap.add_argument("--progress", type=Path, help="진행을 남길 폴더")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    import torch

    if not torch.cuda.is_available():
        sys.exit("GPU 가 없습니다 — 길 모델은 GPU 로 배웁니다")
    free = torch.cuda.mem_get_info()[0] / 2**30
    s, names = ik_probe.load(a.root, skip=NOT_DEMOS, **ik_probe.request(a.request))
    on = s["fps"] == goaltraj.FPS
    if not on.all():
        print(f"  {goaltraj.FPS}fps 가 아닌 프레임 {(~on).sum():,}개는 안 쓴다")
        s = {k: v[on] for k, v in s.items()}
    q, ep, held = s["q"], s["ep"], s["held"]
    m = ArmModel.load("piper")
    T = ikprior.flange(q, m.geom)
    rng = np.random.default_rng(0)
    eps = np.unique(ep)
    out10 = np.isin(ep, rng.choice(eps, max(len(eps) // 10, 1), replace=False))
    prog = ik_probe.Progress(a.progress, "path")
    both = free > 2 * NEED_GB
    with ProcessPoolExecutor(1 + both, mp_context=get_context("spawn")) as ex:
        t = time.time()
        got = {k: ex.submit(fit, q, T, ep, u, a.steps, k, prog, None if both else i)
               for i, (k, u) in enumerate((("trial", ~held), ("ship", ~out10)))}
        got = {k: v.result() for k, v in got.items()}
        print(f"배움 {time.time() - t:.0f}초")
    prog = ik_probe.Progress(a.progress, "check")
    prog.at(0, 1)
    meta = {"baked": datetime.date.today().isoformat(), "frames": int((~out10).sum()), "episodes": len(eps),
            "steps": a.steps, "datasets": names}
    meta["held_out"] = evaluate(got["trial"], s, T, a.prior)
    z = {**got["ship"], "meta": json.dumps(meta, ensure_ascii=False)}
    if a.dry_run:
        return
    np.savez_compressed(a.out, **z)
    meta["sha256"] = hashlib.sha256(a.out.read_bytes()).hexdigest()
    a.out.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n")
    print(f"{a.out} — {a.out.stat().st_size / 1e6:.1f}MB")


if __name__ == "__main__":
    main()
