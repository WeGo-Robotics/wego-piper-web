"""직접 편집한 인자로 시작할 때(`/inference/start-custom`) 카메라를 어떻게 다루나.

이 경로만 전송 방식을 안 보고 **연결된 카메라를 전부 끊었다.** `shm` 에서는 데몬이 장치를 쥐고
발행해야 wrapper 가 읽으므로, 추론이 쓸 카메라도 추론과 상관없는 카메라(바코드·검출)도 같이 죽었다.
`/inference/start` 와 같은 규칙(`prepare_cameras`)을 지나야 한다.
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.routers import models as M
from app.services import camera_config
from app.services.camera_manager import camera_manager


class _Cam:
    """`prepare_cameras`·`release_all_cameras` 가 만지는 면만 가진 카메라."""

    def __init__(self, cam_id, stream, *, connected=True):
        self.id, self.name, self.stream, self.aliases = cam_id, stream, stream, []
        self.present, self.ready, self.connected = True, True, connected
        self.calls: list[str] = []

    def running_profile(self):
        return {"connected": self.connected, "want": [], "width": 640, "height": 480, "fps": 30}

    def hold(self, seconds):
        self.calls.append("hold")

    def connect(self, *a, **k):
        self.calls.append("connect")
        return True, "OK"

    def disconnect(self):
        self.calls.append("disconnect")
        self.connected = False


class _Hub:
    """rsd. `release_all` 은 **모든** RealSense 를 닫는다."""

    def __init__(self):
        self.released = 0

    def release_all(self):
        self.released += 1
        return True

    def __getattr__(self, name):                # 그 밖의 동사는 이 시험과 상관없다
        return lambda *a, **k: None


@pytest.fixture
def started(monkeypatch):
    """끝까지 가되 프로세스·팔·버스는 안 건드린다. 시작에 넘어간 인자를 모은다."""
    calls: list[list[str]] = []

    async def start(args, env_extra=None):
        calls.append(args)

    async def clear():
        pass

    monkeypatch.setattr(M, "require_idle", lambda *_: None)
    monkeypatch.setattr(M, "_clear_arm_errors", lambda *a, **k: [])
    monkeypatch.setattr(M.process_manager, "start", start)
    monkeypatch.setattr(M.param_bridge, "clear", clear)
    monkeypatch.setattr(M.inference_state, "set_running", lambda *a, **k: None)
    return calls


@pytest.fixture
def hub(monkeypatch):
    from app.services import realsense_manager

    h = _Hub()
    monkeypatch.setattr(realsense_manager, "realsense_hub", h)
    monkeypatch.setattr(camera_config, "_wait_for_frame", lambda *a, **k: True)
    return h


@pytest.fixture
def cams(monkeypatch):
    """추론이 쓰는 top · 추론과 상관없는 barcode."""
    from piper_shm import rule_segment_name

    top, barcode = _Cam("rs:1:color", "top"), _Cam("/dev/video8", "barcode")
    monkeypatch.setattr(camera_manager, "cameras", {c.id: c for c in (top, barcode)})
    top.segment, barcode.segment = rule_segment_name(top.id), rule_segment_name(barcode.id)
    return top, barcode


def _post(cameras, form="space"):
    raw = cameras if isinstance(cameras, str) else json.dumps(cameras)
    flag = ["--cameras", raw] if form == "space" else [f"--cameras={raw}"]
    return TestClient(app).post("/api/models/inference/start-custom",
                                json={"args": ["python", "-u", "w.py", *flag]})


def _shm(segment):
    return {"top": {"type": "shm", "segment": segment, "width": 640, "height": 480, "fps": 30}}


@pytest.mark.parametrize("form", ["space", "equals"])
def test_shm_start_disconnects_no_camera(monkeypatch, started, hub, cams, form):
    """고친 버그. 쓰는 카메라는 붙잡고(hold), 안 쓰는 카메라는 **손대지 않는다.**"""
    monkeypatch.setattr(settings, "camera_transport", "shm")
    top, barcode = cams
    r = _post(_shm(top.segment), form)
    assert r.status_code == 200, r.text
    assert len(started) == 1
    assert top.connected and barcode.connected and hub.released == 0
    assert top.calls == ["hold"], "정책을 올리는 동안 유휴 종료가 닫을 수 있다"
    assert barcode.calls == [], "명령에 없는 카메라를 건드렸다"


def test_direct_start_still_releases_every_camera(monkeypatch, started, hub, cams):
    """`direct` 는 wrapper 가 장치를 직접 연다 — 여기서 안 놓으면 busy 로 죽는다."""
    monkeypatch.setattr(settings, "camera_transport", "direct")
    monkeypatch.setattr("time.sleep", lambda *_: None)
    top, barcode = cams
    r = _post({"top": {"type": "opencv", "index_or_path": "/dev/video8"}})
    assert r.status_code == 200, r.text
    assert not top.connected and not barcode.connected and hub.released == 1


def test_shm_start_refuses_a_camera_that_is_not_connected(monkeypatch, started, hub, cams):
    """`/inference/start` 와 같은 규칙 — 몰래 열지 않고 이유를 말한다."""
    monkeypatch.setattr(settings, "camera_transport", "shm")
    top, _ = cams
    top.connected = False
    r = _post(_shm(top.segment))
    assert r.status_code == 400 and "연결되지 않았습니다" in r.json()["detail"]
    assert started == [] and top.calls == []


def test_shm_start_refuses_a_command_that_opens_the_device_itself(monkeypatch, started, hub, cams):
    """예전에는 데몬에게서 카메라를 뺏은 덕에 열렸다. 이제 뺏지 않으므로 시작 전에 막는다."""
    monkeypatch.setattr(settings, "camera_transport", "shm")
    r = _post({"top": {"type": "opencv", "index_or_path": "/dev/video8"}})
    assert r.status_code == 400 and "직접 여는" in r.json()["detail"]
    assert started == [] and all(c.connected and c.calls == [] for c in cams)


@pytest.mark.parametrize("cameras", [
    {"top": {"type": "shm", "segment": "made_by_hand"}},   # 등록부에 없는 세그먼트 — 발행자를 우리가 모른다
    {}, "not json", "[1]", "null",
])
def test_shm_start_leaves_what_it_does_not_know_to_the_wrapper(monkeypatch, started, hub, cams, cameras):
    """카메라 인자를 못 알아봐도 남의 카메라를 끊지 않는다. 판단은 예전처럼 wrapper 가 한다."""
    monkeypatch.setattr(settings, "camera_transport", "shm")
    r = _post(cameras)
    assert r.status_code == 200, r.text
    assert len(started) == 1 and hub.released == 0
    assert all(c.connected and c.calls == [] for c in cams)


@pytest.mark.parametrize("form", ["space", "equals"])
def test_aspect_mismatch_is_refused_in_either_spelling(monkeypatch, started, hub, cams, form, tmp_path):
    """학습 카메라 대조는 카메라가 준비된 **뒤**다. `--cameras=...` 로 적으면 건너뛰던 것도 막는다."""
    from app.services import train_cameras

    monkeypatch.setattr(settings, "camera_transport", "shm")
    monkeypatch.setattr(M, "_checkpoint_flag_value", lambda _a: str(tmp_path))
    monkeypatch.setattr(M.action_space, "resolve", lambda _p: {"action_space": M.action_space.ABSOLUTE})
    monkeypatch.setattr(M.target_input, "resolve", lambda _p: {"input": M.target_input.NONE})
    monkeypatch.setattr(train_cameras, "resolve",
                        lambda _p: {"cameras": {"top": {"width": 640, "height": 480}}, "source": "dataset"})
    top, _ = cams
    order: list[str] = []
    monkeypatch.setattr(camera_config, "_wait_for_frame", lambda *a, **k: order.append("frame") or True)

    def live(_raw):
        order.append("compare")
        return {"top": {"width": 1280, "height": 720}}

    monkeypatch.setattr(train_cameras, "live_from_cameras_arg", live)
    r = _post(_shm(top.segment), form)
    assert r.status_code == 400 and started == []
    assert order == ["frame", "compare"]
