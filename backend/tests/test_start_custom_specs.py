"""직접 편집한 인자(`/inference/start-custom`)의 `--action-space`·`--target-spec` 을 **wrapper 가 읽는 대로** 읽나.

검사가 띄어 쓴 첫 값만 봤다. argparse 는 `--flag=값` 도 받고 같은 플래그가 여럿이면 **마지막 것**을 쓰고
줄여 쓴 플래그까지 알아들으므로, 검사한 것과 다른 것이 돌 수 있었다. 액션 공간이 어긋나면 팔이 영점 자세로
돌진하거나 두 배 거리로 뛴다. 절대 체크포인트에는 표식이 없어 **여기서 놓치면 wrapper 도 못 막는다.**

기준은 다시 적지 않고 wrapper 의 파서를 꺼내 쓴다 — 어느 쪽이 바뀌어도 여기서 어긋난다.
"""

import argparse
import ast
import asyncio
import json
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.routers import models as M
from app.services import action_space as A
from app.services import target_input as B

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "wrapper"))
import target_input as W  # noqa: E402

DELTA = {"delta_names": ["joint1.pos"], "clamp": {"joint1.pos": 3.0}}
SPEC = {"encoding": "rff_v1", "names": ["target.valid", "target.u", "target.v", "target.cos0", "target.sin0"],
        "freqs": [[1.5, -0.5]], "aspect": 0.75, "state_names": ["joint1.pos"]}
OTHER = {**SPEC, "freqs": [[9.0, 9.0]]}
D, T = json.dumps(DELTA), json.dumps(SPEC)


class _Started(Exception):
    """검사를 다 지나 장치를 준비하러 갔다."""


def _wrapper_parser(name: str) -> argparse.ArgumentParser:
    """wrapper `main()` 에서 파서를 만드는 문장만 실행한다 (lerobot·torch 없이)."""
    main = next(n for n in ast.parse((_REPO / "wrapper" / name).read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    body = []
    for node in main.body:
        if "parse_args" in ast.dump(node):
            break
        body.append(node)
    ns: dict = {"argparse": argparse}
    exec(compile(ast.Module(body=body, type_ignores=[]), name, "exec"), ns)
    return ns["parser"]


def _wrapper_reads(args: list[str]) -> argparse.Namespace | None:
    """wrapper 가 이 인자를 어떻게 읽나. 거절하면 None — 로봇을 만들기 전에 죽는다."""
    base = ["--robot-type", "piper_follower_shm", "--robot-port", "can1"]
    try:
        return _wrapper_parser("lerobot_wrapper.py").parse_args([*base, *args])
    except SystemExit:
        return None


@pytest.fixture
def ckpt(tmp_path, monkeypatch):
    """`ckpt("delta"|"target"|"plain")` → 학습 데이터셋으로 판정되는 체크포인트 (표식은 아직 없다)."""
    from app.core.config import settings

    home = tmp_path / "lerobot"
    monkeypatch.setattr(settings, "lerobot_dir", home)

    def make(kind: str) -> str:
        meta = home / f"org/x_{kind}" / "meta"
        meta.mkdir(parents=True)
        (meta / "info.json").write_text("{}")
        if kind == "delta":
            (meta / A.DATASET_META).write_text(json.dumps({"action_space": "delta_v1", **DELTA}))
        if kind == "target":
            (meta / B.DATASET_META).write_text(json.dumps({"input": "rff_v1", "spec": SPEC}))
        c = tmp_path / kind / "pretrained_model"
        c.mkdir(parents=True)
        (c / "train_config.json").write_text(json.dumps({"dataset": {"repo_id": f"org/x_{kind}", "root": None}}))
        return str(c)
    return make


@pytest.fixture(autouse=True)
def _stop_before_devices(monkeypatch):
    def stop(*_a, **_k):
        raise _Started

    monkeypatch.setattr(M, "require_idle", lambda *_: None)
    monkeypatch.setattr(M, "check_camera_config", stop)


def _start(ckpt: str, flags: list[str]) -> str:
    """거절한 이유. 검사를 다 지났으면 빈 문자열."""
    body = M.InferenceStartCustomRequest(args=["python", "-u", "w.py", "--policy-path", ckpt, *flags])
    try:
        asyncio.run(M.start_inference_custom(body))
    except _Started:
        return ""
    except HTTPException as e:
        assert e.status_code == 400
        return e.detail
    raise AssertionError("검사 뒤에 멈추지 않았다")


# ── 1. 액션 공간 ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("flags", [
    ["--action-space=delta_v1", "--delta-spec", D],                                  # 붙여 썼다
    ["--action-space", "absolute", "--action-space", "delta_v1", "--delta-spec", D],  # 뒤에 덧붙였다
    ["--action-space", "absolute", "--action-space=delta_v1", "--delta-spec", D],
])
def test_an_absolute_checkpoint_never_runs_as_delta(ckpt, flags):
    """현재 + 절대 목표 = 두 배 거리 점프. 절대 체크포인트에는 표식이 없어 wrapper 는 인자를 믿는다."""
    assert _wrapper_reads(["--policy-path", "x", *flags]).action_space == "delta_v1"
    assert "액션 공간이 어긋납니다" in _start(ckpt("plain"), flags)


@pytest.mark.parametrize("tail", [["--action-space", "absolute"], ["--action-space=absolute"]])
@pytest.mark.parametrize("head", [["--action-space", "delta_v1"], ["--action-space=delta_v1"]])
def test_a_delta_checkpoint_never_runs_as_absolute(ckpt, head, tail):
    """액션 ≈ 0 이 절대 목표가 된다 — 팔이 영점 자세로 돌진한다."""
    flags = [*head, "--delta-spec", D, *tail]
    assert _wrapper_reads(["--policy-path", "x", *flags]).action_space == "absolute"
    assert "액션 공간이 어긋납니다" in _start(ckpt("delta"), flags)


@pytest.mark.parametrize("kind, flags", [
    ("delta", ["--action-space", "delta_v1", "--delta-spec", D]),
    ("delta", ["--action-space=delta_v1", f"--delta-spec={D}"]),                     # 예전에는 거절됐다
    ("delta", ["--action-space", "absolute", "--action-space=delta_v1", "--delta-spec", D]),
    ("plain", []),
    ("plain", ["--action-space", "absolute"]),
    ("plain", ["--action-space", "delta_v1", "--action-space=absolute"]),
])
def test_a_command_that_runs_the_right_space_still_starts(ckpt, kind, flags):
    c = ckpt(kind)
    assert _start(c, flags) == ""
    assert _wrapper_reads(["--policy-path", c, *flags]).action_space == A.resolve(Path(c))["action_space"]


def test_an_emptied_value_is_not_taken_for_absolute(ckpt):
    """wrapper 는 빈 값을 거절한다 — 없는 것으로 읽고 팔까지 준비할 이유가 없다."""
    flags = ["--action-space="]
    assert _wrapper_reads(["--policy-path", "x", *flags]) is None
    assert "액션 공간이 어긋납니다" in _start(ckpt("plain"), flags)


# ── 2. 목표 사양 ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("flags", [
    [f"--target-spec={json.dumps(OTHER)}"],
    ["--target-spec", T, "--target-spec", json.dumps(OTHER)],
    ["--target-spec", T, f"--target-spec={json.dumps(OTHER)}"],
])
def test_a_changed_spec_is_refused_however_it_is_written(ckpt, flags):
    assert json.loads(_wrapper_reads(["--policy-path", "x", *flags]).target_spec) == OTHER
    assert "학습 사양과 다릅니다" in _start(ckpt("target"), flags)


@pytest.mark.parametrize("key, value", [
    ("names", SPEC["names"][1:]), ("freqs", [[1.5, 0.5]]), ("aspect", 0.5625), ("aspect", None)])
def test_everything_the_wrapper_compares_is_compared_here(ckpt, key, value):
    """첫 실행에는 표식이 없어 wrapper 가 대조할 것이 없다 — 종횡비만 바뀌면 목표가 다른 자리로 들어갔다."""
    changed = {k: v for k, v in {**SPEC, key: value}.items() if v is not None}
    assert not W.same_spec(SPEC, changed)
    assert "학습 사양과 다릅니다" in _start(ckpt("target"), ["--target-spec", json.dumps(changed)])


@pytest.mark.parametrize("flags", [["--target-spec="], ["--target-spec", ""], ["--target-spec", T, "--target-spec="]])
def test_an_emptied_spec_is_a_missing_spec(ckpt, flags):
    """wrapper 는 빈 값을 '사양 없음' 으로 읽는다."""
    assert not _wrapper_reads(["--policy-path", "x", *flags]).target_spec
    assert "--target-spec 이 없습니다" in _start(ckpt("target"), flags)


@pytest.mark.parametrize("flags", [["--target-spec", T], [f"--target-spec={T}"]])
def test_a_checkpoint_without_target_input_takes_no_spec(ckpt, flags):
    assert "받지 않는데" in _start(ckpt("plain"), flags)


@pytest.mark.parametrize("flags", [
    ["--target-spec", T], [f"--target-spec={T}"],
    ["--target-spec", json.dumps(OTHER), "--target-spec", T]])
def test_the_trained_spec_still_starts(ckpt, flags):
    assert _start(ckpt("target"), flags) == ""


# ── 3. 줄여 쓴 플래그 ────────────────────────────────────────────────────

@pytest.mark.parametrize("wrapper, full, short", [
    ("lerobot_wrapper.py", ["--policy-path", "a", "--robot-type", "t", "--robot-port", "p"], extra)
    for extra in (["--action", "delta_v1"], ["--target={}"], ["--policy-pa", "b"], ["--cam={}"])
] + [
    ("grpc_wrapper.py", ["--server-address", "s", "--robot-type", "t", "--pretrained-path", "a"], extra)
    for extra in (["--pretrained", "b"], ["--cam={}"])
])
def test_the_wrapper_refuses_abbreviated_flags(wrapper, full, short, capsys):
    """argparse 는 앞부분만 맞아도 그 플래그로 읽는다 — 게이트웨이가 못 보는 이름으로 검사를 지나간다."""
    p = _wrapper_parser(wrapper)
    p.parse_args(full)                       # 온전한 이름은 그대로 된다
    with pytest.raises(SystemExit):
        p.parse_args([*full, *short])
    assert "unrecognized arguments" in capsys.readouterr().err
