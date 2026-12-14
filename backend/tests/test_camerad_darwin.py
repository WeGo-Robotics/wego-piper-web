"""camerad 의 macOS 길 — AVFoundation 으로 찾고 OpenCV AVFoundation 백엔드로 연다 (feature/mac-host.md §4-3).

Linux 에서 돈다: AVFoundation·CoreMedia·OpenCV 는 가짜 모듈이다.

여기서 잠그는 것:

1. id 는 `avf:<uniqueID>` 이고, RealSense 는 목록에서 빠진다(rsd 몫)
2. OpenCV 순번은 `devicesWithMediaType:` 순서다 — **목록에서 뺀 RealSense 도 센다**(OpenCV 는 뺀 적이 없다)
3. 허브가 Mac 에서 찾기·열기·있나·모드를 AVFoundation 으로 하고, 나머지(컨트롤)는 빈 목록이다
"""

import sys
from types import ModuleType, SimpleNamespace

import pytest

pytest.importorskip("piper_cam")


class _Range:
    def __init__(self, fps):
        self._fps = fps

    def maxFrameRate(self):
        return self._fps


class _Format:
    def __init__(self, w, h, fps, fcc):
        self.desc = (w, h, fcc)
        self._fps = fps

    def formatDescription(self):
        return self.desc

    def videoSupportedFrameRateRanges(self):
        return [_Range(self._fps)]


class _Dev:
    def __init__(self, uid, name, formats=()):
        self._uid, self._name, self._formats = uid, name, list(formats)

    def uniqueID(self):
        return self._uid

    def localizedName(self):
        return self._name

    def formats(self):
        return self._formats


@pytest.fixture
def fake_avf(monkeypatch):
    """`devicesWithMediaType:` 이 RealSense 깊이 노드를 C922 **앞에** 돌려주는 Mac."""
    rs = _Dev("0x2210000080860b07", "Intel(R) RealSense(TM) Depth Camera 435 RGB Module Depth")
    c922 = _Dev("0x2143000046d085c", "C922 Pro Stream Webcam", [
        _Format(1920, 1080, 30.0, "420v"), _Format(1920, 1080, 5.0, "yuvs"),
        _Format(640, 480, 30.0, "420v"), _Format(640, 480, 24.0, "420v"),   # 같은 모드 둘 — 큰 fps 만
    ])
    state = SimpleNamespace(devices=[rs, c922])

    av = ModuleType("AVFoundation")
    av.AVMediaTypeVideo = "vide"
    av.AVCaptureDevice = SimpleNamespace(
        devicesWithMediaType_=lambda t: list(state.devices) if t == "vide" else [],
        deviceWithUniqueID_=lambda uid: next((d for d in state.devices if d.uniqueID() == uid), None))
    cm = ModuleType("CoreMedia")
    cm.CMVideoFormatDescriptionGetDimensions = lambda desc: SimpleNamespace(width=desc[0], height=desc[1])
    cm.CMFormatDescriptionGetMediaSubType = lambda desc: int.from_bytes(desc[2].encode(), "big")
    monkeypatch.setitem(sys.modules, "AVFoundation", av)
    monkeypatch.setitem(sys.modules, "CoreMedia", cm)
    return state


def test_scan_lists_the_webcam_by_unique_id_and_leaves_realsense_to_rsd(fake_avf):
    from piper_cam import avf

    assert avf.scan_cameras() == [{"id": "avf:0x2143000046d085c", "name": "C922 Pro Stream Webcam", "usb_port": ""}]


def test_opencv_index_counts_the_realsense_that_scan_leaves_out(fake_avf):
    """OpenCV 는 RealSense 를 빼지 않고 센다 — 우리 목록의 순번을 쓰면 C922 대신 깊이 노드를 연다."""
    from piper_cam import avf

    assert avf.opencv_index("avf:0x2143000046d085c") == 1
    assert avf.opencv_index("avf:없는것") is None
    assert avf.opencv_index("/dev/video0") is None


def test_modes_keep_the_best_fps_per_size_and_format(fake_avf):
    from piper_cam import avf

    assert avf.list_modes("avf:0x2143000046d085c") == [
        {"width": 640, "height": 480, "fps": 30, "fourcc": "420v"},
        {"width": 1920, "height": 1080, "fps": 30, "fourcc": "420v"},
        {"width": 1920, "height": 1080, "fps": 5, "fourcc": "yuvs"},
    ]
    assert avf.list_modes("avf:없는것") == []


def test_present_follows_the_device_list(fake_avf):
    from piper_cam import avf

    assert avf.present("avf:0x2143000046d085c")
    fake_avf.devices = fake_avf.devices[:1]
    assert not avf.present("avf:0x2143000046d085c")


@pytest.fixture
def mac_hub(fake_avf, monkeypatch):
    from piper_cam import avf, hub

    monkeypatch.setattr(hub, "_MAC", True)
    monkeypatch.setattr(hub, "avf", avf, raising=False)
    return hub


def test_mac_hub_finds_opens_and_describes_through_avfoundation(mac_hub, monkeypatch):
    opened = []

    class _Cap:
        def __init__(self, index, backend):
            opened.append((index, backend))

        def isOpened(self):
            return True

        def set(self, *a):
            return True

        def read(self):
            return False, None

        def release(self):
            pass

    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(
        VideoCapture=_Cap, CAP_AVFOUNDATION=1200, CAP_V4L2=200,
        CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4, CAP_PROP_FPS=5, CAP_PROP_FOURCC=6))
    h = mac_hub.V4l2Hub()
    assert [d["id"] for d in h.scan()] == ["avf:0x2143000046d085c"]
    cam = h._cam("avf:0x2143000046d085c")
    assert cam is not None, "avf: id 로 카메라를 못 만든다"
    cam._open()
    assert opened == [(1, 1200)], "AVFoundation 백엔드로, devicesWithMediaType 순번으로 열어야 한다"
    assert [m["fourcc"] for m in h.modes("avf:0x2143000046d085c")] == ["420v", "420v", "yuvs"]
    assert h.list_controls("avf:0x2143000046d085c") == [], "AVFoundation 은 외부 UVC 컨트롤을 안 준다"
    assert mac_hub._present("avf:0x2143000046d085c")


def test_linux_hub_still_uses_v4l2(monkeypatch):
    from piper_cam import hub, v4l2

    monkeypatch.setattr(v4l2, "scan_cameras", lambda: [{"id": "/dev/video0", "name": "x", "usb_port": ""}])
    assert not hub._MAC
    assert [d["id"] for d in hub.V4l2Hub().scan()] == ["/dev/video0"]
    assert hub._present("/dev/null") and not hub._present("/dev/없는것")


@pytest.fixture
def fake_runloop(fake_avf, monkeypatch):
    """런루프를 돌려야만 장치 변화가 목록에 반영되는 Mac — 뽑고 다시 꽂은 알림이 쌓여 있다."""
    cf = ModuleType("CoreFoundation")
    cf.kCFRunLoopDefaultMode = "kCFRunLoopDefaultMode"
    cf.kCFRunLoopRunHandledSource = 4
    pending = []
    calls = []

    def run(mode, secs, once):
        calls.append(mode)
        if pending:
            pending.pop(0)()
            return 4
        return 3          # kCFRunLoopRunTimedOut

    cf.CFRunLoopRunInMode = run
    monkeypatch.setitem(sys.modules, "CoreFoundation", cf)
    return SimpleNamespace(pending=pending, calls=calls)


def test_a_replugged_camera_is_seen_only_after_the_runloop_turns(fake_avf, fake_runloop):
    """**회귀 (실측 2026-11-16, C922)** — 사흘 돈 camerad 가 뽑았다 다시 꽂은 카메라를 `Cannot open`. 런루프를 안 돌리는
    프로세스의 AVFoundation 목록은 뜰 때 그대로다. 찾기·열기 순번을 묻기 전에 쌓인 알림을 다 처리한다."""
    from piper_cam import avf

    c922 = fake_avf.devices[1]
    fake_avf.devices = fake_avf.devices[:1]                     # 뽑혔다 — 아직 알림 전이라 목록엔 반영 안 됐다고 치자
    fake_runloop.pending += [lambda: None, lambda: fake_avf.devices.append(c922)]   # 알림 둘: 빠짐, 다시 꽂힘
    assert avf.opencv_index("avf:0x2143000046d085c") == 1, "쌓인 알림을 다 처리하지 않고 순번을 셌다"
    assert fake_runloop.pending == []


def test_the_runloop_turns_only_on_the_main_thread(fake_runloop):
    """읽기 스레드에서 메인 런루프를 돌리면 안 된다 — 메인이 아닌 스레드에서는 아무것도 안 한다."""
    import threading

    from piper_cam import avf

    t = threading.Thread(target=avf.pump)
    t.start()
    t.join()
    assert fake_runloop.calls == []
    avf.pump()
    assert fake_runloop.calls == ["kCFRunLoopDefaultMode"]


def test_camerad_turns_the_runloop_every_request_loop():
    """camerad 의 요청 루프(1초)가 macOS 에서 런루프를 돌린다 — 아무도 찾기를 안 불러도 목록이 따라간다
    (도는 카메라의 `_present` 가 그 목록을 본다)."""
    import ast
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "daemons" / "camerad.py").read_text()
    serve = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "serve")
    loop = next(n for n in ast.walk(serve) if isinstance(n, ast.While))
    assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_pump"
               for n in ast.walk(loop)), "요청 루프가 런루프를 안 돌린다"
    assert "from piper_cam.avf import pump as _pump" in src



def test_gateway_sends_an_unregistered_mac_webcam_to_camerad():
    """등록 전 카메라는 id 모양으로 데몬을 고른다 — `avf:` 가 빠지면 Mac 웹캠의 미리보기·probe 가 갈 데가 없다."""
    from app.services.camera_manager import camera_manager
    from app.services.v4l2_client import v4l2_hub

    assert camera_manager._hub_for_id("avf:0x2143000046d085c") is v4l2_hub
    assert camera_manager._hub_for_id("/dev/video0") is v4l2_hub
    assert camera_manager._hub_for_id("모르는것") is None
