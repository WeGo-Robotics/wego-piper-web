"""프레임 자르기 (feature/idle-trim.md) — LeRobot 으로 만든 작은 합성 데이터셋에서.

1. 남긴 값이 원본의 그 구간이고, 번호(frame_index·timestamp·index)가 다시 이어진다
2. 표(에피소드 표·info·stats)가 남긴 프레임의 것이다
3. 영상은 다시 만들지 않는다 — 시각을 옮겨, 남긴 프레임이 원본의 그 프레임 그림이다
4. 사이드카: 표식, 페이즈 라벨은 당기고 신호는 버린다, 나머지는 따라간다
5. 거절: 델타·목표·구운 사본 / 범위 밖 / 남의 디렉터리 덮어쓰기 / 실패하면 아무것도 안 남긴다
"""

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("lerobot")
pq = pytest.importorskip("pyarrow.parquet")

from lerobot.datasets.lerobot_dataset import LeRobotDataset  # noqa: E402

from lerobot_policy_piper import trim as TR  # noqa: E402

NAMES = [f"joint{i}.pos" for i in range(1, 7)] + ["gripper.pos"]
T = 12
FPS = 10
CAM = "observation.images.top"
RANGES = {0: (3, 9), 2: (0, 5)}          # 0 은 앞·뒤, 2 는 뒤만. 1 은 통째로 남는다


def _quiet(*_a) -> None:
    pass


def _make(root: Path, n_eps=3, seed=0, video=False) -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """`root` 에 데이터셋을 만들고 에피소드별 (action, state) 를 돌려준다. 영상은 프레임마다 밝기가 다르다."""
    feats = {"action": {"dtype": "float32", "shape": (7,), "names": NAMES},
             "observation.state": {"dtype": "float32", "shape": (7,), "names": NAMES}}
    if video:
        feats[CAM] = {"dtype": "video", "shape": (32, 32, 3), "names": ["height", "width", "channels"]}
    ds = LeRobotDataset.create(f"{root.parent.name}/{root.name}", fps=FPS, features=feats, root=root,
                               use_videos=video)
    rng = np.random.default_rng(seed)
    out = {}
    for e in range(n_eps):
        a = (np.cumsum(rng.normal(size=(T, 7)), 0) * 3).astype(np.float32)
        s = (a + rng.normal(scale=0.2, size=a.shape)).astype(np.float32)
        for t in range(T):
            frame = {"action": a[t], "observation.state": s[t], "task": "pick"}
            if video:
                frame[CAM] = np.full((32, 32, 3), _shade(e, t), np.uint8)
            ds.add_frame(frame)
        ds.save_episode()
        out[e] = (a, s)
    ds.finalize()
    return out


def _shade(e: int, t: int) -> int:
    return 10 + (e * T + t) * 6


def _labels(root: Path) -> None:
    (root / "meta" / "phase_labels.json").write_text(json.dumps({"version": 1, "phases": ["reach", "grasp"], "episodes": {
        "0": {"segments": [[0, 4, 0], [5, 11, 1]], "frames": T, "reviewed": True},
        "1": {"segments": [[0, 11, 0]], "frames": T},
        "2": {"segments": [[0, 2, 0], [3, 7, 1], [8, 11, 0]], "frames": T}}}))
    (root / "meta" / "phase_signals.parquet").write_bytes(b"x")
    (root / "meta" / "piper_notes.json").write_text(json.dumps({"0": "메모"}))


@pytest.fixture()
def trimmed(tmp_path):
    src = tmp_path / "org" / "toy"
    eps = _make(src)
    _labels(src)
    dst = src.with_name("toy_trim")
    summary = TR.convert(src, dst, RANGES, note="앞 정지", by="web", log=_quiet)
    return src, dst, eps, summary


def _table(root: Path):
    return pq.read_table(sorted((root / "data").glob("*/*.parquet"))[0])


def _episodes(root: Path):
    return pq.read_table(sorted((root / "meta" / "episodes").glob("*/*.parquet"))[0]).to_pylist()


def _kept(eps, e):
    first, last = RANGES.get(e, (0, T - 1))
    a, s = eps[e]
    return a[first:last + 1], s[first:last + 1]


# ── 범위 ───────────────────────────────────────────────────────────────

def test_ranges_are_parsed_and_their_shape_is_checked():
    assert TR.parse_ranges('{"3": [5, 290]}') == {3: (5, 290)}
    for bad in ('{"0": [5, 4]}', '{"0": [-1, 3]}', '{"0": [1]}', '{"0": "a"}', "{}", "[]"):
        with pytest.raises(ValueError):
            TR.parse_ranges(bad)


def test_the_plan_counts_what_goes(tmp_path):
    src = tmp_path / "org" / "toy"
    _make(src)
    p = TR.plan(src, RANGES)
    assert p["frames_before"] == 3 * T and p["frames_after"] == 7 + T + 6
    assert p["episodes"][0] == {"first": 3, "last": 9, "before": T, "after": 7, "lead_cut": 3, "tail_cut": 2}
    assert not (tmp_path / "org" / "toy_trim").exists()
    for bad in ({5: (0, 1)}, {0: (0, T)}):
        with pytest.raises(ValueError, match="에피소드 밖"):
            TR.plan(src, bad)


def test_segments_are_cut_to_the_range_and_pulled_to_zero():
    segs = [[0, 2, 0], [3, 7, 1], [8, 11, 0]]
    assert TR.shift_segments(segs, 3, 9) == [[0, 4, 1], [5, 6, 0]]
    assert TR.shift_segments(segs, 0, 2) == [[0, 2, 0]]


# ── 1. 값과 번호 ───────────────────────────────────────────────────────

def test_kept_values_are_the_original_slice_and_numbering_restarts(trimmed):
    _, dst, eps, _ = trimmed
    t = _table(dst)
    ep = np.asarray(t.column("episode_index").to_pylist())
    act = np.stack(t.column("action").to_pylist())
    state = np.stack(t.column("observation.state").to_pylist())
    fr = np.asarray(t.column("frame_index").to_pylist())
    ts = np.asarray(t.column("timestamp").to_pylist())
    assert np.array_equal(np.asarray(t.column("index").to_pylist()), np.arange(len(t)))
    for e in eps:
        m = ep == e
        a, s = _kept(eps, e)
        assert np.array_equal(act[m], a) and np.array_equal(state[m], s)
        assert np.array_equal(fr[m], np.arange(len(a)))
        assert np.allclose(ts[m], np.arange(len(a)) / FPS, atol=1e-5)


# ── 2. 표 ───────────────────────────────────────────────────────────────

def test_episode_table_info_and_stats_describe_the_kept_frames(trimmed):
    src, dst, eps, _ = trimmed
    rows = _episodes(dst)
    lengths = [r["length"] for r in rows]
    assert lengths == [7, T, 6]
    assert [r["dataset_from_index"] for r in rows] == [0, 7, 7 + T]
    assert [r["dataset_to_index"] for r in rows] == [7, 7 + T, 7 + T + 6]
    info = json.loads((dst / "meta" / "info.json").read_text())
    assert info["total_frames"] == sum(lengths)
    assert info["total_episodes"] == 3
    # 에피소드 통계 — 남긴 프레임의 것
    for r, e in zip(rows, eps):
        a, _ = _kept(eps, e)
        assert np.allclose(r["stats/action/mean"], a.mean(0), atol=1e-4)
        assert r["stats/action/count"] == [len(a)]
    # 전체 통계 — 학습 정규화가 이것을 읽는다
    all_a = np.concatenate([_kept(eps, e)[0] for e in eps])
    stats = json.loads((dst / "meta" / "stats.json").read_text())
    assert np.allclose(stats["action"]["mean"], all_a.mean(0), atol=1e-4)
    assert np.allclose(stats["action"]["min"], all_a.min(0), atol=1e-5)
    assert np.allclose(stats["action"]["max"], all_a.max(0), atol=1e-5)
    # 원본은 그대로
    assert json.loads((src / "meta" / "info.json").read_text())["total_frames"] == 3 * T


def test_lerobot_loads_the_trimmed_copy(trimmed):
    _, dst, eps, summary = trimmed
    ds = LeRobotDataset(f"{dst.parent.name}/{dst.name}", root=dst)
    assert len(ds) == summary["frames_after"]
    a0, _ = _kept(eps, 0)
    assert np.allclose(ds[0]["action"].numpy(), a0[0]) and np.allclose(ds[6]["action"].numpy(), a0[-1])
    a2, _ = _kept(eps, 2)
    assert np.allclose(ds[len(ds) - 1]["action"].numpy(), a2[-1])


# ── 3. 영상 ─────────────────────────────────────────────────────────────

def test_video_frames_are_the_originals_without_reencoding(tmp_path):
    src = tmp_path / "org" / "vid"
    _make(src, video=True)
    dst = src.with_name("vid_trim")
    TR.convert(src, dst, RANGES, log=_quiet)          # 변환기 스스로의 픽셀 검증(_verify_loader)도 돈다
    mp4s = sorted((src / "videos").rglob("*.mp4"))
    for f in mp4s:
        g = dst / "videos" / f.relative_to(src / "videos")
        assert g.read_bytes() == f.read_bytes()    # 다시 만들지 않았다 — 같은 바이트(링크)
    rows = _episodes(dst)
    orig = _episodes(src)
    for r, o in zip(rows, orig):
        first, last = RANGES.get(r["episode_index"], (0, T - 1))
        assert r[f"videos/{CAM}/from_timestamp"] == pytest.approx(o[f"videos/{CAM}/from_timestamp"] + first / FPS)
        assert r[f"videos/{CAM}/to_timestamp"] == pytest.approx(r[f"videos/{CAM}/from_timestamp"] + (last - first + 1) / FPS)
    ds = LeRobotDataset("org/vid_trim", root=dst, video_backend=TR.video_backend())
    i = 0
    for e in range(3):
        first, last = RANGES.get(e, (0, T - 1))
        for t in range(first, last + 1):
            shade = float(ds[i][CAM].mean()) * 255
            assert shade == pytest.approx(_shade(e, t), abs=4), f"에피소드 {e} 프레임 {t} 의 그림이 아니다"
            i += 1


# ── 4. 사이드카 ─────────────────────────────────────────────────────────

def test_marker_records_the_ranges_and_who(trimmed):
    _, dst, _, summary = trimmed
    meta = json.loads((dst / "meta" / TR.META_FILE).read_text())
    assert meta["source_repo_id"] == "org/toy" and meta["by"] == "web" and meta["note"] == "앞 정지"
    assert meta["frames_before"] == summary["frames_before"] and meta["frames_after"] == summary["frames_after"]
    assert meta["episodes"]["0"]["first"] == 3 and meta["episodes"]["2"]["tail_cut"] == T - 6
    assert set(meta["episodes"]) == {"0", "2"}


def test_phase_labels_follow_signals_go_other_sidecars_stay(trimmed):
    src, dst, _, _ = trimmed
    labels = json.loads((dst / "meta" / "phase_labels.json").read_text())["episodes"]
    assert labels["0"]["segments"] == [[0, 1, 0], [2, 6, 1]] and labels["0"]["frames"] == 7
    assert labels["0"]["reviewed"] is True                      # 사람이 본 표시는 살린다
    assert labels["1"]["segments"] == [[0, 11, 0]]              # 안 자른 에피소드는 그대로
    assert labels["2"]["segments"] == [[0, 2, 0], [3, 5, 1]]
    assert not (dst / "meta" / "phase_signals.parquet").exists()
    assert (dst / "meta" / "piper_notes.json").read_text() == (src / "meta" / "piper_notes.json").read_text()


# ── 5. 거절 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("marker, what", [("piper_delta.json", "델타"), ("piper_target.json", "목표"),
                                          ("stage_bake.json", "구운")])
def test_refuses_copies_tied_to_their_first_frame(tmp_path, marker, what):
    src = tmp_path / "org" / "toy"
    _make(src, n_eps=1)
    (src / "meta" / marker).write_text("{}")
    with pytest.raises(ValueError, match=what):
        TR.convert(src, src.with_name("toy_trim"), {0: (1, 5)}, verify=False)
    assert not src.with_name("toy_trim").exists()


def test_force_only_replaces_its_own_output(trimmed, tmp_path):
    src, dst, _, _ = trimmed
    with pytest.raises(FileExistsError):
        TR.convert(src, dst, RANGES, verify=False)
    TR.convert(src, dst, {1: (2, 3)}, force=True, verify=False, log=_quiet)    # 우리 것이면 다시 만든다
    assert set(json.loads((dst / "meta" / TR.META_FILE).read_text())["episodes"]) == {"1"}
    foreign = tmp_path / "org" / "someone_elses"
    foreign.mkdir()
    with pytest.raises(FileExistsError, match="결과물이 아니다"):
        TR.convert(src, foreign, RANGES, force=True, verify=False)
    assert foreign.is_dir()


def test_a_failed_conversion_leaves_nothing(trimmed, monkeypatch):
    src, _, _, _ = trimmed
    out = src.with_name("toy_broken")

    def boom(*_a, **_k):
        raise RuntimeError("검증 실패 흉내")

    monkeypatch.setattr(TR, "_verify_loader", boom)
    with pytest.raises(RuntimeError):
        TR.convert(src, out, RANGES)
    assert not out.exists()
    shutil.rmtree(out, ignore_errors=True)


def test_cli_dry_run_writes_nothing(trimmed, capsys):
    src, _, _, _ = trimmed
    out = src.with_name("toy_dry")
    assert TR.main([str(src), "--ranges", '{"0": [1, 2]}', "--out", str(out), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["frames_after"] == 2 + 2 * T
    assert not out.exists()
    assert TR.main([str(src), "--ranges", '{"0": [1, 99]}', "--out", str(out)]) == 1
    assert not out.exists()
