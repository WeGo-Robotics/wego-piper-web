"""프레임 자르기 — `POST /api/datasets/{id}/trim` (feature/idle-trim.md).

어디를 자를지는 부르는 쪽(화면·플러그인·자동 규칙)이 범위로 준다. 이 길은
1. 범위를 에피소드 표에 대 보고, 바로 알 수 있는 거절을 유닛을 띄우기 전에 한다
2. 사본 자리는 늘 게이트웨이의 LeRobot 폴더, 남의 디렉터리는 force 로도 안 지운다
3. 플러그인(`datasets.write`)도 부를 수 있다 — 사본만, force 없이 (feature/plugins.md §5-1)
4. 목록·상세가 자른 사본을 알아본다 — 이름은 변환기와 같아야 한다
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import datasets as R
from app.services.plugins import Grant, registry

LENGTHS = [20, 15, 30]


class FakeEditPM:
    def __init__(self) -> None:
        self.args: list[str] = []

    async def start(self, args):
        self.args = args


def _v3(root: Path, lengths=LENGTHS, version="v3.0") -> Path:
    import pyarrow as pa
    import pyarrow.parquet as pq

    (root / "meta" / "episodes" / "chunk-000").mkdir(parents=True)
    (root / "meta" / "info.json").write_text(json.dumps({"codebase_version": version, "fps": 30,
                                                        "total_episodes": len(lengths), "total_frames": sum(lengths)}))
    pq.write_table(pa.table({"episode_index": list(range(len(lengths))), "length": list(lengths)}),
                   root / "meta" / "episodes" / "chunk-000" / "file-000.parquet")
    return root


@pytest.fixture
def home(tmp_path, monkeypatch):
    from app.core.config import settings

    lerobot = tmp_path / "lerobot"
    monkeypatch.setattr(settings, "lerobot_dir", lerobot)
    monkeypatch.setattr(settings, "datasets_dir", tmp_path / "hub")
    _v3(lerobot / "user" / "apple")
    registry._grants.clear()
    yield lerobot
    registry._grants.clear()


@pytest.fixture
def edit(monkeypatch):
    pm = FakeEditPM()
    monkeypatch.setattr(R, "_edit_pm", pm)
    return pm


@pytest.fixture
def c():
    return TestClient(app)


def _plugin(*scopes: str) -> dict:
    registry._grants["tok"] = Grant(name="ep", scopes=frozenset(scopes))
    return {"Authorization": "Bearer tok"}


def _ranges(args: list[str]) -> dict:
    return json.loads(args[args.index("--ranges") + 1])


# ── 1. 범위 ─────────────────────────────────────────────────────────────

def test_a_person_trims_into_a_copy_next_to_the_gateway_datasets(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [4, 19], "2": [0, 9]}, "note": "앞 정지"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["output_id"] == "user/apple_trim" and body["episodes_trimmed"] == 2
    assert body["frames_before"] == 65 and body["frames_after"] == 65 - 4 - 20
    a = edit.args
    assert a[a.index("-m") + 1] == "lerobot_policy_piper.trim"
    assert a[a.index("-m") + 2] == str(home / "user" / "apple")
    assert a[a.index("--out") + 1] == str(home / "user" / "apple_trim")
    assert _ranges(a) == {"0": [4, 19], "2": [0, 9]}
    assert a[a.index("--by") + 1] == "web" and a[a.index("--note") + 1] == "앞 정지"
    assert "--force" not in a


@pytest.mark.parametrize("ranges", [
    {"0": [4, 20]},          # 마지막 ≥ 길이
    {"0": [5, 4]},           # 첫 > 마지막
    {"0": [-1, 4]},
    {"7": [0, 1]},           # 없는 에피소드
    {"x": [0, 1]},
    {"0": [1]},              # 모양
    {},
])
def test_ranges_outside_the_episodes_are_refused_before_the_unit(c, home, edit, ranges):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": ranges})
    assert r.status_code == 400, ranges
    assert not edit.args


def test_ranges_too_large_for_one_argument_are_refused(c, home, edit, monkeypatch):
    """범위는 인자 하나로 유닛에 간다 — 리눅스는 인자 하나를 128KiB 로 자른다(E2BIG). 유닛이 조용히 못 뜨기 전에 거절."""
    monkeypatch.setattr(R, "_TRIM_RANGES_MAX", 10)
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [4, 19], "2": [0, 9]}})
    assert r.status_code == 400 and not edit.args


def test_a_long_note_is_refused(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [1, 2]}, "note": "x" * 2001})
    assert r.status_code == 400 and not edit.args


# ── 받지 않는 데이터셋 ──────────────────────────────────────────────────

@pytest.mark.parametrize("marker, content", [
    ("piper_delta.json", {"action_space": "delta_v1"}),
    ("piper_target.json", {}),
    ("stage_bake.json", {}),
])
def test_copies_tied_to_their_first_frame_are_refused(c, home, edit, marker, content):
    ds = _v3(home / "user" / "marked")
    (ds / "meta" / marker).write_text(json.dumps(content))
    r = c.post("/api/datasets/user/marked/trim", json={"ranges": {"0": [1, 2]}})
    assert r.status_code == 400, marker
    assert not edit.args


def test_only_v3(c, home, edit):
    _v3(home / "user" / "old", version="v2.1")
    r = c.post("/api/datasets/user/old/trim", json={"ranges": {"0": [1, 2]}})
    assert r.status_code == 400 and "v3" in r.json()["detail"]


def test_missing_dataset(c, home, edit):
    assert c.post("/api/datasets/user/none/trim", json={"ranges": {"0": [1, 2]}}).status_code == 404


# ── 2. 사본 자리 ───────────────────────────────────────────────────────

def test_an_existing_copy_needs_force_and_must_be_a_trim_result(c, home, edit):
    out = home / "user" / "apple_trim" / "meta"
    out.mkdir(parents=True)
    body = {"ranges": {"0": [1, 2]}}
    assert c.post("/api/datasets/user/apple/trim", json=body).status_code == 409
    # 자르기 결과물이 아니면 force 로도 안 지운다
    assert c.post("/api/datasets/user/apple/trim", json={**body, "force": True}).status_code == 409
    assert not edit.args
    (out / "piper_trim.json").write_text("{}")
    r = c.post("/api/datasets/user/apple/trim", json={**body, "force": True})
    assert r.status_code == 200 and edit.args[-1] == "--force"


@pytest.mark.parametrize("bad", ["../etc", "apple", "user/../../x", "user/a b", "/abs/x", "user/apple"])
def test_copy_name_cannot_leave_the_folder_or_be_the_source(c, home, edit, bad):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [1, 2]}, "new_repo_id": bad})
    assert r.status_code == 400, bad
    assert not edit.args


def test_a_named_copy(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"1": [0, 14]}, "new_repo_id": "user/apple_lead"})
    assert r.status_code == 200 and r.json()["output_id"] == "user/apple_lead"
    assert edit.args[edit.args.index("--out") + 1] == str(home / "user" / "apple_lead")


# ── 3. 플러그인 ────────────────────────────────────────────────────────

def test_a_plugin_with_datasets_write_trims_and_is_named(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [1, 2]}}, headers=_plugin("datasets.write"))
    assert r.status_code == 200, r.text
    assert edit.args[edit.args.index("--by") + 1] == "ep"


def test_a_plugin_cannot_force(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [1, 2]}, "force": True},
               headers=_plugin("datasets.write"))
    assert r.status_code == 403 and "force" in r.json()["detail"]
    assert not edit.args


def test_without_the_scope_the_gate_refuses(c, home, edit):
    r = c.post("/api/datasets/user/apple/trim", json={"ranges": {"0": [1, 2]}}, headers=_plugin("datasets.read"))
    assert r.status_code == 403
    assert not edit.args


# ── 4. 목록·상세 ───────────────────────────────────────────────────────

def _marker(ds: Path) -> None:
    (ds / "meta" / "piper_trim.json").write_text(json.dumps({
        "version": 1, "source_repo_id": "user/apple", "by": "ep", "note": "앞 정지", "made_at": "2026-12-17 10:00:00",
        "episodes_total": 3, "episodes_trimmed": 1, "frames_before": 65, "frames_after": 61, "removed_pct": 6.15,
        "episodes": {"0": {"first": 4, "last": 19, "before": 20, "after": 16, "lead_cut": 4, "tail_cut": 0}}}))


def test_trim_info_summarises_and_the_detail_has_the_ranges(home):
    from app.services.dataset_scanner import trim_info

    ds = _v3(home / "user" / "apple_trim")
    assert trim_info(ds) is None
    _marker(ds)
    info = trim_info(ds)
    full = trim_info(ds, full=True)
    assert info is not None and full is not None
    assert info["source"] == "user/apple" and info["frames_after"] == 61 and info["by"] == "ep"
    assert "episodes" not in info                     # 목록에는 요약만
    assert full["episodes"]["0"]["lead_cut"] == 4
    (ds / "meta" / "piper_trim.json").write_text("{broken")
    assert trim_info(ds) == {"source": None, "broken": True}


def test_the_list_and_detail_carry_it(c, home):
    _marker(_v3(home / "user" / "apple_trim"))
    rows = {d["id"]: d for d in c.get("/api/datasets").json()}
    assert rows["user/apple_trim"]["trim"]["source"] == "user/apple"
    assert rows["user/apple"]["trim"] is None
    detail = c.get("/api/datasets/user/apple_trim").json()
    assert detail["trim"]["episodes"]["0"]["first"] == 4


def test_episode_lengths_reads_the_v3_table(home):
    from app.services.dataset_scanner import episode_lengths

    assert episode_lengths(home / "user" / "apple") == {0: 20, 1: 15, 2: 30}
    assert episode_lengths(home / "user" / "nothing") == {}


# ── 계약 ───────────────────────────────────────────────────────────────

def test_names_match_the_converter():
    from app.services.dataset_scanner import TRIM_META_FILE

    TR = pytest.importorskip("lerobot_policy_piper.trim")
    assert TRIM_META_FILE == TR.META_FILE
    assert R.__dict__["TRIM_META_FILE"] == TR.META_FILE
    # 받지 않는 표식 — 게이트웨이와 변환기가 같은 것을 거절한다
    from app.services.target_input import DATASET_META as TARGET
    assert {"piper_delta.json", TARGET, "stage_bake.json"} <= set(TR.REFUSE)


def test_the_args_carry_compact_ranges():
    from app.core.cli_mapping import build_trim_args

    a = build_trim_args("/d/src", "/d/out", {2: (0, 9), 0: (4, 19)}, note="n", by="ep", force=True)
    assert a[a.index("--ranges") + 1] == '{"0":[4,19],"2":[0,9]}'
    assert a[-1] == "--force" and a[a.index("--by") + 1] == "ep"
    assert "--note" not in build_trim_args("/d/src", "/d/out", {0: (1, 2)})
