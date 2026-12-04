"""리더 팔 → 팔로워 팔 릴레이 (feature/teleoperation.md §3-A).

팔로워마다 하나다(`relays`) — 양팔은 쌍 둘이 함께 돈다(feature/bimanual.md §8).

```
robotd ─shm state→ [리더]  ──읽기──  [RelaySession]  ──쓰기──  [팔로워] ←shm action─ robotd
                                                                    → filter_goal → JointCtrl
```

## 왜 소프트웨어가 옮기나

⚠ **펌웨어 연동이 아니다.** `can0`·`can1` 이 서로 다른 USB-CAN 어댑터에 물려 있어
(`3-11.2` / `3-11.1`) 물리 버스가 다르다 — 리더가 팔로워에게 직접 못 보낸다.

## 왜 RPC 가 아니라 shm 인가

릴레이는 초당 수십 번 읽는다. RPC 로 하면 그만큼 왕복이 생기는데, 리더의 관절값은
이미 robotd 가 shm 에 발행하고 있다. **읽는 쪽이 하나 더 붙을 뿐이다.**

마스터 팔이라 피드백(0x2Ax)을 안 보내지만, robotd 가
[`read_joints_normalized`](../../../robot/piper_robot/arm.py) 의 지령(0x15x) 폴백으로
발행하므로 shm 상태는 **사람이 끄는 대로** 따라온다.

## 두 가지 모드

| | 관절 복제 (`joint`) | 6D 자세 (`pose`) |
|---|---|---|
| 리더에서 읽는 것 | 관절값 | 관절값 → **FK** → 말단 6D |
| 가운데 | — | **6D 자세만 건너간다** |
| 팔로워 관절을 정하는 것 | 리더가 (그대로 복제) | **우리 IK** (`armmodel`) |
| 팔로워에 주는 것 | 관절 목표 (shm) | 관절 목표 (shm) |
| robotd 안전 필터 | ✅ 탄다 | ✅ **탄다** |
| 양쪽 팔이 달라도 되나 | ❌ | ✅ |

**6D 자세만 건너가는 것이 요점이다.** 관절 구성이 다른 팔(SO-101 등)을 팔로워로
붙이려면 관절값을 직접 대입할 수 없다 — 축 수도 길이도 다르다. 자세는 건너간다.

IK 를 **우리가** 푸는 이유가 하나 더 있다: 팔의 온보드 IK 를 쓰면 관절을 우리가
안 정하므로 `filter_goal` 이 걸 자리가 없었다(바닥·범위·변화율이 전부 빠졌다).
이제는 우리가 관절을 정하므로 예전 경로로 되돌아온다.

⚠ **리더는 자기 말단 자세를 안 알려준다.** 마스터로 설정된 팔은 피드백(0x2Ax)을
내지 않아 `GetArmEndPoseMsgs` 가 0,0,0 을 돌려준다(실측). 그래서 POSE 모드는
FK 로 구한다 — 팔로워에서 대조한 결과 위치 0.08mm·자세 0.002° 로 맞는다.

## 안전 코드가 여기 없는 이유 — `joint` 모드에 한해서다

관절 복제는 조그와 같다: 범위·변화율·데드맨은 CAN 을 쥔 robotd 것이고, 이 루프는
그 앞에 목표를 놓을 뿐이라 **robotd 변경 0줄**이다.

`pose` 모드도 이제 같다 — IK 로 관절을 정해서 같은 세그먼트에 쓰므로 robotd 의
필터를 그대로 탄다. 여기 남은 검사는 **IK 이전** 문제들이다: 리더가 특이점에
있는가, 해가 안 나오는가, 한 번에 너무 많이 움직였는가.
"""

from __future__ import annotations

import logging
import threading
import time

from app.services.teleop import (
    ArmBusyError, close_action_writer, enable_torque, open_action_writer,
    require_healthy_bus, teleop_session,
)

logger = logging.getLogger(__name__)

# 릴레이 주기. 사람 손의 속도에는 넉넉하고, 데드맨보다 훨씬 빠르다.
RELAY_HZ = 30.0
DEADMAN_MS = 500

# 리더 상태가 이보다 오래되면 **보내지 않는다.** 얼어붙은 자세를 계속 밀면
# 팔로워는 그게 사람의 의도인 줄 안다.
STALE_S = 0.5

# ── POSE 모드 전용 ──
#
# IK 한 번이 실측 2.8ms 라 관절 모드와 같은 30Hz 도 되지만, 여유를 둔다 —
# 리더가 빨리 움직일 때 IK 반복이 늘고, 그때 주기를 못 지키면 목표가 밀린다.
POSE_HZ = 20.0

# 한 주기에 허용할 **말단** 이동. 리더가 튀면(낡은 상태 복구 직후) IK 가 먼
# 목표를 풀고, 그 관절 목표는 robotd 의 변화율 상한에 잘려 팔이 엉뚱하게 기어간다.
# 여기서 먼저 막는 편이 정직하다.
POSE_MAX_STEP_MM = 30.0
POSE_MAX_STEP_DEG = 20.0

# ⚠ **관절 공간 걸음 상한 — 직교 상한과 다른 것을 잡는다.** 특이점 근처에서는
# 말단이 조금 움직여도 IK 해가 한 관절을 수십 도 튕긴다(실측: SO-101 pan 15°
# 가 PIPER 90°). 직교 상한(mm/deg)은 그걸 통과시키고, 그 목표가 robotd 변화율
# 상한에 잘려 팔이 한계로 기어들어가 폴트 래치가 걸린다("꼬여서 죽는다").
# 한 스텝에 이보다 많이 도는 해는 **보내지 않는다** — 5-DOF 리더 → 6-DOF
# 팔로워 자세 매핑이 도달 불가·가지 뒤집힘 영역을 지날 때의 안전장치다.
POSE_MAX_JOINT_STEP_DEG = 25.0


#: POSE 모드에는 명령 세그먼트가 없다. `_writer` 자리에 이걸 넣어 "열려 있음"만 표시한다.
_POSE_MODE = object()


def _transport_mismatch(model) -> str:
    """팔로워 모델이 지금 전송 계층에 실릴 수 있나. 못 실으면 이유를 돌려준다."""
    from piper_robot import kinematics as K

    if model.dof != len(K.ARM_JOINTS):
        return (f"{model.name} 은 {model.dof}축인데 팔로워 명령 경로는 "
                f"{len(K.ARM_JOINTS)}축(PIPER)입니다. 기구학 모델은 준비돼 있지만 "
                f"그 팔의 전송 계층이 아직 없습니다 — 지금은 관절 수가 같은 "
                f"모델만 쓸 수 있습니다.")
    return ""


def _norm_from_rad(q_rad) -> dict:
    """라디안 관절각 → 정규화 dict. `kinematics.norm_to_rad` 의 역이다.

    변환은 저장소 정본(`piper_robot.joints`)을 쓴다 — 여기서 식을 다시 적으면
    캘리브레이션이 두 벌이 된다.
    """
    import numpy as np

    from piper_robot import kinematics as K
    from piper_robot.joints import JOINT_CALIBRATION, normalize_joint

    out = {}
    for i, name in enumerate(K.ARM_JOINTS):
        raw = float(np.degrees(q_rad[i]) * K.MILLIDEG_PER_DEG)
        out[name] = float(normalize_joint(name, raw))
        _ = JOINT_CALIBRATION
    return out


def below_floor(model, goal_q, now_q, floor_cm: float | None) -> float | None:
    """IK 해가 바닥 한계 아래로 **더 내려가면** 그 최저점(cm), 보내도 되면 None.
    릴레이 POSE · 웹 리더 EE · 자세 조종이 같이 쓴다.

    ⚠ 한계 아래라고 다 막으면 **빠져나올 길이 없다** — 이미 아래에 있는 팔(바닥 설정을
    나중에 켰다, 손으로 놓았다)은 올라오는 해도 아직 한계 아래라 첫걸음부터 막힌다.
    robotd `floor_guard` 의 `allow_escape` 와 같은 규칙이다.

    `now_q` 는 실측이 아니라 **직전에 낸 목표**다. 실측으로 재면 지령보다 처져 있는 팔에서
    기준이 매 틱 같이 내려간다. 모르면(None) 한계만 본다.

    여유(ε)를 두지 않는다 — 매 틱 직전 자세와 견주므로 여유는 틱마다 쌓여 바닥이 샌다.
    """
    if floor_cm is None:
        return None
    low = float(model.lowest_z(goal_q)) * 100.0
    if low >= floor_cm:
        return None
    if now_q is not None and low >= float(model.lowest_z(now_q)) * 100.0:
        return None
    return low


class RelayError(RuntimeError):
    """시작을 막는 이유. 호출부가 그대로 사용자에게 보여준다."""


class RelaySession:
    def __init__(self) -> None:
        self._writer = None
        self._reader = None
        self._leader: str | None = None
        self._follower: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._sent = 0
        self._stale_since = 0.0
        self._mode = "joint"
        #: 직전 IK 해. 다음 번 시드가 되어 **같은 가지에 머무르게** 한다.
        self._seed = None
        #: 직전 목표(4x4). 걸음 상한을 재는 기준이다.
        self._last_target = None
        self._ik_iters = 0
        self._leader_model = None
        self._follower_model = None
        #: 바닥 검사용 모델 — 외부 그리퍼가 달렸으면 그 끝까지 본다(feature/pika.md §6).
        #: ⚠ IK 에는 안 쓴다: 리더의 **손목** 자세를 옮기는 모드라, 집게 중심으로 풀면 그만큼 밀린다
        self._floor_model = None
        #: POSE 모드에서 왜 안 보내고 있나. 화면이 그대로 보여준다.
        self._blocked = ""
        # ── 크로스 모델 (SO-101 리더 등) — 정합(클러치) 상태 ──
        # 두 팔은 영점 규약도 시작 자세도 다르다. 절대 매핑 대신 [정합] 순간의
        # 양쪽을 앵커로 잡고 변화량만 얹는다 (feature/so101d.md §5-공통):
        # 물리는 순간 점프가 구조적으로 0 이고, 재정합으로 작업 공간을 이어 쓴다.
        self._leader_arm = "piper"
        #: 리더를 180° 돌려 놓고 쓰는가 — 관절 매칭 부호 표가 갈린다
        #: (feature/so101-flipped.md). 시작할 때 못 박고 도는 동안 안 바꾼다.
        self._flipped = False
        self._cross = False
        self._engaged = False
        self._spans: dict[str, float] | None = None
        self._l_anchor: dict[str, float] | None = None
        self._f_anchor_rad = None
        self._l_T0 = None
        self._f_T0 = None

    @property
    def is_running(self) -> bool:
        """짝(리더 → 팔로워)이 잡혀 있는가. 해제 중에도 True — 세션은 남는다."""
        return self._leader is not None

    @property
    def leader(self) -> str | None:
        return self._leader

    @property
    def follower(self) -> str | None:
        return self._follower

    @property
    def holding(self) -> bool:
        """팔로워의 **명령 경로를 쥐고 있는가.** 이게 True 인 동안만 수집·추론·재시작이
        막힌다. 해제하면 False 다 — 팔로워는 데드맨이 세우고, 짝은 기억한다."""
        return self._writer is not None

    def start(self, leader: str, follower: str, mode: str = "joint",
              leader_arm: str = "piper", follower_arm: str = "piper",
              leader_flipped: bool = False) -> None:
        from piper_shm import arm as shm_arm

        with self._lock:
            if self.is_running:
                raise RelayError(f"이미 {self._leader} → {self._follower} 릴레이 중입니다")
            if leader == follower:
                raise RelayError("리더와 팔로워가 같은 팔입니다")
            if mode not in ("joint", "pose"):
                raise RelayError(f"모르는 모드입니다: {mode}")
            # ⚠ **크로스 모델 POSE 는 막는다.** 5-DOF 리더 → 6-DOF 팔로워 자세
            #   매핑은 pan·roll 에서 도달 불가이거나 관절을 수십 도 튕겨 팔이
            #   꼬인다(feature/so101d.md §5b-실측). 관절 매칭이 작동하는 경로다.
            #   PIPER끼리의 POSE 는 별개라 그대로 둔다.
            if mode == "pose" and leader_arm != follower_arm:
                raise RelayError(
                    "말단(POSE) 모드는 다른 기종 리더에서 아직 쓸 수 없습니다 "
                    "— 관절 매칭 모드를 쓰세요 (feature/so101d.md §5b).")

            try:
                reader = shm_arm.StateReader(leader)
            except Exception as exc:
                raise RelayError(
                    f"{leader} 의 상태를 읽을 수 없습니다 — 연결돼 있나요? ({exc})") from exc
            # 시작 전에 **한 번 읽어 본다.** 리더가 발행하지 않는 상태로 열면
            # 릴레이는 조용히 아무것도 안 하고, 사용자는 팔이 고장난 줄 안다.
            if reader.read() is None:
                reader.close()
                raise RelayError(f"{leader} 가 아직 관절값을 발행하지 않습니다")

            ok, why = teleop_session.start(follower, "leader")
            if not ok:
                reader.close()
                raise RelayError(why)

            # ⚠ **teleop_session 을 연 뒤로는 무슨 예외가 나든 전부 되감는다.**
            #   예전에는 단계마다 정리를 따로 붙였는데, `require_healthy_bus`·
            #   `enable_torque` 에는 아예 없어서 거기서 터지면 세션이 열린 채
            #   남았다 — 실기에서 "토크는 들어갔는데 조작 안 되고, 재시도하니
            #   수동 조작 실행 중"이 그것이다. 정리를 한 곳으로 모은다.
            try:
                # 두 모드 다 **관절 목표**로 끝나므로 같은 세그먼트를 쓴다.
                self._writer = open_action_writer(follower, DEADMAN_MS)
                # 버스가 죽어 있으면 여기서 말한다 — 안 그러면 슬라이더는
                # 움직이는데 팔만 안 움직여 소프트웨어를 의심하게 된다
                require_healthy_bus(follower)
                # 토크부터 켠다 — 안 켜면 명령이 나가도 팔이 힘을 안 쓴다
                enable_torque(follower)
                self._reader, self._leader, self._follower = reader, leader, follower
                self._mode = mode
                self._leader_arm = leader_arm
                # ⚠ **여기서 못 박는다.** 도는 중에 부호가 바뀌면 같은 리더 각도가
                #   다른 방향의 목표가 되어 팔로워가 그 자리에서 튄다 — 앵커는
                #   오프셋만 흡수하지 방향은 못 흡수한다. 바꾸려면 끊고 재정합한다.
                self._flipped = bool(leader_flipped)
                self._cross = leader_arm != follower_arm
                self._engaged = not self._cross     # 같은 모델은 절대 복제 그대로
                self._seed = self._last_target = None
                self._ik_iters = 0
                self._blocked = ""
                if self._cross:
                    # 크로스는 리더 각도가 필요하다 — 캘리브레이션 폭이 그 재료.
                    # 관절 모드도 마찬가지: 폭을 모르면 변화량의 배율이 틀린다.
                    from piper_so101 import relay_map
                    self._spans = relay_map.load_spans(leader)
                if mode == "pose" or self._cross:
                    from piper_robot.armmodel import ArmModel
                    self._leader_model = ArmModel.load(leader_arm)
                    self._follower_model = ArmModel.load(follower_arm)
                    self._floor_model = self._follower_model
                    if follower_arm == "piper":
                        from app.services import end_effector
                        self._floor_model = end_effector.model_for(follower)
                    # ⚠ 쓰기 경로는 아직 **PIPER 전용**이다 — 명령 세그먼트가
                    #   PIPER 6축+그리퍼다. 관절 수가 같은 팔로워만 실린다.
                    why = _transport_mismatch(self._follower_model)
                    if why:
                        raise RelayError(why)
                self._sent, self._stale_since = 0, 0.0
                if self._cross:
                    # 첫 정합 — 시작이 곧 클러치. 실패하면 시작 자체를 접는다.
                    self._engage_locked()
                self._spawn_loop_locked()
            except RelayError:
                self._unwind_start(reader, follower)
                raise
            except ArmBusyError as exc:
                self._unwind_start(reader, follower)
                raise RelayError(str(exc)) from exc
            except Exception as exc:
                self._unwind_start(reader, follower)
                raise RelayError(f"릴레이를 시작하지 못했습니다: {exc}") from exc
            logger.info("릴레이 시작: %s → %s (%s 모드, leader_arm=%s)",
                        leader, follower, mode, leader_arm)

    def _unwind_start(self, reader, follower: str) -> None:
        """실패한 start 를 **완전히** 되감는다 — 명령 세그먼트·리더·teleop
        세션 전부. 하나라도 남으면 다음 시작이 "수동 조작 실행 중"으로 막힌다.

        팔로워는 인자로 받는다 — `self._follower` 는 성공해야 채워지므로 여기서는
        비어 있을 수 있고, 그걸 쓰면 세그먼트도 잠금도 엉뚱하게(또는 전부) 놓는다."""
        w = self._writer
        self._writer = self._reader = None
        self._leader = self._follower = None
        if w is not None:
            try:
                close_action_writer(w, follower)
            except Exception:
                pass
        try:
            reader.close()
        except Exception:
            pass
        teleop_session.release(follower, "leader")

    def _spawn_loop_locked(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True,
            name=f"relay-{self._leader}-{self._follower}")
        self._thread.start()

    def _release_follower_locked(self) -> None:
        """팔로워의 명령 경로를 **놓는다** — 세그먼트를 지우고 teleop 잠금을 푼다.
        루프는 writer 가 없으면 스스로 끝난다. 짝·리더·앵커는 그대로다."""
        self._stop.set()
        writer, follower = self._writer, self._follower
        self._writer = None
        if writer is not None:
            close_action_writer(writer, follower)
        teleop_session.release(follower, "leader")

    # ── 정합 (클러치) — 크로스 모델 전용 ──

    def engage(self) -> None:
        """[정합] — 지금의 리더·팔로워를 앵커로 잡고 전송을 켠다. 재정합 포함.

        해제로 놓았던 명령 경로를 **여기서 다시 쥔다.** 그 사이 수집·추론이 팔을
        잡았으면 teleop 세션이 거절한다 — 그 사유가 그대로 사용자에게 간다.
        """
        with self._lock:
            if not self.is_running:
                raise RelayError("릴레이가 돌고 있지 않습니다")
            if not self._cross:
                raise RelayError("같은 모델 릴레이에는 정합이 없습니다 — 절대 복제입니다")
            if self._writer is None:
                ok, why = teleop_session.start(self._follower, "leader")
                if not ok:
                    raise RelayError(why)
                try:
                    self._writer = open_action_writer(self._follower, DEADMAN_MS)
                    require_healthy_bus(self._follower)
                    enable_torque(self._follower)
                    self._engage_locked()
                    self._spawn_loop_locked()
                except Exception as exc:
                    # 짝은 남긴다 — 사람이 사유를 보고 다시 [정합]할 수 있게
                    self._release_follower_locked()
                    self._engaged = False
                    if isinstance(exc, RelayError):
                        raise
                    raise RelayError(str(exc)) from exc
                return
            self._engage_locked()

    def disengage(self) -> None:
        """[해제] — 전송을 멈추고 **팔로워를 놓는다.** 짝·앵커·리더는 남아 [정합]이
        이어 쓴다 — 마우스를 들어 옮기는 것과 같다.

        ⚠ 예전에는 세션을 쥔 채 전송만 멈췄다. 그러면 팔로워 명령 경로와 teleop
        잠금이 그대로라 해제 뒤 한 시간이 지나도 수집·추론·게이트웨이 재시작이
        "수동 조작 중"으로 막혔다 (2026-09-09 실측: 17:14 해제 → 18:20 까지).
        팔로워는 어차피 데드맨이 세우니 쥐고 있을 이유가 없다.
        """
        with self._lock:
            self._engaged = False
            self._release_follower_locked()
            self._blocked = "해제됨 — 팔로워를 놓았습니다. 리더를 옮긴 뒤 [정합]을 누르세요"

    def _engage_locked(self) -> None:
        from piper_so101 import relay_map

        rec = self._reader.read() if self._reader else None
        if rec is None:
            raise RelayError("리더 상태를 읽지 못했습니다")
        age = (time.time_ns() - rec.get("can_wall_ns", 0)) / 1e9
        if age > STALE_S:
            raise RelayError(f"리더 상태가 {age:.1f}초 낡았습니다 — 발행 중인가요?")
        q_f = self._follower_seed()
        if q_f is None:
            raise RelayError("팔로워 상태를 읽지 못했습니다 — 연결돼 있나요?")
        lead = relay_map.leader_rad(rec["values"], self._spans)
        self._l_anchor = lead
        self._f_anchor_rad = q_f
        if self._mode == "pose":
            import numpy as np
            lm, fm = self._leader_model, self._follower_model
            q_l = np.array([lead[n] for n, _, _ in relay_map.PAIRS])
            self._l_T0 = lm.fk(q_l)
            self._f_T0 = fm.fk(q_f)
        # 앵커가 바뀌었으니 걸음 상한·시드 기준도 다시 잡는다
        self._seed = self._last_target = None
        self._engaged = True
        self._blocked = ""
        logger.info("정합: %s → %s (%s)", self._leader, self._follower, self._mode)

    def _send_joint_mapped(self, values: dict) -> None:
        """관절 매칭 (§5a): 팔로워 = 앵커 + 부호×(리더 변화량). joint4 는 앵커
        유지 — 조그로 미리 세팅한 전완 롤이 그대로 간다. 그리퍼는 절대 통과."""
        from piper_so101 import relay_map

        if not self._engaged:
            return
        lead = relay_map.leader_rad(values, self._spans)
        goal_rad = relay_map.map_joint_goal(lead, self._l_anchor,
                                            self._f_anchor_rad,
                                            relay_map.pairs_for(self._flipped))
        goal = _norm_from_rad(goal_rad)
        if "gripper" in values:
            goal["gripper"] = float(values["gripper"])
        try:
            self._writer.publish(goal)
            self._sent += 1
            self._blocked = ""
        except Exception as exc:
            logger.warning("릴레이 발행 실패: %s", exc)

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            writer, reader = self._writer, self._reader
            leader, follower = self._leader, self._follower
            self._writer = self._reader = None
            self._leader = self._follower = None
            self._engaged = False
        close_action_writer(writer, follower)
        if reader is not None:
            try:
                reader.close()
            except Exception:
                pass
        if leader:
            logger.info("릴레이 정지: %s → %s (%d회 전송)", leader, follower, self._sent)
        teleop_session.release(follower, "leader")

    async def kill(self) -> None:
        self.stop()

    def _loop(self) -> None:
        period = 1.0 / (RELAY_HZ if self._mode == "joint" else POSE_HZ)
        while not self._stop.wait(period):
            reader, writer = self._reader, self._writer
            if reader is None or writer is None:
                return
            try:
                rec = reader.read()
            except Exception as exc:
                logger.warning("리더 상태 읽기 실패: %s", exc)
                continue
            if rec is None:
                continue

            age = (time.time_ns() - rec.get("can_wall_ns", 0)) / 1e9
            if age > STALE_S:
                # ⚠ **보내지 않는다.** 얼어붙은 자세를 계속 밀면 팔로워는 그게
                #   사람의 의도인 줄 알고 거기 서 있는다. 안 보내면 robotd 의
                #   데드맨이 팔을 그 자리에 세운다 — 그쪽이 정직하다.
                if not self._stale_since:
                    self._stale_since = time.time()
                    # "중단"이 아니다 — 세션은 그대로고 전송만 쉰다. 저널에서
                    # 끝난 것으로 읽혀 한참 헤맸다.
                    logger.warning("리더 %s 상태가 %.1f초 낡음 — 전송 보류 (세션 유지)",
                                   self._leader, age)
                continue
            if self._stale_since:
                logger.info("리더 %s 상태 복구 — 릴레이 재개", self._leader)
                self._stale_since = 0.0

            if self._mode == "joint":
                if self._cross:
                    self._send_joint_mapped(rec["values"])
                    continue
                try:
                    writer.publish(rec["values"])
                    self._sent += 1
                except Exception as exc:
                    logger.warning("릴레이 발행 실패: %s", exc)
            else:
                self._send_pose(rec["values"])

    # ── POSE 모드 ───────────────────────────────────────────────────────────

    def _send_pose(self, values: dict) -> None:
        """리더 관절 → FK → 말단 6D → **우리 IK** → 팔로워 관절 → shm.

        가운데 6D 자세만 건너가므로 양쪽 팔이 달라도 된다. 관절 목표로 끝나므로
        robotd 의 `filter_goal`(바닥·범위·변화율·데드맨)을 그대로 탄다.
        """
        import numpy as np
        from piper_robot import kinematics as K

        from app.services.robot_manager import _call

        lm, fm = self._leader_model, self._follower_model
        if self._cross and not self._engaged:
            return
        try:
            if self._leader_arm == "piper":
                q_lead = K.norm_to_rad(
                    np.array([[values[j] for j in K.ARM_JOINTS]], float))[0]
            else:
                # SO-101: 정규화 → 라디안은 캘리브레이션 폭이 정한다. 중앙(2047)
                # =0 이고 URDF 한계 중점도 ≈0° (실측) — FK 입력으로 성립한다.
                from piper_so101 import relay_map
                lead = relay_map.leader_rad(values, self._spans)
                q_lead = np.array([lead[n] for n, _, _ in relay_map.PAIRS])
        except (KeyError, ValueError) as exc:
            self._block(f"리더 관절값을 읽지 못했습니다: {exc}")
            return

        # 1. 리더가 특이점에 있으면 **6D 자세 자체가 못 미덥다** — joint4·joint6 이
        #    같은 축이라 자세가 관절을 결정하지 못한다. IK 이전 문제라 여기서 본다.
        if lm.near_gimbal_lock(q_lead):
            self._block("리더가 짐벌락 근처입니다 (RPY pitch ≈ ±90°) — 손목을 조금 돌리세요")
            return

        target = lm.fk(q_lead)
        if self._cross:
            # 정합 상대 자세 (§5b): 목표 = T_f0 · (T_l0⁻¹ · T_l). 리더 변화량을
            # 팔로워 정합 자세에 얹는다 — 정합 순간 첫 목표 = 팔로워 현재 자세라
            # 기존 절대 POSE 의 "첫 프레임 점프" 문제가 여기엔 없다.
            from piper_so101 import relay_map
            target = relay_map.relative_target(target, self._l_T0, self._f_T0)

        # 2. 한 걸음 상한 — 리더가 튀면 IK 가 먼 목표를 풀고, 그 관절 목표는
        #    robotd 변화율 상한에 잘려 팔이 엉뚱하게 기어간다. 먼저 막는다.
        if self._last_target is not None:
            d = target[:3, 3] - self._last_target[:3, 3]
            step_mm = float(np.linalg.norm(d)) * 1000.0
            rot = target[:3, :3] @ self._last_target[:3, :3].T
            import math
            step_deg = math.degrees(
                math.acos(max(-1.0, min(1.0, (np.trace(rot) - 1.0) / 2.0))))
            if step_mm > POSE_MAX_STEP_MM or step_deg > POSE_MAX_STEP_DEG:
                self._block(f"리더가 한 번에 너무 많이 움직였습니다 "
                            f"({step_mm:.0f}mm / {step_deg:.0f}°) — 천천히 움직이세요")
                self._last_target = None
                self._seed = None
                return

        # 3. IK. **직전 해에서 출발한다** — 그게 같은 가지를 유지해 손목이 홱
        #    뒤집히지 않게 한다(실측: 특이점을 지나도 한 스텝 최대 1.15°).
        #
        #    첫 프레임에는 직전 해가 없다. 그때는 **팔로워가 지금 있는 자세**에서
        #    출발한다 — 거기서 이어가는 것이 자연스럽고, 한계 가운데(`home()`)에서
        #    출발하면 먼 곳에서 시작해 엉뚱한 가지로 수렴한다.
        seed = self._seed
        if seed is None:
            seed = self._follower_seed()
        if seed is None:
            seed = fm.home()
        sol = fm.ik(target, seed)
        if not sol.ok:
            # ⚠ **리더가 그 자세에 서 있다는 것은 도달 가능하다는 증거이지,
            #   팔로워가 갈 수 있다는 뜻이 아니다.** 팔이 다르면 작업공간도 다르고,
            #   같은 팔이어도 관절 한계 경계에서는 해가 없다.
            self._block(f"{fm.name} 로는 그 자세에 못 갑니다 — {sol.reason}")
            return

        # 3b. **관절 공간 걸음 상한.** IK 는 성공했지만 해가 직전에서 크게
        #     뛰었으면(특이점·가지 뒤집힘) 보내지 않는다 — robotd 변화율 상한에
        #     잘려 팔이 한계로 기어들어가 폴트가 걸리는 것을 여기서 막는다.
        ref = self._seed if self._seed is not None else self._follower_seed()
        if ref is not None:
            jump = float(np.degrees(np.abs(sol.q - ref)).max())
            if jump > POSE_MAX_JOINT_STEP_DEG:
                self._block(f"팔로워 관절이 한 번에 {jump:.0f}° 튑니다 "
                            f"(특이점·가지 뒤집힘 근처) — 리더를 그 자세에서 "
                            "조금 물러나거나 관절 매칭 모드를 쓰세요")
                # 시드는 유지한다 — 다음 프레임이 같은 기준에서 다시 잰다
                return

        # 4. 바닥. 이제는 **근사가 아니다** — 팔로워 관절을 우리가 알기 때문이다.
        #    (온보드 IK 를 쓰던 때는 몰라서 리더 자세로 대신 봤다.)
        floor = _call("get_safety") or {}
        if floor.get("enabled") and floor.get("min_z_cm") is not None:
            low_cm = below_floor(self._floor_model or fm, sol.q, ref, float(floor["min_z_cm"]))
            if low_cm is not None:
                self._block(f"팔로워가 바닥 한계 아래로 갑니다 "
                            f"({low_cm:.1f}cm < {floor['min_z_cm']}cm)")
                return

        goal = _norm_from_rad(sol.q)
        # 그리퍼는 IK 를 안 탄다 — 자세와 무관하게 리더 것을 그대로 준다
        if "gripper" in values:
            goal["gripper"] = float(values["gripper"])
        try:
            self._writer.publish(goal)
        except Exception as exc:
            self._block(f"목표 발행 실패: {exc}")
            return
        self._seed = sol.q
        self._last_target = target
        self._blocked = ""
        self._sent += 1
        self._ik_iters = sol.iters

    def _follower_seed(self):
        """팔로워의 지금 관절각 (라디안). 첫 IK 의 출발점이다."""
        import numpy as np
        from piper_shm import arm as shm_arm

        from piper_robot import kinematics as K

        try:
            reader = shm_arm.StateReader(self._follower)
            try:
                rec = reader.read()
            finally:
                reader.close()
            if rec is None:
                return None
            v = rec["values"]
            q = K.norm_to_rad(np.array([[v[j] for j in K.ARM_JOINTS]], float))[0]
            # 모델과 축 수가 다르면 시드로 못 쓴다 — `home()` 으로 떨어진다
            return q if len(q) == self._follower_model.dof else None
        except Exception as exc:
            logger.debug("팔로워 시드 읽기 실패: %s", exc)
            return None

    def _block(self, why: str) -> None:
        """보내지 않고 이유를 남긴다. **바뀔 때만** 로그에 쓴다 — 15Hz 로 뱉으면 묻힌다."""
        if why != self._blocked:
            logger.warning("POSE 릴레이 중단 (%s): %s", self._follower, why)
        self._blocked = why

    def status(self) -> dict:
        return {"running": self.is_running, "holding": self.holding,
                "leader": self._leader,
                "follower": self._follower, "sent": self._sent,
                "stale": bool(self._stale_since),
                "mode": self._mode, "blocked": self._blocked,
                "cross": self._cross, "engaged": self._engaged,
                "flipped": self._flipped,
                "ik_iters": self._ik_iters,
                "leader_arm": getattr(self._leader_model, "name", None) or self._leader_arm,
                "follower_arm": getattr(self._follower_model, "name", None)}



class RelayPool:
    """팔로워마다 릴레이 하나 (feature/bimanual.md §8). 양팔이면 쌍이 둘이다.

    쌍 하나의 일은 `RelaySession` 이 그대로 한다 — 여기는 **누가 누구를 끄나**만 지킨다:
    한 팔로워를 리더 둘이, 리더 하나로 팔로워 둘을 끌지 않는다. 같은 팔을 두 조작이
    미는 것은 `teleop_session` 이 팔마다 막는다.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, RelaySession] = {}
        # 시작은 한 번에 하나 — 검사와 등록 사이에 다른 시작이 끼면 같은 리더로 둘을 연다.
        # 상태 조회는 이 잠금을 안 탄다: 시작이 토크 켜기로 오래 걸려도 화면 폴링은 돈다.
        self._start_lock = threading.Lock()

    def sessions(self) -> list[RelaySession]:
        return [s for s in list(self._sessions.values()) if s.is_running]

    def get(self, follower: str) -> RelaySession | None:
        s = self._sessions.get(follower)
        return s if s is not None and s.is_running else None

    def by_leader(self, leader: str) -> RelaySession | None:
        return next((s for s in self.sessions() if s.leader == leader), None)

    @property
    def is_running(self) -> bool:
        return bool(self.sessions())

    @property
    def holding(self) -> bool:
        return any(s.holding for s in self.sessions())

    def start(self, leader: str, follower: str, mode: str = "joint",
              leader_arm: str = "piper", follower_arm: str = "piper",
              leader_flipped: bool = False) -> None:
        with self._start_lock:
            cur = self.get(follower)
            if cur is not None:
                raise RelayError(f"이미 {cur.leader} → {follower} 릴레이 중입니다")
            other = self.by_leader(leader)
            if other is not None:
                raise RelayError(f"{leader} 는 이미 {other.follower} 를 끌고 있습니다 "
                                 "— 리더 하나로 팔로워 둘을 끌지 않습니다")
            s = RelaySession()
            s.start(leader, follower, mode, leader_arm, follower_arm, leader_flipped)
            self._sessions[follower] = s

    def start_pairs(self, pairs: list[tuple[str, str]], mode: str = "joint") -> None:
        """여러 쌍을 **함께** 연다 — 하나라도 실패하면 이미 연 것을 되감는다.

        ⚠ 한 팔만 따라 움직이는 상태를 남기지 않는다. 사람은 두 리더를 함께 쥐고
        있어서, 한쪽 팔로워가 안 따라오는 것을 놓치기 쉽다.
        """
        started: list[str] = []
        try:
            for leader, follower in pairs:
                self.start(leader, follower, mode)
                started.append(follower)
        except Exception:
            for f in started:
                self.stop(f)
            raise

    def stop(self, follower: str | None = None) -> list[str]:
        """그 팔로워의 쌍을 끝낸다. 팔로워를 안 주면 **전부** — E-stop 경로."""
        if follower is None:
            targets = list(self._sessions.items())
        else:
            s = self._sessions.get(follower)
            targets = [(follower, s)] if s is not None else []
        stopped = []
        for f, s in targets:
            try:
                s.stop()
            except Exception as exc:
                logger.error("릴레이 정지 실패 (%s): %s", f, exc)
            if self._sessions.get(f) is s:
                del self._sessions[f]
            stopped.append(f)
        return stopped

    async def kill(self) -> None:
        self.stop()

    def _one(self, follower: str | None) -> RelaySession:
        if follower is not None:
            s = self.get(follower)
            if s is None:
                raise RelayError(f"{follower} 로 도는 릴레이가 없습니다")
            return s
        live = self.sessions()
        if not live:
            raise RelayError("릴레이가 돌고 있지 않습니다")
        if len(live) > 1:
            raise RelayError("릴레이가 여럿입니다 — 어느 팔로워인지 정하세요")
        return live[0]

    def engage(self, follower: str | None = None) -> None:
        self._one(follower).engage()

    def disengage(self, follower: str | None = None) -> None:
        self._one(follower).disengage()

    def status(self, follower: str | None = None) -> dict:
        """팔로워를 주면 그 쌍. 안 주면 쌍 전부(`pairs`) — 한 쌍뿐일 때는 위층이 예전
        모양 그대로다(단팔 화면들이 `leader`·`follower` 를 바로 읽는다)."""
        if follower is not None:
            return (self.get(follower) or RelaySession()).status()
        live = self.sessions()
        out = live[0].status() if len(live) == 1 else RelaySession().status()
        if len(live) > 1:
            out.update(running=True, holding=any(s.holding for s in live))
        out["pairs"] = [s.status() for s in live]
        return out


relays = RelayPool()
