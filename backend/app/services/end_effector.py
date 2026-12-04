"""팔 끝에 무엇이 달렸나 — 게이트웨이 쪽 (feature/pika.md §6).

설정의 주인은 그 팔을 쥔 데몬이다(robotd · simd). 여기는 어느 데몬에게 물을지 고르고, 그 답으로 세 가지를 한다:
기구학 모델(집게 중심), 그리퍼 눈금, 그리고 **지금 쓸 수 있는가**(시작 전 거절·경보).
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)

#: 경보 루프(2초)가 매번 팔마다 RPC 를 부르지 않게 — 바꾸면 바로 버린다
CACHE_S = 30.0
#: PIPER 그리퍼 기본 행정(µm). robotd 가 답을 못 하면 이 값이다
DEFAULT_GRIP_UM = 68000

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict | None]] = {}


def _call(method: str, iface: str, *args):
    if iface.startswith("sim_"):
        from app.services import sim_robot_client as sim

        return sim.call(method, iface, *args)
    from app.services import robot_manager as rm

    return rm._call(method, iface, *args)


def get(iface: str) -> dict | None:
    """`{supported, config, status}`. 데몬이 답하지 않으면 None (옛 데몬도 여기로 온다)."""
    out = _call("get_end_effector", iface)
    if not isinstance(out, dict):
        return None
    with _lock:
        _cache[iface] = (time.monotonic(), out.get("config"))
    return out


def set_(iface: str, cfg: dict | None) -> dict | None:
    with _lock:
        _cache.pop(iface, None)
    out = _call("set_end_effector", iface, cfg)
    return out if isinstance(out, dict) else None


def config(iface: str) -> dict | None:
    """저장된 설정(캐시). PIPER 그리퍼면 None."""
    with _lock:
        hit = _cache.get(iface)
    if hit is not None and time.monotonic() - hit[0] < CACHE_S:
        return hit[1]
    out = get(iface)
    if out is None:
        with _lock:                             # 죽은 데몬에 매 틱 묻지 않는다
            _cache[iface] = (time.monotonic(), hit[1] if hit else None)
            return _cache[iface][1]
    return out.get("config")


def model_for(iface: str):
    """그 팔의 기구학 모델 — 외부 그리퍼가 달렸으면 말단이 집게 중심이고 바닥 검사가 그 끝까지 본다.

    ⚠ 캐시를 안 쓴다: 이 모델로 팔을 움직인다. 방금 바꾼 설정을 모르면 190mm 틀린 곳을 바닥과 견준다."""
    from piper_robot.armmodel import ArmModel
    from piper_robot.end_effector import tool_of

    out = get(iface)
    return ArmModel.load("piper").with_tool(tool_of((out or {}).get("config")))


def grip_max_um(iface: str) -> int:
    """정규화 100 이 뜻하는 벌림(µm)."""
    out = get(iface)
    if out and out.get("config"):
        return int(round(float(out["config"]["stroke_mm"]) * 1000.0))
    from app.services import robot_manager as rm

    stroke = rm._call("get_gripper_stroke", iface) or {}
    return int(stroke.get("raw_max_um") or DEFAULT_GRIP_UM) if stroke.get("supported") else DEFAULT_GRIP_UM


# ── 지금 쓸 수 있는가 ────────────────────────────────────────────────────────

def _why(grip: str, rec: dict | None, stale: bool) -> str | None:
    """그리퍼 상태 한 장 → 못 쓰는 이유. **모터가 아직 꺼져 있는 것은 이유가 아니다** — 첫 지령이 켠다."""
    if rec is None or stale:
        return f"외부 그리퍼 {grip} 의 상태가 오지 않습니다 — 장치 확장이 떠 있고 USB 가 꽂혀 있나요?"
    if not rec["powered"]:
        if rec["voltage"] is None:
            return f"외부 그리퍼 {grip} 에 모터 전원이 안 들어와 있습니다 — 값은 나와도 집게는 안 움직입니다"
        return (f"외부 그리퍼 {grip} 에 모터 전원이 안 들어와 있습니다 (전압 {rec['voltage']:.1f}V) "
                "— 값은 나와도 집게는 안 움직입니다")
    if rec["halted"]:
        return _locked(grip)
    if rec["error"]:
        return f"외부 그리퍼 {grip} 가 이상을 알립니다 (코드 0x{rec['code']:X}) — 장치 확장 화면을 확인하세요"
    return None


def _locked(grip: str) -> str:
    return f"외부 그리퍼 {grip} 가 E-stop 으로 잠겨 있습니다 — 토크를 켜거나 파킹하면 풀립니다"


def problem(iface: str) -> str | None:
    """녹화·추론을 **시작하면 안 되는 이유.** PIPER 그리퍼를 쓰는 팔은 늘 None."""
    out = get(iface)
    if not out or not out.get("config"):
        return None
    st = out.get("status")
    grip = out["config"]["grip"]
    if st is None:
        return None                             # 아직 연결 전이다 — 연결은 다른 검사가 본다
    if why := _why(grip, st.get("state"), bool(st.get("stale"))):
        return why
    return _locked(grip) if st.get("estopped") else None


def alert_texts() -> list[tuple[str, str]]:
    """연결된 팔 가운데 외부 그리퍼에 문제가 있는 것 — `(iface, 문장)`. 상태는 shm 에서 바로 읽는다."""
    from piper_shm.grip import GripSegmentError, GripStateReader

    from app.services.robot_manager import robot_manager

    out = []
    for iface, arm in list(robot_manager.arms.items()):
        if not arm.connected or arm.role == "leader":
            continue
        cfg = config(iface)
        if not cfg:
            continue
        rec, age = None, float("inf")
        try:
            r = GripStateReader(cfg["grip"])
            try:
                rec, age = r.read(), r.age_s()
            finally:
                r.close()
        except (GripSegmentError, OSError, ValueError):
            pass
        if why := _why(cfg["grip"], rec, age > 2.0):
            out.append((iface, why))
    return out


# ── 고를 수 있는 그리퍼 ──────────────────────────────────────────────────────

def grips() -> list[dict]:
    """지금 상태가 오는 그리퍼 + 확장이 낸다고 선언한 그리퍼. 화면의 고르기 재료."""
    from piper_shm.grip import GripSegmentError, GripStateReader, list_grips

    rows: dict[str, dict] = {}
    for m in _manifests():
        info = m.get("grips") or {}
        for gid in (m.get("provides") or {}).get("grip") or []:
            rows[gid] = {"id": gid, "extension": m.get("title") or m.get("name"), "defaults": info.get(gid)}
    for gid in list_grips():
        rows.setdefault(gid, {"id": gid, "extension": None, "defaults": None})
    used = _used()
    for gid in used:                            # 달려 있는데 지금 조용한 것 — 안 보이면 다른 팔에 또 단다
        rows.setdefault(gid, {"id": gid, "extension": None, "defaults": None})
    for gid, row in rows.items():
        row.update(used_by=used.get(gid), age_s=None, state=None)
        try:
            r = GripStateReader(gid)
            try:
                row["state"], age = r.read(), r.age_s()
                row["age_s"] = None if age == float("inf") else round(age, 3)
            finally:
                r.close()
        except (GripSegmentError, OSError, ValueError):
            pass
    return sorted(rows.values(), key=lambda r: (r["state"] is None, r["id"]))


def _used() -> dict[str, str]:
    """그리퍼 → 그것을 단 팔. 설정 파일이 데몬마다 따로라(robotd · simd) 모든 팔을 보는 것은 여기뿐이다."""
    from app.services.robot_manager import robot_manager

    return {c["grip"]: iface for iface in list(robot_manager.arms) if (c := config(iface))}


def owner(grip: str) -> str | None:
    return _used().get(grip)


def _manifests() -> list[dict]:
    from app.services import units

    try:
        if not units.unitd_available():
            return []
        from piper_bus import contract as C

        got = units._bus().rpc_call(C.UNITD, "ext_list", [], timeout=3)
    except Exception:
        return []
    return [e.get("manifest") or {} for e in (got or {}).get("extensions", [])]
