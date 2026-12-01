"""데이터셋 레코딩 API."""

import asyncio
import functools
import json
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, PrivateAttr

from app.core.cli_mapping import build_record_args
from app.core.hf_layout import repo_id_error
from app.core.config import settings
from app.services.exclusivity import Activity, require_idle
from app.services.web_leader import LEADER_NAME as WEB_LEADER
from app.services.record_manager import record_manager

# 정지 시점에 사이드카를 쓰려면 시작 때의 매핑이 필요하다.
# 재시작하면 비지만, 그때는 녹화도 없으므로 남길 것도 없다.
_last_recording: dict = {}

router = APIRouter(prefix="/api/recording", tags=["recording"])
logger = logging.getLogger(__name__)


class ScenarioSpec(BaseModel):
    """시나리오 설계 — 계획은 게이트웨이가 다시 만든다(결정적이라 화면과 같다).
    화면이 만든 계획을 받지 않는 것은 받은 그대로 믿을 이유가 없어서다."""
    template: str
    seed: int = 0
    board: dict
    catalog: list[dict]
    values: dict = {}


class RecordStartRequest(BaseModel):
    robot_type: str = "piper_follower"
    robot_port: str = ""
    # ── 양팔 (feature/bimanual.md 2단계) ──
    # [왼팔, 오른팔] 순서 고정 — 둘 다 있으면 양팔 모드이고 robot_type 은
    # bi_piper_follower 를 기대한다. 카메라는 camera_mapping 의 키 접두사로
    # 팔에 배정한다: `left_*`→왼팔, `right_*`→오른팔, 나머지(공용)→왼팔.
    robot_ports: list[str] = []
    teleop_ports: list[str] = []
    robot_cameras: dict = {}
    # `{카메라키: 장치id}`. 주면 백엔드가 `--robot.cameras` JSON 을 조립한다.
    # 프론트가 조립하면 백엔드 설정(`camera_transport`)을 몰라 **녹화만 옛 경로**를 탄다.
    camera_mapping: dict[str, str] = {}
    # 카메라 요청 해상도·fps (`direct` 에서만 쓰인다 — `shm` 은 발행자가 정한다)
    camera_width: int = 0
    camera_height: int = 0
    camera_fps: int = 0
    # 데이터셋 제목·설명 — 정지 시 meta/piper_notes.json 사이드카로 남는다
    # (제목 = 사이드카의 name). LeRobot info.json 에는 이 자리가 없다 (notes_sidecar 참고).
    title: str = ""
    description: str = ""
    # 시작 전에 1회 적용할 카메라 프로파일 (노출·WB — presets domain=camera).
    # 빈 값이면 적용하지 않는다. 프로파일이 없는 이름이면 시작을 거부한다.
    camera_profile: str = ""
    teleop_type: str = "piper_leader"
    teleop_port: str = ""
    repo_id: str = ""
    single_task: str = ""
    num_episodes: int = 50
    fps: int = 15
    episode_time_s: int = 60
    reset_time_s: int = 60
    streaming_encoding: bool = True
    vcodec: str = "auto"
    encoder_threads: int = 4
    encoder_queue_maxsize: int = 100
    push_to_hub: bool = True
    private: bool = False
    resume: bool = False
    # 이어 찍을 때 데이터셋의 초기 자세로 팔을 보내고 시작한다 (feature/start-pose.md)
    start_pose: bool = True
    web_preview: bool = True  # 녹화 중 웹 카메라 미리보기 (log_rerun_data 탭)
    # 첫 에피소드 전에 [준비 완료](→)를 기다린다 — 판을 놓을 틈. API 기본은 예전처럼 바로 찍기
    # (화면 밖에서 녹화를 거는 쪽이 기다리느라 멈추면 안 된다). 수집 화면은 켜서 보낸다.
    wait_first: bool = False
    # 준비 대기의 상한(초). 지나면 [준비 완료] 없이 첫 에피소드를 찍는다 — 리셋 시간과 같은 규칙.
    # 0 이면 상한 없이 [준비 완료]까지 기다린다.
    wait_first_s: int = 0
    # 시나리오 계획을 따른다 (feature/scenario-designer.md §9-3). 주면 task·에피소드 수는
    # 계획이 정한다 — `single_task` 는 비어도 되고 `num_episodes` 는 무시한다.
    scenario: ScenarioSpec | None = None
    #: 이 요청이 팔을 넘겨받은 자세 조종 세션의 팔로워 — 시작이 실패하면 끝낸다
    _pose_handed: list[str] = PrivateAttr(default_factory=list)


class RecordPreviewRequest(BaseModel):
    robot_type: str = "piper_follower"
    robot_port: str = ""
    robot_ports: list[str] = []
    teleop_ports: list[str] = []
    robot_cameras: dict = {}
    camera_mapping: dict[str, str] = {}
    camera_width: int = 0
    camera_height: int = 0
    camera_fps: int = 0
    teleop_type: str = "piper_leader"
    teleop_port: str = ""
    repo_id: str = ""
    single_task: str = ""
    num_episodes: int = 50
    fps: int = 15
    episode_time_s: int = 60
    reset_time_s: int = 60
    streaming_encoding: bool = True
    vcodec: str = "auto"
    encoder_threads: int = 4
    encoder_queue_maxsize: int = 100
    push_to_hub: bool = True
    resume: bool = False


def _split_camera_mapping(mapping: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """카메라를 팔에 배정한다. 키 접두사가 곧 배정이고, 접두사는 벗겨서 넣는다 —
    bi 클래스가 관측 키에 팔 접두사를 도로 붙이므로 `left_hand` → 왼팔 `hand`
    → 관측 `left_hand` 로 왕복이 맞는다. 공용(무접두사)은 왼팔 소속
    (grpc 즉석 조립이 확립한 규약, feature/bimanual.md §2)."""
    left, right = {}, {}
    for name, cam_id in mapping.items():
        if name.startswith("right_"):
            right[name.removeprefix("right_")] = cam_id
        elif name.startswith("left_"):
            left[name.removeprefix("left_")] = cam_id
        else:
            left[name] = cam_id
    return left, right


async def _so101_flipped(arm: str) -> bool:
    """이 리더를 180° 돌려 놓고 쓰는가 — 정체는 so101d 가 안다 (릴레이와 같은 출처).

    데몬이 없거나 모르는 팔이면 False 다: 안 돌려 놓은 것이 기본이고, 여기서
    막으면 거치와 무관한 사람까지 못 찍는다.
    """
    from app.services.so101_client import so101_client

    arms = {a["arm"]: a for a in (await asyncio.to_thread(so101_client.info))["arms"]}
    return bool(arms.get(arm, {}).get("flipped"))


def _apply_arm_params(params: dict, *, cam_w: int, cam_h: int, cam_fps: int,
                      leader_flipped: bool = False) -> dict:
    """단팔/양팔에 따라 포트·카메라 키 집합을 조립한다.

    시작과 미리보기가 **같은 조립기**를 써야 미리보기가 거짓말을 안 한다.
    양팔이면 단수 키(robot_port/teleop_port)를 지우고 중첩 키만 남긴다 —
    섞이면 draccus 가 `--robot.port` 를 bi 설정에 넣으려다 죽는다.
    """
    from app.services.camera_config import build_cameras_json

    mapping = params.pop("camera_mapping", None) or {}
    robot_ports = params.pop("robot_ports", None) or []
    teleop_ports = params.pop("teleop_ports", None) or []

    # SO-101 리더: 텔레오퍼레이터가 정합 앵커를 읽을 팔로워가 필요하다 —
    # 녹화 로봇과 같은 팔이므로 프론트에 묻지 않고 여기서 채운다
    if str(params.get("teleop_type", "")).startswith("so101"):
        params["teleop_follower"] = params.get("robot_port", "")
        # ⚠ **릴레이와 같은 표를 타야 한다.** 조종은 맞는데 데이터셋만 거울상인
        #   상태는 학습까지 가서야 보인다 (feature/so101-flipped.md).
        params["teleop_flipped"] = bool(leader_flipped)

    if len(robot_ports) >= 2:
        params.pop("robot_port", None)
        params.pop("teleop_port", None)
        # ⚠ **양팔 설정에는 최상위 `cameras` 가 없다.** 카메라는 팔별
        #   (`left_arm_config.cameras`)로 들어간다. 안 지우면 빈 dict 라도
        #   `--robot.cameras={}` 가 나가고 draccus 가
        #   "The fields `cameras` are not valid for BiPiperShmFollowerConfig" 로
        #   죽는다 — 카메라를 하나도 안 붙여도 그렇다.
        params.pop("robot_cameras", None)
        params["left_robot_port"], params["right_robot_port"] = robot_ports[0], robot_ports[1]
        if len(teleop_ports) >= 2:
            params["left_teleop_port"], params["right_teleop_port"] = teleop_ports[0], teleop_ports[1]
        left_map, right_map = _split_camera_mapping(mapping)
        if left_map:
            params["left_robot_cameras"] = build_cameras_json(
                left_map, width=cam_w, height=cam_h, fps=cam_fps)
        if right_map:
            params["right_robot_cameras"] = build_cameras_json(
                right_map, width=cam_w, height=cam_h, fps=cam_fps)
    elif mapping:
        params["robot_cameras"] = build_cameras_json(
            mapping, width=cam_w, height=cam_h, fps=cam_fps)
    return params


def _pose_pairs(body: RecordStartRequest) -> list[tuple[str, str]]:
    """(팔로워, 가상 리더) — 리더로 자세 조종(`pose_<팔로워>`)을 고른 팔만."""
    from app.services.pose_leader import LEADER_PREFIX

    pairs = list(zip(body.robot_ports, body.teleop_ports)) if len(body.robot_ports) >= 2 \
        else [(body.robot_port, body.teleop_port)]
    return [(f, ld) for f, ld in pairs if ld.startswith(LEADER_PREFIX)]


def _hand_over_pose(body: RecordStartRequest, pairs: list[tuple[str, str]]) -> None:
    """자세 조종 세션이 팔을 녹화에 넘긴다 — 릴레이를 놓고 발행만 (feature/pika.md §5-녹화).

    세션은 먼저 떠 있어야 한다: 소스(손잡이)를 고르고 정합 전 자세를 맞추는 것은 사람 몫이라 여기서
    대신 시작하지 않는다. 전부 확인한 뒤에 넘긴다 — 양팔 중 한쪽만 넘어간 채 거절하지 않게."""
    from app.services.pose_leader import leader_name, pose_leaders

    for f, ld in pairs:
        if ld != leader_name(f):
            raise HTTPException(400, f"{ld} 는 다른 팔의 자세 조종입니다 — {f} 에는 {leader_name(f)}")
        if pose_leaders.by_leader(ld) is None:
            raise HTTPException(400, f"{f} 의 자세 조종이 돌고 있지 않습니다 — 손잡이 소스를 고르고 [시작]하세요")
    for f, ld in pairs:
        s = pose_leaders.by_leader(ld)
        try:
            if s is None:
                raise RuntimeError(f"{f} 의 자세 조종이 방금 끝났습니다")
            s.hand_over()
        except RuntimeError as exc:
            raise HTTPException(400, str(exc))
        body._pose_handed.append(f)


def _end_pose_on_failure(fn):
    """시작이 팔을 넘겨받은 뒤 실패하면 그 자세 조종 세션을 **끝낸다.** 되돌려 쥐지 않는다 — 릴레이가
    토크를 다시 켜는데, 그 사이 E-stop 이 났을 수 있다. 사람이 다시 [시작] 한다. (뒷문은 세션의
    `HANDOVER_GRACE_S`.)"""
    @functools.wraps(fn)
    async def wrapper(body: RecordStartRequest):
        try:
            return await fn(body)
        except BaseException:
            if body._pose_handed:
                from app.services.pose_leader import pose_leaders
                for f in body._pose_handed:
                    pose_leaders.stop(f, why="녹화를 시작하지 못했다")
            raise
    return wrapper


@router.post("/start")
@_end_pose_on_failure
async def start_recording(body: RecordStartRequest):
    """녹화 시작."""
    # LeRobot 은 `repo_id.split("/")` 를 2개로 언패킹한다 — 슬래시가 없으면
    # 팔·카메라를 다 잡은 뒤 ValueError 로 죽어서 원인을 알기 어렵다. 시작 전에 막는다.
    if err := repo_id_error(body.repo_id):
        raise HTTPException(400, err)
    scenario = await _scenario_payload(body.scenario, body.repo_id) if body.scenario else None
    if scenario:
        remaining = [ep for ep in scenario["plan"]["episodes"] if ep["id"] not in set(scenario["done"])]
        # LeRobot 은 task 없이 시작을 안 한다 — 첫 시도의 것을 넣는다 (에피소드마다 wrapper 가 덮는다)
        body.single_task = body.single_task or remaining[0].get("task") or body.repo_id
    if not body.single_task:
        raise HTTPException(400, "Task 설명이 필요합니다.")
    bimanual = len(body.robot_ports) >= 2
    if bimanual:
        # 타입과 포트 수가 어긋난 채 시작하면 draccus 안쪽에서 죽어 원인을 알기 어렵다
        from app.core.cli_mapping import BIMANUAL_ROBOT_TYPES

        if body.robot_type not in BIMANUAL_ROBOT_TYPES:
            raise HTTPException(400, f"양팔 포트 2개에는 bi 로봇 타입이 필요합니다 (지금: {body.robot_type})")
        if len(body.teleop_ports) < 2:
            raise HTTPException(400, "양팔 녹화에는 Leader 포트 2개가 필요합니다.")
    else:
        if not body.robot_port:
            raise HTTPException(400, "Follower 포트가 필요합니다.")
        if not body.teleop_port:
            raise HTTPException(400, "Leader 포트가 필요합니다.")

    # 게이트웨이가 내는 리더(웹 리더·자세 조종) — 릴레이가 팔로워를 쥐고 있으면 **먼저 놓는다**: 녹화
    # 프로세스가 팔을 움직인다(feature/web-leader.md §6). 세그먼트 발행은 계속된다.
    # require_idle 보다 앞이어야 한다 — 릴레이가 수동 조작 잠금을 쥐고 있기 때문이다. 입력 검사보다는
    # 뒤다 — 이름 오타로 거절할 때 팔을 놓아 버리지 않게.
    web_leader_rec = not bimanual and body.teleop_port == WEB_LEADER
    if web_leader_rec:
        from app.services.web_leader import web_leader
        await asyncio.to_thread(web_leader.release_follower)
    pose_pairs = _pose_pairs(body)
    if pose_pairs:
        await asyncio.to_thread(_hand_over_pose, body, pose_pairs)
    require_idle(Activity.RECORDING)

    # 전송 방식에 맞게 카메라 준비. `direct` 는 해제하고 `shm` 은 붙잡는다 —
    # 두 방식이 정반대라 한 곳(`camera_config`)에서 판단한다.
    from app.services.camera_config import (
        CameraPrepareError,
        check_camera_config,
        prepare_cameras,
    )

    # 낡은 프론트가 보낸 장치 설정을 그대로 넘기면 데몬이 쥔 장치를 또 열려다
    # LeRobot 3겹 안쪽에서 `Device or resource busy` 로 죽는다.
    if err := check_camera_config(body.robot_cameras):
        raise HTTPException(400, err)

    cam_w = body.camera_width or 0
    cam_h = body.camera_height or 0
    cam_fps = body.camera_fps or body.fps

    # ⚠ 요청 프로파일을 **여기서** 넘겨야 장치에 반영된다. 안 넘기면 데몬이
    # 기본값으로 열고(D405 는 848x480@10), 녹화 루프가 그 10Hz 에 묶인다.
    try:
        prepare_cameras(body.camera_mapping, purpose="recording",
                        width=cam_w, height=cam_h, fps=cam_fps)
    except CameraPrepareError as e:
        raise HTTPException(400, str(e))

    # 작업 프로파일 — 수집은 노출·색이 곧 데이터셋 품질이다. 지정했으면 연결
    # **뒤에** 한 번 적용하고 시작한다 (feature/lighting-watch.md 의 색 일관성
    # 문제의식과 같은 뿌리). 프로파일이 없으면 시작하지 않는다 — 기준 없이
    # 찍힌 에피소드가 조용히 섞이는 것보다 낫다.
    profile_report: dict | None = None
    if body.camera_profile:
        from app.services import camera_profiles

        profile_report = await asyncio.to_thread(
            camera_profiles.apply_for_task, body.camera_profile)
        if profile_report.get("error"):
            raise HTTPException(
                400, f"카메라 프로파일 '{body.camera_profile}': {profile_report['error']}")

    # 팔도 같은 순서로 준비한다. `shm` 에서는 게이트웨이가 CAN 을 쥔 채로
    # 상태를 발행해야 프록시 드라이버가 붙는다.
    from app.services.robot_config import ArmPrepareError, prepare_arms
    from app.services.robot_manager import robot_manager

    # 가상 리더(자세 조종)는 팔이 아니다 — robotd 등록부에 없다. 팔로워만 준비한다
    virtual = {ld for _f, ld in pose_pairs}
    arm_ports = [p for p in ((body.robot_ports + body.teleop_ports) if bimanual
                             else [body.robot_port, body.teleop_port]) if p not in virtual]
    so101_leader = not bimanual and body.teleop_type.startswith("so101")
    leader_flipped = False
    if web_leader_rec:
        # 리더 세그먼트가 없으면 발행만 시작한다(앵커 = 팔로워 지금 자세). 창은 나중에 열어도
        # 된다 — 열면 "이미 돌고 있다"로 붙는다. 녹화 프로세스는 piper_leader_shm 으로 읽는다.
        from app.services.web_leader import web_leader
        if not web_leader.is_running:
            try:
                await asyncio.to_thread(web_leader.start, body.robot_port, "joint", False)
            except RuntimeError as exc:
                raise HTTPException(400, f"웹 리더를 시작하지 못했습니다: {exc}")
        arm_ports = [body.robot_port]
    elif so101_leader:
        # 외부 리더는 robotd 등록부에 없다 — 정체는 so101d 에게 묻는다
        # (릴레이 시작과 같은 규칙). prepare_arms 에는 PIPER 만 넘긴다.
        # ⚠ 여기서 `import asyncio` 를 하면 함수 전체에서 asyncio 가 **지역 변수**가 되어
        #   위쪽(웹 리더 분기)의 asyncio 가 UnboundLocalError 로 죽는다(실측). 모듈 import 를 쓴다.
        from app.services.so101_client import so101_client

        arms = {a["arm"]: a
                for a in (await asyncio.to_thread(so101_client.info))["arms"]}
        la = arms.get(body.teleop_port)
        if la is None or not la.get("running"):
            raise HTTPException(
                400, f"{body.teleop_port} 가 연결돼 있지 않습니다 — 로봇 디바이스 "
                     "탭에서 [연결]하세요")
        if not la.get("calibrated"):
            raise HTTPException(
                400, f"{body.teleop_port} 는 캘리브레이션이 없습니다 — 카드의 "
                     "[캘리브레이션]을 완주하세요")
        # 거치 방향도 여기서 받는다 — 이미 물어 본 응답에 실려 온다
        leader_flipped = bool(la.get("flipped"))
        # ⚠ so101d 가 "발행 중"이라 해도 세그먼트 **경로**가 살아 있어야 녹화 프로세스가
        #   연다 — 다른 데몬의 기동 정리가 unlink 해 버린 뒤에도 so101d 는 모르고 계속
        #   발행했다(2026-09-09: 프로세스가 트레이스백으로 죽음). 여기서 열어 본다.
        from piper_shm.arm import ArmSegmentError, StateReader

        def _leader_segment_ok() -> str | None:
            try:
                reader = StateReader(body.teleop_port)
            except ArmSegmentError as exc:
                return f"{body.teleop_port} 의 상태 세그먼트가 없습니다 ({exc}) — 로봇 " \
                       "디바이스 탭에서 [해제] 후 [연결]하거나 so101d 를 재시작하세요"
            try:
                return None if reader.read() else \
                    f"{body.teleop_port} 의 상태 세그먼트가 비어 있습니다 — so101d 가 발행 중인지 보세요"
            finally:
                reader.close()

        problem = await asyncio.to_thread(_leader_segment_ok)
        if problem:
            raise HTTPException(400, problem)
        arm_ports = [body.robot_port]
    try:
        prepare_arms(arm_ports, purpose="recording")
    except ArmPrepareError as e:
        raise HTTPException(400, str(e))

    # ⚠ 0x150 리셋을 수집 시작 루틴에 넣는다 (piper_sdk #120). 텔레옵 수집이
    # 관절 슬립의 최다 트리거 환경인데, 슬립은 피드백이 거짓말해서 평소엔 안
    # 보인다 — 리셋이 보고 프레임을 실제에 재동기화하고 그 간극(=쌓인 슬립)을
    # 드러낸다. **follower 만** 리셋한다: 리더는 마스터 모드라 0x150 이 모드를
    # 흔들 수 있고(#35 계열), 리더 슬립은 사람 손이 기준이라 덜 치명적이다.
    # 실패해도 시작은 막지 않는다 — 리셋 없는 수집이 수집 못 하는 것보다 낫다.
    slip_warns: list[str] = []
    try:
        from app.services import robot_manager as robot_manager_mod
        from app.services.robot_manager import robot_manager

        followers = body.robot_ports if bimanual else [body.robot_port]
        report = robot_manager.clear_arm_errors([f for f in followers if f])
        slip_warns = robot_manager_mod.slip_warnings(report)
    except Exception as exc:
        logger.warning("녹화 시작 리셋 실패 (수집은 계속한다): %s", exc)

    # ⚠ **모드가 어긋나면 조용히 안 움직인다.** 팔로워가 마스터 모드면 외부 명령을
    #   통째로 무시해서, 리더를 아무리 끌어도 팔로워가 안 따라온다 — 녹화는 정상으로
    #   보이고 에피소드만 못 쓰게 된다. 실기에서 그렇게 하나를 버렸다.
    #   전원이 나가거나 과부하로 멈추면 모드가 풀리므로 **시작할 때마다** 본다.
    for iface in arm_ports:
        arm = robot_manager.arms.get(iface) if iface else None
        bad = arm.mode_mismatch() if arm else None
        if bad:
            raise HTTPException(409, bad)

    from app.services.control_bridge import control_bridge
    from app.services.preview_bridge import preview_bridge

    params = body.model_dump()
    params.pop("web_preview", None)
    params.pop("start_pose", None)
    params.pop("scenario", None)
    params.pop("wait_first", None)
    params.pop("wait_first_s", None)
    total_episodes, done_before = body.num_episodes, 0
    if scenario:
        # 실패로 표시한 시도는 블록 끝에 다시 들어가므로 LeRobot 의 상한은 넉넉히 —
        # 계획을 다 찍으면 wrapper 가 스스로 멈춘다. 화면의 진행률은 계획 전체 기준이다
        # (이어 찍으면 이미 찍은 시도부터 — 남은 수로 잡으면 300개 계획이 "120 / 180" 이 된다).
        total_episodes = len(scenario["plan"]["episodes"])
        done_before = total_episodes - len(remaining)
        params["num_episodes"] = 2 * len(remaining)
    params.pop("camera_width", None)
    params.pop("camera_height", None)
    params.pop("camera_fps", None)
    params = _apply_arm_params(params, cam_w=cam_w, cam_h=cam_h, cam_fps=cam_fps,
                               leader_flipped=leader_flipped)

    # 헤드리스 에피소드 제어 채널은 미리보기와 무관하게 항상 켠다.
    # 버스 주소는 ProcessManager 가 모든 자식에게 넣으므로 여기서 넘기지 않는다.
    env_extra: dict[str, str] = {}
    if body.wait_first:
        env_extra["PIPER_RECORD_WAIT_FIRST"] = "1"
        if body.wait_first_s > 0:
            env_extra["PIPER_RECORD_WAIT_FIRST_S"] = str(body.wait_first_s)
    pose, pose_note = None, ""
    if body.resume and body.start_pose:
        from app.services import start_pose

        pose, pose_note = start_pose.for_robot(
            await asyncio.to_thread(start_pose.of_dataset, settings.lerobot_dir / body.repo_id),
            bimanual=bimanual)
    if pose:
        env_extra["PIPER_RECORD_START_POSE"] = json.dumps(pose)
        # 게이트웨이가 내는 리더는 자세를 우리가 쥐고 있다 — 같은 자리로 옮겨 둔다. 안 옮기면 녹화가
        # 리더를 따라 원래 자리로 되돌아간다. 이 순간 팔로워를 쥔 쪽이 없어 팔은 안 움직인다.
        if web_leader_rec:
            web_leader.place({k.removesuffix(".pos"): v for k, v in pose.items()})
        if pose_pairs:
            from app.services.pose_leader import pose_leaders
            ports = body.robot_ports if bimanual else [body.robot_port]
            for f, ld in pose_pairs:
                side = ("left_", "right_")[ports.index(f)] if bimanual else ""
                session = pose_leaders.by_leader(ld)
                if session is not None:
                    session.place({k.removeprefix(side).removesuffix(".pos"): v
                                   for k, v in pose.items() if k.startswith(side)})
    control_bridge.start()
    if scenario:
        try:
            control_bridge.set_scenario(scenario)
        except Exception as e:
            control_bridge.stop()
            raise HTTPException(503, f"시나리오 계획을 버스에 올리지 못했습니다: {e}")

    # 웹 미리보기: display_data=true 로 log_rerun_data 호출을 켜고, wrapper 가
    # 그 프레임을 JPEG 로 버스에 올리도록 켠다.
    if body.web_preview:
        params["display_data"] = True
        env_extra["PIPER_PREVIEW"] = "1"
        preview_bridge.start()

    args = build_record_args(params)

    # ⚠ 정지 시점에는 매핑이 없다 — 지금 붙잡아 둔다. 사이드카는 데이터셋이
    # 만들어진 **뒤**에야 쓸 수 있어서 시작 때 바로 못 남긴다.
    _last_recording["repo_id"] = body.repo_id
    _last_recording["camera_mapping"] = dict(body.camera_mapping or {})
    _last_recording["description"] = body.description
    _last_recording["title"] = body.title
    # ⚠ 시뮬로 모으면 **어느 세계에서 모았는지**가 데이터의 일부다. 가상환경을 여러 개 만들기
    #   시작하면 그 뒤에 모은 에피소드는 구분이 안 되고, **나중에 붙여도 소급이 안 된다**.
    #   교체는 수집 중엔 막혀 있으므로(exclusivity.SCENE_SWAP) 시작 때의 가상환경이 곧 끝의 가상환경이다.
    _last_recording["sim_scene"] = None
    if any(str(pt or "").startswith("sim_") for pt in [body.robot_port, *body.robot_ports]):
        try:
            from app.services import sim_scenes
            _last_recording["sim_scene"] = sim_scenes.applied_spec()
        except Exception as exc:
            logger.warning("가상환경을 못 읽었다 (사이드카 생략): %s", exc)

    try:
        await record_manager.start(args, total_episodes=total_episodes, env_extra=env_extra,
                                   done=done_before, by_trial=bool(scenario))
    except Exception as e:
        control_bridge.stop()
        control_bridge.clear_scenario()
        preview_bridge.stop()
        raise HTTPException(500, f"녹화 시작 실패: {e}")
    # 프로파일 경고(안 덮는 카메라 등)와 팔 슬립 경고는 막을 일은 아니지만
    # **시작 전에 알아야** 한다 — 화면이 응답에서 꺼내 시스템 메시지로 띄운다.
    return {"status": "started", "pid": record_manager.pm.pid, "args": args,
            "camera_profile": profile_report,
            "arm_reset": {"warnings": slip_warns},
            "start_pose": {"pose": pose, "warnings": [pose_note] if pose_note else []},
            "scenario": {"plan_id": scenario["plan_id"], "remaining": len(remaining),
                         "done": done_before, "total": total_episodes} if scenario else None}


async def _scenario_payload(spec: ScenarioSpec, repo_id: str) -> dict:
    """계획을 만들고, 이 데이터셋에 이미 찍은 시도를 뺀다 (이어 찍기)."""
    from fastapi.concurrency import run_in_threadpool

    from app.services.scenario import ScenarioError
    from app.services.scenario import plan as scenario_plan
    from app.services.scenario import sidecar

    try:
        plan = await run_in_threadpool(
            scenario_plan.generate, spec.template, spec.board, spec.catalog, spec.values, spec.seed)
    except ScenarioError as e:
        raise HTTPException(400, f"시나리오 계획: {e}")
    plan.pop("summary", None)
    pid = sidecar.plan_id(plan)
    root = settings.lerobot_dir / repo_id
    old = sidecar.read_plan(root)
    if old and old.get("plan_id") != pid:
        # 같은 시도 번호(b1-r1-1)가 다른 배치를 뜻하게 된다 — 섞으면 대조가 거짓말을 한다
        raise HTTPException(409, "이 데이터셋은 다른 시나리오 계획으로 찍혔습니다 — 같은 설계·시드로 "
                                 "이어 찍거나 새 데이터셋을 쓰세요")
    done = sorted(sidecar.done_trials(root, pid))
    if len(done) >= len(plan["episodes"]):
        raise HTTPException(400, "이 계획의 시도를 모두 찍었습니다")
    return {"plan_id": pid, "plan": plan, "done": done}


# `escape` 를 보낸 뒤 LeRobot 이 스스로 끝날 때까지 기다리는 시간.
#
# ⚠ **2초는 너무 짧았다.** `escape` 는 "지금 에피소드를 마무리하고 끝내라"는 뜻이라,
# LeRobot 은 프레임을 데이터셋에 쓰고 **비디오를 인코딩**한 뒤에야 종료한다.
# 60초 에피소드면 카메라당 900프레임이라 2초 안에 못 끝낸다 — 그 상태로 SIGTERM 을
# 보내면 인코딩 도중에 끊긴다. 실측에서도 `escape` 후 종료까지 7초가 걸렸고,
# 그 사이(2초 시점)에 SIGTERM 이 들어갔다.
GRACEFUL_STOP_S = 60


@router.post("/stop")
async def stop_recording():
    """녹화 정지. `escape` 로 정상 종료를 요청하고, 안 끝나면 프로세스를 내린다."""
    record_manager.send_key("escape")

    # 스스로 끝나면 그 즉시 빠져나온다 — 다 기다리지 않는다.
    # ⚠ **허브 업로드가 시작되면 기다리기를 멈추고 두고 나온다.** 업로드는 에피소드가 다 저장된
    #   뒤라 여기서 내리면 올리던 것만 잃는다 — 실기(2026-10-29)에서 업로드 30초째에 이 시계가
    #   프로세스를 죽였고, 화면에는 정지가 안 되는 것처럼 보였다. 업로드가 끝나면 스스로 닫힌다.
    deadline = GRACEFUL_STOP_S * 4
    for _ in range(deadline):
        if not record_manager.is_running or record_manager.status.phase == "uploading":
            break
        await asyncio.sleep(0.25)

    uploading = record_manager.is_running and record_manager.status.phase == "uploading"
    graceful = not record_manager.is_running or uploading
    if not graceful:
        logger.warning(
            "escape 후 %d초 안에 끝나지 않아 프로세스를 종료합니다", GRACEFUL_STOP_S
        )
        await record_manager.stop()

    from app.services.control_bridge import control_bridge
    from app.services.preview_bridge import preview_bridge
    control_bridge.stop()
    preview_bridge.stop()

    # 카메라 해석에 필요한 값을 데이터셋 옆에 남긴다. LeRobot 은 `meta/info.json` 에
    # 카메라 설정을 안 적어서, 깊이 인코딩 범위 같은 건 여기 없으면 영영 모른다.
    from app.services.camera_config import write_camera_sidecar

    repo_id = _last_recording.get("repo_id") or ""
    mapping = _last_recording.get("camera_mapping") or {}
    if repo_id and mapping:
        write_camera_sidecar(settings.lerobot_dir / repo_id, mapping)

    # 제목·설명도 같은 시점에 사이드카로. 둘 다 비어 있으면 안 쓴다 — 기존 값을
    # 빈 값으로 덮는 사고를 막는다. 실패해도 정지 흐름은 막지 않는다 (카메라 사이드카와 동일).
    desc = (_last_recording.get("description") or "").strip()
    title = (_last_recording.get("title") or "").strip()
    if repo_id and (title or desc):
        try:
            from app.services.notes_sidecar import write_notes
            write_notes(settings.lerobot_dir / repo_id, kind="dataset",
                        name=title, description=desc)
        except Exception as exc:
            logger.warning("제목·설명 사이드카 기록 실패 (%s): %s", repo_id, exc)

    # 초기 자세 — 방금 찍은 에피소드까지 넣어 다시 잰다. 업로드 중이면 파일은 이미 다 닫혔다.
    # 정지가 아니라 스스로 끝난 녹화는 다음에 읽는 쪽이 잰다 (수가 안 맞으면 다시 잰다).
    if repo_id:
        from app.services import start_pose
        await asyncio.to_thread(start_pose.of_dataset, settings.lerobot_dir / repo_id)

    # 가상환경도 같은 시점에. 실기로 모았으면 아무것도 안 쓴다 — 없는 것이 정상이다.
    scene = _last_recording.get("sim_scene")
    if repo_id and scene:
        from app.services import sim_scenes

        sim_scenes.write_sidecar(settings.lerobot_dir / repo_id, scene)

    return {"status": "stopped", "graceful": graceful, "uploading": uploading}


class TaskRequest(BaseModel):
    task: str


@router.post("/task")
async def set_task(body: TaskRequest):
    """녹화 중 task 문구 변경. **다음 에피소드부터** 적용된다.

    LeRobot 은 에피소드 시작 시점의 task 를 그 에피소드의 모든 프레임에 찍는다.
    진행 중인 에피소드를 도중에 바꾸면 한 에피소드 안에서 프레임마다 task 가 달라져
    "에피소드 = 하나의 task" 전제가 깨지므로, 경계에서만 바꾼다.
    """
    task = body.task.strip()
    if not task:
        raise HTTPException(400, "task 가 비어 있습니다")
    from app.services.control_bridge import control_bridge
    if record_manager.is_running and control_bridge.scenario()[0]:
        raise HTTPException(409, "시나리오 계획을 따르는 녹화는 시도마다 task 가 정해집니다")
    if not control_bridge.set_task(task):
        raise HTTPException(409, "녹화 중이 아니거나 버스에 연결되지 않았습니다")
    return {"status": "ok", "task": task, "applies_from": "next_episode"}


@router.get("/scenario")
async def scenario_progress():
    """시나리오 녹화의 진행 — 지금·다음 시도와 그 사이에 옮길 것 (§9-2).

    정지 뒤에도 마지막 세션의 것을 돌려준다(`recording=false`) — 화면이 실패 몇 개를 요약한다.
    다음 녹화를 시작하면 지워진다.
    """
    from app.services.control_bridge import control_bridge
    from app.services.scenario import progress

    payload, state = control_bridge.scenario()
    if not payload:
        return {"active": False}
    return {"active": True, "recording": record_manager.is_running,
            "phase": record_manager.status.phase, **progress.view(payload, state)}


class ScenarioFailRequest(BaseModel):
    failed: bool = True


def _scenario_command(command: str) -> None:
    from app.services.control_bridge import control_bridge

    if not record_manager.is_running:
        raise HTTPException(400, "녹화가 실행 중이 아닙니다.")
    if not control_bridge.scenario()[0]:
        raise HTTPException(409, "시나리오 계획을 따르는 녹화가 아닙니다")
    if not control_bridge.send(command):
        raise HTTPException(503, "녹화 프로세스에 전하지 못했습니다")


@router.post("/scenario/fail")
async def scenario_fail(body: ScenarioFailRequest):
    """지금 에피소드에 실패 표시(또는 취소). 저장은 그대로 되고, 학습에 넣을지는 나중에 정한다 (§8-2)."""
    from piper_bus import contract as C

    _scenario_command(C.CONTROL_FAIL if body.failed else C.CONTROL_UNFAIL)
    return {"status": "ok", "failed": body.failed}


@router.post("/scenario/defer")
async def scenario_defer():
    """다음 시도를 블록 끝으로 미룬다 — 배치가 물리적으로 안 될 때. → 와 달리 아무것도 저장하지 않는다."""
    from piper_bus import contract as C

    _scenario_command(C.CONTROL_DEFER)
    return {"status": "ok"}


@router.get("/preview")
async def list_preview_cameras():
    """녹화 중 미리보기 가능한 카메라 이름 목록 (최근 프레임이 있는 것만)."""
    from app.services.preview_bridge import preview_bridge
    return {"cameras": preview_bridge.names()}


@router.get("/preview-stream/{name}")
async def preview_stream(name: str, fps: float = 10.0):
    """녹화 프리뷰 스트림.

    ⚠ 프레임 출처가 카메라 페이지와 다르다 — 여기는 wrapper 가 버스에 올린
    JPEG 이라 이미 인코딩돼 있다. 새 프레임 판정도 `seq` 가 아니라 **바이트
    비교**다. wrapper 쪽 상한이 10fps 라 여기서 더 올려봐야 같은 것만 다시 온다.
    """
    from app.services import mjpeg
    from app.services.preview_bridge import preview_bridge

    last = {"jpeg": None}

    def _next() -> bytes | None:
        cur = preview_bridge.get(name)
        if cur is None or cur == last["jpeg"]:
            return None
        last["jpeg"] = cur
        return cur

    return mjpeg.stream(_next, label=f"record:{name}", fps=fps)


@router.get("/preview/{name}")
async def get_preview_frame(name: str):
    """녹화 중 카메라 최신 프레임 (단일 JPEG)."""
    from fastapi.responses import Response
    from app.services.preview_bridge import preview_bridge
    data = preview_bridge.get(name)
    if data is None:
        raise HTTPException(404, "Preview unavailable")
    return Response(content=data, media_type="image/jpeg")


@router.post("/skip")
async def skip_episode():
    """이번 에피소드를 지금 마감하고 **저장**한 뒤 다음으로 (→ 키).

    ⚠ 건너뛰기가 아니다 — LeRobot 이 `save_episode()` 로 떨어진다.
    리셋 대기 중이면 "리셋 끝, 다음 시작"이 된다. 버리려면 `/rerecord` 를 쓴다.
    """
    if not record_manager.is_running:
        raise HTTPException(400, "녹화가 실행 중이 아닙니다.")
    record_manager.send_key("right")
    return {"status": "skipped"}


@router.post("/rerecord")
async def rerecord_episode():
    """현재 에피소드 재녹화 (← 키 주입)."""
    if not record_manager.is_running:
        raise HTTPException(400, "녹화가 실행 중이 아닙니다.")
    record_manager.send_key("left")
    return {"status": "rerecording"}


@router.get("/status")
async def recording_status():
    """녹화 상태."""
    return record_manager.get_status()


@router.get("/check-dataset/{repo_id:path}")
async def check_dataset_exists(repo_id: str):
    """데이터셋 로컬 존재 여부 확인."""
    dataset_path = settings.lerobot_dir / repo_id
    exists = dataset_path.exists()
    size_mb = 0.0
    if exists:
        size_mb = round(sum(f.stat().st_size for f in dataset_path.rglob("*") if f.is_file()) / (1024 * 1024), 1)
    return {"exists": exists, "path": str(dataset_path), "size_mb": size_mb}


@router.delete("/delete-dataset/{repo_id:path}")
async def delete_dataset_for_recording(repo_id: str):
    """레코딩용 데이터셋 삭제."""
    import shutil
    dataset_path = settings.lerobot_dir / repo_id
    if not dataset_path.exists():
        raise HTTPException(404, "데이터셋이 없습니다.")
    shutil.rmtree(dataset_path)
    logger.info("Deleted dataset for re-recording: %s", dataset_path)
    return {"status": "deleted", "path": str(dataset_path)}


@router.post("/preview")
async def preview_record_args(body: RecordPreviewRequest):
    """녹화 CLI 인자 미리보기. 시작과 **같은 조립기**를 써야 미리보기가 거짓말을 안 한다."""
    params = body.model_dump()
    cam_w = params.pop("camera_width", 0)
    cam_h = params.pop("camera_height", 0)
    cam_fps = params.pop("camera_fps", 0) or body.fps
    flipped = (await _so101_flipped(body.teleop_port)
               if body.teleop_type.startswith("so101") else False)
    params = _apply_arm_params(params, cam_w=cam_w, cam_h=cam_h, cam_fps=cam_fps,
                               leader_flipped=flipped)
    args = build_record_args(params)
    return {"args": args, "command": " ".join(args)}
