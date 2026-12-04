"""직접 편집한 인자로 시작할 때(`/inference/start-custom`) 팔을 어떻게 다루나.

이 경로는 팔을 준비하지 않았다(`prepare_arms`) — 연결 안 된 팔이면 정책을 다 올린 뒤에야 wrapper 가
죽고, `prepare_arms` 가 시작을 막는 검사(외부 그리퍼 등)도 안 지났다. 게다가 명령에 없는 팔까지
0x150 리셋을 보내고, 그 리셋이 드러낸 슬립 간극을 **아무에게도 안 알렸다**(리셋하면 다시 못 잰다).
`/inference/start` 와 같은 규칙이어야 한다.
"""

import argparse

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.routers import models as M
from app.services import robot_config


class _Arm:
    """`prepare_arms` 가 만지는 면만 가진 팔."""

    def __init__(self, iface, role="follower", *, connected=True, refuse=""):
        self.iface, self.role, self.connected, self.refuse = iface, role, connected, refuse
        self.ready, self.connects = True, 0

    def connect(self):
        self.connects += 1
        if self.refuse:
            return False, self.refuse
        self.connected = True
        return True, "OK"


@pytest.fixture
def world(monkeypatch):
    """끝까지 가되 프로세스·버스·카메라·robotd 는 안 건드린다. 일어난 일을 순서대로 모은다."""
    log: list = []

    async def start(args, env_extra=None):
        log.append(("start", None))

    async def clear():
        pass

    def reset(label, ifaces=None):
        log.append(("reset", ifaces))
        return ["can1 joint2 +2.5°"]

    real = robot_config.prepare_arms

    def prepare(ifaces, *, purpose):
        log.append(("arms", ifaces))
        return real(ifaces, purpose=purpose)

    monkeypatch.setattr(settings, "robot_transport", "shm")
    monkeypatch.setattr(M, "require_idle", lambda *_: None)
    monkeypatch.setattr(M, "_clear_arm_errors", reset)
    monkeypatch.setattr(M, "prepare_arms", prepare)
    monkeypatch.setattr(M, "prepare_cameras", lambda *a, **k: log.append(("cameras", None)))
    monkeypatch.setattr(M.process_manager, "start", start)
    monkeypatch.setattr(M.param_bridge, "clear", clear)
    monkeypatch.setattr(M.inference_state, "set_running", lambda *a, **k: None)
    return log


@pytest.fixture
def arms(monkeypatch):
    a = {i: _Arm(i, role) for i, role in
         (("can0", "leader"), ("can1", "follower"), ("can2", "follower"), ("can3", "follower"))}
    monkeypatch.setattr(robot_config.robot_manager, "arms", a)
    return a


def _post(*flags):
    return TestClient(app).post("/api/models/inference/start-custom",
                                json={"args": ["python", "-u", "w.py", *flags]})


def _single(port="can1", rtype="piper_follower_shm"):
    return _post("--robot-type", rtype, "--robot-port", port)


def _did(log):
    return [what for what, _ in log]


def _reset_targets(log):
    return next(v for what, v in log if what == "reset")


def test_an_arm_that_is_not_connected_is_connected_before_the_start(world, arms):
    arms["can1"].connected = False
    r = _single()
    assert r.status_code == 200, r.text
    assert arms["can1"].connects == 1 and arms["can1"].connected
    assert _did(world) == ["cameras", "arms", "reset", "start"]
    assert all(arms[i].connects == 0 for i in ("can0", "can2", "can3")), "명령에 없는 팔을 건드렸다"


def test_a_connected_arm_is_not_reconnected(world, arms):
    assert _single().status_code == 200
    assert arms["can1"].connects == 0


@pytest.mark.parametrize("form", ["space", "equals"])
def test_both_arms_of_a_bimanual_command_are_prepared(world, arms, form):
    arms["can1"].connected = arms["can2"].connected = False
    ports = ["--robot-ports", "can1, can2"] if form == "space" else ["--robot-ports=can1,can2"]
    r = _post("--robot-type", "bi_piper_follower_shm", "--robot-port", "can1", *ports)
    assert r.status_code == 200, r.text
    assert arms["can1"].connects == arms["can2"].connects == 1 and arms["can3"].connects == 0
    assert _reset_targets(world) == ["can1", "can2"]


def test_one_entry_in_robot_ports_is_still_a_single_arm(world, arms):
    """wrapper 의 규칙(`robot_factory.build_robot_config`) — 2개 미만이면 `--robot-port` 를 쓴다."""
    r = _post("--robot-type", "piper_follower_shm", "--robot-port", "can1", "--robot-ports", "can2")
    assert r.status_code == 200, r.text
    assert ("arms", ["can1"]) in world


def test_a_repeated_flag_means_what_the_wrapper_will_do(world, arms):
    """끝에 덧붙여 덮어쓴 명령. argparse 는 마지막 값을 쓴다 — 다르게 읽으면 엉뚱한 팔을 준비한다."""
    p = argparse.ArgumentParser()
    p.add_argument("--robot-port")
    flags = ["--robot-port", "can1", "--robot-port=can2"]
    assert p.parse_args(flags).robot_port == "can2"
    assert _post("--robot-type", "piper_follower_shm", *flags).status_code == 200
    assert ("arms", ["can2"]) in world


@pytest.mark.parametrize("break_it, word", [
    (lambda a: a.pop("can1"), "팔을 찾을 수 없습니다"),
    (lambda a: a.update(can1=_Arm("can1", connected=False, refuse="버스 없음")), "버스 없음"),
])
def test_an_arm_that_cannot_be_prepared_stops_the_start(world, arms, break_it, word):
    break_it(arms)
    r = _single()
    assert r.status_code == 400 and word in r.json()["detail"]
    assert "start" not in _did(world) and "reset" not in _did(world)


def test_whatever_prepare_arms_refuses_is_refused_here_too(world, arms, monkeypatch):
    """외부 그리퍼처럼 `prepare_arms` 에 검사가 늘어도 이 경로만 빠지지 않는다."""
    def refuse(*_a, **_k):
        raise robot_config.ArmPrepareError("그리퍼가 죽어 있습니다")

    monkeypatch.setattr(M, "prepare_arms", refuse)
    r = _single()
    assert r.status_code == 400 and "그리퍼가 죽어" in r.json()["detail"]
    assert "start" not in _did(world)


def test_only_the_arms_in_the_command_are_reset_and_never_a_leader(world, arms):
    """0x150 은 명령에 있는 팔에만. 리더는 명령에 적혀 있어도 안 보낸다 — 마스터 모드가 흔들린다."""
    _single()
    assert _reset_targets(world) == ["can1"], "명령에 없는 팔까지 리셋했다"
    world.clear()
    _single(port="can0")
    assert _reset_targets(world) == [], "리더를 리셋했다"


def test_the_slip_the_reset_revealed_is_reported(world, arms):
    """리셋이 간극을 지운다 — 응답에 안 실으면 그 슬립은 영영 모른다 (`/inference/start` 와 같은 자리)."""
    assert _single().json()["arm_reset"] == {"warnings": ["can1 joint2 +2.5°"]}


@pytest.mark.parametrize("rtype", ["piper_follower", "bi_piper_follower"])
def test_a_command_that_opens_can_itself_is_refused_on_shm(world, arms, rtype):
    """robotd 가 쥔 버스를 wrapper 가 또 열면 같은 팔에 지령을 내는 곳이 둘이고, 하나는 안전 필터 밖이다.
    장치를 하나도 건드리기 전에 막는다."""
    r = _post("--robot-type", rtype, "--robot-port", "can1", "--robot-ports", "can1,can2")
    assert r.status_code == 400
    assert rtype in r.json()["detail"] and f"{rtype}_shm" in r.json()["detail"]
    assert world == []


def test_direct_transport_leaves_the_arm_to_the_wrapper(world, arms, monkeypatch):
    monkeypatch.setattr(settings, "robot_transport", "direct")
    arms["can1"].connected = False
    assert _single(rtype="piper_follower").status_code == 200
    assert arms["can1"].connects == 0, "wrapper 가 열 CAN 을 robotd 가 잡았다"
    assert _reset_targets(world) == ["can1"]


@pytest.mark.parametrize("flags", [
    (),                                                              # 로봇 인자가 없다 — wrapper 가 거절한다
    ("--robot-type", "some_other_robot", "--robot-port", "/dev/ttyACM0"),   # robotd 의 팔이 아니다
])
def test_a_robot_that_is_not_ours_is_left_as_before(world, arms, flags):
    r = _post(*flags)
    assert r.status_code == 200, r.text
    assert all(a.connects == 0 for a in arms.values())
    assert _reset_targets(world) is None
