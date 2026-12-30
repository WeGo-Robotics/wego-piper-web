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


def test_tilt_is_measured_from_straight_down():
    assert R.tilt_deg({"roll": 180.0, "pitch": 0.0}) == pytest.approx(0.0, abs=0.01)
    assert R.tilt_deg({"roll": 173.0, "pitch": 1.7}) == pytest.approx(7.2, abs=0.1)
    assert R.tilt_deg({"roll": 0.0, "pitch": 0.0}) == pytest.approx(180.0)
