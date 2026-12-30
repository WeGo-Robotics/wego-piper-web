"""R1 의 판정 — 무엇이 합격이고 무엇이 위반인가 (tools/touch_test.py)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import touch_test as R  # noqa: E402

GOOD = {"err": 0, "code": "contact", "reason": "", "z": 52.0, "back_mm": 0.8}


@pytest.mark.parametrize("change, says", [
    ({}, ""),
    ({"z": 70.0}, "헛멈춤"),
    ({"code": "ok"}, "안 섰다"),
    ({"code": "tracking"}, "안 섰다"),
    ({"back_mm": None}, "못 돌아왔다"),
    ({"back_mm": 9.0}, "못 돌아왔다"),
    ({"err": 0x100}, "0x100"),
])
def test_only_a_timely_stop_that_comes_back_passes(change, says):
    got = R.judge(GOOD | change, 50.0)
    assert (says in got) if says else got == ""


def test_the_tip_gap_is_only_for_a_gateway_that_does_not_know_the_real_fingers():
    """옛 게이트웨이는 `tip_mm` 을 안 준다. 새 것에 또 더하면 받침에 안 닿고, 옛 것에 안 더하면 5cm 를 더 누른다."""
    assert R.tip_gap({"follower": "can1", "tip_mm": 142.5}) == 0.0
    assert R.tip_gap({"follower": "can1"}) == R.OLD_TIP_MM
    assert R.tip_gap({"follower": "sim_follower1"}) == 0.0


def test_tilt_is_measured_from_straight_down():
    assert R.tilt_deg({"roll": 180.0, "pitch": 0.0}) == pytest.approx(0.0, abs=0.01)
    assert R.tilt_deg({"roll": 173.0, "pitch": 1.7}) == pytest.approx(7.2, abs=0.1)
    assert R.tilt_deg({"roll": 0.0, "pitch": 0.0}) == pytest.approx(180.0)


BLIND = {"code": "tracking", "reason": "관절 토크가 오지 않습니다 — 닿아도 알 수 없어 섰습니다"}
LAG = {"code": "tracking", "reason": "팔이 목표를 못 따라옵니다"}


class Core:
    """시킨 답을 차례로 준다. 답이 없으면 끝까지 간다."""

    def __init__(self, *answers):
        self.answers, self.z, self.y, self.got = list(answers), 150.0, 0.0, []

    def _motion(self, *_):
        pose = {"x": 0.0, "y": self.y, "z": self.z, "roll": 180.0, "pitch": 0.0, "yaw": 0.0}
        return {"sessions": [{"follower": "a", "state": "holding", "pose": pose, "feel": {"err": 0, "nm": {"joint2": 0.0}}}]}

    def move(self, p):
        self.got.append(p)
        ans, share = self.answers.pop(0) if self.answers else ({"code": "ok", "reason": ""}, 1.0)
        if "z" in p:
            self.z += (p["z"] - self.z) * share
        self.y += p.get("dy", 0.0) * share
        return {**ans, "ok": ans["code"] == "ok", "pose": self._motion()["sessions"][0]["pose"], "torque": {}}


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    made = []

    def make(*answers):
        made.append(R.Rig(Core(*answers), "a", 100.0, tmp_path / "r.jsonl"))
        return made[-1]
    yield make
    for r in made:
        r._stop.set()


def test_a_step_stopped_blind_goes_the_rest(rig):
    r = rig((BLIND, 0.25))
    assert r.move(dy=40)["ok"] and r.core.y == pytest.approx(40.0)
    assert [p["dy"] for p in r.core.got] == [40, 30.0] and r.blinds == 1


def test_a_press_stopped_blind_is_void_but_one_that_lagged_is_a_miss(rig):
    r = rig(({"code": "ok", "reason": ""}, 1.0), (BLIND, 0.5))
    row = r.touch(1, 10)
    assert row["void"] and not row["bad"]
    r = rig(({"code": "ok", "reason": ""}, 1.0), (LAG, 0.5))
    row = r.touch(1, 10)
    assert not row["void"] and "안 섰다" in row["bad"]


def test_a_computer_that_keeps_stalling_ends_it(rig):
    with pytest.raises(R.Stop, match="끊겼다"):
        rig(*[(BLIND, 0.0)] * 20).move(dy=40)
