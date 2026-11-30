"""웹 리더 — 키보드·마우스가 가리키는 자세를 가상 리더 세그먼트로 (feature/web-leader.md).

브라우저가 아니라 게이트웨이가 적분한다. 입력이 100ms 끊기면 속도 0. EE 는 릴레이
POSE 와 같은 IK 이고 못 풀면 목표를 되돌린다. 팔로워는 릴레이가 움직인다 — 새 경로가 없다.
"""

from pathlib import Path

import numpy as np
import pytest

from app.services import web_leader as W

REPO = Path(__file__).resolve().parents[2]
HOME = {f"joint{i}": 0.0 for i in range(1, 7)} | {"gripper": 50.0}


def _run(integ, secs, dt=1 / 30, **feed):
    t = 100.0
    for _ in range(int(secs / dt)):
        if feed:
            integ.feed(t, **feed)
        integ.step(t, dt); t += dt
    return integ.pose, t


def test_a_held_key_moves_one_joint_at_the_set_speed_and_letting_go_stops_it():
    integ = W.Integrator(HOME)
    pose, t = _run(integ, 1.0, keys=["q"])
    assert pose["joint1"] == pytest.approx(W.JOINT_SPEED, abs=1.5)
    assert all(pose[j] == 0.0 for j in W.JOINTS if j != "joint1")
    # 입력이 끊기면(100ms) 속도 0 — 키를 "놓지" 않았어도 팔은 선다
    before = pose["joint1"]
    for _ in range(15):
        integ.step(t, 1 / 30); t += 1 / 30
    assert integ.pose["joint1"] == pytest.approx(before, abs=W.JOINT_SPEED * 0.12)
    pose, _ = _run(W.Integrator(HOME), 1.0, keys=["a"], shift=True)
    assert pose["joint1"] == pytest.approx(-W.JOINT_SPEED * W.JOINT_FAST, abs=4)
    pose, _ = _run(W.Integrator(HOME), 10.0, keys=["w"], shift=True)
    assert pose["joint2"] == 100.0, "범위를 넘지 않는다"


def test_gripper_buttons_wheel_and_snap_clicks():
    integ = W.Integrator(HOME)
    pose, _ = _run(integ, 0.5, mouse={"buttons": [0]})          # 왼쪽 누르는 동안 닫힌다
    assert pose["gripper"] == pytest.approx(50 - W.GRIPPER_SPEED * 0.5, abs=3)
    integ.feed(200.0, keys=[], click="open"); integ.step(200.0, 1 / 30)
    assert integ.pose["gripper"] == 100.0
    integ.feed(201.0, keys=[], select="joint3"); integ.step(201.0, 1 / 30)
    integ.feed(201.1, keys=[], mouse={"wheel": -3}); integ.step(201.1, 1 / 30)
    assert integ.pose["joint3"] == pytest.approx(3 * W.WHEEL_JOINT)
    integ.feed(202.0, keys=[], mouse={"dx": 150, "dy": -150, "buttons": [2]}); integ.step(202.0, 1 / 30)
    assert integ.pose["joint1"] == pytest.approx(10.0) and integ.pose["joint2"] == pytest.approx(10.0)


class _FakeModel:
    """IK 를 흉내 낸다 — 목표 x 를 joint2 로 바꾼 것처럼. 실패 조건은 테스트가 정한다."""
    def __init__(self):
        self.fail = False; self.jump = False; self.low = 1.0; self.slope = 0.0
    def fk(self, q):
        T = np.eye(4); T[:3, 3] = [0.3 + q[1], q[0], 0.2]; return T        # 1 m / rad — 작은 걸음이 작은 각
    def ik(self, T, seed):
        q = seed.copy(); q[1] = T[0, 3] - 0.3; q[0] = T[1, 3]
        if self.jump:
            q[3] = seed[3] + np.radians(60)
        class S: ok = not self.fail; iters = 3; pos_mm = 40.0 if self.fail else 0.1; rot_deg = 0.1
        S.q = q; return S
    def lowest_z(self, q):
        return self.low + self.slope * q[1]          # slope≠0 이면 앞뒤 이동이 높이를 바꾼다


def test_ee_mode_integrates_mouse_into_the_target_and_reverts_when_ik_refuses(monkeypatch):
    integ = W.Integrator(HOME)
    fake = _FakeModel(); integ.model = fake
    monkeypatch.setattr("app.services.relay._norm_from_rad", lambda q: {f"joint{i + 1}": float(np.degrees(q[i])) for i in range(6)})
    integ.set_mode("ee")
    x0 = integ.T[0, 3]
    integ.feed(300.0, keys=[], mouse={"dy": -300}); integ.step(300.0, 1 / 30)     # 위로 300px = 앞으로 6cm
    assert integ.T[0, 3] == pytest.approx(x0 + 0.06, abs=1e-6) and integ.blocked == ""
    assert integ.pose["joint2"] != 0.0, "IK 해가 자세에 반영된다"
    integ.feed(300.1, keys=[], mouse={"wheel": 2}); integ.step(300.1, 1 / 30)      # 휠 아래 = z 내림
    assert integ.T[2, 3] == pytest.approx(0.2 - 2 * W.WHEEL_Z, abs=1e-6)
    R0 = integ.T[:3, :3].copy()
    integ.feed(300.2, keys=["e"]); integ.step(300.2, 1 / 30)   # e = 요(회전키) — 마우스 없이도 회전
    assert not np.allclose(integ.T[:3, :3], R0)
    fake.fail = True; T_before = integ.T.copy()
    integ.feed(300.3, keys=["w"]); integ.step(300.3, 1 / 30)   # w = 피치
    assert np.allclose(integ.T, T_before) and "도달 불가" in integ.blocked
    fake.fail = False; fake.jump = True
    integ.feed(300.4, keys=["w"]); integ.step(300.4, 1 / 30)
    assert np.allclose(integ.T, T_before) and "막혀" in integ.blocked
    fake.jump = False; fake.low = -0.05; fake.slope = -1.0; integ.floor_cm = -4.0
    integ.feed(300.5, keys=[], mouse={"dy": -30}); integ.step(300.5, 1 / 30)   # 이동으로 바닥 아래
    assert np.allclose(integ.T, T_before) and "바닥" in integ.blocked
    # 이미 한계 아래여도 올라오는 쪽은 열려 있다 — 다 막으면 EE 모드로 빠져나올 길이 없다
    integ.feed(300.55, keys=[], mouse={"dy": 30}); integ.step(300.55, 1 / 30)
    assert integ.blocked == "" and fake.lowest_z(integ.q_rad) * 100 < -4.0
    assert integ.T[0, 3] < T_before[0, 3]
    T_before = integ.T.copy()
    integ.pose_lock = True; fake.low = 1.0
    integ.feed(300.6, keys=["e"]); integ.step(300.6, 1 / 30)                          # 자세 고정: 회전키 무시
    assert np.allclose(integ.T, T_before)


def test_start_publishes_the_anchor_then_relays_with_the_web_leader_name(monkeypatch):
    from app.services import web_leader as svc
    published, started, stopped = [], [], []
    class FakeReader:
        def __init__(self, iface): self.iface = iface
        def read(self): return {"values": dict(HOME)}
        def close(self): pass
    class FakeWriter:
        def __init__(self, name): self.name = name; published.append(name)
        def publish(self, values): published.append(dict(values)); return 1
        def close(self): stopped.append("closed")
    from piper_shm import arm as shm_arm
    monkeypatch.setattr(shm_arm, "StateReader", FakeReader)
    monkeypatch.setattr(shm_arm, "StateWriter", FakeWriter)
    monkeypatch.setattr("app.services.robot_manager._call", lambda *a, **k: {"enabled": True, "min_z_cm": -4})
    from app.services import relay
    class FakeRelay:
        is_running = False
        follower = None
        def start(self, leader, follower, mode, la, fa): started.append((leader, follower, mode, la, fa)); self.is_running = True; self.follower = follower
        def stop(self, follower=None): stopped.append("relay"); self.is_running = False
        def by_leader(self, leader): return self if self.is_running and leader == svc.LEADER_NAME else None
        def status(self, follower=None): return {"leader": svc.LEADER_NAME, "running": self.is_running, "holding": True, "sent": 3, "stale": False, "blocked": ""}
    monkeypatch.setattr(relay, "relays", FakeRelay())
    wl = svc.WebLeader()
    st = wl.start("sim_follower1")
    try:
        assert published[0] == svc.LEADER_NAME and published[1] == HOME, "릴레이가 읽을 앵커를 먼저 발행한다"
        assert started == [(svc.LEADER_NAME, "sim_follower1", "joint", "piper", "piper")]
        assert st["running"] and st["follower"] == "sim_follower1" and wl.integ.floor_cm == -4.0
        with pytest.raises(RuntimeError, match="이미"):
            wl.start("can0")
        wl.input(keys=["q"], mouse={}, shift=False, ctrl=False)
    finally:
        wl.stop()
    assert "relay" in stopped and "closed" in stopped and not wl.is_running
    with pytest.raises(RuntimeError, match="조종 중이 아닙니다"):
        wl.input(keys=[])


def test_the_window_owns_the_input_and_lets_go_when_it_loses_the_user():
    """별도 창 — 포인터 락은 클릭으로, 창 닫힘은 beacon 으로 stop, 포커스 잃음은 정지 상태,
    heartbeat 도 이 창이, 우클릭 메뉴는 막는다. 첫 클릭은 그리퍼가 아니다."""
    src = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    for needle in ("requestPointerLock()", "pointerlockchange", "'pagehide'", "sendBeacon('/api/leader/web/stop'",
                   "addEventListener('blur'", "visibilitychange", "/estop/heartbeat", "'contextmenu'",
                   "/leader/web/input", "e.code === 'Tab'", "e.code === 'Space'", "held < 150", "/preview?t="):
        assert needle in src, needle
    assert "window.confirm(" not in src
    pages = (REPO / "frontend" / "src" / "config" / "pages.ts").read_text()
    assert "{ path: '/teleop', label: msg('조종 창'), component: TeleopWindowPage, nav: false, standalone: true }" in pages
    robots = (REPO / "frontend" / "src" / "pages" / "RobotsPage.tsx").read_text()
    assert "window.open(`/teleop?follower=${encodeURIComponent(arm.iface)}`, 'piper-teleop'" in robots, "이름 고정 창 — 둘이 한 팔을 조종하지 않는다"
    router = (REPO / "backend" / "app" / "routers" / "web_leader.py").read_text()
    for path in ('"/start"', '"/input"', '"/stop"', '"/status"'):
        assert path in router


def test_recording_takes_the_follower_from_the_relay_and_the_leader_keeps_publishing(monkeypatch):
    """수집 중엔 녹화 프로세스가 팔로워 명령 세그먼트를 쥔다 — 릴레이가 같이 쥘 수 없다.
    그래서 웹 리더는 발행만 하고, 녹화가 piper_leader_shm 으로 세그먼트를 읽는다."""
    from app.services import web_leader as svc
    class FakeReader:
        def __init__(self, iface): pass
        def read(self): return {"values": dict(HOME)}
        def close(self): pass
    class FakeWriter:
        def __init__(self, name): self.pub = 0
        def publish(self, values): self.pub += 1; return self.pub
        def close(self): pass
    from piper_shm import arm as shm_arm
    monkeypatch.setattr(shm_arm, "StateReader", FakeReader); monkeypatch.setattr(shm_arm, "StateWriter", FakeWriter)
    monkeypatch.setattr("app.services.robot_manager._call", lambda *a, **k: {})
    from app.services import relay
    calls = []
    class FakeRelay:
        is_running = False; holding = False
        follower = None
        def start(self, *a): calls.append("start"); self.is_running = self.holding = True; self.follower = a[1]
        def stop(self, follower=None): calls.append("stop"); self.is_running = self.holding = False
        def by_leader(self, leader): return self if self.is_running and leader == svc.LEADER_NAME else None
        def status(self, follower=None): return {"leader": svc.LEADER_NAME if self.is_running else None, "running": self.is_running, "holding": self.holding, "sent": 0, "stale": False, "blocked": ""}
    monkeypatch.setattr(relay, "relays", FakeRelay())
    wl = svc.WebLeader()
    try:
        wl.start("can0")                                   # 실기: 속도 절반
        assert wl.integ.speed_scale == 0.5 and wl.status()["relaying"] is True
        assert wl.release_follower() is True and calls == ["start", "stop"]
        assert wl.is_running and wl.status()["publishing"] and wl.status()["relaying"] is False
        assert wl.release_follower() is False
    finally:
        wl.stop()
    wl2 = svc.WebLeader()
    try:
        wl2.start("sim_follower1", relay=False)            # 수집이 먼저 시작한 경우
        assert calls == ["start", "stop"] and wl2.integ.speed_scale == 1.0 and wl2.status()["relaying"] is False
    finally:
        wl2.stop()
    src = (REPO / "backend" / "app" / "routers" / "recording.py").read_text()
    head = src.split("async def start_recording", 1)[1]
    assert head.index("web_leader.release_follower") < head.index("require_idle(Activity.RECORDING)"), \
        "릴레이가 수동 조작 잠금을 쥔 채면 require_idle 이 먼저 막는다 — 놓는 게 먼저다"
    assert 'web_leader.start, body.robot_port, "joint", False' in src
    page = (REPO / "frontend" / "src" / "pages" / "RecordingPage.tsx").read_text()
    # 리더 **종류** 하나 — 조종 창(사람)과 스크립트 시연(시뮬)이 같은 세그먼트를 쓴다
    # (feature/sim-env.md 4단계). 둘로 나누면 수집 화면이 매번 하나 더 묻는다.
    assert '<option value="web_leader1">{t(\'게이트웨이 리더 (조종 창 · 시뮬 시연)\')}</option>' in page \
        and "'piper-teleop'" in page
    wl_router = (REPO / "backend" / "app" / "routers" / "web_leader.py").read_text()
    assert "ex.is_running(ex.Activity.RECORDING)" in wl_router and "not recording" in wl_router


def test_environment_reset_ramps_the_arm_home_and_only_teleports_the_cube(monkeypatch):
    """환경 리셋 — 큐브만 시작 위치로 텔레포트, **팔은 램프로 복귀**(순간이동 아님). 조종
    중이면 리더 자세를 파킹으로 램프해 팔로워가 따라오고 수집엔 복귀가 액션으로 기록된다.
    리더가 없으면 데몬 go_to 가 램프한다. 실기 팔은 거절."""
    from app.services import web_leader as svc, sim_robot_client as sim
    import pytest
    calls = []
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: calls.append((m, a)) or default)
    # 조종 중이 아닐 때: 큐브 텔레포트 + 데몬 go_to 램프
    svc.web_leader.integ = None; svc.web_leader._writer = None; svc.web_leader.follower = None
    r = svc.reset_sim_world("sim_follower1")
    # ⚠ **움직이는 물체 전부**다 — 이름을 박은 `reset_cube` 는 사람이 만든 가상환경에서
    #   아무것도 안 옮겼다(실기 2026-09-17: "R키가 안 먹혀").
    assert r["homing"] is True and ("reset_objects", ()) in calls
    assert any(c[0] == "go_to" and c[1][0] == "sim_follower1" and c[1][1] == svc.PARKING for c in calls), "리더 없으면 데몬이 램프"
    with pytest.raises(RuntimeError, match="실기"):
        svc.reset_sim_world("can0")
    # 조종 중이면 리더가 **램프**로 파킹으로 (즉시 스냅 아님)
    integ = svc.Integrator({f"joint{i}": 50.0 for i in range(1, 7)} | {"gripper": 80.0})
    svc.web_leader.integ = integ; svc.web_leader._writer = object(); svc.web_leader.follower = "sim_follower1"
    try:
        svc.reset_sim_world("sim_follower1", arm_only=True)
        assert integ.homing == svc.PARKING, "리더가 램프 목표(파킹)를 안 잡았다"
        assert integ.pose["joint1"] == 50.0, "복귀가 순간이동이면 안 된다 — 램프여야 한다"
        # 스텝을 돌리면 서서히 다가간다
        for _ in range(200):
            integ.step(0, 1/30)
        assert abs(integ.pose["joint2"] - svc.PARKING["joint2"]) < 1.0 and integ.homing is None
    finally:
        svc.web_leader.integ = None; svc.web_leader._writer = None; svc.web_leader.follower = None
    assert "def start_homing" in (REPO / "backend" / "app" / "services" / "web_leader.py").read_text()
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "/leader/web/reset" in win and "환경 리셋" in win and "e.code === 'KeyR'" in win



def test_ee_rotation_keys_and_mouse_move_the_pose_together(monkeypatch):
    """EE 는 마우스=이동, QWEASD=회전 → 드래그하며 키를 눌러 6D 를 동시에 움직인다
    (사용자 결정 2026). q/a=roll, w/s=pitch, e/d=yaw."""
    import numpy as np
    from app.services import web_leader as W
    rot_keys = {k: v for k, v in W.EE_KEYS.items() if v[0] in ("roll", "pitch", "yaw")}
    assert rot_keys == {"q": ("roll", 1), "a": ("roll", -1), "w": ("pitch", 1),
                        "s": ("pitch", -1), "e": ("yaw", 1), "d": ("yaw", -1)}
    integ = W.Integrator(HOME)
    fake = _FakeModel(); integ.model = fake
    monkeypatch.setattr("app.services.relay._norm_from_rad", lambda q: {f"joint{i+1}": float(np.degrees(q[i])) for i in range(6)})
    integ.set_mode("ee")
    x0 = integ.T[0, 3]; R0 = integ.T[:3, :3].copy()
    # 마우스 앞으로 + w(pitch) 동시
    integ.feed(400.0, keys=["w"], mouse={"dy": -150}); integ.step(400.0, 1/30)
    assert integ.T[0, 3] > x0 + 0.02, "마우스 이동이 안 먹었다"
    assert not np.allclose(integ.T[:3, :3], R0), "키 회전이 안 먹었다 (동시 6D)"


def test_ee_mouse_can_be_switched_off_with_a_checkbox():
    """EE 모드에서 마우스 입력을 끄는 체크박스 (사용자 요청 2026-09-14) — 키패드로만 움직일 때
    손이 스친 마우스가 팔을 밀지 않게. 이동·휠·버튼 **전부** 무시하고, 관절 모드에선 효과가
    없으며(거긴 드래그가 관절이다), 켜는 순간 쌓인 델타·버튼을 버리고, 브라우저에 기억한다."""
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert 'type="checkbox" checked={mouseOff}' in win and "마우스 끄기" in win
    # EE 모드에서만 보인다 — 체크박스 바로 앞(몇 줄 안)에 모드 조건이 있다
    before = win.split('type="checkbox" checked={mouseOff}', 1)[0]
    assert "{mode === 'ee' && (" in before[-800:], "체크박스가 관절 모드에서도 보인다"
    # 핸들러는 의존성 없는 effect 라 ref 로 읽고, EE 모드일 때만 무시한다
    assert "const off = () => mouseOffRef.current && modeRef.current === 'ee'" in win
    handlers = win.split("const off = () =>", 1)[1].split("const ctx =", 1)[0]
    for h in ("const move", "const wheel", "const down", "const up"):
        body = handlers.split(h, 1)[1].split("\n", 1)[0]
        assert "off()" in body, f"{h} 가 마우스 끄기를 무시한다"
    # 휠은 무시하더라도 페이지 스크롤은 막는다 (preventDefault 가 off 판정보다 먼저)
    wheel = handlers.split("const wheel", 1)[1].split("\n", 1)[0]
    assert wheel.index("e.preventDefault()") < wheel.index("off()")
    # 켜는 순간 쌓인 입력을 버리고, 기억한다
    assert "mouse.current.buttons.clear() }" in win.split("mouseOffRef.current = mouseOff", 1)[1].split("}, [mouseOff])", 1)[0]
    assert "localStorage.setItem('piper_teleop_ee_mouse_off'" in win and "localStorage.getItem('piper_teleop_ee_mouse_off')" in win
    # ⚠ 키보드 전용이면 **클릭 없이 키가 곧 시작**이다 (사용자 보고 2026-09-14: 클릭 전엔 키가 안 먹었다).
    #   조종 키 keydown 이 리더를 띄우고(준비 전·이미 실행 중이면 안 띄움), 클릭해도 포인터 락을 안 건다.
    keydown = win.split("const down = (e: KeyboardEvent)", 1)[1].split("const up = (e: KeyboardEvent)", 1)[0]
    assert "if (!running.current && mouseOffRef.current && modeRef.current === 'ee' && !loading) void start()" in keydown
    assert keydown.index("keys.current.add(k)") < keydown.index("void start()"), "키를 등록하기 전에 시작한다"
    click = win.split("const onArenaClick", 1)[1].split("requestPointerLock()", 1)[0]
    assert "if (kbOnly) return" in click, "키보드 전용인데 클릭이 커서를 숨긴다"
    assert "조종 키를 누르면 시작" in win, "헤더가 여전히 '클릭해서 시작'이라고만 말한다"


def test_recording_can_be_stopped_from_where_the_operator_is():
    """실기(2026-09-14): 조종 창에 있다가 수집 페이지로 건너가 정지를 눌렀는데 그 탭이 마비돼
    못 세웠다. 두 길을 연다 — 조종 창의 "수집 중" 상태에 [수집 정지] 버튼, 수집 페이지의 ESC
    (라벨은 오래전부터 "(ESC)" 였는데 처리기가 없었다). 둘 다 실패를 말하고, 시간 제한이 있다."""
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "api.post('/recording/stop', undefined, { timeoutMs: 10_000 })" in win
    assert "{st.running && st.relaying === false && (" in win and "{t('수집 정지')}</button>" in win, \
        "조종 창에 수집 정지 버튼이 없다"
    assert "수집 정지 실패" in win, "실패를 안 말한다"
    rec = (REPO / "frontend" / "src" / "pages" / "RecordingPage.tsx").read_text()
    esc = rec.split("// ESC = 정지", 1)[1].split("}, [isRunning])", 1)[0]
    assert "e.key !== 'Escape'" in esc and "void handleStop()" in esc, "ESC 가 정지를 안 부른다"
    assert "t.tagName === 'INPUT'" in esc, "입력 칸에서 ESC 를 눌러도 정지된다"
    assert "if (!isRunning) return" in esc, "수집 중이 아닐 때도 ESC 처리기가 걸린다"


def test_zero_key_toggles_the_gripper_and_the_backend_decides_which_way():
    """0(본체·키패드) = 그리퍼 토글 (사용자 요청 2026-09-14). 어느 쪽으로 갈지는 **백엔드**가
    지금 값을 보고 정한다 — 창이 보는 상태는 폴링이라 낡을 수 있고, 반쯤 열린 채면 50 을
    기준으로 "더 열린 쪽"을 지금 상태로 본다."""
    from app.services import web_leader as W
    dt = 1 / 30
    integ = W.Integrator(HOME)
    integ.feed(200.0, click="open"); integ.step(200.0, dt)
    assert integ.pose["gripper"] == 100.0
    # ⚠ 닫기도 열기도 **램프**다 — 한 번 누르면 2초에 걸쳐 (사용자 요청 2026-09-14: 0.67초도 너무 빠르다).
    #   스냅은 시뮬에서 18ms 에 닫혀 "속도"가 없었다. 한 틱에 GRIPPER_TOGGLE_SPEED·dt 만큼, 목표에 닿으면 끝.
    assert 1.5 <= 100.0 / W.GRIPPER_TOGGLE_SPEED <= 2.5, "전행정이 2초 언저리가 아니다"
    integ.feed(200.1, click="toggle"); integ.step(200.1, dt)
    assert integ.pose["gripper"] == pytest.approx(100.0 - W.GRIPPER_TOGGLE_SPEED * dt), "토글 닫기가 스냅이다"
    for i in range(2, 45):
        integ.feed(200.0 + i * dt, keys=[]); integ.step(200.0 + i * dt, dt)
    assert integ.pose["gripper"] > 0.0, "1.5초 만에 다 닫혔다 — 램프가 너무 빠르다"
    for i in range(45, 80):
        integ.feed(200.0 + i * dt, keys=[]); integ.step(200.0 + i * dt, dt)
    assert integ.pose["gripper"] == 0.0, "램프가 끝까지 안 닫는다"
    # 열기도 같은 램프
    integ.feed(203.0, click="toggle"); integ.step(203.0, dt)
    assert integ.pose["gripper"] == pytest.approx(W.GRIPPER_TOGGLE_SPEED * dt), "닫혀 있는데 토글 열기가 램프가 아니다"
    for i in range(1, 80):
        integ.feed(203.0 + i * dt, keys=[]); integ.step(203.0 + i * dt, dt)
    assert integ.pose["gripper"] == 100.0, "램프가 끝까지 안 연다"
    # 반쯤: 30 은 닫힌 쪽 → 열기 시작, 50 은 열린 쪽 → 닫기 시작
    integ.pose["gripper"] = 30.0
    integ.feed(206.0, click="toggle"); integ.step(206.0, dt)
    assert integ.pose["gripper"] == pytest.approx(30.0 + W.GRIPPER_TOGGLE_SPEED * dt), "반쯤(30) 은 닫힌 쪽 — 열어야 한다"
    integ.pose["gripper"] = 50.0
    integ.feed(206.1, click="toggle"); integ.step(206.1, dt)
    assert integ.pose["gripper"] == pytest.approx(50.0 - W.GRIPPER_TOGGLE_SPEED * dt), "50 은 열린 쪽 — 닫기 시작해야 한다"
    # 램프 도중에 손으로 만지면(] = 열기 키) 램프가 풀리고 손이 이긴다
    integ.feed(202.3, keys=["]"]); integ.step(202.3, dt)
    assert integ.gripper_ramp_to is None and integ.pose["gripper"] > 50.0 - W.GRIPPER_TOGGLE_SPEED * dt, "손 입력이 램프를 못 끊는다"
    # 창: 본체 0 과 키패드 0 이 toggle 클릭으로 가고, 도움말 공통 묶음에 적혀 있다
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "e.code === 'Digit0' || e.code === 'Numpad0'" in win and "pending.current.click = 'toggle'" in win
    common = win.split("const COMMON_ROWS", 1)[1].split("function HelpSection", 1)[0]
    assert "그리퍼 토글" in common, "0 이 도움말에 없다"


def test_ee_keypad_keys_move_xyz_with_the_same_signs_as_the_mouse(monkeypatch):
    """EE 이동을 마우스만이 아니라 **키패드로도** — 방향키 8/2/4/6 = 앞뒤·좌우, +/− = 위아래
    (사용자 요청 2026-09-14). 부호는 마우스와 같아야 한다: 마우스 위(dy<0)=+x 이므로 8 도 +x,
    마우스 오른쪽(dx>0)=−y 이므로 6 도 −y, 휠 위=+z 이므로 + 도 +z. 창은 e.code(물리 키)를
    이 이름으로 바꿔 보내므로 NumLock 상태와 무관하다."""
    import numpy as np
    from app.services import web_leader as W
    assert {k: W.EE_KEYS[k] for k in ("x+", "x-", "y+", "y-", "z+", "z-")} == {
        "x+": ("x", 1), "x-": ("x", -1), "y+": ("y", 1), "y-": ("y", -1), "z+": ("z", 1), "z-": ("z", -1)}
    monkeypatch.setattr("app.services.relay._norm_from_rad", lambda q: {f"joint{i+1}": float(np.degrees(q[i])) for i in range(6)})
    for key, axis, sign in (("x+", 0, 1), ("x-", 0, -1), ("y+", 1, 1), ("y-", 1, -1), ("z+", 2, 1), ("z-", 2, -1)):
        integ = W.Integrator(HOME); integ.model = _FakeModel(); integ.set_mode("ee")
        before = integ.T[axis, 3]
        integ.feed(400.0, keys=[key]); integ.step(400.0, 1 / 30)
        assert (integ.T[axis, 3] - before) * sign > 0, f"{key} 가 {'xyz'[axis]} 를 {'+' if sign > 0 else '−'} 로 안 움직인다"
    # 창: 키패드 8/2/4/6·+/− 가 그 이름으로 가고, 방향키 묶음도 같은 뜻, 도움말에 적혀 있다
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    for code, name in (("Numpad8", "x+"), ("Numpad2", "x-"), ("Numpad4", "y+"), ("Numpad6", "y-"),
                       ("NumpadAdd", "z+"), ("NumpadSubtract", "z-"), ("ArrowUp", "x+"), ("ArrowRight", "y-")):
        assert f"{code}: '{name}'" in win, f"{code} 가 {name} 으로 안 간다"
    ee = win.split("const EE_ROWS", 1)[1].split("const COMMON_ROWS", 1)[0]
    assert "키패드 8 / 2" in ee and "키패드 4 / 6" in ee and "키패드 + / −" in ee, "키패드 이동이 도움말에 없다"


def test_t_key_resets_only_the_arm_not_the_cube(monkeypatch):
    """T = 로봇 위치만 초기화 — 큐브·조명은 그대로 (사용자 요청 2026)."""
    from app.services import web_leader as svc, sim_robot_client as sim
    seen = []
    monkeypatch.setattr(sim, "call", lambda m, *a, default=None, **k: seen.append((m, a)) or default)
    svc.web_leader.integ = None; svc.web_leader._writer = None; svc.web_leader.follower = None
    r = svc.reset_sim_world("sim_follower1", arm_only=True)
    assert r["arm_only"] is True and not any(c[0] == "reset_objects" for c in seen), \
        "T(팔만)인데 물체를 건드렸다"
    seen.clear()
    svc.reset_sim_world("sim_follower1", arm_only=False)
    assert any(c[0] == "reset_objects" for c in seen), "환경 리셋은 물체를 시작 위치로"
    # 창: T 는 KEY_OF 로 안 가고 팔 리셋, EE 도움말은 QWEASD 회전
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "e.code === 'KeyT'" in win and "resetWorld(true)" in win
    assert "KeyT:" not in win, "T 가 KEY_OF 에 남아 관절 모드로 샌다"
    assert "롤 (+/−)" in win and "피치 (+/−)" in win and "요 (+/−)" in win, "EE 회전 키가 도움말에 없다"


def test_ee_resyncs_to_the_real_arm_when_they_diverge_so_it_never_gets_stuck(monkeypatch):
    """⚠ **사용자 보고(2026)**: 집다 먹통 → 로봇 초기화 → 그 뒤 마우스가 어디로도 못 감.
    EE 는 목표 T·시드 q 를 개루프로 누적하는데, 팔이 밖에서 리셋되면 통합기 믿음이
    실제와 어긋나 매 스텝 되돌려 영영 막힌다. 실제와 크게 벌어지면 실제로 재동기한다."""
    import numpy as np
    from app.services import web_leader as W
    integ = W.Integrator(HOME); integ.model = _FakeModel()
    monkeypatch.setattr("app.services.relay._norm_from_rad", lambda q: {f"joint{i+1}": float(np.degrees(q[i])) for i in range(6)})
    integ.set_mode("ee")
    # 팔을 멀리 옮겨 놓았다고 치고 몇 번 이동 (통합기 T 가 그쪽으로 누적)
    for _ in range(5):
        integ.feed(0, keys=[], mouse={"dy": -30}); integ.step(0, 1/30)
    far_T = integ.T.copy(); far_q = integ.q_rad.copy()
    # 밖에서 팔을 파킹으로 리셋 — 통합기는 아직 far_q 를 믿는다
    parking_q = np.zeros(6)
    integ.ee_resync(parking_q)
    assert not np.allclose(integ.q_rad, far_q), "실제와 벌어졌는데 재동기 안 됨 — 막힌 채로 남는다"
    assert np.allclose(integ.q_rad, parking_q) and integ.blocked == ""
    # 재동기 뒤 이동이 실제로 먹는다 (막히지 않음)
    z0 = integ.T[2, 3]
    integ.feed(0, keys=[], mouse={"wheel": -1}); integ.step(0, 1/30)
    assert integ.T[2, 3] != z0 and integ.blocked == ""
    # 작은 차이(추종 지연)면 재동기 안 한다 — 매 틱 튀지 않게
    integ.ee_resync(integ.q_rad + np.radians(2))
    assert np.allclose(integ.q_rad, parking_q, atol=1e-9), "작은 추종 지연에도 스냅하면 조작이 튄다"
    # 루프가 EE 모드에서 매 틱 재동기하는가 (소스 대조)
    src = (REPO / "backend" / "app" / "services" / "web_leader.py").read_text()
    loop = src.split("def _loop", 1)[1]
    assert "integ.observe(_follower_norm(reader))" in loop



def test_ee_seeds_ik_from_the_real_arm_so_an_obstacle_holds_the_target_at_the_arm():
    """시뮬이 장애물에 막혀 관절이 안 움직이면, IK 시드를 실제 관절로 잡아 목표가 실제보다
    앞서 달아나지 못하게 한다(사용자 지적 2026). 막힌 팔에서 계속 밀면 step 이 커져 상한에
    걸리고 목표는 실제에 붙잡힌다 — 풀리면 이어진다."""
    import numpy as np
    from app.services import web_leader as W

    class SteepModel:                       # 1cm 이동 = 큰 관절 변화 → 상한이 실제처럼 걸린다
        def fk(self, q):
            T = np.eye(4); T[:3, 3] = [0.3 + q[1] * 0.02, q[0] * 0.02, 0.2]; return T
        def ik(self, T, seed):
            q = seed.copy(); q[1] = (T[0, 3] - 0.3) / 0.02; q[0] = T[1, 3] / 0.02
            class S: ok = True; iters = 3; pos_mm = 0.1; rot_deg = 0.1
            S.q = q; return S
        def lowest_z(self, q): return 1.0
    integ = W.Integrator(HOME); integ.model = SteepModel()
    integ.set_mode("ee")
    stuck_norm = {f"joint{i+1}": 0.0 for i in range(6)} | {"gripper": 50.0}   # HOME 에 막혀 있다
    T0 = integ.T.copy(); blocked_seen = False
    for _ in range(20):
        integ.observe(stuck_norm)                 # 실제는 계속 HOME(막힘)
        integ.feed(0, keys=[], mouse={"dy": -300}); integ.step(0, 1/30)   # 세게 민다
        blocked_seen = blocked_seen or ("막혀" in integ.blocked)
    adv = float(integ.T[0, 3] - T0[0, 3])
    # 막힌 팔에서 계속 밀어도 목표는 상한(≈0.9cm)에서 멈춘다 — 무한히 달아나지 않는다
    assert adv < 0.02, f"막힌 팔인데 목표가 계속 달아났다: {adv*100:.1f}cm"
    assert blocked_seen, "막혔는데 사용자에게 아무 말도 안 했다"


def test_joint_mode_rebases_the_command_to_the_real_arm_when_blocked_or_reset():
    """관절 모드도 명령 자세가 실제와 크게 벌어지면(장애물·외부 리셋) 실제로 되맞춘다 —
    장애물에 대고 계속 밀지 않고, 리셋 뒤 옛 자세로 안 끌려간다."""
    from app.services import web_leader as W
    integ = W.Integrator({f"joint{i+1}": 40.0 for i in range(1, 7)} | {"gripper": 30.0})
    # 실제 팔이 파킹으로 리셋됐다(밖에서). 명령 자세는 아직 40.
    integ.observe({"joint1": 0.0, "joint2": -100.0, "joint3": 100.0, "joint4": 0.0, "joint5": 0.0, "joint6": 0.0, "gripper": 0.0})
    assert integ.pose["joint2"] == -100.0 and integ.pose["joint1"] == 0.0, "리셋됐는데 명령이 옛 자세로 남았다"
    assert integ.pose["gripper"] == 30.0, "그리퍼는 사용자 명령을 유지해야 한다"
    # 작은 추종 지연이면 되맞추지 않는다 (조작이 튀지 않게)
    integ.observe({f"joint{i+1}": (-100.0 if i == 1 else 100.0 if i == 2 else 0.0) + 3 for i in range(6)} | {"gripper": 0.0})
    assert integ.pose["joint2"] == -100.0, "작은 지연에도 되맞추면 관절 모드가 튄다"
    # 루프가 양 모드에서 observe 를 부르는가
    src = (REPO / "backend" / "app" / "services" / "web_leader.py").read_text()
    loop = src.split("def _loop", 1)[1]
    assert "integ.observe(_follower_norm(reader))" in loop


def test_the_teleop_window_shows_a_loading_gate_and_skips_the_slow_scan_for_sim():
    """조종 창은 카메라 준비 전(스캔·연결) 화면을 덮어 오조작을 막고, 시뮬은 실기 카메라
    프로브(~5초)를 건너뛰고 알려진 sim 카메라를 바로 연결한다(사용자 보고 2026)."""
    src = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "const [loading, setLoading] = useState(true)" in src
    assert "조종 화면 준비 중" in src and "z-20" in src and "if (loading || moveBlock) return" in src, "로딩 오버레이가 클릭을 안 막는다"
    # 시뮬 빠른 경로: scan 대신 알려진 sim 카메라 직접 연결
    simpath = src.split("follower.startsWith('sim_')", 1)[1].split("} else {", 1)[0]
    assert "'sim:top', 'sim:front', 'sim:wrist'" in simpath
    assert "api.get" not in simpath, "시뮬 경로가 느린 스캔을 부른다"
    assert "api.get<Cam[] | { cameras: Cam[] }>('/cameras/scan')" in src, "실기 팔은 여전히 스캔한다"


def test_the_window_streams_only_the_big_camera_and_shows_video_vs_input_liveness():
    """⚠ **사용자 보고(2026)**: 중간중간 멈춤 — 영상인지 입력인지 구분 안 됨. 원인은 영구
    MJPEG 스트림 3개가 브라우저 HTTP/1.1 연결(6개) 중 3개를 물어 30Hz 입력 POST 가 굶은
    것(서버는 3스트림 다 풀 fps). 큰 화면만 스트림, 작은 둘은 스냅샷 폴링(연결 안 뭄).
    그리고 영상(스트림 fps)·입력(전송 중인가)을 따로 표시해 무엇이 멈췄는지 보인다."""
    src = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    # 모든 카메라가 스냅샷 폴링 — 영구 MJPEG 스트림이 없다(연결 굶김·onLoad 오판 방지)
    assert "/stream" not in src, "아직 영구 스트림 img 가 남아 있다"
    big = src.split("relative bg-black rounded overflow-hidden\">", 1)[1].split("</div>", 1)[0]
    assert "/preview?t=${bigTick}" in big and "onLoad=" in big and "setBigTick" in big, "큰 화면이 자기속도 스냅샷 폴링이 아니다"
    # 영상/입력을 따로 보여 준다
    assert "영상 멈춤" in src and "영상 {videoFps" in src
    assert "입력 {inputLive" in src and "전달 중" in src
    assert "relay?.sent" in src, "입력 흐름을 relay 전송 증가로 판정하지 않는다"


def test_the_move_block_button_picks_the_object_first_then_the_place():
    """블럭 옮기기 — 버튼·B 키로 켜고 큰 화면을 **두 번** 클릭한다: 옮길 물체, 그다음 놓을 자리.

    ⚠ 예전엔 한 번 클릭에 "첫 번째 움직이는 물체"를 그리로 보냈다. 그건 물체가 하나일 때만
    맞는 규칙이었다 (사용자 지적 2026-09-17: "물체가 여러개가 될 수 있는데") — 가상환경을
    사람이 만들면 무엇이 첫 번째인지 화면에 안 보이고 고를 수도 없다.

    라우트는 시뮬 카메라만 받고, 클릭이 조종을 시작하지 않게 arena 전파를 막는다."""
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "e.code === 'KeyB'" in win and "블럭 옮기기" in win
    assert "/leader/web/pick" in win and "/leader/web/cube" in win and "placeBlock" in win
    assert "if (!blockTarget)" in win, "한 번 클릭에 바로 옮긴다 — 어느 물체인지 아무도 모른다"
    assert "object: blockTarget.id" in win, "고른 물체를 안 넘긴다"
    assert "옮길 물체를 클릭하세요" in win and "놓을 자리를 클릭하세요" in win, \
        "지금 무엇을 클릭해야 하는지 화면이 말 안 한다"
    assert "setBlockTarget(null); setMoveBlock" in win, "모드를 껐다 켜도 옛 선택이 남는다"
    assert "loading || moveBlock" in win, "블럭 모드에서 클릭이 조종을 시작하면 안 된다"
    assert "object-contain" in win and "naturalWidth" in win, "레터박스 보정 없이 픽셀→u,v 하면 어긋난다"

    router = (REPO / "backend" / "app" / "routers" / "web_leader.py").read_text()
    cube = router.split("async def move_cube", 1)[1].split("\n@router", 1)[0]
    assert 'cam.startswith("sim:")' in cube and '"object_from_view"' in cube
    assert "body.object" in cube, "고른 물체를 데몬에 안 넘긴다"
    pick = router.split("async def pick_object", 1)[1].split("\n@router", 1)[0]
    assert '"pick_from_view"' in pick and 'cam.startswith("sim:")' in pick
    assert 'r.get("reason")' in pick, "왜 못 골랐는지(테이블 밖·빈 자리) 안 말한다"


def test_the_help_button_opens_a_structured_panel_matching_the_backend_mappings():
    """도움말 — 창 안 버튼(또는 Shift+/)이 div 오버레이를 띄운다. 한 줄 요약이 아니라
    관절·EE·공통을 키/설명 행으로 나눠 읽히게 한다(사용자 요청 2026). 매핑은 백엔드와
    어긋나면 안 된다 — ⚠ 옛 도움말은 관절5 를 T/G 로 적었지만 T 는 팔 리셋이고 관절5 는
    가운데 드래그·휠 선택으로만 움직인다."""
    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    # 버튼(또는 Shift+/)이 오버레이를 여닫는다
    assert "{t('도움말')}</button>" in win and "e.code === 'Slash' && e.shiftKey" in win
    # 세 묶음을 키/설명 행으로
    assert "JOINT_ROWS" in win and "EE_ROWS" in win and "COMMON_ROWS" in win
    assert "조작 도움말" in win and win.count("<HelpSection ") == 3
    # 배경 클릭은 닫되 전파를 막아 조종(포인터 락)이 시작되지 않는다
    ov = win.split("{help && (", 1)[1].split(")}", 1)[0]
    assert "z-30" in ov and "e.stopPropagation(); setHelp(false)" in ov
    # ⚠ 관절5=T/G 오탐 재발 방지: 관절 묶음엔 T 행이 없고 관절5 는 가운데 드래그로
    joint = win.split("JOINT_ROWS", 1)[1].split("const EE_ROWS", 1)[0]
    assert "'T " not in joint and "T/G" not in joint, "관절5 를 다시 T 로 적었다(T 는 팔 리셋)"
    assert "'관절5'" in joint and "가운데 버튼 상하 드래그" in joint


def test_the_simulator_is_ee_only_and_the_backend_is_the_one_that_decides(monkeypatch):
    """시뮬은 **EE 전용** — 관절 모드를 없앤다 (사용자 요청 2026-09-17).

    ⚠ **실팔은 둘 다 남긴다.** 관절이 슬립하면 피드백이 거짓말을 하고(원점 틀어짐의 실체는
    클러치 슬립이다) IK 가 그 거짓 자세를 풀어 EE 가 못 미덥다 — 그때 팔을 움직일 마지막
    수단이 관절 모드다. 시뮬엔 슬립이 없고 EE 로만 쓴다.

    판정은 **백엔드 한 곳**(`ee_only`)이다. 창에만 두면 옛 창·다른 탭·직접 친 요청이
    `mode: 'joint'` 를 보내 세션이 관절로 넘어간다 — 그러면 화면은 EE 라고 적어 두고 팔은
    관절로 도는, 고치기 제일 어려운 종류의 불일치가 된다. 창은 그 사실을 그릴 뿐이다:
    Tab 도, 관절 표도, 관절 칩도 안 띄운다."""
    from app.services import web_leader as svc
    assert svc.ee_only("sim_follower1") and not svc.ee_only("can0") and not svc.ee_only("")

    class FakeReader:
        def __init__(self, iface): self.iface = iface
        def read(self): return {"values": dict(HOME)}
        def close(self): pass
    class FakeWriter:
        def __init__(self, name): pass
        def publish(self, values): return 1
        def close(self): pass
    from piper_shm import arm as shm_arm
    monkeypatch.setattr(shm_arm, "StateReader", FakeReader)
    monkeypatch.setattr(shm_arm, "StateWriter", FakeWriter)
    monkeypatch.setattr("app.services.robot_manager._call", lambda *a, **k: {})
    from app.services import relay
    class FakeRelay:
        is_running = False
        follower = None
        def start(self, *a): self.is_running = True; self.follower = a[1]
        def stop(self, follower=None): self.is_running = False
        def by_leader(self, leader): return self if self.is_running and leader == svc.LEADER_NAME else None
        def status(self, follower=None): return {"leader": svc.LEADER_NAME, "running": self.is_running,
                                                 "holding": True, "sent": 0, "stale": False, "blocked": ""}
    monkeypatch.setattr(relay, "relays", FakeRelay())

    wl = svc.WebLeader()
    wl.start("sim_follower1")            # 창이 mode 를 안 보내도 (서명 기본값은 "joint")
    try:
        assert wl.integ.mode == "ee", "시뮬이 관절 모드로 시작한다"
        wl.input(keys=[], mouse={}, shift=False, ctrl=False, mode="joint")
        assert wl.integ.mode == "ee", "옛 창의 Tab 이 시뮬을 관절로 되돌린다"
    finally:
        wl.stop()

    wl2 = svc.WebLeader()
    wl2.start("can0")                    # 실팔은 그대로 관절로 시작하고 Tab 으로 EE 에 간다
    try:
        assert wl2.integ.mode == "joint", "실팔에서 관절 모드가 사라졌다"
        wl2.input(keys=[], mouse={}, shift=False, ctrl=False, mode="ee")
        assert wl2.integ.mode == "ee"
    finally:
        wl2.stop()

    win = (REPO / "frontend" / "src" / "pages" / "TeleopWindowPage.tsx").read_text()
    assert "const eeOnly = follower.startsWith('sim_')" in win
    assert "useState<'joint' | 'ee'>(eeOnly ? 'ee' : 'joint')" in win, "시뮬 창이 관절로 시작한다"
    tab = win.split("if (e.code === 'Tab')", 1)[1].split("\n", 1)[0]
    assert "if (eeOnly) return" in tab, "시뮬에서 Tab 이 관절로 넘어간다"
    assert "if (s.mode && !eeOnly) setMode(s.mode)" in win, "상태 폴링이 시뮬을 관절로 되돌린다"
    assert '{!eeOnly && <span' in win, "시뮬 헤더에 관절 칩이 남는다"
    assert "{!eeOnly && <HelpSection title={t('관절 모드')}" in win, "시뮬 도움말에 관절 표가 남는다"
    # [ ] 는 두 모드 공통이라(web_leader._step 의 그리퍼 절) 관절 표에 있으면 시뮬에서 사라진다
    common = win.split("const COMMON_ROWS", 1)[1].split("function HelpSection", 1)[0]
    assert "'그리퍼 열기·닫기'" in common, "[ ] 가 관절 표에 갇혀 시뮬 도움말에서 사라진다"
