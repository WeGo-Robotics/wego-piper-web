"""접촉 정지의 판정 — 토크의 크기가 아니라 변화를 본다 (feature/llm-direct-control.md §5-9)."""

import json
from pathlib import Path

import numpy as np
import pytest

from app.services import contact_stop as C


def _feed(watch, joint2, dt=0.05, t0=0.0):
    """2번 관절의 토크를 차례로 먹인다. 처음 닿았다고 한 표본의 번호와 판정."""
    for i, v in enumerate(joint2):
        c = watch.feed(t0 + i * dt, {**dict.fromkeys(C.JOINTS, 0.0), "joint2": v})
        if c:
            return i, c
    return None


def test_gravity_growing_as_the_arm_reaches_out_is_not_a_contact():
    assert _feed(C.ContactWatch(2.5, 8.0), [-1.0 - 0.05 * i for i in range(100)]) is None


def test_pressing_down_is_seen_while_the_torque_is_still_falling():
    """위에서 누르면 중력이 덜린다 — 크기는 5.5 에서 줄어들기만 하는데도 닿은 것이다."""
    i, c = _feed(C.ContactWatch(2.5, 8.0), [-5.5] * 20 + [-4.0, -2.8, -1.0, 1.0])
    assert (i, c.joint, c.kind) == (21, "joint2", "rise") and c.nm == pytest.approx(2.7)


def _walk(w, mm, per_step, n0=0, t=0.0, nm=0.0, steps=8):
    """걸음마다 `mm` 가며 토크가 `per_step` 바뀐다. 걸린 걸음의 번호."""
    at = np.eye(4)
    for n in range(n0, n0 + steps):
        for i in range(20):
            k = min(i / 10, 1.0)
            at = np.eye(4)
            at[0, 3] = (n + k) * mm / 1000.0
            w.at = at
            c = w.feed(t := t + 0.05, dict.fromkeys(C.JOINTS, 0.0) | {"joint2": nm + k * per_step})
            if c:
                return n + 1, c.kind, t, nm
        nm += per_step
        w.at = None
        w.mark(t, at)
    return None, None, t, nm


def test_pressing_something_soft_little_by_little_is_seen():
    """걸음마다 1.5N·m 씩이면 "조금 전" 과는 안 다르다 — 안 닿은 채 서 있던 자리와 견줘야 보인다. 멀리 가며 바뀐 것은 봐준다."""
    w = C.ContactWatch(2.5, 8.0)
    _, _, t, nm = _walk(w, 10, 0.05, steps=3)
    assert _walk(w, 10, 1.5, 3, t, nm)[:2] == (5, "rise")
    w = C.ContactWatch(2.5, 20.0)
    assert _walk(w, 60, 0.6, steps=8)[0] is None


def test_letting_go_after_standing_pressed_is_not_a_contact():
    w = C.ContactWatch(2.5, 8.0)
    _, _, t, _ = _walk(w, 10, 0.05, steps=3)
    _, _, t, nm = _walk(w, 10, 2.4, 3, t, 0.15, steps=1)       # 누른 채 섰다 — 아직 임계 아래
    assert _walk(w, 10, -2.4, 4, t, nm, steps=1)[0] is None
    assert len(w._stops) == 3 + 1, "누른 채 서 있던 자리는 기준이 아니다"


def _at(z):
    T = np.eye(4)
    T[2, 3] = z / 1000.0
    return T


def _real():
    from app.services.goal_leader import REAL
    return C.ContactWatch(REAL.contact_rise_nm, REAL.contact_hard_nm, REAL.contact_samples)


def _data(name):
    return json.loads((Path(__file__).parent / "data" / name).read_text())


def _real_press(w, name="soft_press_real.json", slower=1):
    """실물이 무른 것을 누른 기록을 먹인다. 닿았다고 한 높이(mm)와 그때의 2번 관절. `slower` 배 느리게 눌렀다고 친다."""
    d = _data(name)
    starts, z = [t * slower for t in d["starts"]], d["samples"][0][1]
    ts, zs = np.array([s[0] for s in d["samples"]]), np.array([s[1] for s in d["samples"]])
    vs = np.array([s[2] for s in d["samples"]])
    samples = d["samples"] if slower == 1 else [
        (t, float(np.interp(t, ts * slower, zs)), [float(np.interp(t, ts * slower, x)) for x in vs.T])
        for t in np.arange(ts[0], ts[-1] * slower, 1 / C.FEED_HZ)]
    for t, z, v in samples:
        while starts and starts[0] <= t:
            starts.pop(0)
            w.mark(t, _at(z))
        w.at = _at(z)
        if w.feed(t, dict(zip(C.JOINTS, v))):
            return z, v[1]
    return None, z


@pytest.mark.parametrize("name, top", [("soft_press_real.json", 120), ("soft_press_real_2.json", 108), ("soft_press_real_3.json", 112)])
@pytest.mark.parametrize("slower", [1, 4])
def test_the_real_soft_presses_that_did_not_stop(name, top, slower):
    """2026-12-30: 실물이 무른 것을 25mm 눌러도 안 선 세 번. `top` 은 힘이 걸리기 시작한 높이다. 테이블 가까이에서는 네 배
    느리게 내려간다(`Limits.slow_mm`) — "갑자기" 바뀌는 것이 없어 안 닿은 자리와 견주는 것만으로 알아야 한다."""
    z, nm = _real_press(_real(), name, slower)
    assert z is not None and top - 13 <= z <= top and nm < 1.8


def test_pressing_deeper_from_a_pressed_place_is_not_forgiven():
    """떼려는 팔을 봐주는 몫(`MORE_NM`)이 더 누르는 팔에 붙으면, 조금씩 누를수록 임계가 올라간다."""
    w = C.ContactWatch(1.2, 8.0)
    _, _, t, nm = _walk(w, 10, 0.0, steps=3)
    _, _, t, nm = _walk(w, 10, 1.1, 3, t, nm, steps=1)
    n, kind, *_ = _walk(w, 10, 0.5, 4, t, nm)
    assert (n, kind) == (5, "rise")


def _lift_off(w, d, t):
    """새 세션이 누른 채 선 자리에서 떼며 올라온다."""
    v0 = d["release"][0]
    for i in range(12):
        w.feed(t + i * 0.05, dict(zip(C.JOINTS, v0[2])))
    t += 0.6
    w.mark(t, _at(v0[1]))
    for dt, z, v in d["release"]:
        w.at = _at(z)
        if c := w.feed(t + dt, dict(zip(C.JOINTS, v))):
            return c
    return None


def test_a_new_session_that_lifts_off_is_not_a_contact(monkeypatch):
    """2026-12-30 실물: 세 번 닿아 세션이 닫히고, 이어 연 세션이 떼며 올라오다 "닿았다" 며 섰다."""
    d, was = _data("release_real.json"), _real()
    z, _ = _real_press(was, "release_real.json")
    assert z is not None and 94 < z < 108, "누른 것은 그때처럼 안다"
    assert _lift_off(_real(), d, 100.0), "빈손이면 그때처럼 잘못 본다"

    C.leave("can1", was, 0.4)
    w = _real()
    C.pick_up("can1", w, 0.5)
    assert _lift_off(w, d, 100.0) is None
    assert "can1" not in C._left, "한 번만 물려준다"


@pytest.mark.parametrize("later, grip", [(C.KEEP_S + 1, 0.4), (1.0, 20.0), (1.0, None)])
def test_old_places_are_not_picked_up(monkeypatch, later, grip):
    """오래됐거나 든 것이 바뀌었으면 전의 토크와 못 견준다."""
    was, now = _real(), 1000.0
    was._stops.append((np.zeros(6), _at(0.0)))
    monkeypatch.setattr(C.time, "monotonic", lambda: now)
    C.leave("can9", was, 0.4)
    now += later
    w = _real()
    C.pick_up("can9", w, grip)
    assert not w._stops


def test_pressing_again_after_reopening_still_stops():
    """물려받은 기준이 진짜 접촉을 가리면 안 된다 — 떼지 않고 더 누르는 경우다."""
    d, was = _data("release_real.json"), _real()
    _real_press(was, "release_real.json")
    C.leave("can1", was, 0.4)
    w = _real()
    C.pick_up("can1", w, 0.4)
    v0 = np.array(d["release"][0][2])
    for i in range(12):
        w.feed(100 + i * 0.05, dict(zip(C.JOINTS, v0)))
    w.mark(100.6, _at(101))
    push = np.array([0, 1.0, 0.8, 0, 0.6, 0])       # 6mm 마다 이만큼 — 앞의 누르기에서 잰 기울기쯤
    for i in range(1, 20):
        w.at = _at(101 - 2 * i)
        if w.feed(100.6 + i * 0.05, dict(zip(C.JOINTS, v0 + push * i / 3))):
            break
    assert 2 * i <= 8


def test_pressing_down_adds_up_over_the_joints_that_share_it():
    v = np.array([0, 1.0, 0.8, 0, 0.6, 0])
    assert C.size(v) == pytest.approx(2.4 * 0.65)
    assert C.size(np.array([1.6, 0, 0, 0, 0, 0])) == 1.6, "옆에서 닿은 것은 한 관절로 본다"


def test_the_real_arm_moving_in_the_air_is_not_a_contact():
    w, last = _real(), None
    for t, p, v in _data("fold_real.json")["samples"]:
        at = _at(0.0)
        at[:3, 3] = np.array(p) / 1000.0
        if last is None or np.linalg.norm(at[:3, 3] - last[:3, 3]) > 0.03:
            w.mark(t, at)
            last = at
        w.at = at
        assert w.feed(t, dict(zip(C.JOINTS, v))) is None, (t, w.rise)


def test_the_sim_arm_reports_like_the_real_one(monkeypatch):
    from app.services import sim_robot_client as sim

    monkeypatch.setattr(sim, "call", lambda *a, **k: {"t": 1.0, "joints": {j: {"signed_nm": 3.0} for j in C.JOINTS}})
    got = C.read_torque("sim_x")[1]
    assert got["joint2"] == pytest.approx(1.0) and got["joint5"] == 3.0


def test_places_that_creep_up_are_not_all_free():
    """걸음마다 0.7N·m 씩 — 바로 앞자리하고만 견주면 다 받아들인다."""
    w = C.ContactWatch(2.5, 8.0)
    _, _, t, nm = _walk(w, 10, 0.02, steps=3)
    n, kind, *_ = _walk(w, 10, 0.7, 3, t, nm)
    assert kind == "rise" and n <= 11, "4번째 걸음부터 누른다"


def test_leaving_a_place_it_already_pressed_is_not_a_contact():
    """누른 채 섰다가 떼는 첫 틱에 토크가 조금 더 오른다 — 이걸로 서면 팔이 도로 눌러 앉는다."""
    w = C.ContactWatch(2.5, 8.0)
    _, _, t, nm = _walk(w, 10, 0.02, steps=3)
    _, _, t, nm = _walk(w, 10, 2.4, 3, t, nm, steps=1)
    for i, d in enumerate([0.1, 0.3, 0.4, 0.4, 0.2, 0.0, -0.5, -1.0, -2.0, -2.4]):
        w.at = np.eye(4)
        w.at[0, 3] = 0.04 - 0.001 * i
        assert w.feed(t := t + 0.05, dict.fromkeys(C.JOINTS, 0.0) | {"joint2": nm + d}) is None


def test_the_size_alone_still_stops_it():
    assert _feed(C.ContactWatch(2.5, 8.0), [-6.0, -7.0, -8.1])[1].kind == "hard"


def test_a_gap_starts_over():
    w = C.ContactWatch(2.5, 8.0)
    assert _feed(w, [0.0] * 20) is None
    assert _feed(w, [4.0] * 20, t0=3.0) is None, "끊긴 사이에 바뀐 것은 언제 바뀌었는지 모른다"


def test_an_old_daemon_without_signs_reads_as_nothing(monkeypatch):
    monkeypatch.setattr("app.services.robot_manager.load_status", lambda i: {"joints": {j: {"now_nm": 1.0} for j in C.JOINTS}})
    assert C.read_torque("can0") is None
    monkeypatch.setattr("app.services.robot_manager.load_status",
                        lambda i: {"t": 5.0, "joints": {j: {"signed_nm": -1.0} for j in C.JOINTS}})
    assert C.read_torque("can0") == (5.0, dict.fromkeys(C.JOINTS, -1.0))


def test_robotd_reports_the_sign_and_the_time():
    from piper_robot.load import LoadWatch

    w = LoadWatch()
    w.feed(7.0, {"joint2": -3.25})
    s = w.snapshot()
    assert s["t"] == 7.0 and s["joints"]["joint2"]["signed_nm"] == -3.25 and s["joints"]["joint2"]["now_nm"] == 3.25


def test_the_sim_arm_carries_its_own_weight():
    """시뮬도 실물처럼 뻗을수록 2번 관절이 무거워야 한다 — 시뮬이 몰래 떠받친 채면 접촉 정지를 시험할 수 없다."""
    pytest.importorskip("mujoco")
    import mujoco
    from piper_sim.world import World

    w, got = World(), []
    for q2, q3 in ((0.3, -0.6), (1.6, -1.6)):
        w.data.qpos[w.jm.qadr["joint2"]], w.data.qpos[w.jm.qadr["joint3"]] = q2, q3
        w.data.qvel[:] = 0
        w.jm.hold(w.data)
        for _ in range(500):
            mujoco.mj_step(w.model, w.data)
            w._feel()
        got.append(abs(w.effort()["joint2"]))
    assert max(got) > 2.0 and abs(got[0] - got[1]) > 0.5
