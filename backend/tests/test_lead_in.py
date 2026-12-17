"""앞 정지 재기 — `GET /api/datasets/{id}/lead-in` (feature/idle-trim.md, app/services/lead_in.py).

1. 출발의 정의: 첫 프레임에서 `th` 넘게 벗어난 프레임 → 변화가 `step` 이하인 데까지 되감는다
2. 자를 양 `max(0, start − keep)`, 무출발·출발 0 은 안 자른다. `ranges` 는 `/trim` 에 그대로 넘긴다
3. 엔드포인트: 쓰지 않는다, `/trim` 이 받지 않을 데이터셋은 `refuse` 로 미리 말한다, 플러그인은 `datasets.read`
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import lead_in as L
from app.services.plugins import Grant, registry

FPS = 15


def _still_then_go(n=60, start=10, dim=7, speed=2.0) -> np.ndarray:
    """`start` 까지 가만히, 그다음부터 채널 0 이 프레임마다 `speed` 씩 움직인다."""
    a = np.zeros((n, dim))
    a[start + 1:, 0] = np.arange(1, n - start) * speed
    return a


# ── 1. 출발 ─────────────────────────────────────────────────────────────

def test_departure_is_the_last_still_frame_before_the_move():
    # 10 까지 가만히 → 11 에서 2, 12 에서 4 (> th 3) → 되감아 10
    assert L.departure(_still_then_go(start=10)) == 10
    assert L.departure(_still_then_go(start=0)) == 0


def test_no_move_beyond_th_is_no_departure():
    a = np.zeros((50, 7))
    a[:, 3] = np.linspace(0, 2.9, 50)              # 천천히 2.9 눈금 — th 3 을 못 넘는다
    assert L.departure(a) is None
    assert L.departure(np.zeros((0, 7))) is None


def test_slow_drift_is_not_rewound_and_the_gripper_counts():
    a = np.zeros((80, 7))
    a[:, 6] = np.arange(80) * 0.125                # 그리퍼만, 프레임당 0.125 (≤ step) — 25 에서 3.125 눈금
    assert L.departure(a) == 25                     # 되감을 큰 변화가 없다
    a = np.zeros((40, 7))
    a[21:, 6] = 30.0                                # 그리퍼만 한 번에 연다
    assert L.departure(a) == 20


def test_noise_below_step_before_the_move_does_not_shift_it():
    rng = np.random.default_rng(0)
    a = _still_then_go(start=12) + rng.uniform(-0.1, 0.1, size=(60, 7))
    assert L.departure(a) == 12


# ── 2. 재기 ─────────────────────────────────────────────────────────────

def _dataset(root: Path, eps: list[np.ndarray], *, split: bool = False, with_action: bool = True) -> Path:
    """v3 꼴 — data parquet(`action` fixed_size_list) + info.json. `split` 이면 에피소드 1 을 두 파일에 나눈다."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    (root / "meta").mkdir(parents=True)
    (root / "meta" / "info.json").write_text(json.dumps({"codebase_version": "v3.0", "fps": FPS,
                                                        "total_episodes": len(eps)}))
    rows = [(e, i, a[i]) for e, a in enumerate(eps) for i in range(len(a))]

    def table(rs):
        cols = {"episode_index": [r[0] for r in rs], "frame_index": [r[1] for r in rs]}
        if with_action:
            dim = len(rs[0][2])
            cols["action"] = pa.FixedSizeListArray.from_arrays(
                pa.array(np.concatenate([r[2] for r in rs]).astype(np.float32)), dim)
        return pa.table(cols)

    (root / "data" / "chunk-000").mkdir(parents=True)
    if split:
        cut = len(eps[0]) + len(eps[1]) // 2
        # 뒤쪽 행을 앞 파일에 — 파일 이름 순서와 프레임 순서가 어긋나도 모아서 정렬해야 한다
        pq.write_table(table(rows[cut:]), root / "data" / "chunk-000" / "file-000.parquet")
        pq.write_table(table(rows[:cut]), root / "data" / "chunk-000" / "file-001.parquet")
    else:
        pq.write_table(table(rows), root / "data" / "chunk-000" / "file-000.parquet")
    return root


def test_measure_makes_ranges_for_trim(tmp_path):
    eps = [_still_then_go(60, 10), _still_then_go(45, 1), np.zeros((30, 7)), _still_then_go(50, 20)]
    m = L.measure(_dataset(tmp_path / "ds", eps))
    assert [r["start"] for r in m["episodes"]] == [10, 1, None, 20]
    assert [r["cut"] for r in m["episodes"]] == [8, 0, 0, 18]
    # 남길 범위 — 자르는 에피소드만, 꼬리는 그대로
    assert m["ranges"] == {"0": [8, 59], "3": [18, 49]}
    assert m["no_start"] == [2] and m["episodes_cut"] == 2
    assert m["frames"] == 185 and m["cut_frames"] == 26 and m["cut_pct"] == round(100 * 26 / 185, 2)
    assert m["lead_median_s"] == round(10 / FPS, 2) and m["lead_pct"] == round(100 * 31 / 185, 2)
    assert m["note"] == "lead-in v1 th=3 step=0.3 keep=2" and m["params"]["rule"] == L.RULE


def test_keep_and_th_are_the_callers(tmp_path):
    ds = _dataset(tmp_path / "ds", [_still_then_go(60, 10)])
    assert L.measure(ds, keep=0)["ranges"] == {"0": [10, 59]}
    assert L.measure(ds, keep=20)["ranges"] == {}
    assert L.measure(ds, th=500)["no_start"] == [0]
    assert L.measure(ds, th=5, step=0.5, keep=3)["note"] == "lead-in v1 th=5 step=0.5 keep=3"


def test_an_episode_split_across_files_is_put_back_in_order(tmp_path):
    eps = [_still_then_go(40, 5), _still_then_go(60, 25), _still_then_go(30, 3)]
    m = L.measure(_dataset(tmp_path / "ds", eps, split=True))
    assert [r["start"] for r in m["episodes"]] == [5, 25, 3]
    assert [r["length"] for r in m["episodes"]] == [40, 60, 30]


def test_a_dataset_without_action_is_refused(tmp_path):
    with pytest.raises(ValueError, match="action"):
        L.measure(_dataset(tmp_path / "ds", [np.zeros((5, 7))], with_action=False))
    (tmp_path / "empty" / "meta").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        L.measure(tmp_path / "empty")


# ── 3. 엔드포인트 ──────────────────────────────────────────────────────

@pytest.fixture
def home(tmp_path, monkeypatch):
    from app.core.config import settings

    lerobot = tmp_path / "lerobot"
    monkeypatch.setattr(settings, "lerobot_dir", lerobot)
    monkeypatch.setattr(settings, "datasets_dir", tmp_path / "hub")
    _dataset(lerobot / "user" / "apple", [_still_then_go(60, 10), _still_then_go(50, 20)])
    registry._grants.clear()
    yield lerobot
    registry._grants.clear()


@pytest.fixture
def c():
    return TestClient(app)


def test_the_endpoint_measures_and_writes_nothing(c, home):
    before = sorted(p.relative_to(home) for p in home.rglob("*"))
    r = c.get("/api/datasets/user/apple/lead-in")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ranges"] == {"0": [8, 59], "1": [18, 49]} and body["refuse"] is None
    assert sorted(p.relative_to(home) for p in home.rglob("*")) == before
    assert c.get("/api/datasets/user/apple/lead-in?keep=0").json()["ranges"]["0"] == [10, 59]


def test_what_trim_would_refuse_is_said_up_front(c, home):
    (home / "user" / "apple" / "meta" / "piper_delta.json").write_text(json.dumps({"action_space": "delta_v1"}))
    body = c.get("/api/datasets/user/apple/lead-in").json()
    assert body["refuse"] and "델타" in body["refuse"]
    assert body["ranges"]                               # 재는 것은 된다


@pytest.mark.parametrize("q", ["th=0", "step=-1", "keep=-1", "keep=x"])
def test_bad_parameters(c, home, q):
    assert c.get(f"/api/datasets/user/apple/lead-in?{q}").status_code == 422


def test_missing_and_actionless(c, home):
    assert c.get("/api/datasets/user/none/lead-in").status_code == 404
    _dataset(home / "user" / "noact", [np.zeros((5, 7))], with_action=False)
    assert c.get("/api/datasets/user/noact/lead-in").status_code == 400


def test_a_plugin_reads_it_with_datasets_read(c, home):
    registry._grants["tok"] = Grant(name="ep", scopes=frozenset({"datasets.read"}))
    r = c.get("/api/datasets/user/apple/lead-in", headers={"Authorization": "Bearer tok"})
    assert r.status_code == 200
    assert r.json()["ranges"]
