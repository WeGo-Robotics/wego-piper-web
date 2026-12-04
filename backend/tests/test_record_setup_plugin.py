"""번들 `record-setup` 플러그인 — 저장한 시작 자세와 지금 자세의 비교가 맞고, 모르면 맞았다고 하지 않는다.

판정·저장(`setup_core.py`)은 표준 라이브러리만 쓰므로 팔 없이 돈다.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "plugins" / "record-setup"


def _core():
    spec = importlib.util.spec_from_file_location("record_setup_core", PLUGIN / "setup_core.py")
    mod = importlib.util.module_from_spec(spec)
    # dataclass 가 자기 모듈을 sys.modules 에서 찾는다 — 등록하지 않으면 정의하다 죽는다
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_bundled_manifest_is_valid_and_reads_only():
    from app.services.plugins import read_manifest

    info = read_manifest(PLUGIN)
    assert info.manifest is not None, info.error
    m = info.manifest
    assert m.python == "system" and m.ui == "server"
    assert m.permissions == []                                   # REST 를 안 부른다 — 팔을 움직일 길이 없다
    assert {a.key for a in m.arms} == {"left", "right"} and not any(a.required for a in m.arms)
    assert not m.cameras


# ── 팔 자세 ──

def test_arm_rows_tolerance_edges_and_missing_values():
    core = _core()
    saved = {"joint1": 0.0, "joint2": -50.0, "gripper": 80.0}
    now = {"joint1": 3.0, "joint2": -53.01, "gripper": 69.0}
    rows = {r["joint"]: r for r in core.arm_rows(saved, now, joint_tol=3, grip_tol=10)}
    assert rows["joint1"]["ok"] is True and rows["joint1"]["diff"] == 3.0       # 경계는 맞음
    assert rows["joint2"]["ok"] is False and rows["joint2"]["diff"] == -3.01
    assert rows["gripper"]["ok"] is False and rows["gripper"]["tol"] == 10      # 그리퍼는 따로
    gone = core.arm_rows({"joint1": 0.0}, {}, 3, 10)[0]
    assert gone["now"] is None and gone["ok"] is False                          # 모르면 맞다고 하지 않는다
    assert core.arm_rows({"joint1": 0.0}, {"joint1": float("nan")}, 3, 10)[0]["ok"] is False


def test_worst_row_picks_relative_excess():
    core = _core()
    rows = core.arm_rows({"joint1": 0, "gripper": 0}, {"joint1": 5, "gripper": 12}, joint_tol=3, grip_tol=10)
    assert core.worst_row(rows)["joint"] == "joint1"                            # 5/3 > 12/10
    assert core.worst_row(core.arm_rows({"joint1": 0}, {"joint1": 1}, 3, 10)) is None


def test_move_hint_direction_and_degrees():
    """방향 말은 '로봇 뒤에서 볼 때' 기준 — 값이 크면 반대 방향으로, 각도는 정규화 × 관절별 °/1."""
    core = _core()
    rows = core.arm_rows({"joint1": 0, "joint5": 10, "gripper": 50, "joint2": 0},
                         {"joint1": -5, "joint5": 28.5, "gripper": 70, "joint2": 1}, 3, 10)
    h = {r["joint"]: r["hint"] for r in rows}
    assert h["joint1"] == "← 왼쪽으로 돌리기 약 8°"        # 지금이 작다 → 값을 키우는 쪽 = 왼쪽
    assert h["joint5"] == "↑ 위로 꺾기 약 12°"             # 18.5 × 0.64
    assert h["gripper"] == "오므리기 많이"                  # 20 ≥ 2 × 10
    assert h["joint2"] is None                             # 맞으면 말하지 않는다


def test_verdict_names_the_worst_joint_and_never_ok_when_unknown():
    core = _core()
    rows = core.arm_rows({"joint1": 0, "joint5": 10, "joint2": 0}, {"joint1": -5, "joint5": 28.5, "joint2": 0}, 3, 10)
    v = core.verdict({"right": {"problem": None, "rows": rows}})
    assert v["ok"] is False and v["message"] == "오른팔 손목 꺾기(5번): ↑ 위로 꺾기 약 12° (외 1곳)"
    ok_rows = core.arm_rows({"joint1": 0}, {"joint1": 1}, 3, 10)
    assert core.verdict({"left": {"problem": None, "rows": ok_rows}}) == {
        "ok": True, "message": "녹화 시작해도 됩니다", "items": [{"key": "left", "ok": True, "text": "왼팔 자세 맞음", "score": 0}]}
    assert core.verdict({"left": {"problem": "팔 상태를 읽지 못했습니다", "rows": []}})["ok"] is False
    assert core.verdict({})["ok"] is False


def test_arm_liveness_flags_frozen_default_values_only():
    """전원 끈 팔도 robotd 는 0·±100 을 새 값처럼 낸다 — 그걸 '맞음' 으로 치지 않는다."""
    core = _core()
    dead = {"joint1": 0.0, "joint2": -100.0, "joint3": 100.0, "joint4": 0.0, "gripper": 0.0}
    lv = core.ArmLiveness()
    lv.update(dead, 0.0)
    assert lv.problem(1.0) is None                                   # 아직 2초 안 됨
    assert lv.problem(2.5) is not None                               # 2초 넘게 그대로 + 전부 기본값
    lv.update({**dead, "joint1": 0.37}, 3.0)
    assert lv.problem(10.0) is None                                  # 기본값이 아닌 값이 있으면 실제 팔
    lv.update(dead, 20.0)
    assert lv.problem(21.0) is None and lv.problem(23.0) is not None  # 다시 기본값으로 멈추면 2초 뒤 다시 '신호 없음'


# ── 자세 저장소 ──

def test_store_save_list_delete_and_never_overwrite(tmp_path):
    core = _core()
    st = core.SetupStore(tmp_path / "setups")
    s = st.save("사과분류_양팔", {"left": {"joint1": 1.5, "gripper": 80}}, {"joint_tol": 10})
    assert s.summary()["arms"] == ["left"] and s.summary()["tol"] == {"joint_tol": 10.0}
    with pytest.raises(core.SetupExists):                                    # 같은 이름은 덮지 않는다
        st.save("사과분류_양팔", {"left": {"joint1": 0}}, {})
    assert st.get("사과분류_양팔").arms["left"]["joint1"] == 1.5
    st.save("바코드_오른팔", {"right": {"joint1": 0}}, {})
    assert {r["name"] for r in st.list()} == {"사과분류_양팔", "바코드_오른팔"}
    assert st.delete("바코드_오른팔") and not st.delete("바코드_오른팔")
    assert [r["name"] for r in st.list()] == ["사과분류_양팔"]
    with pytest.raises(core.SetupError):
        st.save("빈 자세", {}, {})


@pytest.mark.parametrize("bad", ["", "   ", "..", "/", "a/../b", "con\x00"])
def test_unsafe_names_never_escape_the_folder(tmp_path, bad):
    core = _core()
    st = core.SetupStore(tmp_path / "setups")
    try:
        st.save(bad, {"left": {"joint1": 0}}, {})
    except core.SetupError:
        return
    for p in (tmp_path / "setups").rglob("*"):
        assert (tmp_path / "setups") in p.parents


def test_zip_round_trip_and_hostile_zip(tmp_path):
    core = _core()
    a = core.SetupStore(tmp_path / "a")
    a.save("자세1", {"left": {"joint1": 1}, "right": {"joint1": -1}}, {"joint_tol": 5})
    blob = a.export_zip("자세1")
    b = core.SetupStore(tmp_path / "b")
    got = b.import_zip(blob)
    assert got.name == "자세1" and got.tol == {"joint_tol": 5.0} and got.arms["right"]["joint1"] == -1
    with pytest.raises(core.SetupExists):                                    # 불러오기도 덮지 않는다
        b.import_zip(blob)
    with pytest.raises(core.SetupError):
        b.import_zip(b"not a zip")
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("setup.json", json.dumps({"version": 1, "name": "../../escape", "arms": {"left": {"joint1": 0}}}))
        z.writestr("../../escape.txt", "x")
    try:
        b.import_zip(evil.getvalue())
    except core.SetupError:
        pass
    assert not (tmp_path / "escape.txt").exists()
    for p in (tmp_path / "b").rglob("*"):
        assert (tmp_path / "b") in p.parents
