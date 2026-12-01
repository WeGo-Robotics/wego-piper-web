"""데이터셋·체크포인트의 초기 자세 — 에피소드가 시작하던 관절 위치 (feature/start-pose.md).

추론은 팔을 이 자세로 보내고 시작한다(수집은 남기기만 한다). 값은 **데이터에서 잰다**: 에피소드 첫 프레임
`observation.state` 들이 **가장 많이 모인 무리**의 관절별 중앙값. 명령한 값이 아니라 기록된 값이라 이 기능 전에 찍은 데이터셋에도 있다.

- 데이터셋: `meta/piper_start_pose.json`. 에피소드가 늘거나 줄면(수·프레임 수가 다르면) 다시 잰다.
- 체크포인트: `piper_start_pose.json`. 학습이 끝날 때·추론을 시작할 때·허브에 올릴 때 남긴다. 한 번 남으면
  데이터셋이 없어져도 안다. 찾는 순서는 체크포인트 → 학습 폴더(run 루트) → `train_config.json` 의 데이터셋.

무리를 먼저 고르는 것은, 시작 자리가 두 군데면 전체 중앙값이 아무도 선 적 없는 중간이기 때문이다. 모인 자리가
없으면(`usable` 이 거짓) 보내지 않는다.

⚠ 녹화 프로세스(`wrapper/start_record.py`)가 이 파일을 **경로로** 읽어 쓴다 — 맨 위에서 `app` 을 import 하지 않는다.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

FILE = "piper_start_pose.json"
VERSION = 1
#: 이만큼(정규화 눈금) 안이면 "같은 자리에서 시작했다" — 관절만 보고 그리퍼는 안 본다
AGREE_TOL = 20.0
#: 가장 큰 무리가 이 비율보다 작으면 초기 자세가 없는 데이터셋으로 본다
AGREE_MIN = 0.3

_MOTOR = re.compile(r"^(left_|right_)?(joint[1-6]|gripper)\.pos$")
_ARM = [*(f"joint{i}.pos" for i in range(1, 7)), "gripper.pos"]


def expected_names(bimanual: bool) -> list[str]:
    return [f"{s}_{n}" for s in ("left", "right") for n in _ARM] if bimanual else list(_ARM)


def _info(root: Path) -> dict:
    try:
        return json.loads((root / "meta" / "info.json").read_text())
    except (OSError, ValueError):
        return {}


def _load(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("version") != VERSION or not isinstance(d.get("pose"), dict):
        return None
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in d["pose"].values()):
        return None
    return d


def _save(path: Path, data: dict) -> bool:
    """허브 캐시 스냅샷에는 쓰지 않는다 (`action_space.remember` 와 같은 이유). 못 써도 흐름을 막지 않는다."""
    if "snapshots" in path.parts or not path.parent.is_dir():
        return False
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return True
    except OSError as e:
        logger.warning("초기 자세를 남기지 못했다 (%s): %s", path, e)
        return False


def measure(root: Path) -> dict | None:
    """데이터 파일에서 잰다. 관절 이름이 없거나 에피소드가 없으면 None."""
    import pyarrow.parquet as pq

    info = _info(root)
    names = ((info.get("features") or {}).get("observation.state") or {}).get("names")
    if not isinstance(names, list):
        return None
    cols = [i for i, n in enumerate(names) if isinstance(n, str) and _MOTOR.match(n)]
    if not cols:
        return None
    first: dict[int, np.ndarray] = {}
    for f in sorted((root / "data").rglob("*.parquet")):
        t = pq.read_table(f, columns=["observation.state", "episode_index", "frame_index"])
        idx = np.flatnonzero(t["frame_index"].to_numpy() == 0)
        eps = t["episode_index"].to_numpy()[idx]
        for ep, row in zip(eps, t["observation.state"].take(idx).to_pylist()):
            first[int(ep)] = np.asarray(row, float)[cols]
    rows = [r for r in first.values() if np.isfinite(r).all()]
    if not rows:
        return None
    a = np.stack(rows)
    joint = [k for k, i in enumerate(cols) if "gripper" not in names[i]]

    def far_from(p: np.ndarray) -> np.ndarray:
        return np.abs(a - p)[:, joint].max(axis=1) if joint else np.zeros(len(a))

    seed = max(range(len(a)), key=lambda k: int((far_from(a[k]) <= AGREE_TOL).sum()))
    near = far_from(a[seed]) <= AGREE_TOL
    agree = float(near.mean())
    # lower — 짝수 개여도 두 값의 중간이 아니라 **기록된 값**이다 (그리퍼가 열림·닫힘으로 갈려도)
    med = np.percentile(a[near], 50, axis=0, method="lower")
    far = far_from(med)[near]
    return {
        "version": VERSION,
        "pose": {names[i]: round(float(v), 3) for i, v in zip(cols, med)},
        "episodes": int(info.get("total_episodes") or 0),
        "frames": int(info.get("total_frames") or 0),
        "measured": len(a),
        "spread": round(float(np.median(far)), 2),
        "agree": round(agree, 3),
        "usable": agree >= AGREE_MIN,
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def of_dataset(root: Path | None) -> dict | None:
    """데이터셋의 초기 자세. 사이드카가 지금 데이터와 안 맞으면 다시 재서 남긴다. 못 재면 None."""
    if root is None:
        return None
    path = root / "meta" / FILE
    info, side = _info(root), _load(path)
    if side and (side.get("episodes"), side.get("frames")) == (
            info.get("total_episodes"), info.get("total_frames")):
        return side
    try:
        got = measure(root)
    except Exception as e:      # 깨진 parquet · 쓰는 중인 파일 — 초기 자세가 없다고 시작을 막지 않는다
        logger.warning("초기 자세를 재지 못했다 (%s): %s", root, e)
        return None
    if got:
        _save(path, got)
    return got


def _run_dir(ckpt: Path) -> Path | None:
    """`<run>/checkpoints/<step>/pretrained_model` → `<run>`. 다른 모양이면 None."""
    if ckpt.name == "pretrained_model" and ckpt.parent.parent.name == "checkpoints":
        return ckpt.parents[2]
    return None


def of_checkpoint(ckpt: Path) -> dict | None:
    """체크포인트의 초기 자세 — 표식 → 학습 폴더 → 학습 데이터셋."""
    if got := _load(ckpt / FILE):
        return {**got, "source": "marker"}
    run = _run_dir(ckpt)
    if run and (got := _load(run / FILE)):
        return {**got, "source": "run"}
    from app.services.action_space import train_dataset

    repo_id, ds = train_dataset(ckpt)
    got = of_dataset(ds)
    return {**got, "dataset": repo_id, "source": "dataset"} if got else None


def remember(ckpt: Path, got: dict | None) -> bool:
    """체크포인트에 남긴다. 이미 있으면 그대로 둔다 — 학습한 뒤에 데이터셋이 바뀌었을 수 있다."""
    if not got or (ckpt / FILE).exists():
        return False
    return _save(ckpt / FILE, {k: v for k, v in got.items() if k != "source"})


def leave_in_run(run: Path, dataset_root: Path | None, repo_id: str) -> bool:
    """학습을 시작할 때 run 루트에 — **학습에 쓴 그 데이터**의 자세다."""
    got = of_dataset(dataset_root)
    if not got:
        return False
    run.mkdir(parents=True, exist_ok=True)
    return _save(run / FILE, {**got, "dataset": repo_id})


def stamp_run(run: Path) -> int:
    """run 의 체크포인트 전부에 남긴다 (학습이 끝났을 때). 남긴 개수."""
    got = _load(run / FILE)
    if not got:
        return 0
    return sum(remember(p, got) for p in sorted(run.glob("checkpoints/*/pretrained_model"))
               if not p.parent.is_symlink())


def homes_of_args(args: list[str]) -> dict[str, dict[str, dict[str, float]]]:
    """추론 인자 → 정책 이름마다 원위치+리셋이 가는 자리 `{이름: {iface: {joint1..6, gripper}}}`.

    실제로 도는 인자에서 읽는다 — 사람이 CLI 에서 `--start-pose` 를 지웠으면 여기도 없다. 플러그인이 이 값으로
    복귀를 판정한다(`GET /api/models/inference/policy` 의 `reset_pose`). 없는 이름은 기본 파킹 자세다.
    """
    def flag(name: str) -> str:
        for i, a in enumerate(args):
            if a == name and i + 1 < len(args):
                return args[i + 1]
            if a.startswith(name + "="):
                return a.split("=", 1)[1]
        return ""

    ports = [p.strip() for p in flag("--robot-ports").split(",") if p.strip()]
    ports = ports[:2] if len(ports) >= 2 else [flag("--robot-port")]
    prefixes = ("left_", "right_") if len(ports) == 2 else ("",)

    def per_arm(pose: dict) -> dict[str, dict[str, float]]:
        return {port: {k[len(p):].removesuffix(".pos"): float(v) for k, v in pose.items() if k.startswith(p)}
                for port, p in zip(ports, prefixes)}

    out = {}
    try:
        if pose := json.loads(flag("--start-pose") or "null"):
            out[flag("--policy-name") or "main"] = per_arm(pose)
        for x in json.loads(flag("--extra-policies") or "[]"):
            if x.get("start_pose"):
                out[x["name"]] = per_arm(x["start_pose"])
    except (ValueError, AttributeError, TypeError, KeyError) as e:   # 손으로 고친 인자 — wrapper 가 거절한다
        logger.warning("인자의 초기 자세를 못 읽었다: %s", e)
        return {}
    return out


def for_robot(got: dict | None, *, bimanual: bool) -> tuple[dict[str, float] | None, str]:
    """(팔에 보낼 자세, 못 보내는 이유). 이유가 비고 자세도 없으면 기록 자체가 없는 것이다."""
    if not got:
        return None, ""
    if not got.get("usable"):
        return None, ("에피소드마다 시작 자세가 달라 초기 자세로 쓸 수 없습니다 — "
                      "기본 파킹 자세에서 시작합니다")
    pose = {n: v for n, v in got["pose"].items() if _MOTOR.match(n)}
    names = expected_names(bimanual)
    if set(pose) != set(names):
        return None, "기록된 초기 자세의 관절이 지금 로봇과 다릅니다 — 기본 파킹 자세에서 시작합니다"
    return {n: min(100.0, max(0.0 if "gripper" in n else -100.0, float(pose[n]))) for n in names}, ""
