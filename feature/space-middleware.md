# Elbowroom (공간 미들웨어) — STUDIO 쪽에서 본 것

**Elbowroom 은 별도 제품·별도 저장소다** — `~/elbowroom` — [WeGo-Robotics/elbowroom](https://github.com/WeGo-Robotics/elbowroom). 기획 정본은 그쪽
[`docs/plan.md`](https://github.com/WeGo-Robotics/elbowroom/blob/main/docs/plan.md), 그림은 `docs/diagrams.html`. 2026-12-22 에 이 자리에서 옮겼고, 옮기기 전의
기획과 그림은 이 파일의 git 이력에 있다(88250be · b5d92e1). Jira PS-58 (하위 PS-59~65).

깊이 카메라로 복셀 격자와 거리장을 채워 팔의 충돌을 감시하고(알림 → 감속 → 정지), 부딪히지 않는 길을 낸다. 로봇을 가리지
않고, PIPER STUDIO 는 어댑터로 붙는 로봇 중 하나다. 아래 § 번호는 정본의 것이다.

## STUDIO 는 바뀌지 않는다

Elbowroom 때문에 STUDIO · robotd · rsd 를 고치지 않는다(2026-12-21 결정). 맞추는 것은 Elbowroom 쪽 어댑터다.

| Elbowroom 이 쓰는 STUDIO 의 것 | 어떻게 | 정본 |
|---|---|---|
| 팔 상태 | `piper-studio` 팔 어댑터가 shm `piper.arm.<이름>.state` 를 관찰자로 읽는다 | §11-7 |
| 세우기 | `POST /api/params/pause`·`resume`·`hold`(추론 중에만), `POST /api/estop/trigger` | §11-7 |
| 팔 시키기 | 없다(첫 출시). [목표 리더](llm-direct-control.md)가 생기면 다시 묻는다 | §11-7·§16-6 |
| 깊이 | 쓰지 않는다 — Elbowroom 전용 깊이 카메라를 직접 연다. rsd 는 안 건드린다 | §4 |
| 플래너의 생성기 | `piper` 길 어댑터가 [AI 역기구학 솔버](ai-ik-solver.md)의 `ArmModel.ik_far`·`plan_to`(+ `wrapper/goal_traj.py`)를 부른다. 솔버가 길 초안을 내고 Elbowroom 이 거리장으로 검사한다. 굽는 도구(화면 포함)는 솔버 쪽에 둔다 | §7·§11-9·§16-10 |
| 설치·화면 | 장치 확장으로 얹는다(PIKA 와 같은 길) — `/ext/elbowroom/ui/` | §12 |

## 다른 STUDIO 기획과

| 기획 | 관계 |
|---|---|
| [AI 역기구학 솔버](ai-ik-solver.md) | Elbowroom 플래너의 생성기. 솔버 §5-5 의 "공간 미들웨어" 두 줄(집기 후보 도달 · 길 사다리)이 Elbowroom 이다 |
| [목표 리더](llm-direct-control.md) | 따로 간다. 생기면 가기 전에 Elbowroom 의 `check` 를 부를 수 있다(없으면 건너뜀) |
| apple-sort · [목표 위치 입력](target-conditioning.md) | 플러그인이 재던 물체 좌표를 Elbowroom 의 `things` 에서 받을 수 있다 |
| [작업 환경 맞추기](environment-setup.md) · [배치 가이드](placement-guide.md) | 겹치지 않는다 |
