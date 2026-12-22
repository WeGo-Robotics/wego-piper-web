# 구운 기구학 지오메트리

각 파일은 URDF + 충돌 메시에서 `tools/build_arm_geometry.py` 가 만든다.
런타임에는 URDF 를 안 읽는다 — robotd 는 호스트에 가볍게 배포되고 배포 절차에
서브모듈 단계가 없다. 드리프트는 `backend/tests/test_arm_geometry.py` 가 잡는다.

| 파일 | 팔 | 자유도 | 말단 | 출처 |
|---|---|---|---|---|
| `arm_geometry.npz` | PIPER | 6 | `link6` | `vendor/agx_arm_urdf` 서브모듈 (AgileX) |
| `so101_geometry.npz` | SO-101 | 5 | `gripper_frame_link` | [SO-ARM100](https://github.com/TheRobotStudio/SO-ARM100) `Simulation/SO101/so101_new_calib.urdf`, Apache-2.0 |

`piper_ik_prior.npz` 는 다른 것이다 — 학습용 데이터셋에서 구운 **시연 사전**(먼 목표 풀이의 시드 · 익숙함, `ikprior.py`).
없어도 풀이는 돈다(느려질 뿐). ⚠ **PIPER 지오메트리나 캘리브레이션 표를 고치면 다시 굽는다** — 안 그러면 읽기를 거절하고
로그에 남긴다. 데이터셋이 있는 기계에서 `python3 tools/build_ik_prior.py` (CPU, 5분쯤, torch 필요).

`piper_goal_traj.npz` 는 **길 모델**이다 — `plan_to` 가 가는 길의 모양을 묻는다(`goaltraj.py`). ⚠ **git 에 없다**(7MB, 릴리스
이미지에 싣는다). 저장소에 있는 것은 옆의 `piper_goal_traj.json` — 무엇으로 배웠고 얼마나 맞는지, 그리고 파일의 sha256.
`deploy/release.sh` 가 그 값과 다르거나 없으면 멈춘다. 없는 채로 돌면 길은 관절 직선으로 나오고 `Trajectory.note` 가 말한다.
굽기는 GPU 가 있는 기계에서 `python3 tools/build_goal_traj.py`. **다시 구웠으면 json 을 커밋한다.** 지오메트리나 캘리브레이션
표를 고치면 이것도 다시 굽는다(위와 같은 검사로 거절한다).

## 다시 굽기

```bash
# PIPER (서브모듈 필요)
python3 tools/build_arm_geometry.py --cell 0.005

# SO-101 — 저장소를 받아서
git clone --depth 1 https://github.com/TheRobotStudio/SO-ARM100 /tmp/so-arm100
python3 tools/build_arm_geometry.py --cell 0.005 \
    --urdf /tmp/so-arm100/Simulation/SO101/so101_new_calib.urdf \
    --tip gripper_frame_link \
    --out robot/piper_robot/data/so101_geometry.npz
```

⚠ `--tip` 을 빼면 사슬 끝(`moving_jaw…`)이 말단이 된다. SO-101 의 TCP 는
메시가 없는 좌표계 링크 `gripper_frame_link` 다.

## 새 팔

`--urdf` 와 `--tip` 만 주면 된다. 사슬은 `--base` 에서 위상 순서로 잇는다 —
**URDF 문서 순서를 믿지 않는다** (SO-101 은 말단부터 적혀 있다). 관절 한계와
말단 링크 이름도 같이 굽는다. IK 가 둘 다 쓴다.
