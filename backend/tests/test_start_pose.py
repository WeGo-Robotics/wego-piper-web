"""초기 자세 (feature/start-pose.md) — 데이터에서 재고, 체크포인트에 남기고, 팔을 거기로 보낸다."""

import ast
import json
import sys
import time
import types
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.services import start_pose as S

WRAPPER = Path(__file__).resolve().parents[2] / "wrapper"
sys.path.insert(0, str(WRAPPER))
NAMES = S.expected_names(False)


def _dataset(root: Path, starts, names=NAMES) -> Path:
    (root / "meta").mkdir(parents=True, exist_ok=True)
    (root / "data/chunk-000").mkdir(parents=True, exist_ok=True)
    rows, ep, fr = [], [], []
    for i, s in enumerate(starts):
        for f in range(3):                    # 첫 프레임만 쓴다 — 뒤 프레임은 엉뚱한 값
            rows.append([float(v) if f == 0 else 77.0 for v in s])
            ep.append(i), fr.append(f)
    pq.write_table(pa.table({"observation.state": rows, "episode_index": ep, "frame_index": fr}),
                   root / "data/chunk-000/file-000.parquet")
    (root / "meta/info.json").write_text(json.dumps({
        "total_episodes": len(starts), "total_frames": len(rows),
        "features": {"observation.state": {"names": names}}}))
    return root


HOME = [0, -100, 100, 0, 30, 0, 71]


def test_the_pose_is_the_median_of_the_group_of_first_frames(tmp_path):
    ds = _dataset(tmp_path / "d", [HOME, [2, -98, 98, 2, 32, 2, 73], [4, -96, 96, 4, 34, 4, 75], [60, -20, 20, 0, 0, 0, 0]])
    got = S.of_dataset(ds)
    assert got["pose"]["gripper.pos"] == 73 and got["pose"]["joint2.pos"] == -98
    assert got["usable"] and got["agree"] == 0.75
    assert json.loads((ds / "meta" / S.FILE).read_text())["pose"] == got["pose"]


def test_more_episodes_measure_again(tmp_path):
    ds = _dataset(tmp_path / "d", [HOME])
    S.of_dataset(ds)
    _dataset(ds, [[10, *HOME[1:]]] * 3)
    assert S.of_dataset(ds)["pose"]["joint1.pos"] == 10


def test_extra_state_channels_are_not_joints(tmp_path):
    """목표 입력 데이터셋은 state 뒤에 목표 칸이 붙어 있다."""
    ds = _dataset(tmp_path / "d", [[*HOME, 1, 0.5]], [*NAMES, "target.valid", "target.u"])
    assert set(S.of_dataset(ds)["pose"]) == set(NAMES)


def test_scattered_starts_are_not_a_pose(tmp_path):
    """⚠ 제각각인 시작의 중앙값은 아무도 선 적 없는 자세다 — 팔을 보내지 않는다."""
    ds = _dataset(tmp_path / "d", [[a, -a, a, 0, 0, 0, 0] for a in (-90, -45, 45, 90)])
    pose, note = S.for_robot(S.of_dataset(ds), bimanual=False)
    assert pose is None and note


def test_two_start_places_pick_one_of_them(tmp_path):
    """⚠ 두 자리의 한가운데는 아무도 선 적 없는 자세다 — 더 많이 모인 쪽을 고른다."""
    a, b = [[-60 + i, -90, 90, 0, 0, 0, 0] for i in range(3)], [[60 + i, -90, 90, 0, 0, 0, 98] for i in range(4)]
    got = S.of_dataset(_dataset(tmp_path / "d", [*a, *b]))
    assert got["usable"] and 60 <= got["pose"]["joint1.pos"] <= 63 and got["pose"]["gripper.pos"] == 98


def test_the_value_is_one_that_was_recorded(tmp_path):
    """그리퍼가 열림·닫힘 반반이어도 반쯤 열린 값을 만들지 않는다."""
    got = S.of_dataset(_dataset(tmp_path / "d", [[*HOME[:6], g] for g in (0, 98)]))
    assert got["pose"]["gripper.pos"] in (0, 98)


def test_a_broken_dataset_does_not_block(tmp_path):
    ds = _dataset(tmp_path / "d", [HOME])
    (ds / "data/chunk-000/file-000.parquet").write_bytes(b"x")
    assert S.of_dataset(ds) is None
    assert S.of_dataset(None) is None


def test_another_arm_count_is_refused(tmp_path):
    got = S.of_dataset(_dataset(tmp_path / "d", [HOME]))
    assert S.for_robot(got, bimanual=False)[0]["gripper.pos"] == 71
    assert S.for_robot(got, bimanual=True)[0] is None


def test_values_are_clamped(tmp_path):
    pose, _ = S.for_robot(S.of_dataset(_dataset(tmp_path / "d", [[0, -103, 101, 0, 0, 0, -4]])), bimanual=False)
    assert (pose["joint2.pos"], pose["joint3.pos"], pose["gripper.pos"]) == (-100, 100, 0)


# ── 체크포인트 ──

def _run(tmp_path, ds):
    ck = tmp_path / "run/checkpoints/000100/pretrained_model"
    ck.mkdir(parents=True)
    (ck / "train_config.json").write_text(json.dumps({"dataset": {"repo_id": "a/b", "root": str(ds)}}))
    return ck


def test_the_checkpoint_keeps_its_pose_after_the_dataset_is_gone(tmp_path):
    ds = _dataset(tmp_path / "d", [HOME])
    ck = _run(tmp_path, ds)
    got = S.of_checkpoint(ck)
    assert got["source"] == "dataset" and S.remember(ck, got)
    (ds / "meta/info.json").unlink()
    again = S.of_checkpoint(ck)
    assert again["source"] == "marker" and again["pose"] == got["pose"]


def test_training_end_stamps_every_checkpoint_with_the_pose_it_trained_on(tmp_path):
    """⚠ 학습 뒤에 데이터셋을 이어 찍어도 체크포인트는 **학습한** 데이터의 자세다."""
    ds = _dataset(tmp_path / "d", [HOME])
    ck = _run(tmp_path, ds)
    run = tmp_path / "run"
    assert S.leave_in_run(run, ds, "a/b")
    _dataset(ds, [[50, *HOME[1:]]] * 3)
    assert S.of_checkpoint(ck)["pose"]["joint1.pos"] == 0
    assert S.stamp_run(run) == 1 and S.stamp_run(run) == 0
    assert json.loads((ck / S.FILE).read_text())["pose"]["joint1.pos"] == 0


def test_the_hub_cache_is_not_written(tmp_path):
    ck = tmp_path / "models--a--b/snapshots/abc"
    ck.mkdir(parents=True)
    assert not S.remember(ck, {"version": 1, "pose": {}})
    assert list(ck.iterdir()) == []


# ── 이동 (wrapper) ──

class _Bus:
    """보낸 목표로 한 번에 `step` 씩 움직이는 팔."""

    def __init__(self, step=1000.0):
        self.q = {f"joint{i}": 0.0 for i in range(1, 7)} | {"gripper": 0.0}
        self.sent, self.step = [], step

    def get_action(self):
        return dict(self.q)

    def set_action(self, goal, is_conv=True):
        goal = {**self.q, **goal}
        self.sent.append(goal)
        for k, v in goal.items():
            d = v - self.q[k]
            self.q[k] += max(-self.step, min(self.step, d))


@pytest.fixture
def wrapper(monkeypatch):
    tables = types.ModuleType("lerobot_robot_piper.motors.tables")
    tables.INITIALIZE_POSITION = {"joint1": 0, "joint2": -100, "joint3": 100, "joint4": 0, "joint5": 35,
                                  "joint6": 0, "gripper": 0}
    for n in ("lerobot_robot_piper", "lerobot_robot_piper.motors"):
        monkeypatch.setitem(sys.modules, n, types.ModuleType(n))
    monkeypatch.setitem(sys.modules, "lerobot_robot_piper.motors.tables", tables)
    import arm_controller
    import start_pose as W
    monkeypatch.setattr(arm_controller.time, "sleep", lambda s: None)
    monkeypatch.setattr(arm_controller.ArmController, "check_healthy", lambda self: (True, {}))
    return W


POSE = dict(zip(NAMES, [20.0, -50.0, 60.0, 5.0, 10.0, -5.0, 71.0]))


def _single():
    return types.SimpleNamespace(bus=_Bus(), action_features={n: float for n in NAMES})


def test_the_arm_lifts_first_and_then_goes(wrapper):
    r = _single()
    assert wrapper.go(r, POSE)
    assert r.bus.sent[0]["joint2"] == -100 and r.bus.sent[0]["joint3"] == 0, "들기 전에 다른 관절이 움직였다"
    assert r.bus.q["gripper"] == 71 and r.bus.q["joint5"] == 10


def test_a_slow_arm_is_waited_for(wrapper):
    r = _single()
    r.bus.step = 1.0
    assert wrapper.go(r, POSE)


def test_bimanual_prefixes_go_to_their_own_arm(wrapper):
    pose = {f"{s}_{n}": v + (1 if s == "right" else 0) for s in ("left", "right") for n, v in POSE.items()}
    r = types.SimpleNamespace(left_arm=types.SimpleNamespace(bus=_Bus()),
                              right_arm=types.SimpleNamespace(bus=_Bus()),
                              action_features={n: float for n in pose})
    assert wrapper.go(r, pose)
    assert (r.left_arm.bus.q["joint1"], r.right_arm.bus.q["joint1"]) == (20, 21)


def test_stop_holds_where_it_is(wrapper):
    r = _single()
    assert not wrapper.go(r, POSE, stop=lambda: True)
    assert r.bus.q["joint3"] == 0, "정지했는데 전축 이동을 했다"


def test_other_joint_names_fail_before_connecting(wrapper):
    with pytest.raises(ValueError):
        wrapper.split(_single(), {"joint1.pos": 0.0})


def test_the_final_parking_does_not_use_the_start_pose(wrapper):
    """⚠ 종료 파킹 바로 뒤에 토크를 끈다 — 초기 자세에서 끄면 팔이 떨어진다."""
    from parking_controller import ParkingController

    r = _single()
    ParkingController(r).run()
    assert (r.bus.q["joint2"], r.bus.q["joint5"]) == (-100, 35)
    for name in ("lerobot_wrapper.py", "grpc_wrapper.py"):
        assert "run(targets" not in (WRAPPER / name).read_text()


# ── 원위치+리셋 ──

def test_reset_goes_to_the_start_pose_or_the_default(wrapper):
    r = _single()
    wrapper.home(r, POSE)
    assert (r.bus.q["joint2"], r.bus.q["gripper"]) == (-50, 71)
    wrapper.home(r, None)
    assert (r.bus.q["joint2"], r.bus.q["joint5"], r.bus.q["gripper"]) == (-100, 35, 0)


def test_reset_lifts_before_the_gripper_opens(wrapper):
    r = _single()
    wrapper.home(r, POSE)
    assert r.bus.sent[0]["joint2"] == -100 and r.bus.sent[0]["gripper"] == 0


def test_stopping_during_a_reset_does_not_finish_the_move(wrapper):
    for pose in (POSE, None):
        r = _single()
        wrapper.home(r, pose, stop=lambda: True)
        assert r.bus.q["joint3"] == 0


def test_reset_does_not_move_an_arm_with_a_joint_fault(wrapper, monkeypatch):
    import arm_controller

    monkeypatch.setattr(arm_controller.ArmController, "check_healthy", lambda self: (False, {"problems": ["x"]}))
    r = _single()
    wrapper.home(r, POSE)
    assert r.bus.sent == []


def test_both_wrappers_reset_through_home():
    local = (WRAPPER / "lerobot_wrapper.py").read_text()
    assert "start_pose.home(robot, _slots[_switch.active].start_pose" in local, "지금 정책의 자세로 간다"
    assert "start_pose.home(robot, _start_pose" in (WRAPPER / "grpc_wrapper.py").read_text()


def test_the_screen_reset_waits_paused_and_plugin_resets_still_resume(monkeypatch):
    """화면의 원위치+리셋은 복귀 뒤 일시정지로 기다린다. 본문 없는 리셋(플러그인 SDK)은 예전처럼 재개 —
    grasp-guard 의 복구가 그걸 전제로 한다."""
    import asyncio

    from app.routers import params as P

    sent = []

    async def fake_send(p):
        sent.append(p)

    monkeypatch.setattr(P.param_bridge, "send_params", fake_send)
    asyncio.run(P.reset_inference())
    asyncio.run(P.reset_inference(P.Reset()))
    asyncio.run(P.reset_inference(P.Reset(pause=True)))
    assert sent == [{"reset": True}, {"reset": True}, {"reset": {"pause": True}}]
    page = (Path(__file__).resolve().parents[2] / "frontend/src/pages/InferencePage.tsx").read_text()
    assert "api.post('/params/reset', { pause: true })" in page


@pytest.mark.parametrize("name", ["lerobot_wrapper.py", "grpc_wrapper.py"])
def test_a_waiting_reset_pauses_in_message_order(name):
    """일시정지는 버스를 받은 자리에서 건다 — 제어 루프가 복귀를 마치고 걸면 복귀 도중에 온 재개(apple-sort 의
    리셋 → 재개)를 덮는다. 제어 루프는 재개하는 리셋일 때만 `_paused` 를 푼다. 수동 조작 목표는 리셋이 버린다 —
    남기면 일시정지 분기가 원위치에서 팔을 그 자리로 다시 끌고 간다."""
    from conftest import code_only

    src = code_only((WRAPPER / name).read_text())
    got = src[src.index('key == "reset":'):]
    got = got[:got.index("Reset requested")]
    assert "_paused = True" in got and "_manual_action = None" in got and "_reset_requested = True" in got
    loop = src[src.index("if _reset_requested:"):]
    loop = loop[:loop.index("continue")]
    assert "resume = _reset_resume" in loop
    assert "_paused = True" not in loop
    i = loop.index("_paused = False")
    assert "if resume:" in loop[i - 40:i], "기다리는 리셋을 제어 루프가 다시 풀어 버린다"


def test_homes_come_from_the_args_that_run():
    two = {f"{s}_{n}": v + (1 if s == "right" else 0) for s in ("left", "right") for n, v in POSE.items()}
    args = ["w", "--robot-port", "can0", "--robot-ports", "can0,can1", "--start-pose", json.dumps(two),
            "--policy-name", "pick", "--extra-policies",
            json.dumps([{"name": "place", "start_pose": {**two, "left_joint1.pos": 7}}, {"name": "c", "start_pose": None}])]
    got = S.homes_of_args(args)
    assert (got["pick"]["can0"]["joint1"], got["pick"]["can1"]["joint1"]) == (20, 21)
    assert got["place"]["can0"]["joint1"] == 7 and "c" not in got
    assert set(got["pick"]["can0"]) == {f"joint{i}" for i in range(1, 7)} | {"gripper"}
    one = S.homes_of_args(["--robot-port", "can3", f"--start-pose={json.dumps(POSE)}"])
    assert one["main"]["can3"]["gripper"] == 71
    assert S.homes_of_args(["--robot-port", "can3"]) == {}
    assert S.homes_of_args(["--robot-port", "can3", "--start-pose", "{깨짐"]) == {}


def test_the_policy_endpoint_reports_the_reset_pose_of_the_active_policy(monkeypatch):
    import asyncio

    from app.routers.models import inference_policy
    from app.services import exclusivity, inference_state

    monkeypatch.setattr(exclusivity, "is_running", lambda _a: True)
    try:
        inference_state.set_running("act", "/a", policies={"pick": "/a", "place": "/b"}, active="pick",
                                    homes={"pick": {"can0": {"joint1": 1.0}}})
        assert asyncio.run(inference_policy())["reset_pose"] == {"can0": {"joint1": 1.0}}
        inference_state.note("place", False)
        assert asyncio.run(inference_policy())["reset_pose"] is None, "초기 자세가 없는 정책은 기본 자세로 간다"
        inference_state.clear()
        assert asyncio.run(inference_policy())["reset_pose"] is None
    finally:
        inference_state.clear()


def _plugin(name):
    import importlib.util

    f = Path(__file__).resolve().parents[2] / "plugins" / name / "main.py"
    spec = importlib.util.spec_from_file_location("p_" + name.replace("-", "_"), f)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


# dualarm_sort_apple 의 오른팔 J5 — 기본 원위치(35)에서 9.1 떨어져 허용 8 을 넘는다
APPLE = {"joint1": 0.0, "joint2": -99.4, "joint3": 99.5, "joint4": 0.0, "joint5": 25.9, "joint6": 0.0, "gripper": 0.0}


def _guard(policy):
    m = _plugin("grasp-guard")
    g = object.__new__(m.GraspGuard)
    g.slots, g.arms = ["right"], {"right": "can1"}
    g.robot = types.SimpleNamespace(policy=policy, reset=lambda: types.SimpleNamespace(ok=True, status=200),
                                    pause=lambda: types.SimpleNamespace(ok=True, status=200))
    g.log = types.SimpleNamespace(**{k: lambda *a: None for k in ("info", "warning", "debug")})
    g.config = {"trip_window_s": 180, "max_trips": 3, "action": "reset", "home_tol": 8, "stall_s": 4,
                "recover_s": 20, "rearm_s": 1.5, "dwell_s": 0.15}
    g.watch, g.trips, g.n_trips = {"right": m.PressWatch({"joint2": 6.0}, hard_nm=7, dwell_s=0.15)}, m.deque(), 0
    g.inference = g.acting = True
    g._emit, g._motion = lambda rec: None, m.deque()
    g._pose = lambda: {"right": {j: v for j, v in APPLE.items() if j in m.HOME}}
    g._on_trip("right", m.Trip("joint2", 8.0, 7.0, 0.0, "hard"), {"joint2": 8.0}, 0.0)
    return g


def test_grasp_guard_accepts_the_pose_the_reset_really_goes_to():
    g = _guard(lambda: {"reset_pose": {"can1": APPLE}})
    g._check_recovery(5.0)
    assert g.phase == "recovering" and g._recover[3] == 5.0, "초기 자세에 닿았는데 복귀로 안 봤다"


@pytest.mark.parametrize("policy", [lambda: None, lambda: {}, lambda: {"reset_pose": None},
                                    lambda: {"reset_pose": {"can0": APPLE}}, lambda: {"reset_pose": {"can1": {}}}])
def test_grasp_guard_falls_back_to_the_default_home(policy):
    g = _guard(policy)
    assert g._home["right"]["joint5"] == 35.0
    g._check_recovery(5.0)
    assert g.phase == "halted", "기본 원위치에 안 닿았는데 복귀로 봤다"


def test_grasp_guard_counts_the_lift_as_progress():
    """초기 자세의 joint2 가 덜 접혀 있으면 1단계(들기)는 목표에서 멀어진다 — 멈춘 것으로 보면 안 된다."""
    goal = {**APPLE, "joint2": -20.0}
    g = _guard(lambda: {"reset_pose": {"can1": goal}})
    at = {"j2": -20.0}
    g._pose = lambda: {"right": {**{j: v for j, v in APPLE.items() if j != "gripper"}, "joint2": at["j2"], "joint1": 60.0}}
    g._recover = [0.0, 60.0, 0.0, None, 80.0]
    for t, j2 in ((3.0, -50.0), (6.0, -80.0), (7.0, -95.0)):
        at["j2"] = j2
        g._check_recovery(t)
    assert g.phase == "recovering"
    g._check_recovery(11.5)                     # 그 뒤로 안 움직이면 멈춘 것이다
    assert g.phase == "halted"


def test_grasp_guard_declares_the_scope_it_needs():
    import yaml

    from app.core.plugin_scopes import allows

    for name in ("grasp-guard", "apple-sort"):
        y = yaml.safe_load((Path(__file__).resolve().parents[2] / "plugins" / name / "plugin.yaml").read_text())
        assert allows(set(y["permissions"]), "GET", "/api/models/inference/policy"), name


def test_apple_sort_measures_from_the_reset_pose():
    m = _plugin("apple-sort")
    a = object.__new__(m.AppleSort)
    a.arm_keys, a.arms = ["right"], {"right": "can1"}
    a.log = types.SimpleNamespace(warning=lambda *_: None)
    a.arm = lambda k: types.SimpleNamespace(read=lambda: types.SimpleNamespace(
        fresh=lambda s: True, joints={**APPLE, "joint2": -70.0}))
    a.robot = types.SimpleNamespace(policy=lambda: {"reset_pose": {"can1": {**APPLE, "joint2": -70.0}}})
    a._refresh_home()
    assert a._home_dist() < 1 and a._arm_home_dist("right") < 1

    def boom():
        raise RuntimeError("게이트웨이가 없다")

    a.robot = types.SimpleNamespace(policy=boom)
    a._refresh_home()
    assert a._home_dist() == 30


# ── 게이트웨이 ──

def test_inference_args_carry_the_pose_in_both_modes():
    from app.core.cli_mapping import build_grpc_client_args, build_inference_args

    for build in (build_inference_args, build_grpc_client_args):
        args = build({"start_pose": POSE})
        assert json.loads(args[args.index("--start-pose") + 1]) == POSE
        assert "--start-pose" not in build({})


def test_the_request_can_turn_it_off(tmp_path):
    from app.routers import models as M

    ck = _run(tmp_path, _dataset(tmp_path / "d", [HOME]))
    body = M.InferencePreviewRequest(checkpoint_path=str(ck))
    assert M._start_pose_for(body)[0]["gripper.pos"] == 71
    assert M._start_pose_for(body.model_copy(update={"start_pose": False})) == (None, "")


def test_recording_does_not_move_the_arms():
    """녹화는 리더를 따라간다 — 리더 팔을 거기 옮겨 줄 수 없으니 팔로워만 보내면 되돌아온다."""
    from app.routers.recording import RecordStartRequest

    assert "start_pose" not in RecordStartRequest.model_fields
    src = (WRAPPER / "start_record.py").read_text()
    assert "import start_pose" not in src and "PIPER_RECORD_START_POSE" not in src


# ── 수집이 끝날 때 ──

def _finalize_hook(monkeypatch, finalize):
    """wrapper 의 훅을 가짜 LeRobotDataset 에 건다 (start_record 는 import 하면 녹화를 시작한다)."""
    cls = type("LeRobotDataset", (), {"finalize": finalize})
    mod = types.ModuleType("lerobot.datasets.lerobot_dataset")
    mod.LeRobotDataset = cls
    for n in ("lerobot", "lerobot.datasets"):
        monkeypatch.setitem(sys.modules, n, types.ModuleType(n))
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    f = WRAPPER / "start_record.py"
    tree = ast.parse(f.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_install_start_pose_sidecar")
    ns = {"__file__": str(f)}
    exec(compile(ast.Module([fn], []), "x", "exec"), ns)
    ns["_install_start_pose_sidecar"]()
    return cls


def test_closing_the_dataset_leaves_the_pose(tmp_path, monkeypatch):
    """스스로 끝난 녹화도 남긴다. 파일은 `finalize()` **뒤에야** 읽힌다."""
    root = tmp_path / "d"
    cls = _finalize_hook(monkeypatch, lambda self: _dataset(root, [HOME]))
    ds = cls()
    ds.root, ds.meta = str(root), types.SimpleNamespace(total_episodes=1)
    ds.finalize()
    ds.finalize()                                # LeRobot 은 두 번 부른다
    assert json.loads((root / "meta" / S.FILE).read_text())["pose"]["gripper.pos"] == 71


def test_a_failed_measurement_does_not_break_the_recording(tmp_path, monkeypatch):
    cls = _finalize_hook(monkeypatch, lambda self: "closed")
    ds = cls()
    ds.root, ds.meta = tmp_path / "none", types.SimpleNamespace(total_episodes=1)
    assert ds.finalize() == "closed"
    ds.meta = None
    assert ds.finalize() == "closed"


def test_the_measuring_code_loads_without_the_gateway():
    """녹화 프로세스의 경로에는 `app` 이 없다."""
    tree = ast.parse(Path(S.__file__).read_text())
    for n in tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            assert not any(a.startswith("app") for a in [getattr(n, "module", None) or "", *(x.name for x in n.names)])
