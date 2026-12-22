# syntax=docker/dockerfile:1
#
# 백엔드 이미지 — **회사 코드만.** 서드파티 스택은 베이스에 있다.
# 빌드 컨텍스트는 레포 루트(docker-compose 의 context: .)라서 backend/ wrapper/ vendor/ 를 모두 볼 수 있다.
#
# ⚠ 베이스가 먼저 있어야 한다. 없으면 `./deploy/build-base.sh` 가 만든다 —
#   `release.sh` 는 알아서 확인한다.
# ⚠ **아래 기본값은 `backend/BASE_VERSION` 과 같아야 한다.** 테스트가 강제한다
#   (`test_release.py::test_the_base_tag_is_single_sourced`).
ARG BASE_TAG=cu130-4
FROM piper-web-base:${BASE_TAG}

# ⚠ **레이어 순서가 곧 릴리스 크기다.** 릴리스마다 안 바뀌는 것(계약 패키지·vendor·
#   의존성)이 위, 매번 바뀌는 것(앱 소스·호스트 번들·버전 ENV)이 아래다. 순서가
#   흐트러지면 아무 에러 없이 조용히 매번 수백 MB 를 다시 굽고 다시 올린다 —
#   v0.4.19 까지가 그랬다(30 레이어 중 11개 390MB 가 릴리스마다 새로 나갔다).
#   `test_release.py::test_the_dockerfile_keeps_what_changes_every_release_last` 가 지킨다.

# ── 버스·shm 계약 패키지 ──
# 게이트웨이와 데몬이 **공유하는 계약**이다. 데몬 자체(rsd/camerad/robotd)는
# 호스트 systemd 로 뜨지만, 이 컨테이너 안의 LeRobot 프로세스가 같은 포맷으로
# 세그먼트를 읽고 같은 큐로 말해야 하므로 계약 패키지는 여기에도 들어간다.
COPY bus/ /tmp/pkg/bus/
COPY shm/ /tmp/pkg/shm/
COPY plugin-sdk/ /tmp/pkg/plugin-sdk/
COPY robot/ /tmp/pkg/robot/
COPY phase/ /tmp/pkg/phase/
# custom_policies: 배포명 `lerobot_policy_piper` (ACT-S·SmolVLA-S·ACT-DINOv3) — lerobot-train 이 접두사로 자동 import 한다 (feature/act-s.md §2)
COPY custom_policies/ /tmp/pkg/custom_policies/
# so101: 데몬(so101d)은 호스트지만 **관절 매핑 표**(`piper_so101.relay_map`)는 게이트웨이의
# 릴레이와, 이 컨테이너 안에서 도는 녹화 프로세스의 `so101_leader_shm` 드라이버가 읽는다.
# 없으면 SO-101 리더로 릴레이·수집을 시작하는 순간 ModuleNotFoundError 다. 순수
# 파이썬이다 — Feetech SDK 는 데몬의 feetech.py 안에서만 늦게 import 되니 여기엔 없다.
COPY so101/ /tmp/pkg/so101/
# cam: 장치를 여는 것은 camerad(호스트)뿐이지만, **순수 데이터·알고리즘은 게이트웨이도 읽는다** —
# 프로파일 저장·적용(`controls.AUTO_SWITCHES`·`DEPENDENT_CONTROLS`), 조명 감시(`lighting.Judge`),
# 컨트롤 단위(`controls.unit_for`), 정렬 태그(`tags.detect`), 데이터셋 조명 지표.
# ⚠ 이게 빠져 있어서 배포판에서만 카메라 프로파일 저장이 500 이었다 —
#   `ModuleNotFoundError: No module named 'piper_cam'` (실기 NUC, 2026-09-15). 개발 머신은
#   저장소에서 돌아 우연히 보였을 뿐이다. 장치는 여전히 안 연다(그건 camerad 의 일이다).
COPY cam/ /tmp/pkg/cam/
# sim: 세계를 도는 것은 simd(호스트)뿐이지만, **장면 명세는 게이트웨이도 읽는다** —
# 사람이 만든 장면 JSON 을 저장 전에 검증하고(`scene_spec.validate`) 목록을 그린다.
# ⚠ `--no-deps` 라 mujoco 는 안 딸려 온다. `scene_spec` 은 mujoco 없이 import 된다
#   (굽는 함수 안에서만 늦게 import). 게이트웨이는 세계를 굽지 않는다 — 그건 simd 의 일이다.
COPY sim/ /tmp/pkg/sim/
# timm 은 custom_policies 의 의존성이다(ACT-DINOv3 백본) — `--no-deps` 라 따로 깐다. 순수 파이썬 3MB 이고
# 의존성(torch·torchvision·huggingface_hub·safetensors)은 이미 있어 여기서도 `--no-deps` 다.
# 핀은 학습 이미지(deploy/train/install-stack.sh)와 같아야 한다 — test_train_image.py 가 대조한다.
RUN pip install --no-deps /tmp/pkg/bus /tmp/pkg/shm /tmp/pkg/plugin-sdk /tmp/pkg/robot /tmp/pkg/phase /tmp/pkg/custom_policies \
        /tmp/pkg/so101 /tmp/pkg/cam /tmp/pkg/sim \
    && pip install --no-deps "timm==1.0.30" \
    && pip install redis \
    && rm -rf /tmp/pkg

# ── 내부 패키지 (vendor/) : 이미 설치된 의존성 재해석 방지로 --no-deps ──
# ⚠ **shm 플러그인 둘이 빠지면 `type: "shm"` 카메라·`piper_follower_shm` 로봇이
# 등록되지 않아** draccus 가 "unrecognized robot.type" 으로 죽는다.
COPY vendor/ /tmp/vendor/
RUN pip install --no-deps /tmp/vendor/wego_piper \
    && pip install --no-deps /tmp/vendor/lerobot_robot_piper \
    && pip install --no-deps /tmp/vendor/lerobot_camera_pipershm \
    && pip install --no-deps /tmp/vendor/lerobot_robot_pipershm \
    && rm -rf /tmp/vendor

# ── 백엔드 의존성 (fastapi/uvicorn/pyzmq/pandas/plotly/anthropic + pyrealsense2) ──
# ⚠ **소스보다 먼저.** pyproject 만 먼저 복사해 의존성을 깔고, 소스는 뒤에 얹어
#   `--no-deps` 로 설치한다. 소스와 같은 레이어에 두면 한 줄 고칠 때마다 이 162MB
#   가 다시 구워지고 다시 올라간다. pyproject 가 바뀔 때만 여기가 다시 돈다.
#   pip 에는 "의존성만" 이 없어서 tomllib 로 목록을 뽑는다 — pyproject 의
#   `dependencies` + `[realsense]` 그대로, 다른 데 두 번 적지 않는다.
COPY backend/pyproject.toml /tmp/backend-deps/pyproject.toml
RUN python -c 'import tomllib; p = tomllib.load(open("/tmp/backend-deps/pyproject.toml", "rb"))["project"]; print("\n".join(p["dependencies"] + p["optional-dependencies"]["realsense"]))' \
        > /tmp/backend-deps/requirements.txt \
    && pip install -r /tmp/backend-deps/requirements.txt \
    && rm -rf /tmp/backend-deps

# ── 앱 소스: cli_mapping 의 parents[3] 상대경로(/app/backend ↔ /app/wrapper) 유지 ──
WORKDIR /app
COPY backend/ /app/backend/
COPY wrapper/ /app/wrapper/
# 정책 스펙 — `core/policy_spec.py` 가 저장소 루트(/app)의 `policies/` 에서 읽는다.
# 빠뜨리면 정책 목록이 **통째로 비고**, 학습·추론 화면이 아무것도 못 고른다.
COPY policies/ /app/policies/
# ⚠ **이게 없어서 컨테이너에서 비전 기능이 통째로 죽어 있었다.** 라우터가
#   `parents[3]/daemons/<name>.py` 를 subprocess 로 실행하는데(=`/app/daemons/`),
#   이미지에는 그 디렉토리가 아예 없었다. 개발 머신처럼 저장소에서 게이트웨이를
#   띄운 경우에만 동작했다.
#   ※ `/opt/piper-host/daemons` 와 내용은 같지만 쓰임이 다르다 — 저쪽은 호스트로
#     꺼내 쓰는 것이고, 이쪽은 이 컨테이너가 직접 실행하는 것이다.
COPY daemons/ /app/daemons/
# 길 모델을 굽는 도구 셋 — `wrapper/goal_bake.py` 가 부른다. `tools/` 의 나머지는 `.dockerignore` 가 막는다.
COPY tools/ /app/tools/

# ── 데이터 경로 계약 ──
# 컨테이너 내부 경로는 호스트와 무관한 고정 상수다. 호스트 디렉토리는 compose 가
# <DATA_ROOT>:/data 단일 마운트로 붙인다. 바꾸려면 compose environment 로 덮어쓴다.
# ※ Path.home() 은 컨테이너에서 /root 라 호스트와 갈리므로 경로 근거로 쓰지 않는다.
ENV HF_HOME=/data/hf \
    PIPER_MODELS_DIR=/data/hf/hub \
    PIPER_DATASETS_DIR=/data/hf/hub \
    PIPER_LEROBOT_DIR=/data/hf/lerobot \
    PIPER_CONFIG_DIR=/data/config \
    PIPER_ROBOT_CONFIG_PATH=/data/config/piper_config.json \
    PIPER_LOG_DIR=/data/logs \
    PIPER_DEBUG_DIR=/data/logs/debug \
    PIPER_MODEL_PATHS=/data/hf/hub:/data/outputs/train

# 앱 자체 — 의존성은 위에서 깔았으니 `--no-deps`. 여기가 다시 도는 건 몇 초·몇 KB 다.
RUN pip install --no-deps -e /app/backend

# LeRobot train 의 기본 output_dir 은 CWD 상대(`outputs/train/...`)이고 우리가 바꿀 수
# 없다. CWD(/app/backend) 아래 심볼릭 링크를 걸어 체크포인트가 마운트로 떨어지게 한다.
# (.dockerignore 가 backend/outputs 를 제외하므로 이 자리는 비어 있다.
#  빌드 시점엔 /data 가 아직 없어 dangling 이므로 pip install 이후에 만든다)
RUN ln -s /data/outputs /app/backend/outputs

# ── 호스트 쪽 코드 — **도커 바깥에서 도는 것들** ──────────────────────────
# 데몬·wheel·udev·compose·apply.sh. 설치할 때 꺼내서 호스트에 깐다.
#
# ⚠ **사용자에게는 스크립트 하나만 준다.** 나머지는 전부 `docker pull` 로 온다.
#   파일을 여러 개 주면 하나를 빠뜨리고, 빠뜨린 것은 늘 나중에 엉뚱한 증상으로
#   드러난다. 비용은 실측 **207KB**(이 이미지의 0.0057%)다.
#
# ⚠ **맨 마지막 레이어다.** 여기가 위로 올라가면 데몬 한 줄에 그 아래 레이어가 전부
#   다시 구워진다. ENV·WORKDIR·CMD 는 0B 메타라 뒤에 와도 상관없다.
#
# ⚠ `.hostside/` 는 `deploy/stage-hostside.sh` 가 만든다(gitignore 됨).
#   없으면 이 COPY 가 실패한다 — 그게 맞다. 빈 채로 구워 놓고 설치 때
#   "파일이 없다"로 만나는 것보다 여기서 죽는 편이 낫다.
#   `release.sh` 는 알아서 먼저 부른다.
COPY .hostside/ /opt/piper-host/

# 릴리스 태그가 곧 버전이다 — release.sh 가 --build-arg 로 박는다. 앱은 자기 버전을
# 모르므로(package.json 0.0.0) 이게 게이트웨이가 "나는 v0.4.5" 라고 말할 첫 근거다
# (feature/version-update.md §2). 없으면 매니페스트, 그다음 git.
# ⚠ **RUN 이 전부 끝난 뒤에 온다.** ARG/ENV 는 그 아래 모든 RUN 의 캐시 키에 들어가서,
#   맨 위에 두면 태그가 바뀔 때마다 — 즉 릴리스마다 — 소스가 안 바뀐 pip install 까지
#   전부 다시 돈다. 여기서는 어떤 RUN 도 뒤따르지 않으니 메타데이터만 바뀐다.
ARG PIPER_VERSION=unknown
ENV PIPER_VERSION=${PIPER_VERSION}

# 두 python 진입점 모두 이 venv 를 가리키게 함 (compose 에서 override 가능)
ENV PIPER_LOCAL_PYTHON=/opt/venv/bin/python \
    PIPER_GRPC_PYTHON=/opt/venv/bin/python \
    PIPER_PLUGINS_DIR=/data/plugins \
    PIPER_GOAL_MODELS_DIR=/data/goal_models \
    PIPER_EXT_DIR=/data/ext

WORKDIR /app/backend
EXPOSE 8000

# /data 는 런타임 마운트라 빌드 시 mkdir 해봐야 가려진다. 기동 직전에 만든다.
# subprocess/ZMQ 상태가 인메모리라 단일 워커 고정, --reload 없음
CMD ["sh", "-c", "mkdir -p /data/hf /data/outputs/train /data/logs /data/config /data/plugins && \
exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
