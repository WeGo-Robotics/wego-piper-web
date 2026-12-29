"""장치가 사라진 것을 알아채는가 — CAN·카메라 (services/device_watch.py).

증상: USB 가 빠지거나 xHCI 컨트롤러가 죽으면 장치가 통째로 사라지는데
**화면은 그대로였다.** 스캔을 눌러도 목록이 안 바뀌고, 추론만 뒤늦게
"세그먼트가 없습니다"로 죽었다.

## 신호는 하나다 — **남아 있는데 멈춘 세그먼트**

없어진 세그먼트는 안 본다. 세그먼트가 없는 데는 이유가 둘이고(닫혀 있다 / 없어졌다)
그것만으로는 못 가른다 — 실제로 rsd 재시작 뒤 카메라를 안 연 정상 상태가
"사라졌습니다"로 떴다.

반면 **남아 있는데 멈춘 것**은 이유가 하나뿐이다: 발행자가 비정상으로 멈췄다.
닫으면 파일이 지워지고(`stop_publish`), 데몬은 기동할 때 남은 것을 치운다.
돌고 있던 카메라를 뽑는 것이 정확히 이 모양이다.
"""

import pytest

from app.services import device_watch as W


class _Arm:
    def __init__(self, iface, ready=True, role="follower", connected=True, responding=None):
        self.iface, self.ready, self.role = iface, ready, role
        self.responding = responding
        # 장치 사실. 사람이 정한 등록(`ready`)과 다르다 — 요약이 이 둘을 가른다.
        self.connected = connected

    def mark_absent(self):
        self.connected = False


class _Cam:
    def __init__(self, cam_id, ready=True, cam_type="realsense", label="", present=True,
                 connected=True):
        self.id, self.ready, self.cam_type, self.label = cam_id, ready, cam_type, label
        # ⚠ 판정은 **쓰고 있는 것만** 본다 — 스캔 probe 썸네일을 사고로 읽지 않으려고.
        self.connected = connected
        # 스캔이 이 장치를 봤는가. 멈춘 이유가 케이블인지 데몬인지를 이게 가른다.
        self.present = present
        self.name = cam_id

    def mark_absent(self):
        self.connected = False
        self.present = False


@pytest.fixture
def world(monkeypatch):
    """장치·데몬·세그먼트를 통째로 가짜로. 하드웨어 없이 모든 갈래를 만든다."""
    state = {"arms": [], "cams": [], "robotd": True, "rsd": True, "camerad": True,
             "arm_fresh": [], "arm_stale": [], "arm_silent": [], "cam_fresh": [], "cam_stale": []}

    class _RM:
        arms = {}

    class _CM:
        cameras = {}

    rm, cm = _RM(), _CM()
    monkeypatch.setattr("app.services.robot_manager.robot_manager", rm)
    monkeypatch.setattr("app.services.robot_manager.robotd_available", lambda: state["robotd"])
    monkeypatch.setattr("app.services.realsense_manager.rs_available", lambda: state["rsd"])
    monkeypatch.setattr("app.services.v4l2_client.v4l2_hub.available", lambda: state["camerad"])
    monkeypatch.setattr("app.services.camera_manager.camera_manager", cm)
    # `(발행 중, 멈춘 채 남아 있는[, 팔은 한 번도 발행 안 한])` — 판정이 보는 유일한 입력이다
    monkeypatch.setattr(W, "_survey_arms",
                        lambda: (set(state["arm_fresh"]), set(state["arm_stale"]), set(state["arm_silent"])))
    monkeypatch.setattr(W, "_survey_cameras",
                        lambda: (set(state["cam_fresh"]), set(state["cam_stale"])))

    def _apply():
        rm.arms = {a.iface: a for a in state["arms"]}
        cm.cameras = {c.id: c for c in state["cams"]}

    state["apply"] = _apply
    return state


# ── 조용해야 할 때 ──────────────────────────────────────────────────────────

def test_quiet_when_everything_publishes(world):
    world["arms"] = [_Arm("can0")]
    world["arm_fresh"] = ["can0"]
    world["cams"] = [_Cam("rs:1:color")]
    world["cam_fresh"] = ["rs_1_color"]
    world["apply"]()
    assert W.DeviceWatch().check() == ([], [])


def test_idle_is_not_a_fault(world):
    """**회귀** — rsd 를 되살렸는데 카메라를 아직 안 열었을 뿐인 상태가
    "사라졌습니다"로 떴다. 세그먼트가 없는 것은 닫혀 있다는 뜻이기도 하다."""
    world["cams"] = [_Cam("rs:1:color")]
    world["arms"] = [_Arm("can0")]
    world["apply"]()                              # 발행 없음, 데몬은 살아 있음
    assert W.DeviceWatch().check() == ([], [])


# ── 쓰던 중에 빠졌다 ────────────────────────────────────────────────────────

def test_a_stopped_publisher_that_vanished_blames_the_cable(world):
    """스캔에도 안 보이면 뽑힌 것이다."""
    world["cams"] = [_Cam("rs:1:color", label="탑뷰"),
                     _Cam("rs:2:color", label="손목", present=False)]
    world["cam_fresh"] = ["rs_1_color"]
    world["cam_stale"] = ["rs_2_color"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert len(new) == 1
    assert new[0].reason == "device_gone" and "손목" in new[0].text
    assert "USB" in new[0].text


def test_a_present_device_is_not_blamed_on_the_cable(world):
    """**회귀** — 노트북 **내장** 웹캠에 "USB 연결을 확인하세요" 가 떴다.

    뽑을 수도 없는 장치다. 발행이 멈춘 이유가 케이블이라고 단정하면 사용자를
    있는 장치를 뽑으러 보낸다. 스캔이 봤으면(`present`) 데몬이 스트림을 놓친 것이다.
    """
    world["cams"] = [_Cam("/dev/video0", cam_type="opencv", label="탑", present=True)]
    world["cam_stale"] = ["dev_video0"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["stalled"]
    assert "USB" not in new[0].text and "꽂혀 있습니다" in new[0].text


def test_one_arm_stopped_is_a_usb_problem(world):
    world["arms"] = [_Arm("can0", role="leader"), _Arm("can1", role="follower")]
    world["arm_fresh"] = ["can0"]
    world["arm_stale"] = ["can1"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["device_gone"]
    assert new[0].ident == "can1" and "USB" in new[0].text


def test_all_stopped_at_once_names_both_causes(world):
    """전부 한꺼번에 멈추는 건 개별 USB 문제가 아니다 — 데몬이거나 컨트롤러다.
    확인 방법이 다르므로 **둘 다** 적어준다."""
    world["arms"] = [_Arm("can0"), _Arm("can1")]
    world["arm_stale"] = ["can0", "can1"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["all_gone"]
    assert "systemctl" in new[0].text and "컨트롤러" in new[0].text


def test_a_single_device_is_not_called_all(world):
    """하나뿐이면 "전부"와 "그 하나"를 구분할 수 없다 — 케이블을 보라는 게 맞다."""
    world["arms"] = [_Arm("can1")]
    world["arm_stale"] = ["can1"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["device_gone"]


# ── 아직 한 번도 못 들은 팔 — 사라진 것이 아니다 ────────────────────────────

def test_leaders_that_are_switched_off_are_not_called_gone(world):
    """**회귀** — .117 에서 리더 둘이 꺼져 있었을 뿐인데 "로봇팔 2개가 한꺼번에 사라졌습니다 … 데몬을 먼저 보고"
    가 떴다. 할 일은 팔을 켜는 것이다."""
    world["arms"] = [_Arm("can0", role="leader", responding=False), _Arm("can1"),
                     _Arm("can2", role="leader", responding=False)]
    world["arm_fresh"], world["arm_silent"] = ["can1"], ["can0", "can2"]
    world["apply"]()
    w = W.DeviceWatch()
    new, _ = w.check()
    assert [(a.ident, a.reason) for a in new] == [("can0", "no_signal"), ("can2", "no_signal")]
    assert all("전원" in a.text and "움직여" in a.text and "USB" not in a.text and "systemctl" not in a.text
               for a in new)
    assert all(a.connected for a in world["arms"]), "연결된 팔을 없는 것으로 내렸다"

    world["arm_fresh"], world["arm_silent"] = ["can0", "can1"], ["can2"]      # 하나를 켜고 움직였다
    new, gone = w.check()
    assert new == [] and [a.ident for a in gone] == ["can0"]


def test_a_powered_leader_nobody_moved_is_normal(world):
    """켜진 리더도 움직이기 전엔 조용하다 — 게이트웨이를 재시작할 때마다 경보가 되면 안 된다."""
    world["arms"] = [_Arm("can0", role="leader", responding=True)]
    world["arm_silent"] = ["can0"]
    world["apply"]()
    assert W.DeviceWatch().check() == ([], [])


def test_a_silent_follower_is_told_to_check_power(world):
    """팔로워는 가만히 있어도 보낸다 — 조용하면 전원이나 CAN 이다."""
    world["arms"] = [_Arm("can1", responding=False)]
    world["arm_silent"] = ["can1"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["no_signal"]
    assert "전원" in new[0].text and "CAN" in new[0].text


def test_a_silent_arm_does_not_hide_one_that_stopped(world):
    world["arms"] = [_Arm("can0", role="leader", responding=False), _Arm("can1")]
    world["arm_stale"], world["arm_silent"] = ["can1"], ["can0"]
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert {a.ident: a.reason for a in new} == {"can1": "device_gone", "can0": "no_signal"}


def test_a_dead_daemon_comes_before_silent_arms(world):
    world["arms"] = [_Arm("can0", role="leader", responding=False)]
    world["arm_silent"], world["robotd"] = ["can0"], False
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["daemon_down"]


def test_the_survey_tells_never_published_from_stopped(monkeypatch):
    ages = {"can0": float("inf"), "can1": 0.0, "can2": 60.0}

    class _Reader:
        def __init__(self, iface):
            self.iface = iface

        def age_s(self):
            return ages[self.iface]

    monkeypatch.setattr("piper_shm.arm.list_segments", lambda: [f"{i}.state" for i in ages])
    monkeypatch.setattr("piper_shm.arm.StateReader", _Reader)
    assert W._survey_arms() == ({"can1"}, {"can2"}, {"can0"})


# ── 데몬이 죽은 것과 구분한다 ───────────────────────────────────────────────

def test_dead_daemon_does_not_blame_usb(world):
    """**회귀** — robotd 를 멈췄더니 먼저 "USB 를 확인하세요"가 떴다.
    데몬 문제인데 사용자를 케이블 뽑으러 보내면 안 된다."""
    world["arms"] = [_Arm("can0"), _Arm("can1")]
    world["arm_stale"] = ["can0", "can1"]
    world["robotd"] = False
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["daemon_down"]
    assert "USB" not in new[0].text


def test_dead_daemon_is_reported_even_with_no_segments(world):
    """세그먼트가 하나도 없어도, 쓰겠다고 등록해둔 장치가 있으면 알린다."""
    world["cams"] = [_Cam("rs:1:color", ready=True)]
    world["rsd"] = False
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["daemon_down"]


def test_unregistered_devices_do_not_trigger_daemon_alerts(world):
    """등록도 안 한 장치 때문에 경보가 뜨면 소음이 된다."""
    world["cams"] = [_Cam("rs:1:color", ready=False)]
    world["rsd"] = False
    world["apply"]()
    assert W.DeviceWatch().check() == ([], [])


def test_one_camera_daemon_down_does_not_condemn_the_other(world):
    """rsd 가 죽어도 웹캠은 멀쩡할 수 있다."""
    world["cams"] = [_Cam("rs:1:color"), _Cam("/dev/video2", cam_type="opencv")]
    world["cam_fresh"] = ["dev_video2"]
    world["rsd"] = False
    world["apply"]()
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["daemon_down"]
    assert "rsd" in new[0].name


# ── 전이에서만 ──────────────────────────────────────────────────────────────

def test_repeats_are_not_re_announced(world):
    """2초마다 같은 말을 하면 아무도 안 읽는다."""
    world["arms"] = [_Arm("can0"), _Arm("can1")]
    world["arm_fresh"] = ["can0"]
    world["arm_stale"] = ["can1"]
    world["apply"]()
    w = W.DeviceWatch()
    assert len(w.check()[0]) == 1
    assert w.check() == ([], [])
    assert len(w.alerts()) == 1                  # 현재 목록에는 남는다


def test_recovery_is_announced_and_clears(world):
    world["arms"] = [_Arm("can0"), _Arm("can1")]
    world["arm_fresh"] = ["can0"]
    world["arm_stale"] = ["can1"]
    world["apply"]()
    w = W.DeviceWatch()
    w.check()
    world["arm_fresh"], world["arm_stale"] = ["can0", "can1"], []
    new, gone = w.check()
    assert new == [] and len(gone) == 1 and gone[0].ident == "can1"
    assert w.alerts() == []


# ── 진짜 shm 으로 ───────────────────────────────────────────────────────────

def test_a_stale_segment_is_seen_as_stale():
    """**회귀** — USB 를 뽑아도 세그먼트는 남는다.

        ok, frame = self._cap.read()
        if ok and frame is not None:
            self._publish(frame)        # ← 실패하면 발행만 안 할 뿐

    `stop_publish()` 는 명시적 `disconnect()` 에서만 불리므로 파일은 그대로다.
    그래서 존재가 아니라 **마지막 발행 시각**으로 판정한다.
    """
    import numpy as np
    from piper_shm import Publisher

    name = "pytest_stale_cam"
    pub = Publisher(name, height=4, width=4, channels=3)
    try:
        pub.publish(np.zeros((4, 4, 3), dtype=np.uint8))
        fresh, stale = W._survey_cameras()
        assert name in fresh and name not in stale

        old, W.STALE_S = W.STALE_S, -1.0         # 시간이 흐른 것으로 친다
        try:
            fresh, stale = W._survey_cameras()
            assert name in stale, "파일이 남아 있으면 살아 있다고 본다 — 그게 원래 버그다"
        finally:
            W.STALE_S = old
    finally:
        pub.close()
        try:
            from piper_shm import unlink
            unlink(name)
        except Exception:
            pass


def test_message_text_comes_from_the_backend():
    """화면이 문장을 조립하면 한쪽만 고쳐져 어긋난다 (`usb_warning` 과 같은 규칙)."""
    from pathlib import Path

    assert "USB 연결을 확인하세요" in Path(W.__file__).read_text()
    page = (Path(W.__file__).resolve().parents[3]
            / "frontend/src/components/DeviceAlerts.tsx").read_text()
    body = page.split("*/", 1)[-1]
    # 화면이 "무엇을 하라"는 **문장**을 만들면 안 된다. 경보의 출처 이름(`t('USB')`)은 라벨이지
    # 문장이 아니다 — 예전에는 "USB" 글자 자체를 막았지만, 커널에서 멈춘 USB 경보(`kind: 'usb'`)가
    # 생기면서 그 라벨이 필요해졌다.
    for sentence in ("USB 연결", "확인하세요", "끊겼습니다", "재부팅하세요"):
        assert sentence not in body, f"화면이 문구를 직접 만들고 있다: {sentence!r}"


# ── 데몬이 판정한 것을 먼저 쓴다 ────────────────────────────────────────────

def test_the_daemon_verdict_wins_over_inference(world, monkeypatch):
    """**회귀** — "카메라를 뽑으면 바로 알람이 안 온다".

    게이트웨이가 세그먼트 나이로 추론하면 STALE_S(5초) + 감시 주기(2초)가 걸리고,
    읽기가 계속 성공하는 장치에서는 아예 못 잡는다. 장치를 쥔 데몬은 노드가
    사라진 것을 1초 안에 보므로, 그 판정을 **먼저** 쓴다.
    """
    world["cams"] = [_Cam("/dev/video2", cam_type="opencv", label="탑")]
    world["cam_fresh"] = ["dev_video2"]           # 세그먼트는 아직 신선하다
    world["apply"]()
    monkeypatch.setattr("app.services.v4l2_client.v4l2_hub.lost",
                        lambda: [{"id": "/dev/video2", "at": 1.0}])
    monkeypatch.setattr("app.services.realsense_manager.realsense_hub.lost", lambda: [])
    new, _ = W.DeviceWatch().check()
    assert [a.reason for a in new] == ["device_gone"]
    assert "탑" in new[0].text


def test_daemon_loss_is_declared_on_node_removal():
    """camerad 가 `/dev/videoN` 사라짐을 **결정적 증거**로 삼는가.

    읽기 실패는 일시적일 수 있지만 노드가 없어진 것은 아니다 — USB 를 뽑으면
    커널이 즉시 지운다.
    """
    import ast
    from pathlib import Path

    src = (Path(W.__file__).resolve().parents[3] / "cam/piper_cam/hub.py").read_text()
    loop = next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.FunctionDef) and n.name == "_loop")
    calls = {n.func.attr for n in ast.walk(loop)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    names = {n.func.id for n in ast.walk(loop) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    # 존재 확인은 `_present` 를 거친다 — Linux 는 노드(`os.path.exists`), macOS 는 AVFoundation 목록(avf.present)
    assert "_present" in names, "노드 존재를 안 본다 — 읽기 실패만으로는 늦다"
    assert "_declare_lost" in calls, "결론을 안 내고 계속 돈다"
    from piper_cam import hub

    assert not hub._MAC
    assert hub._present("/dev/null") and not hub._present("/dev/video999"), "Linux 의 존재 확인이 노드가 아니다"


def test_a_scan_thumbnail_is_not_a_fault(world):
    """**회귀** — 스캔만 눌러도 경보가 떴다.

    `probe()` 는 썸네일 한 장을 남기고 장치를 놓는다 (스캔 목록에 그림을 보여주려고).
    그 세그먼트는 **태어날 때부터 멈춰 있다** — 사고가 아니다.
    판정은 관리자가 `connected` 로 아는 것만 본다.
    """
    world["cams"] = [_Cam("rs:1:color", connected=False)]     # 스캔만 했다
    world["cam_stale"] = ["rs_1_color"]                        # 썸네일이 남아 있다
    world["apply"]()
    assert W.DeviceWatch().check() == ([], [])


def test_a_segment_the_manager_never_heard_of_is_ignored(world):
    """남의 잔재나 테스트 산물로 경보가 뜨면 소음이 된다."""
    world["cams"] = []
    world["cam_stale"] = ["dev_video99"]
    world["apply"]()
    assert W.DeviceWatch().check() == ([], [])


# ── 화면이 멈춘 영상을 정상처럼 보여주지 않는가 ─────────────────────────────

def test_streaming_is_a_different_fact_from_having_a_preview():
    """**회귀** — 뽑은 카메라가 카메라 페이지에서 **정상처럼** 보였다.

    세그먼트에 마지막 프레임이 남아 있으면 `has_preview` 는 참이다. 하지만
    스트림은 죽었을 수 있다 — 그 둘은 다른 사실이고, 화면은 후자를 알아야 한다.
    """
    import numpy as np
    from piper_shm import Publisher, unlink

    from app.services.camera_manager import _is_fresh

    name = "pytest_stream_cam"
    pub = Publisher(name, height=4, width=4, channels=3)
    try:
        pub.publish(np.zeros((4, 4, 3), dtype=np.uint8))
        assert _is_fresh(name) is True

        old, W.STALE_S = W.STALE_S, -1.0          # 시간이 흐른 것으로 친다
        try:
            assert _is_fresh(name) is False, "멈춘 세그먼트를 살아 있다고 한다"
        finally:
            W.STALE_S = old
    finally:
        pub.close()
        try:
            unlink(name)
        except Exception:
            pass


def test_the_page_hides_a_dead_stream():
    """`has_preview` 만 보면 멈춘 마지막 프레임을 계속 그린다."""
    import re
    from pathlib import Path

    src = (Path(W.__file__).resolve().parents[3]
           / "frontend/src/pages/CamerasPage.tsx").read_text()
    code = re.sub(r"\{?/\*[\s\S]*?\*/\}?|//.*", "", src)
    assert "streaming === false" in code, "스트림이 죽었는지 안 본다"
    assert "영상 끊김" in code


def test_stale_threshold_has_one_owner():
    """`camera_manager` 가 임계값을 따로 적으면 판정이 갈린다."""
    import inspect

    from app.services import camera_manager as CM

    assert "device_watch import STALE_S" in inspect.getsource(CM._is_fresh)


# ── 상태바 요약 (feature/layout-redesign.md 2단계) ──────────────────────────

def test_summary_counts_what_was_registered_not_what_was_scanned(world):
    """스캔에 뜨는 것과 **이 시스템이 쓰기로 한 것**은 다르다.

    상태바가 답해야 하는 것은 후자다 — 옆에 굴러다니는 웹캠까지 세면 숫자가
    "지금 쓸 수 있는 장치"를 뜻하지 않게 된다.
    """
    world["arms"] = [_Arm("can0"), _Arm("can1", ready=False)]
    world["cams"] = [_Cam("rs:1:color"), _Cam("/dev/video9", ready=False)]
    world["apply"]()

    s = W.DeviceWatch().summary()
    assert s["robots"] == {"ok": 1, "warn": 0}
    assert s["cameras"] == {"ok": 1, "warn": 0}


def test_summary_splits_missing_devices_into_warn(world):
    """없어진 것 — 뽑혔거나 데몬이 모른다.

    `ok` 에 섞어 세면 상태바가 **없는 장치를 있다고 말한다.**
    """
    world["arms"] = [_Arm("can0"), _Arm("can1", connected=False)]
    world["cams"] = [_Cam("rs:1:color", present=False)]
    world["apply"]()

    s = W.DeviceWatch().summary()
    assert s["robots"] == {"ok": 1, "warn": 1}
    assert s["cameras"] == {"ok": 0, "warn": 1}


def test_a_camera_that_is_plugged_in_but_not_opened_is_not_a_warning(world):
    """**회귀** — `present && !connected` 는 정상이다(camera_manager 가 그렇게 정의했다).

    꽂혀 있는데 아직 안 연 것뿐이고, 녹화·추론이 시작할 때 연다. 이걸 경고로 세면
    **게이트웨이를 재시작할 때마다 등록된 카메라가 전부 노랗게 뜬다.** 실제로
    이 코드의 첫 판이 그랬다 — 갓 뜬 인스턴스가 `warn: 3` 을 냈다.

    경보 쪽에서 같은 실수를 이미 했다 (`test_idle_is_not_a_fault`).
    """
    world["cams"] = [_Cam("rs:1:color", connected=False),
                     _Cam("rs:2:color", connected=False)]
    world["apply"]()

    assert W.DeviceWatch().summary()["cameras"] == {"ok": 2, "warn": 0}


def test_summary_cannot_disagree_with_the_alert(world):
    """**이 테스트가 요약을 `device_watch` 에 둔 이유다.**

    개수를 따로 세는 API 를 만들었다면 "경보는 사라졌다는데 상태바는 초록"인
    화면이 만들어질 수 있다. 아무도 안 믿게 되는 종류의 화면이다.

    같은 `check()` 가 판정하고 그 결과를 관리자에 내려놓으므로, 경보가 뜨면
    요약도 같은 방향으로 움직여야 한다.
    """
    world["arms"] = [_Arm("can0")]          # 관리자는 아직 "연결됨"으로 안다
    world["arm_stale"] = ["can0"]           # 그런데 발행이 멈췄다
    world["apply"]()

    watch = W.DeviceWatch()
    assert watch.summary()["robots"] == {"ok": 1, "warn": 0}   # 판정 전

    new, _ = watch.check()
    assert new and new[0].reason == "device_gone"
    s = watch.summary()
    assert s["robots"] == {"ok": 0, "warn": 1}, "경보는 떴는데 요약은 멀쩡하다고 한다"
    assert s["alerts"] == 1


def test_summary_does_not_enumerate_devices_itself(world):
    """요약은 **세지 않는다** — 이미 아는 것을 내놓는다.

    여기서 조사를 다시 돌리면 상태바 폴링이 곧 장치 열거가 되고, 5초마다
    그걸 하게 된다. `check()` 가 2초마다 내려놓은 boolean 만 읽어야 한다.
    """
    import inspect

    src = inspect.getsource(W.DeviceWatch.summary)
    for forbidden in ("_survey_arms", "_survey_cameras", "scan", "lost("):
        assert forbidden not in src, f"요약이 장치를 다시 훑는다: {forbidden}"
