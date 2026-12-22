# Elbowroom (공간 미들웨어) — STUDIO 쪽에서 본 것

**Elbowroom 은 별도 제품·별도 저장소다** — `~/elbowroom` — [WeGo-Robotics/elbowroom](https://github.com/WeGo-Robotics/elbowroom). 기획 정본은 그쪽
[`docs/plan.md`](https://github.com/WeGo-Robotics/elbowroom/blob/main/docs/plan.md), 그림은 `docs/diagrams.html`. 2026-12-22 에 이 자리에서 옮겼고, 옮기기 전의
기획과 그림은 이 파일의 git 이력에 있다(88250be · b5d92e1). Jira PS-58 (하위 PS-59~65).

깊이 카메라로 복셀 격자와 거리장을 채워 팔의 충돌을 감시하고(알림 → 감속 → 정지), 부딪히지 않는 길을 낸다. 로봇을 가리지
않고, PIPER STUDIO 는 어댑터로 붙는 로봇 중 하나다. 아래 § 번호는 정본의 것이다.

## STUDIO 가 내는 것을 읽는다

Elbowroom 은 카메라도 CAN 도 열지 않고 **robotd·rsd·camerad 가 내는 공유 메모리를 그대로 읽는다**(2026-12-22 결정 — "STUDIO 를
고치지 않는다" 던 12-21 결정을 뒤집었다). 거기 없는 것은 STUDIO 에 더하되 **누구나 읽는 계약**으로 더한다. STUDIO 는 여전히
Elbowroom 을 모른다.

| Elbowroom 이 쓰는 STUDIO 의 것 | 어떻게 | 정본 |
|---|---|---|
| 팔 상태 | `piper-studio` 팔 어댑터가 shm `piper.arm.<이름>.state` 를 관찰자로 읽는다 | §11-7 |
| 세우기 | `POST /api/params/pause`·`resume`·`hold`(추론 중에만), `POST /api/estop/trigger` | §11-7 |
| 팔 시키기 | 없다(첫 출시). [목표 리더](llm-direct-control.md)가 생기면 다시 묻는다 | §11-7·§16-6 |
| 깊이 | shm `piper.depth.<스트림 이름>` — rsd 가 깊이 스트림이 연결된 동안 내는 uint16 원본. 렌즈·눈금·컬러와의 자세가 같이 실린다(아래) | §11-7 |
| 컬러 | shm `piper.cam.<스트림 이름>` — 늘 내던 것. 태그 보정에 쓴다 | §11-7 |
| 플래너의 생성기 | `piper` 길 어댑터가 [AI 역기구학 솔버](ai-ik-solver.md)의 `ArmModel.ik_far`·`plan_to` 를 부른다(12-22, Elbowroom `adapters/piper_plan.py` — 같은 프로세스 안에서 numpy 로 돈다). 솔버가 길 초안을 내고 Elbowroom 이 거리장으로 검사한다. 굽는 도구(화면 포함)는 솔버 쪽에 둔다 | §7·§11-9·§16-10 |
| 설치·화면 | 장치 확장으로 얹는다(PIKA 와 같은 길) — `/ext/elbowroom/ui/` | §12 |

## 깊이 원본 `piper.depth.*`

계약의 정본은 [`shm/piper_shm/depth.py`](../shm/piper_shm/depth.py) 이고 내는 곳은 rsd 하나다.

- `piper.cam.*` 의 깊이는 정책·화면용이다(near..far 를 0~254 로 편 8비트, 데이터셋이 기댄다). **그것은 그대로다.** 원본은 옆에 하나 더 낸다.
- 접두사가 달라 카메라 목록·조명 감시·LeRobot 플러그인에는 안 보인다.
- 원본만 읽는 소비자가 있어도 유휴 자동 종료는 "쓰는 중" 으로 본다.
- 스트림을 다시 세울 때 카메라 세그먼트는 남기지만 원본은 지운다 — 거리를 재는 쪽이 멈춘 깊이를 지금이라고 보면 안 된다.
- 렌즈 값을 못 읽은 장치는 원본을 내지 않는다(화면은 나온다). macOS 의 컬러 전용 길에는 깊이가 없다.
- ☑ 실물 D435I 에서 나온다(12-22, 848×480 · 15Hz · 찍힌 뒤 37ms). D405 는 아직. rsd 를 다시 띄워야 나온다.
- ⚠ 컬러가 도는 중에 깊이만 [연결 해제] 하면 **실제로는 계속 나간다** — rsd 가 도는 파이프라인을 그대로 두기 때문이다(Linux, 원래 그랬다).
  컬러까지 끊었다 다시 연결해야 꺼진다.

## 다른 STUDIO 기획과

| 기획 | 관계 |
|---|---|
| [AI 역기구학 솔버](ai-ik-solver.md) | Elbowroom 플래너의 생성기. 솔버 §5-5 의 "공간 미들웨어" 두 줄(집기 후보 도달 · 길 사다리)이 Elbowroom 이다 |
| [목표 리더](llm-direct-control.md) | 따로 간다. 생기면 가기 전에 Elbowroom 의 `check` 를 부를 수 있다(없으면 건너뜀) |
| apple-sort · [목표 위치 입력](target-conditioning.md) | 플러그인이 재던 물체 좌표를 Elbowroom 의 `things` 에서 받을 수 있다 |
| [작업 환경 맞추기](environment-setup.md) · [배치 가이드](placement-guide.md) | 겹치지 않는다 |
