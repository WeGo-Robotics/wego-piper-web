"""프레임 자르기 — 에피소드마다 **남길 프레임 범위**를 받아 그 밖을 잘라 낸 사본 (feature/idle-trim.md).

    python -m lerobot_policy_piper.trim wego-hansu/apple --ranges '{"0": [12, 340], "3": [5, 290]}'
    → ~/.cache/huggingface/lerobot/wego-hansu/apple_trim

## 범위를 받는다 — 어디를 자를지는 부르는 쪽이 정한다

`{에피소드: [남길 첫 프레임, 남길 마지막 프레임]}` — 원본의 `frame_index`, 양끝 포함. 적지 않은 에피소드는
통째로 남는다. 범위는 **한 덩어리**다. 중간을 빼면 영상을 다시 만들어야 해서 하지 않는다. 에피소드를 통째로
빼는 것은 `/edit` 의 `delete_episodes` 다. 앞 정지 자동 자르기(idle-trim 의 출발 정의)나 플러그인의 규칙
(episode-trim)은 이 범위를 **만드는** 쪽이고, 이 변환기는 받은 범위를 그대로 자른다.

## 영상은 다시 만들지 않는다

v3 는 에피소드마다 영상 안의 시작·끝 시각(`videos/<cam>/from_timestamp`·`to_timestamp`)을 표에 적고, 로더는
`from_timestamp + timestamp` 로 프레임을 찾는다. 남는 프레임이 한 덩어리면 그 시각만 옮기면 된다 — 영상은
링크하고, 남은 프레임은 원본과 픽셀까지 같다.

## 바꾸는 것

| 파일 | 무엇을 |
|---|---|
| `data/**/*.parquet` | 행 삭제. `frame_index`·`timestamp` 는 에피소드마다 0부터, `index` 는 전체 연속으로 다시 매긴다. 파일 나눔은 그대로 |
| `meta/episodes` | `length` · `dataset_from/to_index` · 영상 시각 · 수치 특성의 에피소드 통계 |
| `meta/info.json` · `stats.json` | `total_frames`, 수치 특성 통계 재집계. **영상 통계는 원본 그대로**(근사 — 빠지는 것은 정지 장면이다) |
| `meta/phase_labels.json` | 구간을 남긴 범위로 잘라 당긴다(사람이 고친 라벨을 살린다) |
| `meta/phase_signals.parquet` | 버린다 — 페이즈 분석이 다시 계산한다 |
| `meta/piper_trim.json` | 표식: 원본 · 에피소드별 남긴 범위 · 합계 · 누가 · 메모 |

나머지 `meta/` 사이드카(카메라·시나리오·메모·시작 자세 …)는 그대로 따라간다. 시작 자세는 프레임 수가 바뀌어
게이트웨이가 다시 잰다(app/services/start_pose.py).

## 받지 않는 것

델타·목표·구운 사본 — 델타의 첫 프레임(`a[0] − s[0]`)과 목표 라벨이 첫 프레임에 묶여 있다.
순서는 **자르기 → 델타 → 목표 → 굽기**다.

## 스스로 검증한다 — 어긋나면 사본을 지운다

1. 에피소드 전수: 사본의 `action`·`observation.state` 가 원본의 `[first:last+1]` 과 같고, `frame_index` 가 0부터 잇는다
2. LeRobot 로더로 열어(`video_backend()` — 셸은 PyAV, 이미지는 torchcodec), 자른 에피소드 셋의 첫·끝 프레임이 원본의 그
   프레임과 같은 영상 픽셀인지 본다. `from_timestamp` 를 잘못 옮기면 여기서 걸린다
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .bake import LEGACY_META_FILES as BAKE_LEGACY_META_FILES
from .bake import META_FILE as BAKE_META_FILE
from .bake import STATS_KEYS, _link_or_copy, default_output, repo_id_of, resolve_dataset
from .delta import META_FILE as DELTA_META_FILE
from .target import META_FILE as TARGET_META_FILE

META_FILE = "piper_trim.json"
SUFFIX = "_trim"
VERSION = 1
ACTION, STATE = "action", "observation.state"
LABELS_FILE, SIGNALS_FILE = "phase_labels.json", "phase_signals.parquet"
#: 이 파일이 있으면 받지 않는다 — 첫 프레임에 묶인 값이 있는 사본
REFUSE = {DELTA_META_FILE: "델타 사본", TARGET_META_FILE: "목표 사본", BAKE_META_FILE: "구운 사본",
          **{n: "구운 사본" for n in BAKE_LEGACY_META_FILES}}
#: 다시 쓰거나 버리는 meta — 나머지는 그대로 복사한다
REWRITTEN = {"episodes", "info.json", "stats.json", LABELS_FILE, SIGNALS_FILE, META_FILE}
NOT_NUMERIC = ("video", "image", "string")
#: 픽셀 검증 — 자른 에피소드 중 몇 개를 여나 (첫·가운데·끝)
VERIFY_EPISODES = 3


# ── 범위 ───────────────────────────────────────────────────────────────

def parse_ranges(raw) -> dict[int, tuple[int, int]]:
    """`{"3": [5, 290]}` → `{3: (5, 290)}`. 모양만 본다 — 에피소드 길이는 `plan` 이 본다."""
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise ValueError("범위는 {에피소드: [첫 프레임, 마지막 프레임]} 이어야 한다")
    out: dict[int, tuple[int, int]] = {}
    for k, v in raw.items():
        try:
            ep = int(k)
            first, last = (int(x) for x in v)
        except (TypeError, ValueError):
            raise ValueError(f"에피소드 {k}: 범위는 [첫 프레임, 마지막 프레임] 정수 둘이어야 한다 (받은 것: {v!r})") from None
        if ep < 0 or first < 0 or last < first:
            raise ValueError(f"에피소드 {k}: 범위가 맞지 않다 [{first}, {last}] — 0 ≤ 첫 프레임 ≤ 마지막 프레임")
        out[ep] = (first, last)
    if not out:
        raise ValueError("자를 에피소드가 없다")
    return out


def _episode_lengths(src: Path) -> dict[int, int]:
    lengths: dict[int, int] = {}
    for f in sorted((src / "meta" / "episodes").glob("*/*.parquet")):
        t = pq.read_table(f, columns=["episode_index", "length"])
        for e, n in zip(t.column("episode_index").to_pylist(), t.column("length").to_pylist()):
            lengths[int(e)] = int(n)
    return lengths


def plan(src: Path, ranges: dict[int, tuple[int, int]]) -> dict:
    """범위를 원본 에피소드 표에 대 본다 — 아무것도 쓰지 않는다 (`--dry-run` 의 출력)."""
    lengths = _episode_lengths(src)
    if not lengths:
        raise FileNotFoundError(f"meta/episodes 가 비었다: {src}")
    bad = [f"{e}(없음)" for e in ranges if e not in lengths]
    bad += [f"{e}(마지막 {last} ≥ 길이 {lengths[e]})" for e, (_, last) in ranges.items()
            if e in lengths and last >= lengths[e]]
    if bad:
        raise ValueError(f"범위가 에피소드 밖이다: {', '.join(bad)}")
    eps = {}
    for e, (first, last) in sorted(ranges.items()):
        n = lengths[e]
        eps[e] = {"first": first, "last": last, "before": n, "after": last - first + 1,
                  "lead_cut": first, "tail_cut": n - 1 - last}
    before = sum(lengths.values())
    after = before - sum(v["before"] - v["after"] for v in eps.values())
    return {"episodes_total": len(lengths), "episodes_trimmed": len(eps), "frames_before": before,
            "frames_after": after, "removed_pct": round(100 * (before - after) / max(before, 1), 2), "episodes": eps}


# ── 변환 ───────────────────────────────────────────────────────────────

def _column(table: pa.Table, name: str) -> np.ndarray:
    """fixed_size_list 컬럼 → `(N, D)`, 스칼라 컬럼 → `(N,)`."""
    col = table.column(name).combine_chunks()
    if pa.types.is_fixed_size_list(col.type) or pa.types.is_list(col.type):
        width = col.type.list_size if pa.types.is_fixed_size_list(col.type) else len(col[0])
        return np.asarray(col.flatten().to_numpy(zero_copy_only=False)).reshape(len(table), width)
    return col.to_numpy(zero_copy_only=False)


def _replace(table: pa.Table, name: str, values) -> pa.Table:
    """같은 arrow 타입으로 컬럼을 바꿔 끼운다 — 타입이 바뀌면 로더가 옛 feature 로 읽는다."""
    i = table.schema.get_field_index(name)
    field = table.schema.field(i)
    return table.set_column(i, field, pa.array(values, type=field.type))


def convert(src: Path, dst: Path, ranges: dict[int, tuple[int, int]], *, force: bool = False,
            verify: bool = True, note: str = "", by: str = "", log=print) -> dict:
    meta = src / "meta"
    for name, what in REFUSE.items():
        if (meta / name).is_file():
            raise ValueError(f"{what}은 자르지 않는다 — 원본을 자른 뒤 그 사본으로 만든다 (자르기 → 델타 → 목표 → 굽기)")
    info = json.loads((meta / "info.json").read_text())
    if not str(info.get("codebase_version", "")).startswith("v3"):
        raise ValueError(f"LeRobot v3 데이터셋만 자른다 (이 데이터셋: {info.get('codebase_version')})")
    if dst.exists():
        if not force:
            raise FileExistsError(f"{dst} 가 이미 있다 — 덮어쓰려면 --force")
        if not (dst / "meta" / META_FILE).is_file():
            # 우리가 만든 게 아닌 디렉터리는 --force 로도 안 지운다
            raise FileExistsError(f"{dst} 는 자르기 결과물이 아니다 ({META_FILE} 없음) — 손으로 확인한다")
        shutil.rmtree(dst)

    summary = plan(src, ranges)
    try:
        _write(src, dst, info, ranges)
        marker = {"version": VERSION, "source": str(src), "source_repo_id": repo_id_of(src),
                  "made_at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": by, "note": note,
                  **{k: summary[k] for k in ("episodes_total", "episodes_trimmed", "frames_before",
                                             "frames_after", "removed_pct")},
                  "episodes": {str(e): v for e, v in summary["episodes"].items()}}
        (dst / "meta" / META_FILE).write_text(json.dumps(marker, indent=1, ensure_ascii=False) + "\n")
        _check_tables(src, dst, ranges)
        if verify:
            _verify_loader(src, dst, ranges, log)
    except BaseException:
        shutil.rmtree(dst, ignore_errors=True)
        raise

    log(f"잘랐다 → {dst}")
    log(f"  에피소드 {summary['episodes_trimmed']}/{summary['episodes_total']}개, "
        f"프레임 {summary['frames_before']} → {summary['frames_after']} (−{summary['removed_pct']}%)")
    return summary


def _write(src: Path, dst: Path, info: dict, ranges: dict[int, tuple[int, int]]) -> None:
    from lerobot.datasets.compute_stats import aggregate_stats, compute_episode_stats
    from lerobot.datasets.utils import serialize_dict

    fps = float(info["fps"])
    feats = info["features"]
    numeric = [k for k, f in feats.items() if f.get("dtype") not in NOT_NUMERIC]
    cams = [k for k, f in feats.items() if f.get("dtype") == "video"]

    # ── data — 남길 행만, 번호를 다시 매긴다. 파일 나눔은 원본 그대로 (로더의 행 순서 = 파일 이름순) ──
    files = sorted((src / "data").glob("*/*.parquet"))
    if not files:
        raise FileNotFoundError(f"data 에 parquet 가 없다: {src}")
    shift: dict[int, float] = {}            # 에피소드 → 남긴 첫 프레임의 원본 timestamp
    kept_tables: list[pa.Table] = []
    for f in files:
        t = pq.read_table(f)
        ep = t.column("episode_index").to_numpy()
        fr = t.column("frame_index").to_numpy()
        keep = np.ones(len(t), dtype=bool)
        for e, (first, last) in ranges.items():
            m = ep == e
            keep[m] = (fr[m] >= first) & (fr[m] <= last)
        t = t.filter(pa.array(keep))
        kept_tables.append(t)
    index_base = 0
    ts_all = [t.column("timestamp").to_numpy().astype(np.float64) for t in kept_tables]
    # 남긴 첫 프레임의 timestamp — 영상 시각을 이만큼 민다. `first / fps` 로 짐작하지 않고 원본 값을 쓴다
    for t, ts in zip(kept_tables, ts_all):
        ep = t.column("episode_index").to_numpy()
        fr = t.column("frame_index").to_numpy()
        for e, (first, _) in ranges.items():
            hit = np.flatnonzero((ep == e) & (fr == first))
            if len(hit):
                shift[e] = float(ts[hit[0]])
    missing = [e for e in ranges if e not in shift]
    if missing:
        raise ValueError(f"남길 첫 프레임이 data 에 없다: 에피소드 {missing}")

    bounds: dict[int, list[int]] = {}        # 에피소드 → [새 첫 index, 새 끝 index(제외)]
    rows_of: dict[int, dict[str, list]] = {}  # 에피소드 → 수치 특성 값 (통계용)
    for f, t, ts in zip(files, kept_tables, ts_all):
        n = len(t)
        ep = t.column("episode_index").to_numpy()
        fr = t.column("frame_index").to_numpy().astype(np.int64)
        new_fr, new_ts = fr.copy(), ts.copy()
        for e, (first, _) in ranges.items():
            m = ep == e
            new_fr[m] = fr[m] - first
            new_ts[m] = ts[m] - shift[e]
        new_index = np.arange(index_base, index_base + n, dtype=np.int64)
        index_base += n
        t = _replace(t, "frame_index", new_fr.tolist())
        t = _replace(t, "timestamp", new_ts.astype(np.float32).tolist())
        t = _replace(t, "index", new_index.tolist())
        cols = {k: _column(t, k) for k in numeric if k in t.column_names}      # 번호를 고친 뒤의 값으로 통계를 낸다
        for e in np.unique(ep):
            rows = np.flatnonzero(ep == e)
            b = bounds.setdefault(int(e), [int(new_index[rows[0]]), 0])
            b[1] = int(new_index[rows[-1]]) + 1
            vals = rows_of.setdefault(int(e), {k: [] for k in cols})
            for k, v in cols.items():
                vals[k].append(v[rows])
        out = dst / "data" / f.relative_to(src / "data")
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(t, out)

    # ── 에피소드 통계 — LeRobot 의 계산 함수 그대로 (학습 정규화가 같은 방식으로 읽는다) ──
    ep_stats: dict[int, dict[str, Any]] = {}
    for e, vals in rows_of.items():
        data: dict[str, Any] = {k: np.concatenate(v) for k, v in vals.items() if v}
        ep_stats[e] = compute_episode_stats(data, {k: feats[k] for k in data})

    # ── meta — 다시 쓰는 것 빼고 그대로 복사 ──
    (dst / "meta").mkdir(parents=True, exist_ok=True)
    for p in (src / "meta").iterdir():
        if p.name in REWRITTEN:
            continue
        if p.is_dir():
            shutil.copytree(p, dst / "meta" / p.name)
        else:
            shutil.copy2(p, dst / "meta" / p.name)

    for f in sorted((src / "meta" / "episodes").glob("*/*.parquet")):
        t = pq.read_table(f)
        order = [int(i) for i in t.column("episode_index").to_pylist()]
        lengths = [bounds[i][1] - bounds[i][0] for i in order]
        t = _replace(t, "length", lengths)
        t = _replace(t, "dataset_from_index", [bounds[i][0] for i in order])
        t = _replace(t, "dataset_to_index", [bounds[i][1] for i in order])
        for c in cams:
            col_from, col_to = f"videos/{c}/from_timestamp", f"videos/{c}/to_timestamp"
            if col_from not in t.column_names:
                continue
            f0 = [float(x) + shift.get(i, 0.0) for x, i in zip(t.column(col_from).to_pylist(), order)]
            t = _replace(t, col_from, f0)
            if col_to in t.column_names:
                old_to = t.column(col_to).to_pylist()
                t = _replace(t, col_to, [x + n / fps if i in ranges else float(o)
                                         for x, n, i, o in zip(f0, lengths, order, old_to)])
        for k in numeric:
            for sk in STATS_KEYS:
                col = f"stats/{k}/{sk}"
                if col not in t.column_names or not all(k in ep_stats[i] for i in order):
                    continue
                typ = t.schema.field(col).type
                listy = pa.types.is_list(typ) or pa.types.is_fixed_size_list(typ)
                vals = [np.asarray(ep_stats[i][k][sk]).reshape(-1) for i in order]
                t = _replace(t, col, [v.tolist() if listy else v[0].item() for v in vals])
        out = dst / "meta" / "episodes" / f.relative_to(src / "meta" / "episodes")
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(t, out)

    # ── 전체 통계 — 수치 특성만 다시 모은다. 영상 통계는 원본 그대로(근사) ──
    stats = json.loads((src / "meta" / "stats.json").read_text())
    agg: dict[str, Any] = serialize_dict(dict(aggregate_stats(list(ep_stats.values()))))
    for k in numeric:
        if k in agg:
            stats[k] = agg[k]
    (dst / "meta" / "stats.json").write_text(json.dumps(stats, indent=4) + "\n")

    info = dict(info)
    info["total_frames"] = int(index_base)
    (dst / "meta" / "info.json").write_text(json.dumps(info, indent=4) + "\n")

    # ── 페이즈 라벨 — 남긴 범위로 잘라 당긴다. 신호는 버린다(다시 계산된다) ──
    labels = src / "meta" / LABELS_FILE
    if labels.is_file():
        data = json.loads(labels.read_text())
        for key, rec in (data.get("episodes") or {}).items():
            if int(key) in ranges and isinstance(rec, dict):
                first, last = ranges[int(key)]
                rec["segments"] = shift_segments(rec.get("segments") or [], first, last)
                rec["frames"] = last - first + 1
        (dst / "meta" / LABELS_FILE).write_text(json.dumps(data, ensure_ascii=False))

    # ── 영상 — 내용이 같으니 링크. images/(녹화 캐시)는 데이터셋의 일부가 아니다 ──
    for f in sorted((src / "videos").rglob("*")) if (src / "videos").is_dir() else []:
        if f.is_file():
            _link_or_copy(f, dst / "videos" / f.relative_to(src / "videos"))


def shift_segments(segments: list, first: int, last: int) -> list:
    """`[[start, end(포함), code], ...]` 를 `[first, last]` 로 잘라 0부터 당긴다. 겹치지 않는 구간은 빠진다."""
    out = []
    for seg in segments:
        s, e, *rest = seg
        s2, e2 = max(int(s), first), min(int(e), last)
        if s2 <= e2:
            out.append([s2 - first, e2 - first, *rest])
    return out


# ── 검증 ───────────────────────────────────────────────────────────────

def _frames(root: Path) -> dict[int, dict[str, np.ndarray]]:
    """에피소드 → 프레임 순 `action`·`observation.state`·`frame_index`."""
    out: dict[int, dict[str, list]] = {}
    for f in sorted((root / "data").glob("*/*.parquet")):
        t = pq.read_table(f)
        ep = t.column("episode_index").to_numpy()
        fr = t.column("frame_index").to_numpy()
        cols = {k: _column(t, k) for k in (ACTION, STATE) if k in t.column_names}
        for e in np.unique(ep):
            rows = np.flatnonzero(ep == e)
            d = out.setdefault(int(e), {"frame_index": [], **{k: [] for k in cols}})
            d["frame_index"].append(fr[rows])
            for k, v in cols.items():
                d[k].append(v[rows])
    res = {}
    for e, d in out.items():
        cat = {k: np.concatenate(v) for k, v in d.items()}
        order = np.argsort(cat["frame_index"], kind="stable")
        res[e] = {k: v[order] for k, v in cat.items()}
    return res


def _check_tables(src: Path, dst: Path, ranges: dict[int, tuple[int, int]]) -> None:
    """에피소드 전수 — 남긴 값이 원본의 그 구간과 같은가, 번호가 0부터 잇는가, 표가 서로 맞는가."""
    a, b = _frames(src), _frames(dst)
    if set(a) != set(b):
        raise RuntimeError(f"에피소드가 달라졌다: {sorted(set(a) ^ set(b))}")
    lengths = _episode_lengths(dst)
    for e in a:
        first, last = ranges.get(e, (0, len(a[e]["frame_index"]) - 1))
        n = last - first + 1
        if not np.array_equal(b[e]["frame_index"], np.arange(n)):
            raise RuntimeError(f"에피소드 {e}: frame_index 가 0..{n - 1} 이 아니다")
        if lengths.get(e) != n:
            raise RuntimeError(f"에피소드 {e}: 에피소드 표의 length {lengths.get(e)} ≠ {n}")
        for k in (ACTION, STATE):
            if k in a[e] and not np.array_equal(a[e][k][first:last + 1], b[e][k]):
                raise RuntimeError(f"에피소드 {e}: {k} 가 원본의 [{first}:{last + 1}] 과 다르다")


def video_backend() -> str:
    """로더 검증이 영상을 읽을 길. 두 곳에서 서로 반대 길만 된다:

    - 이미지(torchvision 0.26): `torchvision.io.VideoReader` 가 **없다** — LeRobot 의 `pyav` 는
      그걸 부르므로 `AttributeError` 로 죽는다. torchcodec 은 된다(NPP 를 깔아 둠).
    - 개발 셸(miniconda, torchvision 0.25): torchcodec 은 import 는 되지만 첫 디코딩에서
      `libavutil.so.60` 을 못 찾아 죽는다. PyAV 는 된다.

    그래서 torchcodec 을 미리 떠보지 않고(import 만으로는 못 가린다) VideoReader 가 있는지로 고른다.
    """
    import torchvision.io

    return "pyav" if hasattr(torchvision.io, "VideoReader") else "torchcodec"


def _verify_loader(src: Path, dst: Path, ranges: dict[int, tuple[int, int]], log=print) -> None:
    """LeRobot 로더로 실제 연다 — 자른 에피소드의 첫·끝 프레임이 원본의 그 프레임과 같은가 (영상 픽셀까지)."""
    import torch
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    backend = video_backend()
    a = LeRobotDataset(repo_id_of(src), root=src, video_backend=backend)
    b = LeRobotDataset(f"{dst.parent.name}/{dst.name}", root=dst, video_backend=backend)
    cams = [k for k, f in a.meta.features.items() if f.get("dtype") == "video"]
    eps = sorted(ranges)
    pick = sorted({eps[0], eps[len(eps) // 2], eps[-1]})[:VERIFY_EPISODES]
    checked = 0
    for e in pick:
        first, last = ranges[e]
        a0 = int(a.meta.episodes[e]["dataset_from_index"])
        b0 = int(b.meta.episodes[e]["dataset_from_index"])
        for j in sorted({0, last - first}):
            x, y = a[a0 + first + j], b[b0 + j]
            for k in (ACTION, STATE, *cams):
                if k in x and not torch.equal(x[k], y[k]):
                    raise RuntimeError(f"에피소드 {e} 프레임 {j}: {k} 가 원본의 프레임 {first + j} 와 다르다"
                                       + (" — 영상 시각(from_timestamp)이 어긋났다" if k in cams else ""))
            checked += 1
    log(f"  verify: 에피소드 {pick} 의 {checked} 프레임이 원본과 같다 (영상 {len(cams)}개)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("dataset", help="경로 또는 org/name (LeRobot 캐시)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--ranges", help='{"에피소드": [첫 프레임, 마지막 프레임]} JSON (원본 frame_index, 양끝 포함)')
    g.add_argument("--ranges-file", help="같은 JSON 을 담은 파일")
    ap.add_argument("--out", help=f"출력 디렉터리. 기본 LeRobot 캐시의 <org>/<이름>{SUFFIX}")
    ap.add_argument("--force", action="store_true", help="이전 자르기 결과물이면 지우고 다시 만든다")
    ap.add_argument("--dry-run", action="store_true", help="쓰지 않고 에피소드별 자를 양만 낸다(JSON)")
    ap.add_argument("--no-verify", action="store_true", help="LeRobot 로더 검증(영상 픽셀) 생략 — 표 검증은 늘 한다")
    ap.add_argument("--note", default="", help="표식에 남길 메모 (규칙·근거)")
    ap.add_argument("--by", default="", help="누가 잘랐나 (화면·플러그인 이름)")
    args = ap.parse_args(argv)

    try:
        src = resolve_dataset(args.dataset)
        ranges = parse_ranges(Path(args.ranges_file).read_text() if args.ranges_file else args.ranges)
        if args.dry_run:
            print(json.dumps(plan(src, ranges), ensure_ascii=False, indent=1))
            return 0
        dst = Path(args.out).expanduser().resolve() if args.out else default_output(src, SUFFIX)
        convert(src, dst, ranges, force=args.force, verify=not args.no_verify, note=args.note, by=args.by)
    except (FileNotFoundError, FileExistsError, ValueError, RuntimeError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
