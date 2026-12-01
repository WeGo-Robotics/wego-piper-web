import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel

from app.services.camera_manager import camera_manager
from app.services.exclusivity import Activity, blocked_reason
from app.services.realsense_manager import realsense_hub

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

_executor = ThreadPoolExecutor(max_workers=4)


def _camera_owner() -> str | None:
    """추론/녹화 subprocess가 실행 중이면 그 프로세스가 물리 카메라를 소유한다.

    이때 백엔드가 같은 RealSense 디바이스를 동시에 열거나 UVC 컨트롤을 질의하면
    (특히 D405) 커널 uvcvideo가 D-state로 물려 librealsense가 SIGABRT(-6)로 죽고
    카메라까지 먹통이 된다. 디바이스를 직접 건드리는 엔드포인트는 이 동안 막는다.

    누가 소유하는지는 exclusivity 의 CAMERA_ACCESS 규칙 한 곳에 정의돼 있다."""
    return blocked_reason(Activity.CAMERA_ACCESS)


def _guard_device_access() -> None:
    owner = _camera_owner()
    if owner:
        raise HTTPException(409, f"{owner} 실행 중에는 카메라 디바이스에 접근할 수 없습니다")


def _guard_stream_move(cam_id: str) -> None:
    """이름을 바꾸거나 등록을 해제하면 **발행 중인 세그먼트가 옮겨진다.**

    수집·추론이 그 세그먼트를 열고 있으면 옛 이름을 문 채 얼어붙은 화면을 본다 —
    `Subscriber.orphaned` 가 말하듯 에러도 안 난다. 도는 동안은 막는다. (읽는 쪽이 자기
    존재를 알리는 방식이 생기면 "이 카메라를 읽는 곳이 있는가"로 좁힐 수 있다 —
    feature/stream-based-cameras.md §5-5.)

    연결 안 된 카메라는 옮길 세그먼트가 없으므로 막지 않는다.
    """
    cam = camera_manager.cameras.get(cam_id)
    owner = _camera_owner()
    if cam is not None and cam.connected and owner:
        raise HTTPException(
            409, f"{owner} 실행 중에는 연결된 카메라의 이름을 바꾸거나 등록을 해제할 수 없습니다")


@router.post("/clear")
async def clear_cameras():
    """등록·별칭·스캔 결과를 전부 버리고 처음 상태로 (`/robots/clear` 와 짝).

    ⚠ 녹화·추론이 카메라를 쓰는 중이면 거절한다 — 연결을 끊으면 그 활동이
    프레임을 잃는다. 판정은 기존 가드 한 곳이다.
    """
    _guard_device_access()
    return camera_manager.clear_all()


@router.get("/scan")
async def scan_cameras():
    """카메라 스캔 + 병렬 probe (타임아웃 3초)."""
    if _camera_owner():
        # 프로세스가 카메라를 소유 중 → 디바이스 재열거/probe 없이 캐시만 반환
        return [c.to_dict() for c in camera_manager.cameras.values()]
    camera_manager.scan()
    loop = asyncio.get_event_loop()
    tasks = []
    for cam in camera_manager.cameras.values():
        if not cam.connected and not cam.ready:
            tasks.append(loop.run_in_executor(_executor, cam.probe))
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return [c.to_dict() for c in camera_manager.cameras.values()]


class CameraIdRequest(BaseModel):
    id: str


@router.post("/probe")
async def probe_camera(body: CameraIdRequest):
    """1프레임 캡처 (연결 유지 안 함)."""
    _guard_device_access()
    loop = asyncio.get_event_loop()
    cam = camera_manager.cameras.get(body.id)
    if not cam:
        raise HTTPException(404, f"Unknown camera: {body.id}")
    ok, msg = await loop.run_in_executor(_executor, cam.probe)
    if not ok:
        raise HTTPException(400, msg)
    return {"status": "ok"}


@router.post("/connect")
async def connect_camera(body: CameraIdRequest):
    _guard_device_access()
    loop = asyncio.get_event_loop()
    ok, msg = await loop.run_in_executor(
        _executor, camera_manager.connect_camera, body.id
    )
    if not ok:
        raise HTTPException(400, msg)
    cam = camera_manager.cameras.get(body.id)
    return cam.to_dict() if cam else {"status": "connected"}


@router.post("/disconnect")
async def disconnect_camera(body: CameraIdRequest):
    camera_manager.disconnect_camera(body.id)
    return {"status": "disconnected"}


class CameraConfigRequest(BaseModel):
    id: str
    config: dict


@router.post("/config")
async def update_config(body: CameraConfigRequest):
    _guard_device_access()
    loop = asyncio.get_event_loop()
    ok = await loop.run_in_executor(
        _executor, camera_manager.update_config, body.id, body.config
    )
    if not ok:
        raise HTTPException(400, "Unknown camera")
    cam = camera_manager.cameras.get(body.id)
    return cam.to_dict() if cam else {"status": "ok"}


class CameraRegisterRequest(BaseModel):
    id: str
    # 스트림 이름 — 수집·추론이 이 카메라를 부르는 이름. 영문·숫자·`_`·`-`, 유일.
    # 비우면 기본 이름(`장치명_N`)을 받는다.
    name: str | None = None
    # ⚠ 옛 필드(별칭). 스트림 이름으로 합쳐졌다 — 낡은 번들이 이 이름으로 보내도
    # 같은 뜻이다. `name` 이 있으면 `name` 이 이긴다.
    label: str | None = None


@router.post("/register")
async def register_camera(body: CameraRegisterRequest):
    _guard_stream_move(body.id)
    ok, why = camera_manager.register_camera(
        body.id, body.name if body.name is not None else body.label)
    if not ok:
        # ⚠ 데몬이 말해 준 사유를 그대로 올린다. 고정 문구로 덮으면 현장에서 화면이
        #   아무 단서도 못 준다 — 장치를 못 여는 이유는 매번 다르다.
        raise HTTPException(400, f"등록 실패: {why}")
    camera_manager.save_session()
    cam = camera_manager.cameras.get(body.id)
    return cam.to_dict() if cam else {"status": "registered"}


class CameraRenameRequest(BaseModel):
    id: str
    name: str


def _rename(cam_id: str, name: str) -> dict:
    """개명. 사유를 상태 코드로 옮긴다 — 404 없음 · 400 규칙 위반 · 409 이름 충돌."""
    from app.services.camera_streams import StreamNameConflict, StreamNameError

    _guard_stream_move(cam_id)
    try:
        found = camera_manager.rename_stream(cam_id, name)
    except StreamNameConflict as exc:
        raise HTTPException(409, str(exc))
    except StreamNameError as exc:
        raise HTTPException(400, str(exc))
    if not found:
        raise HTTPException(404, "카메라를 찾을 수 없습니다")
    camera_manager.save_session()
    cam = camera_manager.cameras.get(cam_id)
    return cam.to_dict() if cam else {"status": "ok"}


@router.post("/rename")
async def rename_camera(body: CameraRenameRequest):
    """스트림 이름 변경. 등록 후에도 고칠 수 있어야 한다.

    ⚠ **데이터셋 피처 이름은 안 바뀐다.** `observation.images.<키>` 의 키는
    녹화·추론 페이지에서 정하고 학습된 정책이 그 키에 묶여 있다. 여기서 바꾸는 것은
    `{키: 이름}` 매핑의 오른쪽이라, 이미 구운 데이터셋이나 정책에 영향을 주지 않는다.
    옛 이름은 개명 이력으로 남아 같은 카메라로 해석된다.
    """
    return _rename(body.id, body.name)


class CameraLabelRequest(BaseModel):
    id: str
    label: str


@router.post("/label")
async def set_camera_label(body: CameraLabelRequest):
    """⚠ 옛 경로 — 별칭이 스트림 이름으로 합쳐졌다. `/rename` 과 같다.

    낡은 번들을 든 브라우저가 부르므로 한 릴리스 남긴다(이 저장소에서 vite 가 낡은
    번들을 서빙한 일이 실제로 있었다). 비어 있는 값은 **이름을 지우지 않고** 거절한다 —
    예전에는 빈 별칭이 "별칭 없음"이었지만 이제 등록된 카메라는 이름이 항상 있다.
    """
    return _rename(body.id, body.label)


@router.get("/streams")
async def list_streams():
    """등록된 카메라의 스트림 디렉토리 — 선택기가 "보이되 비활성"을 판단하는 재료.

    `selectable` 이 참인 것(등록 + 연결됨)만 고를 수 있다. 연결 안 된 것·USB 빠진 것도
    목록에는 있고 `state`/`reason` 이 이유를 말한다. 미등록은 스트림이 아니라 없다.
    `notices` 는 시작할 때 이름이 바뀐 사실(옛 별칭을 못 쓸 때) — 사람이 지울 때까지 남는다.
    """
    loop = asyncio.get_event_loop()
    streams = await loop.run_in_executor(_executor, camera_manager.streams)
    return {"streams": streams, "notices": camera_manager.notices()}


@router.post("/notices/clear")
async def clear_notices():
    camera_manager.clear_notices()
    return {"status": "cleared"}


class LightAlarmRequest(BaseModel):
    id: str
    enabled: bool


@router.post("/light-alarm")
async def set_light_alarm(body: LightAlarmRequest):
    """이 카메라의 조명 경보를 켜고 끈다 (feature/lighting-watch.md).

    ⚠ **끄는 것은 경보뿐이다.** 측정·발행은 계속하므로 수집·추론 화면의 실시간 표시와
    에피소드 뷰어는 그대로 값을 본다. 판정도 계속 돌려서, 다시 켜면 **지금** 이상한 것을
    그 자리에서 말한다.

    손목 카메라는 팔과 같이 움직여 조명이 늘 바뀐다 — 거기서 울리는 경보는 맞는 말이지만
    쓸모가 없고, **쓸모없는 경보는 옆의 진짜 경보까지 무시하게 만든다**
    (사용자 보고 2026-09-18).
    """
    cam = camera_manager.cameras.get(body.id)
    if cam is None:
        raise HTTPException(404, "카메라를 찾을 수 없습니다")
    cam.light_alarm = bool(body.enabled)
    camera_manager.save_session()
    return cam.to_dict()


class IdleStopRequest(BaseModel):
    id: str
    # 0 = 끔. 아니면 읽는 곳이 이만큼(초) 없을 때 데몬이 이 카메라를 닫는다.
    seconds: int


@router.post("/idle-stop")
async def set_idle_stop(body: IdleStopRequest):
    """유휴 자동 종료 — 읽는 곳(수집·추론·미리보기)이 없으면 일정 시간 뒤 카메라를 닫는다.

    ⚠ **끄는 것이 기본이다.** 켜면 닫힌 카메라는 선택기에서 [연결] 로 다시 켠다 — 수집·추론
    시작이 몰래 다시 열지 않는다. 범위 밖 값은 고쳐 쓰지 않고 거절한다.

    데몬이 옛 코드면 이 동사를 모르므로 **저장은 되지만 닫히지 않는다** — 응답의 `warning`
    이 그걸 말한다(데몬 재시작이 필요하다).
    """
    try:
        found, saved, pushed = camera_manager.set_idle_stop(body.id, body.seconds)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not found:
        raise HTTPException(404, "카메라를 찾을 수 없습니다")
    camera_manager.save_session()
    cam = camera_manager.cameras.get(body.id)
    out = cam.to_dict() if cam else {"status": "ok"}
    if saved and cam is not None and cam.connected and not pushed:
        out["warning"] = ("카메라 데몬이 이 설정을 받지 못했습니다 — 저장은 됐지만 닫히지 않습니다. "
                          "데몬이 옛 코드일 수 있으니 서비스에서 재시작하세요")
    return out


class ResolutionRequest(BaseModel):
    id: str
    # "1280x960" · [1280, 960] · 빈값. 캡처 빈값 = 요청 해상도 그대로, 출력 빈값 = **원본 해상도**
    capture: str | list[int] | None = None
    output: str | list[int] | None = None


@router.get("/modes")
async def camera_modes(id: str):
    """장치가 낼 수 있는 모드 — 캡처·출력 해상도 드롭다운의 재료.

    데몬이 장치에 **직접 물은** 값이다(camerad 는 V4L2 열거 ioctl, rsd 는
    librealsense 스트림 프로파일). 지어낸 목록을 주면 "목록에 있는데 안 열린다" 가 된다.
    """
    cam = camera_manager.cameras.get(id)
    if cam is None:
        raise HTTPException(404, "카메라를 찾을 수 없습니다")
    loop = asyncio.get_event_loop()
    return {"modes": await loop.run_in_executor(_executor, cam.modes)}


@router.post("/resolution")
async def set_resolution(body: ResolutionRequest):
    """캡처 해상도(장치를 여는 크기)와 출력 해상도(발행 크기)를 따로 정한다.

    둘을 가르는 이유는 화각이다. 많은 카메라가 저해상도를 센서 가운데를 **잘라** 만든다
    (AR0234 실측 2026-10-06: 640×480 이 가운데 1/3). 넓은 모드로 받아 출력 크기로 줄이면
    데이터셋 크기는 같고 화각은 넓다. 비율이 다르면 가운데를 잘라 맞춘 뒤 줄인다 —
    늘이면 물체가 찌그러지고 학습이 그걸 배운다. 깊이는 최근접으로 줄인다.

    ⚠ 출력을 비우면 **원본 해상도** — 받은 그대로 내보낸다(기본값).
    ⚠ 지금 열려 있으면 **같은 요청으로 다시 연다** — 저장만 되고 화면이 그대로면
      "설정했는데 안 바뀐다" 가 된다.
    """
    from app.services.camera_manager import parse_capture

    _guard_device_access()
    cam = camera_manager.cameras.get(body.id)
    if cam is None:
        raise HTTPException(404, "카메라를 찾을 수 없습니다")
    try:
        capture, output = parse_capture(body.capture), parse_capture(body.output)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    cam.capture, cam.output = capture, output
    camera_manager.save_session()
    if cam.connected:
        want = cam.running_profile().get("want") or []
        loop = asyncio.get_event_loop()
        ok, msg = await loop.run_in_executor(
            _executor, lambda: cam.connect(*(want if len(want) == 3 else (0, 0, 0))))
        if not ok:
            raise HTTPException(400, f"다시 열지 못했습니다: {msg}")
    return cam.to_dict()


class MatchTrainingRequest(BaseModel):
    model_id: str
    camera_mapping: dict[str, str]


@router.post("/match-training")
async def match_training(body: MatchTrainingRequest):
    """매핑된 카메라를 모델의 **학습 해상도**로 다시 연다 (feature/camera-resolution.md).

    요청 해상도로 저장되므로(`CameraInfo.connect`) 데몬이 재시작해도 이 크기로 다시 열린다.
    학습 때 넓게 받아 줄였으면 캡처·출력까지 그대로 재현한다(`train_cameras.match_plan`).
    이미 학습과 같게 열려 있고 저장도 돼 있으면 건드리지 않는다 — 다시 열면 그 사이 프레임이 끊긴다.
    """
    from pathlib import Path

    from app.services import train_cameras
    from app.services.camera_config import _wait_for_frame, normalize_mapping
    from app.services.camera_manager import live_size
    from app.services.model_scanner import get_model

    _guard_device_access()
    model = get_model(body.model_id)
    if not model:
        raise HTTPException(404, "모델을 찾을 수 없습니다")
    trained = train_cameras.resolve(Path(model.get("path", "")))["cameras"]
    if not trained:
        raise HTTPException(400, "이 모델은 학습 해상도를 알 수 없습니다 — 학습 데이터셋을 찾지 못했습니다")
    loop = asyncio.get_event_loop()
    changed: list[str] = []
    for name, cam_id in normalize_mapping(body.camera_mapping).items():
        cam = camera_manager.cameras.get(cam_id) if cam_id else None
        t = trained.get(name)
        if cam is None or not t:
            continue
        want, capture, output = train_cameras.match_plan(t)
        if (cam.requested_mode() == want and cam.capture == capture and cam.output == output
                and live_size(cam) == want[:2]):
            continue
        cam.capture, cam.output = capture, output
        ok, msg = await loop.run_in_executor(_executor, lambda c=cam, w=want: c.connect(*w))
        if not ok:
            raise HTTPException(400, f"카메라 '{name}' 를 {want[0]}x{want[1]}@{want[2]} 로 열지 못했습니다: {msg}")
        # 새 크기의 프레임이 세그먼트에 들어올 때까지 — 안 기다리면 곧바로 부르는 검증이 옛 크기를 읽는다
        got = cam.running_profile()
        if got.get("width") and got.get("height"):
            wh = (int(got["width"]), int(got["height"]))
            await loop.run_in_executor(_executor, lambda c=cam, s=wh: _wait_for_frame(c.id, want_wh=s))
        changed.append(name)
    camera_manager.save_session()
    return {"changed": changed}


@router.post("/unregister")
async def unregister_camera(body: CameraIdRequest):
    _guard_stream_move(body.id)
    if not camera_manager.unregister_camera(body.id):
        raise HTTPException(400, "Unknown camera")
    camera_manager.save_session()
    return {"status": "unregistered"}


# ⚠ **이 둘은 이벤트 루프에서 직접 부르면 안 된다.** `to_dict()` 가 카메라마다 데몬에 RPC 를
# 던진다(`running_profile` — 배경 마스킹·깊이 인코딩). rsd 가 보정·연결·스캔처럼 긴 일을 하는 동안은
# 그 RPC 가 20초 타임아웃까지 걸리고, 동기 호출이면 **그동안 게이트웨이 전체가 선다.**
# 2026-10-14 실측: `rsd 응답 없음 (info)` 뒤에 `heartbeat 간격 20.14s (유실 10214건)` — E-stop
# heartbeat 가 20초 끊겼다. 화면이 3초마다 이걸 부르므로 rsd 가 한 번 느려지면 매번 그렇게 된다.
# 스레드로 돌리면 루프는 산다 — 느린 것은 이 요청뿐이다.
@router.get("/ready")
async def get_ready_cameras():
    return await asyncio.to_thread(camera_manager.get_ready_cameras)


@router.get("/current")
async def get_current():
    return await asyncio.to_thread(camera_manager.get_current)


@router.get("/light")
async def get_light():
    """실시간 조명 측정 미러 (feature/lighting-watch.md §5).

    버스 `piper:light:<cam>` 에 발행되는 것과 같은 값이다 — 수집·추론 화면이
    프리뷰 옆에 표시하려고 폴링한다. 판정(경보)은 `/api/devices/alerts` 로 온다.
    """
    from app.services.light_watch import light_watch

    return {"cameras": light_watch.latest()}


# ── 프로파일 ──
#
# CRUD 는 공통 프리셋 API(`/api/presets/camera`)를 그대로 쓴다. 여기에는
# **장치를 읽거나 만져야 하는 것**만 둔다 — 그게 공통 스토어로는 안 되는 부분이다.

class ProfileCaptureRequest(BaseModel):
    name: str
    note: str = ""
    # 비우면 등록된 카메라 전부
    camera_ids: list[str] = []


def _cams(camera_ids: list[str]) -> list:
    if camera_ids:
        return [c for cid in camera_ids if (c := camera_manager.cameras.get(cid))]
    return [c for c in camera_manager.cameras.values() if c.ready]


@router.post("/profiles/capture")
async def capture_profile(body: ProfileCaptureRequest):
    """현재 장치 값을 읽어 프로파일로 저장한다.

    값의 출처가 디스크가 아니라 **장치**라, 공통 프리셋 저장 API 로는 안 된다.
    """
    from app.services import camera_profiles, presets

    _guard_device_access()
    cams = _cams(body.camera_ids)
    if not cams:
        raise HTTPException(400, "저장할 카메라가 없습니다 (등록된 카메라가 없음)")
    loop = asyncio.get_event_loop()
    values = await loop.run_in_executor(_executor, camera_profiles.capture, cams)
    try:
        preset = presets.save(camera_profiles.DOMAIN, body.name, values,
                              scope="device", note=body.note)
    except presets.PresetError as e:
        raise HTTPException(400, str(e))
    camera_profiles.set_active(body.name)
    # 캡처한 그 자리에서 재현성 검토를 알려준다 — AE 켠 채 캡처한 프로파일을
    # 몇 주 뒤 데이터가 안 맞을 때에야 아는 것이 최악이다 (문서 검토 G1).
    out = preset.to_dict()
    out["warnings"] = camera_profiles.validate(values.get("cameras") or [])
    return out


class ProfileValidateRequest(BaseModel):
    cameras: list[dict] = []


@router.post("/profiles/validate")
async def validate_profile(body: ProfileValidateRequest):
    """프로파일 값의 검토 (저장 안 된 편집분도 받는다 — 장치를 안 만져 싸다).

    - `warnings` — 재현성 (자동인 채 저장됐나, 값이 빠졌나)
    - `bindings` — 항목마다 **이 기계의 어느 카메라에 붙는가**. 다른 기계에서 불러온
      프로파일은 시리얼이 달라 하나도 안 붙을 수 있다
    - `cameras` — 항목을 옮겨 붙일 수 있는 이 기계의 카메라와 그 신원(`key`·`match`)
    """
    from app.services import camera_profiles

    cams = _cams([])
    return {
        "warnings": camera_profiles.validate(body.cameras),
        "bindings": camera_profiles.bindings(body.cameras, cams),
        "cameras": camera_profiles.identities(cams),
    }


class ProfileImportRequest(BaseModel):
    text: str
    # 올린 파일의 이름(확장자 뺀 것). 파일 안에 name 이 없을 때만 쓴다
    filename: str = ""


@router.post("/profiles/import")
async def import_profile(body: ProfileImportRequest):
    """프로파일 불러오기 — 파일 내용을 받아 새 프로파일로. 겹치면 덮지 않고 이름을 늘린다.

    장치를 안 만진다(저장만 한다) — 그래서 녹화·추론 중에도 받는다. 활성 지정도 안 한다.
    """
    from app.services import camera_profiles

    try:
        return await asyncio.to_thread(camera_profiles.import_text, body.text, body.filename)
    except camera_profiles.ProfileFileError as e:
        raise HTTPException(400, str(e))


@router.get("/profiles/{name}/export", response_class=PlainTextResponse)
async def export_profile(name: str):
    """프로파일 내보내기 — 파일로 저장할 내용 그대로."""
    from app.services import camera_profiles

    try:
        return await asyncio.to_thread(camera_profiles.export_text, name)
    except camera_profiles.ProfileNotFound as e:
        raise HTTPException(404, str(e))
    except camera_profiles.ProfileFileError as e:
        raise HTTPException(400, str(e))


class ProfileApplyRequest(BaseModel):
    name: str = ""
    camera_ids: list[str] = []


@router.post("/profiles/apply")
async def apply_profile(body: ProfileApplyRequest):
    """수동 적용. 연결 시 자동 적용과 **같은 데몬 함수**를 탄다."""
    from app.services import camera_profiles

    _guard_device_access()
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        _executor, camera_profiles.apply, _cams(body.camera_ids), body.name
    )


class ProfileActiveRequest(BaseModel):
    name: str = ""


@router.get("/profiles/active")
async def get_active_profile():
    """지금 자동 적용되는 프로파일 이름. 없으면 빈 문자열.

    ⚠ 화면이 이걸 알아야 **어디에 저장할지** 말해줄 수 있다. 회색 카드 보정은
      장치에만 값을 올리고, 다음 연결에서 이 프로파일이 그걸 덮는다 — 그 이름을
      모르면 "프로파일로 저장하세요" 가 어디를 가리키는지 알 수 없다.
    """
    from app.services import camera_profiles

    return {"active": camera_profiles.active_name()}


@router.post("/profiles/active")
async def set_active_profile(body: ProfileActiveRequest):
    """연결 시 자동 적용할 프로파일. 빈 이름이면 자동 적용을 끈다."""
    from app.services import camera_profiles

    camera_profiles.set_active(body.name)
    return {"active": camera_profiles.active_name()}


@router.get("/profiles/report")
async def profile_report():
    """마지막 적용 결과. 연결 안에서 적용하므로 응답에 실을 수 없어 따로 묻는다."""
    from app.services import camera_profiles

    return camera_profiles.report(list(camera_manager.cameras.values()))


class CameraControlRequest(BaseModel):
    id: str
    name: str
    value: float


@router.post("/control")
async def set_control(body: CameraControlRequest):
    """카메라 v4l2 컨트롤 값 설정."""
    _guard_device_access()
    loop = asyncio.get_event_loop()
    ok = await loop.run_in_executor(
        _executor, camera_manager.set_control, body.id, body.name, body.value
    )
    if not ok:
        raise HTTPException(400, f"컨트롤 설정 실패: {body.name}")
    return {"status": "ok", "name": body.name, "value": body.value}


@router.post("/reset-device")
async def reset_device(body: CameraIdRequest):
    """RealSense 하드웨어 리셋 (librealsense hardware_reset, 펌웨어 파워사이클).

    카메라가 멈췄을 때 재부팅 없이 복구한다. reset 후 디바이스가 USB에서 잠시
    사라졌다 재열거되므로 프론트는 응답 후 재스캔해야 한다."""
    _guard_device_access()
    cam = camera_manager.cameras.get(body.id)
    if cam is not None and cam.cam_type != "realsense":
        raise HTTPException(400, "RealSense 카메라만 하드웨어 리셋을 지원합니다")
    loop = asyncio.get_event_loop()
    ok, msg = await loop.run_in_executor(
        _executor, realsense_hub.hardware_reset, body.id
    )
    if not ok:
        raise HTTPException(400, msg)
    return {"status": "ok"}


@router.post("/controls/reset")
async def reset_controls(body: CameraIdRequest):
    """모든 v4l2 컨트롤을 초기값으로 복원."""
    _guard_device_access()
    loop = asyncio.get_event_loop()
    controls = await loop.run_in_executor(_executor, camera_manager.get_controls, body.id)
    if not controls:
        raise HTTPException(400, "컨트롤이 없습니다")
    for ctrl in controls:
        await loop.run_in_executor(
            _executor, camera_manager.set_control, body.id, ctrl["name"], ctrl["default"]
        )
    return await loop.run_in_executor(_executor, camera_manager.get_controls, body.id)


# 한 번에 받는 카메라 수 상한 — 인코딩이 카메라 수만큼 는다. 등록된 카메라가 이보다 많으면
# 400 으로 말한다(조용히 자르면 어떤 카드는 영영 안 뜬다).
MAX_LIVE_CAMERAS = 24


@router.get("/live")
async def live_frames(ids: list[str] = Query(default=[]), fps: float = 10.0):
    """등록된 카메라들의 프레임을 **한 연결로** 밀어준다 (조각마다 `X-Camera` 헤더).

    카메라 페이지가 카드마다 `/stream` 을 물면 카메라 수만큼 연결을 쥐고, 브라우저의
    오리진당 연결(6)을 다 쓰면 E-stop 요청이 나가지 못한다 — `mjpeg.multiplex` 주석.

    세그먼트가 없는(정지·유휴 종료) 카메라는 조용히 빈 채로 두고, 되살아나면 같은 연결로 흐른다.
    """
    from app.services import mjpeg
    from app.services.shm_snapshot import following_reader

    wanted = list(dict.fromkeys(i for i in ids if i))     # 순서를 지키며 중복 제거
    if len(wanted) > MAX_LIVE_CAMERAS:
        raise HTTPException(400, f"한 번에 {MAX_LIVE_CAMERAS}대까지 볼 수 있습니다")
    # 상한을 둔다 — 0 에 가까우면 쉬지 않고 돌고, 너무 크면 인코딩만 늘고 화면은 그대로다
    fps = min(max(fps, 1.0), 30.0)
    # 카드에서 이름을 바꾸면 세그먼트가 옮겨진다 — 연결이 오래 열려 있으므로 따라가야 한다
    readers = {i: following_reader(i) for i in wanted}
    return mjpeg.multiplex(readers, label="cameras/live", fps=fps)


# path 라우트는 반드시 고정 경로 뒤에 배치
@router.get("/{cam_id:path}/stream")
async def preview_stream(cam_id: str, fps: float = 15.0):
    """프리뷰를 **한 연결로** 계속 밀어준다 (`multipart/x-mixed-replace`).

    한 장짜리 `/preview` 는 남겨둔다 — 캡처·썸네일처럼 한 장만 필요한 호출부와,
    스트림을 못 여는 경우의 폴백이다.
    """
    from app.services import mjpeg
    from app.services.shm_snapshot import segment_reader

    return mjpeg.stream(segment_reader(cam_id), label=cam_id, fps=fps)


@router.get("/{cam_id:path}/preview")
async def preview(cam_id: str):
    data = camera_manager.get_preview(cam_id)
    if data is None:
        raise HTTPException(404, "Preview unavailable")
    return Response(content=data, media_type="image/jpeg")


@router.get("/{cam_id:path}/controls")
async def get_controls(cam_id: str):
    """카메라가 지원하는 v4l2 컨트롤 목록 + 현재값."""
    # RealSense UVC 컨트롤 질의는 D405를 D-state로 물리게 하는 대표 원인이므로
    # 추론/녹화가 디바이스를 소유 중일 때는 건드리지 않는다.
    _guard_device_access()
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(_executor, camera_manager.get_controls, cam_id)


class GrayCardRequest(BaseModel):
    """`roi` 는 `(x, y, w, h)`. 없으면 화면 가운데 상자.

    `adjust` — 밝기를 어느 손잡이로 잡나. `exposure`(기본) 또는 `gain`.
    gain 이면 **노출은 고정**된다 — 노출은 모션 블러·프레임 예산을 정하므로
    로봇 데이터에서는 먼저 정해 두고 안 건드리고 싶을 때가 있다.
    """

    roi: list[int] | None = None
    target: float | None = None
    adjust: Literal["exposure", "gain"] = "exposure"


@router.post("/{cam_id:path}/measure-gray-card")
async def measure_gray_card(cam_id: str, body: GrayCardRequest):
    """카드 영역을 **재기만** 한다 — 장치를 안 건드리므로 배타 가드도 안 탄다.

    상자를 옮기며 부를 용도라 싸야 한다: 마지막 프레임 하나를 읽고 평균을 낸다.

    ⚠ `camera_manager` 를 거친다 — 카메라 종류(rsd·camerad·simd)를 가르는 분기는 거기
    한 곳이다. 예전엔 rsd 로 직행해 USB 웹캠이 "Not a RealSense id" 로 거절됐다(2026-09-11).
    """
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        _executor, lambda: camera_manager.measure_gray_card(cam_id, body.roi))


@router.post("/{cam_id:path}/calibrate-gray-card")
async def calibrate_gray_card(cam_id: str, body: GrayCardRequest):
    """회색 카드로 화이트밸런스·노출을 맞춘다.

    값을 **저장하지는 않는다** — 장치에 올려놓고 결과를 보고할 뿐이다.
    저장은 카메라 프로파일이 하고, 그쪽은 연결할 때 적용까지 한다.

    ⚠ 녹화·추론 중에는 막는다. 도중에 노출이 바뀌면 한 에피소드 안에서 밝기가
    달라지는데, 정책이 그걸 장면 변화로 배운다 (`_guard_device_access` 와 같은 이유).
    """
    from app.services.exclusivity import Activity, require_idle

    require_idle(Activity.CAMERA_ACCESS)
    loop = asyncio.get_event_loop()
    report = await loop.run_in_executor(
        _executor, lambda: camera_manager.calibrate_gray_card(
            cam_id, body.roi, body.target, body.adjust))
    if not report.get("ok") and report.get("error"):
        raise HTTPException(400, report["error"])
    return report


class BackgroundMaskRequest(BaseModel):
    enabled: bool
    #: 지우는 경계(mm). 안 주거나 0 이면 **깊이 창의 `far_mm` 을 따라간다**.
    far_mm: float | None = None
    #: 깊이를 못 읽은 픽셀을 남길 것인가. 안 주면 지금 설정을 유지한다.
    keep_unknown: bool | None = None


@router.post("/{cam_id:path}/background-mask")
async def set_background_mask(cam_id: str, body: BackgroundMaskRequest):
    """깊이로 컬러의 배경을 지울지 켜고 끈다.

    ⚠ **녹화 중에는 막는다.** 도중에 바꾸면 한 데이터셋 안에 배경이 있는 프레임과
    없는 프레임이 섞이는데, 사이드카에는 정지 시점의 값 하나만 남아 거짓이 된다
    (`depth-encoding` 과 같은 이유).
    """
    from app.services.exclusivity import Activity, require_idle
    from app.services.realsense_manager import realsense_hub

    require_idle(Activity.CAMERA_ACCESS)
    ok, msg = realsense_hub.set_background_mask(
        cam_id, body.enabled, body.far_mm, body.keep_unknown)
    if not ok:
        raise HTTPException(400, msg)
    return {"status": "ok",
            "background_mask": realsense_hub.info(cam_id).get("background_mask")}


class DepthEncodingRequest(BaseModel):
    near_mm: int
    far_mm: int


@router.post("/{cam_id:path}/depth-encoding")
async def set_depth_encoding(cam_id: str, body: DepthEncodingRequest):
    """깊이 인코딩 범위 변경.

    ⚠ **녹화 중에는 막는다.** 도중에 바꾸면 한 데이터셋 안에서 픽셀값의 뜻이
    달라지는데, 사이드카에는 정지 시점의 값 하나만 남아 거짓이 된다.
    """
    from app.services.exclusivity import Activity, require_idle
    from app.services.realsense_manager import realsense_hub

    require_idle(Activity.CAMERA_ACCESS)
    ok, msg = realsense_hub.set_depth_encoding(cam_id, body.near_mm, body.far_mm)
    if not ok:
        raise HTTPException(400, msg)
    return {"status": "ok", "encoding": realsense_hub.info(cam_id).get("depth_encoding")}
