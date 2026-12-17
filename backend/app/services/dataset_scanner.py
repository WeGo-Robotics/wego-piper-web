"""
로컬 데이터셋 스캔.
1. HuggingFace Hub 캐시: datasets--org--name/snapshots/hash/
2. LeRobot 캐시: org/name/ (meta/info.json 직접 포함)
"""

import hashlib
import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.core.hf_layout import (
    dirname_from_repo_id,
    latest_snapshot,
    repo_id_from_dirname,
    resolve_info_json,
)

logger = logging.getLogger(__name__)


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def _notes(root: Path) -> dict:
    """이름·설명 사이드카 (meta/piper_notes.json). LeRobot 구조에 그 자리가
    없어서 옆에 둔다 — notes_sidecar 참고."""
    from app.services.notes_sidecar import read_notes

    return read_notes(root, kind="dataset")


def _scene(root: Path) -> dict | None:
    """가상환경 사이드카 (meta/piper_scene.json). 실기 데이터셋에는 없다 —
    **어느 세계에서 모았는가**가 시뮬 데이터의 일부라서 남긴다 (sim_scenes.write_sidecar)."""
    from app.services.sim_scenes import read_sidecar

    sc = read_sidecar(root)
    return {"id": sc.get("id", ""), "name": sc.get("name", ""),
            "objects": len(sc.get("objects") or [])} if sc else None


def _scenario(root: Path) -> dict | None:
    """시나리오 결과 요약 (meta/piper_scenario_log.jsonl) — 목록의 `미결 N` 배지.
    미결 실패를 아무도 안 정한 채 학습되면 표시한 의미가 없다 (scenario-designer §8-3)."""
    from app.services.scenario.sidecar import summary

    return summary(root)


def _parse_meta(meta_path: Path) -> dict:
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text())
    except Exception:
        return {}






def _created_at(root: Path, *markers: Path) -> str:
    """"만든 날짜". 디렉토리 mtime 은 마지막 수정이라 에피소드를 추가할 때마다
    앞으로 밀린다 — 만든 날짜가 아니다. 파일시스템 생성시각(statx birthtime,
    ext4 지원)을 먼저 보고, 없으면 만들 때 생기는 표식 파일(info.json 등)의
    mtime 중 가장 이른 것, 그것도 없으면 디렉토리 mtime."""
    cands: list[float] = []
    try:
        cands.append(float(root.stat().st_birthtime))      # Linux ≥ py3.12 + statx
    except (AttributeError, OSError):
        pass
    for m in markers:
        try:
            cands.append(m.stat().st_mtime)
        except OSError:
            pass
    # ⚠ 디렉토리 mtime 은 **항상** 후보다 — 폴백이 아니다. 표식 파일은 디렉토리의
    #   마지막 항목 변경보다 뒤에 써질 수 있어(meta/ 생성 → info.json 기록),
    #   birthtime 이 없는 파일시스템에서는 "만든 날짜 > 수정 날짜"가 나온다
    #   (테스트에서 138µs 로 잡혔다). 만든 날짜는 어떤 시각보다도 이르다.
    cands.append(root.stat().st_mtime)
    return datetime.fromtimestamp(min(cands)).isoformat()


def _scan_hub_datasets(datasets_dir: Path) -> list[dict]:
    """HuggingFace Hub 캐시 스캔 (datasets--org--name/snapshots/hash/)."""
    if not datasets_dir.exists():
        return []
    results = []
    for candidate in datasets_dir.iterdir():
        if not candidate.is_dir():
            continue
        repo_id = repo_id_from_dirname(candidate.name, "datasets")
        if not repo_id:
            continue
        snapshot = latest_snapshot(candidate)
        if not snapshot:
            continue
        info_path = resolve_info_json(snapshot)
        if not info_path:
            continue
        meta = _parse_meta(info_path)
        stat = snapshot.stat()
        results.append({
            "id": repo_id,
            "path": str(snapshot),
            "source": "hub",
            "total_episodes": meta.get("total_episodes", 0),
            "total_frames": meta.get("total_frames", 0),
            "fps": meta.get("fps"),
            "features": meta.get("features", {}),
            "size_bytes": _dir_size(snapshot),
            "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
            "created": _created_at(snapshot, info_path),
            # 허브에서 받은 것도 구운 사본·델타 사본일 수 있다 (사본을 올렸다 받은 경우). 예전엔 LeRobot 캐시에만
            # 붙여서, 허브 쪽 구운 사본은 편집기의 읽기 전용 잠금도 [델타 변환] 버튼 숨김도 안 걸렸다
            "baked": baked_info(snapshot),
            "delta": delta_info(snapshot),
            "trim": trim_info(snapshot),
            "notes": _notes(snapshot),
            "scene": _scene(snapshot),
            # 허브로 받은 것도 사이드카가 같이 온다 — 보낸 쪽의 미결이 여기서도 보여야 한다
            "scenario": _scenario(snapshot),
        })
    return results


def _scan_lerobot_datasets(lerobot_dir: Path) -> list[dict]:
    """LeRobot 캐시 스캔 (org/name/ — meta/info.json 직접 포함)."""
    if not lerobot_dir.exists():
        return []
    results = []
    for org_dir in lerobot_dir.iterdir():
        if not org_dir.is_dir():
            continue
        for ds_dir in org_dir.iterdir():
            if not ds_dir.is_dir():
                continue
            info_path = resolve_info_json(ds_dir)
            if not info_path:
                continue
            repo_id = f"{org_dir.name}/{ds_dir.name}"
            meta = _parse_meta(info_path)
            stat = ds_dir.stat()
            results.append({
                "id": repo_id,
                "path": str(ds_dir),
                "source": "lerobot",
                "total_episodes": meta.get("total_episodes", 0),
                "total_frames": meta.get("total_frames", 0),
                "fps": meta.get("fps"),
                "features": meta.get("features", {}),
                "size_bytes": _dir_size(ds_dir),
                "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(),
                "created": _created_at(ds_dir, info_path),
                "baked": baked_info(ds_dir),
                "delta": delta_info(ds_dir),
                "trim": trim_info(ds_dir),
                "notes": _notes(ds_dir),
                "scene": _scene(ds_dir),
                "scenario": _scenario(ds_dir),
            })
    return results


# 굽기(`lerobot_policy_piper.bake`)가 사본에 남기는 표식. 뒤의 것은 이름을 바꾸기 전(ACT-Aux)
# 굽기가 남긴 것이다 — 그 사본도 구운 사본이다. 백엔드는 정책 패키지를 import 하지 않으므로
# 이름을 여기 다시 적는다 (backend/tests/test_custom_policies_contract.py 가 대조).
BAKE_META_FILES = ("stage_bake.json", "act_aux.json")


#: 프레임 자르기(`lerobot_policy_piper.trim`)가 사본에 남기는 표식 — 이름은 변환기와 같아야 한다
#: (backend/tests/test_dataset_trim.py 가 대조)
TRIM_META_FILE = "piper_trim.json"


def trim_info(ds_path: Path, full: bool = False) -> dict | None:
    """프레임을 잘라 낸 사본이면 그 근거 (feature/idle-trim.md). 원본이면 None.

    목록에는 요약만 싣는다 — 에피소드별 범위(`episodes`)는 에피소드 수만큼 커서 상세(`full`)에만.
    """
    p = ds_path / "meta" / TRIM_META_FILE
    if not p.is_file():
        return None
    try:
        meta = json.loads(p.read_text())
    except Exception:
        return {"source": None, "broken": True}
    out = {k: meta.get(k) for k in ("source_repo_id", "frames_before", "frames_after", "removed_pct",
                                    "episodes_trimmed", "episodes_total", "by", "note", "made_at")}
    out["source"] = out.pop("source_repo_id")
    if full:
        out["episodes"] = meta.get("episodes") or {}
    return out


def episode_lengths(ds_path: Path) -> dict[int, int]:
    """에피소드 → 프레임 수 (에피소드 표의 `length`). 읽지 못하면 빈 dict."""
    rows = _read_meta_table(ds_path / "meta" / "episodes.jsonl", ds_path / "meta" / "episodes")
    out = {}
    for r in rows:
        ep = r.get("episode_index", r.get("index"))
        if ep is None:
            continue
        try:
            out[int(ep)] = int(r["length"])
        except (KeyError, TypeError, ValueError):
            continue
    return out


def delta_info(ds_path: Path) -> dict | None:
    """델타로 바꾼 사본이면 그 근거 (feature/act-delta.md). 원본이면 None.

    이 데이터셋으로 학습한 체크포인트는 추론이 절대로 되돌린다 — 화면이 사본을 구분해 보여준다.
    """
    from app.services.action_space import dataset_delta

    meta = dataset_delta(ds_path)
    if meta is None:
        return None
    return {
        "source": meta.get("source_repo_id"),
        "delta_names": meta.get("delta_names", []),
        "absolute_names": meta.get("absolute_names", []),
        "clamp": meta.get("clamp", {}),
        "lag": {n: v.get("mean") for n, v in (meta.get("lag") or {}).items()},
    }


def baked_info(ds_path: Path) -> dict | None:
    """`meta/stage_bake.json` 이 있으면 ACT-S·SmolVLA-S 용으로 **구운 사본**이다 (feature/act-s.md §4.5).

    사본에서 구간을 고치면 원본엔 반영되지 않고 다음 bake 에 조용히 덮인다 — 그래서
    화면이 사본을 구분해 읽기 전용으로 두고, 원본 사이드카가 bake 뒤에 바뀌었으면
    (`stale`) 재굽기를 알린다. 원본이 사라졌으면 `source_missing`.
    """
    meta_path = next((p for n in BAKE_META_FILES if (p := ds_path / "meta" / n).is_file()), None)
    if meta_path is None:
        return None
    try:
        meta = json.loads(meta_path.read_text())
    except Exception:
        return {"source": None, "stale": False, "source_missing": True, "stage_names": [], "broken": True}
    src = Path(meta.get("source", ""))
    labels = src / "meta" / "phase_labels.json"
    stale, missing = False, False
    if not labels.is_file():
        missing = True
    elif meta.get("source_labels_sha256"):
        stale = hashlib.sha256(labels.read_bytes()).hexdigest() != meta["source_labels_sha256"]
    return {
        "source": meta.get("source_repo_id") or (f"{src.parent.name}/{src.name}" if src.name else None),
        "stale": stale,
        "source_missing": missing,
        "stage_names": meta.get("stage_names", []),
        "class_counts": meta.get("class_counts", {}),
    }


def scan_datasets() -> list[dict]:
    results = _scan_hub_datasets(settings.datasets_dir)
    results += _scan_lerobot_datasets(settings.lerobot_dir)
    # 중복 제거 (같은 repo_id면 최신 것만)
    seen: dict[str, dict] = {}
    for ds in results:
        existing = seen.get(ds["id"])
        if existing is None or ds["modified"] > existing["modified"]:
            seen[ds["id"]] = ds
    results = list(seen.values())
    results.sort(key=lambda d: d["modified"], reverse=True)
    return results


def _find_dataset_dir(dataset_id: str) -> tuple[Path, str] | None:
    """dataset_id로 실제 디렉토리와 source를 찾는다."""
    parts = dataset_id.split("/", 1)
    if len(parts) != 2:
        return None
    org, name = parts

    # 1. LeRobot 캐시 (org/name/)
    lerobot_path = settings.lerobot_dir / org / name
    if lerobot_path.exists() and (lerobot_path / "meta" / "info.json").exists():
        return lerobot_path, "lerobot"

    # 2. Hub 캐시 (datasets--org--name/snapshots/hash/)
    hub_dir = settings.datasets_dir / (dirname_from_repo_id(f"{org}/{name}", "datasets") or "")
    snapshot = latest_snapshot(hub_dir)
    if snapshot:
        return snapshot, "hub"

    return None


def find_dataset_path(dataset_id: str) -> Path | None:
    """dataset_id → 실제 디렉토리 경로."""
    result = _find_dataset_dir(dataset_id)
    return result[0] if result else None


def episode_meta(dataset_id: str, episode: int) -> tuple[Path, dict, dict] | None:
    """(데이터셋 경로, info.json meta, 에피소드 레코드) — 상세 응답의 부분집합.

    `get_dataset` 은 `_dir_size`(전체 트리 순회)까지 계산한다 — 에피소드 하나의
    비디오 위치(chunk/file/timestamp)만 필요한 호출자(검출 캡처의 비디오 폴백)용
    가벼운 경로다. 못 찾으면 None.
    """
    result = _find_dataset_dir(dataset_id)
    if not result:
        return None
    ds_path, _ = result
    info_path = resolve_info_json(ds_path)
    meta = _parse_meta(info_path) if info_path else {}
    episodes = _read_meta_table(ds_path / "meta" / "episodes.jsonl", ds_path / "meta" / "episodes")
    rec = next(
        (e for e in _sanitize_records(episodes)
         if int(e.get("episode_index", e.get("index", -1))) == episode),
        None,
    )
    return (ds_path, meta, rec) if rec is not None else None


def _sanitize_value(v):
    """numpy/pandas 타입을 JSON 직렬화 가능한 타입으로 변환."""
    import numpy as np
    if isinstance(v, np.ndarray):
        return v.tolist()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, dict):
        return {k2: _sanitize_value(v2) for k2, v2 in v.items()}
    if isinstance(v, list):
        return [_sanitize_value(x) for x in v]
    return v


def _sanitize_records(records: list[dict]) -> list[dict]:
    return [{k: _sanitize_value(v) for k, v in row.items()} for row in records]


def _read_meta_table(jsonl_path: Path, parquet_path: Path) -> list[dict]:
    """jsonl 또는 parquet에서 메타 테이블 읽기."""
    # jsonl 우선
    if jsonl_path.exists():
        rows = []
        for line in jsonl_path.read_text().strip().split("\n"):
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return rows
    # parquet (단일 파일 또는 디렉토리)
    pq_file = parquet_path
    if parquet_path.is_dir():
        # episodes/chunk-000/file-000.parquet 구조
        pq_files = sorted(parquet_path.rglob("*.parquet"))
        if not pq_files:
            return []
        try:
            import pyarrow.parquet as pq
            tables = [pq.read_table(f) for f in pq_files]
            import pyarrow as pa
            merged = pa.concat_tables(tables)
            df = merged.to_pandas().reset_index()
            # stats 컬럼 제거 (numpy nested array → JSON 직렬화 불가)
            df = df[[c for c in df.columns if not c.startswith("stats/")]]
            return _sanitize_records(df.to_dict("records"))
        except Exception as e:
            logger.warning("Failed to read parquet dir %s: %s", parquet_path, e)
            return []
    elif pq_file.exists():
        try:
            import pyarrow.parquet as pq
            table = pq.read_table(pq_file)
            return _sanitize_records(table.to_pandas().reset_index().to_dict("records"))
        except Exception as e:
            logger.warning("Failed to read parquet %s: %s", pq_file, e)
            return []
    return []


def get_dataset(dataset_id: str) -> dict | None:
    result = _find_dataset_dir(dataset_id)
    if not result:
        return None
    ds_path, source = result

    info_path = resolve_info_json(ds_path)
    meta = _parse_meta(info_path) if info_path else {}

    # 에피소드 목록 (jsonl → parquet fallback)
    episodes = _read_meta_table(ds_path / "meta" / "episodes.jsonl", ds_path / "meta" / "episodes")

    # tasks (jsonl → parquet fallback)
    tasks = _read_meta_table(ds_path / "meta" / "tasks.jsonl", ds_path / "meta" / "tasks.parquet")

    return {
        "id": dataset_id,
        "path": str(ds_path),
        "source": source,
        "total_episodes": meta.get("total_episodes", 0),
        "total_frames": meta.get("total_frames", 0),
        "fps": meta.get("fps"),
        "features": meta.get("features", {}),
        "episodes": episodes,
        "tasks": tasks,
        "size_bytes": _dir_size(ds_path),
        "modified": datetime.fromtimestamp(ds_path.stat().st_mtime).isoformat(),
        "created": _created_at(ds_path, ds_path / "meta" / "info.json"),
        # 영상 주소의 판 번호. 편집·녹화는 **같은 경로의 mp4 를 바꿔 쓰는데**, 크롬은 같은 주소의
        # 영상 바이트를 페이지 메모리에 두고 새로고침 전까지 다시 쓴다 — 주소가 그대로면 옛 목차로
        # 새 바이트를 읽어 디코드 오류가 난다(실기 2026-10-29, 마지막 에피소드를 지운 뒤 앞의
        # 에피소드들이 재생 안 됨). info.json 은 영상을 다 쓴 **뒤에** 갱신된다.
        "rev": info_path.stat().st_mtime_ns if info_path else 0,
        # 자른 사본이면 원본과 에피소드별 남긴 범위 — 비교 화면(플러그인)이 원본을 찾는 자리
        "trim": trim_info(ds_path, full=True),
    }


def delete_dataset(dataset_id: str) -> bool:
    result = _find_dataset_dir(dataset_id)
    if not result:
        return False
    ds_path, source = result
    # LeRobot 경로면 dataset 폴더 자체, Hub면 상위 datasets-- 폴더 삭제
    if source == "hub":
        target = ds_path.parent.parent  # snapshots/hash → datasets--org--name
    else:
        target = ds_path
    if not target.exists():
        return False
    shutil.rmtree(target)
    logger.info("Deleted dataset: %s", target)
    return True


def check_disk_usage() -> dict:
    datasets_dir = settings.datasets_dir
    models_dir = settings.models_dir

    datasets_size = 0
    models_size = 0

    if datasets_dir.exists():
        for d in datasets_dir.iterdir():
            if d.is_dir() and d.name.startswith("datasets--"):
                datasets_size += _dir_size(d)

    if models_dir.exists():
        for d in models_dir.iterdir():
            if d.is_dir() and d.name.startswith("models--"):
                models_size += _dir_size(d)

    total_gb = (datasets_size + models_size) / (1024**3)

    return {
        "datasets_bytes": datasets_size,
        "models_bytes": models_size,
        "total_gb": round(total_gb, 2),
        "warning": total_gb > settings.disk_threshold_gb,
        "threshold_gb": settings.disk_threshold_gb,
    }
