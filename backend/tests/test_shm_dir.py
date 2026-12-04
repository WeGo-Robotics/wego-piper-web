"""세그먼트 디렉토리 확인 — `piper_shm.dir_problem` (feature/mac-host.md §4-1).

macOS 에는 `/dev/shm` 이 없어 로그인 때 RAM 디스크를 만든다. 데몬은 기동 때 그 자리를 보고, 쓸 수 없으면
redis 가 없을 때처럼 `exit 1` 해 유닛이 다시 띄우기를 기다린다. 아직 안 붙은 자리에 보통 디렉토리가 있으면
root rsd 가 부트 디스크에 쓰게 된다.
"""

from pathlib import Path

from piper_shm import segment as S

_REPO = Path(__file__).resolve().parents[2]


def test_a_directory_is_enough_on_linux(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "SHM_DIR", tmp_path)
    monkeypatch.setattr(S.sys, "platform", "linux")
    assert S.dir_problem() is None


def test_a_missing_directory_is_a_problem(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "SHM_DIR", tmp_path / "nope")
    assert "nope" in S.dir_problem()


def test_macos_wants_a_mount_point_not_a_plain_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "SHM_DIR", tmp_path)
    monkeypatch.setattr(S.sys, "platform", "darwin")
    monkeypatch.setattr(S.os.path, "ismount", lambda p: False)
    assert "RAM 디스크" in S.dir_problem()
    monkeypatch.setattr(S.os.path, "ismount", lambda p: True)
    assert S.dir_problem() is None


def test_every_device_daemon_checks_before_publishing():
    """세그먼트를 쓰는 장치 데몬 셋 — 확인이 기동 정리·스캔보다 앞이다."""
    for name in ("rsd", "camerad", "robotd"):
        src = (_REPO / "daemons" / f"{name}.py").read_text()
        check = src.index("bad = dir_problem()")
        assert check < src.index("hub.scan()"), name
        assert "return 1" in src[check:check + 200], f"{name}: 쓸 수 없으면 내려가야 한다"
