from pydantic import Field
from pydantic_settings import BaseSettings
import sys
import os
from pathlib import Path
import json
import logging

_logger = logging.getLogger(__name__)

_BACKEND_DIR = Path(__file__).resolve().parents[2]  # backend/


def _model_paths_file(config_dir: Path) -> Path:
    return config_dir / "model_paths.json"


def _load_model_paths(config_dir: Path) -> list[str]:
    """UI에서 추가한 스캔 경로. 없으면 빈 목록 (기본 경로는 Settings.model_paths가 결정)."""
    f = _model_paths_file(config_dir)
    if f.exists():
        try:
            return json.loads(f.read_text())
        except Exception:
            _logger.warning("model_paths.json 파싱 실패, 무시함: %s", f)
    return []


def _save_model_paths(config_dir: Path, paths: list[str]) -> None:
    f = _model_paths_file(config_dir)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(paths, indent=2))


def _disk_threshold_file(config_dir: Path) -> Path:
    return config_dir / "disk_threshold.json"


def _load_disk_threshold(config_dir: Path) -> float | None:
    """설정 화면에서 저장한 임계치. 없거나 깨졌으면 None → env/기본값."""
    f = _disk_threshold_file(config_dir)
    if f.exists():
        try:
            v = float(json.loads(f.read_text())["threshold_gb"])
            if v > 0:
                return v
        except Exception:
            _logger.warning("disk_threshold.json 파싱 실패, 무시함: %s", f)
    return None


class Settings(BaseSettings):
    # 서버
    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # 이 기기의 로봇 식별자. 로봇마다 별도 인스턴스로 배포하므로 기기별 설정이다.
    # 데이터셋 repo 네이밍({org}/{robot_id}_{task}_{date})과 에피소드 메타데이터가
    # 이 값을 쓴다 — 없으면 사람이 매번 손으로 정하게 되고 반드시 틀린다.
    # 비워두면 호스트명을 쓴다.
    robot_id: str = ""

    # HuggingFace API 엔드포인트. 비우면 huggingface.co.
    # 사내 자체 Hub(HF API 호환)로 옮길 때 이 하나만 바꾸면 백엔드와
    # **LeRobot subprocess 까지** 함께 방향이 바뀐다 — huggingface_hub 가
    # HF_ENDPOINT 환경변수를 기본으로 읽기 때문이다 (ROADMAP 참고).
    hf_endpoint: str = ""

    # CORS
    cors_origins: list[str] = ["http://localhost:5173"]

    # ── 경로 ──
    # 기본값은 호스트(직접 실행) 기준. 도커에서는 compose가 /data/* 로 덮어쓴다.
    # 절대경로만 사용한다 (CWD가 바뀌어도 같은 곳을 가리켜야 함).
    models_dir: Path = Path.home() / ".cache" / "huggingface" / "hub"
    datasets_dir: Path = Path.home() / ".cache" / "huggingface" / "hub"
    lerobot_dir: Path = Path.home() / ".cache" / "huggingface" / "lerobot"

    # 사용자 설정/세션 (model_paths.json, 프리셋, 카메라·로봇 세션)
    config_dir: Path = Path.home() / ".config" / "piper-web"
    # 로봇 CAN 설정. config_dir 와 별개인 이유는 기존 호스트 파일 위치를 유지하기 위함.
    robot_config_path: Path = Path.home() / "piper_config.json"
    # 앱이 생성하는 로그/기록 (eval_logs, debug)
    log_dir: Path = _BACKEND_DIR / "data"
    # 사용자가 업로드한 커스텀 검출 가중치 (.pt). HF 캐시(models_dir)와 별개 —
    # 저긴 허브 구조라 흩어진 .pt 를 스캔할 곳이 못 된다.
    detector_models_dir: Path = _BACKEND_DIR / "data" / "detector_models"
    # 검출 학습용 이미지 데이터셋 (feature/detector-training.md). LeRobot 데이터셋
    # (datasets_dir)과 완전히 다른 물건이라 섞지 않는다.
    detector_datasets_dir: Path = _BACKEND_DIR / "data" / "detector_datasets"
    # 이 기계에서 구운 길 모델 (feature/ai-ik-solver.md §5-6). LeRobot 모델 폴더와 섞지 않는다 — 과제 정책이 아니다.
    goal_models_dir: Path = _BACKEND_DIR / "data" / "goal_models"
    # 사용자가 설치한 플러그인 폴더 (feature/plugins.md). 저장소의 번들 예제(`<repo>/plugins/`)는
    # 레지스트리가 함께 읽는다. 실행 중 설정·venv 는 이 아래 `.runtime/<name>/` 에.
    plugins_dir: Path = _BACKEND_DIR / "data" / "plugins"
    # 장치 확장의 데이터 디렉토리들 — `<여기>/<name>/run/ui.sock` 이 확장 화면 (feature/pika.md §2).
    # 호스트 unitd 가 `<데이터 루트>/ext/<name>` 에 만든다. 컨테이너는 그 루트를 /data 로 본다(PIPER_EXT_DIR=/data/ext).
    ext_dir: Path = Path(os.environ.get("PIPER_DATA_ROOT") or "/srv/piper-data") / "ext"

    # 사람이 만든 시뮬 장면 (feature/sim-scene-editor.md). config_dir 아래인 이유:
    # 카메라 프로파일·프리셋과 같은 성격(사람이 쓴 작은 JSON)이고, 컨테이너에서 그 경로가
    # 이미 데이터 루트(/data/config)로 마운트돼 있어 **새 마운트가 필요 없다**.
    # ⚠ wheel 안(`piper_sim/assets/`)에 두면 안 된다 — 고칠 때마다 릴리스가 필요하고,
    #   릴리스를 건너뛴 호스트는 옛 세계에 갇힌다(.120, 2026-09-16).
    @property
    def sim_scenes_dir(self) -> Path:
        return self.config_dir / "sim_scenes"

    # 모델 스캔 루트. ':' 로 구분 (PATH 형식). 비우면 models_dir 하나만 스캔.
    # 필드명이 model_ 로 시작하면 pydantic 보호 네임스페이스와 충돌하므로 alias 로 매핑.
    scan_paths: str = Field(default="", validation_alias="PIPER_MODEL_PATHS")

    @property
    def model_paths(self) -> list[Path]:
        """스캔 루트 = 환경변수(또는 models_dir) + UI에서 추가한 경로."""
        base = [p for p in self.scan_paths.split(":") if p] or [str(self.models_dir)]
        merged = list(dict.fromkeys(base + _load_model_paths(self.config_dir)))
        return [Path(p) for p in merged]

    @property
    def disk_threshold_gb(self) -> float:
        """디스크 경고 임계치 — 설정 화면 저장값(파일)이 env/기본값을 이긴다.

        UI 로 바꾼 값이 env 에 눌리면 "저장했는데 재시작하니 돌아왔다" 가 된다 —
        model_paths 와 같은 이유의 파일 오버라이드다.
        """
        return _load_disk_threshold(self.config_dir) or self.disk_warning_threshold_gb

    def set_disk_threshold(self, gb: float) -> float:
        f = _disk_threshold_file(self.config_dir)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"threshold_gb": gb}))
        return gb

    def add_model_path(self, path: str) -> list[str]:
        paths = _load_model_paths(self.config_dir)
        if path not in paths:
            paths.append(path)
            _save_model_paths(self.config_dir, paths)
        return paths

    def remove_model_path(self, path: str) -> list[str]:
        paths = _load_model_paths(self.config_dir)
        paths = [p for p in paths if p != path]
        _save_model_paths(self.config_dir, paths)
        return paths

    # 카메라 전송 방식 (refactor/camera-transport.md).
    #
    #   "shm"    — 발행자가 장치를 독점하고 wrapper 는 `/dev/shm` 에서 픽셀만 읽는다.
    #              해제 춤이 사라지고 JPEG 이중압축도 없다. **기본값.**
    #   "direct" — wrapper 가 v4l2/RealSense 를 **직접 연다** (옛 방식, 폴백).
    #              그래서 추론 전에 웹이 쥔 카메라를 해제해야 하고,
    #              컨테이너는 privileged + /dev 마운트가 필요하다.
    #
    # 기본값이 "shm" 인 이유: 실기로 추론·녹화가 shm 경로로 도는 것을 확인했고
    # (refactor/camera-transport.md), 스트림 이름 기준 카메라
    # (feature/stream-based-cameras.md)가 shm 을 전제한다. 배포(.env·compose)는 이미 shm 이다.
    # 되돌리기는 이 값 하나다.
    camera_transport: str = "shm"

    # 로봇 전송 방식 (refactor/robot-transport.md). 카메라와 **같은 모양의 스위치**다.
    #
    #   "direct" — wrapper 가 CAN 을 **직접 연다** (`robot.type=piper_follower`).
    #              그래서 게이트웨이의 `robot_manager` 와 CAN 버스를 나눠 쓰고,
    #              `_clear_arm_errors` 를 "subprocess 기동 전 / 정지 후"에 부르는
    #              암묵적 순서 프로토콜이 필요하다.
    #   "shm"    — CAN 소유자가 상태를 발행하고 wrapper 는 프록시 드라이버로
    #              `/dev/shm` 만 만진다 (`robot.type=piper_follower_shm`).
    #              CAN 경합이 사라지고 컨테이너에서 `network_mode: host` 도 빠진다.
    #
    # 기본값이 "direct" 인 이유는 카메라와 같다: **실기로 제어 지연을 비교한 뒤에 바꾼다.**
    robot_transport: str = "direct"

    # 학습 러너 (ROADMAP 3b-6).
    #
    #   "local"   — subprocess 를 게이트웨이 자식으로 띄운다 (지금까지의 방식).
    #               게이트웨이가 죽으면 학습은 계속 도는데 **화면에서 사라진다.**
    #   "systemd" — 사용자 유닛으로 띄운다. 재시작해도 살아있고 journald 로
    #               로그까지 이어 읽는다.
    #
    # 기본값이 "local" 인 이유는 카메라·로봇 전송과 같다: **실기로 확인한 뒤 바꾼다.**
    # ⚠ `systemd` 는 `loginctl enable-linger` 가 켜져 있어야 의미가 있다 —
    # 안 켜져 있으면 로그아웃 시 학습이 함께 죽는다(이 프로젝트가 이미 겪었다).
    # ⚠ 학습만이 아니다. 정책 서버처럼 **오래 도는 보조 프로세스**도 같이 따른다 —
    # 하나는 유닛이고 하나는 자식이면 재시작 동작이 갈려서 더 헷갈린다.
    process_runner: str = "local"

    # 원격 학습 (ROADMAP 3b-3.5-4 / feature/cloud-training.md 4단계).
    #
    # 비면 로컬. 채우면 **학습만** 그 호스트의 tmux 세션에서 돈다 — 추론·녹화는
    # 하드웨어가 여기 있으므로 따라가지 않는다. `process_runner` 와 별개의 레버인
    # 이유가 이것이다.
    #
    #   PIPER_TRAIN_SSH_HOST=<사용자>@<로봇호스트>
    #
    # ⚠ 데이터셋을 옮기지 않는다. 원격이 데이터셋을 **이미 볼 수 있어야** 한다
    # (사내 GPU 서버·NFS·미리 복사). 전송은 cloud-training 5~7단계다.
    # ⚠ 키 인증이 전제다 — `BatchMode=yes` 라 암호를 물으면 그 자리에서 실패한다.
    train_ssh_host: str = ""
    # 원격에 스크립트와 로그를 두는 자리. tmux 세션 이름과 짝이다.
    # ⚠ 기본값에 `~` 를 쓰지 않는다. 경로를 `shlex.quote` 로 감싸 보내므로
    # `'~/.piper'` 가 되어 **틸데가 안 펼쳐진다.** ssh 명령은 홈에서 시작하니
    # 상대경로면 같은 자리를 가리킨다.
    train_ssh_workdir: str = ".piper/train"

    #: 원격 학습이 부를 파이썬. **로컬 절대경로가 아니다.**
    #:
    #: ⚠ 학습 이미지의 venv 는 `/opt/venv` 이고, 그 경로는 **SSH 로그인 셸의 PATH 에
    #: 없다**(실측: `bash -lc 'echo $PATH'` 에 `/opt/venv/bin` 이 안 나온다). 그래서
    #: 기본값을 `python` 으로 두면 `lerobot` 을 못 찾는다 — 절대경로여야 한다.
    train_remote_python: str = "/opt/venv/bin/python"

    # 버스 (Redis) — ZMQ 소켓 3개(5555 파라미터 / 5556 프리뷰 / 5557 녹화제어)를
    # 대체한다 (refactor/daemon-split.md 3단계). 주소가 3개에서 1개로 줄었다.
    # 비워두면 `piper_bus` 기본값(`PIPER_REDIS_URL` 또는 localhost:6379/0)을 쓴다.
    redis_url: str = ""

    # E-stop
    estop_heartbeat_interval_ms: int = 500
    estop_timeout_ms: int = 2000

    # 디스크 용량 경고 임계치 (GB)
    disk_warning_threshold_gb: float = 10.0

    #: 프론트 빌드(`frontend/dist`)를 게이트웨이가 직접 준다 — nginx 컨테이너가 없는 Mac 네이티브용
    #: (feature/mac-host.md §4-7, `app/core/frontend.py`). 비우면 안 준다(Linux 는 nginx 가 준다).
    frontend_dist: str = ""

    # 디버그 모드에서 추론 데이터를 기록할 폴더 (wrapper에 PIPER_DEBUG_DIR로 전달)
    debug_dir: str = "/tmp/piper_debug"

    # 실행 경로
    # 로컬 wrapper 용 python. **`grpc_python` 과 같은 이유로 같은 기본값이다** —
    # 아래 주석을 그대로 읽으면 된다.
    #
    # ⚠ 예전 기본값은 그냥 `"python"` 이었다. 셸에서 띄우던 동안은 conda 가 PATH 에
    # 있어 맞았지만, 게이트웨이를 systemd 유닛으로 옮기자 유닛 PATH 에 conda 가 없어
    # `[Errno 2] No such file or directory` 로 추론이 안 떴다. **어느 파일인지도 안
    # 나와서** 모델 경로 문제로 보였다. PATH 에 기대지 않는다.
    local_python: str = sys.executable
    # gRPC wrapper·정책 서버용 python.
    #
    # ⚠ **홈 경로를 박아두지 않는다.** 예전 기본값은 `~/miniconda3/bin/python` 이었는데,
    # 컨테이너에서는 `$HOME=/root` 라 그런 파일이 **없다** — 원격 추론을 붙이려다
    # .120 에서 정확히 이걸로 막혔다. 지금 도는 인터프리터가 정답이다:
    # 호스트면 conda, 컨테이너면 `/opt/venv/bin/python` 으로 저절로 맞는다.
    # 다른 것을 쓰려면 `PIPER_GRPC_PYTHON` 으로 덮어쓴다.
    grpc_python: str = sys.executable
    hf_cli: str = ""  # HuggingFace CLI(`hf`) 경로 (빈 문자열이면 자동 탐색 — `hf` 가 먼저다)

    # ── 외부 LLM 판단 클라이언트 (feature/llm-integration.md) ──
    # 전부 기기별 설정이다 — 온프레미스 여부가 기기 속성이라서.
    # API 키는 PIPER_ 접두사가 아니라 SDK 표준 `ANTHROPIC_API_KEY` 를 환경에서 읽는다.
    llm_provider: str = "anthropic"   # anthropic | openai_compat(로컬 vLLM/Ollama)
    llm_model: str = "claude-opus-5"  # openai_compat 이면 로컬 모델명 (예: qwen2.5:7b-instruct)
    llm_base_url: str = ""            # openai_compat 전용 — /v1 까지 (예: http://127.0.0.1:11434/v1)
    llm_api_key: str = ""             # openai_compat 전용 — vLLM --api-key 등 (Ollama 는 불필요)
    # ⚠ PIPER_ 접두사 필드는 .env 를 읽지만 **프로세스 환경으로 내보내지 않는다** —
    # SDK 가 스스로 읽을 수 없으므로 여기서 별칭으로 받아 클라이언트에 넘긴다.
    anthropic_api_key: str = Field("", validation_alias="ANTHROPIC_API_KEY")

    # ── 외부 제어 API (feature/external-api.md) ──
    # 기기별 설정. 빈 문자열이면 `/api/ext/*` 전체가 503 — 켜는 것이 명시적 행위다.
    api_token: str = ""
    # 외부 에이전트가 팔을 직접 움직이는 문 (feature/llm-direct-control.md §6). `off` | `sim`(시뮬 팔만) | `on`(실물까지 —
    # 여는 기준은 §8-3, 세션마다 사람이 비밀번호로 허락한다). ⚠ **화면에서 못 바꾼다** — 바꿀 수 있으면 화면을 누르는 모델도 바꾼다.
    ext_motion: str = "off"
    # 실물 조종에서 에이전트에게 보여 줄 카메라(스트림 이름, 쉼표로). 에이전트가 이 화면을 밖으로 보낸다 — 비면 하나도 안 준다.
    ext_cameras: str = ""

    @property
    def resolved_robot_id(self) -> str:
        """설정된 robot_id, 없으면 호스트명."""
        if self.robot_id:
            return self.robot_id
        import socket
        return socket.gethostname()

    # env_file 도 절대경로로. 상대경로면 실행 CWD 에 따라 .env 가 조용히 무시된다.
    model_config = {"env_prefix": "PIPER_", "env_file": str(_BACKEND_DIR / ".env")}


settings = Settings()
