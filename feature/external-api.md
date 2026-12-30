# 외부 제어 API — 미션 수준으로 조종한다

외부 시스템(스크립트·상위 플래너·다른 머신의 오케스트레이션)이 이 로봇으로
**프로젝트(미션)를 수행**하기 위한 창구. `/api/ext/v1` 프리픽스.

> **◐ v1 구현됨** — [routers/external.py](../backend/app/routers/external.py).
> 미션(분리수거 루프) 제출·조회·취소, 시스템 상태, heartbeat, E-stop,
> detectord 제어, 검출 조회. 인증은 `PIPER_API_TOKEN` Bearer.
>
> **☑ 미션 = 플러그인 (2026-10-22 구현):** 오케스트레이터는 삭제됐고 `type` 이 플러그인 이름,
> 본문이 그 설정이다(`mission: true` 플러그인만, 동시 1개). 표면은 v1 그대로, `status.orchestrator`
> 는 한 릴리스 동안 `null`, 대신 `status.plugins`·`status.mission` — [plugins.md §12-2](plugins.md).

---

## 1. 원칙

### 미션 수준이다 — 장치 수준이 아니다

외부에 여는 것은 **"무엇을 해라"** 이지 "어느 관절을 몇 도로" 가 아니다.
준비(정책 배포·로봇/카메라 연결·캘리브레이션)는 로컬 운영자와 화면의 몫으로
남는다 — 그 경로들은 하드웨어 상태에 대한 사람 판단이 끼는 자리라서다.
외부가 하는 일: 미션 제출 → 진행 감시 → 중단. 내부 `/api/*` 전체를 외부에
그대로 여는 것은 **하지 않는다** — 외부 계약은 좁을수록 오래 산다.

**예외 하나 — 직접 조종 (2026-12-22).** 범용 LLM 이 집게를 한 걸음씩 옮기는 `/motion/*` 를 스위치 뒤에서 연다.
`PIPER_EXT_MOTION` 이 `off`(기본)면 403, `sim` 이면 시뮬 팔만, `on` 이면 실물 팔도 된다 — 실물은 세션마다 사람이 화면에서 비밀번호로
허락해야 움직이고, 허락은 이 API 로 못 한다(12-30). `real_rules: true` 로 열면 시뮬 팔에도 같은 규칙이 걸린다. 관절 지령은 여전히 없다: 받는 것은 집게
중심이 갈 자리이고, 범위 밖이면 자르지 않고 거절한다. 설계와 실물을 여는 순서는 [llm-direct-control.md §8-3](llm-direct-control.md) — 아직 시뮬까지만 넘었다.

### 안전 계약은 바뀌지 않는다 — 외부 호출자가 곧 운영자다

- **heartbeat 의무가 외부로 이전된다.** 브라우저가 하던 생존 신호를 외부
  클라이언트가 `POST /api/ext/v1/heartbeat` 로 보내야 한다 (500ms~1s 주기 권장).
  안 보내면 estopd 가 **2.5초 안에 팔을 세운다** — 이것은 버그가 아니라
  데드맨 설계다. 외부 시스템이 죽으면 로봇이 선다. 미션이면 프로세스를 죽이고 팔의 힘도 끊는다. **직접 조종뿐이면 힘은 남긴다** —
  팔은 그 자리에서 버티고 세션만 닫힌다. 힘까지 끊으면 세워 둔 팔이 떨어진다(2026-12-30 실물). `POST …/estop` 은 늘 끊는다.
- **박동은 유선이나 로봇 PC 안에서 보낸다.** 무선은 2초쯤 끊기는 일이 있고, 그때마다 선다.
- E-stop 은 외부에서도 즉시 가능: `POST /api/ext/v1/estop`.
- 배타 가드(exclusivity)·estopd 감시는 내부 경로와 동일하게 적용된다 —
  외부라고 우회 경로가 생기지 않는다.

### 인증 — 기본 잠김

- `PIPER_API_TOKEN` (기기별 `backend/.env`). **미설정이면 `/api/ext/*` 전체가
  503** — 켜는 것이 명시적 행위다.
- 요청마다 `Authorization: Bearer <token>`. 실패는 401.
- 내부 `/api/*`(웹 UI)는 지금처럼 LAN 신뢰로 남는다. 게이트웨이를 공인망에
  내놓는 순간 이 전제가 깨지므로, 그때는 리버스 프록시에서 `/api/ext` 만
  내보내는 것이 배포 규칙이다.

### 버전을 못 박는다

내부 API 는 UI 와 함께 움직이지만 외부 계약은 소비자를 모른다.
`/api/ext/v1` — 깨는 변경은 v2 를 만든다.

---

## 2. 표면 (v1)

| 메서드 | 경로 | 설명 |
|---|---|---|
| `POST` | `/api/ext/v1/missions` | 미션 시작. body `{"type": "recycling", ...설정}` → `{"id"}`. 동시 1개 (오케스트레이터 싱글턴) |
| `GET` | `/api/ext/v1/missions` | 미션 이력 (저널 파일 목록, 최신 먼저) |
| `GET` | `/api/ext/v1/missions/{id}` | 진행 중이면 라이브 상태, 끝났으면 저널에서 회차 기록 |
| `POST` | `/api/ext/v1/missions/{id}/cancel` | 진행 중 미션 중단 |
| `GET` | `/api/ext/v1/status` | 종합 상태 — 실행 중 활동·E-stop·오케스트레이터·detectord·검출 카메라 |
| `GET` | `/api/ext/v1/detections` | 살아 있는 검출 (detectord 페이로드 그대로 — `text` 포함) |
| `POST` | `/api/ext/v1/vision/start` | detectord 기동 (`{"cams": {...}, "model", "conf"}`) |
| `POST` | `/api/ext/v1/vision/stop` | detectord 정지 |
| `POST` | `/api/ext/v1/heartbeat` | 데드맨 생존 신호 — **미션·직접 조종 중 의무** |
| `POST` | `/api/ext/v1/estop` | 긴급 정지. `torque_off=false` 면 프로세스만 멎고 **팔의 힘은 못 끊은 것**이다 — 이유는 `error` |
| `GET` | `/api/ext/v1/diag/context` | 에이전트용 컨텍스트 꾸러미 — 버전·유닛·활동·E-stop·장치·경고 이상 저널·미션 저널 (markdown, `format=json`) — [agent-cli.md §4-4](agent-cli.md) |
| `GET` | `/api/ext/v1/datasets` | 로컬 데이터셋 목록 — 이름·에피소드·프레임·fps·카메라·구운 사본·노트 (`features`·경로는 안 낸다) |
| `GET` | `/api/ext/v1/datasets/{id}/episodes/{ep}` | 에피소드 요약 — 길이·task·페이즈 구간(이름)·노트. 분석 전이면 `phases: null` |
| `GET` | `/api/ext/v1/datasets/{id}/episodes/{ep}/bundle` | 에피소드 묶음 zip — 키프레임(`at=phases`\|`every:N`, `cams=`)·timeline.json·state_action.csv·README ([agent-cli.md §4-5](agent-cli.md)) |
| `GET` | `/api/ext/v1/eval/stats` | 평가 통계 (`/api/eval/stats` 그대로) |
| `GET` | `/api/ext/v1/training` | 학습 상태·진행률·러너 + job 목록 |
| `POST` | `/api/ext/v1/motion/start` · `move` | 직접 조종 — 세션 열기, 집게를 한 걸음(또는 자세 넷까지) 옮기기. 팔이 선 뒤에 답한다. 가드의 거절은 200 + `ok: false`·`code`·`reason`, 문이 닫혔으면 403, 세션이 없으면 409 ([llm-direct-control.md](llm-direct-control.md)) |
| `GET` | `/api/ext/v1/motion/look` · `locate` · `status` | 화면(JPEG)과 집게 자세 · 받은 화면의 한 점이 팔 기준 어디인가(mm, 시뮬만. 높이 `z` 를 안 주면 깊이로 읽고, 못 읽으면 `no_depth`) · 열린 세션 |
| `POST` | `/api/ext/v1/motion/stop` | 세션 닫기 — 세션 요약이 온다. `status`·`stop` 은 문이 닫혀 있어도 된다 |

미션 타입은 지금 `recycling` 하나다 (설정 = `OrchestratorConfig`: 회차 수·대기·
규칙·프로바이더/모델·dry_run). **오케스트레이터 2단계(YAML 시나리오 스펙)가 오면
미션 = 스펙 제출**이 되고, 이 표면은 그대로 그 위에 얹힌다.

미션 `id` = 저널 run id (`run_YYYYmmdd_HHMMSS`). 끝난 미션도 같은 id 로
저널에서 회차 기록을 돌려준다 — 외부 시스템의 사후 집계 경로다.

## 3. 최소 클라이언트 시퀀스

```bash
T="Authorization: Bearer $PIPER_API_TOKEN"
B="http://<robot>:8000/api/ext/v1"

curl -H "$T" -X POST $B/vision/start -d '{"cams":{"top":"rs_..._color"}}'   # 인식 켬
while :; do curl -s -H "$T" -X POST $B/heartbeat; sleep 0.5; done &          # 데드맨 (별도 루프)
MID=$(curl -s -H "$T" -X POST $B/missions -d '{"type":"recycling","max_episodes":10}' | jq -r .id)
watch curl -s -H "$T" $B/missions/$MID                                       # 진행 감시
curl -H "$T" -X POST $B/missions/$MID/cancel                                 # 필요 시 중단
```

## 4. v1 에 없는 것 (의도적)

| 안 여는 것 | 이유 |
|---|---|
| 정책 배포·추론 시작 | 로봇·카메라 준비에 사람 판단이 낌. 미션 전제 조건으로 검사만 한다 (없으면 409 + 사유) |
| 장치 관리 (스캔·연결·캘리브레이션) | 하드웨어 상태는 현장 몫 |
| 실물 팔 직접 조종 · 관절 지령 | 직접 조종은 시뮬만 열었다(§1). 실물은 측정한 숫자를 보고 다시 정한다. 관절 지령은 안 연다 |
| 녹화·학습 미션 | 다음 후보 — 미션 타입 추가로 들어온다 |
| WS 스트림 | v1 은 폴링 (`GET /missions/{id}`). 필요해지면 `/api/ext/v1/events` SSE |
| ~~MCP 서버~~ | ☑ **`piper-mcp`(stdio)** — 이 REST 위의 어댑터. 도구는 이 표와 1:1, heartbeat 는 서버가 자기 미션에만 펌프한다 ([agent-cli.md §4-3](agent-cli.md)) |
