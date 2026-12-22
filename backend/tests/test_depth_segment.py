"""깊이 원본 세그먼트 `piper.depth.*` — 거리를 재는 소비자(Elbowroom)의 계약.

화면·정책용 깊이는 150~1200mm 를 0~254 로 편 8비트라 거리를 못 잰다. rsd 가 원본(uint16)과 렌즈 값을 따로 낸다.
실물 없이 가짜 파이프라인으로 rsd 의 읽기 루프를 돌린다.
"""

import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

pytest.importorskip("piper_shm")
pytest.importorskip("piper_rs")
from piper_cam.fit import fit_intrinsics  # noqa: E402
from piper_rs import hub, publish  # noqa: E402
from piper_shm import DepthReader, DepthWriter, SegmentError, Subscriber, depth, list_segments  # noqa: E402
from piper_shm import segment as S  # noqa: E402

META = {"width": 8, "height": 4, "units_m": 0.001, "color": None}


@pytest.fixture(autouse=True)
def shm(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "SHM_DIR", tmp_path)
    S.clear_segment_names()
    yield tmp_path
    publish.stop_all()
    S.clear_segment_names()


def _d(v, w=8, h=4):
    return np.full((h, w), v, np.uint16)


def test_distances_arrive_as_the_camera_gave_them():
    w = DepthWriter("top", META)
    r = DepthReader("top")
    assert r.read() is None
    a = np.arange(32, dtype=np.uint16).reshape(4, 8) * 2000          # 62m 까지 — 8비트로는 못 싣는 값
    w.publish(a, wall_ns=123)
    got, seq, wall = r.read_new(0.1)
    assert (got == a).all() and got.dtype == np.uint16 and (seq, wall) == (1, 123) and r.meta == META
    assert r.read_new(0.01) is None, "같은 프레임을 새것이라고 했다"
    with pytest.raises(ValueError):
        w.publish(a.astype(np.uint8))


def test_it_is_not_a_camera():
    """카메라 목록·감시·LeRobot 플러그인은 3채널 uint8 을 믿는다 — 눈에 띄면 안 된다."""
    DepthWriter("top", META)
    assert list_segments() == [] and depth.list_segments() == ["top"]


def test_an_old_file_is_replaced_not_resized():
    """제자리에서 줄이면 읽던 프로세스가 SIGBUS 로 죽는다."""
    DepthWriter("top", META).publish(_d(7))
    r = DepthReader("top")
    r.read()
    DepthWriter("top", {**META, "width": 2, "height": 2})
    assert r.orphaned and (r.read()[0] == 7).all()
    t0 = time.monotonic()
    assert r.read_new(5) is None and time.monotonic() - t0 < 1, "갈아 끼운 세그먼트에서 새 프레임을 기다렸다"
    assert DepthReader("top").shape == (2, 2)


def test_leftovers_of_a_dead_publisher_are_found(monkeypatch):
    DepthWriter("top", META)
    assert depth.dead_segments() == []
    monkeypatch.setattr(S, "pid_alive", lambda pid: False)
    assert depth.dead_segments() == ["top"]


def test_reading_only_the_raw_depth_keeps_the_stream_open():
    """유휴 자동 종료는 `piper.cam.*` 의 읽는 곳만 봤다 — 원본만 읽는 소비자가 있으면 쓰는 중이다."""
    from piper_cam.idle import IdleReaper

    publish.publish_frame("rs:S:depth", np.zeros((4, 8, 3), np.uint8))
    publish.publish_depth("rs:S:depth", _d(1), META, 1)
    now = [0.0]
    r = IdleReaper(clock=lambda: now[0])
    r.set_idle("rs:S:depth", 30)
    peek = DepthReader("rs_S_depth", observer=True)
    reader = DepthReader("rs_S_depth")
    now[0] = 100
    assert r.tick(lambda c: None, S.segment_for_camera) == []
    reader.close()
    now[0] = 200
    assert r.tick(lambda c: None, S.segment_for_camera) == [("rs:S:depth", 30)], "들여다보기만 하는 읽기에 붙들렸다"
    peek.close()


# ── rsd 의 읽기 루프 ──


class _Lens:
    def __init__(self, w, h, f):
        self.width, self.height, self.fx, self.fy = w, h, f, f
        self.ppx, self.ppy, self.model, self.coeffs = w / 2 - .5, h / 2 - .5, "distortion.none", [0.0] * 5


class _Pipe:
    """컬러(64x48) · 깊이(80x40) 를 내는 가짜 파이프라인."""

    def __init__(self, streams=("color", "depth"), lens_fails=False):
        self.streams, self.lens_fails = streams, lens_fails
        self.age_s = 0.03
        self.domain = "global"

    def get_active_profile(self):
        def stream(kind):
            if self.lens_fails or kind not in self.streams:
                raise RuntimeError("no stream")
            lens = _Lens(64, 48, 60.0) if kind == "color" else _Lens(80, 40, 50.0)
            # z 로 90° — librealsense 는 열 우선이라 (0,1,0, -1,0,0, 0,0,1)
            ext = NS(rotation=[0, 1, 0, -1, 0, 0, 0, 0, 1], translation=[0.015, 0.0, 0.0])
            v = NS(get_intrinsics=lambda: lens, get_extrinsics_to=lambda o: ext)
            return NS(as_video_stream_profile=lambda: v)
        return NS(get_stream=stream)

    def try_wait_for_frames(self, timeout_ms=0):
        time.sleep(0.005)
        t = (time.time() - self.age_s) * 1000
        d = NS(get_data=lambda: _d(4321, 80, 40), get_timestamp=lambda: t, get_frame_timestamp_domain=lambda: self.domain)
        c = NS(get_data=lambda: np.full((48, 64, 3), 9, np.uint8), get_profile=lambda: NS(format=lambda: "bgr8"))
        return True, NS(get_depth_frame=lambda: d, get_color_frame=lambda: c)

    def stop(self):
        pass


@pytest.fixture
def running(monkeypatch):
    monkeypatch.setattr(hub, "rs", NS(stream=NS(color="color", depth="depth", infrared="ir"),
                                      timestamp_domain=NS(hardware_clock="hw")), raising=False)
    monkeypatch.setattr(hub, "to_bgr", lambda img, fmt: img)
    monkeypatch.setattr(hub._RSDevice, "_device_present", lambda self: True)
    devs = []

    def start(pipe, active=("color", "depth")):
        dev = hub._RSDevice("S", "Intel RealSense D405", "", {"color", "depth"})
        dev._pipeline, dev._active, dev.depth_units_m = pipe, set(active), 0.0001
        dev._running_profile = {"depth": (80, 40, 30)}
        dev._calib = dev._read_calib(pipe)
        dev._start_thread()
        devs.append(dev)
        return dev
    yield start
    for d in devs:
        d._stop_pipeline()


def _open(name="rs_S_depth", timeout=2.0):
    end = time.monotonic() + timeout
    while True:
        try:
            return DepthReader(name)
        except SegmentError:
            if time.monotonic() > end:
                raise
            time.sleep(0.01)


def test_rsd_publishes_the_raw_depth_with_its_lenses(running):
    running(_Pipe())
    r = _open()
    a, _, wall = r.read_new(1)
    assert a.shape == (40, 80) and (a == 4321).all()
    assert 0.02 < time.time() - wall / 1e9 < 0.5, "찍힌 시각이 아니라 받은 시각을 실었다"
    m = r.meta
    assert (m["units_m"], m["serial"], m["device"], m["fps"]) == (0.0001, "S", "Intel RealSense D405", 30)
    assert (m["fx"], m["cx"], m["cy"]) == (50.0, 39.5, 19.5)
    c = m["color"]
    assert c["segment"] == "rs_S_color" and c["fx"] == 60.0
    assert c["T_depth_color"] == [[0, -1, 0, 0.015], [1, 0, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    # 화면·정책용 깊이는 그대로다
    old = Subscriber("rs_S_depth", observer=True)
    assert old.shape == (40, 80, 3) and old.read()[0].dtype == np.uint8


def test_a_shrunken_colour_brings_its_own_lens_and_a_rename_is_followed(running):
    dev = running(_Pipe())
    r = _open()
    dev._output["color"] = (32, 24)
    publish.rename("rs:S:color", "front")
    end = time.monotonic() + 2
    while time.monotonic() < end and not (r.meta["color"]["segment"] == "front" and r.meta["color"]["width"] == 32):
        if r.orphaned:
            r = _open()
        time.sleep(0.01)
    c = r.meta["color"]
    assert (c["segment"], c["width"], c["fx"]) == ("front", 32, 30.0)
    assert c["cx"] == 15.5, "반으로 줄인 화면의 가운데는 (32-1)/2 다"
    assert fit_intrinsics({"width": 64, "height": 48, "fx": 1, "fy": 1, "cx": 32, "cy": 24}, (32, 24))["cx"] == 16


def test_without_a_lens_there_is_no_raw_depth_but_the_picture_goes_on(running):
    """렌즈를 모르는 깊이는 쓸모가 없다 — 지어내지 않는다. 화면은 그대로 나와야 한다."""
    running(_Pipe(lens_fails=True))
    end = time.monotonic() + 2
    while time.monotonic() < end and "rs_S_depth" not in list_segments():
        time.sleep(0.01)
    assert "rs_S_depth" in list_segments() and depth.list_segments() == []


def test_a_colour_that_is_off_is_not_offered(running):
    running(_Pipe(streams=("depth",)), active=("depth",))
    assert _open().meta["color"] is None


def test_stopping_never_leaves_a_frozen_depth(running):
    """스트림을 다시 세울 때 카메라 세그먼트는 남기지만(소비자가 죽지 않게) 깊이 원본은 지운다."""
    dev = running(_Pipe())
    _open()
    dev._stop_pipeline(unlink_segments=False)
    assert depth.list_segments() == [] and "rs_S_depth" in list_segments()


@pytest.mark.parametrize("domain, age", [("hw", 0.03), ("global", 30.0), ("global", -5.0)])
def test_a_clock_we_cannot_use_falls_back_to_now(running, domain, age):
    p = _Pipe()
    p.domain, p.age_s = domain, age
    running(p)
    assert abs(time.time_ns() - _open().read_new(1)[2]) < 0.3e9
