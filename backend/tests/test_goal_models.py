"""길 모델 기록 — 단계 · 확인 · 쓰는 것 바꾸기 (feature/ai-ik-solver.md §5-6).

굽기 자체는 `wrapper/goal_bake.py` 가 하고 `test_goal_traj.py` 가 도구를 본다. 여기는 그 결과를 다루는 쪽이다.
"""

import json
import shutil

import numpy as np
import pytest
from fastapi.testclient import TestClient
from piper_robot import goaltraj, ikprior
from piper_robot.armmodel import ArmModel, use_baked

from app.main import app
from app.services import exclusivity as ex
from app.services import goal_models as GM
from app.services.process_manager import ProcessState

pytestmark = pytest.mark.skipif(not (ikprior.DATA_DIR / "piper_goal_traj.npz").is_file(), reason="구운 길 모델이 이 기계에 없다")

GOOD = {"at": 200.0, "seconds": 100, "frames": 1, "episodes": 1,
        "prior": {"ok": 1.0, "iters_p95": 14},
        "path": {"in_demo": {"n": 1000, "demo": 0.98, "ok": 1.0, "end_mm": 0.5, "wrist_mm": 40, "tip_mm": 50},
                 "across": {"n": 1000, "demo": 0.97, "ok": 0.999, "end_mm": 0.5, "wrist_mm": None, "tip_mm": None}}}


class FakeUnit:
    def __init__(self):
        self.state = ProcessState.IDLE
        self.argv, self.alive_after_restart = None, False

    async def start(self, argv, **_kw):
        self.argv, self.state = argv, ProcessState.RUNNING

    async def stop(self):
        self.state = ProcessState.IDLE

    def reattach(self):
        self.state = ProcessState.RUNNING if self.alive_after_restart else ProcessState.IDLE
        return self.alive_after_restart


@pytest.fixture
def unit(tmp_path, monkeypatch):
    u = FakeUnit()
    monkeypatch.setattr(GM.settings, "goal_models_dir", tmp_path / "gm")
    monkeypatch.setattr(GM, "bake_pm", u)
    monkeypatch.setattr(ex, "STATE_PROVIDERS", {ex.Activity.GOAL_BAKE: lambda: u.state == ProcessState.RUNNING})
    monkeypatch.setattr(GM, "candidates", lambda: [
        {"id": f"org/d{i}", "path": f"/x/d{i}", "frames": 10_000, "episodes": 20, "skip": "시뮬" if i == 9 else "",
         "print": f"p{i}"} for i in range(10)])
    yield u
    use_baked(GM.ARM, None)


@pytest.fixture
def api(unit):
    return TestClient(app)


def _bake(api, unit, result=GOOD, name=""):
    """화면이 하듯 시작하고, 유닛이 하듯 끝낸다."""
    r = api.post("/api/goal-models", json={"name": name, "datasets": [f"org/d{i}" for i in range(8)]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    d = GM.root() / rid
    for f in ("piper_goal_traj.npz", "piper_ik_prior.npz"):
        shutil.copy(ikprior.DATA_DIR / f, d / f)
    (d / "result.json").write_text(json.dumps(result))
    unit.state = ProcessState.IDLE
    return rid


def _check_all(api, rid):
    for k in GM.CHECKS:
        assert api.post(f"/api/goal-models/{rid}/checks", json={"key": k}).status_code == 200


def _stage(api, rid):
    return api.get(f"/api/goal-models/{rid}").json()["stage"]


def test_bake_check_use_and_roll_back(api, unit):
    """화면이 하는 한 바퀴 — 굽고, 확인을 채우고, 쓰고, 기본으로 되돌린다."""
    rid = _bake(api, unit)
    assert _stage(api, rid) == "review"
    r = api.post(f"/api/goal-models/{rid}/use")
    assert r.status_code == 409 and "확인" in r.json()["detail"]

    _check_all(api, rid)
    assert api.post(f"/api/goal-models/{rid}/use").status_code == 200
    ls = api.get("/api/goal-models").json()
    assert not ls["shipped_changed"]
    assert ls["current"] == ls["using"] == rid and _stage(api, rid) == "active"
    assert goaltraj.path(GM.ARM).parent == ikprior.folder(GM.ARM) == GM.root() / rid

    assert api.post("/api/goal-models/default/use").status_code == 200
    assert _stage(api, rid) == "retired" and ikprior.folder(GM.ARM) == ikprior.DATA_DIR
    # 한 번 쓴 것은 확인을 다시 묻지 않고 바로 되돌린다
    assert api.post(f"/api/goal-models/{rid}/use").status_code == 200
    assert [a["text"] for a in api.get(f"/api/goal-models/{rid}").json()["activity"]][:3] == ["쓰기로 바꿨습니다", "물러났습니다", "쓰기로 바꿨습니다"]


def test_a_bake_that_misses_a_criterion_cannot_be_used(api, unit):
    bad = json.loads(json.dumps(GOOD))
    bad["path"]["across"]["demo"] = 0.94
    rid = _bake(api, unit, bad)
    d = api.get(f"/api/goal-models/{rid}").json()
    assert d["stage"] == "unfit" and [c["ok"] for c in d["criteria"]].count(False) == 1
    assert api.post(f"/api/goal-models/{rid}/checks", json={"key": "sim"}).status_code == 409
    assert api.post(f"/api/goal-models/{rid}/use").status_code == 409


def test_a_stale_model_falls_back_to_the_shipped_one(api, unit):
    """팔 정의가 바뀌면 쓰던 것이 낡는다. 기동은 되고, 기본으로 돌고, 화면은 그 까닭을 안다."""
    rid = _bake(api, unit)
    _check_all(api, rid)
    api.post(f"/api/goal-models/{rid}/use")
    f = GM.root() / rid / "piper_goal_traj.npz"
    z = dict(np.load(f))
    z["calibration"] = z["calibration"] + 1
    np.savez(f, **z)

    GM.restore()
    ls = api.get("/api/goal-models").json()
    assert ls["current"] == rid and ls["using"] == "default"
    assert "바뀌었습니다" in next(r for r in ls["items"] if r["id"] == rid)["unusable"]
    assert ikprior.folder(GM.ARM) == ikprior.DATA_DIR
    api.post("/api/goal-models/default/use")
    assert api.post(f"/api/goal-models/{rid}/use").status_code == 409


def test_a_bake_survives_a_gateway_restart(api, unit):
    rid = api.post("/api/goal-models", json={"datasets": [f"org/d{i}" for i in range(8)]}).json()["id"]
    assert _stage(api, rid) == "baking"
    unit.state, unit.alive_after_restart = ProcessState.IDLE, True          # 새 프로세스는 유닛을 모른다
    assert GM.restore() and _stage(api, rid) == "baking"
    assert len(api.get(f"/api/goal-models/{rid}").json()["activity"]) == 1

    unit.state = ProcessState.IDLE                                          # 결과 없이 죽었다
    d = api.get(f"/api/goal-models/{rid}").json()
    assert d["stage"] == "failed" and d["activity"][0]["text"] == "굽기가 끝나지 못했습니다"


def test_one_bake_at_a_time_and_not_during_training(api, unit, monkeypatch):
    body = {"datasets": [f"org/d{i}" for i in range(8)]}
    rid = api.post("/api/goal-models", json=body).json()["id"]
    assert api.post("/api/goal-models", json=body).status_code == 409
    assert api.delete(f"/api/goal-models/{rid}").status_code == 409
    assert ex.blocking(ex.Activity.TRAINING) and ex.blocking(ex.Activity.INFERENCE)
    assert api.post(f"/api/goal-models/{rid}/stop").status_code == 200
    assert _stage(api, rid) == "failed"

    monkeypatch.setattr(ex, "STATE_PROVIDERS", {ex.Activity.TRAINING: lambda: True})
    assert api.post("/api/goal-models", json=body).status_code == 409


def test_a_deleted_number_is_not_used_again(api, unit):
    first, second = _bake(api, unit), _bake(api, unit)
    assert (first, second) == ("GM-0001", "GM-0002")
    assert api.delete(f"/api/goal-models/{second}").status_code == 200
    assert api.get(f"/api/goal-models/{second}").status_code == 404
    assert _bake(api, unit) == "GM-0003"


def test_what_cannot_be_deleted(api, unit):
    rid = _bake(api, unit)
    _check_all(api, rid)
    api.post(f"/api/goal-models/{rid}/use")
    assert api.delete(f"/api/goal-models/{rid}").status_code == 409
    assert api.delete("/api/goal-models/default").status_code == 409
    assert api.get("/api/goal-models/GM-..").status_code == 404


def test_a_bake_that_did_not_start_leaves_no_record(api, unit):
    async def broken(argv, **_kw):
        raise RuntimeError("no systemd")
    unit.start = broken
    with pytest.raises(RuntimeError):
        api.post("/api/goal-models", json={"datasets": [f"org/d{i}" for i in range(8)]})
    assert [r["id"] for r in api.get("/api/goal-models").json()["items"]] == ["default"]


def test_too_little_or_unknown_data_is_refused(api, unit):
    for sets in ([], ["org/없음"]):
        assert api.post("/api/goal-models", json={"datasets": sets}).status_code == 400


def test_held_out_sets_are_stable_and_leave_enough_to_learn():
    sets = [{"id": f"org/d{i}", "frames": 1000 * (i + 1)} for i in range(12)]
    held = GM.hold_out(sets)
    share = sum(s["frames"] for s in sets if s["id"] in held) / sum(s["frames"] for s in sets)
    assert held == GM.hold_out(list(reversed(sets))) and 0.15 <= share < 0.45
    assert GM.hold_out(sets[:3]) == []


def test_only_what_a_person_dropped_is_remembered(api, unit):
    """기본으로 꺼 둔 시뮬까지 "지난번에 뺌" 이 되면 까닭을 잃는다."""
    rid = _bake(api, unit)
    assert api.get(f"/api/goal-models/{rid}").json()["excluded"] == ["org/d8"]
    assert GM._last_choice() == {"org/d8"}


def test_datasets_offered_to_the_bake(tmp_path, monkeypatch):
    """PIPER 팔 · 15fps 만 나오고, 시뮬 · 사본 · 시험 데이터는 까닭과 함께 꺼져 나온다. 양팔은 두 팔로 센다."""
    monkeypatch.setattr(GM.settings, "goal_models_dir", tmp_path / "gm")
    one = [f"joint{i}.pos" for i in range(1, 7)] + ["gripper.pos"]
    rows = []

    def add(name, robot="piper_follower", names=one, fps=goaltraj.FPS, **extra):
        d = tmp_path / name / "meta"
        d.mkdir(parents=True)
        (d / "info.json").write_text(json.dumps({"robot_type": robot, "fps": fps,
                                                 "features": {"observation.state": {"shape": [len(names)], "names": names}}}))
        rows.append({"id": name, "path": str(tmp_path / name), "total_frames": 100, "total_episodes": 5, **extra})

    prints = {"org/one_target": "a", "org/one": "a", "org/broken": ""}
    monkeypatch.setattr(GM, "_print", lambda d: prints.get(str(d.relative_to(tmp_path)), str(d)))
    add("org/one_target")
    add("org/one")
    add("org/broken")
    add("org/two", "bi_piper_follower", [f"{s}_{n}" for s in ("left", "right") for n in one])
    add("org/so101", "so101_follower")
    add("org/thirty", fps=30)
    add("org/sim_pick")
    add("org/one_delta", delta=True)
    add("e2e/x")
    from app.services import dataset_scanner
    monkeypatch.setattr(dataset_scanner, "scan_datasets", lambda: rows)
    got = {c["id"]: c for c in GM.candidates()}
    assert {k: v["skip"] for k, v in got.items()} == {
        "org/one_target": "같은 시연이 있음", "org/broken": "읽지 못함", "org/one": "", "org/two": "", "org/sim_pick": "시뮬", "org/one_delta": "손질한 사본", "e2e/x": "시험 데이터"}
    assert got["org/two"]["frames"] == 200 and got["org/one"]["frames"] == 100


def test_the_shipped_model_is_always_listed(api):
    d = api.get("/api/goal-models/default").json()
    assert d["stage"] == "active" and d["sets"] and d["files"] and d["path"]["in_demo"]["demo"] > 0.9
    assert ArmModel.load(GM.ARM).prior is not None


def test_a_new_shipped_model_is_announced_but_not_switched_to(api, unit, monkeypatch):
    rid = _bake(api, unit)
    _check_all(api, rid)
    api.post(f"/api/goal-models/{rid}/use")
    monkeypatch.setattr(GM, "_shipped_hash", lambda: "another")
    ls = api.get("/api/goal-models").json()
    assert ls["shipped_changed"] and ls["using"] == rid


def test_name_and_memo_can_be_edited(api, unit):
    rid = _bake(api, unit, name="처음")
    assert api.put(f"/api/goal-models/{rid}", json={"name": " 둘째 ", "memo": "왼팔만"}).status_code == 200
    d = api.get(f"/api/goal-models/{rid}").json()
    assert (d["name"], d["memo"]) == ("둘째", "왼팔만")


def test_the_fingerprint_matches_the_one_the_tool_uses(tmp_path):
    """도구가 사본으로 보고 버리는 것을 화면도 사본으로 안다. 이름이 아니라 값이고, 뒤에 붙은 값(목표 좌표)은 안 본다."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    q = np.random.default_rng(0).uniform(-90, 90, (3000, 7))

    def put(name, state):
        f = tmp_path / name / "data" / "chunk-000" / "file-000.parquet"
        f.parent.mkdir(parents=True)
        pq.write_table(pa.table({"observation.state": state.astype(np.float32).tolist()}), f)
        return GM._print(tmp_path / name)

    one = put("one", q)
    assert one and one == put("longer", np.vstack([q, q])) == put("target", np.hstack([q, np.ones((3000, 17))]))
    assert one != put("other", q + 1) and GM._print(tmp_path / "none") == ""


def test_choosing_two_copies_records_one(api, unit, monkeypatch):
    was = GM.candidates()
    was[1]["print"] = was[0]["print"]
    monkeypatch.setattr(GM, "candidates", lambda: was)
    rid = api.post("/api/goal-models", json={"datasets": [f"org/d{i}" for i in range(8)]}).json()["id"]
    assert [s["id"] for s in api.get(f"/api/goal-models/{rid}").json()["sets"]].count("org/d1") == 0
