"""초기 자세로 이동 — 추론·이어 찍기를 시작할 때, 추론 중 원위치+리셋 때 (feature/start-pose.md).

게이트웨이가 `{"joint1.pos": …}`(양팔은 `left_`/`right_` 접두사)를 준다. 움직임은 파킹과 같은 컨트롤러다:
joint2 로 팔을 먼저 들고 나서 전체를 보낸다. 명령은 shm 을 지나므로 robotd 의 안전 필터(바닥·변화량)가 걸린다.

연결하자마자 도는 기본 파킹(`robot.connect()`)은 그대로 둔다 — 모터를 켜는 일이 그 안에 있다. 여기서 그
목표를 덮어쓴다.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: 닿았다고 보는 관절 오차 (정규화 눈금). 그리퍼는 안 본다 — 무언가 쥐고 있으면 안 닫힌다
REACH_TOL = 5.0


def parse(text: str | None) -> dict[str, float] | None:
    """JSON → 자세. 비었으면 None, 숫자가 아니거나 유한하지 않으면 ValueError."""
    if not text:
        return None
    pose = {str(k): float(v) for k, v in json.loads(text).items()}
    if not all(math.isfinite(v) for v in pose.values()):
        raise ValueError("초기 자세에 유한하지 않은 값이 있다")
    return pose or None


def split(robot: Any, pose: dict[str, float]) -> list[dict[str, float]]:
    """로봇의 팔 순서대로 `{joint1..6, gripper}`. 이름이 로봇과 안 맞으면 ValueError."""
    names = [k for k in robot.action_features if k.endswith(".pos")]
    if set(names) != set(pose):
        raise ValueError(f"초기 자세의 관절 {sorted(pose)} 이 로봇 {sorted(names)} 과 다르다")
    prefixes = ("left_", "right_") if hasattr(robot, "left_arm") else ("",)
    return [{k[len(p):-len(".pos")]: v for k, v in pose.items() if k.startswith(p)} for p in prefixes]


def gap(a: dict[str, float], b: dict[str, float]) -> float:
    """두 자세의 가장 먼 관절 거리 (그리퍼 제외). 겹치는 관절이 없으면 무한대."""
    d = [abs(a[k] - b[k]) for k in a if k in b and "gripper" not in k]
    return max(d) if d else float("inf")


def go(robot: Any, pose: dict[str, float], stop: Callable[[], bool] | None = None, *,
       again: bool = True) -> bool:
    """초기 자세로 보내고 닿았는지 말한다. 예외를 올리지 않는다 — 못 가도 시작은 막지 않는다.

    `again` — 늦게 출발한 팔을 한 번 더 보낸다. 그만큼 길어질 수 있다.
    """
    from parking_controller import ParkingController

    try:
        targets = split(robot, pose)
        ctrl = ParkingController(robot)
        logger.info("Moving to the start pose: %s", {k: round(v, 1) for k, v in pose.items()})
        ok = ctrl.run(targets=targets, stop=stop)
        # 정지 판정은 "0.3초 안 움직임" 이라 출발이 늦은 팔을 다 왔다고 볼 수 있다 — 먼 팔은 한 번 더 보낸다
        for t, a in zip(targets, ctrl.arms):
            if again and ok and not (stop and stop()) and gap(t, a.read_joints() or {}) > REACH_TOL:
                a.move_and_wait(t, hold_current=True, stop=stop)
        far = max(gap(t, a.read_joints() or {}) for t, a in zip(targets, ctrl.arms))
    except Exception as e:
        logger.warning("Start pose move failed: %s", e)
        return False
    if not ok or far > REACH_TOL:
        logger.warning("Start pose not reached (max joint error %.1f)", far)
        return False
    logger.info("At the start pose (max joint error %.1f)", far)
    return True


def home(robot: Any, pose: dict[str, float] | None, stop: Callable[[], bool] | None = None) -> None:
    """원위치+리셋의 이동 — 초기 자세가 있으면 거기로, 없으면 기본 파킹 자세로.

    한 번만 보낸다: grasp-guard 가 파킹 최대 시간(1단계 8 + 2단계 10초)에 맞춰 복귀를 판정한다.
    ⚠ 종료 파킹은 이것을 쓰지 않는다 — 바로 뒤에 토크를 끈다.
    """
    if pose is not None:
        go(robot, pose, stop, again=False)
        return
    from parking_controller import ParkingController

    ParkingController(robot).run(stop=stop)
