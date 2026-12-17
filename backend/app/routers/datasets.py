import json
import os
import logging
import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app.core.cli_mapping import build_delta_args, build_edit_dataset_args, build_trim_args
from app.core.config import settings
from app.services.dataset_scanner import (
    scan_datasets,
    get_dataset,
    delete_dataset,
    check_disk_usage,
    find_dataset_path,
    baked_info,
    delta_info,
    episode_lengths,
    TRIM_META_FILE,
)
from app.services.dataset_jobs import edit_pm as _edit_pm, upload_pm as _upload_pm
import asyncio

from app.services.exclusivity import Activity, require_idle

logger = logging.getLogger(__name__)


#: HuggingFace CLI 이름 — **`hf` 가 먼저다.**
#
# ⚠ 실기(2026-09-16): 데이터셋 업로드가 매번 실패했다. `piper-xfer-upload` 유닛이
#   `huggingface-cli upload …` 를 부르는데, huggingface_hub 1.x 에서 그 명령은
#   **안내문만 찍고 종료 코드 1 로 죽는 껍데기**가 됐다("deprecated and no longer works").
#   업로드 코드가 옛 이름을 먼저 찾고 있었으니, 같은 환경에 멀쩡한 `hf` 가 있어도
#   죽은 쪽을 골랐다. 하위 명령(`upload`·`upload-large-folder`)은 이름이 같다.
#   폴백을 남기는 것은 `hf` 가 아직 없는 옛 환경 때문이다.
_HF_CLI_NAMES = ("hf", "huggingface-cli")


def _find_hf_cli() -> str:
    """HuggingFace CLI 경로. 설정 → grpc_python env → conda envs → PATH.

    이름은 `hf` 를 먼저 본다(위 주석). 설정으로 지정한 경로는 사람이 고른 것이라 그대로 쓴다.
    """
    from app.core.config import settings
    import glob
    import shutil
    if settings.hf_cli and Path(settings.hf_cli).exists():
        return settings.hf_cli
    for name in _HF_CLI_NAMES:
        candidates = [
            str(Path(settings.grpc_python).parent / name),
            *glob.glob(str(Path(settings.grpc_python).parents[1] / "envs" / f"*/bin/{name}")),
        ]
        found = next((c for c in candidates if Path(c).exists()), shutil.which(name) or "")
        if found:
            return found
    return ""

router = APIRouter(prefix="/api/datasets", tags=["datasets"])


@router.get("")
async def list_datasets():
    return scan_datasets()


class DiskThresholdRequest(BaseModel):
    threshold_gb: float


@router.post("/disk-threshold")
async def set_disk_threshold(body: DiskThresholdRequest):
    """디스크 경고 임계치 저장 (설정 화면). 파일로 남아 env 기본값을 이긴다."""
    from app.core.config import settings

    if not (0 < body.threshold_gb < 1_000_000):
        raise HTTPException(400, "임계치는 0보다 큰 GB 값이어야 합니다")
    settings.set_disk_threshold(body.threshold_gb)
    return check_disk_usage()


@router.get("/disk-usage")
async def disk_usage():
    return check_disk_usage()


# ⚠ 아래 고정 경로들은 `/{dataset_id:path}` **위에** 있어야 한다.
# catch-all 이 먼저 매칭되면 `GET /api/datasets/upload-status` 가
# "Dataset not found" 404 가 된다 — 실제로 그 상태였다.

@router.get("/upload-status")
async def upload_status():
    """업로드 진행 상태."""
    return {"state": _upload_pm.state.value, "pid": _upload_pm.pid}


@router.post("/upload-stop")
async def upload_stop():
    """업로드 중지."""
    await _upload_pm.stop()
    return {"status": "stopped"}


@router.get("/edit-status")
async def edit_status():
    """편집 유닛의 결과. **"안 돌고 있음" 은 성공이 아니다.**

    ⚠ 실기에서 삭제가 조용히 실패했다. 유닛의 PATH 에 conda `bin` 이 없어
    `lerobot-edit-dataset` 을 못 찾고 `status=127` 로 0.1 초 만에 죽었는데,
    화면은 "안 돌고 있으니 끝났다" 로 읽고 **"삭제 완료" 라고 답했다** —
    데이터셋은 그대로인데 지웠다고 믿게 된다. 실패는 실패라고 말해야 한다.
    """
    # 끝났으면 마지막 줄들 — 실패 이유가 여기만 남는다 (델타 변환은 "이미 델타다" 같은 이유를 찍고 끝난다)
    return {"state": _edit_pm.state.value, "running": _edit_pm.is_running,
            "log": [] if _edit_pm.is_running else _edit_pm.recent_log(8)}


@router.get("/hf-cli")
async def get_hf_cli():
    """HuggingFace CLI(`hf`) 경로 조회."""
    from app.core.config import settings
    resolved = _find_hf_cli()
    return {"configured": settings.hf_cli, "resolved": resolved}


class HfCliRequest(BaseModel):
    path: str


@router.post("/hf-cli")
async def set_hf_cli(body: HfCliRequest):
    """HuggingFace CLI(`hf`) 경로 설정 (.env에 저장)."""
    if body.path and not Path(body.path).exists():
        raise HTTPException(400, f"경로가 존재하지 않습니다: {body.path}")
    # .env 파일에 PIPER_HF_CLI 추가/수정
    env_path = Path(__file__).resolve().parents[2] / ".env"
    lines = env_path.read_text().splitlines() if env_path.exists() else []
    new_lines = [line for line in lines if not line.startswith("PIPER_HF_CLI=")]
    if body.path:
        new_lines.append(f"PIPER_HF_CLI={body.path}")
    env_path.write_text("\n".join(new_lines) + "\n")
    # 런타임 설정도 갱신
    from app.core.config import settings
    settings.hf_cli = body.path
    return {"status": "ok", "path": body.path, "resolved": _find_hf_cli()}


# ⚠ 이 GET 은 아래 `GET /{dataset_id:path}` (상세) 보다 **위**에 있어야 한다.
# 같은 메서드의 catch-all 이 먼저 등록되면 프레임 경로 전체가 상세 응답으로 먹힌다
# (`/upload-status` 가 실제로 겪은 사고와 같은 종류다).
@router.get("/{dataset_id:path}/episodes/{episode}/frames/{cam}/{frame}")
async def episode_frame(dataset_id: str, episode: int, cam: str, frame: int):
    """디코딩 캐시에서 프레임 이미지 서빙 (jpg 우선, png 폴백).

    프레임 번호는 **에피소드 내 상대** 번호다. 캐시가 없으면 404 —
    UI 는 decode-cache 생성 버튼을 노출한다 (feature/episode-editor.md §3).
    """
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    key = cam if cam.startswith("observation.images.") else f"observation.images.{cam}"
    ep_dir = ds_path / "images" / key / f"episode-{episode:06d}"
    for ext in ("jpg", "png"):
        path = ep_dir / f"frame-{frame:06d}.{ext}"
        if path.exists():
            # 캐시 프레임은 불변 — 재생 중 같은 프레임을 브라우저가 다시 받지 않게 한다
            return FileResponse(path, headers={"Cache-Control": "public, max-age=86400, immutable"})
    raise HTTPException(404, "디코딩 캐시에 프레임이 없습니다 — decode-cache 를 먼저 생성하세요")


# ⚠ 이것도 상세 catch-all(`GET /{dataset_id:path}`)보다 위에 있어야 한다
@router.get("/{dataset_id:path}/thumbnail")
async def dataset_thumbnail(dataset_id: str):
    """데이터셋을 고르는 창의 카드 그림 — 첫 에피소드 가운데 한 장 (services/dataset_thumbnail).

    URL 에 `?v=<수정 시각>` 을 붙여 부르므로 브라우저가 오래 들고 있어도 된다.
    """
    from app.services.dataset_thumbnail import thumbnail

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    # ⚠ 디코딩은 이벤트 루프 밖에서 — 창을 열면 카드 수십 장을 한꺼번에 부른다
    path = await asyncio.to_thread(thumbnail, ds_path)
    if path is None:
        raise HTTPException(404, "썸네일을 만들 영상이 없습니다")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


@router.get("/{dataset_id:path}/episodes/{episode}/frames/{cam}/{frame}/light")
async def episode_frame_light(dataset_id: str, episode: int, cam: str, frame: int):
    """보고 있는 프레임의 조명 측정 (feature/lighting-watch.md §5).

    **라이브 알람과 같은 자**(`piper_cam.lighting.features`)로 잰다 — 저장할 때
    기록하지 않고 볼 때 재므로 이미 수집한 데이터셋에도 소급 적용된다.
    캐시 프레임이 불변이라 측정값도 불변 — 이미지와 같은 캐시 정책을 준다.
    """
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    key = cam if cam.startswith("observation.images.") else f"observation.images.{cam}"
    ep_dir = ds_path / "images" / key / f"episode-{episode:06d}"
    path = next((p for ext in ("jpg", "png")
                 if (p := ep_dir / f"frame-{frame:06d}.{ext}").exists()), None)
    if path is None:
        raise HTTPException(404, "디코딩 캐시에 프레임이 없습니다 — decode-cache 를 먼저 생성하세요")

    def _measure() -> dict | None:
        import cv2
        from piper_cam.lighting import features

        img = cv2.imread(str(path))          # cv2 디코드 = BGR — 라이브러리 입력 규약
        return None if img is None else features(img)

    feats = await asyncio.to_thread(_measure)
    if feats is None:
        raise HTTPException(500, "프레임을 디코드하지 못했습니다")
    return JSONResponse(feats, headers={"Cache-Control": "public, max-age=86400, immutable"})


@router.get("/{dataset_id:path}/episodes/{episode}/bundle")
async def episode_bundle(dataset_id: str, episode: int, cams: str | None = None, at: str = "phases"):
    """에이전트가 **보는** 자료 묶음 (feature/agent-cli.md §4-5) — zip 하나:
    `keyframes/<cam>/frame-N.jpg`(`at=phases` 페이즈 경계 앞·뒤 + 첫·끝 / `at=every:N` 균등),
    `timeline.json`, `state_action.csv`, `README.md`(눈금·어떻게 보나).
    프레임은 디코딩 캐시에서, 없으면 mp4 에서 바로 뽑는다. 페이즈 분석이 없으면 균등으로 떨어지고 README 에 적는다.
    """
    from fastapi.responses import Response

    from app.services import episode_bundle as EB

    try:
        data, _summary = await asyncio.to_thread(EB.build, dataset_id, episode, cams=EB.parse_cams(cams), at=at)
    except EB.BundleError as exc:
        raise HTTPException(exc.status, str(exc))
    name = f"{dataset_id.replace('/', '__')}-ep{episode:06d}.zip"
    return Response(content=data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ── 이름·설명 사이드카 ──
# LeRobot `meta/info.json` 에는 사람이 붙이는 이름·설명 자리가 없다 —
# `meta/piper_notes.json` 으로 옆에 남긴다 (notes_sidecar 참고).
# ⚠ 이 GET 도 아래 상세 catch-all 보다 위여야 한다 (frames 와 같은 이유).


class NotesRequest(BaseModel):
    name: str = ""
    description: str = ""


@router.get("/{dataset_id:path}/notes")
async def get_notes(dataset_id: str):
    from app.services.notes_sidecar import read_notes

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    return read_notes(ds_path, kind="dataset")


@router.get("/{dataset_id:path}/scenario")
async def get_scenario(dataset_id: str):
    """시나리오 계획과 에피소드별 결과 — 에피소드 화면의 실패·미결 표시 (scenario-designer §8-3).
    시나리오 없이 찍은 데이터셋이면 `plan` 이 None 이고 `episodes` 가 빈다."""
    from app.services.scenario import sidecar

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    plan = sidecar.read_plan(ds_path)
    eps = sidecar.episodes(ds_path)
    keep = ("trial", "outcome", "decision", "by")
    return {
        "plan": {"plan_id": plan.get("plan_id"), "template": plan.get("template"), "seed": plan.get("seed"),
                 "total": len(plan.get("episodes") or [])} if plan else None,
        "episodes": {str(i): {k: e[k] for k in keep if k in e} for i, e in sorted(eps.items())},
        "pending": sidecar.pending(ds_path),
        "excluded": sidecar.excluded(ds_path),
        # 학습 패널이 "절반 가까이 빼면 통계를 다시" 를 판단한다 (stats.json 은 전체로 계산돼 있다)
        "total_episodes": sidecar.total_episodes(ds_path),
    }


class ScenarioDecisionRequest(BaseModel):
    episodes: list[int]
    decision: Literal["include", "exclude"]
    # 어디서 정했나 — 이력용 (`episodes` 화면, `training-start` 패널, `recording` 요약)
    by: Literal["episodes", "training-start", "recording"] = "episodes"


@router.post("/{dataset_id:path}/scenario/decision")
async def scenario_decision(dataset_id: str, body: ScenarioDecisionRequest):
    """실패로 표시한 에피소드를 학습에 넣을지·뺄지. 지우지 않는다 — 학습이 `--dataset.episodes` 로 거른다."""
    from app.services.scenario import sidecar

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    changed = sidecar.decide(ds_path, body.episodes, body.decision, by=body.by)
    return {"changed": changed, "pending": sidecar.pending(ds_path), "excluded": sidecar.excluded(ds_path)}


@router.put("/{dataset_id:path}/notes")
async def put_notes(dataset_id: str, body: NotesRequest):
    from app.services.notes_sidecar import write_notes

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    try:
        return write_notes(ds_path, kind="dataset",
                           name=body.name, description=body.description)
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))


@router.get("/{dataset_id:path}/videos/{cam}/{chunk}/{file}")
async def episode_video(dataset_id: str, cam: str, chunk: int, file: int):
    """chunk mp4 원본 서빙 — Range 는 FileResponse 가 처리한다 (206, 실측 확인).

    에피소드가 아니라 **파일 단위**다: 같은 chunk 의 에피소드들이 브라우저 캐시를
    공유한다. 에피소드 경계(`videos/{key}/from·to_timestamp`)는 상세 응답의
    episodes 레코드에 이미 들어 있어 프론트가 currentTime 으로 진입한다
    (feature/episode-editor.md §3 — 뷰어 기본은 동영상, 프레임 캐시는 폴백·편집용).
    """
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    key = cam if cam.startswith("observation.images.") else f"observation.images.{cam}"
    # info.json 의 video_path 템플릿 (scripts/decode_cache.py 와 같은 규칙)
    template = "videos/{video_key}/chunk-{chunk_index:03d}/file-{file_index:03d}.mp4"
    info_path = ds_path / "meta" / "info.json"
    if info_path.exists():
        try:
            template = json.loads(info_path.read_text()).get("video_path") or template
        except Exception:
            pass
    # ⚠ **심볼릭을 따라가기 **전에** 판정한다.** 막아야 하는 것은 템플릿 안의 `..` 이지
    #   데이터셋 안의 심볼릭이 아니다. `.resolve()` 로 판정하면 **허브에서 받은 데이터셋이
    #   통째로 404 가 된다** — HF 캐시는 `snapshots/<hash>/…` 를 `blobs/<sha>` 로 링크하므로
    #   resolve 하는 순간 스냅샷 밖으로 나간다(실기 2026-09-23, `wego-mink/sim_two_box_3_120`).
    #   증상은 "코덱" 오진 배너였다: 브라우저가 mp4 대신 404 JSON 을 받아 Format error 를 냈다.
    #   `normpath` 는 파일시스템을 안 타고 `..` 만 접는다 — 그게 원래 막으려던 것이다.
    base = ds_path.resolve()
    path = Path(os.path.normpath(base / template.format(
        video_key=key, chunk_index=chunk, file_index=file)))
    if not path.is_relative_to(base) or not path.exists():
        raise HTTPException(404, "비디오 파일이 없습니다")
    return _ChunkedVideo(path, media_type="video/mp4")


# 영상 Range 응답 한 번의 상한. 작게 잡는다 — 크롬이 화면 대신 받아 둘 수 있는 양 안이어야, 화면이
# 읽기를 멈춰도 응답이 끝나 연결이 풀린다.
VIDEO_RANGE_CAP = 512 * 1024


def _cap_range(value: bytes) -> bytes:
    m = re.fullmatch(rb"\s*bytes=(\d+)-(\d*)\s*", value)
    if not m:
        return value            # 끝에서 N 바이트(`-N`)·여러 구간은 Starlette 그대로
    start = int(m[1])
    end = start + VIDEO_RANGE_CAP - 1
    if m[2] and int(m[2]) <= end:
        return value
    return b"bytes=%d-%d" % (start, end)


class _ChunkedVideo(FileResponse):
    """Range 응답을 `VIDEO_RANGE_CAP` 바이트로 자른다 — 브라우저는 더 필요하면 다음 조각을 따로 청한다.

    ⚠ 크롬은 같은 호스트에 HTTP/1.1 연결을 **6개만** 연다. `<video>` 는 `bytes=0-`(끝까지)로 받다가
    버퍼가 차면 읽기만 멈추고 **연결을 쥐고 있는다** — 카메라 3대 뷰어가 두 개 열리자 6자리가 다
    차서 화면의 모든 API 가 30초 시간초과로 죽었다(실기 2026-10-29, `/system/version`·서비스 목록).
    E-stop heartbeat 는 WS 라 무사했다. 응답을 짧게 끝내면 연결이 바로 반납된다(속도 제한 크롬 실측:
    영상 6개 옆 요청이 10초 → 0.9초).
    """

    async def __call__(self, scope, receive, send):
        headers = [(k, _cap_range(v)) if k == b"range" else (k, v) for k, v in scope["headers"]]
        await super().__call__({**scope, "headers": headers}, receive, send)


@router.get("/{dataset_id:path}/consistency")
async def dataset_consistency(dataset_id: str):
    """개수·목록·프레임이 같은 이야기를 하는지.

    끊긴 녹화는 `info.json` 만 크고 `meta/episodes` 가 작다 — LeRobot 이 에피소드
    메타를 10개씩 모아 쓰기 때문이다. 화면은 개수를 `info.json` 에서 읽으므로
    **개수는 뜨는데 목록에는 없는** 상태가 되고, 그걸 본 사용자는 데이터가
    날아간 줄 알고 지운다. 실제로 그렇게 지워졌다.
    """
    from app.services.dataset_repair import check

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    return check(ds_path)


@router.post("/{dataset_id:path}/repair-index")
async def dataset_repair_index(dataset_id: str, apply: bool = False):
    """`data/` 에 남은 프레임으로 `meta/episodes` 를 다시 짓는다.

    기본은 미리보기(`apply=false`) — 무엇이 되살아나는지 먼저 보여주고 나서 쓴다.
    쓸 때는 원본을 `.bak` 으로 남긴다.
    """
    from app.services.dataset_repair import rebuild_index

    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    # ⚠ 파일을 쓰는 동안 녹화·편집이 같은 데이터셋을 만지면 안 된다
    if apply:
        require_idle(Activity.DATASET_EDIT)
    out = await asyncio.to_thread(rebuild_index, ds_path, dry_run=not apply)
    if not out.get("ok"):
        raise HTTPException(400, out.get("error", "복구 실패"))
    return out


@router.get("/{dataset_id:path}/lead-in")
async def dataset_lead_in(
    dataset_id: str,
    th: float = Query(3.0, gt=0, le=10000, description="출발 — 첫 프레임 대비 편차(눈금)가 이보다 크면"),
    step: float = Query(0.3, ge=0, le=10000, description="되감기 — 프레임 간 변화가 이 이하인 데까지"),
    keep: int = Query(2, ge=0, le=1000, description="출발 앞에 남길 프레임"),
):
    """앞 정지를 잰다 — 에피소드별 출발 프레임 · 요약 · `/trim` 에 그대로 넘길 `ranges` · 표식 메모(`note`).

    아무것도 쓰지 않는다. parquet 의 `action` 만 읽는다. 규칙은 app/services/lead_in.py (feature/idle-trim.md).
    `refuse` 가 있으면 `/trim` 이 이 데이터셋을 받지 않는다 — 재는 것은 그래도 된다.
    """
    from app.services.lead_in import measure

    ds = find_dataset_path(dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    try:
        out = await asyncio.to_thread(measure, ds, th, step, keep)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(400, str(e))
    out["refuse"] = _trim_refusal(ds)
    return out


# ⚠ **아래 catch-all 보다 위에 있어야 한다** — 같은 메서드의 `:path` 가 먼저
#   등록되면 위 경로들이 전부 상세 응답으로 먹힌다 (`/upload-status` 전례).
@router.get("/{dataset_id:path}")
async def dataset_detail(dataset_id: str):
    ds = get_dataset(dataset_id)
    if not ds:
        raise HTTPException(404, "Dataset not found")
    return ds


@router.delete("/{dataset_id:path}")
async def remove_dataset(dataset_id: str):
    if not delete_dataset(dataset_id):
        raise HTTPException(404, "Dataset not found")
    return {"status": "deleted"}


class EditDatasetRequest(BaseModel):
    operation: str  # delete_episodes, split, merge, remove_features, info
    params: dict = {}
    # 주면 원본을 두고 사본(`<lerobot_dir>/<new_repo_id>`)으로 뽑는다. 없으면 원본을 고친다(`_old` 백업)
    new_repo_id: str | None = None


#: 사본 이름 — `org/name`. 경로를 벗어나지 못하게 글자를 좁힌다
_REPO_ID = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
#: 플러그인이 `/edit` 로 할 수 있는 것 — 사본 하나를 만드는 편집만. split·merge 는 산출물이 여럿이거나
#: 다른 데이터셋을 섞는다 — 사람이 화면에서 한다
_PLUGIN_EDIT_OPS = {"delete_episodes", "remove_features"}


def _plugin(request: Request) -> str | None:
    """플러그인 실행 토큰으로 온 요청이면 그 플러그인 이름 (authgate 가 적는다, feature/plugins.md §5)."""
    return request.scope.get("piper_plugin")


def _check_new_repo_id(new_repo_id: str) -> None:
    if not _REPO_ID.fullmatch(new_repo_id) or ".." in new_repo_id:
        raise HTTPException(400, f"사본 이름이 맞지 않습니다: {new_repo_id} — 'org/name' 꼴, 영문·숫자·_·.·- 만")
    if find_dataset_path(new_repo_id) is not None or (settings.lerobot_dir / new_repo_id).exists():
        raise HTTPException(409, f"{new_repo_id} 가 이미 있습니다 — 덮어쓰지 않습니다")


@router.post("/{dataset_id:path}/edit")
async def edit_dataset(dataset_id: str, body: EditDatasetRequest, request: Request):
    """데이터셋 편집 (CLI 래핑, 편집 유닛). `new_repo_id` 를 주면 원본을 두고 사본으로 뽑는다.

    플러그인(`datasets.write`)이 부르면 **사본만** — `new_repo_id` 가 있어야 하고 `delete_episodes`·
    `remove_features` 만 된다. 원본을 고치는 것은 사람의 행위다 (feature/plugins.md §5-1).
    """
    plugin = _plugin(request)
    if plugin:
        if body.operation not in _PLUGIN_EDIT_OPS:
            raise HTTPException(403, f"플러그인은 {sorted(_PLUGIN_EDIT_OPS)} 편집만 할 수 있습니다 — {body.operation} 는 화면에서 사람이 합니다")
        if not body.new_repo_id:
            raise HTTPException(403, "플러그인은 원본을 고칠 수 없습니다 — new_repo_id 로 사본을 만드세요")
    if body.new_repo_id:
        _check_new_repo_id(body.new_repo_id)
    require_idle(Activity.DATASET_EDIT)
    try:
        args = build_edit_dataset_args(
            dataset_id, body.operation, body.params, new_repo_id=body.new_repo_id,
            # 사본 자리는 **늘 게이트웨이의 LeRobot 폴더** — 편집 유닛의 HF_LEROBOT_HOME 에 맡기지 않는다
            new_root=str(settings.lerobot_dir / body.new_repo_id) if body.new_repo_id else None)
    except ValueError as e:
        raise HTTPException(400, str(e))

    if plugin:
        logger.info("플러그인 %s 가 데이터셋 편집: %s %s → %s", plugin, dataset_id, body.operation, body.new_repo_id)
    await _edit_pm.start(args)
    return {"status": "started", "command": args, "output_id": body.new_repo_id or dataset_id}


class DeltaRequest(BaseModel):
    force: bool = False     # 이미 있는 `<이름>_delta` 를 지우고 다시 만든다 (변환 결과물일 때만)


@router.post("/{dataset_id:path}/delta")
async def convert_to_delta(dataset_id: str, body: DeltaRequest, request: Request):
    """액션을 관절 이동 변화량으로 바꾼 `<이름>_delta` 사본을 만든다 (feature/act-delta.md).

    데이터셋 편집 유닛으로 돈다 — 상태는 `/edit-status`. 원본은 안 고친다. 바로 알 수 있는 거절은
    유닛을 띄우기 전에 여기서 한다 (변환기도 같은 검사를 한다). 플러그인은 `force`(있는 사본 지우고
    다시)를 못 한다 — 지우는 것은 사람의 행위다 (feature/plugins.md §5-1).
    """
    if body.force and _plugin(request):
        raise HTTPException(403, "플러그인은 있는 사본을 지우고 다시 만들 수 없습니다 — force 는 화면에서 사람이 합니다")
    require_idle(Activity.DATASET_EDIT)
    ds = find_dataset_path(dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    if delta_info(ds) is not None:
        raise HTTPException(400, "이미 델타로 바꾼 사본입니다")
    if baked_info(ds) is not None:
        raise HTTPException(400, "구운 사본입니다 — 원본을 델타로 바꾼 뒤 그 사본을 굽습니다")
    # 사본 자리는 **늘 LeRobot 캐시의 `<org>/<이름>_delta`** — 원본이 HF 캐시에 있어도 그 옆이 아니다
    # (lerobot_policy_piper.bake.default_output 머리말 — 원본 이름이 사본을 가리키게 된 사고)
    org, name = dataset_id.split("/", 1)
    out = settings.lerobot_dir / org / f"{name}_delta"
    if out.exists() and not body.force:
        raise HTTPException(409, f"{dataset_id}_delta 가 이미 있습니다 — 다시 만들려면 force")
    args = build_delta_args(str(ds), str(out), force=body.force)
    await _edit_pm.start(args)
    return {"status": "started", "output_id": f"{dataset_id}_delta", "command": args}


def _trim_refusal(ds: Path) -> str | None:
    """이 데이터셋을 `/trim` 이 받지 않는 이유. 받으면 None — `/lead-in` 이 화면에 미리 알린다.

    델타·목표·구운 사본은 첫 프레임에 묶인 값이 있다(델타의 `a[0] − s[0]`, 목표 라벨). 순서는 자르기 → 델타 → 목표 → 굽기.
    """
    from app.services.target_input import DATASET_META as TARGET_META

    if delta_info(ds) is not None or baked_info(ds) is not None or (ds / "meta" / TARGET_META).is_file():
        return "델타·목표·구운 사본은 자르지 않습니다 — 원본을 자른 뒤 그 사본으로 만듭니다"
    try:
        version = str(json.loads((ds / "meta" / "info.json").read_text()).get("codebase_version", ""))
    except (OSError, ValueError):
        version = ""
    if not version.startswith("v3"):
        return f"LeRobot v3 데이터셋만 자릅니다 (이 데이터셋: {version or '?'})"
    return None


class TrimRequest(BaseModel):
    # {에피소드: [남길 첫 프레임, 남길 마지막 프레임]} — 원본 frame_index, 양끝 포함. 적지 않은 에피소드는 통째로 남는다
    ranges: dict[str, list[int]]
    new_repo_id: str | None = None     # 기본 `<id>_trim`
    force: bool = False                # 이전 자르기 결과물이면 지우고 다시 (사람만)
    note: str = ""                     # 표식에 남길 규칙·근거


#: 표식에 남기는 메모의 상한 — 인자로 유닛에 넘어간다
_TRIM_NOTE_MAX = 2000
#: 범위 JSON 의 상한 — 인자 하나로 유닛에 넘어간다(리눅스 MAX_ARG_STRLEN 128KiB). 에피소드 약 6천 개
_TRIM_RANGES_MAX = 100_000


@router.post("/{dataset_id:path}/trim")
async def trim_dataset(dataset_id: str, body: TrimRequest, request: Request):
    """에피소드마다 남길 프레임 범위를 받아 그 밖을 잘라 낸 사본을 만든다 (feature/idle-trim.md).

    어디를 자를지는 부르는 쪽이 정한다 — 화면·플러그인(episode-trim)·앞 정지 자동 규칙이 범위를 만들고, 이 길은
    받은 범위를 그대로 자른다. 영상은 다시 만들지 않는다(시각만 옮기고 링크). 데이터셋 편집 유닛으로 돈다 —
    상태는 `/edit-status`. 델타처럼 바로 알 수 있는 거절은 유닛을 띄우기 전에 여기서 한다(변환기도 같은 검사를 한다).
    플러그인은 `force` 를 못 한다 — 지우는 것은 사람의 행위다 (feature/plugins.md §5-1).
    """
    plugin = _plugin(request)
    if body.force and plugin:
        raise HTTPException(403, "플러그인은 있는 사본을 지우고 다시 만들 수 없습니다 — force 는 화면에서 사람이 합니다")
    require_idle(Activity.DATASET_EDIT)
    ds = find_dataset_path(dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    why = _trim_refusal(ds)
    if why:
        raise HTTPException(400, why)

    # 범위 — 에피소드 표에 대 본다. 변환기도 다시 보지만, 유닛을 띄운 뒤의 실패는 로그에만 남는다
    lengths = episode_lengths(ds)
    ranges: dict[int, tuple[int, int]] = {}
    bad: list[str] = []
    for key, rng in body.ranges.items():
        try:
            ep, (first, last) = int(key), (int(x) for x in rng)
        except (TypeError, ValueError):
            bad.append(f"{key}(모양)")
            continue
        if ep not in lengths:
            bad.append(f"{key}(없음)")
        elif not 0 <= first <= last < lengths[ep]:
            bad.append(f"{key}([{first}, {last}] / 길이 {lengths[ep]})")
        else:
            ranges[ep] = (first, last)
    if bad:
        raise HTTPException(400, f"범위가 맞지 않습니다: {', '.join(bad[:10])} — 에피소드마다 [첫 프레임, 마지막 프레임], 0 ≤ 첫 ≤ 마지막 < 길이")
    if not ranges:
        raise HTTPException(400, "자를 에피소드가 없습니다")
    if len(body.note) > _TRIM_NOTE_MAX:
        raise HTTPException(400, f"메모가 너무 깁니다 ({len(body.note)}자 > {_TRIM_NOTE_MAX}자)")

    # 사본 자리 — **늘 LeRobot 캐시의 `<org>/<이름>`** (델타와 같은 이유, lerobot_policy_piper.bake.default_output)
    out_id = body.new_repo_id or f"{dataset_id}_trim"
    if not _REPO_ID.fullmatch(out_id) or ".." in out_id:
        raise HTTPException(400, f"사본 이름이 맞지 않습니다: {out_id} — 'org/name' 꼴, 영문·숫자·_·.·- 만")
    if out_id == dataset_id:
        raise HTTPException(400, "원본과 같은 이름으로는 만들 수 없습니다 — 원본은 고치지 않습니다")
    out = settings.lerobot_dir / out_id
    taken = out.exists() or find_dataset_path(out_id) is not None
    if taken and not body.force:
        raise HTTPException(409, f"{out_id} 가 이미 있습니다 — 덮어쓰지 않습니다")
    if taken and not (out / "meta" / TRIM_META_FILE).is_file():
        raise HTTPException(409, f"{out_id} 는 자르기 결과물이 아닙니다 — force 로도 지우지 않습니다")

    before = sum(lengths.values())
    after = before - sum(lengths[e] - (b - a + 1) for e, (a, b) in ranges.items())
    args = build_trim_args(str(ds), str(out), ranges, force=body.force, note=body.note, by=plugin or "web")
    if len(args[args.index("--ranges") + 1]) > _TRIM_RANGES_MAX:
        raise HTTPException(400, f"한 번에 넘길 수 있는 범위를 넘었습니다 (에피소드 {len(ranges)}개) — 나눠서 자르세요")
    if plugin:
        logger.info("플러그인 %s 가 데이터셋 자르기: %s → %s (에피소드 %d개)", plugin, dataset_id, out_id, len(ranges))
    await _edit_pm.start(args)
    return {"status": "started", "output_id": out_id, "episodes_trimmed": len(ranges),
            "frames_before": before, "frames_after": after, "command": args}


class UpdateTaskRequest(BaseModel):
    episode_indices: list[int]
    task: str


@router.post("/{dataset_id:path}/update-task")
async def update_episode_task(dataset_id: str, body: UpdateTaskRequest):
    """에피소드별 task 텍스트 변경."""
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")

    import pyarrow.parquet as pq
    import pyarrow as pa
    import pandas as pd

    # 1. tasks.parquet에서 기존 task 목록 로드
    tasks_path = ds_path / "meta" / "tasks.parquet"
    tasks_jsonl = ds_path / "meta" / "tasks.jsonl"
    if tasks_path.exists():
        tasks_df = pq.read_table(tasks_path).to_pandas()
    elif tasks_jsonl.exists():
        tasks_df = pd.DataFrame([
            {"task_index": int(d.get("task_index", i)), "task": d["task"]}
            for i, d in enumerate(
                json.loads(line) for line in tasks_jsonl.read_text().strip().split("\n") if line
            )
        ])
    else:
        tasks_df = pd.DataFrame(columns=["task_index", "task"])

    # 2. 새 task가 없으면 추가
    existing_tasks = dict(zip(tasks_df["task"], tasks_df["task_index"]))
    if body.task not in existing_tasks:
        new_idx = int(tasks_df["task_index"].max() + 1) if len(tasks_df) > 0 else 0
        tasks_df = pd.concat([tasks_df, pd.DataFrame([{"task_index": new_idx, "task": body.task}])], ignore_index=True)
        existing_tasks[body.task] = new_idx
    target_task_index = existing_tasks[body.task]

    # 3. tasks.parquet 저장
    tasks_df = tasks_df.reset_index(drop=True)
    if "task" in tasks_df.columns and tasks_df.index.name == "task":
        tasks_df = tasks_df.reset_index()
    pq.write_table(pa.Table.from_pandas(tasks_df.set_index("task") if "task" in tasks_df.columns else tasks_df), tasks_path)

    # 4. data parquet에서 해당 에피소드의 task_index 변경
    data_files = sorted((ds_path / "data").rglob("*.parquet"))
    updated_frames = 0
    for f in data_files:
        table = pq.read_table(f)
        df = table.to_pandas()
        mask = df["episode_index"].isin(body.episode_indices)
        if mask.any():
            df.loc[mask, "task_index"] = target_task_index
            pq.write_table(pa.Table.from_pandas(df, preserve_index=False), f)
            updated_frames += mask.sum()

    # 5. episodes parquet에서 tasks 컬럼 갱신
    ep_dir = ds_path / "meta" / "episodes"
    if ep_dir.is_dir():
        for f in sorted(ep_dir.rglob("*.parquet")):
            table = pq.read_table(f)
            df = table.to_pandas()
            if "tasks" in df.columns:
                for idx in body.episode_indices:
                    row_mask = df["episode_index"] == idx
                    if row_mask.any():
                        df.loc[row_mask, "tasks"] = df.loc[row_mask, "tasks"].apply(
                            lambda x: [body.task] if isinstance(x, list) else body.task
                        )
                pq.write_table(pa.Table.from_pandas(df, preserve_index=False), f)

    # 6. info.json의 total_tasks 갱신
    info_path = ds_path / "meta" / "info.json"
    if info_path.exists():
        info = json.loads(info_path.read_text())
        info["total_tasks"] = len(tasks_df)
        info_path.write_text(json.dumps(info, indent=4))

    logger.info("Updated task for episodes %s → '%s' (%d frames)", body.episode_indices, body.task, updated_frames)
    return {"status": "ok", "task_index": target_task_index, "updated_frames": int(updated_frames)}


class UploadRequest(BaseModel):
    private: bool = False
    tags: list[str] = []


@router.post("/{dataset_id:path}/upload")
async def upload_to_hub(dataset_id: str, body: UploadRequest):
    """로컬 데이터셋을 HuggingFace Hub에 업로드.

    올라가는 곳은 **지금 접속된 계정** 아래 `<계정>/<데이터셋 이름>` 이다. 로컬 id 의 앞부분
    (`wego-hansu/…`)은 녹화한 사람의 폴더 이름이라 Hub 계정과 다를 수 있다 — 그대로 쓰면 남의
    이름공간으로 올리려다 거절당한다.
    """
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    require_idle(Activity.UPLOAD)

    hf_cli = _find_hf_cli()
    if not hf_cli:
        raise HTTPException(500, "HuggingFace CLI(hf)를 찾을 수 없습니다. 설정에서 경로를 지정하세요.")

    from app.services import hub_client
    repo_id = hub_client.repo_under(await hub_client.require_hub_write(), dataset_id)

    # 이름·설명 사이드카가 있으면 허브 카드(README.md)로 만든다 — 업로드가 폴더
    # 전체를 올리므로 여기서 만들어 두면 카드가 된다. 이미 있으면 안 건드린다.
    from app.services.notes_sidecar import ensure_readme, read_notes
    ensure_readme(ds_path, repo_id, read_notes(ds_path, kind="dataset"))

    # ⚠ CLI 를 직접 부르지 않고 스크립트로 감싼다 — **업로드 뒤에 코드베이스 태그를
    #   달아야** 하기 때문이다. `hf upload` 는 폴더를 올릴 뿐 태그를 안 만들고, 태그가
    #   없으면 lerobot 이 임대 GPU 에서 그 데이터셋을 **받지도 못한다**(받기 전에 태그를
    #   묻고 폴백이 없다). 로컬 학습은 `--dataset.root` 로 우회되지만 원격은 안 된다.
    #   실기 2026-09-23: `wego-mink/sim_two_box_3_120` 가 그래서 막혔다.
    #
    # ⚠ 완료 콜백으로 안 한다. 업로드는 **유닛**이라 게이트웨이를 재시작해도 살아남는데,
    #   콜백은 그 재시작에서 사라진다 — 태그가 조용히 안 달린 채 끝난다.
    from app.core.config import settings

    file_count = sum(1 for _ in ds_path.rglob("*") if _.is_file())
    script = Path(__file__).resolve().parents[2] / "scripts" / "upload_dataset.py"
    args = [settings.grpc_python, "-u", str(script), repo_id, str(ds_path),
            f"--hf-cli={hf_cli}"]
    if file_count > 1000:
        args.append("--large")
    if body.private:
        args.append("--private")
    await _upload_pm.start(args)
    return {"status": "started", "dataset_id": dataset_id, "repo_id": repo_id, "pid": _upload_pm.pid}


class DecodeCacheRequest(BaseModel):
    """기본값(PNG 원본 해상도) = LeRobot 공식 캐시 형식. 뷰어는 jpeg+320 으로 요청한다."""
    format: Literal["png", "jpeg"] = "png"
    max_dim: int = 0     # 긴 변 축소 (0 = 원본)
    quality: int = 85    # JPEG 품질


@router.post("/{dataset_id:path}/decode-cache")
async def create_decode_cache(dataset_id: str, body: DecodeCacheRequest | None = None):
    """데이터셋 mp4 → 프레임 이미지 캐시 생성 ([scripts/decode_cache.py]).

    인라인 스크립트를 파일로 뺐다 — 멀티 chunk 데이터셋에서 에피소드가 조용히
    빠지던 것을 고치면서다 (feature/episode-editor.md §3c). 두 포맷은 같은
    디렉토리에 공존하고, 프레임 서빙은 jpg 우선으로 읽는다.
    """
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    # 디코딩 캐시는 업로드와 같은 ProcessManager 를 공유한다 (둘 다 느린 디스크 작업)
    require_idle(Activity.UPLOAD)

    from app.core.config import settings
    opts = body or DecodeCacheRequest()
    script = Path(__file__).resolve().parents[2] / "scripts" / "decode_cache.py"
    args = [settings.grpc_python, "-u", str(script), str(ds_path),
            "--format", opts.format, "--max-dim", str(opts.max_dim),
            "--quality", str(opts.quality)]
    await _upload_pm.start(args)
    return {"status": "started", "dataset_id": dataset_id, "format": opts.format}


@router.post("/{dataset_id:path}/decode-cache/delete")
async def delete_decode_cache(dataset_id: str):
    """데이터셋의 디코딩 캐시(프레임 jpg) 삭제."""
    ds_path = find_dataset_path(dataset_id)
    if not ds_path:
        raise HTTPException(404, "Dataset not found")
    import shutil
    deleted = 0
    # 1. videos/.../file-000/ (mp4 옆 프레임 디렉토리)
    videos_dir = ds_path / "videos"
    if videos_dir.exists():
        for mp4 in videos_dir.rglob("*.mp4"):
            cache_dir = mp4.parent / mp4.stem
            if cache_dir.is_dir():
                deleted += sum(1 for _ in cache_dir.rglob("*") if _.is_file())
                shutil.rmtree(cache_dir)
    # 2. images/ (LeRobot 공식 디코딩 캐시)
    images_dir = ds_path / "images"
    if images_dir.exists():
        deleted += sum(1 for _ in images_dir.rglob("*") if _.is_file())
        shutil.rmtree(images_dir)
    return {"status": "ok", "deleted_files": deleted}
