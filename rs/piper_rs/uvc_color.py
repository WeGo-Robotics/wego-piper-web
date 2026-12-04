"""RealSense 컬러를 librealsense 없이 UVC 로 직접 받는다 — **macOS 의 기본 길** (feature/mac-host.md §4-4).

왜 따로 두나: macOS 의 `UVCAssistant` 가 장치가 열거될 때마다 깊이 쪽 인터페이스(D435 의 0·1·2번)를 카메라로 집어
간다. librealsense 는 장치를 열 때 그 인터페이스가 필요해 시작이 선착순이 됐다 — 커널이 rsd 의 0번 열기를 거절한
회차는 모두 실패했다(실측 2026-12-01, 7번 중 6번). 컬러 기능(D435 의 3·4번)은 macOS 가 비워 둔다 → **그 둘만 연다.**

- 커널 드라이버를 떼지 않는다 — 떼면(capture) 장치 전체가 다시 열거되고 그 틈에 macOS 가 다시 집어 간다
- 장치 열기는 **root** 라야 된다 — 커널이 일반 사용자를 거절한다(`privileged/entitled client rejected: admin 0`).
  rsd 는 root 유닛이다. 일반 사용자로는 목록에 장치가 아예 안 나온다
- 컬러만이다. 깊이·IR·UVC 컨트롤·내부 파라미터는 없다. 컬러 기능이 따로 없는 모델(D405)은 못 쓴다
- 실측 2026-12-04 (root, D435, 640×480 YUY2): 첫 프레임 0.45초, 9.6초 288장 = 30.08fps, 간격 최대 33ms,
  그동안 `UVCAssistant` 는 같은 프로세스로 깊이 쪽만 쥐고 있었다

libusb 는 pyrealsense2 휠에 들어 있는 것을 쓴다(없으면 시스템 것). 이 모듈은 장치를 열거·열기만 하고 발행은 허브가 한다.
"""

from __future__ import annotations

import ctypes as C
import logging
import struct
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

VID_INTEL = 0x8086
_YUY2 = b"YUY2"

# libusb 오류 코드 (libusb.h)
_ERR_NO_DEVICE, _ERR_TIMEOUT, _ERR_PIPE = -4, -7, -9
# libusb_get_device_speed → Mbps
_SPEED_MBPS = {1: 1, 2: 12, 3: 480, 4: 5000, 5: 10000}


class UVCError(RuntimeError):
    """열기·협상·읽기 실패."""


class DeviceGone(UVCError):
    """장치가 USB 에서 사라졌다 — 다시 시도해도 소용없다."""


# ── 서술자 해석 (장치 없이 시험할 수 있게 순수 함수로) ──────────────────────────────────────


@dataclass(frozen=True)
class ColorFunction:
    """장치의 컬러 UVC 기능 — 제어(VC)·스트리밍(VS) 인터페이스와 YUY2 모드들."""
    vc: int
    vs: int
    ep: int | None              # bulk IN 끝점. 등시성(isochronous)이면 None — 지원하지 않는다
    bcd: int                    # bcdUVC — 협상(probe) 구조체 길이가 이것으로 정해진다
    modes: dict = field(default_factory=dict)   # (w, h, fps) → (format_index, frame_index, interval_100ns)

    @property
    def probe_len(self) -> int:
        return 48 if self.bcd >= 0x150 else 34 if self.bcd >= 0x110 else 26


def _fps(interval_100ns: int) -> int:
    return round(1e7 / interval_100ns) if interval_100ns else 0


def parse_color_function(cfg: bytes) -> ColorFunction | None:
    """설정 서술자 → YUY2 를 내는 스트리밍 인터페이스. 없으면 None.

    ⚠ YUY2 로 고른다 — D435 의 깊이 기능은 Z16·Y8·UYVY 등이라 겹치지 않는다(실측 서술자). 어느 VC 가 그 VS 를
      거느리는지는 VC 헤더의 `baInterfaceNr` 가 말한다. 비압축(0x04/0x05)과 UVC 1.5 의 프레임 기반(0x10/0x11)
      둘 다 읽는다 — D435 컬러는 프레임 기반이다.
    """
    i, itf, alt, sub_class = 0, None, 0, 0
    vc_of: dict[int, tuple[int, int]] = {}      # VS 인터페이스 → (VC 인터페이스, bcdUVC)
    yuy2_vs: int | None = None
    fmt_idx: int | None = None                  # 지금 읽는 YUY2 형식의 번호 (다른 형식 뒤면 None)
    modes: dict = {}
    ep: dict[int, int | None] = {}
    while i + 2 <= len(cfg):
        n, kind = cfg[i], cfg[i + 1]
        if n < 2:
            break
        x = cfg[i:i + n]
        if kind == 4 and n >= 9:                                    # 인터페이스
            itf, alt, sub_class, fmt_idx = x[2], x[3], x[6], None
        elif kind == 0x24 and itf is not None and n >= 3:           # 클래스 고유 (CS_INTERFACE)
            sub = x[2]
            if sub_class == 1 and sub == 0x01 and n >= 12:          # VC 헤더 — 거느리는 VS 번호들
                for k in range(min(x[11], n - 12)):
                    vc_of[x[12 + k]] = (itf, x[3] | x[4] << 8)
            elif sub_class == 2 and sub in (0x04, 0x10) and n >= 21:    # 형식: 비압축 · 프레임 기반
                fmt_idx = x[3] if x[5:9] == _YUY2 else None
                if fmt_idx is not None and yuy2_vs is None:
                    yuy2_vs = itf
            elif sub_class == 2 and sub in (0x06, 0x0A, 0x0C, 0x12):    # 그 밖의 형식(MJPEG 등)
                fmt_idx = None
            elif sub_class == 2 and sub in (0x05, 0x11) and fmt_idx is not None and itf == yuy2_vs and n >= 26:
                w, h = x[5] | x[6] << 8, x[7] | x[8] << 8
                cnt = x[25] if sub == 0x05 else x[21]
                default = struct.unpack("<I", x[21:25] if sub == 0x05 else x[17:21])[0]
                if cnt:
                    ivs = [struct.unpack("<I", x[26 + 4 * k:30 + 4 * k])[0] for k in range(cnt) if 30 + 4 * k <= n]
                else:                                               # 연속 — 최소 간격과 기본 간격만
                    ivs = [struct.unpack("<I", x[26:30])[0], default] if n >= 30 else [default]
                for iv in ivs:
                    if iv:
                        modes.setdefault((w, h, _fps(iv)), (fmt_idx, x[3], iv))
        elif kind == 5 and itf is not None and n >= 7 and x[2] & 0x80:   # IN 끝점
            if (x[3] & 3) == 2 and alt == 0:
                ep.setdefault(itf, x[2])
            elif (x[3] & 3) == 1:
                ep.setdefault(itf, None)                            # 등시성 — 지원하지 않는다
        i += n
    if yuy2_vs is None or not modes or yuy2_vs not in vc_of:
        return None
    vc, bcd = vc_of[yuy2_vs]
    return ColorFunction(vc=vc, vs=yuy2_vs, ep=ep.get(yuy2_vs), bcd=bcd, modes=modes)


class FrameAssembler:
    """UVC 페이로드(헤더 + 화소) → 온전한 프레임. 모자라거나 오류 비트가 선 프레임은 버린다."""

    def __init__(self, size: int) -> None:
        self.size = size
        self._buf = bytearray()
        self._fid: int | None = None
        self._bad = False
        self.dropped = 0

    def push(self, payload) -> bytes | None:
        mv = memoryview(payload)
        if len(mv) < 2:
            return None
        hl, info = mv[0], mv[1]
        if hl < 2 or hl > len(mv):
            self._reset(drop=bool(self._buf))
            return None
        fid = info & 0x01
        if self._fid is not None and fid != self._fid:          # 끝 표시 없이 다음 프레임이 시작됐다
            self._reset(drop=True)
        self._fid = fid
        if info & 0x40:                                          # 오류 비트
            self._bad = True
        body = mv[hl:]
        if info & 0x02 and not self._buf and len(body) == self.size and not self._bad:
            self._reset()
            return body.tobytes()                                # 한 페이로드 = 한 프레임 (bulk 의 보통 경우)
        self._buf += body
        if info & 0x02 or len(self._buf) >= self.size:
            done = bytes(self._buf) if len(self._buf) == self.size and not self._bad else None
            self._reset(drop=done is None)
            return done
        return None

    def _reset(self, drop: bool = False) -> None:
        if drop:
            self.dropped += 1
        self._buf = bytearray()
        self._fid = None
        self._bad = False


def yuyv_to_bgr(raw: bytes, w: int, h: int) -> np.ndarray:
    import cv2

    return cv2.cvtColor(np.frombuffer(raw, np.uint8).reshape(h, w, 2), cv2.COLOR_YUV2BGR_YUY2)


def payload_buffer(n: int):
    """`(bytearray, ctypes 배열)` — 같은 메모리. libusb 에는 ctypes 쪽을, 조립기에는 bytearray 를 준다.

    ⚠ ctypes 배열의 memoryview 는 형식이 `<B` 라 한 바이트씩 꺼낼 수 없다(`unsupported format <B`, 실측 2026-12-04).
    """
    raw = bytearray(n)
    return raw, (C.c_uint8 * n).from_buffer(raw)


# ── libusb ───────────────────────────────────────────────────────────────────────────────


_LIB = None
_CTX = None
_LIB_LOCK = threading.Lock()


def _libusb_paths() -> list[str]:
    out: list[str] = []
    try:
        import pyrealsense2  # type: ignore

        out += [str(p) for p in sorted((Path(pyrealsense2.__file__).parent / ".dylibs").glob("libusb-1.0*.dylib"))]
    except Exception:
        pass
    import ctypes.util

    sys_lib = ctypes.util.find_library("usb-1.0")
    if sys_lib:
        out.append(sys_lib)
    return out


def _libusb():
    """`(lib, ctx)` — 프로세스에 하나. 끝까지 놓지 않는다(macOS libusb 는 마지막 해제 뒤 재초기화를 거절한다)."""
    global _LIB, _CTX
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB, _CTX
        paths = _libusb_paths()
        if not paths:
            raise UVCError("libusb 를 찾지 못했습니다")
        lib = C.CDLL(paths[0])
        V, P = C.c_void_p, C.POINTER
        sig = {
            "libusb_init": ([P(V)], C.c_int),
            "libusb_get_device_list": ([V, P(P(V))], C.c_ssize_t),
            "libusb_free_device_list": ([P(V), C.c_int], None),
            "libusb_get_device_descriptor": ([V, C.c_char_p], C.c_int),
            "libusb_get_bus_number": ([V], C.c_uint8),
            "libusb_get_device_address": ([V], C.c_uint8),
            "libusb_get_port_numbers": ([V, P(C.c_uint8), C.c_int], C.c_int),
            "libusb_get_device_speed": ([V], C.c_int),
            "libusb_ref_device": ([V], V),
            "libusb_unref_device": ([V], None),
            "libusb_open": ([V, P(V)], C.c_int),
            "libusb_close": ([V], None),
            "libusb_get_string_descriptor_ascii": ([V, C.c_uint8, C.c_char_p, C.c_int], C.c_int),
            "libusb_claim_interface": ([V, C.c_int], C.c_int),
            "libusb_release_interface": ([V, C.c_int], C.c_int),
            "libusb_control_transfer": ([V, C.c_uint8, C.c_uint8, C.c_uint16, C.c_uint16, C.c_char_p,
                                         C.c_uint16, C.c_uint], C.c_int),
            "libusb_bulk_transfer": ([V, C.c_uint8, V, C.c_int, P(C.c_int), C.c_uint], C.c_int),
            "libusb_clear_halt": ([V, C.c_uint8], C.c_int),
            "libusb_error_name": ([C.c_int], C.c_char_p),
        }
        for name, (args, res) in sig.items():
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, res
        ctx = V()
        rc = lib.libusb_init(C.byref(ctx))
        if rc != 0:
            raise UVCError(f"libusb 초기화 실패 ({rc})")
        _LIB, _CTX = lib, ctx
        return lib, ctx


def available() -> bool:
    try:
        _libusb()
        return True
    except Exception as exc:
        logger.info("UVC 컬러 경로를 못 쓴다: %s", exc)
        return False


def _err(lib, rc: int) -> str:
    try:
        return lib.libusb_error_name(rc).decode()
    except Exception:
        return str(rc)


@dataclass
class Found:
    """열거에서 본 RealSense 하나. `key` 는 이번 연결의 USB 자리(버스·포트·주소) — 다시 꽂으면 바뀐다."""
    key: tuple
    serial: str
    product: str
    port: str
    mbps: int
    function: ColorFunction | None


_SEEN: dict[tuple, Found] = {}
_SEEN_LOCK = threading.Lock()
_WARNED_EMPTY = False


def _key(lib, dev) -> tuple[tuple, str]:
    ports = (C.c_uint8 * 8)()
    n = lib.libusb_get_port_numbers(dev, ports, 8)
    bus = lib.libusb_get_bus_number(dev)
    path = ".".join(str(ports[k]) for k in range(max(n, 0)))
    return (bus, path, lib.libusb_get_device_address(dev)), f"{bus}-{path}" if path else str(bus)


def _intel_devices(lib, ctx):
    """`[(dev, desc)]` 와 목록 — 부른 쪽이 `libusb_free_device_list` 로 놓는다."""
    lst = C.POINTER(C.c_void_p)()
    n = lib.libusb_get_device_list(ctx, C.byref(lst))
    if n < 0:
        raise UVCError(f"USB 목록 실패 ({_err(lib, n)})")
    out = []
    for k in range(n):
        d = C.create_string_buffer(18)
        if lib.libusb_get_device_descriptor(lst[k], d) != 0:
            continue
        if int.from_bytes(d.raw[8:10], "little") == VID_INTEL and d.raw[4] == 0xEF:   # 복합 장치(IAD)
            out.append((lst[k], d.raw))
    return lst, out


def _read_found(lib, dev, desc: bytes, key: tuple, port: str) -> Found | None:
    h = C.c_void_p()
    rc = lib.libusb_open(dev, C.byref(h))
    if rc != 0:
        logger.warning("RealSense 를 열지 못했습니다 (%s) — rsd 가 root 인가", _err(lib, rc))
        return None
    try:
        def string(idx: int) -> str:
            if not idx:
                return ""
            buf = C.create_string_buffer(256)
            r = lib.libusb_get_string_descriptor_ascii(h, idx, buf, 256)
            return buf.raw[:r].decode(errors="replace") if r > 0 else ""

        head = C.create_string_buffer(9)
        if lib.libusb_control_transfer(h, 0x80, 6, 0x0200, 0, head, 9, 1000) < 9:
            raise UVCError("설정 서술자를 못 읽었습니다")
        total = head.raw[2] | head.raw[3] << 8
        body = C.create_string_buffer(total)
        r = lib.libusb_control_transfer(h, 0x80, 6, 0x0200, 0, body, total, 2000)
        if r < total:
            raise UVCError(f"설정 서술자가 잘렸습니다 ({r}/{total})")
        return Found(key=key, serial=string(desc[16]), product=string(desc[15]), port=port,
                     mbps=_SPEED_MBPS.get(lib.libusb_get_device_speed(dev), 0),
                     function=parse_color_function(body.raw[:r]))
    except UVCError as exc:
        logger.warning("RealSense 정보 읽기 실패 (%s): %s", port, exc)
        return None
    finally:
        lib.libusb_close(h)


def list_devices() -> list[Found]:
    """꽂힌 RealSense. **이미 본 자리는 다시 열지 않는다** — 도는 스트림 옆에서 장치를 여닫지 않는다."""
    global _WARNED_EMPTY
    lib, ctx = _libusb()
    lst, devs = _intel_devices(lib, ctx)
    try:
        out: list[Found] = []
        with _SEEN_LOCK:
            keys = set()
            for dev, desc in devs:
                key, port = _key(lib, dev)
                keys.add(key)
                found = _SEEN.get(key)
                if found is None:
                    found = _read_found(lib, dev, desc, key, port)
                    if found is None:
                        continue
                    _SEEN[key] = found
                out.append(found)
            for gone in [k for k in _SEEN if k not in keys]:
                del _SEEN[gone]
    finally:
        lib.libusb_free_device_list(lst, 1)
    if not out and not _WARNED_EMPTY:
        _WARNED_EMPTY = True
        logger.info("RealSense 가 안 보입니다 — 꽂혀 있다면 rsd 가 root 인지 본다(일반 사용자에게는 목록에 안 나온다)")
    return out


# ── 스트림 ────────────────────────────────────────────────────────────────────────────────


class ColorStream:
    """컬러 기능 하나를 연 것. `read()` 가 BGR 프레임을 준다. `stop()` 으로 놓는다(여러 번 불러도 된다).

    ⚠ **USB 읽기는 따로 도는 스레드가 한다.** 읽기와 색 변환·발행을 한 줄로 하면 그동안 걸린 전송이 없어 장치가
      프레임을 버린다 — 1920×1080@30 이 15.25fps 였다(실측 2026-12-04). 읽는 쪽이 느리면 가장 새 프레임만 받는다.
    """

    _ERRORS_GIVE_UP = 5           # 연달아 이만큼 실패하면 장치를 잃은 것으로 본다
    _BULK_TIMEOUT_MS = 500        # 펌프가 닫힘을 알아채는 주기이기도 하다

    def __init__(self, found: Found, mode: tuple[int, int, int]) -> None:
        fn = found.function
        if fn is None or fn.ep is None:
            raise UVCError("bulk 컬러 스트림이 없는 장치입니다")
        if mode not in fn.modes:
            raise UVCError(f"없는 모드: {mode}")
        self.found, self.mode, self._ep, self._vs = found, mode, fn.ep, fn.vs
        self.w, self.h = mode[0], mode[1]
        self._lib, ctx = _libusb()
        self._h = C.c_void_p()
        self._claimed: list[int] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition()
        self._closed = False
        self._pump_thread: threading.Thread | None = None
        self._raw_frame: bytes | None = None
        self._seq = self._taken = 0
        self._fail: UVCError | None = None
        self.payloads = self.bytes = self.timeouts = 0      # 프레임이 안 나올 때 어디서 막혔는지 가린다
        self.payload = 0
        lib = self._lib
        lst, devs = _intel_devices(lib, ctx)
        try:
            dev = next((d for d, _ in devs if _key(lib, d)[0] == found.key), None)
            if dev is None:
                raise DeviceGone("장치가 목록에 없습니다")
            rc = lib.libusb_open(dev, C.byref(self._h))
            if rc != 0:
                raise UVCError(f"열기 실패 ({_err(lib, rc)})")
        finally:
            lib.libusb_free_device_list(lst, 1)
        try:
            for itf in (fn.vc, fn.vs):
                rc = lib.libusb_claim_interface(self._h, itf)
                if rc != 0:
                    raise UVCError(f"인터페이스 {itf} 를 못 잡았습니다 ({_err(lib, rc)})")
                self._claimed.append(itf)
            # 끝점을 비우고 시작한다 — 앞선 연결이 멈추지 않고 떠났으면 장치가 반쯤 스트리밍하던 상태다
            lib.libusb_clear_halt(self._h, fn.ep)
            self.payload = self._negotiate(fn, fn.modes[mode])
        except Exception:
            self.stop()
            raise
        self._asm = FrameAssembler(self.w * self.h * 2)
        self._pump_thread = threading.Thread(target=self._pump, daemon=True, name="uvc-color")
        self._pump_thread.start()

    def _negotiate(self, fn: ColorFunction, pick: tuple[int, int, int]) -> int:
        """UVC probe → commit. 장치가 정한 페이로드 크기를 돌려준다."""
        lib, n = self._lib, fn.probe_len
        p = bytearray(n)
        p[0] = 1                                    # bmHint: 프레임 간격을 지켜라
        p[2], p[3] = pick[0], pick[1]
        p[4:8] = struct.pack("<I", pick[2])
        buf = C.create_string_buffer(bytes(p), n)
        for what, req, sel in (("probe 설정", 0x01, 1), ("probe 읽기", 0x81, 1), ("commit", 0x01, 2)):
            rtype = 0x21 if req == 0x01 else 0xA1
            rc = lib.libusb_control_transfer(self._h, rtype, req, sel << 8, fn.vs, buf, n, 2000)
            if rc < 0:
                if rc == _ERR_NO_DEVICE:
                    raise DeviceGone(f"{what} 중 장치가 사라졌습니다")
                raise UVCError(f"{what} 실패 ({_err(lib, rc)})")
        frame_size, payload = struct.unpack("<II", buf.raw[18:26])
        if frame_size and frame_size != self.w * self.h * 2:
            raise UVCError(f"장치가 다른 프레임 크기를 정했습니다 ({frame_size})")
        return payload or self.w * self.h * 2 + 64

    def _pump(self) -> None:
        """전송을 쉬지 않고 건다. 온전한 프레임이 되면 바꿔 끼우고 알린다."""
        lib, ep = self._lib, self._ep
        raw, buf = payload_buffer(self.payload)
        got, errors = C.c_int(), 0
        while not self._closed:
            rc = lib.libusb_bulk_transfer(self._h, ep, buf, self.payload, C.byref(got), self._BULK_TIMEOUT_MS)
            if rc == _ERR_TIMEOUT:
                self.timeouts += 1
                continue
            if rc == _ERR_NO_DEVICE:
                self._give_up(DeviceGone("읽는 중 장치가 사라졌습니다"))
                return
            if rc != 0:
                errors += 1
                if rc == _ERR_PIPE:
                    lib.libusb_clear_halt(self._h, ep)
                if errors >= self._ERRORS_GIVE_UP:
                    self._give_up(UVCError(f"읽기가 계속 실패합니다 ({_err(lib, rc)})"))
                    return
                continue
            errors = 0
            self.payloads += 1
            self.bytes += got.value
            frame = self._asm.push(memoryview(raw)[:got.value])
            if frame is not None:
                with self._cond:
                    self._raw_frame = frame
                    self._seq += 1
                    self._cond.notify_all()

    def _give_up(self, why: UVCError) -> None:
        with self._cond:
            self._fail = why
            self._cond.notify_all()

    def read(self, timeout_ms: int = 1000) -> np.ndarray | None:
        """지난번 뒤의 가장 새 프레임(BGR). 시간 안에 없으면 None. 장치가 사라졌으면 `DeviceGone`."""
        deadline = time.monotonic() + timeout_ms / 1000
        with self._cond:
            while self._seq == self._taken and self._fail is None and not self._closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(left)
            if self._fail is not None:
                raise self._fail
            if self._closed:
                raise UVCError("닫힌 스트림입니다")
            frame, self._taken = self._raw_frame, self._seq
        return yuyv_to_bgr(frame, self.w, self.h)

    def stats(self) -> str:
        dropped = self._asm.dropped if hasattr(self, "_asm") else 0
        return (f"페이로드 {self.payloads}개 {self.bytes}바이트 · 시간초과 {self.timeouts} · 버린 프레임 "
                f"{dropped} · 협상 페이로드 {self.payload}")

    def stop(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            with self._cond:
                self._cond.notify_all()
            t0 = time.monotonic()
            t = self._pump_thread
            if t is not None and t is not threading.current_thread():
                t.join(timeout=self._BULK_TIMEOUT_MS / 1000 + 1.0)
                if t.is_alive():
                    # 걸린 전송이 안 돌아온다 — 핸들을 닫으면 그 전송이 해제된 메모리를 건드린다. 흘린다
                    logger.warning("RealSense 컬러 읽기가 멈추지 않아 핸들을 닫지 않습니다")
                    return
            lib, t1 = self._lib, time.monotonic()
            # ⚠ UVC 는 bulk 장치에 "멈춰라" 를 알리는 법을 정하지 않았다 — Windows 가 끝점에 CLEAR_FEATURE(HALT) 를
            #   보내고 Linux uvcvideo 도 그대로 따라 한다. 안 하고 놓으면 장치가 계속 보내려 한다
            if self._vs in self._claimed:
                lib.libusb_clear_halt(self._h, self._ep)
            t2 = time.monotonic()
            for itf in reversed(self._claimed):
                lib.libusb_release_interface(self._h, itf)
            self._claimed = []
            t3 = time.monotonic()
            if self._h:
                lib.libusb_close(self._h)
            t4 = time.monotonic()
            if t4 - t0 > 1.0:
                logger.warning("RealSense 컬러 정지가 %.1f초 걸렸습니다 (읽기 합류 %.1f · HALT 해제 %.1f · 놓기 %.1f · "
                               "닫기 %.1f)", t4 - t0, t1 - t0, t2 - t1, t3 - t2, t4 - t3)
