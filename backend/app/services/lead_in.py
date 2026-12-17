"""앞 정지 — 에피소드마다 팔이 움직이기 전의 정지 구간을 재고, `/trim` 에 넘길 범위를 만든다 (feature/idle-trim.md).

자르는 일은 변환기(`lerobot_policy_piper.trim`)가 받은 범위대로 한다. 여기는 **범위를 만드는 규칙 하나**다 —
플러그인 규칙·사람이 고른 구간과 같은 자리에 선다. parquet 의 `action` 만 읽는다(영상·LeRobot 없음).

## 출발의 정의

1. `action` 전 채널(그리퍼 포함)에서 첫 프레임 대비 최대 편차가 `th` 를 넘는 첫 프레임을 찾는다.
2. 거기서 프레임 간 변화(채널 최대)가 `step` 이하인 프레임까지 되감는다 — 움직임이 시작된 프레임(`start`)이다.

`action` 을 쓰는 이유: 학습이 맞추는 값이고, 관측은 지령보다 2프레임 늦고, URDF 없이 된다(SO-101 도 같은 코드).
`th` 를 넘지 않는 에피소드는 **무출발** — 건드리지 않는다("목표가 없으면 가만히" 를 가르치는 시연이다).

## 자르는 양

`max(0, start − keep)` 프레임. 0 이 아닌 이유: 추론은 선 자세에서 시작하므로 첫 프레임이 선 자세여야 하고, 관측이
2프레임 늦으므로 출발 직후 두세 프레임도 "선 자세에서 떠나라" 를 가르친다. 꼬리는 자르지 않는다.

기본값(`th` 3 · `step` 0.3 · `keep` 2)으로 2026-12-01 실측 표(idle-trim.md)가 그대로 나온다 —
`backend/tests/test_lead_in.py` 가 규칙을 고정한다.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

#: 표식(`piper_trim.json` 의 `note`)에 남는 규칙 이름 — 규칙을 바꾸면 올린다
RULE = "lead-in v1"
TH, STEP, KEEP = 3.0, 0.3, 2


def departure(a: np.ndarray, th: float = TH, step: float = STEP) -> int | None:
    """`(T, D)` 지령에서 움직임이 시작된 프레임. 첫 프레임에서 `th` 넘게 벗어나지 않으면 None(무출발)."""
    if len(a) == 0:
        return None
    dev = np.abs(a - a[0]).max(axis=1)
    hit = np.flatnonzero(dev > th)
    if not len(hit):
        return None
    s = int(hit[0])
    d = np.abs(np.diff(a, axis=0)).max(axis=1)        # d[t-1] = t−1 → t 의 변화
    while s > 0 and d[s - 1] > step:
        s -= 1
    return s


def _actions(ds: Path) -> dict[int, np.ndarray]:
    """에피소드 → 프레임 순 `action` `(T, D)`. 파일이 에피소드를 나눠 담아도 모은다."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    parts: dict[int, list[tuple[np.ndarray, np.ndarray]]] = {}
    files = sorted((ds / "data").glob("*/*.parquet"))
    if not files:
        raise FileNotFoundError("data 에 parquet 가 없습니다")
    for f in files:
        # 이미지 특성이 parquet 에 들어 있는 데이터셋도 있다 — 필요한 세 컬럼만 읽는다
        if "action" not in pq.read_schema(f).names:
            raise ValueError("action 이 없는 데이터셋입니다")
        t = pq.read_table(f, columns=["episode_index", "frame_index", "action"])
        col = t.column("action").combine_chunks()
        flat = col.flatten() if pa.types.is_fixed_size_list(col.type) or pa.types.is_list(col.type) else col
        a = np.asarray(flat.to_numpy(zero_copy_only=False), dtype=np.float64).reshape(len(t), -1)
        ep = t.column("episode_index").to_numpy()
        fr = t.column("frame_index").to_numpy()
        for e in np.unique(ep):
            m = ep == e
            parts.setdefault(int(e), []).append((fr[m], a[m]))
    out = {}
    for e, ps in parts.items():
        fr = np.concatenate([p[0] for p in ps])
        a = np.concatenate([p[1] for p in ps])
        out[e] = a[np.argsort(fr, kind="stable")]
    return out


def measure(ds: Path, th: float = TH, step: float = STEP, keep: int = KEEP) -> dict:
    """에피소드별 출발·자를 양 + 요약 + `/trim` 에 그대로 넘길 `ranges`. 아무것도 쓰지 않는다."""
    try:
        fps = float(json.loads((ds / "meta" / "info.json").read_text()).get("fps") or 0) or None
    except (OSError, ValueError):
        fps = None
    acts = _actions(ds)
    rows, ranges, no_start, starts = [], {}, [], []
    for e in sorted(acts):
        a = acts[e]
        n = len(a)
        s = departure(a, th, step)
        cut = 0 if s is None else max(0, s - keep)
        rows.append({"episode": e, "length": n, "start": s, "cut": cut})
        if s is None:
            no_start.append(e)
        else:
            starts.append(s)
        if cut > 0:
            ranges[str(e)] = [cut, n - 1]
    frames = sum(r["length"] for r in rows)
    cut_frames = sum(r["cut"] for r in rows)

    def sec(x: float | None) -> float | None:
        return None if x is None or not fps else round(x / fps, 2)

    return {
        "params": {"th": th, "step": step, "keep": keep, "rule": RULE},
        "fps": fps,
        "episodes_total": len(rows),
        "frames": frames,
        "lead_median_s": sec(float(np.median(starts))) if starts else None,
        "lead_p90_s": sec(float(np.percentile(starts, 90))) if starts else None,
        "lead_pct": round(100 * sum(starts) / max(frames, 1), 2),
        "no_start": no_start,
        "episodes_cut": len(ranges),
        "cut_frames": cut_frames,
        "cut_pct": round(100 * cut_frames / max(frames, 1), 2),
        "ranges": ranges,
        # 표식에 남길 메모 — 언어와 무관한 규칙 표기(화면이 그대로 보여준다)
        "note": f"{RULE} th={th:g} step={step:g} keep={keep}",
        "episodes": rows,
    }
