"""`/dev/shm` 깊이 원본 세그먼트 — 장치가 준 거리 그대로와, 그것을 3차원으로 펴는 데 드는 값.

    /dev/shm/piper.depth.<스트림 이름>     rsd → 거리를 재는 소비자(Elbowroom)

`piper.cam.<같은 이름>` 의 깊이는 정책·화면용이다: near..far 를 0~254 로 편 8비트라 거리로 되돌리면 4mm 계단이고
창 밖은 잘려 있다. 거리를 재는 쪽은 이것을 읽는다. 접두사를 따로 둔 까닭은 자세(`piper.pose.*`)와 같다 — 카메라
목록·감시·LeRobot 플러그인은 3채널 uint8 을 믿으므로 이것이 카메라로 보이면 안 된다.

## 계약

- 픽셀은 uint16, **0 은 "못 읽음"** 이다. raw 1 은 `meta["units_m"]` 미터 (D435 0.001 · D405 0.0001).
- 크기를 바꾸지 않은 장치의 깊이 화면이다. 컬러에 정렬하지 않는다 — 둘 사이의 자세를 `meta` 에 싣는다.
- `wall_ns` 는 **찍힌 시각**이다(장치가 알려 주면. 아니면 받은 때). 슬롯마다 실어 프레임과 어긋나지 않는다.
- `meta` 는 **세그먼트가 사는 동안 안 바뀐다.** 바뀌면(컬러를 켰다·크기를 바꿨다·이름을 바꿨다) 발행자가 새 파일로 갈아
  끼우고, 읽는 쪽은 `orphaned` 를 보고 다시 연다. 그래서 프레임마다 견줄 것이 없다.

    width height fx fy cx cy model coeffs     깊이 렌즈 (librealsense 그대로 — 화소의 중심이 정수)
    units_m fps serial device
    color                                     None 또는 컬러 렌즈의 같은 값 +
        segment                               컬러가 발행되는 이름 (`piper.cam.<segment>`, BGR)
        T_depth_color                         깊이 카메라에서 본 컬러 카메라의 자세 4x4 (공장 값, m)

## 정직한 제약

카메라 세그먼트와 같다(`piper_shm.segment`) — 리더가 복사하고, x86-64 의 기록 순서에 기댄다. 스트림을 다시 세우는
동안(1~2초) 파일이 없다: 정지 화면을 남기지 않는다. 읽는 쪽은 `SegmentError` 를 "잠깐 없음" 으로 다룬다.
"""

from __future__ import annotations

import json
import mmap
import os
import struct
import time
from pathlib import Path

import numpy as np

from piper_shm import segment as S
from piper_shm.frames import _take_lease

MAGIC = 0x50494450          # "PIDP"
VERSION = 1
NAME_PREFIX = "piper.depth."

HEADER_SIZE = 4096          # 고정 머리 + `meta` JSON
_HEADER_FMT = "<IIIIIIQQII"  # magic ver w h n_slots slot_bytes write_seq wall_ns pid meta_len
_SEQ_OFF = struct.calcsize("<IIIIII")
_PID_OFF = _SEQ_OFF + 16
_META_OFF = 64
SLOT_HEAD = 64              # 슬롯마다 앞에 `wall_ns` — 뒤의 픽셀이 캐시라인에 맞는다
DEFAULT_SLOTS = 3


def segment_path(name: str) -> Path:
    return S.SHM_DIR / f"{NAME_PREFIX}{name}"


def list_segments() -> list[str]:
    """깊이 원본을 내는 스트림의 이름들."""
    try:
        return sorted(p.name.removeprefix(NAME_PREFIX) for p in S.SHM_DIR.glob(f"{NAME_PREFIX}*"))
    except OSError:
        return []


def unlink(name: str) -> None:
    segment_path(name).unlink(missing_ok=True)


def has_readers(name: str) -> bool:
    """읽는 곳이 있는가 — 유휴 자동 종료가 본다 (`piper_shm.has_readers` 와 같은 표지)."""
    return S.path_has_readers(segment_path(name))


def dead_segments() -> list[str]:
    """발행자가 죽은 세그먼트. 새 형식이라 pid 가 늘 있다."""
    out = []
    for name in list_segments():
        try:
            with open(segment_path(name), "rb") as f:
                pid = struct.unpack_from("<I", f.read(_META_OFF), _PID_OFF)[0]
        except (OSError, struct.error):
            continue
        if not S.pid_alive(pid):
            out.append(name)
    return out


class DepthWriter:
    def __init__(self, name: str, meta: dict, n_slots: int = DEFAULT_SLOTS) -> None:
        self.name, self.meta, self.n_slots = name, meta, n_slots
        w, h = int(meta["width"]), int(meta["height"])
        self.shape = (h, w)
        self._slot = SLOT_HEAD + w * h * 2
        blob = json.dumps(meta).encode()
        if len(blob) > HEADER_SIZE - _META_OFF:
            raise ValueError(f"깊이 세그먼트의 meta 가 너무 큽니다: {len(blob)}B")
        total = HEADER_SIZE + self._slot * n_slots
        # 늘 새 파일을 다 만들어 갈아 끼운다 — 제자리에서 줄이면 읽던 프로세스가 SIGBUS 로 죽는다 (`segment.create`)
        path = segment_path(name)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.new")
        self._fd = os.open(tmp, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o644)
        try:
            os.fchmod(self._fd, 0o644)
            os.ftruncate(self._fd, total)
            self._buf = mmap.mmap(self._fd, total)
            self._buf[:struct.calcsize(_HEADER_FMT)] = struct.pack(
                _HEADER_FMT, MAGIC, VERSION, w, h, n_slots, self._slot, 0, 0, os.getpid(), len(blob))
            self._buf[_META_OFF:_META_OFF + len(blob)] = blob
            os.replace(tmp, path)
        except Exception:
            os.close(self._fd)
            tmp.unlink(missing_ok=True)
            raise
        self._seq = 0

    def publish(self, depth: np.ndarray, wall_ns: int | None = None) -> int:
        if depth.shape != self.shape or depth.dtype != np.uint16:
            raise ValueError(f"깊이 모양이 다릅니다: {depth.shape} {depth.dtype} (기대 {self.shape} uint16)")
        nxt = self._seq + 1
        off = HEADER_SIZE + (nxt % self.n_slots) * self._slot
        wall = struct.pack("<Q", wall_ns if wall_ns is not None else time.time_ns())
        self._buf[off:off + 8] = wall
        np.frombuffer(self._buf, np.uint16, depth.size, off + SLOT_HEAD).reshape(self.shape)[:] = depth
        # 슬롯 기록이 먼저, seq 증가가 나중 (x86-64 TSO)
        self._buf[_SEQ_OFF:_SEQ_OFF + 8] = struct.pack("<Q", nxt)
        self._buf[_SEQ_OFF + 8:_SEQ_OFF + 16] = wall
        self._seq = nxt
        return nxt

    @property
    def orphaned(self) -> bool:
        """누가 파일을 지웠는가 — 열린 fd 로는 계속 써져서 조용히 깨진다."""
        try:
            return os.fstat(self._fd).st_nlink == 0
        except OSError:
            return True

    def close(self, unlink_segment: bool = True) -> None:
        try:
            self._buf.close()
        finally:
            os.close(self._fd)
            if unlink_segment:
                unlink(self.name)


class DepthReader:
    """소비자로 연다 — 읽는 동안 스트림이 유휴로 닫히지 않는다. 잠깐 들여다보는 것이면 `observer=True`."""

    def __init__(self, name: str, max_retries: int = 8, observer: bool = False) -> None:
        self.name, self.max_retries = name, max_retries
        path = segment_path(name)
        try:
            self._fd = os.open(path, os.O_RDONLY)
        except FileNotFoundError:
            raise S.SegmentError(f"깊이 세그먼트가 없습니다: {path}") from None
        try:
            size = os.fstat(self._fd).st_size
            self._buf = mmap.mmap(self._fd, size, prot=mmap.PROT_READ)
            magic, ver, w, h, self.n_slots, self._slot, _, _, _, n = struct.unpack_from(_HEADER_FMT, self._buf)
            if magic != MAGIC or ver != VERSION:
                raise S.SegmentError(f"깊이 세그먼트의 형식이 다릅니다: {magic:#x} v{ver} (기대 {MAGIC:#x} v{VERSION})")
            if self._slot != SLOT_HEAD + w * h * 2 or size != HEADER_SIZE + self._slot * self.n_slots:
                raise S.SegmentError("깊이 세그먼트의 크기가 머리와 다릅니다")
            self.shape = (h, w)
            self.meta: dict = json.loads(self._buf[_META_OFF:_META_OFF + n])
        except Exception:
            os.close(self._fd)
            raise
        self._last = 0
        self.leased = False if observer else _take_lease(self._fd)

    @property
    def orphaned(self) -> bool:
        """발행자가 갈아 끼웠거나 닫았는가 — 이 매핑은 **마지막 장면을 영원히** 낸다. 다시 연다."""
        try:
            return os.fstat(self._fd).st_nlink == 0
        except OSError:
            return True

    def seq(self) -> int:
        return struct.unpack_from("<Q", self._buf, _SEQ_OFF)[0]

    def read(self) -> tuple[np.ndarray, int, int] | None:
        """(깊이 복사본, seq, 찍힌 시각 ns). 아직 프레임이 없으면 None."""
        for _ in range(self.max_retries):
            s = self.seq()
            if s == 0:
                return None
            off = HEADER_SIZE + (s % self.n_slots) * self._slot
            wall = struct.unpack_from("<Q", self._buf, off)[0]
            a = np.frombuffer(self._buf, np.uint16, self.shape[0] * self.shape[1], off + SLOT_HEAD)
            a = a.reshape(self.shape).copy()
            if self.seq() - s < self.n_slots - 1:        # 라이터가 아직 안 덮었다
                self._last = s
                return a, s, wall
        return None

    def read_new(self, timeout_s: float = 1.0, poll_s: float = 0.001) -> tuple[np.ndarray, int, int] | None:
        """**새** 프레임을 기다렸다 읽는다. 세그먼트가 갈아 끼워지면 기다리지 않고 None."""
        deadline = time.monotonic() + timeout_s
        while True:
            if self.seq() > self._last and (got := self.read()) is not None:
                return got
            if time.monotonic() >= deadline or self.orphaned:
                return None
            time.sleep(poll_s)

    def close(self) -> None:
        try:
            self._buf.close()
        finally:
            os.close(self._fd)
