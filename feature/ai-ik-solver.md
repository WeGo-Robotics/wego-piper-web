# AI 역기구학 솔버 — STUDIO 쪽에서 본 것

**기획과 측정 기록은 WEGO AXIOM 에 있다** — `~/wego-axiom` — 정본은 그쪽 [`docs/ai-ik-solver.md`](https://github.com/WeGo-Robotics/wego-axiom/blob/main/docs/ai-ik-solver.md)(비공개 저장소). 2026-12-30 에
이 자리에서 옮겼고, 옮기기 전의 문서는 이 파일의 git 이력에 있다(6eff477). **코드는 STUDIO 에 남는다.**

이 저장소의 코드 주석과 문서가 적은 `ai-ik-solver.md §5-6` 같은 번호는 정본의 번호다.

학습용 데이터셋의 관절값에서 말단(link6) 좌표를 뽑아 배운 것으로 두 가지를 한다 — **먼 목표의 관절 풀이**(`ArmModel.ik_far`)와
**가는 길**(`ArmModel.plan_to`, ACT 에서 이미지만 뺀 길 모델). 상태는 0 · 1 · 2 · 3 · 5단계 ☑ 이고, 시연 밖을 넓히는 4단계는 쓸 곳이
생겼을 때만 한다. v0.5.31 부터 릴리스에 실린다.

## 어디에 있나

| 무엇 | 코드 | 정본 |
|---|---|---|
| 먼 목표 풀이 `ik_far` · 가는 길 `plan_to` | [`armmodel.py`](../robot/piper_robot/armmodel.py) · [`trajectory.py`](../robot/piper_robot/trajectory.py) | §5-1·§5-2 |
| 시연 사전 — 시드 · 익숙함 · 방향 후보 | [`ikprior.py`](../robot/piper_robot/ikprior.py) | §5-3 |
| 길 모델 (numpy 추론) | [`goaltraj.py`](../robot/piper_robot/goaltraj.py) | §4·§5-2 |
| 굽는 도구 · 굽기 유닛 `piper-goal-bake` | [`build_ik_prior.py`](../tools/build_ik_prior.py) · [`build_goal_traj.py`](../tools/build_goal_traj.py) · [`goal_bake.py`](../wrapper/goal_bake.py) | §5-4·§5-6 |
| 기록 · 시험 창 · 가상환경에서 걷기 (`/api/goal-models`) | [`goal_models.py`](../backend/app/services/goal_models.py) · [`goal_trial.py`](../backend/app/services/goal_trial.py) · [`goal_sim.py`](../backend/app/services/goal_sim.py) | §5-6 |
| 화면 `/goal-models` | [`GoalModelsPage.tsx`](../frontend/src/pages/GoalModelsPage.tsx) · [`GoalModelPage.tsx`](../frontend/src/pages/GoalModelPage.tsx) · [`GoalTrialWindow.tsx`](../frontend/src/components/GoalTrialWindow.tsx) | §5-6 |
| 측정 — 풀이와 길 · 시뮬 집어 옮기기 | [`ik_probe.py`](../tools/ik_probe.py) · [`goal_traj_sim.py`](../tools/goal_traj_sim.py) | §6·§10 |

부르는 쪽은 셋이다 — 시험 창, [목표 리더](llm-direct-control.md)의 먼 이동(`far`)과 방향 후보(`demo1`~`demo3`), Elbowroom 의
`piper` 길 어댑터([space-middleware](space-middleware.md)).

## 고칠 때 지킬 것

- **좌표는 말단(link6 플랜지)이다.** 화면 좌표도 집게 중심도 아니다. 외부 그리퍼는 바깥에서 푼다.
- **모델은 시드와 초안만 낸다.** 끝점은 수치해 IK 가 0.5mm · 0.3° 안으로 풀고, 속도 · 한계 · 바닥은 가기 전에 전부 검사한다.
- **길의 기본은 길 모델, 관절 직선은 대비다.** 대비로 물러선 것은 숨기지 않는다 — `via` 와 `note` 로 알린다.
- **`ik` 의 답은 안 바꾼다.** 이어 추적(텔레옵 · 자세 리더 · 웹 리더)이 "시드 = 직전 해" 에 기댄다. robotd 의 안전 필터에도 넣지 않는다.
- **길은 물체를 모른다.** 검사하는 것은 팔 자신뿐이다.
- **길 모델 가중치 `piper_goal_traj.npz` 는 git 에 없다.** 저장소에는 해시를 적은 `piper_goal_traj.json` 만 있고
  [`release.sh`](../deploy/release.sh) 가 견준 뒤 이미지에 싣는다. 없거나 다르면 릴리스가 멈춘다. 다시 구우면 json 도 커밋한다.
- **캘리브레이션 표나 팔 지오메트리가 바뀌면 사전과 길 모델을 다시 굽는다.** 낡은 것은 로드가 거절하고 관절 직선으로 간다.
- **쓰기로 바꾸려면 검증 기준(정본 §5-6)과 확인 체크가 다 차야 한다.** 확인은 누가 하든 된다.
- **화면에서는 시뮬 팔만 움직인다.** 실물이 길을 걷는 입구는 목표 리더 하나로 두고, 그쪽이 실물을 열기 전에는 단추를 잠가 둔다.
  시뮬의 먼 이동 빠르기(250mm/s · 90°/s)를 실물에 그대로 쓰지 않는다.

이 절은 정본의 요약이다. 기준을 바꾸면 두 곳을 같이 고친다.
