"""외부 그리퍼 shm — `piper.grip.<id>.{state,action}` 포맷 계약 (feature/pika.md §6).

팔·자세 세그먼트와 같은 함정을 본다: 이름표 없는 레코드라 포맷이 어긋나면 에러 대신 그럴듯한 쓰레기 벌림이 나온다.
여기에 하나가 더 있다 — **모터가 달려 있다.** 낡은 지령이 움직이면 안 된다.
"""

import os
import struct
import time

import pytest

pytest.importorskip("piper_shm")
from piper_shm import arm as A  # noqa: E402
from piper_shm import grip as G  # noqa: E402

GID = "pytest-grip"


@pytest.fixture(autouse=True)
def _clean():
    yield
    G.unlink(GID, G.KIND_STATE)
    G.unlink(GID, G.KIND_ACTION)


def test_a_state_round_trips_with_everything_the_screen_needs():
    w = G.GripStateWriter(GID)
    r = G.GripStateReader(GID)
    assert r.read() is None, "쓰기 전에는 '아직 없음' 이어야 한다 — 0 벌림을 내면 닫힌 줄 안다"
    w.publish(42.5, max_mm=98.0, effort=0.3, voltage=23.8, enabled=True, powered=True, error=False, code=0x40,
              wall_ns=7)
    got = r.read()
    assert got["opening_mm"] == pytest.approx(42.5) and got["max_mm"] == pytest.approx(98.0)
    assert got["voltage"] == pytest.approx(23.8) and got["effort"] == pytest.approx(0.3)
    assert got["enabled"] and got["powered"] and not got["error"] and not got["halted"]
    assert got["code"] == 0x40 and got["wall_ns"] == 7 and got["seq"] == 1
    w.publish(1.0)
    got = r.read()
    assert got["max_mm"] is None and got["voltage"] is None, "모르는 것은 None 이다 — 0V 와 다르다"
    assert not got["enabled"] and not got["powered"]
    w.publish(1.0, halted=True)
    assert r.read()["halted"] and not r.read()["error"]


def test_an_action_round_trips_and_says_how_long_it_is_valid():
    w = G.GripActionWriter(GID, deadman_ms=300)
    r = G.GripActionReader(GID)
    assert r.deadman_ms == 300
    w.publish(10.0)
    got = r.read()
    assert got["opening_mm"] == pytest.approx(10.0) and got["enable"] and got["effort"] is None
    w.publish(10.0, enable=False, epoch=0xFFFFFFFF)
    assert r.read()["epoch"] == 0xFFFFFFFF
    assert r.read()["enable"] is False, "E-stop 이 지령에 실리지 않는다"


def test_a_command_that_stopped_coming_is_stale():
    w = G.GripActionWriter(GID, deadman_ms=60)
    r = G.GripActionReader(GID)
    assert r.is_stale(), "한 번도 안 쓴 지령은 낡은 것이다"
    w.publish(10.0)
    assert not r.is_stale()
    time.sleep(0.1)
    assert r.is_stale()


def test_a_command_that_declares_no_deadman_never_moves_a_motor():
    """팔의 action 은 0 이 "끔" 이다. 여기서 그러면 죽은 robotd 의 마지막 목표가 영원히 유효하다."""
    w = G.GripActionWriter(GID)
    w.publish(10.0)
    assert G.GripActionReader(GID).is_stale()


def test_a_command_that_is_not_a_number_is_refused_at_the_source():
    w = G.GripActionWriter(GID, deadman_ms=300)
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            w.publish(bad)
    assert w.seq == 0


@pytest.mark.parametrize("bad", ["", "a/b", "../x", "a.state", "x" * 65, None])
def test_an_id_that_would_leave_the_directory_or_hide_the_direction_is_refused(bad):
    with pytest.raises(G.GripSegmentError):
        G.GripStateWriter(bad)


def test_a_reader_refuses_a_wrong_direction_or_format():
    w = G.GripStateWriter(GID)
    w.publish(1.0)
    path = G.segment_path(GID, G.KIND_ACTION)
    path.write_bytes(G.segment_path(GID, G.KIND_STATE).read_bytes())
    with pytest.raises(G.GripSegmentError):
        G.GripActionReader(GID)
    w._buf[0:4] = struct.pack("<I", 0xDEAD)
    with pytest.raises(G.GripSegmentError):
        G.GripStateReader(GID)


def test_both_ends_see_that_the_file_was_replaced():
    """옛 mmap 은 마지막 값을 영원히 낸다 — 확장이 다시 뜨면 robotd 가, robotd 가 다시 뜨면 확장이 알아야 한다."""
    w = G.GripStateWriter(GID)
    r = G.GripStateReader(GID)
    assert not w.orphaned and not r.orphaned
    G.unlink(GID, G.KIND_STATE)
    assert w.orphaned and r.orphaned


def test_the_segment_is_readable_by_everyone_and_listed_once():
    old = os.umask(0o077)
    try:
        G.GripStateWriter(GID)
        G.GripActionWriter(GID, deadman_ms=1)
    finally:
        os.umask(old)
    for kind in (G.KIND_STATE, G.KIND_ACTION):
        assert G.segment_path(GID, kind).stat().st_mode & 0o777 == 0o644, "컨테이너(root)와 호스트가 서로 못 연다"
    assert G.list_grips().count(GID) == 1


def test_an_external_gripper_is_never_mistaken_for_an_arm():
    G.GripStateWriter(GID)
    assert not [n for n in A.list_segments() if GID in n]
    assert not G.segment_path(GID, G.KIND_STATE).name.startswith(A.NAME_PREFIX)


def test_the_arm_state_flag_byte_was_padding_before():
    """크기와 버전이 그대로여야 옛 라이터·리더와 섞여도 안 깨진다 — 옛 라이터의 0 은 '이상 없음' 이다."""
    assert A.STATE_BYTES == struct.calcsize("<7fHBxQ") and A.VERSION == 1
    old = struct.pack("<7fHBxQ", *range(7), 3, 1, 9)
    assert struct.unpack(A._STATE_FMT, old)[9] == 0

    iface = "pytest-grip-arm"
    w = A.StateWriter(iface)
    try:
        r = A.StateReader(iface)
        w.publish(dict.fromkeys(A.JOINTS, 1.0), err_code=3, ctrl_mode=1, can_wall_ns=9)
        got = r.read()
        assert got["flags"] == 0 and (got["err_code"], got["ctrl_mode"], got["can_wall_ns"]) == (3, 1, 9)
        w.publish(dict.fromkeys(A.JOINTS, 1.0), flags=A.FLAG_GRIP_STALE)
        assert r.read()["flags"] & A.FLAG_GRIP_STALE
        r.close()
    finally:
        w.close()
