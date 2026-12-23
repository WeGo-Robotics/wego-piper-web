"""`tools/goal_eval.py` 의 계산 — 자리와 저널 세기 (feature/llm-direct-control.md §7).

모델도 데몬도 안 부른다. 재는 도구가 틀리면 표가 통째로 거짓이 되므로 여기서 따로 본다.
"""

import json
import math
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


# ── 장면 ──

def _at(spec) -> dict:
    return {o["id"]: o for o in spec["objects"]}


def test_the_same_spot_is_always_the_same_scene():
    xy = G.spots(3)[2]
    assert G.scene("hard", 2, xy) == G.scene("hard", 2, xy) != G.scene("hard", 3, xy)
    turn, hard = (_at(G.scene(n, 2, xy))["cube"]["euler_deg"][2] for n in ("turn", "hard"))
    assert turn == hard and 20 <= turn <= 70, "두 장면이 같은 만큼 돌아가 있어야 이웃과 칸막이의 몫이 보인다"
    plain = _at(G.scene("plain", 2, xy))
    assert plain["cube"]["pos"][:2] == list(xy) and plain["cube"]["euler_deg"] == [0, 0, 0] and set(plain) == {"cube", "bin"}


def test_nothing_starts_touching_in_the_hard_scene():
    """처음부터 닿아 있으면 모델이 안 건드려도 밀린다. 큐브 반대각 28mm, 블럭 28mm, 기둥 15mm."""
    for i, xy in enumerate(G.spots(50)):
        o = _at(G.scene("hard", i, xy))
        p = {k: v["pos"][:2] for k, v in o.items()}
        assert math.dist(p["cube"], p["block"]) > 0.08 and math.dist(p["cube"], p["post"]) > 0.08
        assert math.dist(p["block"], p["post"]) > 0.05
        assert min(p[k][1] for k in ("cube", "block", "post")) > -0.08, "칸막이(-0.115)에 붙었다"
        assert p["wall"][1] + 0.01 < -0.10 and p["wall"][1] - 0.01 > G.BIN_XY[1] + G.BIN_HALF, "칸막이가 통에 붙었다"
        assert o["wall"]["movable"] and o["post"]["movable"], "고정물이면 밀어도 표가 안 난다"
