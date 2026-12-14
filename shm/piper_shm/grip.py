"""`/dev/shm` 외부 그리퍼 세그먼트 — 팔 끝에 단 **남의 그리퍼**의 계약 (feature/pika.md §6).

    /dev/shm/piper.grip.<id>.state     장치 확장(모터를 쥔 쪽) → robotd·게이트웨이
    /dev/shm/piper.grip.<id>.action    robotd(그 팔을 쥔 쪽)   → 장치 확장

녹화·추론·릴레이·조그는 전부 팔 7f 의 그리퍼 자리 하나만 본다. 그 자리를 이 세그먼트로 채우는 것은 **robotd 하나**다 —
소비자는 이 파일을 모른다. 팔 세그먼트(`piper_shm.arm`)와 이름 접두사가 달라 팔로 오인되지도 않는다.

## 레코드 — 장치를 모른다

상태
- `opening_mm` 벌림. `max_mm` 이 그리퍼가 열릴 수 있는 끝(모르면 NaN → `None`).
- `effort` 장치가 말하는 힘의 **원값**(단위 없음 — 장치마다 다르다). `voltage` 모터 전압(V). 모르면 NaN.
- 플래그: `enabled` 모터가 힘을 쓴다 · `powered` 모터 전원이 들어와 있다 · `error` 장치가 이상을 말한다 ·
  `halted` 확장이 **E-stop 을 직접 듣고** 잠갔다(팔을 쥔 쪽이 죽어 있거나 못 들었을 수 있다).
  `powered` 를 따로 두는 이유: PIKA 는 USB 만 꽂혀도 값이 나오고 **집게만 안 움직인다**(24V 가 따로다). 전압의
  문턱은 장치마다 달라서 장치를 아는 확장이 판정한다.

지령
- `opening_mm` **목표 위치**(절대값 — 중간 것을 건너뛰어도 무해하다, 최신이 이긴다).
- `effort` 힘(원값). NaN = 장치 기본값. 눈금을 모르는 값을 보내지 않으려고 있다.
- 플래그 `enable`: 거짓이면 **모터를 끈다**(E-stop).
- `epoch` — 팔을 쥔 쪽이 **토크를 켤 때마다** 바뀌는 번호(시작값은 아무 값). 확장의 E-stop 잠금은 이것으로 푼다(아래).
- 헤더 `deadman_ms`: 이만큼 새 지령이 없으면 확장은 **새 지령을 안 보낸다** — 모터는 마지막 목표를 쥔 채 남는다.
  놓지 않는 이유: 물건을 쥔 채 데몬이 죽었다고 떨어뜨리는 쪽이 더 나쁘다. 놓는 것은 E-stop(`enable=False`)뿐이다.

## 확장이 지켜야 할 것

- 처음 붙었을 때 **이미 낡은 지령은 버린다** — 죽은 robotd 가 남긴 마지막 목표로 모터가 움직이면 안 된다.
- E-stop 을 **스스로도 듣고** 모터를 끈 뒤 잠근다(`halted`). 잠글 때의 `epoch` 와 **다른** 지령을 볼 때까지 안 푼다 —
  못 들은 쪽은 30Hz 로 계속 쓰고 있어 "새 지령이면 켠다" 는 곧 켜진다는 뜻이다. 번호로 보는 이유: 확장은 최신 지령만
  읽으므로 "껐다(`enable=False`)를 본 뒤에 푼다" 로 하면 바로 뒤에 온 지령이 그것을 덮어 **영영 안 풀린다**(실측).
- `orphaned` 를 보고 다시 연다. 그 반대도 같다(robotd 가 상태를 다시 연다).

## 정직한 제약

팔 세그먼트와 같다 — x86-64 TSO 에 기대고, 컨테이너는 `ipc: host` 여야 한다.
"""

from __future__ import annotations

import math
import mmap
import os
import struct
import time
from pathlib import Path

MAGIC = 0x50495047          # "PIPG"
VERSION = 1

SHM_DIR = Path("/dev/shm")
NAME_PREFIX = "piper.grip."

KIND_STATE, KIND_ACTION = 1, 2
_SUFFIX = {KIND_STATE: "state", KIND_ACTION: "action"}

HEADER_SIZE = 64
_HEADER_FMT = "<IIIIIIQQ"   # magic ver kind n_slots slot_bytes deadman_ms write_seq wall_ns
assert struct.calcsize(_HEADER_FMT) <= HEADER_SIZE
_SEQ_OFF = struct.calcsize("<IIIIII")
_WALL_OFF = _SEQ_OFF + 8
DEFAULT_SLOTS = 4

# wall_ns(잰 시각) · 벌림 · 끝 · 힘 · 전압 · 플래그 · 장치 오류 코드
_STATE_FMT = "<Q4fII"
# wall_ns(낸 시각) · 목표 벌림 · 힘 · 플래그 · epoch
_ACTION_FMT = "<Q2fII"
_FMT = {KIND_STATE: _STATE_FMT, KIND_ACTION: _ACTION_FMT}
_BYTES = {k: struct.calcsize(f) for k, f in _FMT.items()}

FLAG_ENABLED = 1 << 0
FLAG_POWERED = 1 << 1
FLAG_ERROR = 1 << 2
FLAG_HALTED = 1 << 3

FLAG_ENABLE = 1 << 0


class GripSegmentError(RuntimeError):
    """포맷이 안 맞거나 세그먼트가 없다."""


def check_id(grip_id: str) -> str:
    # 파일 이름이 된다 — 경로 조각이 섞이면 /dev/shm 밖을 가리킨다. 점을 막는 것은 `<id>.state` 를 되읽을 때
    # id 와 방향이 헷갈리지 않게
    if (not isinstance(grip_id, str) or not grip_id or "/" in grip_id or "." in grip_id
            or len(grip_id) > 64):
        raise GripSegmentError(f"그리퍼 id 모양이 아닙니다: {grip_id!r}")
    return grip_id


def segment_path(grip_id: str, kind: int) -> Path:
    return SHM_DIR / f"{NAME_PREFIX}{check_id(grip_id)}.{_SUFFIX[kind]}"


def list_grips() -> list[str]:
    """상태가 오는 그리퍼의 id. **존재 자체가 "그리퍼가 있다" 는 뜻**이다 — 확장이 내려가면 지운다."""
    try:
        return sorted(p.name.removeprefix(NAME_PREFIX).removesuffix(".state")
                      for p in SHM_DIR.glob(f"{NAME_PREFIX}*.state"))
    except OSError:
        return []


def unlink(grip_id: str, kind: int) -> bool:
    try:
        segment_path(grip_id, kind).unlink()
        return True
    except (FileNotFoundError, OSError):
        return False


def _f(v: float | None) -> float:
    return math.nan if v is None else float(v)


def _opt(v: float) -> float | None:
    return None if math.isnan(v) else v


class _Writer:
    """seqlock 라이터. **락을 잡지 않는다.**"""

    _kind: int

    def __init__(self, grip_id: str, *, n_slots: int = DEFAULT_SLOTS, deadman_ms: int = 0) -> None:
        self.id = check_id(grip_id)
        self.n_slots, self.deadman_ms = n_slots, int(deadman_ms)
        self._size = _BYTES[self._kind]
        total = HEADER_SIZE + self._size * n_slots
        self._fd = os.open(segment_path(grip_id, self._kind), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            # 만드는 쪽(확장 컨테이너 root / 호스트 사용자)과 읽는 쪽이 다르다 — umask 가 깎지 못하게 (piper_shm.arm)
            os.fchmod(self._fd, 0o644)
            os.ftruncate(self._fd, total)
            self._buf = mmap.mmap(self._fd, total)
        except Exception:
            os.close(self._fd)
            raise
        self._buf[:HEADER_SIZE] = struct.pack(
            _HEADER_FMT, MAGIC, VERSION, self._kind, n_slots, self._size, self.deadman_ms, 0, 0,
        ).ljust(HEADER_SIZE, b"\0")
        self._seq = 0

    def _write(self, payload: bytes) -> int:
        nxt = self._seq + 1
        off = HEADER_SIZE + (nxt % self.n_slots) * self._size
        self._buf[off:off + self._size] = payload
        # 슬롯 기록이 먼저, seq 증가가 나중 (x86-64 TSO)
        self._buf[_SEQ_OFF:_SEQ_OFF + 8] = struct.pack("<Q", nxt)
        self._buf[_WALL_OFF:_WALL_OFF + 8] = struct.pack("<Q", time.time_ns())
        self._seq = nxt
        return nxt

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def orphaned(self) -> bool:
        """세그먼트 파일이 지워졌는가 — 지워진 뒤에도 열린 fd 로는 계속 써져서 조용히 깨진다."""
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
                unlink(self.id, self._kind)


class _Reader:
    """최신 것만 읽는다. 라이터가 덮었으면 재시도한다 — 라이터를 기다리게 하지 않는다."""

    _kind: int

    def __init__(self, grip_id: str, max_retries: int = 8) -> None:
        self.id = check_id(grip_id)
        self.max_retries = max_retries
        path = segment_path(grip_id, self._kind)
        if not path.exists():
            raise GripSegmentError(f"그리퍼 세그먼트가 없습니다: {path}")
        self._fd = os.open(path, os.O_RDONLY)
        try:
            self._buf = mmap.mmap(self._fd, os.fstat(self._fd).st_size, prot=mmap.PROT_READ)
            magic, ver, kind, self.n_slots, size, self.deadman_ms, _s, _w = struct.unpack(
                _HEADER_FMT, self._buf[:struct.calcsize(_HEADER_FMT)])
            # 조용히 넘기면 엉뚱한 오프셋에서 float 를 읽어 그럴듯한 쓰레기 벌림이 나온다
            if magic != MAGIC:
                raise GripSegmentError(f"그리퍼 세그먼트 매직이 다릅니다: {magic:#x} (기대 {MAGIC:#x})")
            if ver != VERSION or kind != self._kind or size != _BYTES[self._kind]:
                raise GripSegmentError(f"그리퍼 세그먼트 포맷이 다릅니다: ver={ver} kind={kind} slot={size}")
        except Exception:
            os.close(self._fd)
            raise
        self._size = size
        self.retries = 0

    def seq(self) -> int:
        return struct.unpack("<Q", self._buf[_SEQ_OFF:_SEQ_OFF + 8])[0]

    def age_s(self) -> float:
        wall = struct.unpack("<Q", self._buf[_WALL_OFF:_WALL_OFF + 8])[0]
        return math.inf if wall == 0 else max(0.0, (time.time_ns() - wall) / 1e9)

    @property
    def orphaned(self) -> bool:
        """라이터가 다시 뜨면 옛 mmap 은 **마지막 값을 영원히** 낸다 — 이걸 보고 다시 연다."""
        try:
            return os.fstat(self._fd).st_nlink == 0
        except OSError:
            return True

    def _read(self) -> tuple[tuple, int] | None:
        fmt = _FMT[self._kind]
        for _ in range(self.max_retries):
            s1 = self.seq()
            if s1 == 0:
                return None
            off = HEADER_SIZE + (s1 % self.n_slots) * self._size
            rec = struct.unpack(fmt, self._buf[off:off + self._size])
            if self.seq() - s1 < self.n_slots - 1:      # 라이터가 아직 안 덮었다
                return rec, s1
            self.retries += 1
        return None

    def close(self) -> None:
        try:
            self._buf.close()
        finally:
            os.close(self._fd)


class GripStateWriter(_Writer):
    """확장이 그리퍼의 상태를 낸다."""

    _kind = KIND_STATE

    def publish(self, opening_mm: float, *, max_mm: float | None = None, effort: float | None = None,
                voltage: float | None = None, enabled: bool = False, powered: bool = False,
                error: bool = False, halted: bool = False, code: int = 0, wall_ns: int | None = None) -> int:
        flags = ((FLAG_ENABLED if enabled else 0) | (FLAG_POWERED if powered else 0)
                 | (FLAG_ERROR if error else 0) | (FLAG_HALTED if halted else 0))
        return self._write(struct.pack(
            _STATE_FMT, time.time_ns() if wall_ns is None else wall_ns, float(opening_mm), _f(max_mm),
            _f(effort), _f(voltage), flags, int(code) & 0xFFFFFFFF))


class GripStateReader(_Reader):
    """robotd 가 팔 state 의 그리퍼 자리에 넣고, 게이트웨이가 화면·경보에 쓴다."""

    _kind = KIND_STATE

    def read(self) -> dict | None:
        got = self._read()
        if got is None:
            return None
        (wall, op, mx, eff, volt, flags, code), seq = got
        return {"wall_ns": wall, "opening_mm": op, "max_mm": _opt(mx), "effort": _opt(eff),
                "voltage": _opt(volt), "enabled": bool(flags & FLAG_ENABLED),
                "powered": bool(flags & FLAG_POWERED), "error": bool(flags & FLAG_ERROR),
                "halted": bool(flags & FLAG_HALTED), "code": code, "seq": seq}


class GripActionWriter(_Writer):
    """robotd 가 목표 벌림을 낸다. 유효 지령이 아닌 것(NaN)은 **쓰지 않는다.**"""

    _kind = KIND_ACTION

    def publish(self, opening_mm: float, *, enable: bool = True, effort: float | None = None,
                epoch: int = 0) -> int:
        if not math.isfinite(opening_mm):
            raise ValueError(f"목표 벌림이 숫자가 아닙니다: {opening_mm}")
        return self._write(struct.pack(_ACTION_FMT, time.time_ns(), float(opening_mm), _f(effort),
                                       FLAG_ENABLE if enable else 0, int(epoch) & 0xFFFFFFFF))


class GripActionReader(_Reader):
    """확장이 목표 벌림을 읽어 모터로 보낸다."""

    _kind = KIND_ACTION

    def read(self) -> dict | None:
        got = self._read()
        if got is None:
            return None
        (wall, op, eff, flags, epoch), seq = got
        return {"wall_ns": wall, "opening_mm": op, "effort": _opt(eff),
                "enable": bool(flags & FLAG_ENABLE), "epoch": epoch, "seq": seq}

    def is_stale(self) -> bool:
        """지령이 끊겼는가. `deadman_ms` 가 0 이면 **낡았다고 본다** — 선언하지 않은 지령으로 모터를 움직이지 않는다
        (팔의 action 은 반대다: 거기서 0 은 사람이 보고 있는 조종이었다)."""
        return not self.deadman_ms or self.age_s() * 1000.0 > self.deadman_ms
