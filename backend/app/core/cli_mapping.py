"""
LeRobot CLI 인자 매핑 테이블.
LeRobot 업데이트 시 이 파일만 수정하면 됨.
"""

import json
import logging
from pathlib import Path

from app.core import inference_params
from app.core.config import settings

# wrapper 경로 (프로젝트 내 상대경로)
WRAPPER_PATH = str(Path(__file__).resolve().parents[3] / "wrapper" / "lerobot_wrapper.py")

# 데이터 수집 CLI 명령어
RECORD_CMD = "lerobot-record"

# 데이터셋 편집 CLI 명령어
EDIT_DATASET_CMD = "lerobot-edit-dataset"

# `direct` 타입 → `shm` 프록시 타입 (refactor/robot-transport.md).
# 프록시는 `PiperFollower`/`PiperLeader` 를 상속해 `__init__` 만 바꾸므로
# 관측·행동 계약이 같다. 여기 없는 타입은 **그대로 둔다** — 조용히 바꾸면
# 있지도 않은 `robot.type`/`teleop.type` 으로 subprocess 가 죽는다.
SHM_ROBOT_TYPES: dict[str, str] = {
    "piper_follower": "piper_follower_shm",
    "bi_piper_follower": "bi_piper_follower_shm",
}
SHM_TELEOP_TYPES: dict[str, str] = {
    "piper_leader": "piper_leader_shm",
    "bi_piper_leader": "bi_piper_leader_shm",
    # SO-101 리더는 shm 경로**만** 있다 — 시리얼은 so101d 가 독점하므로 직접
    # 드라이버가 없다. `direct` 전송에서는 그대로 실려 draccus 가 거절한다.
    "so101_leader": "so101_leader_shm",
}

# 양팔 robot.type — 관절 수 검증(inference.py)과 인자 조립이 이 집합으로 분기한다
BIMANUAL_ROBOT_TYPES: frozenset[str] = frozenset(
    {"bi_piper_follower", "bi_piper_follower_shm"}
)


def resolve_robot_type(robot_type: str) -> str:
    """전송 방식에 맞는 `robot.type`.

    ⚠ **인자를 만드는 쪽에서 부른다.** 라우터마다 분기하면 미리보기와 실행이
    갈리고, 더 나쁘게는 추론과 녹화가 서로 다른 드라이버로 도는 순간이 생긴다 —
    그러면 같은 팔에 두 프로세스가 CAN 을 연다.
    """
    if settings.robot_transport != "shm":
        return robot_type
    return SHM_ROBOT_TYPES.get(robot_type, robot_type)


def robot_type_problem(robot_type: str) -> str | None:
    """전송 방식과 어긋나는 `robot.type` 이면 사람이 읽을 사유, 맞으면 `None`.

    `resolve_robot_type` 을 안 지나는 인자(손으로 고친 명령) 용이다. `shm` 에서 `direct` 타입이 돌면
    robotd 가 쥔 CAN 을 wrapper 가 또 연다 — 한 팔에 지령을 내는 곳이 둘이고 그중 하나는 안전 필터 밖이다.
    """
    want = resolve_robot_type(robot_type)
    if want == robot_type:
        return None
    return (f"로봇 전송이 shm 인데 CAN 을 직접 여는 로봇 타입입니다: {robot_type}. "
            f"--robot-type 을 {want} 로 바꾸세요.")


def resolve_teleop_type(teleop_type: str) -> str:
    """전송 방식에 맞는 `teleop.type`. `resolve_robot_type` 과 같은 이유로 존재한다.

    ⚠ `piper_leader_shm` 은 **읽기 전용**이다 (`PiperShmMotorsBus(read_only=True)`) —
    리더팔에 명령 세그먼트를 만들면 robotd 의 데드맨이 "현재 자세 유지"를 CAN 으로
    내려보내 사람이 손으로 움직이는 팔과 힘겨루기를 하게 된다.
    """
    if settings.robot_transport != "shm":
        return teleop_type
    return SHM_TELEOP_TYPES.get(teleop_type, teleop_type)

# wrapper 인자 매핑 (lerobot_wrapper.py 기준)
INFERENCE_ARGS_MAP: dict[str, str] = {
    "checkpoint_path": "--policy-path",
    # 정책을 여럿 올릴 때만 실린다 (routers/models._extra_policies_for, feature/multi-policy.md).
    # extra_policies 는 이미 JSON 문자열로 온다 — 리스트로 주면 아래 콤마 규약에 걸린다
    "policy_name": "--policy-name",
    "extra_policies": "--extra-policies",
    "robot_type": "--robot-type",
    "robot_port": "--robot-port",
    # 양팔: "left,right" 콤마 목록. gRPC wrapper 와 같은 규약 — 이게 있으면
    # 로컬 wrapper 도 bi 로봇을 조립한다 (없던 시절엔 양팔이 gRPC 전용이었다)
    "robot_ports": "--robot-ports",
    "fps": "--fps",
    "device": "--device",
    "use_amp": "--use-amp",
    "task": "--task",
    "cameras": "--cameras",
    "debug": "--debug",
    # 델타 체크포인트일 때만 실린다 (routers/models._action_space_for). 절대면 아무것도 안 붙어
    # 기존 체크포인트의 명령은 한 글자도 안 바뀐다
    "action_space": "--action-space",
    "delta_spec": "--delta-spec",
    # 목표 입력 체크포인트일 때만 실린다 (routers/models._target_for) — 위와 같은 규칙
    "target_spec": "--target-spec",
    # 체크포인트에 초기 자세가 있을 때만 (routers/models._start_pose_for, feature/start-pose.md)
    "start_pose": "--start-pose",
}

# 데이터셋 편집 operation 매핑
EDIT_OPERATIONS: dict[str, str] = {
    "delete_episodes": "delete_episodes",
    "split": "split",
    "merge": "merge",
    "remove_features": "remove_features",
    "info": "info",
}


# CLI 플래그가 아니라 `--config-overrides` JSON으로 실어 보낼 키.
# **PARAM_SPEC 에서 파생한다** (`send_at_start=True`).
#
# 이 값들은 실행 중 버스로도 바꿀 수 있지만, **시작값도 반드시 이 경로로 전달해야 한다** —
# 여기 없으면 wrapper 기본값으로 떨어져 UI에서 맞춘 값이 조용히 유실된다(에러 없음).
# 로컬 wrapper 와 gRPC wrapper 가 같은 집합을 쓴다.
OVERRIDE_KEYS: set[str] = inference_params.start_params()


def _split_overrides(params: dict) -> tuple[dict, dict]:
    """(CLI 인자로 갈 것, --config-overrides 로 갈 것) 으로 나눈다."""
    cli_params, overrides = {}, {}
    for key, value in params.items():
        (overrides if key in OVERRIDE_KEYS else cli_params)[key] = value
    return cli_params, overrides


def build_inference_args(params: dict) -> list[str]:
    """웹 UI 파라미터를 wrapper CLI 인자 리스트로 변환."""
    args = [settings.local_python, "-u", WRAPPER_PATH]  # -u: unbuffered stdout

    overrides = {}

    for key, value in params.items():
        if key in OVERRIDE_KEYS:
            overrides[key] = value
            continue
        cli_flag = INFERENCE_ARGS_MAP.get(key)
        if cli_flag is None:
            continue
        if isinstance(value, bool):
            if value:
                args.append(cli_flag)
        elif isinstance(value, list):
            # robot_ports 등 — gRPC 빌더와 같은 콤마 규약
            args.extend([cli_flag, ",".join(str(v) for v in value)])
        elif isinstance(value, dict):
            import json
            args.extend([cli_flag, json.dumps(value, separators=(",", ":"))])
        else:
            args.extend([cli_flag, str(value)])

    if overrides:
        import json
        args.extend(["--config-overrides", json.dumps(overrides, separators=(",", ":"))])

    return args


# ── 모드 B: gRPC 서버-클라이언트 ──

# gRPC 모드
GRPC_WRAPPER_PATH = str(Path(__file__).resolve().parents[3] / "wrapper" / "grpc_wrapper.py")

GRPC_CLIENT_ARGS_MAP: dict[str, str] = {
    "server_address": "--server-address",
    "robot_type": "--robot-type",
    "robot_port": "--robot-port",
    "robot_ports": "--robot-ports",
    "cameras": "--cameras",
    "checkpoint_path": "--pretrained-path",
    "policy_type": "--policy-type",
    "policy_device": "--policy-device",
    "actions_per_chunk": "--actions-per-chunk",
    "chunk_size_threshold": "--chunk-size-threshold",
    "aggregate_fn": "--aggregate-fn",
    "offset_correction": "--offset-correction",
    "smoothing": "--smoothing",
    "smoothing_window": "--smoothing-window",
    "task": "--task",
    "fps": "--fps",
    "debug": "--debug",
    "start_pose": "--start-pose",
}


def build_grpc_client_args(params: dict) -> list[str]:
    """gRPC grpc_wrapper.py CLI 인자 빌더.

    로컬 모드와 동일하게 필터/정책 파라미터는 `--config-overrides` 로 묶어 보낸다.
    이전에는 이 경로가 없어서 UI 슬라이더 값이 시작 시 전부 유실됐다
    (wrapper 전역 기본값이 UI 기본값과 우연히 같아 티가 안 났다).
    """
    args = [settings.grpc_python, "-u", GRPC_WRAPPER_PATH]
    cli_params, overrides = _split_overrides(params)

    for key, value in cli_params.items():
        cli_flag = GRPC_CLIENT_ARGS_MAP.get(key)
        if cli_flag is None:
            continue
        if isinstance(value, bool):
            if value:
                args.append(cli_flag)
        elif isinstance(value, list):
            args.extend([cli_flag, ",".join(str(v) for v in value)])
        elif isinstance(value, dict):
            import json
            args.extend([cli_flag, json.dumps(value, separators=(",", ":"))])
        else:
            args.extend([cli_flag, str(value)])

    if overrides:
        import json
        args.extend(["--config-overrides", json.dumps(overrides, separators=(",", ":"))])

    return args


EDIT_WRAPPER_PATH = str(Path(__file__).resolve().parents[3] / "wrapper" / "edit_dataset.py")


def build_edit_dataset_args(
    repo_id: str,
    operation: str,
    operation_params: dict | None = None,
    *,
    new_repo_id: str | None = None,
    new_root: str | None = None,
) -> list[str]:
    """데이터셋 편집 CLI 인자 리스트 생성.

    직접 `lerobot-edit-dataset` 이 아니라 래퍼를 부른다 — in-place delete 가
    사이드카(페이즈 라벨·카메라 해석)를 `_old` 에 버려두고 새 meta 를 쓰므로,
    편집과 **같은 프로세스**에서 재매핑해 가져와야 한다 (wrapper/edit_dataset.py).

    `new_repo_id`(+ `new_root`)를 주면 원본을 두고 사본으로 뽑는다 — 래퍼는 사본에는 사이드카를 옮기지 않는다.
    """
    op_type = EDIT_OPERATIONS.get(operation)
    if op_type is None:
        raise ValueError(f"Unknown operation: {operation}")

    args = [
        settings.grpc_python, "-u", EDIT_WRAPPER_PATH,
        # ⚠ lerobot 0.5 의 플래그는 밑줄(`--repo_id`)이다. 예전 `--repo-id` 는
        # draccus 가 `unrecognized arguments` 로 거부한다 — 실행해 보고서야 잡혔다
        f"--repo_id={repo_id}",
        f"--operation.type={op_type}",
    ]
    if new_repo_id:
        args.append(f"--new_repo_id={new_repo_id}")
    if new_root:
        args.append(f"--new_root={new_root}")
    if operation_params:
        for key, value in operation_params.items():
            args.append(f"--operation.{key}={value}")
    return args


def build_delta_args(dataset_path: str, out: str, *, force: bool = False) -> list[str]:
    """델타 변환(`lerobot_policy_piper.delta`) 인자 — 데이터셋 편집 유닛으로 돈다 (feature/act-delta.md).

    백엔드는 lerobot 을 import 하지 않는다 — 학습 파이썬으로 실행한다 (굽기와 같다). 원본은 안 고치고
    `<이름>_delta` 사본을 만든다 — 자리(`out`)는 호출부가 데이터셋 이름으로 정한다(LeRobot 캐시).
    `force` 는 이전 변환 결과물만 지운다 (변환기가 확인한다).
    """
    args = [settings.grpc_python, "-u", "-m", "lerobot_policy_piper.delta", dataset_path, "--out", out]
    if force:
        args.append("--force")
    return args


def build_trim_args(dataset_path: str, out: str, ranges: dict[int, tuple[int, int]], *, force: bool = False,
                    note: str = "", by: str = "") -> list[str]:
    """프레임 자르기(`lerobot_policy_piper.trim`) 인자 — 델타와 같이 데이터셋 편집 유닛으로 돈다 (feature/idle-trim.md).

    범위는 `{에피소드: [남길 첫 프레임, 남길 마지막 프레임]}` JSON 한 덩어리로 넘긴다. 원본은 안 고치고 `out` 에
    사본을 만든다 — 자리는 호출부가 정한다(LeRobot 캐시). `force` 는 이전 자르기 결과물만 지운다(변환기가 확인한다).
    """
    payload = json.dumps({str(e): [int(a), int(b)] for e, (a, b) in sorted(ranges.items())}, separators=(",", ":"))
    args = [settings.grpc_python, "-u", "-m", "lerobot_policy_piper.trim", dataset_path, "--out", out,
            "--ranges", payload]
    if note:
        args += ["--note", note]
    if by:
        args += ["--by", by]
    if force:
        args.append("--force")
    return args


# ── 학습 ──

TRAIN_CMD = "lerobot-train"

TRAIN_ARGS_MAP: dict[str, str] = {
    "dataset_repo_id": "--dataset.repo_id",
    # ⚠ **로컬 학습에는 이것이 필요하다.** `repo_id` 만 주면 lerobot 은
    #   `HF_LEROBOT_HOME/<repo_id>`(`~/.cache/huggingface/lerobot/…`) 를 보는데, 우리가
    #   받는 자리는 HF **허브 캐시**(`~/.cache/huggingface/hub/datasets--…`)다. 못 찾으면
    #   허브에 코드베이스 **태그**(`v3.0`)를 물으러 가고, 태그 없는 저장소에서는 거기서
    #   죽는다(실기 2026-09-23: `wego-mink/sim_two_box_3_120` 는 태그가 없다).
    #   `root` 에 `meta/info.json` 이 있으면 lerobot 은 **허브를 아예 안 탄다**(실측).
    "dataset_root": "--dataset.root",
    # 시나리오 녹화에서 제외로 정한 에피소드를 뺀 목록 `[0,1,3,…]` (training.apply_scenario_exclusions)
    "dataset_episodes": "--dataset.episodes",
    "policy_type": "--policy.type",
    "pretrained_path": "--policy.path",
    "policy_repo_id": "--policy.repo_id",
    "output_dir": "--output_dir",
    "batch_size": "--batch_size",
    "steps": "--steps",
    "log_freq": "--log_freq",
    "save_freq": "--save_freq",
    "eval_freq": "--eval_freq",
    "num_workers": "--num_workers",
    "seed": "--seed",
    "device": "--policy.device",
    "optimizer_type": "--optimizer.type",
    "learning_rate": "--optimizer.lr",
    "wandb_enable": "--wandb.enable",
    "wandb_project": "--wandb.project",
    "use_policy_training_preset": "--use_policy_training_preset",
}


def resolve_rename_map(pretrained_path: str) -> str:
    """pretrained 모델의 preprocessor 에서 rename_map(카메라 이름 매핑) 추출.

    **로컬 파일시스템을 읽는다.** 원격 학습에서는 호출부가 다른 방법으로 구해야 하므로
    인자 조립(`build_train_args`)과 분리해 둔다 (feature/cloud-training.md §1-(4)).
    """
    import json

    pre_path = Path(pretrained_path) / "policy_preprocessor.json"
    if not pre_path.exists():
        return ""
    try:
        pre_data = json.loads(pre_path.read_text())
        for step in pre_data.get("steps", []):
            if step.get("registry_name") == "rename_observations_processor":
                rm = step.get("config", {}).get("rename_map", {})
                if rm:
                    return json.dumps(rm)
    except Exception:
        pass
    return ""


def checkpoint_feature_dims(pretrained_path: str) -> dict[str, int]:
    """체크포인트가 **실제로 학습된** state/action 차원. `{"observation.state": 14, "action": 14}`.

    `config.json` 이 아니라 normalizer 통계(`policy_preprocessor_step_*_normalizer_processor.safetensors`)
    의 텐서 shape 에서 읽는다 — config.json 은 아래 `apply_dim_overrides` 가 덮어쓸 수
    있어 믿을 수 없고, 통계 텐서는 가중치와 함께 저장돼 정책 종류와 무관하게 같은 키를 쓴다.
    safetensors 헤더(8바이트 길이 + JSON)만 읽으므로 torch 없이도 동작한다.
    파일이 없거나(옛 체크포인트) 못 읽으면 빈 dict.
    """
    import json
    import struct

    dims: dict[str, int] = {}
    for f in sorted(Path(pretrained_path).glob("policy_preprocessor_step_*_normalizer_processor.safetensors")):
        try:
            with f.open("rb") as fh:
                (n,) = struct.unpack("<Q", fh.read(8))
                header = json.loads(fh.read(n))
            for key in ("observation.state", "action"):
                shape = header.get(f"{key}.mean", {}).get("shape")
                if shape and len(shape) == 1:
                    dims[key] = int(shape[0])
        except Exception:
            continue
        if dims:
            break
    return dims


def apply_dim_overrides(pretrained_path: str, state_dim: int, action_dim: int) -> bool:
    """체크포인트의 `config.json` 을 **수정한다**. 바꿨으면 True.

    ⚠ 파괴적이다. 이전에는 `build_train_args()` 안에 있어서
    **`/training/preview`(미리보기)도 체크포인트를 수정했다.**
    이제 학습 시작 경로에서만 호출한다.

    ⚠ 가중치와 다른 차원은 **거부한다**. config.json 만 바꿔서는 `load_state_dict` 가
    size mismatch 로 죽을 뿐이다 — 실제로 프론트 localStorage 에 남은 옛 `state_dim=7`
    이 14차원 두 팔 체크포인트의 config 를 7로 덮어써 이어학습이 매번 실패했다
    (2026-08-28). 통계 텐서를 못 읽는 옛 체크포인트는 예전처럼 그냥 쓴다.

    ⚠ 원격 학습에서는 체크포인트가 원격에 있어 불가능하다 —
    러너가 지원하지 않으면 **명시적으로 에러를 내야 한다** (조용한 무시 금지).
    """
    import json

    if not (state_dim or action_dim):
        return False
    config_path = Path(pretrained_path) / "config.json"
    if not config_path.exists():
        return False
    log = logging.getLogger(__name__)
    actual = checkpoint_feature_dims(pretrained_path)
    for key, want in (("observation.state", state_dim), ("action", action_dim)):
        have = actual.get(key)
        if want and have and want != have:
            log.warning(
                "config.json %s 차원 덮어쓰기 거부: 요청 %d, 가중치 %d (%s)",
                key, want, have, pretrained_path,
            )
            if key == "observation.state":
                state_dim = 0
            else:
                action_dim = 0
    if not (state_dim or action_dim):
        return False
    try:
        cfg = json.loads(config_path.read_text())
        modified = False
        if state_dim and state_dim > 0 and "observation.state" in cfg.get("input_features", {}):
            cfg["input_features"]["observation.state"]["shape"] = [state_dim]
            modified = True
        if action_dim and action_dim > 0 and "action" in cfg.get("output_features", {}):
            cfg["output_features"]["action"]["shape"] = [action_dim]
            modified = True
        if modified:
            config_path.write_text(json.dumps(cfg, indent=2))
            logging.getLogger(__name__).info(
                "Updated config.json: state=%s action=%s", state_dim, action_dim
            )
        return modified
    except Exception:
        return False


def warm_start_plan(policy_type: str, policy_params: dict | None) -> dict | None:
    """이 정책이 다른 정책의 체크포인트에서 출발할 수 있으면 `base_align` 에 넘길 지시. 아니면 None.

    어느 타입에서 출발할 수 있는지는 정책 스펙의 `bases.warm_start_from` 이다(SmolVLA-S ← smolvla,
    ACT-S ← act). 실제로 바꿀지는 `base_align.retyped_config` 가 **base 의 config 를 보고** 정한다 —
    여기서는 base 를 열지 않는다(원격이면 base 가 이 기계에 없다).

    `fill` 은 화면의 정책 파라미터 전부다. base config 에 없는 키만 들어간다 — 새 정책이 더한
    필드(stage 헤드)만 걸리고, base 에 있는 아키텍처 값은 체크포인트 것이 이긴다.
    """
    from app.core.policies import SPECS

    spec = SPECS.get(policy_type)
    allowed = list(spec.bases.warm_start_from) if spec else []
    if not allowed:
        return None
    return {"to": policy_type, "from": allowed, "fill": dict(policy_params or {})}


def warm_start_env(plan: dict | None) -> dict[str, str]:
    """원격 학습에 실을 환경변수 — 원격의 `base_align` 이 이걸 읽는다(같은 판정)."""
    from app.core import base_align

    return {base_align.WARM_START_ENV: json.dumps(plan)} if plan else {}


def align_pretrained_to_dataset(pretrained_path: str, dataset_root: str,
                                warm_start: dict | None = None) -> str:
    """이어 학습의 base 와 데이터셋의 state/action 길이가 다르면 맞춘 **사본**의 경로를 돌려준다.

    판정과 사본 만들기는 `base_align` 에 있다 — 원격 학습 스크립트가 그 파일을 그대로
    실어 가서 **같은 판정**을 쓴다. 왜 사본인지(base 는 공유 캐시라 못 고친다), 어떤
    정책이 대상인지는 그 파일의 머리말에 있다.

    `warm_start`(`warm_start_plan`)를 주면 base 를 그 정책 타입으로 여는 사본도 같이 만든다.
    데이터셋 길이를 못 읽어도 워밍스타트는 한다 — 빠지면 고른 정책이 아니라 바닐라가 학습된다.

    부작용이 있다(사본을 만든다). **학습 시작 경로에서만** 부르고 미리보기에서는 부르지
    않는다. 사본은 같은 입력이면 같은 경로라 다시 만들어도 같다.
    """
    from app.core import base_align
    from app.core.hf_layout import resolve_info_json

    src = Path(pretrained_path)
    if not (pretrained_path and (src / "config.json").is_file()):
        return pretrained_path
    info: dict = {}
    info_path = resolve_info_json(Path(dataset_root)) if dataset_root else None
    if info_path is not None:
        try:
            info = json.loads(info_path.read_text())
        except Exception:
            info = {}
    if not info and not warm_start:
        return pretrained_path

    path, note = base_align.align(src, info, settings.log_dir / "derived_pretrained", warm_start)
    if note:
        logging.getLogger(__name__).info("%s ← %s", note, pretrained_path)
    return path


def checkpoint_dim_problem(path: str) -> str | None:
    """이 체크포인트로 추론하면 **정규화에서 죽는지** 시작 전에 알아본다. 문제가 없으면 None.

    config.json 의 길이와 **실제로 학습된** 정규화 통계의 길이를 비교한다. 이어 학습에서
    base 와 데이터셋의 길이가 달랐던 체크포인트가 여기 걸린다 — config 는 base 의 6인데
    통계는 데이터셋의 7이다. 추론 래퍼는 state 를 config 길이로 잘라 넣으므로 (6) 대 (7)
    로 터지고, 그것도 시작한 뒤 매 프레임 반복해서 터진다 (실기 2026-10-14).

    통계 텐서를 못 읽는 옛 체크포인트·존재하지 않는 경로는 **모른다고 하고 통과**시킨다 —
    확인할 수 없는 것을 막으면 멀쩡한 모델이 못 돈다.
    """
    import json

    if not path:
        return None
    root = Path(path)
    config_path = root / "config.json"
    if not config_path.is_file():
        return None
    try:
        cfg = json.loads(config_path.read_text())
    except Exception:
        return None
    stats = checkpoint_feature_dims(path)
    for key, section in (("observation.state", "input_features"), ("action", "output_features")):
        shape = ((cfg.get(section) or {}).get(key) or {}).get("shape") or []
        have, trained = (shape[0] if len(shape) == 1 else 0), stats.get(key, 0)
        if have and trained and have != trained:
            return (f"체크포인트가 어긋나 있습니다 — config.json 의 {key} 는 {have} 인데 "
                    f"학습된 정규화 통계는 {trained} 입니다. 이대로 추론하면 정규화에서 실패합니다. "
                    f"base 와 데이터셋의 길이가 달랐던 이어 학습 결과입니다 — config.json 과 "
                    f"policy_preprocessor.json 의 shape 를 학습된 길이에 맞춰 고치세요.")
    return None


# 비전 백본을 ImageNet 가중치로 시작해야 하는 정책.
# LeRobot 기본값이 `None`(랜덤)이라 명시하지 않으면 조용히 맨바닥에서 시작한다.
# ACT 는 자체 기본값이 이미 ImageNet 이라 빠져 있다.
_IMAGENET_BACKBONE_POLICIES = {"diffusion", "vqbet"}

# `load_vlm_weights` 기본값이 false 인 SmolVLA 계열 — 처음부터 학습하면 VLM 이 랜덤이 된다.
_VLM_WEIGHT_POLICIES = {"smolvla", "smolvla_s"}


def _finetune_overrides(policy_type: str, policy_params: dict) -> dict:
    """이어 학습에 실을 정책 파라미터 — 스펙에 있고 `arch` 가 아닌 필드만.

    스펙에 없는 키는 버린다(예전 localStorage 에 남은 값 등). 정책을 모르면 아무것도 싣지 않는다.
    """
    from app.core.policies import SPECS

    spec = SPECS.get(policy_type)
    allowed = {f.key for f in spec.train.fields if not f.arch} if spec else set()
    return {k: v for k, v in policy_params.items() if k in allowed}


# 이미지 증강 — 화면의 선택지 → `--dataset.image_transforms.*`. LeRobot 기본은 꺼짐.
# ⚠ LeRobot 기본 묶음(`full`)은 색조를 ±18°(hue 0.05) 흔든다. 빨강–노랑 간격 56° 의 64% 라 색으로
#   가르는 과제에서는 라벨에 잡음을 넣는 셈이다 (feature/episode-analyzer.md C2). 그래서 색을 안
#   건드리는 묶음을 따로 둔다 — 키와 값은 LeRobot 기본 묶음에서 그대로 가져왔다.
# ⚠ `tfs.hue.weight=0` 같은 점 경로는 draccus 가 거부한다 — dict 를 통째로 넘긴다.
IMAGE_AUG_MODES = ("off", "photometric", "full")
_PHOTOMETRIC_TFS = {
    "brightness": {"type": "ColorJitter", "kwargs": {"brightness": [0.8, 1.2]}},
    "contrast": {"type": "ColorJitter", "kwargs": {"contrast": [0.8, 1.2]}},
    "sharpness": {"type": "SharpnessJitter", "kwargs": {"sharpness": [0.5, 1.5]}},
}


def _compact_json(text: str) -> str:
    """공백 없는 JSON. JSON 이 아니면 그대로 둔다.

    ⚠ 화면의 CLI 편집은 **공백으로 인자를 자른다.** 화면이 보내는 rename_map 은 들여쓴 JSON 이라
    그대로 실으면 CLI 를 고쳐 시작하는 순간 `--rename_map={` 와 조각들로 갈라져 시작부터 죽었다.
    """
    try:
        return json.dumps(json.loads(text), separators=(",", ":"))
    except (TypeError, ValueError):
        return text


def build_train_args(
    params: dict,
    *,
    python: str | None = None,
    rename_map: str = "",
) -> list[str]:
    """학습 CLI 인자 빌더 — **순수 함수. 파일시스템을 만지지 않는다.**

    `python` 을 주면 인터프리터를 바꿔 끼울 수 있다 (원격은 로컬 conda 경로가 아니다).
    `rename_map` 은 호출부가 `resolve_rename_map()` 으로 미리 구해서 넘긴다.
    """
    args = [python or settings.grpc_python, "-m", "lerobot.scripts.lerobot_train"]

    # --policy.path와 --policy.type은 동시에 사용 불가
    has_pretrained = bool(params.get("pretrained_path"))
    # ⚠ 프리셋이 켜져 있으면 LeRobot 은 `--optimizer.*` 를 **통째로 버리고** 정책 config 의
    #   `optimizer_lr` 로 optimizer 를 다시 만든다(TrainPipelineConfig.validate). 화면의
    #   Learning Rate 칸이 그렇게 말없이 무시됐다 — 프리셋에서는 정책 쪽 필드로 보낸다.
    preset = params.get("use_policy_training_preset", True)

    for key, value in params.items():
        if has_pretrained and key == "policy_type":
            continue  # pretrained_path가 있으면 policy_type 스킵
        if preset and key == "learning_rate":
            continue  # 아래에서 --policy.optimizer_lr 로
        cli_flag = TRAIN_ARGS_MAP.get(key)
        if cli_flag is None:
            continue
        if isinstance(value, bool):
            args.append(f"{cli_flag}={'true' if value else 'false'}")
        else:
            args.append(f"{cli_flag}={value}")

    # policy.push_to_hub는 기본 True → repo_id 없으면 validate()에서 에러.
    # 로컬 학습(policy_repo_id 미지정)이면 Hub 푸시를 명시적으로 비활성화.
    # ⚠ 클라우드 학습에서는 이게 **체크포인트 회수 경로를 지우는 설정**이다
    #   (feature/cloud-training.md §6) → 러너별로 갈라야 한다.
    if not params.get("policy_repo_id"):
        args.append("--policy.push_to_hub=false")

    if preset and params.get("learning_rate"):
        args.append(f"--policy.optimizer_lr={params['learning_rate']}")

    image_aug = params.get("image_aug") or "off"
    if image_aug not in IMAGE_AUG_MODES:
        raise ValueError(f"image_aug 는 {IMAGE_AUG_MODES} 중 하나여야 합니다: {image_aug!r}")
    if image_aug != "off":
        args.append("--dataset.image_transforms.enable=true")
    if image_aug == "photometric":
        args.append("--dataset.image_transforms.tfs=" + json.dumps(_PHOTOMETRIC_TFS, separators=(",", ":")))

    # use_policy_training_preset=false면 scheduler 필수 → 기본값 자동 추가
    if not params.get("use_policy_training_preset", True):
        if not any(a.startswith("--scheduler.type") for a in args):
            args.append("--scheduler.type=diffuser")

    # resume: --policy.path와 함께 사용 불가 (checkpoint_path가 None이 되어 에러)
    if params.get("resume") and not has_pretrained:
        args.append("--resume=true")

    # 정책별 config 오버라이드: --policy.<field>=<value>
    # pretrained_path가 있으면 아키텍처(`arch`)는 체크포인트 config로 고정 → 그 값만 뺀다.
    # ⚠ 학습 스위치(freeze_vision_encoder 등)는 이어 학습에서도 실어야 한다 — 화면도 arch 만
    #   가리고 스위치는 보여 준다. 예전에는 통째로 버려서, 화면에서 꺼도 체크포인트 값(동결)으로
    #   학습됐다 (2026-10-28 발견).
    policy_params = params.get("policy_params") or {}
    if has_pretrained:
        policy_params = _finetune_overrides(params.get("policy_type") or "", policy_params)
    for k, v in policy_params.items():
        val = "true" if v is True else "false" if v is False else v
        args.append(f"--policy.{k}={val}")

    # SmolVLA를 처음부터 학습할 때 load_vlm_weights를 빠뜨리면 LeRobot 기본값(false)이 적용되어
    # VLM 전체(SigLIP 비전 인코더 포함)가 랜덤 초기화된다. freeze_vision_encoder 기본값이 true라
    # 그 랜덤 가중치는 학습조차 되지 않는다. UI가 값을 보내지 않는 경우(오래된 localStorage 등)를
    # 위한 안전망. 파인튜닝(has_pretrained)은 체크포인트에서 가중치가 오므로 false가 정상이다.
    # SmolVLA-S 는 SmolVLAConfig 를 상속해 같은 기본값(false)을 물려받는다.
    if (
        params.get("policy_type") in _VLM_WEIGHT_POLICIES
        and not has_pretrained
        and "load_vlm_weights" not in policy_params
    ):
        args.append("--policy.load_vlm_weights=true")

    # Diffusion/VQ-BeT 는 `pretrained_backbone_weights` 기본값이 **None** 이라
    # ResNet18 이 랜덤 초기화된다 (`get_model(..., weights=None)`).
    # smolvla 의 `load_vlm_weights=False` 와 정확히 같은 함정이다.
    #
    # ACT 만 기본값이 `ResNet18_Weights.IMAGENET1K_V1` 이라 그대로 둬도 된다 —
    # 그래서 ACT 는 베이스 체크포인트를 받을 필요가 없다.
    if (
        params.get("policy_type") in _IMAGENET_BACKBONE_POLICIES
        and not has_pretrained
        and "pretrained_backbone_weights" not in policy_params
    ):
        args.append("--policy.pretrained_backbone_weights=ResNet18_Weights.IMAGENET1K_V1")

    rename_map = params.get("rename_map") or rename_map
    if rename_map:
        args.append(f"--rename_map={_compact_json(rename_map)}")

    return args



# ── 레코딩 ──

RECORD_ARGS_MAP: dict[str, str] = {
    "robot_type": "--robot.type",
    "robot_port": "--robot.port",
    "robot_id": "--robot.id",
    "robot_cameras": "--robot.cameras",
    "teleop_type": "--teleop.type",
    "teleop_port": "--teleop.port",
    "teleop_id": "--teleop.id",
    # SO-101 리더 전용 — 정합 앵커를 읽을 팔로워 (recording.py 가 robot_port 로 채운다)
    "teleop_follower": "--teleop.follower",
    # SO-101 리더 전용 — 거치 방향(180°). so101d 가 아는 값을 recording.py 가 채운다
    "teleop_flipped": "--teleop.flipped",
    # ── 양팔 (bi_piper_*) — 중첩 설정 인자. draccus 는 점 경로를 그대로 받으므로
    # 평면 매핑으로 충분하다. 단팔 키(robot_port 등)와 섞어 쓰면 안 된다 —
    # 조립은 recording.py 가 모드에 따라 어느 한쪽 키 집합만 넣는 것으로 보장한다.
    "left_robot_port": "--robot.left_arm_config.port",
    "right_robot_port": "--robot.right_arm_config.port",
    "left_robot_cameras": "--robot.left_arm_config.cameras",
    "right_robot_cameras": "--robot.right_arm_config.cameras",
    "left_teleop_port": "--teleop.left_arm_config.port",
    "right_teleop_port": "--teleop.right_arm_config.port",
    "repo_id": "--dataset.repo_id",
    "single_task": "--dataset.single_task",
    "num_episodes": "--dataset.num_episodes",
    "fps": "--dataset.fps",
    "episode_time_s": "--dataset.episode_time_s",
    "reset_time_s": "--dataset.reset_time_s",
    "streaming_encoding": "--dataset.streaming_encoding",
    "vcodec": "--dataset.vcodec",
    "encoder_threads": "--dataset.encoder_threads",
    "encoder_queue_maxsize": "--dataset.encoder_queue_maxsize",
    "push_to_hub": "--dataset.push_to_hub",
    "private": "--dataset.private",
    "display_data": "--display_data",
    "play_sounds": "--play_sounds",
}


RECORD_WRAPPER_PATH = str(Path(__file__).resolve().parents[3] / "wrapper" / "start_record.py")


def build_record_args(params: dict) -> list[str]:
    """레코딩 CLI 인자 빌더."""
    args = [settings.grpc_python, "-u", RECORD_WRAPPER_PATH]
    # 미리보기와 실행이 같은 조립기를 쓰므로 여기서 한 번만 바꾸면 둘 다 맞는다
    params = {
        **params,
        "robot_type": resolve_robot_type(params.get("robot_type", "")),
        "teleop_type": resolve_teleop_type(params.get("teleop_type", "")),
        # ⚠ LeRobot 기본값(True)을 그대로 두면 `log_say`가 `spd-say`를 실행하려다
        # FileNotFoundError로 **레코딩 전체를 죽인다** (컨테이너엔 스피커도
        # speech-dispatcher도 없다 — 서버가 소리를 낸들 아무도 못 듣는다).
        "play_sounds": False,
    }

    for key, value in params.items():
        cli_flag = RECORD_ARGS_MAP.get(key)
        if cli_flag is None:
            continue
        if isinstance(value, bool):
            args.append(f"{cli_flag}={'true' if value else 'false'}")
        elif isinstance(value, dict):
            # ⚠ 빈 dict 는 **안 싣는다.** LeRobot 쪽 기본값이 어차피 `{}` 라
            #   뜻이 같은데, 실으면 그 필드가 없는 설정(양팔의 `cameras`)에서
            #   "필드가 유효하지 않다" 로 죽는다. 없는 것과 비어 있는 것을
            #   구분할 이유가 여기엔 없다.
            if not value:
                continue
            import json
            args.append(f"{cli_flag}={json.dumps(value, separators=(',', ':'))}")
        else:
            args.append(f"{cli_flag}={value}")

    if params.get("resume"):
        args.append("--resume=true")

    return args
