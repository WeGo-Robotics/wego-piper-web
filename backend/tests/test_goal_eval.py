"""`tools/goal_eval.py` 의 계산 — 자리와 저널 세기 (feature/llm-direct-control.md §7).

모델도 데몬도 안 부른다. 재는 도구가 틀리면 표가 통째로 거짓이 되므로 여기서 따로 본다.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import goal_eval as G  # noqa: E402


def test_spots_do_not_move_when_more_are_asked_for():
    assert G.spots(20)[:5] == G.spots(5)
    assert all(0.28 <= x <= 0.42 and -0.12 <= y <= 0.12 for x, y in G.spots(50))


def test_journal_counts(tmp_path):
    rows = [{"kind": "start"},
            {"kind": "call", "call": "look", "args": {}, "code": "ok"},
            {"kind": "call", "call": "move", "args": {"path": [{"x": 1, "orient": "down"}, {"dz": -5}]}, "code": "ok"},
            {"kind": "call", "call": "move", "args": {"path": [{"x": 1}, {"dz": -90}]}, "code": "floor", "at": 2},
            {"kind": "call", "call": "move", "args": {"path": [{"gripper": 0}]}, "code": "ok"},
            {"kind": "stop", "summary": {"moves": 3, "empty_grasps": 1, "stops": 0}}]
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows))
    got = G.read_journal([p])
    assert (got["moves"], got["empty"], got["rejected"]) == (3, 1, {"floor": 1})
    assert got["path_sizes"] == {"1": 1, "2": 2}
    assert got["kinds"] == {"abs": 2, "rel": 2, "rel_no": 1}     # 집게만 움직인 자세는 어느 쪽도 아니다


def test_a_run_that_never_reached_the_model_is_not_a_failure(tmp_path):
    p = tmp_path / "run.jsonl"
    p.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": "limit",
                             "duration_ms": 1000, "total_cost_usd": 0, "num_turns": 1}))
    assert G.read_stream(p)["api_error"]


def test_wilson_stays_inside_zero_and_one():
    assert G.wilson(20, 20)[1] <= 1.0 + 1e-9 and G.wilson(0, 20)[0] >= -1e-9
    assert G.wilson(20, 20)[0] == pytest.approx(0.839, abs=0.001)
