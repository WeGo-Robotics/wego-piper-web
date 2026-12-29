"""시뮬레이션 환경 — 시뮬 PIPER 가 실기 PIPER 와 같은 숫자를 말하는가 (feature/sim-env.md).

시뮬레이터는 "또 하나의 로봇 데몬"이다. 여기서 지키는 것: 관절 규약이 실기
캘리브레이션과 일치, FK 가 `ArmModel` 과 일치(방향·오프셋 실수를 시뮬 켜기 전에
잡는다 — SO-101 릴레이 방향을 실기에서 뒤늦게 안 것의 재발 방지), 그리퍼
척도가 실기 0..68000µm 과 같은 뜻, 명령이 안전 필터를 지난다, 계약 동사.
"""

import inspect
import math
from pathlib import Path

import numpy as np
import pytest

mujoco = pytest.importorskip("mujoco")
piper_sim = pytest.importorskip("piper_sim")

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def model():
    from piper_sim.scene import load_model
    return load_model()


def test_joint_ranges_match_the_piper_calibration_table(model):
    """시뮬 관절 범위 = 실기 캘리브레이션 표 (밀리도). 다르면 정규화 ±100 이
    다른 각도를 뜻하게 되어 실기 정책이 시뮬에서 다른 팔을 본다."""
    from piper_robot.joints import JOINT_CALIBRATION
    from piper_sim.scene import ARM_JOINTS

    for n in ARM_JOINTS:
        lo, hi = model.jnt_range[mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_JOINT, n)]
        clo, chi = JOINT_CALIBRATION[n]
        # joint5: URDF ±70° vs 표 ±65° — 표가 보수적이다. 표 범위가 URDF 안에 들면 된다.
        assert math.degrees(lo) * 1000 <= clo + 1 and math.degrees(hi) * 1000 >= chi - 1, n


def test_sim_fk_matches_the_kinematics_model_exactly(model):
    """⚠ **핵심 대조.** 같은 관절각에서 MuJoCo link6 자세 == ArmModel.fk.
    실측(2026-09-09): 6개 자세에서 0.00mm / 0.00° — 둘 다 같은 AgileX URDF 라
    당연하지만, 씬을 손볼 때(그리퍼·베이스 위치) 깨지면 여기서 잡힌다."""
    from piper_robot.armmodel import ArmModel
    from piper_sim.scene import JointMap

    am = ArmModel.load("piper")
    data = mujoco.MjData(model)
    jm = JointMap(model)
    rng = np.random.default_rng(1)
    for k in range(8):
        q = np.zeros(6) if k == 0 else rng.uniform(am.limits[:, 0] * 0.7, am.limits[:, 1] * 0.7)
        for i, n in enumerate(("joint1", "joint2", "joint3", "joint4", "joint5", "joint6")):
            data.qpos[jm.qadr[n]] = q[i]
        mujoco.mj_forward(model, data)
        T = am.fk(q)
        assert np.linalg.norm(data.xpos[jm.link6] - T[:3, 3]) < 1e-6, f"위치 어긋남 q{k}"
        R = data.xmat[jm.link6].reshape(3, 3)
        assert abs(np.trace(R @ T[:3, :3].T) - 3) < 1e-6, f"자세 어긋남 q{k}"


def test_normalization_round_trips_through_the_sim_including_gripper(model):
    """정규화 → ctrl → (수렴했다 치고 qpos=ctrl) → 정규화 가 되돌아온다.
    그리퍼 100 = 두 손가락 합 68mm = 실기 68000µm 과 같은 뜻."""
    from piper_sim.scene import ARM_JOINTS, FINGER_STROKE_M, FINGERS, JointMap

    data = mujoco.MjData(model)
    jm = JointMap(model)
    goal = {"joint1": 30.0, "joint2": -50.0, "joint3": 10.0, "joint4": 0.0,
            "joint5": 80.0, "joint6": -20.0, "gripper": 100.0}
    jm.write_ctrl(data, goal)
    for n in ARM_JOINTS + FINGERS:
        data.qpos[jm.qadr[n]] = data.ctrl[jm.act[n]]
    back = jm.read_norm(data)
    for k, v in goal.items():
        assert back[k] == pytest.approx(v, abs=0.05), k
    assert data.ctrl[jm.act["gripper_l"]] == pytest.approx(FINGER_STROKE_M)


def test_commands_pass_the_real_safety_filter_and_deadman_holds():
    """명령은 `piper_robot.safety.filter_goal` 을 **그대로** 지난다 — 바닥·범위·
    변화율이 시뮬에서도 살아 필터 자체를 위험 없이 검증할 수 있다. 데드맨은
    그 자리에 서기(world.hold) 다 — 토크 차단이 아니다."""
    src = (REPO / "sim" / "piper_sim" / "bridge.py").read_text()
    assert "from piper_robot.safety import" in src and "filter_goal(now, values, self.safety" in src
    cmd = src.split("def _command_loop", 1)[1].split("\n    def ", 1)[0]
    assert "reader.is_stale()" in cmd and "self.world.hold()" in cmd


def test_the_daemon_speaks_the_contract_and_declares_sim_capabilities():
    src = (REPO / "daemons" / "simd.py").read_text()
    for verb in ("scan", "attach", "release", "estop", "info", "lost"):
        assert f'"{verb}"' in src, verb
    from piper_bus import contract as C
    assert C.SIMD in C.DAEMON_SOURCES
    hub = (REPO / "sim" / "piper_sim" / "hub.py").read_text()
    assert '"transport": "sim"' in hub and '"master_slave": False' in hub
    unit = (REPO / "deploy" / "systemd" / "piper-simd.service").read_text()
    assert "Restart=always" in unit and "MUJOCO_GL=egl" in unit


def test_the_scene_is_portable_and_is_the_only_thing_the_runtime_reads():
    """meshdir 이 절대 경로면 다른 기계에서 안 열린다. 런타임은 URDF 를 안 읽는다
    (build_arm_geometry 와 같은 규칙 — 배포 절차에 서브모듈 단계가 없다)."""
    xml = (REPO / "sim" / "piper_sim" / "assets" / "piper_scene.xml").read_text()
    md = xml.split('meshdir="', 1)[1].split('"', 1)[0]
    assert not md.startswith("/"), f"절대 meshdir: {md}"
    scene_py = (REPO / "sim" / "piper_sim" / "scene.py").read_text()
    assert "urdf" not in scene_py.lower()


def test_hold_latches_the_pose_once_instead_of_chasing_it():
    """⚠ **실측: 정지가 미끄러졌다** — 펼친 자세 hold 2초에 7.5 norm, 데드맨 뒤 0.5초에
    1.9. 루프가 hold 상태에서 **매 스텝** ctrl=qpos 로 다시 잡아, 서보가 처지는
    자세를 계속 따라갔기 때문이다. 래치는 한 번이어야 한다 — 그 뒤 ctrl 고정.
    고친 뒤: 처짐 0.07, 데드맨 뒤 1초 드리프트 0.0."""
    src = (REPO / "sim" / "piper_sim" / "world.py").read_text()
    loop = src.split("def _loop", 1)[1]
    latch = loop.split("self.jm.hold(self.data)", 1)[1][:120]
    assert "self._hold = False" in latch, "hold 가 매 스텝 재래치한다 — 정지가 미끄러진다"


# ── 2단계: 카메라 ──


def test_the_sim_camera_client_speaks_the_shared_hub_vocabulary():
    """세 허브(camerad·rsd·simd)가 한 어휘다 — 이름이 갈리면 호출부마다 분기가
    생긴다 (test_camerad_daemon 의 규칙을 세 번째 허브에도 건다)."""
    from app.services.sim_camera_client import sim_camera_hub
    for name in ("scan", "connect", "disconnect", "release_all", "probe",
                 "list_controls", "set_control", "has_frame", "get_jpeg",
                 "apply_controls", "lost", "last_apply_report", "info", "available"):
        assert callable(getattr(sim_camera_hub, name)), f"sim_camera_hub.{name} 없음"


def test_the_gateway_dispatches_sim_cameras_in_the_one_hub_branch():
    """분기는 `_hub()` 한 곳뿐이어야 한다 — 기존 규칙(realsense 리터럴 1회)을
    깨지 않고 sim 가지를 얹었는지."""
    src = (REPO / "backend" / "app" / "services" / "camera_manager.py").read_text()
    hub = src.split("def _hub", 1)[1].split("\n    def ", 1)[0]
    assert 'cam_type == "sim"' in hub and 'cam_type == "realsense"' in hub
    assert src.count('cam_type == "realsense"') == 1
    assert 'sim_camera_hub.scan()' in src, "스캔이 simd 카메라를 안 합친다"


def test_sim_controls_use_v4l2_names_so_profiles_and_lighting_apply():
    """컨트롤 이름이 v4l2 것이어야 `piper_cam.controls` 의 자동 모드 순서·단위가
    시뮬에도 걸린다 — 프로파일 적용·회색카드·조명 감시를 시뮬에서 그대로 시험하는
    조건이다. 적용기도 camerad 와 같은 함수다."""
    from piper_cam.controls import AUTO_SWITCHES, CONTROL_UNITS
    from piper_sim.cameras import _CONTROL_SPECS

    assert "auto_exposure" in _CONTROL_SPECS and "auto_exposure" in AUTO_SWITCHES
    assert "white_balance_automatic" in AUTO_SWITCHES
    assert "exposure_time_absolute" in CONTROL_UNITS and "exposure_time_absolute" in _CONTROL_SPECS
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    assert "controls_mod.apply_controls(" in src, "camerad 와 다른 적용기를 쓴다"


def test_emulation_scales_brightness_and_shifts_color_and_publishes_bgr():
    """노출×게인 = 밝기 배율, 색온도 = 채널 게인 (순수 함수). 그리고 세그먼트는
    **BGR** — detectord 가 RGB 로 오독해 채널을 뒤집었던 사고의 소비자 규약."""
    import numpy as np
    from piper_sim.cameras import emulate

    rgb = np.full((4, 4, 3), 100, dtype=np.uint8)
    auto = emulate(rgb, {"auto_exposure": 3})
    assert auto.mean() == 100
    dark = emulate(rgb, {"auto_exposure": 1, "exposure_time_absolute": 78, "gain": 64})
    assert dark.mean() == pytest.approx(50, abs=1), "노출 절반이면 밝기 절반"
    warm = emulate(rgb, {"white_balance_automatic": 0, "white_balance_temperature": 2800})
    assert warm[..., 0].mean() > warm[..., 2].mean(), "낮은 색온도는 붉어야 한다"
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    assert "out[..., ::-1]" in src and "BGR" in src


def test_one_render_thread_serves_all_cameras():
    """EGL 컨텍스트는 프로세스 전역이고 Renderer 는 스레드 안전이 아니다 —
    카메라마다 스레드를 띄우면 GL 이 깨진다. 렌더 스레드는 하나, update_scene 만
    세계 락 안에서."""
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    assert src.count("threading.Thread(") == 1
    # `def _render(` — 괄호까지 맞춘다. `_renderer(` 헬퍼가 접두사로 먼저 걸린다.
    render = src.split("def _render(", 1)[1].split("\n    def ", 1)[0]
    assert "with world._lock" in render and "r.update_scene" in render
    assert render.index("r.update_scene") < render.index("r.render()")
    unit = (REPO / "deploy" / "systemd" / "piper-simd.service").read_text()
    assert "MUJOCO_GL=egl" in unit


def test_probe_renders_on_the_render_thread_not_the_caller():
    """⚠ **실측: 5분에 EGLError 139회.** EGL 컨텍스트는 만든 스레드에 귀속된다 —
    probe 가 RPC 스레드에서 렌더러를 만들자 렌더 스레드가 매번 실패했다.
    렌더는 렌더 스레드만 한다: probe 는 요청 큐(`_ask`)로 부탁하고, `_render`
    를 직접 부르는 곳은 루프뿐이다."""
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    probe = src.split("def probe(", 1)[1].split("\n    def ", 1)[0]
    assert "self._ask(cam)" in probe and "self._render(" not in probe
    # _render 직접 호출은 루프(와 _ask 가 넘긴 잡 처리) 안에만
    outside = src.split("def _loop", 1)[0]
    assert outside.count("self._render(") == 0, "루프 밖에서 렌더한다"


def test_the_light_control_scales_the_headlight_too():
    """실측: 월드 라이트만 0.3배면 top 이 244→~225(포화), 헤드라이트까지 0.3배면
    244→122. 헤드라이트(카메라 부착 조명+앰비언트)가 씬 밝기의 절반이다 —
    그걸 빼면 조명 감시(급변·표류) 시험이 시뮬에서 성립하지 않는다."""
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    render = src.split("def _render(", 1)[1].split("\n    def ", 1)[0]
    assert "vis.headlight.diffuse" in render and "vis.headlight.ambient" in render
    assert "light_diffuse" in render


# ── 3단계: 등록 — SimArmInfo ──


def test_sim_arm_has_the_whole_arminfo_surface_without_robotd():
    """게이트웨이 25곳이 `robot_manager.arms[iface]` 의 ArmInfo 표면을 가정한다 —
    SimArmInfo 가 같은 표면을 지키면 그 25곳은 무수정이다. RPC 를 타는 메서드는
    전부 시뮬로 넘겨야 한다: 하나라도 robotd `_call` 로 새면 robotd 가 그 이름을
    몰라 조용히 실패한다."""
    import inspect

    from app.services.robot_manager import ArmInfo, SimArmInfo

    def _src(f) -> str:
        try:
            return inspect.getsource(f)
        except (OSError, TypeError):
            return ""        # dataclass 가 만든 __init__/__eq__ 등 — 소스가 없다

    rpc_methods = [n for n, f in vars(ArmInfo).items()
                   if callable(f) and not n.startswith("__") and "_call(" in _src(f)]
    assert rpc_methods, "ArmInfo 에 RPC 메서드가 없다? 앵커가 낡았다"
    for n in rpc_methods:
        assert n in vars(SimArmInfo), f"SimArmInfo 가 {n} 을 robotd 로 흘린다"
        body = inspect.getsource(vars(SimArmInfo)[n])
        assert "_call(" not in body or "sim.call(" in body, n
    a = SimArmInfo(iface="sim_follower1")
    assert a.transport == "sim" and a.to_dict()["transport"] == "sim"


def test_scan_merges_sim_arms_and_keeps_them_seen(monkeypatch):
    """⚠ `scan()` 은 `seen` 에 없는 팔을 mark_absent 한다. simd 가 보고한 팔을
    같은 스캔에서 seen 에 넣지 않으면 robotd 스캔 때마다 연결이 내려간다."""
    from app.services import robot_manager as rm
    from app.services import sim_robot_client as sim

    monkeypatch.setattr(rm, "_call", lambda method, *a, **k: [] if method == "scan" else None)
    monkeypatch.setattr(sim, "call", lambda method, *a, **k:
                        [{"id": "sim_follower1", "arm": "sim_follower1"}] if method == "scan" else None)
    mgr = rm.RobotManager()
    mgr.scan()
    arm = mgr.arms["sim_follower1"]
    assert isinstance(arm, rm.SimArmInfo) and arm.connected, "스캔이 sim 팔을 없음 처리했다"
    mgr.scan()
    assert mgr.arms["sim_follower1"].connected, "두 번째 스캔에서 없음 처리됐다"


def test_the_session_and_ports_and_page_know_the_transport():
    """세션이 transport 를 남겨야 복원이 클래스를 가르고, /ports 는 sim 을 CAN 통계
    루프에서 빼 자기 카드로 내며, 페이지는 sim 팔에서 마스터/슬레이브·0x150 을
    안 그린다 (capabilities — 시뮬에 없는 기능은 없다고 선언)."""
    rm_src = (REPO / "backend" / "app" / "services" / "robot_manager.py").read_text()
    assert '"transport": arm.transport' in rm_src
    router = (REPO / "backend" / "app" / "routers" / "robots.py").read_text()
    ports = router.split('"/ports"', 1)[1].split("@router.post", 1)[0]
    assert '"sim": sim_ports' in ports and 'transport", "can") == "sim"' in ports
    page = (REPO / "frontend" / "src" / "pages" / "RobotsPage.tsx").read_text()
    assert "simPorts.map((sp) =>" in page
    assert "arm.transport !== 'sim' && <>" in page, "sim 팔에 마스터/슬레이브·리셋이 그려진다"


def test_a_stale_can_entry_for_a_sim_arm_is_upgraded_keeping_its_registration(monkeypatch):
    """⚠ **실측: 옛 세션이 sim_follower1 을 `transport: can` 으로 굳혀 둬** 포트
    카드가 CAN 쪽에 섞이고 raw 읽기가 robotd 로 새어 503 이 났다. 스캔은 기존
    항목을 교체하지 않고 **승격**한다(role/side/ready 유지) — simd 가 아직 안
    떠도 `sim_` 접두사면 시뮬 팔이다."""
    from app.services import robot_manager as rm
    from app.services import sim_robot_client as sim

    monkeypatch.setattr(rm, "_call", lambda method, *a, **k: [] if method == "scan" else None)
    monkeypatch.setattr(sim, "call", lambda method, *a, **k: [])      # simd 죽어 있음
    mgr = rm.RobotManager()
    stale = rm.ArmInfo(iface="sim_follower1")
    stale.role, stale.side, stale.ready = "follower", "left", True
    mgr.arms["sim_follower1"] = stale
    mgr.scan()
    arm = mgr.arms["sim_follower1"]
    assert isinstance(arm, rm.SimArmInfo) and arm.transport == "sim"
    assert (arm.role, arm.side, arm.ready) == ("follower", "left", True), "승격이 등록을 날렸다"


def test_the_raw_joint_route_reads_sim_arms_through_the_arm_object():
    """`/joints/raw` 는 ArmInfo 표면을 우회해 robotd 로 직행하던 유일한 읽기 경로다
    — 시뮬 팔에서 503 이 났다(실측). sim 이면 팔 객체(shm)로 읽어 같은 모양
    (밀리도 dict)으로 돌려준다. 나머지 직접 RPC(진단·버스 통계)는 CAN 전용이라
    그대로다."""
    router = (REPO / "backend" / "app" / "routers" / "robots.py").read_text()
    body = router.split('@router.get("/joints/raw/{iface}")', 1)[1].split("@router.", 1)[0]
    assert 'transport", "can") == "sim"' in body
    assert "arm.read_joints_normalized()" in body and "denormalize_all(norm)" in body
    assert body.index('== "sim"') < body.index('_call("read_raw_all"'), "sim 분기가 robotd 호출 뒤에 있다"


def test_the_wrist_camera_looks_along_the_fingers_with_up_away_from_the_palm(model):
    """⚠ **사용자 보고: 손목 뷰에 그리퍼가 가운데, 바닥이 아래가 아니다.** 옛 카메라는
    옆(+y)을 봐 그리퍼 자체를 정면으로 찍었다. 렌더 비교 실측으로 고른 자세:
    손가락 축(+z)을 25° 기울여 보고, 광학축 기준 **시계 90°**(사용자 보고 2026 —
    손 느낌과 맞춤): 이미지 위 = 그리퍼 x-z 평면(위·뒤), 오른쪽 = 그리퍼 −y.
    시선은 그대로 손가락 축이다."""
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    cam = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "wrist")
    body = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, "gripper_base")
    R_cam = data.cam_xmat[cam].reshape(3, 3)
    R_body = data.xmat[body].reshape(3, 3)
    view = -R_cam[:, 2]                      # MuJoCo 카메라는 -z 를 본다
    assert float(view @ R_body[:, 2]) > 0.85, "손가락 축(+z)을 안 본다 — 그리퍼가 화면 가운데 온다"
    # ⚠ 롤은 **그리퍼 프레임**으로 잰다 — 팔이 어디 있든 성립한다. 사용자 보고(2026)로
    # 손목만 광학축 기준 시계 90°: **이미지 위 = 그리퍼 x-z 평면(위·뒤, y 성분 0)**,
    # 오른쪽 = 그리퍼 −y. (탑뷰는 마우스 면에 맞춰 반대 방향으로 두었다.)
    up_g = R_body.T @ R_cam[:, 1]           # 이미지 위를 그리퍼 프레임으로
    right_g = R_body.T @ R_cam[:, 0]
    assert abs(up_g[1]) < 0.05 and up_g[0] < -0.5, f"이미지 위가 x-z 평면(위·뒤)이 아니다(시계 90°): {up_g.round(2)}"
    assert abs(right_g[1] + 1.0) < 0.05, f"이미지 오른쪽이 그리퍼 −y 가 아니다: {right_g.round(2)}"
    # ⚠ 위쪽(-x) 오프셋이 베이스 상자 반폭(3cm)+여유보다 작으면 상자 면이 렌즈 앞에
    # 와 시야를 막는다 (실측 4.5cm: 60% 가림). 8cm/25° 스윕 실측: 상자 4%.
    base_geom = next(g for g in range(model.ngeom) if model.geom_bodyid[g] == body)
    assert float(model.cam_pos[cam][0]) <= -(float(model.geom_size[base_geom][0]) + 0.04), \
        "손목 카메라가 그리퍼 베이스 상자에 너무 붙어 있다 — 상자가 시야를 막는다"
    src = (REPO / "tools" / "build_sim_scene.py").read_text()
    assert 'xyaxes="1 0 0 0 0 1"' not in src.split("GRIPPER_XML", 1)[1].split('"""', 2)[1], "옛 옆보기 카메라가 남아 있다"


def test_the_floor_grid_is_visible_not_washed_out():
    """사용자 보고(2026): 바닥 격자가 반사에 씻겨 희미하다. 두 격자색 대비를 키우고
    specular·reflectance 를 낮춘다."""
    src = (REPO / "tools" / "build_sim_scene.py").read_text()
    tex = src.split('name="tabletex"', 1)[1].split("/>", 1)[0]
    import re
    rgb1 = [float(x) for x in re.search(r'rgb1="([^"]+)"', tex).group(1).split()]
    rgb2 = [float(x) for x in re.search(r'rgb2="([^"]+)"', tex).group(1).split()]
    assert abs(rgb1[0] - rgb2[0]) > 0.4, "격자 두 색 대비가 낮아 희미하다"
    mat = src.split('name="tablemat"', 1)[1].split("/>", 1)[0]
    assert 'reflectance="0"' in mat and 'specular="0.05"' in mat, "반사가 격자를 씻는다"


def test_the_gripper_holds_a_grasped_cube_instead_of_letting_it_slip(model):
    """⚠ **사용자 보고(2026)**: 큐브를 집었는데 슬슬 미끄러져 빠진다. 원인은 impratio=1
    (기본) — MuJoCo 가 마찰 제약을 법선력 대비 부드럽게 푼다. 잡기에선 올려야 한다
    (실측: imp1 6초 20mm 흐름 → imp50 0.1mm/s 사실상 정지). condim6 은 비틀림·구름
    마찰(핀치에서 돌아 빠지는 것 방지), 단단한 접촉(solref)은 크리프를 더 줄인다."""
    assert model.opt.impratio >= 50, f"impratio 가 낮아 잡은 물체가 미끄러진다: {model.opt.impratio}"
    names = {"cube_geom"}
    for g in range(model.ngeom):
        body = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, model.geom_bodyid[g]) or ""
        gname = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_GEOM, g) or ""
        if gname in names or body.startswith("finger"):
            assert model.geom_condim[g] == 6, f"{gname or body}: condim 이 6 이 아니다(비틀림 마찰 없음)"
            assert model.geom_friction[g][0] >= 1.5, f"{gname or body}: 미끄럼 마찰이 낮다"


def test_the_top_camera_matches_the_ee_mouse_plane(model):
    """EE 마우스 면은 베이스 좌표로 위=앞(+x)·오른쪽=−y 다(web_leader._step_ee). 탑뷰가
    90° 어긋나면 조종이 안 맞는다(사용자 보고 2026) — 반시계 90° 로 이미지 위=+x,
    오른쪽=−y 로 맞춘다. 세계-고정 카메라라 자세와 무관하다."""
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    cam = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "top")
    R = data.cam_xmat[cam].reshape(3, 3)
    assert R[0, 1] > 0.95, "이미지 위가 +x(앞) 가 아니다 — 마우스 위와 안 맞는다"
    assert R[1, 0] < -0.95, "이미지 오른쪽이 −y 가 아니다 — 마우스 오른쪽과 안 맞는다"
    assert -R[2, 2] < -0.95, "탑뷰가 아래를 안 본다"


def test_the_top_camera_is_low_enough_to_see_the_cube_but_keeps_the_bin_and_the_base():
    """사용자 보고(2026-09-14): 탑뷰에서 큐브가 너무 작아 인식이 안 될 것 같다 → 카메라를
    0.9 에서 0.6 으로 내리고 중심을 x 0.25 로. 640×480 기준 큐브 21px→33px. 대신 통과 팔
    베이스는 화면 안에 남아야 한다 — 0.55 까지 내리면 통 오른쪽이 잘린다(렌더 대조)."""
    import math
    import mujoco
    model = mujoco.MjModel.from_xml_path(str(REPO / "sim" / "piper_sim" / "assets" / "piper_scene.xml"))
    cam = mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_CAMERA, "top")
    cx, cy, h = (float(v) for v in model.cam_pos[cam])
    tan_v = math.tan(math.radians(float(model.cam_fovy[cam])) / 2)
    half_x, half_y = h * tan_v, h * tan_v * 640 / 480          # 이미지 위=+x 라 세로 시야가 x
    cube_px = 0.04 / (2 * (h - 0.04) * tan_v) * 480              # 큐브 윗면(z=0.04)의 한 변
    assert cube_px >= 30, f"탑뷰에서 큐브가 {cube_px:.0f}px — 너무 작다"
    for name, (x, y) in (("통 바깥 모서리", (0.43, -0.33)), ("팔 베이스", (0.0, 0.0)), ("큐브 시작 자리", (0.35, 0.0))):
        assert abs(x - cx) <= half_x and abs(y - cy) <= half_y, f"{name}가 탑뷰 밖이다"


def test_sim_cameras_publish_phase_locked_so_15fps_is_15fps():
    """⚠ 실측(2026-09-14): 15fps 카메라가 평균 간격 67.4ms(14.8fps)였다 — 다음 발행 시각을
    `now + 1/fps` 로 잡아 루프의 2ms 폴링 지연이 매 프레임 누적됐다. 새 프레임을 기다리는
    LeRobot 기록 루프가 그 속도에 묶여 매 틱 "14.7 Hz" 경고를 냈다. 예정 시각 기준으로
    잡으면 평균이 정확히 fps 이고, 한 주기 넘게 밀리면 지금부터 다시 센다."""
    from piper_sim.cameras import _next_due
    period = 1 / 15
    due = None; now = 100.0
    for _ in range(150):                        # 10초치 — 매번 2ms 늦게 깨어난다
        now = (due if due is not None else now) + 0.002
        due = _next_due(due, now, period)
    assert abs((due - 100.0) - 150 * period) < 0.005, "폴링 지연이 누적된다 — 14.8fps 로 돈다"
    # 렌더가 한 주기 넘게 밀리면(스톨) 밀린 프레임을 몰아 찍지 않고 지금부터
    assert _next_due(100.0, 100.0 + 3 * period, period) == pytest.approx(100.0 + 4 * period)
    src = (REPO / "sim" / "piper_sim" / "cameras.py").read_text()
    assert "_next_due(next_t.get(cam.id), now," in src, "루프가 위상 고정 헬퍼를 안 쓴다"
    assert "next_t[cam.id] = now + 1.0" not in src


def test_a_sim_arm_released_by_a_simd_restart_is_shown_disconnected_on_the_ports_poll(monkeypatch):
    """⚠ **실측 결함**: simd 재시작으로 브리지가 풀려도 시뮬 팔은 lost 를 안 내
    (robotd 는 device_watch 가 lost 로 내린다) 게이트웨이가 connected=True 로 남았다 —
    카드는 "연결됨", 조그는 "관절값을 읽지 못했습니다". 폴링 자리(`/ports`)에서
    simd 의 사실로 맞춘다. 데몬이 죽어 있으면 세그먼트도 없으니 전부 내린다."""
    from app.services import robot_manager as rm, sim_robot_client as sim
    mgr = rm.RobotManager()
    mgr.arms["sim_follower1"] = rm.SimArmInfo(iface="sim_follower1")
    mgr.arms["sim_follower1"].connected = True
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: [{"id": "sim_follower1", "arm": None}] if m == "scan" else default)
    mgr.sync_sim_arms()
    assert mgr.arms["sim_follower1"].connected is False, "데몬이 풀었는데 연결됨으로 남았다"
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: [{"id": "sim_follower1", "arm": "sim_follower1"}] if m == "scan" else default)
    mgr.sync_sim_arms()
    assert mgr.arms["sim_follower1"].connected is True
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: default)     # 데몬 죽음
    mgr.sync_sim_arms()
    assert mgr.arms["sim_follower1"].connected is False, "데몬이 죽었는데 연결됨으로 남았다"
    src = inspect.getsource(__import__("app.routers.robots", fromlist=["list_ports"]).list_ports)
    assert "sync_sim_arms" in src, "/ports 폴링이 sim 연결 사실을 안 맞춘다"


def test_attaching_a_sim_arm_the_daemon_already_holds_counts_as_connected(monkeypatch):
    """게이트웨이만 재시작하면 simd 는 브리지를 아직 붙들고 있어 attach 가 "이미
    연결"로 거절된다 — 그건 원하던 상태이지 실패가 아니다. 데몬 사실로 판정."""
    from app.services import robot_manager as rm, sim_robot_client as sim
    arm = rm.SimArmInfo(iface="sim_follower1")
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k:
                        [{"id": "sim_follower1", "arm": "sim_follower1"}] if m == "scan" else default)
    ok, _ = arm.connect()
    assert ok and arm.connected, "데몬이 이미 붙든 팔의 연결이 실패로 둔갑했다"
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: default)
    ok, msg = rm.SimArmInfo(iface="sim_follower1").connect()
    assert not ok and "simd" in msg


def test_go_to_walks_to_the_target_instead_of_one_rate_limited_step():
    """⚠ **실측 결함**: 안전 필터는 호출 한 번에 관절당 step_limit 만큼만 허용하는데
    go_to 가 한 번만 지나 목표를 세팅하고 끝나 파킹이 −100 → −80 에서 멈췄다(웹
    파킹 버튼 완주 못 함). 램프는 매 걸음 지금 자세에서 필터를 다시 지나 걸어가고,
    브리지가 죽으면 그 자리에서 선다."""
    from piper_robot.safety import SafetyConfig
    from piper_sim.hub import ramp_goal
    world = {"joint1": 0.0, "joint2": -100.0, "joint3": 100.0, "joint4": 0.0, "joint5": 0.0, "joint6": 0.0, "gripper": 0.0}
    steps: list[dict] = []
    def set_goal(g):                      # 가짜 세계: 세팅한 목표에 즉시 도달
        steps.append(dict(g)); world.update(g)
    target = {"joint1": 0.0, "joint2": 6.0, "joint3": 12.0, "joint4": 0.0, "joint5": 100.0, "joint6": 0.0, "gripper": 100.0}
    assert ramp_goal(lambda: dict(world), set_goal, target, SafetyConfig(), dt=0.0) is True
    assert len(steps) > 1, "한 걸음에 끝났다 — 필터의 변화율 제한을 안 걷는다"
    assert abs(world["joint2"] - 6.0) <= 0.5 and abs(world["joint5"] - 100.0) <= 0.5
    world.update({"joint2": -100.0, "joint3": 100.0, "joint5": 0.0}); steps.clear()
    alive = iter([True, True, False])
    assert ramp_goal(lambda: dict(world), set_goal, target, SafetyConfig(), running=lambda: next(alive, False), dt=0.0) is False
    assert len(steps) == 2 and world["joint2"] < 0, "브리지가 죽었는데 계속 걸었다"


def test_go_to_does_not_block_the_single_threaded_rpc_loop_and_parking_waits_for_arrival():
    """simd 의 RPC 루프는 요청 하나를 처리해 답하는 단일 스레드다 — go_to 가 램프
    내내 블로킹하면 scan/info/카메라가 10초 멈춘다(`/ports` 폴링·컨트롤). 램프는
    스레드로, 완주는 info 의 moving/reached 로; 게이트웨이 go_parking 이 그걸 기다린다."""
    from piper_sim.hub import SimHub
    from app.services.robot_manager import SimArmInfo
    src = inspect.getsource(SimHub.go_to)
    assert "Thread(" in src and "ramp_goal" in src and "return True" in src
    assert "moving" in inspect.getsource(SimHub.info) and "reached" in inspect.getsource(SimHub.info)
    park = inspect.getsource(SimArmInfo.go_parking)
    assert '"info"' in park and "moving" in park and "reached" in park, "파킹이 램프 완주를 안 기다린다"


def test_sim_cameras_track_the_daemon_connected_state_so_the_window_reconnects(monkeypatch):
    """⚠ **사용자 보고(2026)**: 조종 창은 뜨는데 카메라가 안 나온다. simd 가 재시작하면
    카메라 세그먼트가 사라지는데 게이트웨이가 connected=True 로 캐시한 채면 창이 연결을
    건너뛰어 렌더가 안 돌고 화면이 빈다 — sim 팔의 `sync_sim_arms` 와 같은 버그·같은 처방:
    스캔이 simd 의 connected 를 그대로 반영한다."""
    from app.services import camera_manager as cm
    mgr = cm.CameraManager()
    mgr.cameras["sim:top"] = cm.CameraInfo(id="sim:top", name="Sim top", cam_type="sim")
    mgr.cameras["sim:top"].connected = True                     # 옛 세션이 남긴 True
    monkeypatch.setattr(cm, "v4l2_hub", type("H", (), {"scan": staticmethod(lambda: [])})())
    monkeypatch.setattr(cm, "realsense_hub", type("H", (), {"scan": staticmethod(lambda: [])})())
    from app.services import sim_camera_client
    monkeypatch.setattr(sim_camera_client.sim_camera_hub, "scan",
                        lambda: [{"id": "sim:top", "name": "Sim top", "connected": False}])
    mgr.scan()
    assert mgr.cameras["sim:top"].connected is False, "simd 가 렌더 안 하는데 연결됨으로 남았다 — 화면이 빈다"
    monkeypatch.setattr(sim_camera_client.sim_camera_hub, "scan",
                        lambda: [{"id": "sim:top", "name": "Sim top", "connected": True}])
    mgr.scan()
    assert mgr.cameras["sim:top"].connected is True
    # simd 쪽 스캔이 실제로 connected 를 싣는가
    assert '"connected": c.connected' in (REPO / "sim" / "piper_sim" / "cameras.py").read_text()


def test_a_top_view_click_maps_to_a_table_position_for_the_cube(model):
    """블럭 옮기기(사용자 요청 2026): 탑뷰 클릭 픽셀(정규화 u,v)을 카메라 광선으로 쏴
    테이블 평면 교점으로 큐브를 옮긴다. 가운데=카메라 바로 아래(0.35,0), 위쪽=+x(앞),
    오른쪽=−y(탑뷰가 반시계 90°라). 테이블 밖은 가장자리로 클램프."""
    import mujoco

    from piper_sim.world import World

    # ⚠ 예전엔 `World.__new__` 로 뼈대만 만들어 썼다. 가상환경이 JSON 으로 옮겨 가면서 물체를
    #   아는 일이 `spec`·`jm.objects` 로 갔고, 뼈대에는 그게 없어 테스트가 죽었다 —
    #   진짜 World 를 쓴다(물리 스레드는 안 띄운다). 덤으로 **물체가 실제로 거기 가는지**도 본다.
    w = World()
    cam = mujoco.mj_name2id(w.model, mujoco.mjtObj.mjOBJ_CAMERA, "top")
    cam_x, cam_y = float(w.model.cam_pos[cam][0]), float(w.model.cam_pos[cam][1])
    cx, cy, _ = w.cube_from_ray("top", 0.5, 0.5, 640 / 480)          # 가운데 = 카메라 바로 아래
    assert abs(cx - cam_x) < 0.02 and abs(cy - cam_y) < 0.02, (cx, cy, cam_x, cam_y)
    assert w.object_pos("cube")[:2] == pytest.approx([cx, cy], abs=1e-6), "큐브가 클릭한 자리로 안 갔다"
    fx, fy, _ = w.cube_from_ray("top", 0.5, 0.15, 640 / 480)         # 위쪽 → 앞(+x)
    assert fx > cx + 0.1, "위쪽 클릭이 앞(+x)으로 안 간다"
    rx, ry, _ = w.cube_from_ray("top", 0.85, 0.5, 640 / 480)         # 오른쪽 → −y
    assert ry < cy - 0.1, "오른쪽 클릭이 −y 로 안 간다"
    ex, ey, _ = w.cube_from_ray("top", 0.02, 0.5, 640 / 480)         # 위 끝 → 테이블 밖 클램프
    assert ex <= 0.35 + 0.55 + 1e-6, "테이블 밖으로 안 클램프됐다"
    # 광선 계산 자체는 물체를 안 건드린다 — 편집기의 "끌어 배치"가 이걸 쓴다
    assert w.ray_to_table("top", 0.5, 0.5, 640 / 480, 0.02)[:2] == pytest.approx([cx, cy], abs=1e-6)
    assert w.ray_to_table("없는카메라", 0.5, 0.5, 640 / 480) is None
    src = (REPO / "daemons" / "simd.py").read_text()
    assert '"cube_from_view"' in src and '"object_from_view"' in src


def test_the_teleop_keys_still_work_in_an_environment_someone_made():
    """⚠ 실기 보고(2026-09-17): "R키나 B키가 안 먹혀."

    월드는 물체를 id 로 다루게 일반화했는데 **조종 창 경로만 `cube` 를 박아 두고 있었다.**
    기본 가상환경에서는 맞지만 편집기로 만든 환경은 물체가 `box1` 이라 R(환경 리셋)도
    B(블럭 옮기기)도 죽었다. 게다가 `sim.call` 이 예외를 삼켜 화면에는 "simd 가 응답하지
    않습니다" 라고 떴다 — 사람은 멀쩡한 데몬을 재시작하러 간다.

    이제 이름을 안 준 자리는 **첫 번째 움직이는 물체**다(시연이 쓰는 규칙과 같다).
    """
    from piper_sim.hub import SimHub

    h = SimHub()
    try:
        h.load_scene({"name": "내 환경", "objects": [
            {"id": "box1", "shape": "box", "size": [.02, .02, .02], "pos": [0.33, 0.05, 0.02]},
            {"id": "bin1", "shape": "preset:bin", "movable": False, "pos": [0.35, -0.25, 0]}]})
        hit = h.cube_from_view("sim:top", 0.5, 0.5)      # B 키
        assert hit["ok"] and hit["object"] == "box1", f"B 키가 이름을 박고 있다: {hit}"
        h.place_object("box1", 0.40, 0.10)
        back = {o["id"]: o["pos"] for o in h.reset_objects()}   # R 키(물체만)
        assert back["box1"][:2] == pytest.approx([0.33, 0.05], abs=1e-6), "R 키가 물체를 안 돌려놨다"
        assert h.default_object() == "box1"
    finally:
        h.release_all()
        if h.world:
            h.world.stop()

    hub_src = (REPO / "sim" / "piper_sim" / "hub.py").read_text()
    compat = hub_src.split("# ── 옛 이름", 1)[1]
    # 응답의 `cube` **키**는 옛 부르는 쪽 자리라 둔다 — 막아야 할 것은 물체를 그 **이름으로
    # 찾는** 일이다. 둘을 문법으로는 못 가르므로 "기본 물체로 푸는가"를 함께 본다.
    assert '("cube"' not in compat and "'cube'" not in compat, "옛 이름 껍질이 물체를 이름으로 찾는다"
    assert compat.count("default_object()") >= 3, "첫 움직이는 물체로 안 푼다"
    wl = (REPO / "backend" / "app" / "services" / "web_leader.py").read_text()
    assert '"reset_objects"' in wl and '"reset_cube"' not in wl, \
        "환경 리셋이 물체 하나만 옮긴다"
    router = (REPO / "backend" / "app" / "routers" / "web_leader.py").read_text()
    assert "sim.call_strict" in router, \
        "예외를 삼켜 '물체가 없습니다' 가 'simd 가 응답하지 않습니다' 로 바뀐다"


def test_a_height_is_read_from_the_simulated_depth():
    """그린 깊이와 자세가 서로 맞는다 — 큐브 윗면은 40mm, 빈 테이블은 0. 컬러 화면은 그 뒤에도 그대로다."""
    from app.services import goal_leader as G
    from app.services import sight, sim_robot_client
    from piper_sim.hub import SimHub

    h = SimHub()
    try:
        before = h.cameras._ask(h.cameras.cams["top"])
        if before is None:
            pytest.skip("이 기계에서는 렌더가 안 된다")
        h.reset_cube(0.35, 0.05)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sim_robot_client, "call", lambda name, *a, **k: getattr(h, name)(*a))
            depth, view = G.camera_depth("sim_follower1", "sim_top", {}, 0), h.camera_poses()["top"]
            assert "주지 않습니다" in G.camera_depth("sim_follower1", "sim_none", {}, 0)
        for p, want in (((0.35, 0.05, 0.04), 40), ((0.45, -0.1, 0.0), 0)):
            x, y, z = np.reshape(view["mat"], (3, 3)).T @ (np.array(p) - view["pos"])
            f = 240 / np.tan(np.radians(view["fovy"]) / 2)
            assert sight.height(view, depth, 320 - f * x / z, 240 + f * y / z, 640, 480) == pytest.approx(want, abs=1)
        after = h.cameras._ask(h.cameras.cams["top"])
        assert after.shape == before.shape and after.dtype == np.uint8 and after.std() > 5, "깊이를 그린 뒤 컬러가 깨졌다"
    finally:
        h.cameras.stop()
