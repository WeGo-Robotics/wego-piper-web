"""끝단 설정의 게이트웨이 쪽 — 고르기·시작 전 거절·경보·자세 조종 (feature/pika.md §6)."""

import time

import pytest
from fastapi.testclient import TestClient

from app.services import end_effector as EE
from piper_shm import grip as G

GID = "pytest-ee"
CFG = {"kind": "external", "grip": GID, "stroke_mm": 98.0, "tcp_mm": [0.0, 0.0, 190.0]}


class _Daemon:
    """robotd·simd 자리 — 설정을 들고 동사에 답한다."""

    def __init__(self):
        self.cfg: dict[str, dict | None] = {"can0": None, "can1": None, "sim_follower1": None}
        self.status: dict | None = None
        self.calls: list[tuple] = []

    def __call__(self, method, *a, **k):
        self.calls.append((method, *a))
        if method == "get_gripper_stroke":
            return {"supported": True, "raw_max_um": 98000} if a[0] == "can1" else {"supported": False}
        if method not in ("get_end_effector", "set_end_effector"):
            return {}
        iface = a[0]
        if iface not in self.cfg:
            return {"iface": iface, "supported": False}
        if method == "set_end_effector":
            if a[1] and a[1]["stroke_mm"] is None:
                return {"iface": iface, "supported": True, "config": self.cfg[iface], "error": "행정은 숫자"}
            self.cfg[iface] = a[1]
        return {"iface": iface, "supported": True, "config": self.cfg[iface], "status": self.status}


class _Arm:
    def __init__(self, role="follower", connected=True):
        self.role, self.connected, self.ready = role, connected, True


@pytest.fixture
def d(monkeypatch):
    from app.services import robot_manager as rm
    from app.services import sim_robot_client as sim

    daemon = _Daemon()
    monkeypatch.setattr(rm, "_call", daemon)
    monkeypatch.setattr(sim, "call", daemon)
    monkeypatch.setattr(EE, "_manifests", lambda: [])
    monkeypatch.setattr(rm.robot_manager, "arms",
                        {"can0": _Arm(), "can1": _Arm(), "sim_follower1": _Arm(), "lead": _Arm("leader")})
    EE._cache.clear()
    yield daemon
    EE._cache.clear()
    for k in (G.KIND_STATE, G.KIND_ACTION):
        G.unlink(GID, k)


@pytest.fixture
def c(d):
    from app.main import app

    return TestClient(app)


BODY = {"iface": "can0", "grip": GID, "stroke_mm": 98, "tcp_mm": [0, 0, 190]}


def test_a_gripper_is_put_on_and_taken_off(c, d):
    assert c.get("/api/robots/end-effector", params={"iface": "can0"}).json()["config"] is None
    assert c.put("/api/robots/end-effector", json=BODY).json()["config"] == CFG
    assert c.put("/api/robots/end-effector", json={"iface": "can0", "grip": None}).json()["config"] is None


def test_the_sim_arm_asks_its_own_daemon(d, monkeypatch):
    from app.services import robot_manager as rm
    monkeypatch.setattr(rm, "_call", lambda *a, **k: pytest.fail("시뮬 팔을 robotd 에 물었다"))
    assert EE.get("sim_follower1")["supported"]


def test_it_is_refused_while_an_arm_is_moving(c, d, monkeypatch):
    """같은 값이 다른 벌림을 뜻하게 되고, 바닥 필터와 IK 의 말단이 그 순간 190mm 옮겨진다."""
    from app.services import exclusivity as X

    for a in (X.Activity.INFERENCE, X.Activity.RECORDING, X.Activity.TELEOP):
        monkeypatch.setattr(X, "is_running", lambda x, a=a: x is a)
        assert c.put("/api/robots/end-effector", json=BODY).status_code == 409
        assert c.put("/api/robots/end-effector", json={"iface": "can0", "grip": None}).status_code == 409
    assert d.cfg["can0"] is None


def test_a_gripper_on_another_arm_is_refused_even_across_daemons(c, d):
    d.cfg["sim_follower1"] = CFG
    r = c.put("/api/robots/end-effector", json=BODY)
    assert r.status_code == 409 and "sim_follower1" in r.json()["detail"]


def test_a_leader_has_a_handle_not_a_gripper(c, d):
    assert c.put("/api/robots/end-effector", json={**BODY, "iface": "lead"}).status_code == 400


def test_what_the_daemon_refuses_is_said(c, d, monkeypatch):
    r = c.put("/api/robots/end-effector", json={**BODY, "stroke_mm": None})
    assert r.status_code == 400 and "숫자" in r.json()["detail"]
    assert c.get("/api/robots/end-effector", params={"iface": "so101_x"}).status_code == 404
    from app.services import robot_manager as rm
    monkeypatch.setattr(rm, "_call", lambda *a, **k: None)          # 데몬이 없다 · 옛 데몬이다
    assert c.get("/api/robots/end-effector", params={"iface": "can0"}).status_code == 503


# ── 고르기 ──

def test_grippers_come_from_what_is_speaking_and_what_extensions_declare(c, d, monkeypatch):
    monkeypatch.setattr(EE, "_manifests", lambda: [
        {"name": "x", "title": "X", "provides": {"grip": ["declared", GID]},
         "grips": {GID: {"stroke_mm": 98.0, "tcp_mm": [0, 0, 190]}}}])
    w = G.GripStateWriter(GID)
    w.publish(10.0, powered=True, voltage=23.8)
    d.cfg["can1"] = CFG
    # 이 기계에서 진짜 확장이 돌고 있을 수 있다 — 그 그리퍼는 빼고 본다
    rows = [r for r in c.get("/api/robots/grips").json()["grips"] if r["id"] in (GID, "declared")]
    assert [r["id"] for r in rows] == [GID, "declared"], "말하고 있는 것이 먼저다"
    d.cfg["sim_follower1"] = {**CFG, "grip": "silent"}
    EE._cache.clear()
    assert "silent" in [r["id"] for r in c.get("/api/robots/grips").json()["grips"]], \
        "달려 있는데 조용한 것이 안 보이면 다른 팔에 또 단다"
    assert rows[0]["used_by"] == "can1" and rows[0]["extension"] == "X"
    assert rows[0]["defaults"]["tcp_mm"] == [0, 0, 190] and rows[0]["state"]["voltage"] == pytest.approx(23.8)
    assert rows[1]["state"] is None and rows[1]["defaults"] is None
    w.close()


# ── 시작 전 거절 ──

def _rec(**kw):
    return {"powered": True, "voltage": 23.8, "error": False, "halted": False, "code": 0, "opening_mm": 1.0} | kw


@pytest.mark.parametrize("status,word", [
    ({"state": _rec(), "stale": True, "estopped": False}, "상태가 오지 않습니다"),
    ({"state": None, "stale": True, "estopped": False}, "상태가 오지 않습니다"),
    ({"state": _rec(powered=False, voltage=0.0), "stale": False, "estopped": False}, "전압 0.0V"),
    ({"state": _rec(powered=False, voltage=None), "stale": False, "estopped": False}, "모터 전원"),
    ({"state": _rec(error=True, code=0x2A), "stale": False, "estopped": False}, "0x2A"),
    ({"state": _rec(), "stale": False, "estopped": True}, "E-stop"),
    ({"state": _rec(halted=True), "stale": False, "estopped": False}, "E-stop"),
    ({"state": _rec(halted=True, error=True), "stale": False, "estopped": False}, "E-stop"),
])
def test_recording_and_inference_do_not_start_on_a_gripper_that_cannot_work(d, monkeypatch, status, word):
    """멈춘 그리퍼 값은 그럴듯하다 — 녹화는 조용히 망가진 데이터를 남긴다."""
    from app.services import robot_config as RC

    d.cfg["can0"], d.status = CFG, status
    monkeypatch.setattr(RC.settings, "robot_transport", "shm")
    with pytest.raises(RC.ArmPrepareError, match=word):
        RC.prepare_arms(["can0"], purpose="recording")


def test_a_gripper_whose_motor_is_still_off_is_fine(d, monkeypatch):
    """첫 지령이 켠다 — enabled 로 막으면 영영 시작을 못 한다."""
    from app.services import robot_config as RC

    d.cfg["can0"] = CFG
    d.status = {"state": _rec(enabled=False), "stale": False, "estopped": False}
    monkeypatch.setattr(RC.settings, "robot_transport", "shm")
    RC.prepare_arms(["can0"], purpose="inference")
    d.cfg["can0"], d.status = None, None
    RC.prepare_arms(["can0"], purpose="inference")


# ── 도는 중의 경보 ──

def test_a_gripper_that_dies_mid_run_is_announced(d):
    from app.services.device_watch import DeviceWatch

    d.cfg["can0"] = CFG
    w = G.GripStateWriter(GID)
    w.publish(10.0, powered=True, voltage=23.8)
    watch = DeviceWatch()
    assert watch._grippers() == []
    w.publish(10.0, powered=False, voltage=0.0)
    (a,) = watch._grippers()
    assert a.ident == "grip:can0" and "전원" in a.text and a.reason != "device_gone"
    w.close()
    (a,) = watch._grippers()
    assert "상태가 오지 않습니다" in a.text


def test_the_alert_loop_does_not_ask_the_daemon_every_time(d):
    for _ in range(5):
        EE.alert_texts()
    asked = [x for x in d.calls if x[0] == "get_end_effector"]
    assert len(asked) == 3, "2초마다 팔마다 RPC 를 부른다"
    assert ("get_end_effector", "lead") not in asked
    EE.set_("can0", CFG)
    EE.alert_texts()
    assert d.calls[-1][:2] == ("get_end_effector", "can0"), "바꾼 설정을 30초 뒤에야 안다"


def test_a_dead_daemon_is_not_asked_every_tick(d, monkeypatch):
    from app.services import robot_manager as rm
    n = []
    monkeypatch.setattr(rm, "_call", lambda *a, **k: n.append(1))
    for _ in range(5):
        EE.config("can0")
    assert len(n) == 1


# ── 자세 조종·웹 리더·릴레이 ──

def test_the_scale_and_the_model_follow_the_gripper(d):
    import numpy as np
    from piper_robot.armmodel import ArmModel

    assert EE.grip_max_um("can0") == EE.DEFAULT_GRIP_UM and EE.grip_max_um("can1") == 98000
    assert EE.model_for("can0") is ArmModel.load("piper")
    d.cfg["can0"] = {**CFG, "stroke_mm": 90.0}
    EE.config("can0")
    assert EE.grip_max_um("can0") == 90000
    m = EE.model_for("can0")
    q = np.zeros(6)
    assert np.linalg.norm(m.fk(q)[:3, 3] - ArmModel.load("piper").fk(q)[:3, 3]) == pytest.approx(0.19)
    d.cfg["can0"] = None
    assert EE.model_for("can0") is ArmModel.load("piper"), "팔을 움직일 모델이 낡은 설정을 본다"


def test_the_pose_session_moves_the_gripper_center_and_its_opening(d, monkeypatch):
    import numpy as np
    from piper_shm import arm as A
    from piper_shm.pose import PoseWriter

    from app.services import pose_leader as P
    from app.services import relay

    iface, src = f"sim_{GID}", f"{GID}-src"
    d.cfg[iface] = CFG
    fw = A.StateWriter(iface)
    fw.publish({"joint1": 0.0, "joint2": 0.0, "joint3": 0.0, "joint4": 0.0, "joint5": 0.0, "joint6": 0.0,
                "gripper": 20.0})
    pw = PoseWriter(src)
    pw.publish((0, 0, 0), (0, 0, 0, 1), opening_mm=49.0, encoder_ok=True)

    class _Relays:
        def start(self, *a): pass
        def stop(self, *a): pass
        def by_leader(self, n): return type("S", (), {"follower": iface})()
    monkeypatch.setattr(relay, "relays", _Relays())
    monkeypatch.setattr(P, "extension_for", lambda s: None)
    s = P.PoseLeaderSession(src, iface, {"min_cutoff": 2.0, "beta": 2.0, "scale": 1.0})
    try:
        s.start()
        assert s.mapper.grip_max_um == 98000 and s.mapper.model.tool is not None
        end = time.monotonic() + 2
        while s.mapper.lost and time.monotonic() < end:
            time.sleep(0.02)
        s.engage()
        time.sleep(0.15)
        assert s.mapper.goal()["gripper"] == pytest.approx(50.0), "손 49mm 가 그리퍼 49mm 가 아니다"
        assert np.allclose(s.mapper.T, s.mapper.model.fk(s.mapper.q))
    finally:
        s.stop()
        fw.close()
        pw.close()


def test_the_pose_relay_checks_the_floor_with_the_tool_but_solves_at_the_wrist():
    """리더의 **손목** 자세를 옮기는 모드다 — 집게 중심으로 풀면 팔이 190mm 밀린다."""
    import inspect

    from app.services.relay import RelaySession
    src = inspect.getsource(RelaySession._send_pose)
    assert "below_floor(self._floor_model or fm" in src and "fm.ik(target, seed)" in src
    start = inspect.getsource(RelaySession.start)
    assert "self._follower_model = ArmModel.load(follower_arm)" in start
    assert "self._floor_model = end_effector.model_for(follower)" in start


# ── 매니페스트 ──

def test_an_extension_may_suggest_the_dimensions_of_its_gripper():
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "daemons"))
    import unitd_ext as X

    m = {"name": "pika", "contract": 1, "provides": {"grip": ["g1"]}, "rpc_hub": "pika"}
    assert X.validate_manifest(m)["grips"] == {}
    ok = X.validate_manifest({**m, "grips": {"g1": {"stroke_mm": 98, "tcp_mm": [0, 0, 190]}}})
    assert ok["grips"]["g1"] == {"stroke_mm": 98.0, "tcp_mm": [0.0, 0.0, 190.0]}
    for bad in ({"other": {"stroke_mm": 1, "tcp_mm": [0, 0, 1]}}, {"g1": {"stroke_mm": "98", "tcp_mm": [0, 0, 1]}},
                {"g1": {"stroke_mm": 98, "tcp_mm": [0, 0]}}, {"g1": {"stroke_mm": True, "tcp_mm": [0, 0, 1]}},
                {"g1": None}, [1]):
        with pytest.raises(ValueError, match="grips"):
            X.validate_manifest({**m, "grips": bad})
