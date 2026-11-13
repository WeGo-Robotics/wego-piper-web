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
