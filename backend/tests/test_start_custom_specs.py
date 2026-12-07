"""직접 편집한 인자(`/inference/start-custom`)의 `--action-space`·`--delta-spec`·`--target-spec`·`--extra-policies` 를 **wrapper 가 읽는 대로** 읽나.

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
from delta_action import DeltaRestorer  # noqa: E402
from policy_slots import parse_extra  # noqa: E402

# joint2 는 학습 상한이 없다 — 데이터가 한 프레임짜리 에피소드뿐이면 변환기가 None 으로 둔다
DELTA = {"delta_names": ["joint1.pos", "joint2.pos"], "clamp": {"joint1.pos": 3.0, "joint2.pos": None}}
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
    made: dict[str, str] = {}

    def make(kind: str) -> str:
        if kind in made:
            return made[kind]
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
        made[kind] = str(c)
        return made[kind]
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


# ── 2. 델타 사양 ─────────────────────────────────────────────────────────
# 표식은 액션 공간만 대조한다 — 채널·상한을 고친 것은 wrapper 가 모른다.

def _delta_start(spec) -> str:
    raw = spec if isinstance(spec, str) else json.dumps(spec)
    return _start(_DELTA_CKPT, ["--action-space", "delta_v1", "--delta-spec", raw])


@pytest.fixture
def delta_ckpt(ckpt):
    global _DELTA_CKPT
    _DELTA_CKPT = ckpt("delta")


def _clamp(**kw):
    return {**DELTA, "clamp": {**DELTA["clamp"], **kw}}


@pytest.mark.parametrize("flags, word", [
    (["--action-space", "delta_v1"], "--delta-spec 이 없습니다"),
    (["--action-space", "delta_v1", "--delta-spec="], "--delta-spec 이 없습니다"),
    (["--action-space", "delta_v1", "--delta-spec", D,
      f"--delta-spec={json.dumps({**DELTA, 'delta_names': ['joint1.pos']})}"], "채널이 학습과 다릅니다"),
])
def test_the_delta_spec_is_read_the_way_the_wrapper_reads_it(ckpt, flags, word):
    assert word in _start(ckpt("delta"), flags)


@pytest.mark.parametrize("names", [
    ["joint1.pos"],                                       # 빠진 채널 — 델타가 절대 위치로 읽혀 그 관절이 영점으로 간다
    ["joint1.pos", "joint2.pos", "joint3.pos"],           # 남는 채널 — 절대 위치를 델타로 더해 뛴다
    ["joint2.pos", "joint1.pos"],                         # 똑같아야 한다 — 고칠 이유가 없다
    [],
])
def test_the_channels_must_be_the_trained_ones(delta_ckpt, names):
    assert "채널이 학습과 다릅니다" in _delta_start({**DELTA, "delta_names": names})


def test_a_dropped_channel_would_send_that_joint_to_zero():
    """왜 막는가 — joint2 가 60 에 있고 정책이 '그대로' 라고 해도 목표가 0 이 된다."""
    names = ["joint1.pos", "joint2.pos", "gripper.pos"]
    full = DeltaRestorer(names, DELTA["delta_names"], DELTA["clamp"])
    part = DeltaRestorer(names, ["joint1.pos"], DELTA["clamp"])
    still = [[0.0, 0.0, 30.0]]
    assert full.restore(still, full.anchor({"joint1.pos": 40, "joint2.pos": 60})).tolist() == [[40, 60, 30]]
    assert part.restore(still, part.anchor({"joint1.pos": 40, "joint2.pos": 60})).tolist() == [[40, 0, 30]]


@pytest.mark.parametrize("spec, word", [
    (_clamp(**{"joint1.pos": 5.0}), "낮추기만"),            # 올렸다
    (_clamp(**{"joint1.pos": None}), "낮추기만"),           # 지웠다 = 무한
    ({k: v for k, v in DELTA.items() if k != "clamp"}, "낮추기만"),
    ('{"delta_names": ["joint1.pos", "joint2.pos"], "clamp": {"joint1.pos": NaN}}', "0 이상의 수"),
    ('{"delta_names": ["joint1.pos", "joint2.pos"], "clamp": {"joint1.pos": 3.0, "joint2.pos": Infinity}}', "0 이상의 수"),
    (_clamp(**{"joint1.pos": -1.0}), "0 이상의 수"),
    (_clamp(**{"joint2.pos": -1.0}), "0 이상의 수"),
    (_clamp(**{"joint1.pos": "2"}), "0 이상의 수"),
    (_clamp(**{"joint1.pos": True}), "0 이상의 수"),
    ({**DELTA, "clamp": [3.0]}, "읽을 수 없습니다"),
    ("[]", "읽을 수 없습니다"),
    ("{깨짐", "읽을 수 없습니다"),
])
def test_a_limit_can_only_come_down(delta_ckpt, spec, word):
    assert word in _delta_start(spec)


@pytest.mark.parametrize("spec", [
    DELTA,
    _clamp(**{"joint1.pos": 1.0}),                        # 더 천천히
    _clamp(**{"joint1.pos": 0}),                          # 그 관절을 세운다
    _clamp(**{"joint2.pos": 2.0}),                        # 상한이 없던 채널에 건다
    _clamp(**{"joint1.pos": 3}),                          # 같은 값 (정수로 적었다)
    _clamp(**{"gripper.pos": 99.0}),                      # 델타 채널이 아닌 이름 — wrapper 가 안 본다
    {**DELTA, "note": "x"},
])
def test_what_runs_no_faster_than_the_demos_still_starts(delta_ckpt, spec):
    assert _delta_start(spec) == ""
    # 그리고 실제로 데모보다 큰 한 스텝을 보내지 않는다 — wrapper 의 복원기로 잰다
    names = ["joint1.pos", "joint2.pos"]
    got = json.loads(_wrapper_reads(["--policy-path", "x", "--delta-spec", json.dumps(spec)]).delta_spec)
    r = DeltaRestorer(names, got["delta_names"], dict(got.get("clamp") or {}))
    step = r.restore([[50.0, 50.0]], r.anchor({"joint1.pos": 0, "joint2.pos": 0}))[0]
    assert abs(step[0]) <= DELTA["clamp"]["joint1.pos"]


def test_an_absolute_checkpoint_ignores_the_delta_spec(ckpt):
    """wrapper 는 델타일 때만 읽는다 — 남아 있어도 해가 없다."""
    assert _start(ckpt("plain"), ["--delta-spec", "{깨짐"]) == ""


# ── 3. 목표 사양 ─────────────────────────────────────────────────────────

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


# ── 4. 더 올린 정책 ──────────────────────────────────────────────────────
# 버스로 바꾸는 순간 그 정책이 돈다 — 첫 정책과 같은 사고가 난다. wrapper 는 표식만 대조하므로 절대 체크포인트와
# 첫 실행(표식이 아직 없다)은 여기서만 잡힌다.

def _with_extra(ckpt, *items, raw=None) -> str:
    """첫 정책은 절대 체크포인트 그대로 두고 `--extra-policies` 만 고친다."""
    value = raw if raw is not None else json.dumps(list(items))
    return _start(ckpt("plain"), ["--extra-policies", value])


def _slot(path, name="b", **kw):
    return {"name": name, "path": path, **kw}


@pytest.mark.parametrize("kind, fields", [
    ("delta", {}),                                                    # 빠지면 wrapper 는 절대로 읽는다
    ("delta", {"action_space": "absolute", "delta_spec": DELTA}),
    ("delta", {"action_space": "", "delta_spec": DELTA}),
    ("plain", {"action_space": "delta_v1", "delta_spec": DELTA}),
])
def test_an_extra_policy_runs_in_its_own_action_space(ckpt, kind, fields):
    path = ckpt(kind)
    read = parse_extra(json.dumps([_slot(path, **fields)]), "main")[0]["action_space"]
    assert read != A.resolve(Path(path))["action_space"], "wrapper 가 이렇게 읽지 않는다 — 시험이 틀렸다"
    assert "정책 b 의 액션 공간이 어긋납니다" in _with_extra(ckpt, _slot(path, **fields))


@pytest.mark.parametrize("delta_spec, word", [
    (None, "b.delta_spec (--extra-policies) 이 없습니다"),
    ({**DELTA, "delta_names": ["joint1.pos"]}, "채널이 학습과 다릅니다"),
    ({**DELTA, "clamp": {**DELTA["clamp"], "joint1.pos": 9.0}}, "낮추기만"),
    (json.dumps(DELTA), "읽을 수 없습니다"),                         # 문자열로 적었다 — wrapper 는 객체로 쓴다
])
def test_an_extra_delta_policy_keeps_its_channels_and_limits(ckpt, delta_spec, word):
    fields = {"action_space": "delta_v1", **({"delta_spec": delta_spec} if delta_spec is not None else {})}
    detail = _with_extra(ckpt, _slot(ckpt("delta"), **fields))
    assert word in detail and "--extra-policies" in detail


@pytest.mark.parametrize("kind, target_spec, word", [
    ("target", None, "b.target_spec (--extra-policies) 이 없습니다"),
    ("target", OTHER, "학습 사양과 다릅니다"),
    ("target", {**SPEC, "aspect": 0.5625}, "학습 사양과 다릅니다"),
    ("plain", SPEC, "받지 않는데"),
])
def test_an_extra_target_policy_keeps_its_spec(ckpt, kind, target_spec, word):
    fields = {"target_spec": target_spec} if target_spec is not None else {}
    assert word in _with_extra(ckpt, _slot(ckpt(kind), **fields))


def test_an_extra_policy_whose_dataset_is_gone_is_refused(ckpt, tmp_path):
    ckpt("plain")                                                     # lerobot_dir 를 잡는다
    gone = tmp_path / "gone" / "pretrained_model"
    gone.mkdir(parents=True)
    (gone / "train_config.json").write_text(json.dumps({"dataset": {"repo_id": "org/lost_delta", "root": None}}))
    assert "찾을 수 없어" in _with_extra(ckpt, _slot(str(gone)))


def test_an_extra_policy_with_a_broken_checkpoint_is_refused(ckpt, monkeypatch):
    bad = ckpt("delta")
    monkeypatch.setattr(M, "checkpoint_dim_problem", lambda p: "차원이 어긋납니다" if p == bad else None)
    assert "차원이 어긋납니다" in _with_extra(ckpt, _slot(bad, action_space="delta_v1", delta_spec=DELTA))


@pytest.mark.parametrize("raw", ["{깨짐", "{}", "[1]", '"x"'])
def test_unreadable_extra_policies_are_refused_before_the_devices(ckpt, raw):
    """wrapper 도 로봇을 만들기 전에 죽지만, 그 전에 팔을 준비하고 리셋할 이유가 없다."""
    assert "--extra-policies 를 읽을 수 없습니다" in _with_extra(ckpt, raw=raw)


def test_the_last_extra_policies_is_the_one_checked(ckpt):
    good = json.dumps([_slot(ckpt("delta"), action_space="delta_v1", delta_spec=DELTA)])
    bad = json.dumps([_slot(ckpt("delta"))])
    assert "어긋납니다" in _start(ckpt("plain"), ["--extra-policies", good, f"--extra-policies={bad}"])
    assert _start(ckpt("plain"), ["--extra-policies", bad, f"--extra-policies={good}"]) == ""


@pytest.mark.parametrize("items", [
    [],
    [_slot("{plain}")],
    [_slot("{plain}", action_space="absolute")],
    [_slot("{delta}", action_space="delta_v1", delta_spec=DELTA)],
    [_slot("{delta}", action_space="delta_v1", delta_spec={**DELTA, "clamp": {"joint1.pos": 1.0}})],
    [_slot("{target}", target_spec=SPEC)],
    [_slot("{delta}", "b", action_space="delta_v1", delta_spec=DELTA), _slot("{target}", "c", target_spec=SPEC)],
])
def test_extra_policies_written_as_the_gateway_writes_them_still_start(ckpt, items):
    items = [{**x, "path": ckpt(x["path"].strip("{}"))} for x in items]
    assert _with_extra(ckpt, *items) == ""
    for x, read in zip(items, parse_extra(json.dumps(items), "main")):
        assert read["action_space"] == A.resolve(Path(x["path"]))["action_space"]


def test_the_gateway_writes_what_start_custom_accepts(ckpt):
    """`/inference/start` 가 싣는 `--extra-policies` 를 그대로 넣으면 지나간다 — 검사가 자기 출력을 막지 않는다."""
    extras = [{"name": n, "path": ckpt(k), "space": A.resolve(Path(ckpt(k))), "target": B.resolve(Path(ckpt(k))),
               "start_pose": None, "reads": {}} for n, k in (("b", "delta"), ("c", "target"), ("d", "plain"))]
    assert _with_extra(ckpt, raw=M._extra_policies_arg(extras)) == ""


# ── 5. 줄여 쓴 플래그 ────────────────────────────────────────────────────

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
