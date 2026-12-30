# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 프로젝트 개요

LeRobot(로봇 모방학습 프레임워크)을 원격으로 제어하는 웹 인터페이스. 터미널에서 LeRobot을 실행하고 웹에서 통제한다.

주요 기능: 데이터 수집(에피소드 녹화/관리), 추론/평가(체크포인트 배포, 실시간 파라미터 튜닝), 학습 모니터링, E-stop 안전 정지.

## 빌드 및 실행

설치는 **스크립트 하나**다 — [README](README.md#설치). 아래는 저장소에서 직접 돌릴 때의 명령이다.

```bash
# 프론트엔드 의존성 설치 (Node 20+ 필요, nvm use 24 권장)
cd frontend && npm install

# 프론트엔드 빌드
cd frontend && npm run build

# 프론트엔드 타입 체크
cd frontend && npx tsc --noEmit

# 백엔드 의존성 설치
cd backend && pip install -e ".[dev]"

# 백엔드 + 프론트엔드 동시 개발 서버
./dev.sh

# 백엔드만 실행
cd backend && uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 프론트엔드만 실행 (Vite dev server, :5173 → :8000 프록시)
cd frontend && npm run dev
```

## 아키텍처

### 핵심 설계 원칙
- **CLI 래핑 (subprocess)**: LeRobot을 직접 import하지 않고 subprocess로 CLI를 실행. LeRobot 업데이트 시 `backend/app/core/cli_mapping.py`만 수정
- **유일한 예외**: `wrapper/lerobot_wrapper.py`는 policy 객체를 런타임에 수정해야 하므로 LeRobot을 직접 import. import 범위를 `load_policy` + `run_inference`로 최소화
- **크래시 격리**: 웹 서버 ↔ LeRobot 프로세스 ↔ 장치 데몬(estopd·robotd·camerad·rsd) 각각 독립 프로세스. 유닛을 넷으로 나눈 것도 격리의 일부다 — rsd 가 D-state 로 물려도 camerad 는 돈다

### 시스템 구조

C4 3계층 다이어그램: [docs/architecture-c4.drawio](docs/architecture-c4.drawio)
(컨텍스트 / 컨테이너 / 게이트웨이 컴포넌트). 아래는 요약이다.

```
[Web UI (React + Vite)]  ←nginx :80─→  [piper-gateway (FastAPI :8000)]
                                            ├→ subprocess.Popen  → LeRobot CLI (process_manager.py)
                                            ├→ Redis 버스        → 파라미터·녹화제어 (param_bridge.py → wrapper/)
                                            ├→ stdout 파싱       → WebSocket 로그 (ws.py)
                                            └→ systemd-run/SSH   → 학습·정책서버·detectord

호스트 상시 유닛 (게이트웨이와 별도 프로세스, Restart=always)
   piper-estopd    heartbeat 감시 → 타임아웃 시 버스의 활동 PID 를 직접 SIGKILL
   piper-robotd    CAN 독점 · 기구학 안전 필터   ─┐
   piper-camerad   /dev/video* (V4L2) 독점       ├→ /dev/shm (piper.arm.* · piper.cam.* · piper.depth.*)
   piper-rsd       RealSense 파이프라인 독점     ─┘
   piper-ollama    로컬 판단 LLM 런타임
```

⚠ **컨테이너는 장치를 열지 않는다.** 카메라도 CAN 도 호스트 데몬이 독점하고
컨테이너로는 shm 세그먼트만 온다. `privileged` 나 `/dev` 마운트를 되돌려야 한다면
그건 무언가가 아직 장치를 직접 열고 있다는 뜻이다 — 그걸 찾아라.

### subprocess(프로세스 관리)와 버스(파라미터 변경)의 관계
둘은 대안이 아니라 레이어가 다른 **협력 관계**:
- subprocess = 프로세스 시작/종료/크래시 감지/stdout 수집
- 버스(Redis) = 실행 중인 프로세스 내부와 실시간 통신 (policy 객체 속성 변경)

### 파라미터 안전 분류
- **Safe (실시간 변경 가능)**: `max_guidance_weight`, `execution_horizon`, `temporal_ensemble`(켜고 끄기)·`temporal_ensemble_coeff`, `n_action_steps`(chunk_size 이하일 때)
- **Unsafe (재시작 필요)**: `chunk_size`, `dim_model`, `n_obs_steps`, `use_vae`, 모델 아키텍처 관련 전부

## 기술 스택

| 구성요소 | 기술 |
|----------|------|
| 프론트엔드 | React + TypeScript + Vite + Tailwind CSS |
| 백엔드 | Python 3.11+ / FastAPI + uvicorn |
| IPC | Redis (piper_bus) — 파라미터·녹화제어 큐, 프리뷰 TTL 키, E-stop heartbeat |
| 카메라 분배 | v4l2loopback + GStreamer |
| 키 입력 주입 | evdev UInput |
| 추론 스무딩 | RTC (flow-matching) / Temporal Ensemble (ACT) |
| 비전·판단 | 검출기(RT-DETR · transformers, `piper-detectord` 유닛) + LLM 구조화 출력(`llm_client` — Anthropic API 또는 로컬 Ollama/vLLM) |

## API 엔드포인트

| 경로 | 설명 |
|------|------|
| `GET /health` | 헬스체크 |
| `GET /docs` | **Swagger UI** — 전체 표면(322경로)의 정본. 아래 표는 요약일 뿐이니 실제 인자는 여기서 본다. `/openapi.json` 은 스키마 원본 |
| `WS /ws` | WebSocket (로그 스트리밍, 프로세스 상태) |
| `POST /api/estop/trigger` | 긴급 정지 |
| `POST /api/estop/heartbeat` | heartbeat |
| `POST /api/params` | 실시간 파라미터 변경 (버스) |
| `/api/leader/pose/*` | 자세 조종 — 손에 든 자세 소스(`piper.pose.*`, PIKA Sense 등)로 팔로워를 끈다: 소스·시작·정합/해제·필터 ([feature/pika.md](feature/pika.md) §5). 가상 리더 `pose_<팔로워>` + 릴레이. 녹화 리더로도 쓴다(`teleop_port=pose_<팔로워>` — 수집이 팔을 넘겨받고, 녹화가 끝나면 세션도 끝난다) |
| `POST /api/params/policy` · `/hold` | 한 추론에 올려 둔 정책 중 하나로 바꾸기(파킹 없음) · 마지막 액션 유지 ([feature/multi-policy.md](feature/multi-policy.md)). 올리는 것은 `/inference/start` 의 `extra_policies` |
| `GET /api/models` | 로컬 모델 목록 |
| `POST /api/models/inference/start` | 추론 시작 |
| `POST /api/models/inference/stop` | 추론 정지 |
| `GET /api/datasets` | 로컬 데이터셋 목록 |
| `POST /api/datasets/{id}/edit` | 데이터셋 편집 (CLI 래핑) |
| `POST /api/datasets/{id}/delta` | 액션을 관절 이동 변화량으로 바꾼 `_delta` 사본 ([feature/act-delta.md](feature/act-delta.md)). 추론은 체크포인트의 학습 데이터셋을 보고 알아서 절대로 되돌린다 |
| `POST /api/datasets/{id}/trim` | 에피소드마다 남길 프레임 범위를 받아 그 밖을 잘라 낸 `_trim` 사본 ([feature/idle-trim.md](feature/idle-trim.md)). 영상은 시각만 옮긴다. 순서는 자르기 → 델타 → 목표 → 굽기. 앞 정지 범위는 `GET …/lead-in` 이 잰다 |
| `GET /api/hub/models` | HuggingFace Hub 모델 검색 |
| `GET /api/hub/datasets` | HuggingFace Hub 데이터셋 검색 |
| `POST /api/hub/download` | Hub에서 다운로드 |
| `POST /api/eval/log` | 평가 결과 기록 |
| `GET /api/eval/stats` | 평가 통계 |
| `GET /api/auth/status` | 로그인이 켜져 있나 · 나는 들어와 있나 (**인증 없이 부를 수 있다**) |
| `POST /api/auth/login` · `/logout` | 세션 쿠키 발급·삭제 ([feature/gateway-auth.md](feature/gateway-auth.md)) |
| `PUT`·`DELETE /api/auth/password` | 로그인 켜기·바꾸기·끄기 (끄는 것도 지금 비밀번호가 필요) |
| `/api/ext/v1/*` | 외부 제어 API — 미션·상태·heartbeat·E-stop ([feature/external-api.md](feature/external-api.md)). `PIPER_API_TOKEN` Bearer 필수, 미설정이면 503 |
| `/api/leader/goal/*` · `/api/ext/v1/motion/*` | 범용 LLM 직접 조종 — 집게 중심의 목표를 받아 검사하고 걸어가는 **목표 리더**(`goal_<팔로워>`). 범위 밖은 자르지 않고 거절한다. 한 걸음(100mm)을 넘는 이동은 `far` 를 적어야 하고 길 모델로 간다. 외부는 `PIPER_EXT_MOTION` 뒤. 실물 팔은 그 값이 `on` 이고 사람이 `/direct` 에서 비밀번호로 허락해야 움직이며(`POST …/goal/approve`) 닿으면 선다 — **여는 순서는 §8-3, 아직 R1(모델 없이 닿아 보기)까지다**. 지켜보는 화면은 `/direct`, 누르는 창은 조작판 `/pilot` ([feature/llm-direct-control.md](feature/llm-direct-control.md)) |
| `/api/goal-models/*` | 길 모델 — 팔이 먼 목표까지 가는 길을 데이터셋에서 굽고(유닛 `piper-goal-bake`, GPU 20~30분), 검증·확인하고, 쓰는 것을 바꾼다 ([feature/ai-ik-solver.md](feature/ai-ik-solver.md) §5-6). 화면은 `/goal-models`. 시험 창(`/plan` · `/sim/*`)이 길을 견주고 걷는데 **시뮬 팔만** 움직인다 |
| `/api/phase/*` | 작업 단계(phase) 분석·라벨·신호 (분류기 자체는 `python -m piper_phase` 로 단독 실행 가능) |
| `GET /api/datasets/{id}/episodes/{ep}/frames/{cam}/{i}` | 디코딩 캐시 프레임 (에피소드 뷰어) |
| `GET /api/datasets/{id}/videos/{cam}/{chunk}/{file}` | chunk mp4 Range 서빙 (뷰어 동영상 모드) |
| `/api/vision/*` | 검출(detectord 제어·검출·프리뷰·모델 카탈로그) + LLM 판단 테스트 |
| `/api/detector/*` | 검출 학습 데이터셋 — 캡처·라벨·커스텀 가중치 학습 ([feature/detector-training.md](feature/detector-training.md)) |
| `/api/system/extensions` · `/ext/<name>/ui/` | 장치 확장 — 웹에서 이미지 추가·갱신·제거(손은 unitd), 확장 화면 프록시 ([feature/pika.md](feature/pika.md) §2). 플러그인 토큰은 못 부른다 |
| `/api/robots/end-effector` · `/grips` | 끝단 — 외부 그리퍼(`piper.grip.*`)를 팔의 그리퍼 자리에 단다: 어느 그리퍼·행정·집게 중심. robotd·simd 가 잇고 소비자는 모른다 ([feature/pika.md](feature/pika.md) §6) |
| `/api/scenario/*` | 시나리오 설계기 — 템플릿 목록·계획 생성·작업판 PDF ([feature/scenario-designer.md](feature/scenario-designer.md)). 순수 계산, 저장 안 함. 녹화 연결은 `/api/recording/scenario*`, 실패 결정은 `/api/datasets/{id}/scenario*` |

## 인증

게이트웨이 로그인은 **켜야 걸린다** — 설정 → 보안에서 비밀번호를 정하면 `/api/*` 와
`/ws` 가 세션 쿠키를 요구한다. 기본은 꺼져 있고(안 그러면 릴리스를 받는 순간 배포된
로봇이 전부 잠긴다), 꺼진 상태는 화면이 경고한다. 자세한 것은
[feature/gateway-auth.md](feature/gateway-auth.md).

⚠ **`/api/estop/*` 는 어느 쪽이든 열려 있다.** 멈추는 것을 막을 이유가 없고, heartbeat 가
401 이면 estopd 가 "브라우저가 죽었다" 로 읽어 **돌던 추론을 SIGKILL** 한다.

## 다국어

화면 언어를 고를 수 있다(원문 한국어, 영어가 첫 번역). 설계·언어 추가법은
[feature/i18n.md](feature/i18n.md). 코드에서 지킬 것:

- 화면에 나가는 문장은 **`t('한국어 원문')`**(컴포넌트는 `const t = useT()`)로 쓴다 — 키가
  곧 원문이다. 문장을 더하거나 고치면 `python tools/i18n.py sync` 후 `en` 을 채운다
  (`backend/tests/test_i18n.py` 가 영어 누락을 잡는다).
- 백엔드·데몬은 한국어 문장을 **그대로** 만든다. 프론트가 키의 모양에 맞춰 옮기므로 응답 문구로
  코드를 분기하지 않는다.
- ⚠ **언어를 바꿔도 새로고침·루트 재마운트를 하지 않는다** — WS 가 끊겨 E-stop heartbeat 가
  2초를 넘기면 녹화·추론이 SIGKILL 된다.

## 안전 관련 주의사항

- E-stop은 웹서버와 **반드시 분리된 독립 watchdog 프로세스**로 구현. WebSocket 끊김 = 즉시 안전 정지
- 박동이 끊기면 활동을 죽이고 팔의 힘도 끊는다. **예외는 LLM 직접 조종뿐일 때** — 힘은 남기고 그 자리에 버틴다
  (`contract.ESTOP_HOLD`, estopd 가 정하고 robotd 가 따른다). 사람이 누른 E-stop 은 늘 끊는다
- 웹 슬라이더에 min/max 클램핑 필수 (`backend/app/services/param_bridge.py`의 SAFE_PARAMS)
- ⚠ **녹화는 브라우저가 닫히면 죽는다.** CLI 래핑 자체는 에피소드를 독립적으로 완결할 수
  있지만, refactor #10 이 E-stop 대상에 녹화를 넣은 뒤로는 heartbeat 가 끊기면 estopd 가
  **SIGKILL** 한다 (실측 2.5초, `reason=heartbeat_timeout`). 인코딩 도중에 끊기면 그
  에피소드는 잃는다. 의도한 안전 동작인지 재검토 대상인지는 아직 결정 안 됨 —
  `exclusivity.ESTOP_TARGETS` 가 그 결정의 자리다
- GPU 메모리 경합: 학습과 추론 동시 실행 시 OOM 위험 → 모드를 배타적으로 관리

## 환경 변수

`backend/.env`에서 `PIPER_` 접두사로 설정:
- `PIPER_PORT`: 서버 포트 (기본 8000)
- `PIPER_MODELS_DIR`: 모델 디렉토리
- `PIPER_DATASETS_DIR`: 데이터셋 디렉토리
- `PIPER_REDIS_URL`: 버스 주소 (기본 redis://127.0.0.1:6379/0). `ProcessManager` 가 모든 자식에게 넘긴다
- `PIPER_DISK_WARNING_THRESHOLD_GB`: 디스크 경고 임계치 (기본 10GB)
- `PIPER_API_TOKEN`: 외부 제어 API(`/api/ext/v1`) Bearer 토큰. 빈 값이면 외부 API 전체 비활성(503)
- `PIPER_EXT_MOTION`: 외부에서 팔을 직접 움직이는 문 — `off`(기본)·`sim`(시뮬 팔만)·`on`(실물까지, 세션마다 사람의 허락. 기획서 §8-3 의 순서를 넘기 전에는 켜지 않는다). 화면에서는 못 바꾼다(화면을 누르는 모델도 바꿀 수 있게 되므로)
- `PIPER_EXT_CAMERAS`: 실물 세션에서 에이전트에게 화면을 보낼 카메라(스트림 이름, 쉼표로). 비면 하나도 안 나간다
- `PIPER_LLM_PROVIDER` / `PIPER_LLM_MODEL` / `PIPER_LLM_BASE_URL`: 판단 LLM
  (feature/llm-integration.md). 이 머신 기본은 로컬 Ollama(`piper-ollama` 유닛) + qwen2.5:7b
