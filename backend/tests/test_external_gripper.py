"""외부 그리퍼 — 팔 7f 의 그리퍼 자리를 robotd 가 남의 그리퍼로 잇는다 (feature/pika.md §6).

여기서 지키는 것:
- 소비자(녹화·추론·조그)는 아무것도 모른다 — 정규화 그리퍼 값 하나가 읽기·쓰기 양쪽에서 같은 눈금이다.
- 끊김 셋이 다르다: 상태가 낡음(표시하고 계속) · 소비자 데드맨(쥐고 있는다) · E-stop(끄고 잠근다).
- 팔 끝이 길어지면 바닥 필터와 IK 도 안다.
"""

import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("piper_robot")
from piper_robot import end_effector as E  # noqa: E402
from piper_robot import kinematics as K  # noqa: E402
from piper_robot.armmodel import ArmModel  # noqa: E402
from piper_robot.extgrip import ExternalGripper  # noqa: E402
from piper_robot.safety import FloorConfig, Reason, SafetyConfig, filter_goal, floor_guard  # noqa: E402
from piper_shm import arm as A  # noqa: E402
from piper_shm import grip as G  # noqa: E402

from fake_grip import FakeGripper  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
GID = "pytest-ext"
IFACE = "pytest-extarm"
CFG = {"kind": "external", "grip": GID, "stroke_mm": 98.0, "tcp_mm": [0, 0, 190]}


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "PATH", tmp_path / "end_effector.json")
    monkeypatch.setattr(E, "SIM_PATH", tmp_path / "end_effector_sim.json")
    E._stores.clear()
    yield
    E._stores.clear()
    for k in (G.KIND_STATE, G.KIND_ACTION):
        G.unlink(GID, k)
    for k in (A.KIND_STATE, A.KIND_ACTION):
        A.unlink(A.segment_name(IFACE, k))


@pytest.fixture
def dev():
    g = FakeGripper(GID)
    yield g
    g.stop()


def _wait(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


# ── 읽기·쓰기 ──

def test_the_opening_is_read_in_the_arms_own_scale(dev):
    ext = ExternalGripper(CFG)
    dev.opening = 49.0
    dev.tick(0)
    um, stale = ext.read_um()
    assert um == pytest.approx(49_000) and not stale
    from piper_robot.joints import normalize_joint
    assert normalize_joint("gripper", um, ext.stroke_um) == pytest.approx(50.0)


def test_a_gripper_that_never_spoke_is_stale_not_closed():
    ext = ExternalGripper(CFG)
    um, stale = ext.read_um()
    assert (um, stale) == (0.0, True) and ext.stale


def test_when_the_gripper_stops_speaking_the_last_value_stays_and_is_marked(dev):
    ext = ExternalGripper(CFG)
    dev.opening = 30.0
    dev.tick(0)
    assert ext.read_um() == (30_000.0, False)
    time.sleep(0.6)
    um, stale = ext.read_um()
    assert um == pytest.approx(30_000) and stale and ext.stale


def test_the_reader_follows_a_gripper_that_was_restarted(dev):
    """확장이 다시 뜨면 세그먼트가 새로 생긴다 — 옛 mmap 은 마지막 벌림을 영원히 낸다."""
    ext = ExternalGripper(CFG)
    dev.tick(0)
    ext.read_um()
    G.unlink(GID, G.KIND_STATE)
    w = G.GripStateWriter(GID)
    w.publish(12.0)
    assert _wait(lambda: ext.read_um() == (12_000.0, False))
    w.close()


def test_a_goal_reaches_the_motor_in_mm_and_stays_inside_the_stroke(dev):
    ext = ExternalGripper(CFG)
    for um, mm in ((49_000, 49.0), (-5, 0.0), (500_000, 98.0)):
        assert ext.send_um(um)
        dev.tick(0)
        assert dev.goal == pytest.approx(mm)
    assert dev.enabled


def test_a_gripper_another_arm_is_driving_is_left_alone(dev):
    """설정이 막지만 그 파일은 데몬마다 따로다 — 마지막 방어선은 지령 세그먼트다."""
    a, b = ExternalGripper(CFG), ExternalGripper(CFG)
    assert a.send_um(10_000)
    assert not b.send_um(90_000), "두 팔이 한 모터를 민다"
    dev.tick(0)
    assert dev.goal == pytest.approx(10.0)
    b.close()
    assert G.segment_path(GID, G.KIND_ACTION).exists(), "안 연 쪽이 남의 세그먼트를 지웠다"
    a.close()
    assert not G.segment_path(GID, G.KIND_ACTION).exists()


def test_a_lease_left_by_a_dead_process_is_taken_over(dev):
    w = G.GripActionWriter(GID, deadman_ms=300)
    w.publish(77.0)
    time.sleep(1.1)
    ext = ExternalGripper(CFG)
    assert ext.send_um(10_000)
    assert _wait(lambda: (dev.tick(0), dev.goal == pytest.approx(10.0))[1])


# ── 끊김 ──

def test_estop_turns_the_motor_off_and_nothing_turns_it_back_on_by_itself(dev):
    ext = ExternalGripper(CFG)
    ext.send_um(10_000)
    dev.tick(0)
    assert dev.enabled
    ext.disable()
    dev.tick(0)
    assert not dev.enabled
    assert not ext.send_um(90_000), "E-stop 뒤에 남은 소비자의 명령이 모터를 되살린다"
    dev.tick(0)
    assert not dev.enabled and dev.goal == pytest.approx(10.0)
    assert ext.status()["estopped"]
    ext.enable()
    dev.tick(0)
    assert not dev.enabled, "잠금을 푸는 것이 모터를 움직이면 안 된다"
    ext.send_um(90_000)
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(90.0)


def test_estop_reaches_a_gripper_that_was_never_commanded(dev):
    ext = ExternalGripper(CFG)
    dev.enabled = True                            # 앞선 실행이 켜 둔 채 남았다
    ext.disable()
    dev.tick(0)
    assert not dev.enabled


def test_an_estop_only_the_extension_heard_holds_until_the_torque_is_turned_on(dev):
    """팔을 쥔 쪽이 E-stop 을 못 들었으면 30Hz 로 계속 쓴다 — 그래도 모터는 안 켜져야 하고, 풀 길은 있어야 한다."""
    ext = ExternalGripper(CFG)
    ext.send_um(10_000)
    dev.tick(0)
    dev.halt()
    dev.tick(0)
    ext.send_um(90_000)
    dev.tick(0)
    assert not dev.enabled, "못 들은 쪽의 지령이 모터를 되살린다"
    ext.enable()
    dev.tick(0)
    assert not dev.enabled and not dev.halted, "켜는 손짓이 모터를 움직이면 안 되고, 잠금은 풀려야 시작할 수 있다"
    ext.send_um(90_000)
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(90.0)


def test_the_unlock_is_not_lost_when_a_goal_follows_at_once(dev):
    """확장은 최신 지령만 읽는다(25ms). "껐다" 를 본 뒤에 풀면 바로 뒤의 목표가 그것을 덮어 영영 안 풀린다(실측)."""
    ext = ExternalGripper(CFG)
    ext.send_um(10_000)
    dev.tick(0)
    dev.halt()
    dev.tick(0)
    ext.enable()
    ext.send_um(90_000)                             # 확장이 한 번도 안 본 사이
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(90.0)


def test_an_estop_both_heard_is_released_by_the_same_gesture(dev):
    ext = ExternalGripper(CFG)
    ext.send_um(10_000)
    dev.tick(0)
    dev.halt()
    ext.disable()
    dev.tick(0)
    assert dev.halted and not dev.enabled, "끄라는 지령이 확장의 잠금을 풀면 안 된다"
    ext.enable()
    dev.tick(0)
    assert not dev.halted and not dev.enabled
    ext.send_um(20_000)
    dev.tick(0)
    assert dev.enabled


def test_a_restarted_daemon_is_not_locked_out_by_an_old_estop(dev):
    """죽은 robotd 의 세그먼트를 **이어 쓰면** inode 가 같아 확장은 바뀐 줄 모른다 — 번호가 달라야 풀린다."""
    old = ExternalGripper(CFG)
    old.send_um(10_000)
    dev.tick(0)
    dev.halt()
    dev.tick(0)
    time.sleep(1.1)                                 # 죽었다 — 닫지 않았다
    new = ExternalGripper(CFG)
    assert new.send_um(20_000)
    dev.tick(0)
    assert not dev.halted and dev.enabled


def test_opening_a_jog_does_not_drop_what_the_gripper_holds(dev):
    """조그·릴레이는 열 때마다 토크를 켠다. 잠기지 않았으면 그 손짓이 모터를 건드리면 안 된다."""
    ext = ExternalGripper(CFG)
    ext.send_um(0)
    dev.tick(0)
    n = ext._writer.seq
    ext.enable()
    dev.tick(0)
    assert dev.enabled and ext._writer.seq == n


def test_a_closed_gripper_does_not_come_back(dev):
    """설정을 바꾸면 옛 객체를 닫는다 — 상태 루프가 그 사이 한 번 더 부를 수 있다."""
    ext = ExternalGripper(CFG)
    ext.send_um(10_000)
    ext.close()
    ext.read_um()
    assert not ext.send_um(90_000)
    assert ext._reader is None and not G.segment_path(GID, G.KIND_ACTION).exists()


# ── robotd 브리지 (CAN 없이) ──

class _Piper:
    def __init__(self):
        self.joint, self.grip = [], []

    def ModeCtrl(self, *a): pass
    def JointCtrl(self, *a): self.joint.append(a)
    def GripperCtrl(self, *a): self.grip.append(a)
    def EnablePiper(self): return True
    def DisablePiper(self): return True


def _arm(ext=None):
    """진짜 `Arm` 에 가짜 SDK. CAN 이 말하는 그리퍼 값은 **늘 0** 이다(그리퍼가 없다)."""
    from piper_robot.arm import Arm

    arm = Arm(iface=IFACE, bus_info="test")
    arm._piper = _Piper()
    arm._raw_state_locked = lambda: {f"joint{i}": 0.0 for i in range(1, 7)} | {"gripper": 0.0}
    arm.read_error = lambda: {"err_code": 0, "flags": []}
    arm.refresh_ctrl_mode = lambda: 1
    arm.read_load = lambda: None
    # 관절을 듣고 있는 팔이다 — 못 들은 팔은 자세를 모른다고 답하고(`_heard_locked`) 명령도 안 받는다(`ArmBridge._send`)
    arm._heard_locked = lambda: True
    arm.feedback_age_s = lambda: 0.0
    arm.ext = ext
    return arm


def _bridge(arm):
    from piper_robot.publish import ArmBridge

    return ArmBridge(arm, SafetyConfig(floor=FloorConfig(enabled=False), max_step=0.0))


def _goal(**kw):
    return dict.fromkeys(A.JOINTS, 0.0) | kw


def test_the_same_normalized_value_reads_and_writes_the_same_opening(dev):
    ext = ExternalGripper(CFG)
    b = _bridge(_arm(ext))
    b._send(_goal(gripper=50.0))
    assert b.arm._piper.joint and not b.arm._piper.grip, "외부 그리퍼인데 CAN 그리퍼에도 나갔다"
    dev.tick(10.0)
    assert dev.opening == pytest.approx(49.0)
    assert b.arm.read_joints_normalized()["gripper"] == pytest.approx(50.0)


def test_an_arm_without_one_still_drives_its_own_gripper(dev):
    b = _bridge(_arm())
    b._send(_goal(gripper=50.0))
    assert b.arm._piper.grip[-1][0] == 34_000 and b.arm._piper.grip[-1][2] == 0x03
    dev.tick(0)
    assert dev.goal is None


def test_the_deadman_keeps_holding_the_object(dev):
    """⚠ 데드맨은 팔에 **지금 자세**를 명령한다. 그리퍼까지 그러면 쥔 물건을 놓는다 —
    물건이 막고 있어 지금 벌림이 목표보다 크기 때문이다."""
    ext = ExternalGripper(CFG)
    b = _bridge(_arm(ext))
    dev.block_mm = 40.0
    b._send(_goal(gripper=0.0))
    dev.tick(10.0)
    assert dev.opening == pytest.approx(40.0) and dev.goal == pytest.approx(0.0)
    n = len(b.arm._piper.joint)
    b._hold(first=True, deadman_ms=300)
    dev.tick(10.0)
    assert len(b.arm._piper.joint) == n + 1, "팔은 세워야 한다"
    assert dev.goal == pytest.approx(0.0) and dev.enabled, "데드맨이 물건을 놓았다"


def test_the_state_segment_says_when_the_gripper_value_is_old(dev):
    ext = ExternalGripper(CFG)
    b = _bridge(_arm(ext))
    import piper_robot.publish as P
    orig, P.iface_exists = P.iface_exists, lambda i: True
    dev.start()
    b.start()
    try:
        r = A.StateReader(IFACE)
        assert _wait(lambda: (rec := r.read()) is not None and not rec["flags"] & A.FLAG_GRIP_STALE)
        dev.stop()
        assert _wait(lambda: r.read()["flags"] & A.FLAG_GRIP_STALE)
        seq = r.read()["seq"]
        time.sleep(0.1)
        assert r.read()["seq"] > seq, "그리퍼가 죽었다고 팔의 상태까지 멈췄다"
        r.close()
    finally:
        b.stop()
        P.iface_exists = orig


def test_torque_off_and_on_carry_the_gripper(dev):
    arm = _arm(ExternalGripper(CFG))
    arm.ext.send_um(10_000)
    dev.tick(0)
    arm.disable_torque()
    dev.tick(0)
    assert not dev.enabled
    arm.enable_torque()
    arm.ext.send_um(20_000)
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(20.0)


def test_torque_off_reaches_the_gripper_even_when_the_can_side_is_dead(dev):
    arm = _arm(ExternalGripper(CFG))
    arm.ext.send_um(10_000)
    arm._piper = None
    assert arm.disable_torque() is False
    dev.tick(0)
    assert not dev.enabled


# ── 허브·E-stop ──

@pytest.fixture
def hub():
    from piper_robot.hub import RobotHub

    h = RobotHub()
    arm = _arm()
    arm.connect = lambda *a: (True, "OK")
    arm.disconnect = lambda: None
    h.arms[IFACE] = arm
    return h


def test_estop_turns_every_external_gripper_off_before_it_touches_can(hub, dev):
    hub.set_end_effector(IFACE, CFG)
    arm = hub.arms[IFACE]
    arm.ext.send_um(10_000)
    dev.tick(0)
    seen = []
    arm._piper.DisablePiper = lambda: (dev.tick(0), seen.append(dev.enabled))
    arm.is_master = False
    hub.disable_all_torque()
    assert seen == [False]


def test_estop_turns_the_gripper_off_even_on_an_arm_whose_torque_it_leaves_alone(hub, dev):
    """마스터로 판정된 팔은 토크 차단을 건너뛴다 — 그 이유(사람이 끄는 팔)는 그리퍼 모터에는 없다."""
    hub.set_end_effector(IFACE, CFG)
    hub.arms[IFACE].is_master = True
    hub.arms[IFACE].ext.send_um(10_000)
    hub.disable_all_torque()
    dev.tick(0)
    assert not dev.enabled


def test_a_gripper_that_will_not_turn_off_does_not_stop_the_torque_cut(hub, dev):
    hub.set_end_effector(IFACE, CFG)
    arm = hub.arms[IFACE]
    arm.is_master = False

    def boom():
        raise OSError("shm")
    arm.ext.disable = boom
    cut = []
    arm.disable_torque = lambda: cut.append(1) or True
    assert hub.disable_all_torque() == [IFACE] and cut


def test_a_setting_takes_effect_at_once_and_survives_a_restart(hub, dev):
    from piper_robot.hub import RobotHub

    out = hub.set_end_effector(IFACE, CFG)
    assert out["config"]["stroke_mm"] == 98.0 and hub.arms[IFACE].ext is not None
    E._stores.clear()                              # robotd 재시작
    h2 = RobotHub()
    arm = _arm()
    arm.connect = lambda *a: (True, "OK")
    h2.arms[IFACE] = arm
    assert h2.connect(IFACE) == (True, "OK") and arm.ext.id == GID
    h2.set_end_effector(IFACE, None)
    assert arm.ext is None and E.store().get(IFACE) is None


def test_taking_the_gripper_off_lets_go_of_its_command_segment(hub, dev):
    hub.set_end_effector(IFACE, CFG)
    hub.arms[IFACE].ext.send_um(1000)
    assert G.segment_path(GID, G.KIND_ACTION).exists()
    hub.disconnect(IFACE)
    assert not G.segment_path(GID, G.KIND_ACTION).exists() and hub.arms[IFACE].ext is None


def test_an_external_gripper_has_no_piper_gripper_settings(hub, dev):
    """설정은 되는데 아무 일도 안 일어나는 슬라이더를 그리지 않는다."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("robotd_under_test", REPO / "daemons" / "robotd.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    h = mod._Serving()
    h.arms = hub.arms
    for verb in ("get_gripper_effort", "get_gripper_stroke", "capture_gripper_end", "clear_gripper_end"):
        assert getattr(h, verb)(IFACE).get("supported"), verb
    h.set_end_effector(IFACE, CFG)
    for verb in ("get_gripper_effort", "get_gripper_stroke", "capture_gripper_end", "clear_gripper_end"):
        assert h.__getattribute__(verb)(IFACE) == {"iface": IFACE, "supported": False}, verb
    assert "error" in h.set_hardware_zero(IFACE, "gripper"), "없는 그리퍼의 영점을 굽는다"


def test_robotd_exposes_the_verbs():
    src = (REPO / "daemons" / "robotd.py").read_text()
    methods = src.split("_METHODS = {", 1)[1].split("}", 1)[0]
    assert '"get_end_effector"' in methods and '"set_end_effector"' in methods


# ── 설정 ──

def test_the_default_is_the_piper_gripper():
    assert E.store().get("can0") is None and E.tool_of(None) is None
    assert E.validate(None) is None and E.validate({"kind": "piper"}) is None


@pytest.mark.parametrize("patch,word", [
    ({"tcp_mm": [0, 0, 0.19]}, "집게 중심 z"),        # m 로 썼다
    ({"tcp_mm": [0, 0, 1900]}, "집게 중심 z"),
    ({"tcp_mm": [0.19, 0, 0]}, "집게 중심 z"),        # PikaAnyArm 의 축 순서를 그대로 옮겼다
    ({"tcp_mm": [0, 300, 190]}, "x·y"),
    ({"tcp_mm": [0, float("nan"), 190]}, "숫자"),
    ({"tcp_mm": [0, 0, float("nan")]}, "집게 중심 z"),
    ({"tcp_mm": [0, 0]}, "세 값"),
    ({"tcp_mm": None}, "세 값"),
    ({"stroke_mm": 0.098}, "행정"),
    ({"stroke_mm": 98000}, "행정"),
    ({"stroke_mm": "넓게"}, "숫자"),
    ({"stroke_mm": None}, "숫자"),
    ({"grip": "../x"}, "id"),
    ({"grip": None}, "id"),
    ({"kind": "robotiq"}, "종류"),
])
def test_a_value_with_the_wrong_unit_is_refused_not_clamped(patch, word):
    """자릿수를 잘못 쓴 값을 가까운 값으로 맞추면 바닥 필터와 IK 가 조용히 틀린다."""
    with pytest.raises(E.EndEffectorError, match=word):
        E.store().set("can0", {**CFG, **patch})
    assert E.store().get("can0") is None


def test_one_gripper_hangs_on_one_arm():
    E.store().set("can0", CFG)
    with pytest.raises(E.EndEffectorError, match="can0"):
        E.store().set("can1", CFG)
    E.store().set("can0", {**CFG, "stroke_mm": 90})      # 같은 팔에서 고치는 것은 된다
    E.store().set("can0", None)
    assert E.store().set("can1", CFG)["grip"] == GID


def test_a_hand_edited_file_cannot_send_an_arm_to_a_wrong_scale():
    E.PATH.write_text(json.dumps({"arms": {"can0": {**CFG, "stroke_mm": 98000}, "can1": CFG}}))
    assert E.store().get("can0") is None and E.store().get("can1")["stroke_mm"] == 98.0


def test_a_setting_that_could_not_be_saved_did_not_happen(tmp_path, monkeypatch):
    """지금만 바뀌고 다시 뜨면 돌아가는 눈금은 거짓말이다."""
    s = E.Store(tmp_path / "file" / "x.json")
    (tmp_path / "file").write_text("")
    with pytest.raises(OSError):
        s.set("can0", CFG)
    assert s.get("can0") is None


# ── 기하 — 바닥과 말단 ──

#: 손목이 **아래**를 보고 작업면 위에 있는 자세 (라디안)
DOWN = np.radians([0.0, 95.0, -65.0, 0.0, 60.0, 0.0])


def _norm(q):
    from app.services.relay import _norm_from_rad
    return _norm_from_rad(q) | {"gripper": 0.0}


def test_the_floor_check_sees_the_longer_gripper():
    """구워 둔 지오메트리의 PIPER 그리퍼 끝은 손목에서 145mm 다. 190mm 짜리를 달고 안 알리면 바닥을 친다."""
    tool = E.tool_of(CFG)
    T = ArmModel.load("piper").fk(DOWN)
    assert T[2, 2] < -0.5, "이 테스트는 손목이 아래를 볼 때 뜻이 있다"
    bare = float(K.lowest_z(DOWN[None])[0])
    with_tool = float(K.lowest_z(DOWN[None], tool=tool)[0])
    tip_z = float((T @ np.append(np.array(tool.tcp), 1.0))[2])
    assert with_tool < bare - 0.02, "외부 그리퍼의 길이가 바닥 검사에 안 들어간다"
    assert with_tool <= tip_z, "집게 중심보다 높다고 본다"


def test_a_shorter_tool_never_makes_the_arm_look_shorter():
    tool = E.tool_of({**CFG, "tcp_mm": [0, 0, 60], "stroke_mm": 20})
    for q in (DOWN, np.zeros(6), np.radians([30, 60, -40, 20, 10, 50])):
        assert K.lowest_z(q[None], tool=tool)[0] <= K.lowest_z(q[None])[0]


def test_open_fingers_count_not_only_the_center():
    """집게를 눕히면 먼저 닿는 것은 벌린 손가락이다."""
    q = DOWN.copy()
    q[5] = np.radians(90)                           # 손목을 돌려 벌어지는 축을 세운다
    q[4] = np.radians(-20)                          # 앞을 본다
    tool, narrow = E.tool_of(CFG), E.tool_of({**CFG, "stroke_mm": 10})
    T = ArmModel.load("piper").fk(q)
    assert abs(T[2, 1]) > 0.7, "벌어지는 축이 서 있을 때 뜻이 있다"
    assert K.lowest_z(q[None], tool=tool)[0] <= K.lowest_z(q[None], tool=narrow)[0]


def test_the_filter_stops_the_goal_the_bare_arm_would_allow():
    now = _norm(DOWN)
    down = DOWN.copy()
    down[1] += np.radians(8)
    goal = _norm(down)
    tool = E.tool_of(CFG)
    floor = FloorConfig(min_z=float(K.lowest_z(DOWN[None], tool=tool)[0]) - 0.005)   # 출발점은 5mm 남는다
    assert K.lowest_z(down[None])[0] > floor.min_z > K.lowest_z(down[None], tool=tool)[0]
    free = SafetyConfig(max_step=0.0, floor=floor)
    assert filter_goal(now, goal, free)[1] is Reason.OK
    fitted = SafetyConfig(max_step=0.0, floor=floor, tool=tool)
    applied, why = filter_goal(now, goal, fitted)
    assert why is Reason.FLOOR and applied["joint2"] < goal["joint2"]
    assert floor_guard(now, goal, floor)[1] is False


def test_the_bridge_knows_the_tool_when_it_connects_and_when_it_changes(hub, dev):
    from piper_robot import publish as P

    m = P.ArmBridgeManager.__new__(P.ArmBridgeManager)
    m.bridges, m._floor, m._load = {}, FloorConfig(), {}
    b = m.bridges[IFACE] = _bridge(hub.arms[IFACE])
    b.start = lambda: None
    E.store().set(IFACE, CFG)
    m.start(hub.arms[IFACE])
    assert b.safety.tool == E.tool_of(CFG)
    E.store().set(IFACE, None)
    m.refresh_tool(hub.arms[IFACE])
    assert b.safety.tool is None
    E.store().set(IFACE, CFG)
    m.refresh_tool(hub.arms[IFACE])
    m.set_floor = P.ArmBridgeManager.set_floor.__get__(m)
    import piper_robot.safety_store as S
    orig, S.save = S.save, lambda c: None
    try:
        m.set_floor({"enabled": True})
    finally:
        S.save = orig
    assert b.safety.tool is not None, "바닥 설정을 바꾸면 끝단을 잊는다"


def test_fk_and_ik_agree_on_the_gripper_center():
    model = ArmModel.load("piper").with_tool(E.tool_of(CFG))
    T = model.fk(DOWN)
    flange = ArmModel.load("piper").fk(DOWN)
    assert np.linalg.norm(T[:3, 3] - flange[:3, 3]) == pytest.approx(0.19)
    target = T.copy()
    target[:3, 3] += [0.01, -0.01, 0.02]
    sol = model.ik(target, DOWN)
    assert sol.ok
    assert np.linalg.norm(model.fk(sol.q)[:3, 3] - target[:3, 3]) * 1000 < 2.0


def test_turning_the_wrist_keeps_the_gripper_center_in_place():
    """손잡이를 비틀면 집게 **중심**이 제자리에서 돌아야 한다 — 손목을 축으로 돌면 집게가 휘둘린다."""
    model = ArmModel.load("piper").with_tool(E.tool_of(CFG))
    T = model.fk(DOWN)
    a = np.radians(-15)                             # 반대쪽은 관절5 한계(65°)다
    target = T.copy()
    target[:3, :3] = T[:3, :3] @ np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
    sol = model.ik(target, DOWN)
    assert sol.ok and np.linalg.norm(model.fk(sol.q)[:3, 3] - T[:3, 3]) * 1000 < 2.0
    bare = ArmModel.load("piper")
    assert np.linalg.norm(bare.fk(sol.q)[:3, 3] - bare.fk(DOWN)[:3, 3]) * 1000 > 20, "손목이 안 움직였다"


def test_the_ik_residual_is_measured_at_the_gripper_center():
    """플랜지에서 자세가 1° 남으면 190mm 앞에서는 3.3mm 다."""
    model = ArmModel.load("piper").with_tool(E.tool_of(CFG))
    target = model.fk(DOWN)
    target[:3, 3] += [0.6, 0.0, 0.0]                # 못 간다
    sol = model.ik(target, DOWN)
    assert not sol.ok
    assert sol.pos_mm == pytest.approx(np.linalg.norm(model.fk(sol.q)[:3, 3] - target[:3, 3]) * 1000)


def test_the_shared_model_is_not_changed_by_a_tool():
    base = ArmModel.load("piper")
    assert base.with_tool(None) is base
    assert base.with_tool(E.tool_of(CFG)) is not base and ArmModel.load("piper").tool is None


# ── 시뮬 팔도 같은 것을 쓴다 ──

class _World:
    def __init__(self):
        self.goal = None
        self.held = 0

    def snapshot(self):
        return _goal(joint2=-50.0, joint3=50.0)

    def set_goal(self, g): self.goal = g
    def hold(self): self.held += 1


@pytest.fixture
def sim():
    pytest.importorskip("mujoco")
    from piper_sim.bridge import SimArmBridge

    return SimArmBridge(IFACE, _World(), SafetyConfig(floor=FloorConfig(enabled=False), max_step=0.0))


def test_the_sim_arm_drives_the_same_gripper(sim, dev):
    sim.ext = ExternalGripper(CFG)
    sim._send(_goal(gripper=50.0))
    dev.tick(10.0)
    assert dev.opening == pytest.approx(49.0)
    values, stale = sim._values()
    assert values["gripper"] == pytest.approx(50.0) and not stale
    assert sim.world.goal["gripper"] == pytest.approx(50.0), "그림의 그리퍼가 안 따라온다"


def test_the_sim_arm_without_one_is_what_it_was(sim):
    values, stale = sim._values()
    assert values["gripper"] == 0.0 and not stale


def test_an_estop_on_the_sim_arm_turns_a_real_gripper_off(dev):
    pytest.importorskip("mujoco")
    from piper_sim.bridge import SimArmBridge
    from piper_sim.hub import SimHub

    h = SimHub()
    b = h.bridges[IFACE] = SimArmBridge(IFACE, _World())
    assert h.set_end_effector(IFACE, CFG)["config"]["grip"] == GID
    assert b.safety.tool == E.tool_of(CFG)
    b.ext.send_um(10_000)
    dev.tick(0)
    assert dev.enabled and h.disable_grippers() == [IFACE]
    dev.tick(0)
    assert not dev.enabled
    h.enable_torque(IFACE)
    b.ext.send_um(20_000)
    dev.tick(0)
    assert dev.enabled
    h.disable_torque(IFACE)
    dev.tick(0)
    assert not dev.enabled
    h.release(IFACE)
    assert not G.segment_path(GID, G.KIND_ACTION).exists()
    src = (REPO / "daemons" / "simd.py").read_text()
    assert "watch_estop" in src.split("def serve", 1)[1], "simd 가 E-stop 을 안 듣는다"
    assert threading  # 감시가 따로 돈다 — RPC 루프가 막혀도 듣는다


def test_the_two_daemons_do_not_share_a_settings_file():
    """한 파일을 두 프로세스가 통째로 쓰면 한쪽이 저장하는 순간 다른 쪽이 지워진다."""
    assert E.PATH != E.SIM_PATH
    assert "SIM_PATH" in (REPO / "sim" / "piper_sim" / "hub.py").read_text()


# ── 파킹은 모터를 켜고 간다 (E-stop 잠금이 여기서 풀린다) ──

def test_parking_unlocks_the_gripper_and_moves_it_too(dev):
    pytest.importorskip("lerobot_robot_piper")
    arm = _arm(ExternalGripper(CFG))
    arm._prepare_for_config_locked = lambda m: None
    arm._enabled_locked = lambda: {"joint1": True}
    arm.ext.disable()
    dev.tick(0)
    assert arm.go_parking(_goal(gripper=50.0))
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(49.0)
    assert not arm._piper.grip


def test_parking_a_sim_arm_unlocks_the_gripper_too(dev):
    pytest.importorskip("mujoco")
    from piper_sim.bridge import SimArmBridge
    from piper_sim.hub import SimHub

    h = SimHub()
    h._world = lambda: _World()
    b = h.bridges[IFACE] = SimArmBridge(IFACE, _World())
    b._running = True
    h.set_end_effector(IFACE, CFG)
    b.ext.disable()
    h.go_to(IFACE, _goal(gripper=50.0))
    dev.tick(0)
    assert dev.enabled and dev.goal == pytest.approx(49.0)
    h._ramps[IFACE][1].set()


def test_a_parking_that_could_not_power_the_arm_leaves_the_gripper_locked(dev):
    pytest.importorskip("lerobot_robot_piper")
    arm = _arm(ExternalGripper(CFG))
    arm._prepare_for_config_locked = lambda m: None
    arm._enabled_locked = lambda: {"joint1": False}
    arm.ext.disable()
    assert arm.go_parking(_goal(gripper=50.0)) is False
    dev.tick(0)
    assert not dev.enabled


def test_changing_the_setting_reaches_the_running_bridge(hub, dev, monkeypatch):
    from piper_robot import publish as P

    b = _bridge(hub.arms[IFACE])
    monkeypatch.setitem(P.arm_bridge_manager.bridges, IFACE, b)
    hub.set_end_effector(IFACE, CFG)
    assert b.safety.tool == E.tool_of(CFG)
    out = hub.set_end_effector(IFACE, {**CFG, "stroke_mm": 1})
    assert "error" in out and out["config"]["stroke_mm"] == 98.0, "거절한 값이 남았다"
    assert hub.arms[IFACE].ext.stroke_um == 98_000
    hub.set_end_effector(IFACE, None)
    assert b.safety.tool is None


def test_the_model_reports_the_floor_distance_of_the_tool():
    tool = E.tool_of(CFG)
    assert ArmModel.load("piper").with_tool(tool).lowest_z(DOWN) == pytest.approx(
        float(K.lowest_z(DOWN[None], tool=tool)[0]))
