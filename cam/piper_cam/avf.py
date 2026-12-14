"""macOS 카메라 — AVFoundation 으로 찾고 OpenCV(`CAP_AVFOUNDATION`)로 연다 (feature/mac-host.md §4-3).

Linux 의 `v4l2.py` 자리다. 카메라 id 는 `avf:<uniqueID>` — `/dev/videoN` 과 달리 재열거로 안 바뀐다
(uniqueID 에 USB 위치가 들어 있어 **같은 포트**에 다시 꽂으면 같다. 실측 C922: `0x2143000046d085c`).

⚠ **OpenCV 는 장치를 순번으로 연다.** 설치된 OpenCV(5.0, macOS 휠)의 AVFoundation 백엔드는
  `devicesWithMediaType:(video)` 순서로 센다(바이너리의 셀렉터 문자열로 확인 2026-11-13 — DiscoverySession 은
  없다). 같은 API 로 세어 uniqueID → 순번을 맞춘다. DiscoverySession 순서와는 다를 수 있다.
⚠ 권한(TCC) 없이도 열거·포맷은 읽힌다. 프레임은 권한을 받은 실행기(PiperCamera.app)의 자식이어야 나온다.
⚠ 노출·화이트밸런스 같은 UVC 컨트롤은 AVFoundation 이 외부 카메라에 안 준다 — 컨트롤 목록은 비어 있다
  (`v4l2.v4l2_list_controls` 가 `/dev/video` 가 아닌 id 에 빈 목록을 돌려준다).
"""

import logging
import threading
from contextlib import contextmanager

logger = logging.getLogger(__name__)

PREFIX = "avf:"


@contextmanager
def _pool():
    """AVFoundation 객체는 autorelease 다 — 읽기 스레드처럼 오래 도는 스레드에서 부르면 풀이 없어 샌다."""
    try:
        import objc

        with objc.autorelease_pool():
            yield
    except ImportError:
        yield


def pump() -> None:
    """메인 런루프를 돌려 쌓인 일을 처리한다 — AVFoundation 의 장치 연결·분리 알림이 여기로 온다.

    ⚠ **안 돌리면 장치 목록이 프로세스가 뜰 때 그대로다.** 실측(2026-11-16, C922): 런루프를 안 돌린 프로세스는 뽑고
      다시 꽂아도 끝까지 "연결됨" 이었고, 사흘 돈 camerad 는 다시 꽂은 카메라를 `Cannot open` — 재시작해야 열렸다.
      돌린 프로세스는 뽑은 순간 목록에서 빠지고 꽂은 순간 다시 보였다. OpenCV 도 같은 프로세스의 목록으로 연다.
    메인 스레드에서만 뜻이 있다 — 다른 스레드에서 부르면 아무것도 안 한다. camerad 는 요청 루프(1초)와 찾기·열기 앞에서 부른다.
    """
    if threading.current_thread() is not threading.main_thread():
        return
    try:
        from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode, kCFRunLoopRunHandledSource

        with _pool():
            for _ in range(20):          # 쌓인 알림을 다 — 하나 처리할 때마다 돌아온다
                if CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.0, True) != kCFRunLoopRunHandledSource:
                    break
    except Exception as exc:
        logger.debug("런루프 실패: %s", exc)


def _video_devices() -> list:
    import AVFoundation as AV

    return list(AV.AVCaptureDevice.devicesWithMediaType_(AV.AVMediaTypeVideo) or [])


def _uid(cam_id: str) -> str | None:
    return cam_id[len(PREFIX):] if isinstance(cam_id, str) and cam_id.startswith(PREFIX) else None


def scan_cameras() -> list[dict]:
    """`[{id, name, usb_port}]` — v4l2 `scan_cameras` 와 같은 모양. RealSense 는 뺀다(rsd 몫)."""
    out: list[dict] = []
    pump()
    try:
        with _pool():
            for d in _video_devices():
                name = str(d.localizedName())
                # ⚠ RealSense 는 무조건 건너뛴다 — rsd 가 그 장치를 독점한다(v4l2 `_scan_one` 과 같은 규칙).
                #   AVFoundation 에는 깊이 노드("… RGB Module Depth")로 보인다(실측 2026-11-04).
                if "realsense" in name.lower():
                    continue
                out.append({"id": PREFIX + str(d.uniqueID()), "name": name, "usb_port": ""})
    except Exception as exc:
        logger.warning("AVFoundation 장치 열거 실패: %s", exc)
    return out


def opencv_index(cam_id: str) -> int | None:
    """OpenCV `VideoCapture(index, CAP_AVFOUNDATION)` 의 순번. 없으면 None."""
    uid = _uid(cam_id)
    if uid is None:
        return None
    pump()
    with _pool():
        for i, d in enumerate(_video_devices()):
            if str(d.uniqueID()) == uid:
                return i
    return None


def present(cam_id: str) -> bool:
    uid = _uid(cam_id)
    if uid is None:
        return False
    try:
        import AVFoundation as AV

        with _pool():
            return AV.AVCaptureDevice.deviceWithUniqueID_(uid) is not None
    except Exception:
        # 모르면 있다고 본다 — 뽑힌 것은 읽기 실패(`_FAIL_GRACE_S`)가 잡는다
        return True


def list_modes(cam_id: str) -> list[dict]:
    """`[{width, height, fps, fourcc}]` — v4l2 `list_modes` 와 같은 모양. fourcc 는 AVFoundation 의 하위 형식이다.

    `420v` 는 macOS 가 MJPG 를 풀어 준 것이라 고해상도에서도 fps 가 나오고(C922 1080p@30), `yuvs` 는 비압축이다(1080p@5).
    """
    uid = _uid(cam_id)
    if uid is None:
        return []
    try:
        import AVFoundation as AV
        import CoreMedia as CM

        best: dict[tuple[int, int, str], int] = {}
        with _pool():
            d = AV.AVCaptureDevice.deviceWithUniqueID_(uid)
            if d is None:
                return []
            for f in d.formats():
                desc = f.formatDescription()
                dim = CM.CMVideoFormatDescriptionGetDimensions(desc)
                fcc = int(CM.CMFormatDescriptionGetMediaSubType(desc)).to_bytes(4, "big").decode("ascii", "replace")
                fps = max((float(r.maxFrameRate()) for r in f.videoSupportedFrameRateRanges()), default=0.0)
                key = (int(dim.width), int(dim.height), fcc)
                best[key] = max(best.get(key, 0), int(round(fps)))
        return [{"width": w, "height": h, "fps": fps, "fourcc": fcc} for (w, h, fcc), fps in sorted(best.items())]
    except Exception as exc:
        logger.warning("모드 열거 실패 (%s): %s", cam_id, exc)
        return []
