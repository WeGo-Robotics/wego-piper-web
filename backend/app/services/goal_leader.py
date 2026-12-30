"""목표 리더 — "집게를 이 자리로" 를 받아 가는 가상 리더 (feature/llm-direct-control.md §4-1).

```
외부 에이전트 ─ piper-mcp --motion ─ /api/ext/v1/motion/* ─┐
                                                           ├→ [GoalMotion] ─ goal_<팔로워>.state ─→ 릴레이 30Hz ─→ simd
화면(로그인)  ───────────────────── /api/leader/goal/* ────┘   검사 → 길 → 재생
```

릴레이·데드맨·바닥 필터·E-stop 은 자세 리더와 같은 길을 그대로 탄다. 여기가 더하는 것은 **받기 전 검사**다.

## 목표는 집게 중심이다

link6 이 아니라 **손가락 끝 사이의 점**이다(`tool_for` — 실물은 link6 에서 145mm, 시뮬 그리퍼는 90mm 앞). 그 차이를 부르는
쪽이 계산하지 않는다.
좌표는 팔 기준이고 x 앞·y 왼쪽·z 위, 단위는 mm·도다.

## 가기 전에 길을 다 푼다

자세 열의 모든 경유점을 먼저 풀어 보고, 하나라도 걸리면 **아무것도 움직이지 않는다**. 범위 밖 목표를 잘라서 가지
않는 이유: 자르면 부른 쪽이 믿는 자리와 실제가 벌어지고, 그 다음 목표가 전부 틀린다.

길은 직선이 먼저다. 접힌 팔(파킹 자세)은 손목이 1축 위에 있어 직선으로는 첫 걸음부터 안 풀린다 — 그때는 관절
공간의 길(`ArmModel.plan_to` — 시연을 배운 길 모델, 못 쓰면 관절을 곧게)로 간다.

**먼 이동(`far`)은 처음부터 그 길이다.** 한 걸음 상한이 없는 대신 부르는 쪽이 적어서 청해야 한다 — 숫자를 잘못 적은
것과 멀리 가려는 것을 가르는 자리다. 집게가 곧게 가지 않으므로 내려가 쥐기에는 쓰지 않는다. 물체는 어느 길도 모른다.

## 박동은 **연 쪽의 것**만 센다

브라우저가 하나 떠 있으면 게이트웨이에는 늘 박동이 온다. 그것으로 외부 에이전트의 생존을 판정하면 에이전트가
죽어도 팔이 안 선다. 그래서 외부가 연 세션은 외부 박동만 본다. 끊기면 여기서 바로 세우고, 박동이 전부 끊긴
경우는 estopd 가 따로 잡는다(세션이 도는 동안 감시를 켠다 — `estop_bridge.sync_activities`). **힘은 남는다** — 세워 둔
팔의 힘을 끊으면 떨어진다. 그래서 끊긴 뒤의 팔은 그 자리에서 버틴다. 힘을 끊는 것은 사람이 누른 E-stop 뿐이다.

## 실물 규칙

실물 팔은 더 좁게 받는다(`REAL` — 작은 걸음, 절반의 빠르기, 한 번에 자세 하나, 먼 이동 없음). 세션은 **대기**로 열리고
사람이 화면에서 비밀번호를 넣어 허락해야 팔에 무엇이든 나간다. 가다가 닿으면 선다(`contact_stop`). 같은 규칙을 시뮬
팔에도 걸 수 있다(`real_rules`) — 실물에서 할 일을 먼저 그대로 해 보는 자리다. 여는 기준은 §8-3.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np

from app.services import contact_stop
from app.services.pose_leader import ACCEPT_DEG, ACCEPT_MM, MAX_JOINT_STEP_DEG, step_size, toward

logger = logging.getLogger(__name__)

HZ = 30.0
LEADER_PREFIX = "goal_"
SIM_PREFIX = "sim_"

#: 자세 열의 길이
MAX_PATH = 4
#: 가까운 길을 잘게 나누는 간격 — 이 사이에서 IK 가 이어지는지 본다
FINE_MM, FINE_DEG = 3.0, 1.5
#: 관절이 이보다 많이 도는 길은 가까운 목표에 어울리지 않는다 — 같은 자세의 다른 해로 뒤집히는 것이다
MAX_JOINT_TRAVEL_DEG = 120.0
#: 관절로 잇는 길은 곧지 않다 — 그 배부름만큼은 상자 밖을 봐준다
BULGE_MM = 20.0
#: 못 따라옴 — 지난 1초 동안 시킨 자리 중 가장 가까운 것과도 이만큼 떨어진 채 이 시간이 지나면 선다
LAG_WINDOW_S, LAG_MM, LAG_HOLD_S = 1.0, 25.0, 0.5
#: 도착 판정과, 도착을 기다리는 시간. 기다려도 이만큼 넘게 남으면 `tracking`
ARRIVE_MM, ARRIVE_DEG, SETTLE_S, MISS_MM, MISS_DEG = 3.0, 2.0, 1.5, 15.0, 8.0
#: 이보다 낡은 프레임밖에 없는 카메라는 **새로 잡지 않는다** — 발행자 없이 남은 정지 화면이다
CAMERA_STALE_S = 3.0
#: 팔로워 상태가 이보다 낡으면 어디 있는지 모르는 것이다
STATE_STALE_S = 0.5
#: 그리퍼 0→100 에 2초 (웹 리더의 토글과 같다)
GRIP_SPEED = 50.0
#: 시킨 것보다 이만큼(mm) 덜 닫혔으면 무언가를 물고 있다
HOLD_MM = 3.0

#: 세션 예산 — 자세 하나가 동작 하나다
MAX_MOVES, MAX_SECONDS, IDLE_S = 60, 600.0, 300.0
#: "이어서 허락" (§5-10) — 사람이 허락하며 켠다. 이 시간(초) 안에, 이만큼 더, 앞 세션이 닫힌 지 이만큼(초) 안에 다시 열 때만 안 묻는다
AGAIN_S, AGAIN_N, AGAIN_GAP_S = 600.0, 3, 30.0
#: 박동이 끊긴 뒤 세션을 닫기까지 — 그 사이 estopd 가 먼저 알아채고 저널에 남긴다. 팔은 이미 서 있다
BEAT_GRACE_S = 0.8

#: 가다가 선 것 — 거절이 아니다
STOPPED = ("tracking", "heartbeat", "halted", "contact")
HALTED = "화면에서 멈춤을 눌렀습니다"
WAITING = "사람의 허락을 기다리고 있습니다 — 직접 조종 화면에서 사람이 허락해야 합니다"

#: 실물 규칙에서 이만큼 닿으면 세션을 닫는다 — 위험한 동작을 되풀이해 하드웨어가 상한 전례가 있다(§1-2)
MAX_CONTACTS = 3
TOUCHED = f"무언가에 {MAX_CONTACTS}번 닿았다 — 장면을 보고 다시 여세요"
#: 닿아서 선 뒤 왔던 길로 되짚는 만큼과 그 틱. 시간이 아니라 거리로 센다 — 천천히 내려가다 닿았을 때도 떨어져야 한다
BACK_MM, BACK_DEG, BACK_TICKS = 15.0, 6.0, 5
#: 테이블 가까이의 느린 빠르기로 줄여 가는 가속도(mm/s²)
SLOW_MM_S2 = 200.0
#: 관절 통신이 끊긴 비트(`Arm._ERR_BITS` 0~5) — 이 상태로는 어디 있는지도, 서는지도 모른다
ERR_COMM = 0x3F

#: 집게 중심이 있어도 되는 상자(mm). 테이블 위 물건을 쥐려면 손가락 끝이 z≈0 근처까지 내려가야 한다
BOX = {"x": (100.0, 500.0), "y": (-300.0, 300.0), "z": (0.0, 450.0)}


def _ahead(m: float) -> np.ndarray:
    T = np.eye(4)
    T[2, 3] = m
    T.setflags(write=False)
    return T


#: link6 → 손가락 끝 사이. 시뮬 그리퍼의 것이다(`sim_demo.FINGER_REACH` 의 실측값) — 손가락이 실물보다 짧은 상자다
TOOL = _ahead(0.090)
#: 실물 PIPER 그리퍼의 것 — 도면의 손가락 끝이고, 깊이 카메라로 잰 값은 143mm 다(2026-12-30 .117). ⚠ 시뮬의 값을 쓰면
#: "큐브 높이로" 가 큐브보다 5cm 아래다
REAL_TOOL = _ahead(0.145)

#: 방향을 맞게 고르면 **어디든 닿는** 상자(mm). 막지 않는다 — 밖이어도 닿는 자리가 많고, 막는 것은 `BOX` 와 풀이다.
#: `down` 은 `orient="down"` 에 yaw 를 `DOWN_YAWS` 중에서 고를 때, `slanted` 는 아래에서 45° 안, `any` 는 아무 방향이다.
#: 자기 충돌과 테이블(z=0)까지 본 값이다. `down` 은 이 모듈의 풀이로 20mm 간격을 다 풀었고, 나머지는 관절 한계에서 10° 를
#: 남긴 10mm 지도에서 왔다 (wego-axiom 의 `piper_workspace/box_check.py`, 2026-12-30). 지도는 실물 그리퍼로 만들어, 시뮬의
#: `slanted`·`any` 는 아래쪽이 실제보다 좁다. 실물의 바닥 13mm 는 벌린 손가락의 모서리가 z=0 에 안 닿는 가장 낮은 자리다
BOXES = {"down": {"x": (180.0, 340.0), "y": (-220.0, 220.0), "z": (20.0, 130.0)},
         "slanted": {"x": (150.0, 500.0), "y": (-300.0, 300.0), "z": (40.0, 280.0)},
         "any": {"x": (130.0, 500.0), "y": (-300.0, 300.0), "z": (50.0, 450.0)}}
REAL_BOXES = {"down": {"x": (160.0, 340.0), "y": (-220.0, 220.0), "z": (13.0, 80.0)},
              "slanted": {"x": (210.0, 500.0), "y": (-300.0, 300.0), "z": (13.0, 270.0)},
              "any": {"x": (140.0, 500.0), "y": (-300.0, 300.0), "z": (13.0, 450.0)}}
#: 왼쪽(y+)과 오른쪽에서 먼저 해 볼 yaw. 한쪽만 쓰면 손목이 반대편까지 안 돈다
DOWN_YAWS = {"left": 123.0, "right": 93.0}

_XYZ, _RPY = ("x", "y", "z"), ("roll", "pitch", "yaw")
_DXYZ, _DRPY = ("dx", "dy", "dz"), ("droll", "dpitch", "dyaw")
POSE_KEYS = frozenset((*_XYZ, *_RPY, *_DXYZ, *_DRPY, "orient", "gripper", "far"))
#: 사람이 쓴 방향의 이름 — `demo1` 이 그 자리에서 가장 많이 쓴 것이다
DEMO, DEMOS = "demo", 3
#: 사람이 쓴 방향을 찾는 반지름(m). 닿는 것이 없으면 넓힌다 — 팔이 거의 다 뻗는 자리에서는 조금 옆의 방향이라야 닿는다
DEMO_NEAR_M = (0.05, 0.10, 0.15)
#: 똑바로 아래에서 이만큼까지 기울었으면 아래를 보는 것이다 — `down` 은 7°, 사람이 쓴 방향은 대개 30° 넘게 기운다
DOWN_TILT_DEG = 15.0


@dataclass(frozen=True)
class Limits:
    """한 걸음과 빠르기의 상한. 기본은 시뮬의 것이고 실물은 `REAL` 이다."""

    step_mm: float = 100.0
    step_deg: float = 30.0
    speed_mm: float = 80.0
    speed_deg: float = 30.0
    #: 먼 이동(`far`)의 빠르기. 빈 곳을 건너는 길이라 따로 둔다 — 80mm/s 로는 중앙 10초, 이것으로는 3초다.
    #: ⚠ 부르는 쪽이 죽으면 설 때까지(2초) 그만큼 더 간다. 실물에 그대로 쓰지 않는다
    far_speed_mm: float = 250.0
    far_speed_deg: float = 90.0
    joint_deg: float | None = None      # 관절 빠르기. None 이면 길 만들기의 기본(60°/s)
    #: 팔의 가장 낮은 점이 이 높이(mm) 아래면 이보다 빨리(mm/s) 내려가지 않는다. 알아채고 서기까지 0.1초가 걸리고 실물은 1mm
    #: 밀릴 때마다 3~4N·m 씩 버틴다 — 40mm/s 로 테이블에 닿으면 서기 전에 관절이 걸릴 수 있다(§8-9). 올라가고 옆으로 가는 것은 그대로다
    slow_below_mm: float | None = None
    slow_mm: float = 10.0
    path: int = MAX_PATH
    far: bool = True
    named_turns: bool = True            # 이름 붙은 방향(`orient`)은 각도 상한을 안 받나
    #: 접촉 정지 (`contact_stop`) — 0.5초 전보다 이만큼 바뀌었거나, 크기가 이만큼이면 선다. 0 이면 안 본다
    contact_rise_nm: float = 0.0
    contact_hard_nm: float = 0.0
    contact_samples: int = 1            # 잇달아 이만큼 넘어야 닿은 것이다 (20Hz)


#: 실물의 시작값(§8-3, 2026-12-30). 접촉 임계는 팔이 보고하는 N·m 이고 실물 기록으로 정했다(`contact_stop`) — 빈 곳에서
#: 두 표본을 잇달아 넘긴 값은 접고 펴는 동안에도 0.78 까지였다(한 표본짜리 튐은 1.31)
REAL = Limits(step_mm=40.0, step_deg=15.0, speed_mm=40.0, speed_deg=15.0, joint_deg=30.0, slow_below_mm=50.0, path=1, far=False,
              named_turns=False, contact_rise_nm=1.2, contact_hard_nm=8.0, contact_samples=2)


class GoalError(RuntimeError):
    """세션이 없거나 못 여는 이유 — 문구가 그대로 나간다."""


class Rejected(Exception):
    """안 가는 이유. `at` 은 몇 번째 자세인가(1부터), `more` 는 다음 부름에 쓸 것 —
    `orients`(그 자리에 닿는 사람이 쓴 방향들)·`note`·`also`(같은 부름에서 더 걸린 것들)."""

    def __init__(self, code: str, reason: str, at: int = 1, **more) -> None:
        super().__init__(reason)
        self.code, self.reason, self.at, self.more = code, reason, at, more


@dataclass
class Leg:
    """자세 하나로 가는 길."""

    T: np.ndarray            # 목표 (집게 중심)
    q: np.ndarray            # 경유점 (N,6), 0 번이 출발점. 안 움직이면 (1,6)
    gripper: float | None    # 도착한 **뒤에** 움직인다
    index: int               # 자세 열에서 몇 번째 (1부터)
    via: str = ""            # 길을 낸 것 — "line"(집게가 곧게) · "demo"(길 모델) · "joint"(관절을 곧게). 안 움직이면 ""
    note: str = ""           # 길 모델을 못 쓴 까닭


def leader_name(follower: str) -> str:
    return f"{LEADER_PREFIX}{follower}"


def rot(roll: float, pitch: float, yaw: float) -> np.ndarray:
    """`kinematics.rpy_from_matrix` 의 역 — 팔 기준 고정 축 `Rz·Ry·Rx`, 도."""
    (cr, sr), (cp, sp), (cy, sy) = ((math.cos(a), math.sin(a)) for a in np.radians([roll, pitch, yaw]))
    return np.array([[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
                     [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
                     [-sp, cp * sr, cp * cr]])


def tilt_deg(R: np.ndarray) -> float:
    """집게가 똑바로 아래에서 기운 각도."""
    return math.degrees(math.acos(min(1.0, max(-1.0, -float(R[2, 2])))))


def pose_dict(T: np.ndarray) -> dict[str, float]:
    from piper_robot import kinematics as K

    r, p, y = K.rpy_from_matrix(T[:3, :3])
    return {**{k: round(float(v) * 1000.0, 1) for k, v in zip(_XYZ, T[:3, 3])},
            "roll": round(float(r), 1), "pitch": round(float(p), 1), "yaw": round(float(y), 1)}


def _box():
    from piper_robot.endpose import WorkspaceBox

    return WorkspaceBox(**BOX)


def tool_for(follower: str, model) -> np.ndarray:
    """모델의 말단 → 집게 중심. 외부 그리퍼가 달렸으면 모델의 말단이 벌써 집게 중심이다.
    ⚠ 실물 **규칙**이 아니라 실물 **팔**인지로 가른다 — 시뮬 팔은 실물 규칙으로 열어도 손가락이 짧다."""
    if model.tool is not None:
        return np.eye(4)
    return TOOL if follower.startswith(SIM_PREFIX) else REAL_TOOL


def boxes_for(follower: str, model) -> dict:
    """그 팔의 방향별 상자. 외부 그리퍼가 달린 팔은 재지 않아 없다."""
    if model.tool is not None:
        return {}
    return BOXES if follower.startswith(SIM_PREFIX) else REAL_BOXES


# ── 순수 계산 — 스레드도 shm 도 모른다 (테스트) ──────────────────────────────

class GoalMotion:
    """검사하고, 길을 풀고, 틱마다 하나씩 낸다. 시각과 팔로워의 실측은 밖에서 준다."""

    def __init__(self, model, q0_rad, gripper0: float, *, tool: np.ndarray = TOOL, boxes: dict = BOXES,
                 floor_cm: float | None = None, stroke_mm: float = 68.0, limits: Limits = Limits()) -> None:
        self.full = model
        self.model = model.commandable()     # 푼 해가 팔에 그대로 명령되는 범위 (`ArmModel.commandable`)
        self.tool, self.tool_inv = tool, np.linalg.inv(tool)
        self.floor_cm, self.stroke_mm, self.limits = floor_cm, float(stroke_mm), limits
        self.box, self.boxes = _box(), boxes
        self.q = np.asarray(q0_rad, float).copy()      # 지금 내는 관절 목표
        self.gripper = float(gripper0)                 # 지금 내는 그리퍼 목표
        self.legs: list[Leg] = []
        self.done = 0
        self.total = 0                                 # 이 세션에서 간 자세 전부 (예산)
        self.halts = 0                                 # 멈춤을 누른 횟수 — 그 전에 풀던 길을 버리는 데 쓴다
        self.outcome: tuple[str, str, int] | None = None     # (code, 이유, 몇 번째). 갔으면 ("ok", "", n)
        self.actual_q: np.ndarray | None = None
        self.actual_grip: float | None = None
        self._phase, self._i, self._t = "", 0, 0.0
        self._trail: deque = deque()
        self._lag_since: float | None = None
        self._grip_seen: deque = deque()
        self._back: deque = deque()        # 닿아서 선 뒤 되짚을 길

    # ── 기구학 ──
    def fk(self, q) -> np.ndarray:
        return self.full.fk(np.asarray(q, float)) @ self.tool

    def down(self, yaw: float | None = None) -> np.ndarray:
        """위에서 잡는 방향. 손으로 적은 회전은 IK 가 못 푼다 — 찾아 둔 해의 것을 쓴다(`sim_demo`).
        `yaw` 는 자세에서 읽히는 그 값이다. 기운 채로 수직 축만 돌린다."""
        from app.services.sim_demo import grasp_rotation
        from piper_robot import kinematics as K

        R = grasp_rotation(self.model)
        return R if yaw is None else rot(0.0, 0.0, yaw - float(K.rpy_from_matrix(R)[2])) @ R

    def down_min_z(self) -> float | None:
        """아래를 볼 때 집게 중심이 내려갈 수 있는 가장 낮은 z(mm). 방향이 같으면 어디서나 같다. 바닥이 꺼져 있으면 None."""
        from app.services.sim_demo import GRASP_SEED_DEG

        if self.floor_cm is None:
            return None
        q = np.radians(GRASP_SEED_DEG)
        reach = float(self.fk(q)[2, 3] - self.full.lowest_z(q)) * 1000.0
        # 0.5 는 IK 가 남기는 오차 몫이다 — 말해 준 값이 걸리면 안 된다
        return max(BOX["z"][0], float(math.ceil(self.floor_cm * 10.0 + reach + 0.5)))

    def space(self) -> dict:
        """갈 수 있는 곳 — 막는 상자(`box_mm`), 방향별로 닿는 상자, 아래를 볼 때의 최저, link6 에서 집게 중심까지."""
        low = self.down_min_z()
        boxes = {name: {k: list(v) for k, v in b.items()} for name, b in self.boxes.items()}
        for b in boxes.values() if low is not None else ():          # 바닥 한계가 더 높으면 그것이 바닥이다
            b["z"][0] = max(b["z"][0], low)
        return {"box_mm": {k: list(v) for k, v in BOX.items()}, "boxes_mm": boxes, "down_min_z_mm": low,
                "tip_mm": round(float(self._flange_to_tip()[2, 3]) * 1000.0, 1)}

    def _flange_to_tip(self) -> np.ndarray:
        return self.tool if self.full.tool is None else np.asarray(self.full.tool.T) @ self.tool

    def orients(self, T: np.ndarray) -> list[tuple[dict, np.ndarray]]:
        """`T` 의 자리에서 사람이 쓴 방향 중 **거기 닿는 것**, 많이 쓴 것부터. 이름은 그 자리에서만 뜻이 있다."""
        if self.full.prior is None:
            return []
        at = T.copy()
        for radius in DEMO_NEAR_M:
            out = []
            for R, used in self.full.prior.orientations_near(T[:3, 3], DEMOS, self._flange_to_tip(), radius):
                at[:3, :3] = R
                if self.model.ik_far(at @ self.tool_inv, self.model.home()).ok:
                    pose = pose_dict(at)
                    out.append(({"orient": f"{DEMO}{len(out) + 1}", "used": used,
                                 "tilt_deg": round(tilt_deg(R)),
                                 **{k: pose[k] for k in _RPY}}, R))
            if out:
                return out
        return []

    def _unknown_place(self, T: np.ndarray) -> str:
        """시연이 간 적 없는 자리면 그 말. 거절에 덧붙일 뿐 그것으로 막지 않는다 — 시연이 덮는 곳은 닿는 곳의 일부다."""
        from piper_robot.trajectory import KNOWN

        p = self.full.prior
        far = p is not None and p.familiarity(T @ np.linalg.inv(self._flange_to_tip())) > KNOWN
        return "시연이 간 적 없는 자리입니다" if far else ""

    # ── 목표 읽기 ──
    def target(self, spec: dict, base: np.ndarray, at: int) -> np.ndarray:
        """자세 하나 → 4x4. 안 준 축은 앞 자세(`base`)의 값이다."""
        extra = set(spec) - POSE_KEYS
        if extra:
            raise Rejected("bad_request", f"모르는 값입니다: {', '.join(sorted(extra))}", at)
        given = {k: v for k, v in spec.items() if v is not None}
        for k, v in given.items():
            if k not in ("orient", "far") and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
                raise Rejected("bad_request", f"{k} 는 숫자입니다", at)
        for a, b in ((_XYZ, _DXYZ), (_RPY, _DRPY)):
            if any(k in given for k in a) and any(k in given for k in b):
                raise Rejected("bad_request", "절대값과 상대값을 한 자세에 섞을 수 없습니다", at)
        turns = [k for k in (*_RPY, *_DRPY) if k in given]
        if "orient" in given and turns and not (given["orient"] == "down" and turns == ["yaw"]):
            raise Rejected("bad_request", 'orient 와 같이 줄 수 있는 각도는 "down" 의 yaw 뿐입니다', at)
        if "gripper" in given and not 0.0 <= given["gripper"] <= 100.0:
            raise Rejected("bad_request", "gripper 는 0(닫힘)~100(열림)입니다", at)
        T = base.copy()
        for i, (a, d) in enumerate(zip(_XYZ, _DXYZ)):
            if a in given:
                T[i, 3] = given[a] / 1000.0
            elif d in given:
                T[i, 3] += given[d] / 1000.0
        if "orient" in given:
            T[:3, :3] = self.down(given.get("yaw")) if given["orient"] == "down" else self._demo_rotation(given["orient"], T, at)
        elif any(k in given for k in _RPY):
            now = pose_dict(base)
            T[:3, :3] = rot(*(given.get(k, now[k]) for k in _RPY))
        elif turns:
            T[:3, :3] = rot(*(given.get(k, 0.0) for k in _DRPY)) @ base[:3, :3]
        return T

    def _demo_rotation(self, name: str, T: np.ndarray, at: int) -> np.ndarray:
        if name not in (f"{DEMO}{i}" for i in range(1, DEMOS + 1)):
            raise Rejected("bad_request", 'orient 는 "down" 이나 "demo1"~"demo3" 입니다', at)
        found = self.orients(T)
        for info, R in found:
            if info["orient"] == name:
                return R
        raise Rejected("unreachable", f"그 자리에서 사람이 쓴 방향은 {len(found)}개뿐입니다" if found
                       else "그 자리에는 사람이 쓴 방향이 없습니다", at, orients=[i for i, _ in found],
                       note=self._unknown_place(T))

    # ── 검사 + 길 ──
    def plan(self, specs: list[dict], q0: np.ndarray | None = None) -> list[Leg]:
        """전부 풀어 본다. 하나라도 걸리면 `Rejected` — 그때 움직인 것은 없다. `q0` 은 출발 자세(기본 지금 목표)."""
        if not specs:
            raise Rejected("bad_request", "갈 자세가 없습니다")
        cap = self.limits.path
        if len(specs) > cap:
            raise Rejected("bad_request", f"한 번에 자세 {cap}개까지입니다 ({len(specs)}개를 받았습니다)", cap + 1)
        if not self.limits.far and any(s.get("far") for s in specs):
            raise Rejected("bad_request", "실물 규칙에서는 far 를 쓸 수 없습니다 — 한 걸음씩 나누세요",
                           next(i for i, s in enumerate(specs, 1) if s.get("far")))
        q, legs = self.q if q0 is None else q0, []
        for at, spec in enumerate(specs, 1):
            base = self.fk(q)
            T = self.target(spec, base, at)
            grip = spec.get("gripper")
            moves = any(spec.get(k) is not None for k in POSE_KEYS - {"gripper", "far"})
            if not moves and grip is None:
                raise Rejected("bad_request", "자세가 비어 있습니다 — 갈 곳이나 gripper 를 주세요", at)
            try:
                path, via, note = self._route(q, base, T, self._named(spec, base), bool(spec.get("far")), at) if moves \
                    else (q[None].copy(), "", "")
            except Rejected as r:
                also = self._also(r, specs, q, base, T)
                if also:
                    r.more["also"] = also
                raise
            legs.append(Leg(T, path, None if grip is None else float(grip), at, via, note))
            q = path[-1]
        return legs

    def _named(self, spec: dict, base: np.ndarray) -> bool:
        """각도 상한을 안 받나. 이름 붙은 방향은 찾아 둔 해라 잘못 계산한 숫자일 수 없고, 접힌 팔에서는 100° 넘게 돈다.
        이미 아래를 보는데 yaw 를 적었으면 그 숫자만큼 도는 것이라 상한을 받는다. 실물은 언제나 받는다 — 접힌 팔을
        펴 아래를 보게 두는 것은 여는 사람의 몫이다(§8-3)."""
        return self.limits.named_turns and spec.get("orient") is not None and not (spec.get("yaw") is not None and tilt_deg(base[:3, :3]) <= DOWN_TILT_DEG)

    def _also(self, first: Rejected, specs: list[dict], q, base: np.ndarray, T: np.ndarray) -> list[dict]:
        """걸린 자세의 **다른** 까닭과 그 뒤 자세들의 까닭. 하나씩 말하면 하나를 고칠 때마다 다음이 걸린다 — 들고 가는
        길 하나에 네다섯 번을 거절당했다(§7-3). 자리만 본다: 사이의 길은 앞 자세를 고치면 달라지므로 말하지 않는다."""
        out: list[Rejected] = []
        for at in range(first.at, len(specs) + 1):
            spec = specs[at - 1]
            try:
                if at > first.at:
                    T = self.target(spec, base, at)
                self._check_step(base, T, self._named(spec, base), bool(spec.get("far")), at)
            except Rejected as r:
                out.append(r)
                if r.code not in ("too_far", "out_of_box"):
                    break                                  # 어디로 가라는 것인지 모르면 그 뒤도 모른다
            known = at == first.at and first.code == "unreachable"            # 이미 말한 것을 다시 풀지 않는다
            stays = max(step_size(base, T)) < 0.05                            # 집게만 여닫는 자세는 볼 것이 없다
            if not known and not stays and self.box.contains(*(T[:3, 3] * 1000.0))[0]:
                sol = self.model.ik_far(T @ self.tool_inv, q)
                if not sol.ok:
                    out.append(Rejected("unreachable", self._why_unreachable(q, T), at))
                else:
                    try:
                        self._check_floor(np.stack([q, sol.q]), at)
                    except Rejected as r:
                        out.append(r)
                    q = sol.q
            base = T
        return [{"at": r.at, "code": r.code, "reason": r.reason} for r in out if (r.at, r.code) != (first.at, first.code)]

    def _check_step(self, base: np.ndarray, T: np.ndarray, named: bool, far: bool, at: int) -> tuple[float, float]:
        """상자와 한 걸음 상한. `(mm, 도)`."""
        ok, why = self.box.contains(*(T[:3, 3] * 1000.0))
        out0, out1 = (self.box.excursion(*(X[:3, 3] * 1000.0)) for X in (base, T))
        # 밖에서 시작했으면 돌아오는 쪽은 받는다 — 막으면 영영 못 빠져나온다 (`endpose.step_target` 과 같은 규칙)
        if not ok and not (out0 > 0 and out1 < out0):
            raise Rejected("out_of_box", why, at)
        mm, deg = step_size(base, T)
        if mm > self.limits.step_mm + 0.5 and not far:
            raise Rejected("too_far", f"한 걸음은 {self.limits.step_mm:.0f}mm 까지입니다 — {mm:.0f}mm 떨어져 있습니다. "
                                      "사이에 자세를 더 넣어 나누세요", at)
        if deg > self.limits.step_deg + 0.5 and not named and not far:
            raise Rejected("too_far", f"한 걸음에 도는 각도는 {self.limits.step_deg:.0f}° 까지입니다 — {deg:.0f}° 입니다. "
                                      "나누어 돌리거나, 둘레가 비었으면 far 로 한 번에 도세요" if self.limits.far else
                           f"한 걸음에 도는 각도는 {self.limits.step_deg:.0f}° 까지입니다 — {deg:.0f}° 입니다. 나누어 도세요", at)
        return mm, deg

    def _route(self, q, base: np.ndarray, T: np.ndarray, named: bool, far: bool,
               at: int) -> tuple[np.ndarray, str, str]:
        """`(경유점, 길을 낸 것, 길 모델을 못 쓴 까닭)`."""
        mm, deg = self._check_step(base, T, named, far, at)
        if mm < 0.05 and deg < 0.05:
            return np.asarray(q, float)[None].copy(), "", ""
        edge = max(self.box.excursion(*(X[:3, 3] * 1000.0)) for X in (base, T)) + BULGE_MM
        # `far` 여도 한 걸음 안이면 곧게 간다 — 적어 둔 것이 가까운 이동의 모양을 바꾸지 않는다
        if mm <= self.limits.step_mm + 0.5 and (deg <= self.limits.step_deg + 0.5 or named):
            path = self._straight(q, base, T, mm, deg)
            if path is not None:
                self._check_path(path, edge, at)
                return self._timed(path), "line", ""
        no = None
        for shape in ("demo", "joint"):
            got = self.full.plan_to(T @ self.tool_inv, q, floor_m=None, shape=shape)
            if not got.ok:
                raise Rejected("unreachable", self._why_unreachable(q, T), at,
                               orients=[i for i, _ in self.orients(T)], note=self._unknown_place(T))
            try:
                # 멀리 가면 많이 도는 것이 정상이다 (시연 자세 사이에서도 2% 가 120° 를 넘는다)
                self._check_path(got.q, edge, at, turns=not far)
            except Rejected as r:
                no = r
                if got.via == "joint":
                    break
                continue
            note = got.note or (f"길 모델의 길이 검사에 걸렸습니다: {no.reason}" if no else "")
            return self._timed(got.q, far), got.via, note
        raise no

    def _check_path(self, path: np.ndarray, edge: float, at: int, turns: bool = True) -> None:
        travel = float(np.degrees(np.abs(path[-1] - path[0])).max())
        if turns and travel > MAX_JOINT_TRAVEL_DEG:
            raise Rejected("unreachable", f"그 자세로 가려면 관절 하나가 {travel:.0f}° 돌아야 합니다 — 다른 방향으로 다가가세요", at)
        if any(self.box.excursion(*(self.fk(x)[:3, 3] * 1000.0)) > edge for x in path):
            raise Rejected("out_of_box", "가는 길이 작업 공간을 벗어납니다 — 더 짧게 나누세요", at)
        self._check_floor(path, at)

    def _check_floor(self, path: np.ndarray, at: int) -> None:
        from app.services.relay import below_floor

        low = min((v for a, b in zip(path[:-1], path[1:])
                   if (v := below_floor(self.full, b, a, self.floor_cm)) is not None), default=None)
        if low is not None:
            up = (self.floor_cm - low) * 10.0 + 1.0
            raise Rejected("floor", f"바닥 한계에 걸립니다 — 이 방향으로는 집게를 {up:.0f}mm 더 올려야 합니다", at)

    def _straight(self, q, base, T, mm: float, deg: float) -> np.ndarray | None:
        """집게 중심이 직선으로 가는 길. 도중에 안 풀리면 None."""
        n = max(1, math.ceil(max(mm / FINE_MM, deg / FINE_DEG)))
        out = [np.asarray(q, float)]
        for i in range(1, n + 1):
            # 거의 안 도는 걸음은 나누지 않는다 — 0 에 가까운 각을 나누면 slerp 가 0/0 이 된다
            want, _ = toward(base, T, mm * i / n, deg * i / n if deg > 0.01 else 1.0)
            sol = self.model.ik(want @ self.tool_inv, out[-1])
            if not sol.ok:
                d_mm, d_deg = step_size(self.fk(sol.q), want)
                if d_mm > ACCEPT_MM or d_deg > ACCEPT_DEG:
                    return None
            if float(np.degrees(np.abs(sol.q - out[-1])).max()) > MAX_JOINT_STEP_DEG:
                return None
            out.append(sol.q)
        return np.asarray(out)

    def _reach_z(self, q, T: np.ndarray) -> int | None:
        """같은 x·y·방향으로 닿는 가장 높은 z(mm, 10 단위). 아래를 보는 `T` 보다 낮은 데서 찾는다."""
        lower, least = T.copy(), math.ceil(self.down_min_z() or 1.0)       # 바닥에 걸릴 높이를 권하지 않는다
        for z in range(math.ceil(T[2, 3] * 100.0 - 1e-6) * 10 - 10, least - 1, -10):
            lower[2, 3] = z / 1000.0
            if self.model.ik_far(lower @ self.tool_inv, q).ok:
                return z
        return None

    def _why_unreachable(self, q, T) -> str:
        p = T[:3, 3] * 1000.0
        # 방향을 이름으로 줬든 이어받았든 같다 — 아래를 보는 자세는 낮은 데서만 풀린다. 얼마나 내려야 하는지를 같이 말해야
        # 다음 부름이 맞는다
        if tilt_deg(T[:3, :3]) <= DOWN_TILT_DEG:
            z = self._reach_z(q, T)
            if z is not None:
                return f"아래를 보는 자세로는 거기 못 닿습니다. 같은 x·y 에서 z {z}mm 이하면 닿습니다"
            # 손목이 거기까지 안 도는 각도다. 집게는 반 바퀴 돌려도 같은 것을 같은 면으로 문다
            half, now = T.copy(), pose_dict(T)["yaw"]
            yaw = round(now + (180.0 if now <= 0 else -180.0))        # 말해 줄 숫자 그대로 확인한다
            half[:3, :3] = rot(0.0, 0.0, yaw - now) @ T[:3, :3]
            half[2, 3] += 0.010                           # 청한 높이부터 본다
            z = self._reach_z(q, half)
            if z is not None:
                z = min(z, math.floor(p[2]))
                if not self.limits.far:
                    return f"손목이 그 각도까지 안 돕니다. 반 바퀴 돌린 yaw {yaw} 로 나누어 돌리면 같은 면을 물고, z {z}mm 이하에서 닿습니다"
                return (f"손목이 그 각도까지 안 돕니다. 반 바퀴 돌린 yaw {yaw} 를 far 와 같이 주면 같은 면을 물고, "
                        f"z {z}mm 이하에서 닿습니다")
        return f"그 자세로는 거기 못 닿습니다 (x {p[0]:.0f}, y {p[1]:.0f}, z {p[2]:.0f}mm) — 가까이 하거나 방향을 바꾸세요"

    def _timed(self, path: np.ndarray, far: bool = False) -> np.ndarray:
        """서서 출발, 서서 도착. 관절 속도와 **집게 속도** 둘 다 상한 안으로."""
        from piper_robot import trajectory as TR

        lim = self.limits
        cap_mm, cap_deg = (lim.far_speed_mm, lim.far_speed_deg) if far else (lim.speed_mm, lim.speed_deg)
        v, a = math.radians(lim.joint_deg or TR.VMAX_DEG), math.radians(TR.AMAX_DEG)
        for _ in range(6):
            out = TR.retime(path, v, a, HZ)
            Ts = [self.fk(x) for x in out]
            steps = [step_size(p, n) for p, n in zip(Ts[:-1], Ts[1:])]
            over = max(max(s[0] for s in steps) * HZ / cap_mm, max(s[1] for s in steps) * HZ / cap_deg)
            if over <= 1.02:
                break
            v, a = v / over, a / over ** 2
        return self._gentle(out)

    def _gentle(self, q: np.ndarray) -> np.ndarray:
        """테이블 가까이에서 내려가는 구간만 늘린다. 길은 그대로고 시간만 바뀐다."""
        from piper_robot import kinematics as K

        lim = self.limits
        if lim.slow_below_mm is None:
            return q
        low = K.lowest_z(q, self.full.geom, self.full.tool) * 1000.0
        cap = np.sqrt(lim.slow_mm ** 2 + 2.0 * SLOW_MM_S2 * np.maximum(0.0, low[1:] - lim.slow_below_mm))
        dt = np.maximum(1.0 / HZ, -np.diff(low) / cap)
        t = np.r_[0.0, np.cumsum(dt)]
        n = math.ceil(t[-1] * HZ - 1e-6)
        if n < len(q):
            return q
        at = np.linspace(0.0, t[-1], n + 1)
        return np.stack([np.interp(at, t, q[:, j]) for j in range(q.shape[1])], axis=1)

    # ── 가기 ──
    @property
    def moving(self) -> bool:
        return bool(self.legs)

    @property
    def gripping(self) -> bool:
        return self._phase in ("grip", "gripped")

    @property
    def backing(self) -> bool:
        """닿아서 물러나는 중인가."""
        return bool(self._back)

    def begin(self, legs: list[Leg]) -> None:
        self.legs, self.done, self.outcome = list(legs), 0, None
        self._back.clear()
        self._trail.clear()
        self._lag_since = None
        self._start_leg()

    # ── 가는 중에 온 걸음 (조작판, §4-1) ──
    def end_q(self) -> np.ndarray:
        """지금 가는 길이 끝나는 자리."""
        return self.legs[-1].q[-1] if self.legs else self.q

    def ahead(self) -> tuple[float, float]:
        """아직 갈 길 (mm, 도). 직선거리가 아니라 **남은 길**이다 — 갔다 오는 걸음도 쌓인 것이다."""
        at, mm, deg = self.fk(self.q if self.actual_q is None else self.actual_q), 0.0, 0.0
        for leg in self.legs:
            a, b = step_size(at, leg.T)
            at, mm, deg = leg.T, mm + a, deg + b
        return mm, deg

    def check_room(self, spec: dict) -> None:
        """이 걸음을 뒤에 이으면 한 걸음 상한보다 앞서나. 앞서면 `busy` — 클릭이 팔보다 빨라도 한 걸음 치까지다."""
        if not self.legs:
            return
        base = self.fk(self.end_q())
        d_mm, d_deg = step_size(base, self.target(spec, base, 1))
        mm, deg = self.ahead()
        # 제자리에서 여닫는 것은 앞서는 거리를 안 늘린다 — 개수만 본다
        still = d_mm < 0.05 and d_deg < 0.05
        if len(self.legs) >= MAX_PATH or not still and (
                mm + d_mm > self.limits.step_mm + ARRIVE_MM or deg + d_deg > self.limits.step_deg + ARRIVE_DEG):
            raise Rejected("busy", "가는 중이라 더 쌓을 수 없습니다 — 팔이 따라오면 다시 누르세요")

    def append(self, legs: list[Leg]) -> None:
        if not self.legs:
            self.begin(legs)
            return
        for leg in legs:
            leg.index = self.legs[-1].index + 1
            self.legs.append(leg)

    def halt(self, reason: str) -> None:
        self.halts += 1
        if self.legs:
            self.stop_here("halted", reason)

    def _start_leg(self) -> None:
        self._phase, self._i = "go", 0

    def stop_here(self, code: str, reason: str) -> None:
        """그 자리에 선다 — 목표를 **실제** 자세로 당긴다. 남은 자세는 버린다."""
        if self.actual_q is not None:
            self.q = self.actual_q.copy()
        if self.actual_grip is not None and self._phase in ("grip", "gripped"):
            self.gripper = self.actual_grip
        at = self.legs[0].index if self.legs else self.done
        self.legs, self._phase = [], ""
        self.outcome = (code, reason, at)

    def contact(self, reason: str) -> None:
        """닿았다 — 서고, **왔던 길로** 조금 물러난다. 서기만 하면 누르던 힘이 남는다(시뮬 22N)."""
        leg, i = (self.legs[0] if self.legs else None), self._i
        back = []
        if leg is not None and i > 0 and self._phase not in ("grip", "gripped"):
            here, j = self.fk(leg.q[i]), i
            while j > 0:
                j -= 1
                mm, deg = step_size(self.fk(leg.q[j]), here)
                if mm >= BACK_MM or deg >= BACK_DEG:
                    break
            back = [leg.q[round(k)] for k in np.linspace(i, j, BACK_TICKS + 1)[1:]]
        self.stop_here("contact", reason)
        self._back = deque(back)

    def step(self, now: float, actual: dict | None) -> dict[str, float]:
        """한 틱. `actual` 은 팔로워의 정규화 관절값(없거나 낡았으면 None). 늘 목표를 돌려준다."""
        from piper_robot import kinematics as K

        if actual is not None:
            self.actual_q = K.norm_to_rad(np.array([[actual[j] for j in K.ARM_JOINTS]], float))[0]
            self.actual_grip = float(actual.get("gripper", 0.0))
        if self.legs:
            if actual is None:
                self._lag(now, True, "팔의 상태가 오지 않습니다")
            else:
                self._advance(now)
        elif self._back:
            self.q = self._back.popleft()
        return self.goal()

    def _lag(self, now: float, behind: bool, why: str) -> bool:
        if not behind:
            self._lag_since = None
            return False
        if self._lag_since is None:
            self._lag_since = now
        if now - self._lag_since < LAG_HOLD_S:
            return False
        self.stop_here("tracking", why)
        return True

    def _advance(self, now: float) -> None:
        leg = self.legs[0]
        here = self.fk(self.actual_q)
        if self._phase == "go":
            if self._i < len(leg.q) - 1:
                self._i += 1
                self.q = leg.q[self._i]
            self._trail.append((now, self.fk(self.q)[:3, 3]))
            while self._trail and now - self._trail[0][0] > LAG_WINDOW_S:
                self._trail.popleft()
            gap = min(float(np.linalg.norm(here[:3, 3] - p)) for _, p in self._trail) * 1000.0
            if self._lag(now, gap > LAG_MM, f"팔이 못 따라옵니다 — 시킨 길에서 {gap:.0f}mm 떨어져 있습니다"):
                return
            if self._i >= len(leg.q) - 1:
                self._phase, self._t = "settle", now
        if self._phase == "settle":
            mm, deg = step_size(self.fk(self.q), here)
            if (mm > ARRIVE_MM or deg > ARRIVE_DEG) and now - self._t < SETTLE_S:
                return
            if mm > MISS_MM or deg > MISS_DEG:
                self.stop_here("tracking", f"도착하지 못했습니다 — {mm:.0f}mm · {deg:.0f}° 남았습니다")
                return
            self._phase = "grip"
        if self._phase == "grip":
            if leg.gripper is not None and self.gripper != leg.gripper:
                d = GRIP_SPEED / HZ
                self.gripper += max(-d, min(d, leg.gripper - self.gripper))
                self._t = now
                self._grip_seen.clear()
                return
            self._phase = "gripped"
        if self._phase == "gripped":
            if leg.gripper is not None:
                self._grip_seen.append((now, self.actual_grip))
                while now - self._grip_seen[0][0] > 0.4:
                    self._grip_seen.popleft()
                vals = [g for _, g in self._grip_seen]
                still = now - self._t > 0.4 and max(vals) - min(vals) < 1.0
                if not still and now - self._t < SETTLE_S:
                    return
            self.done += 1
            self.total += 1
            self.legs.pop(0)
            if self.legs:
                self._start_leg()
            else:
                self._phase, self.outcome = "", ("ok", "", self.done)

    def follow(self) -> None:
        """목표를 팔의 지금 자세에 둔다 — 아직 잡지 않은 팔은 사람이 옮길 수 있다."""
        if self.actual_q is not None:
            self.q = self.actual_q.copy()
            self.gripper = self.actual_grip

    # ── 읽기 ──
    def goal(self) -> dict[str, float]:
        from app.services.relay import _norm_from_rad

        g = _norm_from_rad(self.q)
        g["gripper"] = self.gripper
        return g

    def report(self) -> dict:
        """다음 판단의 재료 — **실제** 관절로 푼 것이다."""
        q = self.q if self.actual_q is None else self.actual_q
        grip = self.gripper if self.actual_grip is None else self.actual_grip
        here, want = self.fk(q), self.fk(self.q)
        opening, asked = grip * self.stroke_mm / 100.0, self.gripper * self.stroke_mm / 100.0
        return {"pose": pose_dict(here), "error_mm": round(step_size(want, here)[0], 1),
                "gripper": {"commanded": round(self.gripper, 1), "opening_mm": round(opening, 1),
                            "holding": bool(opening - asked > HOLD_MM)}}


# ── 저널 — 사진은 안 싣는다 ───────────────────────────────────────────────────

def journal_dir() -> Path:
    from app.core.config import settings

    return Path(settings.log_dir) / "motion_sessions"


def sessions_log(limit: int = 50) -> list[dict]:
    """지난 세션 목록 — 최신 먼저. 끝맺음이 없는 것은 게이트웨이가 도중에 죽은 것이다."""
    out = []
    for p in sorted(journal_dir().glob("*.jsonl"), reverse=True)[:limit]:
        head = tail = None
        for row in _rows(p):
            if row.get("kind") == "start":
                head = row
            elif row.get("kind") == "stop":
                tail = row
        if head is not None:
            out.append({"id": p.stem, "follower": head.get("follower"), "owner": head.get("owner"),
                        "started": head.get("t"), "ended": (tail or {}).get("reason"),
                        "summary": (tail or {}).get("summary")})
    return out


def session_calls(sid: str) -> list[dict] | None:
    p = journal_dir() / f"{sid}.jsonl"
    if p.parent != journal_dir() or not p.is_file():
        return None
    return [r for r in _rows(p) if r.get("kind") == "call"]


def _rows(p: Path):
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            yield json.loads(line)
        except ValueError:
            continue         # 쓰다 죽은 마지막 줄


# ── 카메라 ───────────────────────────────────────────────────────────────────

class _Cameras:
    """세션이 도는 동안 **읽는 곳**이 된다 — 안 그러면 데몬이 아무도 안 보는 카메라를 닫는다.

    세그먼트가 있다고 다 카메라는 아니다. 스캔이 썸네일 한 장을 남기고, 연결한 적 없는 카메라는 그 정지 화면이 치워지지
    않는다 — 그대로 내보내면 모델이 지금 화면으로 읽는다(2026-12-22). 그래서 **이어서 찍히는 것만** 새로 잡는다. 잡은
    뒤에 멎은 것은 놓지 않는다: 그건 카메라가 죽은 것이고, 나이로 보여 준다.
    """

    def __init__(self, follower: str) -> None:
        self.follower = follower
        self._subs: dict = {}
        #: 마지막으로 **내보낸** 화면이 찍힐 때의 카메라 — 이름 → (폭, 높이, 자세 또는 못 재는 이유, 깊이 또는 못 읽는 이유)
        self.seen: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def live(self) -> list[str]:
        """잡고 있는 카메라. 화면과 모델에게는 이것이 카메라 목록이다."""
        return list(self._subs)

    def names(self) -> list[str]:
        """세그먼트 이름 전부 — 남은 정지 화면도 들어 있다.

        실물 화면은 사람이 적어 둔 것(`PIPER_EXT_CAMERAS`)만이다. 부르는 쪽이 화면을 밖으로 보내므로 무엇이 나가는지는
        그 목록이 정한다 — 비어 있으면 하나도 안 나간다(§11-6)."""
        from piper_shm.segment import list_segments

        if self.follower.startswith(SIM_PREFIX):
            return [n for n in list_segments() if n.startswith(SIM_PREFIX)]
        allowed = shared_cameras()
        return [n for n in list_segments() if n in allowed]

    def refresh(self) -> None:
        """새로 생긴 것은 잡고 사라진 것은 놓는다. 1초마다 부른다."""
        from piper_shm import Subscriber

        with self._lock:
            live = self.names()
            for n, s in list(self._subs.items()):
                if n not in live or s.orphaned:
                    self._subs.pop(n).close()
            for n in live:
                if n not in self._subs:
                    try:
                        s = Subscriber(n)
                        if s.count() < 2 or time.time_ns() - s.wall_ns() > CAMERA_STALE_S * 1e9:
                            s.close()
                            continue
                        self._subs[n] = s
                    except Exception as exc:
                        logger.debug("카메라 %s 를 못 열었다: %s", n, exc)

    def shots(self, want: list[str] | None, long_side: int, after_ns: int) -> list[dict]:
        """`after_ns` 뒤에 찍힌 프레임. 1초 안에 안 오면 있는 것을 나이와 함께 준다."""
        import cv2

        from app.services.shm_snapshot import encode_bgr

        self.refresh()
        out, frozen = [], set()
        with self._lock:
            for n, s in self._subs.items():
                if want and n not in want:
                    continue
                deadline = time.monotonic() + 1.0
                got = s.read()
                while (got is None or got[2] < after_ns) and time.monotonic() < deadline:
                    time.sleep(0.01)
                    got = s.read()
                if got is None:
                    continue
                if got[2] < after_ns:
                    frozen.add(n)
                img = got[0]
                k = long_side / max(img.shape[:2])
                if k < 1.0:
                    img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
                jpg = encode_bgr(img, 85)
                if jpg:
                    out.append({"camera": n, "width": img.shape[1], "height": img.shape[0],
                                "age_s": round(max(0.0, (time.time_ns() - got[2]) / 1e9), 2),
                                "jpeg_b64": base64.b64encode(jpg).decode()})
        views = camera_views(self.follower) if out else {}
        for s in out:
            n = s["camera"]
            view = "그 카메라의 화면이 멎어 있습니다" if n in frozen else views.get(n, "그 카메라의 자세를 모릅니다")
            self.seen[n] = (s["width"], s["height"], view, view if isinstance(view, str) else camera_depth(self.follower, n, view, after_ns))
        return out

    def ages(self) -> dict[str, float]:
        """카메라마다 마지막 프레임의 나이(초). 화면을 뜨는 중이면 비운다 — 상태 조회가 그것을 기다리면 안 된다."""
        if not self._lock.acquire(blocking=False):
            return {}
        try:
            now = time.time_ns()
            return {n: round(max(0.0, (now - s.wall_ns()) / 1e9), 2) for n, s in self._subs.items()}
        finally:
            self._lock.release()

    def close(self) -> None:
        with self._lock:
            for s in self._subs.values():
                try:
                    s.close()
                except Exception:
                    pass
            self._subs.clear()


def camera_views(follower: str) -> dict[str, dict | str]:
    """세그먼트 이름 → 그 팔에서 본 카메라 자세(`sight.ray` 가 읽는 모양) 또는 지금 못 믿는 까닭.

    시뮬은 simd 가 안다. 실물은 보정한 쪽이 버스에 알린다(`Bus.put_cam_views`). 못 물으면 비운다 — 화면은 그래도 나가야 한다.
    """
    if follower.startswith(SIM_PREFIX):
        from app.services import sim_robot_client as sim

        got = sim.call("camera_poses", default=None, timeout=2)
        return {f"{SIM_PREFIX}{n}": v for n, v in got.items()} if isinstance(got, dict) else {}
    from app.services.robot_manager import _bus

    try:
        return {n: _real_view(v) for n, v in _bus().cam_views(follower).items()}
    except Exception as exc:
        logger.warning("%s 의 카메라 자세를 못 물었다: %s", follower, exc)
        return {}


def _real_view(v: dict) -> dict | str:
    """버스의 모양(광학 좌표 · 화소 중심이 정수) → `sight` 의 모양(-z 를 본다 · 화소 중심이 +0.5)."""
    if v.get("why"):
        return str(v["why"])
    T, n = np.asarray(v["T_arm_cam"], float).reshape(4, 4), v["lens"]
    return {"pos": T[:3, 3].tolist(), "mat": (T[:3, :3] * (1, -1, -1)).ravel().tolist(),
            "lens": {**{k: float(n[k]) for k in ("width", "height", "fx", "fy")}, "cx": n["cx"] + 0.5, "cy": n["cy"] + 0.5},
            "depth": v.get("depth") or {"why": "이 카메라의 깊이를 바로잡아 주는 곳이 없습니다"}}


def camera_depth(follower: str, name: str, view: dict, after_ns: int):
    """그 카메라가 `after_ns` 뒤에 잰 깊이(`sight.Depth`) 또는 못 읽는 까닭. 높이는 `locate` 가 물을 때 읽지만, **깊이는 화면과 같이 든다** —
    뒤에 팔이 그 자리를 가렸을 수 있다. 실물은 바로잡는 값이 있는 것만 쓴다: 그대로는 검은 탁자를 12mm 낮게 읽는다(§7-6)."""
    try:
        return (_sim_depth(name) if follower.startswith(SIM_PREFIX) else _real_depth(name, view, after_ns))
    except Exception as exc:
        logger.warning("%s 의 깊이를 못 읽었다: %s", name, exc)
        return "깊이를 읽다가 실패했습니다"


def _sim_depth(name: str):
    import zlib

    from app.services import sim_robot_client as sim
    from app.services import sight

    got = sim.call("camera_depth", name.removeprefix(SIM_PREFIX), default=None, timeout=2)
    if not got:
        return "시뮬이 깊이를 주지 않습니다"
    w, h = got["width"], got["height"]
    z = np.frombuffer(zlib.decompress(base64.b64decode(got["z"])), np.uint16).reshape(h, w) * got["units_m"]
    T, f = np.eye(4), h / 2 / math.tan(math.radians(got["fovy"]) / 2)
    T[:3, :3], T[:3, 3] = np.reshape(got["mat"], (3, 3)) * (1, -1, -1), got["pos"]
    return sight.Depth(z, f, f, w / 2 - 0.5, h / 2 - 0.5, T)


def _real_depth(name: str, view: dict, after_ns: int):
    """STUDIO 가 내는 깊이 원본(`piper.depth.*`)을 버스가 준 값으로 바로잡는다. 깊이 카메라의 자세는 컬러의 자세에서 공장 값으로 되짚는다."""
    from piper_shm import SegmentError
    from piper_shm import depth as D

    from app.services import sight

    fix = view["depth"]
    if "inv_m" not in fix:
        return str(fix.get("why") or "이 카메라의 깊이를 바로잡아 주는 곳이 없습니다")
    for seg in D.list_segments():
        try:
            r = D.DepthReader(seg)
        except (SegmentError, OSError):
            continue
        try:
            m = r.meta
            if (m["color"] or {}).get("segment") != name:
                continue
            if any(m["coeffs"]):
                return "이 카메라의 깊이는 렌즈가 휘어 있어 못 씁니다"
            end = time.monotonic() + 1.0
            got = r.read()
            while (got is None or got[2] < after_ns) and time.monotonic() < end and not r.orphaned:
                got = r.read_new(0.1) or got
            if got is None or got[2] < after_ns:
                return "이 카메라의 깊이가 멎어 있습니다"
        finally:
            r.close()
        h, w = got[0].shape
        z = got[0] * float(m["units_m"])
        a, b, c = map(float, fix["inv_m"])
        k = a + b * ((np.arange(w) + 0.5) / w * 2 - 1)[None] + c * ((np.arange(h) + 0.5) / h * 2 - 1)[:, None]
        C = np.eye(4)
        C[:3, :3], C[:3, 3] = np.reshape(view["mat"], (3, 3)) * (1, -1, -1), view["pos"]
        return sight.Depth(z / (1 - z * k), m["fx"], m["fy"], m["cx"], m["cy"], C @ np.linalg.inv(np.asarray(m["color"]["T_depth_color"], float)))
    return "이 카메라의 깊이 스트림이 꺼져 있습니다 — 카메라 화면에서 깊이(Depth)를 연결하세요"


def camera_axes(names: list[str]) -> dict[str, dict[str, list[float]]]:
    """화면에서 팔의 앞(+x)과 왼쪽(+y)이 어느 쪽인가 — 화면 오른쪽·아래가 +인 단위 벡터.

    같은 "앞" 이 카메라마다 다른 쪽이다(정면 카메라에서는 아래다). 카메라 자세는 시뮬만 안다 — 화면의 세 점이 테이블
    어디인지 물어 거꾸로 푼다. 손목 카메라는 팔과 같이 돌아 늘 바뀌므로 안 준다.
    """
    from app.services import sim_robot_client as sim

    aspect, d, out = 4.0 / 3.0, 0.05, {}
    for n in names:
        if "wrist" in n:
            continue
        cam = n.replace("_", ":", 1)
        try:
            pts = [sim.call_strict("point_from_view", cam, u, v, aspect, 0.0) for u, v in ((.5, .5), (.5 + d, .5), (.5, .5 + d))]
            o, a, b = (np.asarray(p["point"][:2], float) for p in pts)
            inv = np.linalg.inv(np.column_stack([(a - o) / (d * aspect), (b - o) / d]))
        except Exception as exc:         # 테이블이 안 보이는 카메라 — 화살표를 안 그릴 뿐이다
            logger.debug("카메라 %s 의 방향을 모른다: %s", n, exc)
            continue
        out[n] = {k: [round(float(c), 3) for c in inv[:, i] / np.linalg.norm(inv[:, i])] for i, k in enumerate("xy")}
    return out


# ── 세션 — 팔로워 하나 ───────────────────────────────────────────────────────

class GoalSession:
    def __init__(self, follower: str, owner: str, real: bool = False) -> None:
        self.follower, self.owner, self.name = follower, owner, leader_name(follower)
        self.real = real or not follower.startswith(SIM_PREFIX)      # 실물 규칙인가. 실물 팔은 늘 그렇다
        self.waiting = self.real                                     # 사람의 허락을 기다리나 — 그동안 팔에 아무것도 안 나간다
        self._torque: contact_stop.TorqueFeed | None = None
        self.id = f"{datetime.now():%Y%m%d-%H%M%S}-{follower}"
        self.motion: GoalMotion | None = None
        self.cameras = _Cameras(follower)
        self.started = 0.0                 # 벽시계
        self.ended = ""
        self.calls: deque = deque(maxlen=30)
        self._t0 = self._t_end = self._last_call = 0.0   # monotonic
        self._queued: deque = deque()      # 안 기다리는 걸음 — (기록 줄, 이만큼 가면 끝, 시작 시각, 앞의 그리퍼)
        self._pushed = False
        self._planning = False             # 길을 푸는 중 — 락 밖에서 푼다(못 닿는 목표는 1초쯤 걸린다)
        self._rejects: Counter = Counter()
        self._ways: Counter = Counter()    # 길을 무엇이 냈나 — 길 모델이 없어도 팔은 가므로 세어 두지 않으면 모른다
        self._stops = self._empty = self._contacts = 0
        self._writer = self._reader = None
        self._lock = threading.RLock()     # 허락하다 실패하면 쥔 채로 닫는다
        self._stop = threading.Event()
        self._arrived = threading.Condition(self._lock)
        self._err = self._errs = 0         # 팔이 말하는 오류 비트 — 지금 것, 세션 동안의 것 모두

    @property
    def running(self) -> bool:
        return self._reader is not None

    @property
    def moves(self) -> int:
        return self.motion.total if self.motion is not None else 0

    # ── 열고 닫기 ──
    def start(self) -> None:
        from piper_robot import kinematics as K
        from piper_robot.safety import SafetyConfig
        from piper_shm import arm as shm_arm

        from app.services import end_effector
        from app.services.relay import RelayError, relays

        try:
            self._reader = shm_arm.StateReader(self.follower)
            rec = self._reader.read()
        except Exception as exc:
            self._close_io()
            raise GoalError(f"{self.follower} 의 상태를 읽을 수 없습니다 — 연결돼 있나요? ({exc})") from exc
        if rec is None or self._age(rec) > STATE_STALE_S:
            self._close_io()
            raise GoalError(f"{self.follower} 가 관절값을 발행하지 않습니다 — 연결돼 있나요?")
        v = rec["values"]
        q0 = K.norm_to_rad(np.array([[v[j] for j in K.ARM_JOINTS]], float))[0]
        model = end_effector.model_for(self.follower)
        self.motion = GoalMotion(model, q0, float(v.get("gripper", 0.0)),
                                 tool=tool_for(self.follower, model), boxes=boxes_for(self.follower, model), floor_cm=self._floor_cm(),
                                 stroke_mm=end_effector.grip_max_um(self.follower) / 1000.0,
                                 limits=REAL if self.real else Limits())
        self.started, self._t0 = time.time(), time.monotonic()
        self._last_call = self._t0
        if self.waiting:
            if contact_stop.read_torque(self.follower) is None:
                self._close_io()
                raise GoalError(f"{self.follower} 의 관절 토크를 읽을 수 없습니다 — 닿아도 못 서므로 열지 않습니다 (데몬이 낡았나요?)")
        else:
            self._engage()
        self._write({"kind": "start", "follower": self.follower, "owner": self.owner, "real": self.real,
                     "pose": self.motion.report()["pose"]})
        threading.Thread(target=self._loop, daemon=True, name=f"goal-leader-{self.follower}").start()
        logger.info("목표 리더 시작: %s (%s 가 열었다, 가상 리더 %s%s)", self.follower, self.owner, self.name,
                    ", 허락을 기다린다" if self.waiting else "")

    def _floor_cm(self) -> float | None:
        """시뮬 팔의 바닥은 simd 의 것이다(코드 기본값, 설정이 없다). robotd 의 값은 실물의 설치 높이다 — 그걸 시뮬에 쓰면
        simd 가 받아 줄 자리를 여기서 거절하거나, 더 나쁘게는 받아 놓고 simd 가 잘라 도착하지 못한다.

        실물은 설정이 더 낮아도 z=0 까지다. 모델에게 테이블이 z=0 이라고 말하는데, 벌린 손가락의 바깥 모서리는 집게 중심보다
        12mm 아래다 — 설정이 −4cm 면 z=0 으로 가라는 말이 테이블을 누르라는 말이 된다."""
        if self.follower.startswith(SIM_PREFIX):
            from piper_robot.safety import SafetyConfig

            floor = SafetyConfig().floor
            return floor.min_z * 100.0 if floor.enabled else None
        from app.services.robot_manager import get_safety

        got = get_safety()
        if not got or not got.get("enabled") or got.get("min_z_cm") is None:
            self._close_io()
            raise GoalError("바닥 한계가 꺼져 있거나 robotd 가 답하지 않습니다 — 로봇 화면의 안전 설정에서 켜세요")
        return max(0.0, float(got["min_z_cm"]))

    def _engage(self) -> None:
        """팔을 잡는다 — 가상 리더를 내고 릴레이를 잇는다. **여기서부터** 팔에 명령이 나간다."""
        from piper_shm import arm as shm_arm

        from app.services.relay import RelayError, relays

        self._writer = shm_arm.StateWriter(self.name)
        self._writer.publish(self.motion.goal())       # 릴레이가 시작 전에 한 번 읽어 본다
        try:
            relays.start(self.name, self.follower, "joint", "piper", "piper")
        except RelayError as exc:
            self._close_io()
            raise GoalError(str(exc)) from exc
        lim = self.motion.limits
        if lim.contact_rise_nm > 0:
            self._torque = contact_stop.TorqueFeed(
                self.follower, contact_stop.ContactWatch(lim.contact_rise_nm, lim.contact_hard_nm, lim.contact_samples))
            contact_stop.pick_up(self.follower, self._torque.watch, self.motion.actual_grip)
            self._torque.start()
            end = time.monotonic() + 1.0
            while self._torque.blind and time.monotonic() < end:     # 첫 값이 와야 움직일 수 있다
                time.sleep(0.02)
        self.cameras.refresh()

    def approve(self, note: str = "") -> None:
        """사람이 허락했다. 예산은 이때부터 센다. 비밀번호는 부르는 쪽(라우터)이 확인한다."""
        with self._lock:
            self._require_open()
            if not self.waiting:
                raise GoalError("허락을 기다리는 세션이 아닙니다")
            rec = self._reader.read()
            if rec is None or self._age(rec) > STATE_STALE_S:
                raise GoalError(f"{self.follower} 의 관절값이 오지 않습니다")
            self.motion.step(time.monotonic(), rec["values"])
            self.motion.follow()         # 출발은 팔의 **지금** 자세다 — 기다리는 사이 사람이 옮겼을 수 있다
            try:
                self._engage()
            except GoalError as exc:
                self._stop.set()
                self.ended, self._t_end = str(exc), time.monotonic()
                raise
            self.waiting = False
            self._t0 = self._last_call = time.monotonic()
            self._log("approve", {}, "ok", note)
        logger.info("목표 리더 허락됨: %s", self.follower)

    def stop(self, why: str) -> dict:
        """닫는다. 이미 닫혔으면 요약만."""
        from app.services.relay import relays

        with self._lock:
            if self._reader is None or self._stop.is_set():
                return self.summary()
            self._stop.set()
            self.ended, self._t_end = why, time.monotonic()
            if self.motion is not None and self.motion.moving:
                self.motion.stop_here("closed", why)
                self._finish_pushed()
            self._arrived.notify_all()
        mine = relays.by_leader(self.name)
        if mine is not None:
            relays.stop(mine.follower)
        out = self.summary()
        self._write({"kind": "stop", "reason": why, "summary": out})
        self._close_io()
        logger.info("목표 리더 끝: %s (%s)", self.follower, why)
        return out

    def _close_io(self) -> None:
        with self._lock:
            for obj in (self._reader, self._writer):     # 남기면 낡은 리더가 된다
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
            self._reader = self._writer = None
        if self._torque is not None:
            self._torque.stop()
            contact_stop.leave(self.follower, self._torque.watch, self.motion.actual_grip)
        self.cameras.close()

    @staticmethod
    def _age(rec: dict) -> float:
        return (time.time_ns() - rec.get("can_wall_ns", 0)) / 1e9

    # ── 30Hz ──
    def _loop(self) -> None:
        period, last_check, last_cams = 1.0 / HZ, 0.0, time.monotonic()
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                late = self._beat_late()
                with self._lock:
                    if self._stop.is_set() or self._reader is None:
                        return
                    rec = self._reader.read()
                    fresh = rec is not None and self._age(rec) <= STATE_STALE_S
                    if rec is not None:
                        self._err = int(rec.get("err_code") or 0)
                        self._errs |= self._err
                    if late > 0 and self.motion.moving:
                        self.motion.stop_here("heartbeat", "부르는 쪽의 heartbeat 가 끊겨 섰습니다")
                    self._feel()
                    goal = self.motion.step(t0, rec["values"] if fresh else None)
                    if self.waiting:                 # 아직 아무것도 안 내보낸다. 허락하는 순간의 자세에서 출발하게 따라간다
                        self.motion.follow()
                    else:
                        self._writer.publish(goal)
                    self._finish_pushed()
                    if not self.motion.moving:
                        self._arrived.notify_all()
                if t0 - last_check > 0.2:
                    last_check = t0
                    why = self._why_end(t0, late)
                    if why:
                        self._end(why)
                        return
                if t0 - last_cams > 1.0:
                    last_cams = t0
                    self.cameras.refresh()
            except Exception as exc:
                logger.warning("목표 리더 틱 실패 (%s): %s", self.follower, exc)
            time.sleep(max(0.0, period - (time.monotonic() - t0)))

    def _feel(self) -> None:
        """닿았으면 선다. 락을 쥐고 부른다. 토크가 안 오면 닿아도 모르는 것이라 움직이지 않는다."""
        if self._torque is None:
            return
        got, m = self._torque.take(), self.motion
        self._torque.watch.at = m.fk(m.actual_q) if m.moving and m.actual_q is not None else None
        if m.gripping:
            self._torque.watch.forget()
        if got is not None and not m.moving:
            return                       # 서 있는데 바뀐 것은 세울 것이 없다. 물러난 뒤 힘이 풀리는 것도 여기 온다
        if got is not None:
            c, trace = got
            self._contacts += 1
            self._write({"kind": "contact", "joint": c.joint, "nm": round(c.nm, 2), "by": c.kind, "moving": m.moving,
                         "pose": m.report()["pose"], "torque": trace})
            m.contact(c.text())
        elif self._torque.blind and m.moving:
            m.stop_here("tracking", "관절 토크가 오지 않습니다 — 닿아도 알 수 없어 섰습니다")

    def _end(self, why: str) -> None:
        """루프 자신이 닫는다. 풀을 거치지 않으므로 감시도 여기서 내린다."""
        self.stop(why)
        _sync_watch()

    def _beat_late(self) -> float:
        """연 쪽의 박동이 한도를 몇 초 넘겼나. 안 넘겼으면 음수."""
        from app.core.config import settings
        from app.services.estop_bridge import estop_bridge

        age = estop_bridge.beat_age(external=self.owner == "external", since=self._t0)
        return age - settings.estop_timeout_ms / 1000.0

    def _why_end(self, now: float, late: float) -> str:
        from app.services.estop_bridge import HELD, estop_bridge
        from app.services.relay import relays

        if not self.waiting and relays.by_leader(self.name) is None:
            return "릴레이가 끝났다 (E-stop · 다른 조작)"
        tripped = estop_bridge.tripped_since(self.started)
        if tripped:
            return tripped if tripped == HELD else f"E-stop ({tripped})"
        if late > BEAT_GRACE_S:
            return HELD if not self.waiting else "부르는 쪽의 heartbeat 가 끊겼다"
        if self.real and self._err & ERR_COMM:
            return "관절의 통신이 끊겼다 — 로봇 화면에서 관절 상태를 확인하세요"
        if self.motion.moving or self.motion.backing:     # 물러나는 중에 닫으면 누른 채 굳는다
            return ""
        if self._contacts >= MAX_CONTACTS:
            return TOUCHED
        if self._pushed and self.moves >= MAX_MOVES:     # 기다리는 호출은 화면을 준 뒤 스스로 닫는다
            return f"동작 예산 {MAX_MOVES}개를 다 썼다"
        if now - self._t0 > MAX_SECONDS:
            return f"시간 예산 {MAX_SECONDS / 60:.0f}분을 다 썼다"
        if now - self._last_call > IDLE_S:
            return f"{IDLE_S / 60:.0f}분 동안 부르지 않았다"
        return ""

    # ── 부르기 ──
    def move(self, specs: list[dict], look: bool = True, cameras: list[str] | None = None) -> dict:
        """검사 → 가기 → 선 뒤의 상태. **기다리는 호출**이다."""
        t0 = time.monotonic()
        with self._lock:
            self._require_open()
            self._last_call = t0
            m = self.motion
            if self.waiting:
                return self._answer(specs, "waiting", WAITING, 0, 1, t0)
            if m.moving or self._planning:
                return self._answer(specs, "busy", "앞의 동작이 아직 안 끝났습니다", 0, 1, t0)
            if len(specs) > MAX_MOVES - self.moves:
                return self._answer(specs, "budget", f"남은 동작이 {MAX_MOVES - self.moves}개입니다", 0, 1, t0)
            self._planning, halts = True, m.halts
        # ⚠ 락 밖이다 — 락을 쥐고 풀면 30Hz 발행이 멎어 릴레이가 이 리더를 낡았다고 본다
        legs, no = [], None
        try:
            legs = m.plan(specs)
        except Rejected as r:
            no = r
        finally:
            with self._lock:
                self._planning = False
        with self._lock:
            self._require_open()
            if no is not None:
                return self._answer(specs, no.code, no.reason, 0, no.at, t0, **no.more)
            if m.halts != halts:
                return self._answer(specs, "halted", HALTED, 0, 1, t0)
            was = m.gripper
            if self._torque is not None:
                self._torque.mark(self.motion.fk(self.motion.q if self.motion.actual_q is None else self.motion.actual_q))
            m.begin(legs)
            ways = self._count_ways(legs)
            while m.moving and not self._stop.is_set():
                self._arrived.wait(0.5)
            code, reason, at = m.outcome or ("closed", self.ended, 0)
            self._last_call = time.monotonic()
            closed = code == "ok" and m.gripper < was and m.gripper < 50.0
            felt = {"torque": dict(zip(("change_nm", "joint"), self._torque.watch.top))} if self._torque is not None else {}
            out = self._answer(specs, code, reason, m.done, at, t0, **ways, **felt)
            if closed and not out["gripper"]["holding"]:
                self._empty += 1
            spent = self.moves >= MAX_MOVES
        if look and self.running:
            out["images"] = self.cameras.shots(cameras, 768, time.time_ns())
        if spent:
            self._end(f"동작 예산 {MAX_MOVES}개를 다 썼다")
        return out

    def push(self, spec: dict) -> dict:
        """클릭 하나 = 한 걸음. **안 기다린다** — 가는 중이면 지금 목표 뒤에 잇고, 결과는 `status` 의 기록에 채워진다."""
        t0 = time.monotonic()
        with self._lock:
            self._require_open()
            self._last_call = t0
            m = self.motion
            try:
                if self.waiting:
                    raise Rejected("waiting", WAITING)
                if self._planning:
                    raise Rejected("busy", "앞의 걸음을 아직 풀고 있습니다")
                if len(m.legs) >= MAX_MOVES - self.moves:
                    raise Rejected("budget", f"남은 동작이 {MAX_MOVES - self.moves}개입니다")
                if spec.get("far"):
                    raise Rejected("bad_request", "클릭 한 번으로 멀리 갈 수 없습니다")
                m.check_room(spec)
            except Rejected as r:
                return self._answer([spec], r.code, r.reason, 0, 1, t0)
            self._planning, halts, q0 = True, m.halts, m.end_q()
        legs, no = [], None
        try:
            legs = m.plan([spec], q0)        # 락 밖 — `move` 와 같은 이유
        except Rejected as r:
            no = r
        finally:
            with self._lock:
                self._planning = False
        with self._lock:
            self._require_open()
            if no is not None:
                return self._answer([spec], no.code, no.reason, 0, 1, t0, **no.more)
            # 푸는 사이에 섰다(멈춤·못 따라옴) — 서기 전의 목표에 이은 길이라 버린다
            if m.halts != halts or not np.array_equal(m.end_q(), q0):
                return self._answer([spec], "halted", HALTED, 0, 1, t0)
            grips = [m.gripper, *(leg.gripper for leg in m.legs if leg.gripper is not None)]
            m.append(legs)
            self._pushed = True
            row = {"kind": "call", "t": time.time(), "call": "move", "args": {"path": [spec]}, "code": "going", "reason": "",
                   **self._count_ways(legs)}
            self.calls.append(row)
            self._queued.append((row, m.total + len(m.legs), t0, grips[-1]))
            return {"ok": True, "code": "going", "reason": "", **m.report(), **self._budget(),
                    "elapsed_s": round(time.monotonic() - t0, 1)}

    def _finish_pushed(self) -> None:
        """다 간 걸음의 기록을 채운다. 도중에 섰으면 뒤에 쌓인 것도 같이 끝난다. 락을 쥐고 부른다."""
        m, stopped = self.motion, False
        while self._queued:
            row, need, t0, grip_was = self._queued[0]
            if m.total >= need:
                code, reason = "ok", ""
            elif not m.moving and m.outcome is not None:
                code, reason = m.outcome[0], m.outcome[1]
            else:
                return
            self._queued.popleft()
            rep = m.report()
            grip = row["args"]["path"][0].get("gripper")
            if code == "ok" and grip is not None and grip < min(grip_was, 50.0) and not rep["gripper"]["holding"]:
                self._empty += 1
            if code in STOPPED and not stopped:      # 쌓인 것이 여럿이어도 멈춘 것은 한 번이다
                self._stops, stopped = self._stops + 1, True
            row.update(code=code, reason=reason, pose=rep["pose"], error_mm=rep["error_mm"], gripper=rep["gripper"],
                       elapsed_s=round(time.monotonic() - t0, 1))
            self._write(row)

    def halt(self) -> dict:
        """그 자리에 선다. 세션은 살아 있다 — E-stop 이 아니다. 누가 연 세션이든 듣는다."""
        with self._lock:
            self._require_open()
            self._last_call = time.monotonic()
            self.motion.halt(HALTED)
            self._finish_pushed()
            self._arrived.notify_all()
            self._log("halt", {}, "ok", "")
            return {"ok": True, **self.motion.report(), **self._budget()}

    def look(self, cameras: list[str] | None = None, long_side: int = 768) -> dict:
        with self._lock:
            self._require_open()
            self._last_call = time.monotonic()
            if self.waiting:                         # 화면도 허락한 뒤에 나간다 — 실물 화면은 밖으로 간다
                self._log("look", {}, "waiting", WAITING)
                return {"ok": False, "code": "waiting", "reason": WAITING, "images": []}
            while self.motion.moving and not self._stop.is_set():
                self._arrived.wait(0.5)
            self._require_open()
            q = self.motion.actual_q if self.motion.actual_q is not None else self.motion.q
            out = {"ok": True, **self.motion.report(), "joints_deg": [round(float(d), 1) for d in np.degrees(q)],
                   **self.motion.space(), **self._budget()}
            self._log("look", {"cameras": cameras} if cameras else {}, "ok", "")
        out["images"] = self.cameras.shots(cameras, long_side, time.time_ns())
        if not out["images"]:
            out["note"] = "보이는 카메라가 없습니다 — 사람이 카메라 화면에서 연결해야 합니다"
        return out

    def locate(self, cam: str, u: float, v: float, z: float | None = None, cam2: str | None = None,
               u2: float | None = None, v2: float | None = None) -> dict:
        """화면의 한 점 → 팔 기준 좌표(mm). **그 화면이 찍힐 때의 자세로** 잰다 — 뒤에 팔이 움직였어도 맞다. 팔은 안 움직인다.

        높이 `z` 를 안 주면 그때의 깊이로 읽고, 못 읽으면 거절한다 — 짐작한 높이로 답하면 10mm 틀릴 때 옆으로도 10mm 틀린다(§7-6)."""
        from app.services import sight

        args = {k: x for k, x in dict(cam=cam, u=u, v=v, z=None if cam2 else z, cam2=cam2, u2=u2, v2=v2).items() if x is not None}
        with self._lock:
            self._require_open()
            self._last_call = time.monotonic()
        code, reason, got = "ok", "", None
        try:
            if cam2 is None:
                ray = self._ray(cam, u, v)
                got = sight.plane(ray, self._height(cam, u, v) if z is None else z)
                if got is None:
                    raise Rejected("no_hit", "그 시선은 그 높이의 평면과 만나지 않습니다")
                if z is None:
                    got["source"] = "depth"
            else:
                if cam2 == cam:
                    raise Rejected("bad_request", "cam2 는 다른 카메라여야 합니다")
                if u2 is None or v2 is None:
                    raise Rejected("bad_request", "cam2 를 주면 u2·v2 도 줘야 합니다")
                got = sight.two_view(self._ray(cam, u, v), self._ray(cam2, u2, v2))
                if got is None:
                    raise Rejected("no_hit", "두 시선이 만나지 않습니다 — 같은 점인지 다시 보세요")
        except Rejected as r:
            code, reason = r.code, r.reason
        with self._lock:
            self._log("locate", args, code, reason, **({"found": got} if got else {}))
        return {"ok": code == "ok", "code": code, "reason": reason, **(got or {})}

    def _ray(self, cam: str, u: float, v: float):
        from app.services import sight

        if cam not in self.cameras.seen:
            seen = ", ".join(self.cameras.seen)
            raise Rejected("no_view", f"{cam} 의 화면을 아직 안 받았습니다" + (f" — 받은 것은 {seen} 입니다" if seen else " — 먼저 화면을 보세요"))
        w, h, view, _ = self.cameras.seen[cam]
        if isinstance(view, str):
            raise Rejected("no_view", f"{cam}: {view}")
        if not (0 <= u <= w and 0 <= v <= h):
            raise Rejected("bad_request", f"{cam} 화면은 {w}x{h} 입니다 — ({u:g}, {v:g}) 는 밖입니다")
        try:
            return sight.ray(view, u, v, w, h)
        except ValueError as e:
            raise Rejected("no_view", f"{cam}: {e}") from None

    def _height(self, cam: str, u: float, v: float) -> float:
        """그 화소에 보이는 겉면의 높이(mm). `_ray` 가 받아 준 화소만."""
        from app.services import sight

        w, h, view, depth = self.cameras.seen[cam]
        if isinstance(depth, str):
            raise Rejected("no_depth", f"{cam}: {depth}")
        z = sight.height(view, depth, u, v, w, h)
        if z is None:
            raise Rejected("no_depth", f"{cam}: ({u:g}, {v:g}) 자리의 깊이를 못 읽었습니다 — 높이 z 를 주거나 다른 카메라로 같은 점을 찍으세요")
        return z

    def _require_open(self) -> None:
        if self._reader is None or self._stop.is_set():
            raise GoalError(f"세션이 닫혔습니다 — {self.ended or '이유를 모릅니다'}")

    def _count_ways(self, legs: list[Leg]) -> dict:
        """걸음마다 길을 낸 것과, 길 모델을 못 쓴 첫 까닭."""
        self._ways.update(leg.via for leg in legs if leg.via)
        note = next((leg.note for leg in legs if leg.note), "")
        return {"via": [leg.via for leg in legs], **({"note": note} if note else {})}

    def _answer(self, specs, code: str, reason: str, done: int, at: int, t0: float, **more) -> dict:
        more = {k: v for k, v in more.items() if v}
        out = {"ok": code == "ok", "code": code, "reason": reason, **more, **self.motion.report(),
               "done": done, "at": at, **self._budget(), "elapsed_s": round(time.monotonic() - t0, 1)}
        if code in STOPPED:
            self._stops += 1
        elif code not in ("ok", "closed", "waiting"):
            self._rejects[code] += 1
        self._log("move", {"path": specs}, code, reason, done=done, at=at, pose=out["pose"],
                  error_mm=out["error_mm"], gripper=out["gripper"], elapsed_s=out["elapsed_s"], **more)
        return out

    def _budget(self) -> dict:
        return {"moves_left": max(0, MAX_MOVES - self.moves),
                "seconds_left": max(0, round(MAX_SECONDS - (time.monotonic() - self._t0)))}

    # ── 기록·상태 ──
    def _log(self, name: str, args: dict, code: str, reason: str, **more) -> None:
        row = {"kind": "call", "t": time.time(), "call": name, "args": args, "code": code, "reason": reason, **more}
        self.calls.append(row)
        self._write(row)

    def _write(self, row: dict) -> None:
        try:
            d = journal_dir()
            d.mkdir(parents=True, exist_ok=True)
            with open(d / f"{self.id}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time(), **row}, ensure_ascii=False) + "\n")
        except OSError as exc:
            logger.warning("동작 저널을 못 썼다 (%s): %s", self.id, exc)

    def summary(self) -> dict:
        secs = (self._t_end or time.monotonic()) - self._t0 if self._t0 else 0.0
        return {"moves": self.moves, "seconds": round(secs, 1),
                "rejected": dict(self._rejects), "paths": dict(self._ways), "empty_grasps": self._empty, "stops": self._stops,
                **({"contacts": self._contacts} if self.real else {})}

    def status(self) -> dict:
        m = self.motion
        state = "waiting" if self.waiting else "still"
        with self._lock:
            leg = m.legs[0].index if m is not None and m.legs else 0
            total = leg + len(m.legs) - 1 if leg else 0
            if leg:
                state = "moving"
            rep = m.report() if m is not None else {}
            mm, deg = m.ahead() if leg else (0.0, 0.0)
            calls = [dict(c) for c in self.calls]      # 가는 중인 줄은 나중에 채워진다 — 사본을 준다
        return {"id": self.id, "follower": self.follower, "owner": self.owner, "started": self.started,
                "running": self.running, "real": self.real, "ended": self.ended, "state": state, "leg": leg, "legs": total, **rep,
                "budget": {"moves": self.moves, "max_moves": MAX_MOVES,
                           "seconds": round(time.monotonic() - self._t0), "max_seconds": round(MAX_SECONDS)},
                "ahead": {"mm": round(mm, 1), "deg": round(deg, 1)},
                "limits": {"step_mm": m.limits.step_mm, "step_deg": m.limits.step_deg, "path": m.limits.path,
                           "far": m.limits.far} if m is not None else {},
                **(m.space() if m is not None else {}),
                "cameras": self.cameras.live(), "frame_age_s": self.cameras.ages(),
                **({"feel": {"nm": self._torque.now, "err": self._err} if self._torque is not None else None} if self.real else {}),
                "calls": calls, "summary": self.summary()}


def _sync_watch() -> None:
    from app.services.estop_bridge import estop_bridge

    estop_bridge.sync_activities()


class _Again:
    """이어서 허락 — 사람이 한 번 허락하며 켠 것. **세 번 닿아 저절로 닫힌 세션 다음에만** 잇는다. 사람이 세웠든 닫았든,
    E-stop 이든 팔의 오류든, 그 밖의 까닭으로 끝났으면 다시 묻는다."""

    def __init__(self, session: GoalSession) -> None:
        self.session, self.left = session, AGAIN_N
        self.until, self.since = time.monotonic() + AGAIN_S, time.time()

    def seconds(self) -> float:
        return max(0.0, self.until - time.monotonic())

    def good(self) -> bool:
        """아직 쓸 수 있나. 도는 세션이 있으면 그것이 어떻게 끝날지는 모른다."""
        from app.services.estop_bridge import estop_bridge

        s = self.session
        if self.left < 1 or not self.seconds() or s._errs or estop_bridge.tripped_since(self.since):
            return False
        return s.running or s.ended == TOUCHED and time.monotonic() - s._t_end <= AGAIN_GAP_S


class GoalLeaderPool:
    """팔로워마다 하나."""

    def __init__(self) -> None:
        self._sessions: dict[str, GoalSession] = {}
        self._again: dict[str, _Again] = {}
        self._lock = threading.Lock()

    def sessions(self) -> list[GoalSession]:
        return [s for s in list(self._sessions.values()) if s.running]

    @property
    def is_running(self) -> bool:
        return bool(self.sessions())

    def start(self, follower: str, owner: str, real_rules: bool = False) -> dict:
        """`real_rules` — 시뮬 팔을 실물 규칙으로 연다(대기·작은 걸음·접촉 정지)."""
        from app.services import auth

        real = not follower.startswith(SIM_PREFIX)
        if real and not gate()["real"]:
            raise GoalError("실물 팔은 닫혀 있습니다 — 게이트웨이의 PIPER_EXT_MOTION=on 으로 사람이 엽니다")
        if real:
            from app.services.robot_manager import robot_manager

            info = robot_manager.arms.get(follower)
            if info is not None and info.role == "leader":
                raise GoalError(f"{follower} 는 리더 팔입니다 — 팔로워만 조종합니다")
        if (real or real_rules) and not auth.enabled():
            raise GoalError("로그인이 꺼져 있어 허락을 받을 수 없습니다 — 설정 → 보안에서 비밀번호를 정하세요")
        with self._lock:
            other = next((s for s in self.sessions() if real and s.follower != follower and not s.follower.startswith(SIM_PREFIX)), None)
            if other is not None:
                raise GoalError(f"{other.follower} 를 조종하는 세션이 있습니다 — 실물은 한 번에 한 팔만입니다")
            live = next((s for s in self.sessions() if s.follower == follower), None)
            if live is not None:
                raise GoalError(f"이미 {follower} 를 조종하는 세션이 있습니다")
            s = GoalSession(follower, owner, real_rules)
            s.start()
            self._sessions[follower] = s
            again = self._again.get(follower)
            if again is not None and not (s.waiting and again.good() and again.session.owner == owner
                                          and not (s._reader.read() or {}).get("err_code")):
                self._again.pop(follower)
                again = None
            if again is not None:
                again.left, again.session = again.left - 1, s
        try:
            if again is not None:
                s.approve(f"이어서 허락 — {again.left}번 남음")
        except GoalError:
            self._again.pop(follower, None)
            raise
        finally:
            _sync_watch()
        return s.status()

    def get(self, follower: str | None, owner: str) -> GoalSession:
        """자기가 연 세션만. 닫힌 세션이면 **왜 닫혔는지**를 말한다 — 사람이 닫은 것을 다시 열지 않게."""
        mine = [s for s in list(self._sessions.values()) if s.owner == owner and follower in (None, "", s.follower)]
        live = [s for s in mine if s.running]
        if len(live) == 1:
            return live[0]
        if len(live) > 1:
            raise GoalError("팔이 여럿입니다 — 어느 팔인지(follower) 정하세요")
        if mine:
            last = max(mine, key=lambda s: s.started)
            raise GoalError(f"세션이 닫혔습니다 — {last.ended}")
        raise GoalError("열린 세션이 없습니다 — 먼저 시작하세요")

    def approve(self, follower: str, again: bool = False) -> dict:
        """`again` — 이어서 허락(`_Again`)도 켠다. 안 켜면 전에 켠 것도 끝난다."""
        s = next((s for s in self.sessions() if s.follower == follower), None)
        if s is None:
            raise GoalError("열린 세션이 없습니다")
        try:
            s.approve()
            self._again.pop(follower, None)
            if again:
                self._again[follower] = _Again(s)
        finally:
            _sync_watch()
        return s.status()

    def halt(self, follower: str | None = None) -> list[str]:
        """도는 세션을 그 자리에 세운다. 팔로워를 비우면 전부."""
        self._ask_again(follower)
        done = [s for s in self.sessions() if follower in (None, "", s.follower)]
        for s in done:
            s.halt()
        return [s.follower for s in done]

    def close(self, follower: str | None = None, *, owner: str | None = None, why: str = "닫았다") -> list[dict]:
        self._ask_again(follower, owner)
        done = []
        for s in self.sessions():
            if follower and s.follower != follower or owner and s.owner != owner:
                continue
            done.append({"follower": s.follower, "id": s.id, "summary": s.stop(why)})
        if done:
            _sync_watch()
        return done

    def _ask_again(self, follower: str | None = None, owner: str | None = None) -> None:
        """이어서 허락을 거둔다 — 다음 세션은 사람에게 다시 묻는다. 도는 세션이 없어도 듣는다."""
        for f, a in list(self._again.items()):
            if follower in (None, "", f) and owner in (None, a.session.owner):
                self._again.pop(f, None)

    def stop(self) -> None:
        """전부 — E-stop 경로(`exclusivity._stop_teleop`)."""
        self.close(why="E-stop")

    def status(self) -> dict:
        from piper_robot import goaltraj

        ended = [{"follower": s.follower, "id": s.id, "owner": s.owner, "ended": s.ended, "summary": s.summary()}
                 for s in list(self._sessions.values()) if not s.running]
        again = [{"follower": f, "left": a.left, "seconds": round(a.seconds())} for f, a in list(self._again.items()) if a.good()]
        return {"sessions": [s.status() for s in self.sessions()], "ended": ended, "gate": gate(), "again": again,
                "path_model": goaltraj.load("piper") is not None}     # 없어도 길은 나온다 — 화면이 말해야 안다


def gate() -> dict:
    """외부 조종의 문 — 읽기만 한다. 바꾸는 길은 게이트웨이의 환경변수뿐이다(§6)."""
    from app.core.config import settings

    raw = settings.ext_motion.strip().lower() or "off"
    return {"value": raw, "open": raw in ("sim", "on"), "real": raw == "on", "token": bool(settings.api_token),
            "cameras": sorted(shared_cameras())}


def shared_cameras() -> set[str]:
    """실물 조종에서 부르는 쪽에게 줄 카메라 — 그 화면은 밖으로 나간다."""
    from app.core.config import settings

    return {n.strip() for n in settings.ext_cameras.split(",") if n.strip()}


goal_leaders = GoalLeaderPool()
