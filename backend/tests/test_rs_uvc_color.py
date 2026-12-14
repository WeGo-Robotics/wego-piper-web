"""macOS 의 RealSense 컬러 경로 — librealsense 없이 UVC 로 컬러만 (`piper_rs.uvc_color`, feature/mac-host.md §4-4).

왜: macOS 의 `UVCAssistant` 가 깊이 쪽 인터페이스를 집어 가 librealsense 의 시작이 선착순이 됐다. 커널이 rsd 의
0번 열기를 거절한 회차는 모두 실패했다(실측 2026-12-01, 7번 중 6번). 컬러 기능만 직접 열자 첫 시도에 30.08fps
(실측 2026-12-04). 여기서 잠그는 것:

1. 서술자에서 **컬러 기능만** 고른다 — 깊이 쪽(0·1·2번)은 건드리지 않는다
2. 페이로드 → 온전한 프레임만 (모자라거나 오류 비트가 선 것은 버린다)
3. 이 길에서는 **librealsense 를 한 번도 부르지 않는다** — 부르는 순간 macOS 와 다툰다
4. 허브의 연결 수명·끊김 판정은 그대로 쓴다
"""

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

_CFG = (Path(__file__).parent / "fixtures" / "d435_config_descriptor.bin").read_bytes()


# ── 서술자 ──


def test_picks_the_color_function_of_a_real_d435():
    """실물 D435 의 설정 서술자(2026-12-04, Mac 에서 읽음). 컬러는 3·4번, UVC 1.5 의 프레임 기반 YUY2 다."""
    from piper_rs.uvc_color import parse_color_function

    fn = parse_color_function(_CFG)
    assert (fn.vc, fn.vs, fn.ep, fn.bcd, fn.probe_len) == (3, 4, 0x84, 0x150, 48)
    assert fn.modes[(640, 480, 30)] == (1, 5, 333333)
    assert {(1280, 720, 30), (1920, 1080, 30), (640, 480, 60)} <= set(fn.modes)
    assert {fmt for fmt, _, _ in fn.modes.values()} == {1}, "YUY2 가 아닌 형식(RW16)의 프레임까지 셌다"


def test_a_device_without_a_yuy2_function_has_no_color():
    """깊이 기능(Z16·Y8·UYVY)만 남기면 고를 것이 없다 — 깊이 쪽을 컬러로 잘못 열면 macOS 와 다툰다."""
    from piper_rs.uvc_color import parse_color_function

    cut = _CFG.index(bytes((0x08, 0x0B, 0x03)))          # 컬러 기능의 IAD(첫 인터페이스 3) 앞에서 자른다
    assert parse_color_function(_CFG[:cut]) is None
    assert parse_color_function(b"") is None


# ── 프레임 조립 ──


def _payload(body: bytes, fid: int, eof: bool, err: bool = False) -> bytes:
    info = 0x80 | fid | (0x02 if eof else 0) | (0x40 if err else 0)
    return bytes((12, info)) + bytes(10) + body


def test_assembles_only_whole_frames():
    from piper_rs.uvc_color import FrameAssembler

    a = FrameAssembler(8)
    assert a.push(_payload(b"ABCDEFGH", 0, True)) == b"ABCDEFGH", "한 페이로드 = 한 프레임"
    assert a.push(_payload(b"ABCD", 1, False)) is None
    assert a.push(_payload(b"EFGH", 1, True)) == b"ABCDEFGH", "나뉜 페이로드를 잇는다"
    assert a.push(_payload(b"ABC", 0, True)) is None, "모자란 프레임을 냈다"
    assert a.push(_payload(b"ABCDEFGH", 1, True, err=True)) is None, "오류 비트가 선 프레임을 냈다"
    assert a.push(_payload(b"ABCD", 0, False)) is None
    assert a.push(_payload(b"ABCDEFGH", 1, True)) == b"ABCDEFGH", "끝 표시 없이 바뀐 프레임의 앞 조각이 섞였다"
    assert a.dropped == 3


def test_assembles_from_the_buffer_libusb_writes_into():
    """**회귀 (실측 2026-12-04, Mac)** — ctypes 배열의 memoryview 는 형식이 `<B` 라 조립기가 첫 바이트에서 죽었다.
    가짜 페이로드(bytes)로만 시험해서 몰랐다. libusb 가 채우는 그 버퍼로 돌린다."""
    import ctypes

    from piper_rs.uvc_color import FrameAssembler, payload_buffer

    raw, cbuf = payload_buffer(64)
    data = _payload(b"ABCDEFGH", 0, True)
    ctypes.memmove(cbuf, data, len(data))                 # libusb_bulk_transfer 가 하는 일
    assert FrameAssembler(8).push(memoryview(raw)[:len(data)]) == b"ABCDEFGH"


def test_converts_yuyv_to_bgr():
    from piper_rs.uvc_color import yuyv_to_bgr

    grey = bytes([128, 128] * 4 * 2)                     # Y=128, U=V=128 → 회색
    out = yuyv_to_bgr(grey, 4, 2)
    assert out.shape == (2, 4, 3) and abs(int(out.mean()) - 128) <= 2


# ── 허브 ──


class _Stream:
    """`uvc_color.ColorStream` 대역. `script` 가 열 때마다의 결과를 정한다."""

    log = None

    def __init__(self, found, mode):
        what = self.log.script.pop(0) if self.log.script else "frames"
        if what == "gone_on_open":
            from piper_rs.uvc_color import DeviceGone

            raise DeviceGone("장치가 목록에 없습니다")
        self.mode, self.what, self.stopped = mode, what, False
        self.log.opened.append(mode)
        self.log.streams.append(self)

    def read(self, timeout_ms=1000):
        time.sleep(0.005)
        if self.stopped:
            from piper_rs.uvc_color import UVCError

            raise UVCError("닫힌 스트림입니다")
        if self.what == "silent":
            return None
        if self.what == "gone" and self.log.reads >= 3:
            from piper_rs.uvc_color import DeviceGone

            raise DeviceGone("읽는 중 장치가 사라졌습니다")
        self.log.reads += 1
        return np.zeros((self.mode[1], self.mode[0], 3), np.uint8)

    def stop(self):
        self.stopped = True

    def stats(self):
        return "페이로드 0개"


@pytest.fixture
def mac(monkeypatch):
    """macOS 의 허브 — USB 목록엔 실물 서술자의 D435 하나. librealsense 를 부르면 실패한다."""
    from piper_rs import hub, publish, uvc_color

    log = SimpleNamespace(script=[], opened=[], streams=[], reads=0, published=[], closed=[], rs_calls=[])

    def _no_rs(*a, **k):
        log.rs_calls.append(a)
        raise AssertionError("macOS 컬러 경로가 librealsense 를 불렀다")

    monkeypatch.setattr(hub.sys, "platform", "darwin")
    monkeypatch.delenv("PIPER_RS_BACKEND", raising=False)
    monkeypatch.setattr(hub, "_context", _no_rs)
    monkeypatch.setattr(hub, "_new_pipeline", _no_rs)
    found = uvc_color.Found(key=(2, "1.4", 8), serial="419743020620",
                            product="Intel(R) RealSense(TM) Depth Camera 435", port="2-1.4", mbps=5000,
                            function=uvc_color.parse_color_function(_CFG))
    log.found = [found]
    monkeypatch.setattr(uvc_color, "list_devices", lambda: list(log.found))
    _Stream.log = log
    monkeypatch.setattr(uvc_color, "ColorStream", _Stream)
    monkeypatch.setattr(publish, "publish_frame", lambda cam_id, frame: log.published.append((cam_id, frame.shape)))
    monkeypatch.setattr(publish, "stop", lambda cam_id, unlink_segment=True: log.closed.append(cam_id))
    monkeypatch.setattr(hub._RSDevice, "_segments_alive", lambda self, streams: True)
    log.hub = hub.RealSenseHub()
    return log


def _wait(cond, s=2.0):
    end = time.time() + s
    while time.time() < end and not cond():
        time.sleep(0.01)
    return cond()


def test_macos_offers_only_color_under_the_usb_serial(mac):
    """깊이·IR 은 못 연다 — 목록에 내면 고를 수 있는 것처럼 보인다. 시리얼은 USB 시리얼이다."""
    entries = mac.hub.scan()
    assert [(e["id"], e["name"], e["stream_type"], e["usb_speed_mbps"]) for e in entries] == \
        [("rs:419743020620:color", "D435 Color", "color", 5000)]
    assert mac.hub.modes("rs:419743020620:color")[0] == {"width": 320, "height": 180, "fps": 6}


def test_macos_streams_color_and_lets_go(mac):
    h = mac.hub
    h.scan()
    assert h.connect("rs:419743020620:color", 640, 480, 30) == (True, "OK")
    assert mac.opened == [(640, 480, 30)]
    assert _wait(lambda: len(mac.published) >= 3), "프레임을 발행하지 않는다"
    assert mac.published[0] == ("rs:419743020620:color", (480, 640, 3))
    assert h.info("rs:419743020620:color")["fps"] == 30
    h.disconnect("rs:419743020620:color")
    assert mac.streams[0].stopped, "끊어도 인터페이스를 놓지 않았다"
    assert mac.closed == ["rs:419743020620:color"]
    assert not mac.rs_calls


def test_macos_opens_a_sensible_mode_when_none_is_asked(mac):
    """요청 없는 연결(프리뷰·스캔 썸네일)은 장치의 첫 모드(320×180@6)가 아니라 1280×720@30 으로 연다."""
    mac.hub.scan()
    ok, _ = mac.hub.connect("rs:419743020620:color")
    assert ok and mac.opened == [(1280, 720, 30)]
    mac.hub.disconnect("rs:419743020620:color")


def test_macos_retries_a_start_without_frames_then_gives_up_on_a_gone_device(mac):
    h = mac.hub
    h.scan()
    mac.script[:] = ["silent", "frames"]
    assert h.connect("rs:419743020620:color", 640, 480, 30)[0]
    assert len(mac.opened) == 2 and mac.streams[0].stopped, "프레임 없는 첫 시작을 놓지 않고 다시 열었다"
    h.disconnect("rs:419743020620:color")

    mac.script[:] = ["gone_on_open", "frames"]
    assert not h.connect("rs:419743020620:color", 640, 480, 30)[0]
    assert len(mac.opened) == 2, "사라진 장치를 또 열려 했다"


def test_macos_declares_a_camera_lost_when_it_is_unplugged(mac):
    """뽑으면 읽기가 `DeviceGone` — 발행을 끊고 lost() 에 올린다. 게이트웨이는 그걸 보고 화면에서 내린다."""
    h = mac.hub
    h.scan()
    mac.script[:] = ["gone"]
    assert h.connect("rs:419743020620:color", 640, 480, 30)[0]
    assert _wait(lambda: h.lost()), "뽑힌 카메라를 잃어버림으로 판정하지 않았다"
    assert h.lost()[0]["id"] == "rs:419743020620:color"
    assert mac.streams[0].stopped and "rs:419743020620:color" in mac.closed

    mac.found[0] = SimpleNamespace(**{**vars(mac.found[0]), "key": (2, "1.4", 9)})   # 다시 꽂으면 자리가 바뀐다
    h.scan()
    assert not h.lost(), "다시 보이는데 잃어버림을 안 지웠다"
    assert h._device("419743020620").found.key == (2, "1.4", 9), "다음 열기가 옛 자리로 간다"


def test_macos_color_path_has_no_controls_and_never_asks_librealsense(mac):
    """컨트롤·내부 파라미터·하드웨어 리셋은 librealsense 가 깊이 쪽 인터페이스로 하는 일이다 — 열면 macOS 와 다툰다."""
    h = mac.hub
    h.scan()
    cam = "rs:419743020620:color"
    assert h.list_controls(cam) == []
    assert h.set_control(cam, "exposure", 100) is False
    assert h.apply_controls(cam, {"exposure": 100}) == {}
    assert h.intrinsics(cam) is None
    ok, why = h.hardware_reset(cam)
    assert not ok and "다시 꽂" in why
    h.connect(cam, 640, 480, 30)
    assert h.calibrate_gray_card(cam)["ok"] is False
    h.disconnect(cam)
    assert not mac.rs_calls


def test_librealsense_path_stays_selectable_on_macos(mac, monkeypatch):
    """깊이가 꼭 필요하면 옛 길 — `PIPER_RS_BACKEND=librealsense`. 운에 맡기는 길이라 기본은 아니다."""
    from piper_rs import hub

    monkeypatch.setenv("PIPER_RS_BACKEND", "librealsense")
    assert not hub._use_uvc()
    monkeypatch.delenv("PIPER_RS_BACKEND")
    assert hub._use_uvc()
    monkeypatch.setattr(hub.sys, "platform", "linux")
    assert not hub._use_uvc(), "Linux 의 길을 바꿨다"


def test_model_name_from_the_usb_product_string():
    from piper_rs.hub import _uvc_model

    assert _uvc_model("Intel(R) RealSense(TM) Depth Camera 435") == "D435"
    assert _uvc_model("Intel(R) RealSense(TM) Depth Camera 435i") == "D435I"
    assert _uvc_model("") == "RealSense"
