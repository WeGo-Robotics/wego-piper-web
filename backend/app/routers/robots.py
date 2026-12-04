import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException
from typing import Literal

from pydantic import BaseModel

from app.services import robot_manager as robot_manager_mod
from app.services.robot_manager import robot_manager, CONFIGS, _save_custom_parking, _load_custom_parking

router = APIRouter(prefix="/api/robots", tags=["robots"])
logger = logging.getLogger(__name__)

# ── LeRobot 로봇 타입 목록 (기존 로직) ──

_LEROBOT_SEARCH_PATHS = [
    Path.home() / "lerobot_last" / "src" / "lerobot" / "robots",
    Path.home() / "lerobot" / "src" / "lerobot" / "robots",
]

FALLBACK_TYPES = [
    "so_follower", "bi_so_follower", "koch_follower", "lekiwi",
    "openarm_follower", "bi_openarm_follower", "omx_follower",
    "hope_jr", "reachy2", "unitree_g1", "earthrover_mini_plus",
]


def _discover_types() -> list[dict]:
    """
    로봇 타입 발견 순서:
    1) LeRobot 내장 로봇 (패키지 디렉토리 스캔)
    2) 외부 플러그인 (lerobot_robot_* 패키지 — importlib.metadata)
    3) fallback 하드코딩 목록
    """
    built_in = _scan_builtin_robots()
    plugins = _scan_plugin_robots()
    combined = built_in + [p for p in plugins if p["type"] not in {b["type"] for b in built_in}]
    return combined if combined else [{"type": t} for t in FALLBACK_TYPES]


def _scan_builtin_robots() -> list[dict]:
    """LeRobot 내장 로봇 (패키지 디렉토리 스캔)."""
    try:
        import lerobot.robots as pkg
        d = Path(pkg.__file__).parent
        if d.exists():
            found = [{"type": e.name, "source": "builtin"} for e in sorted(d.iterdir())
                     if e.is_dir() and not e.name.startswith("_") and any(e.glob("config*.py"))]
            if found:
                return found
    except Exception:
        pass
    for p in _LEROBOT_SEARCH_PATHS:
        if p.exists():
            found = [{"type": e.name, "source": "builtin"} for e in sorted(p.iterdir())
                     if e.is_dir() and not e.name.startswith("_") and any(e.glob("config*.py"))]
            if found:
                return found
    return []


def _scan_plugin_robots() -> list[dict]:
    """
    외부 플러그인 로봇 발견.
    lerobot_robot_* / lerobot_teleoperator_* 패키지를 importlib.metadata로 스캔.
    설치된 패키지뿐 아니라 알려진 로컬 경로도 탐색.
    """
    import importlib.metadata

    plugins: list[dict] = []
    seen: set[str] = set()

    # 1) importlib.metadata로 설치된 플러그인 스캔
    prefixes = ("lerobot_robot_", "lerobot_teleoperator_")
    for dist in importlib.metadata.distributions():
        dist_name = dist.metadata.get("Name", "")
        if not dist_name.startswith(prefixes):
            continue
        # 패키지 이름에서 타입 추출: lerobot_robot_piper → piper
        for prefix in prefixes:
            if dist_name.startswith(prefix):
                role = "robot" if "robot" in prefix else "teleoperator"
                robot_name = dist_name[len(prefix):]
                _add_plugin_types(dist_name, robot_name, role, plugins, seen)
                break

    # 2) 알려진 로컬 소스 경로 스캔 (미설치 플러그인)
    plugin_search_paths = [
        Path.home() / "lerobot_robot_piper",
    ]
    for plugin_path in plugin_search_paths:
        if not plugin_path.exists():
            continue
        pkg_name = plugin_path.name  # lerobot_robot_piper
        for prefix in prefixes:
            if pkg_name.startswith(prefix):
                robot_name = pkg_name[len(prefix):]
                _add_plugin_from_source(plugin_path, pkg_name, robot_name, plugins, seen)
                break

    return plugins


def _add_plugin_types(
    dist_name: str, robot_name: str, role: str,
    plugins: list[dict], seen: set[str],
) -> None:
    """설치된 플러그인에서 register_subclass 데코레이터로 등록된 타입을 추출."""
    try:
        import importlib
        mod = importlib.import_module(dist_name)
        # config 파일들을 import해서 등록된 이름 수집
        pkg_dir = Path(mod.__file__).parent if mod.__file__ else None
        if pkg_dir:
            for f in pkg_dir.glob("config*.py"):
                try:
                    importlib.import_module(f"{dist_name}.{f.stem}")
                except Exception:
                    pass
        # register_subclass로 등록된 이름을 찾기
        _extract_registered_types(dist_name, robot_name, role, plugins, seen)
    except Exception:
        # import 실패 시 이름 기반 추측
        for suffix in ("_follower", "_leader"):
            t = f"{robot_name}{suffix}"
            if t not in seen:
                plugins.append({"type": t, "source": f"plugin:{dist_name}"})
                seen.add(t)


def _add_plugin_from_source(
    plugin_path: Path, pkg_name: str, robot_name: str,
    plugins: list[dict], seen: set[str],
) -> None:
    """미설치 로컬 소스에서 config 파일을 파싱하여 타입 추출."""
    inner = plugin_path / pkg_name
    if not inner.exists():
        inner = plugin_path / "src" / pkg_name
    if not inner.exists():
        return

    import re
    for config_file in inner.glob("config*.py"):
        try:
            text = config_file.read_text()
            # @RobotConfig.register_subclass("piper_follower") 패턴 매칭
            for match in re.finditer(r'register_subclass\(["\']([^"\']+)["\']\)', text):
                type_name = match.group(1)
                if type_name not in seen:
                    plugins.append({"type": type_name, "source": f"plugin:{pkg_name}(local)"})
                    seen.add(type_name)
        except Exception:
            pass

    # config 파일에서 못 찾으면 이름 기반 추측
    for suffix in ("_follower", "_leader"):
        t = f"{robot_name}{suffix}"
        if t not in seen:
            plugins.append({"type": t, "source": f"plugin:{pkg_name}(local)"})
            seen.add(t)


def _extract_registered_types(
    dist_name: str, robot_name: str, role: str,
    plugins: list[dict], seen: set[str],
) -> None:
    """ChoiceRegistry에서 등록된 서브클래스 이름을 추출."""
    try:
        from lerobot.robots.config import RobotConfig
        for name in RobotConfig.get_known_choices():
            if robot_name in name and name not in seen:
                plugins.append({"type": name, "source": f"plugin:{dist_name}"})
                seen.add(name)
    except Exception:
        pass


# ── 로봇 타입 ──

@router.get("/types")
async def list_types():
    return _discover_types()


@router.get("/configurations")
async def list_configurations():
    """사용 가능한 팔 구성 목록."""
    return [{"name": k, "slots": v} for k, v in CONFIGS.items()]


# ── 로봇 타입 선택 ──

class SelectTypeRequest(BaseModel):
    robot_type: str


@router.post("/select")
async def select_type(body: SelectTypeRequest):
    """로봇 타입 선택. **세션에 남긴다.**

    예전에는 메모리에만 두어 서버가 리로드될 때마다 날아갔고, 그때마다
    추론 시작이 "로봇이 선택되지 않았습니다"로 막혔다 — 팔은 등록돼 있는데
    타입만 비어 있어서 원인을 찾기 어려웠다.
    """
    robot_manager.selected_type = body.robot_type
    robot_manager.save_session()
    return {"status": "ok", "selected_type": body.robot_type}


@router.get("/current")
async def get_current():
    # get_current는 연결된 팔마다 RX 감지로 잠깐 블로킹하므로 executor에서 실행
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, robot_manager.get_current)


# ── CAN 스캔 ──

@router.get("/can")
async def scan_can():
    return robot_manager.scan()


@router.get("/joints/raw/{iface}")
async def read_joints_raw(iface: str):
    """관절 raw 값 (밀리도). 영점 창이 이걸 본다.

    ⚠ **정규화가 아니라 raw 다.** 정규화 값은 `JOINT_CALIBRATION` 을 거친 것이라
      하드웨어 영점을 옮기면 같이 흔들린다 — 무엇을 굽는지 보려면 팔이 직접
      말하는 숫자여야 한다.
    """
    arm = robot_manager.arms.get(iface)
    if not arm or not arm.connected:
        raise HTTPException(404, f"{iface} 가 연결되어 있지 않습니다")
    if getattr(arm, "transport", "can") == "sim":
        # 시뮬 팔은 robotd 가 모른다 — 팔 객체(shm)로 읽어 같은 모양(밀리도 dict)으로.
        # (실측: robotd 로 직행해 503 이 났다 — ArmInfo 표면을 우회한 유일한 읽기 경로)
        from piper_robot.joints import denormalize_all

        norm = arm.read_joints_normalized()
        if not norm:
            raise HTTPException(503, "관절값을 읽지 못했습니다")
        return denormalize_all(norm)
    raw = robot_manager_mod._call("read_raw_all", iface)
    if not raw:
        raise HTTPException(503, "관절값을 읽지 못했습니다")
    return raw


# ── 하드웨어 영점 (모터 플래시) ──
#
# ⚠ **소프트웨어 캘리브레이션과 다른 물건이다.**
#   `/parking/save` 는 우리 파일에 자세를 적는다. 여기는 **모터 드라이버 플래시**에
#   지금 위치를 0 으로 굽는다 — 전원을 꺼도 남고 되돌리는 명령이 없다.


class ArmResetRequest(BaseModel):
    iface: str


@router.post("/reset")
async def reset_arm(body: ArmResetRequest):
    """0x150(0x02) 리셋 + 에러 클리어 — **슬립 재동기화**를 사람 손으로.

    과부하 슬립(piper_sdk #120)은 보고 위치를 실제에서 밀어 놓고도 fault 를
    안 낸다. 리셋만이 출력축 절대값을 다시 읽어 재동기화하고, 그 간극이 곧
    쌓여 있던 슬립이다 — 응답 `warnings` 에 실어 준다. 간극이 없으면 보고
    위치가 실제와 일치하고 있었다는 뜻이다.

    ⚠ 팔이 움직이는 중이면 거절한다 — 리셋은 급정지 해제(恢复)를 겸해서
    동작 중 상태를 흔들 수 있다.
    """
    from app.services.exclusivity import LABELS, Activity, running

    movers = [a for a in (Activity.INFERENCE, Activity.RECORDING, Activity.TELEOP)
              if a in running()]
    if movers:
        names = " · ".join(LABELS[a] for a in movers)
        raise HTTPException(409, f"{names} 실행 중입니다 — 멈춘 뒤에 리셋하세요.")
    arm = robot_manager.arms.get(body.iface)
    if not arm or not arm.connected:
        raise HTTPException(404, f"{body.iface} 가 연결되어 있지 않습니다")
    report = robot_manager.clear_arm_errors([body.iface])
    if not report:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"report": report,
            "warnings": robot_manager_mod.slip_warnings(report),
            "slip_raw": report[0].get("slip_raw")}


class ZeroRequest(BaseModel):
    iface: str
    #: joint1~6 또는 gripper
    joint: str


class DiagOffsetsBody(BaseModel):
    iface: str
    #: 관절 → 도. 0 은 저장하면서 지워진다.
    offsets: dict[str, float] = {}


class DiagStartRequest(BaseModel):
    iface: str
    #: 비우면 여섯 관절 전부(전체 측정). 하나만 주면 개별 측정.
    joints: list[str] = []
    #: 흔드는 폭. ⚠ 작게 흔들면 부하가 안 걸려 멀쩡한 관절과 구분이 안 된다.
    intensity: Literal["gentle", "normal", "strong"] = "normal"


@router.post("/diag/start")
async def diag_start(body: DiagStartRequest):
    """관절 검사 시작 — **팔이 실제로 움직인다** (feature/joint-diagnostics.md).

    ⚠ 추론·녹화·텔레옵 중이면 거절한다. 검사는 팔을 흔드는 일이라 돌고 있는
      작업을 망가뜨리고, 그 작업이 만드는 부하가 측정에도 섞인다.
    """
    from app.services.exclusivity import LABELS, Activity, running
    from piper_robot.kinematics import ARM_JOINTS

    movers = [a for a in (Activity.INFERENCE, Activity.RECORDING, Activity.TELEOP)
              if a in running()]
    if movers:
        names = " · ".join(LABELS[a] for a in movers)
        raise HTTPException(409, f"{names} 실행 중입니다 — 검사는 팔을 움직입니다. "
                                 f"먼저 멈추세요.")
    joints = body.joints or list(ARM_JOINTS)
    bad = [j for j in joints if j not in ARM_JOINTS]
    if bad:
        raise HTTPException(400, f"모르는 관절입니다: {bad}")
    from app.services import diag_offsets

    # ⚠ 오프셋은 **여기가** 갖고 실어 보낸다 — robotd 가 자기 파일을 읽게 두면
    #   파킹 때처럼 저장 위치가 갈라진다 (`services/diag_offsets.py`).
    out = robot_manager_mod._call("diag_start", body.iface, joints,
                                  body.intensity, diag_offsets.load(body.iface),
                                  default=None)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if not out.get("ok"):
        raise HTTPException(409, out.get("error", "검사를 시작하지 못했습니다"))
    return out


@router.get("/diag/offsets/{iface}")
async def diag_offsets_get(iface: str):
    """이 팔의 검사 중심 오프셋. 팔에 붙은 기구물은 사람만 안다."""
    from app.services import diag_offsets

    return {"iface": iface, "offsets": diag_offsets.load(iface),
            "limit_deg": diag_offsets.LIMIT_DEG}


@router.post("/diag/offsets")
async def diag_offsets_set(body: DiagOffsetsBody):
    from app.services import diag_offsets

    return {"iface": body.iface, "offsets": diag_offsets.save(body.iface, body.offsets)}


@router.get("/diag/status")
async def diag_status():
    return robot_manager_mod._call("diag_status", default={"running": False}) or {}


@router.post("/diag/stop")
async def diag_stop():
    """⚠ 멈춰도 **토크는 안 끊는다** — 끊으면 팔이 떨어진다."""
    return robot_manager_mod._call("diag_stop", default={"ok": False}) or {}


@router.get("/diag/result")
async def diag_result():
    out = robot_manager_mod._call("diag_result", default=None, timeout=30)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return out


class DiagSaveRequest(BaseModel):
    name: str
    #: 팔을 가리키는 사람의 메모. ⚠ 팔은 시리얼을 안 주므로 **여기가 유일한
    #: 식별 수단**이다 — 어댑터 시리얼은 케이블을 가리킬 뿐이다.
    note: str = ""


@router.post("/diag/save")
async def diag_save(body: DiagSaveRequest):
    """방금 검사 결과를 이름 붙여 저장한다."""
    from app.services import diag_store

    out = robot_manager_mod._call("diag_result", default=None, timeout=30)
    if not out or not out.get("rows"):
        raise HTTPException(409, "저장할 결과가 없습니다 — 검사를 먼저 하세요")
    try:
        return diag_store.save(body.name.strip(), {**out, "note": body.note})
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/diag/saved")
async def diag_saved():
    from app.services import diag_store

    return {"saved": diag_store.list_saved()}


@router.get("/diag/saved/{name}")
async def diag_saved_one(name: str):
    from app.services import diag_store

    rec = diag_store.get(name)
    if rec is None:
        raise HTTPException(404, f"'{name}' 결과가 없습니다")
    return rec


@router.delete("/diag/saved/{name}")
async def diag_saved_delete(name: str):
    from app.services import diag_store

    if not diag_store.delete(name):
        raise HTTPException(404, f"'{name}' 결과가 없습니다")
    return {"status": "deleted"}


@router.get("/diag/compare")
async def diag_compare(a: str, b: str):
    """두 회차를 견준다 (`b − a`).

    ⚠ 모션이 다르면 비교가 거짓이다 — 그때는 숫자를 내되 **다르다는 사실을
      함께** 낸다. 감추지도, 막지도 않는다.
    """
    from app.services import diag_store

    ra, rb = diag_store.get(a), diag_store.get(b)
    missing = [n for n, r in ((a, ra), (b, rb)) if r is None]
    if missing:
        raise HTTPException(404, f"결과가 없습니다: {missing}")
    return {"a": diag_store.meta(ra), "b": diag_store.meta(rb),
            **diag_store.compare(ra, rb)}


@router.get("/versions")
async def robot_versions():
    """팔별 펌웨어 + 관절별 하드웨어 정보 (화면의 버전 탭).

    ⚠ **관절별 펌웨어 버전은 없다** — 프로토콜에 그런 필드가 없고 팔은 문자열
      하나만 신고한다. 관절마다는 읽히는 것(전압·온도·상태·설정 한계)을 낸다.
    """
    rows = robot_manager_mod._call("versions", default=None, timeout=15)
    if rows is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"arms": rows}


class BusResetRequest(BaseModel):
    iface: str


@router.post("/bus/reset")
async def bus_reset(body: BusResetRequest):
    """CAN 버스를 내렸다 올린다 — 컨트롤러와 오류 카운터가 초기화된다.

    ⚠ **연결이 끊긴다.** 팔을 다시 연결해야 한다. 그리고 팔을 움직이는 것이
      돌고 있으면 그 작업이 통째로 끊기므로 거절한다.
    """
    from app.services.exclusivity import LABELS, Activity, running

    movers = [a for a in (Activity.INFERENCE, Activity.RECORDING, Activity.TELEOP)
              if a in running()]
    if movers:
        names = " · ".join(LABELS[a] for a in movers)
        raise HTTPException(409, f"{names} 실행 중입니다 — 버스를 초기화하면 "
                                 f"연결이 끊겨 그 작업이 죽습니다. 먼저 멈추세요.")
    out = robot_manager_mod._call("bus_reset", body.iface, default=None, timeout=15)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if not out.get("ok"):
        raise HTTPException(409, out.get("error", "버스 초기화에 실패했습니다"))
    return out


#: 화면이 고를 수 있는 로깅 창 (분). 데몬은 늘 가장 긴 것을 모은다.
BUS_WINDOWS_MIN = (5, 10, 30)


@router.get("/bus")
async def bus_status(minutes: int = 5):
    """CAN 버스별 상태·누적 오류·트래픽 (화면의 버스 상태 탭).

    ⚠ **호스트에서만 읽힌다.** 게이트웨이는 컨테이너라 `/sys/class/net` 이 안
      보이므로 robotd 에 물어본다.
    """
    if minutes not in BUS_WINDOWS_MIN:
        raise HTTPException(400, f"창은 {BUS_WINDOWS_MIN} 분 중 하나여야 합니다")
    from piper_robot.bus_watch import INTERVAL_S

    rows = robot_manager_mod._call("bus_status", int(minutes * 60 / INTERVAL_S),
                                   default=None)
    if rows is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"buses": rows}


@router.post("/zero")
async def set_hardware_zero(body: ZeroRequest):
    """지금 위치를 그 관절의 하드웨어 영점으로 굽는다. **되돌릴 수 없다.**

    ⚠ 팔이 움직이는 중이면 **엉뚱한 자세가 영점이 된다.** 추론·녹화·조그가
      돌고 있으면 거절한다 — 되돌릴 수 없는 조작이라 나중에 알아차려도 늦다.
    """
    from app.services.exclusivity import LABELS, Activity, running

    # 팔을 움직이는 것들. `require_idle` 을 안 쓰는 이유는 영점이 활동이 아니라
    # 한 번의 조작이라서다 — 표에 항목을 늘리면 배타 규칙까지 따라 붙는다.
    movers = [a for a in (Activity.INFERENCE, Activity.RECORDING, Activity.TELEOP)
              if a in running()]
    if movers:
        names = " · ".join(LABELS[a] for a in movers)
        raise HTTPException(
            409, f"{names} 실행 중입니다 — 팔이 움직이는 동안 영점을 굽으면 "
                 f"엉뚱한 자세가 영점이 됩니다. 먼저 멈추세요.")
    arm = robot_manager.arms.get(body.iface)
    if not arm or not arm.connected:
        raise HTTPException(404, f"{body.iface} 가 연결되어 있지 않습니다")

    # ⚠ 굽기 전에 **0x150 리셋부터** (piper_sdk #120). "원점이 틀어졌다"의 대부분은
    # 영점 손상이 아니라 과부하 슬립으로 보고 프레임이 밀린 것이고, 그때 영점을
    # 구우면 실제 영자세가 아닌 곳이 영점이 된다 — 되돌리는 명령이 없는 조작의
    # 최악 실패다(2026-09-02 실사례: joint2 를 −141° "틀어짐"으로 보고 구웠다).
    # 리셋이 크게 재동기화되면 굽지 않고 멈춘다. 리셋 후에도 진짜 어긋나 있으면
    # 다시 누르면 되고, 그때는 간극이 없어 통과한다.
    reset_report = robot_manager.clear_arm_errors([body.iface])
    slip = robot_manager_mod.slip_warnings(reset_report)
    if slip:
        raise HTTPException(
            409, f"{slip[0]} — 지금 보이던 어긋남은 영점 문제가 아니라 슬립이었을 "
                 "가능성이 큽니다. 리셋으로 재동기화했으니 자세를 다시 확인하고, "
                 "그래도 영점이 틀렸으면 다시 누르세요. (영점 굽기는 진행하지 않았습니다)")

    # ⚠ **토크 상태로 막지 않는다.** 한때 "모터가 활성이면 거절" 이었는데,
    #   굽기가 스스로 준비하게 된 뒤로는 그 가드가 **멀쩡한 시도를 전부 거절한다**
    #   (평상시엔 토크가 켜져 있다). 진짜 원인은 모터 상태가 아니라 검증·재시도가
    #   없던 것이었다 — `Arm.ZERO_ATTEMPTS`.
    out = robot_manager_mod.set_hardware_zero(body.iface, body.joint)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if not out.get("ok"):
        raise HTTPException(409, out.get("error", "영점 설정에 실패했습니다"))
    return out


# ── 안전(바닥 필터) 설정 ──

class SafetyRequest(BaseModel):
    enabled: bool | None = None
    min_z_cm: float | None = None


@router.get("/safety")
async def get_safety():
    """바닥 필터 설정 + **무엇에 걸리는지.**

    ⚠ 필터가 걸리는 범위는 `robot_transport` 가 정한다. `shm` 이면 LeRobot
    녹화·추론이 robotd 를 지나므로 걸리고, `direct` 면 subprocess 가 CAN 을
    **직접 열어** 안 걸린다. 화면이 그 차이를 모르면 안 걸리는 상태에서도
    "전부에 걸립니다" 라고 말한다 — 안전 화면에서 그건 거짓말이다.
    """
    from app.core.config import settings
    return {
        "floor": robot_manager_mod.get_safety(),
        "transport": settings.robot_transport,
    }


@router.post("/safety")
async def set_safety(body: SafetyRequest):
    patch = body.model_dump(exclude_none=True)
    if not patch:
        raise HTTPException(400, "바꿀 값이 없습니다")
    out = robot_manager_mod.set_safety(patch)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"floor": out}


# ── 부하 감시(전류·토크) 임계 ──

class LoadLimitsRequest(BaseModel):
    iface: str
    enabled: bool | None = None
    warn_nm: float | None = None
    dwell_s: float | None = None
    #: 관절별 덮어쓰기. 값이 `None` 이면 "공통값을 쓴다" 는 뜻이라 지워진다.
    per_joint: dict[str, float | None] | None = None


@router.get("/load")
async def get_load(iface: str):
    """이 팔의 부하 임계 + **지금 관절이 실제로 내고 있는 토크·전류.**

    ⚠ 둘을 한 응답에 담는다. 임계값은 아직 잠정이라(`provisional`) 사람이
    숫자를 고르려면 "이 팔이 평소 어디까지 가나" 를 같은 화면에서 봐야 한다 —
    따로 부르게 두면 화면이 둘을 다른 시각의 값으로 나란히 보여준다.

    robotd RPC 라 executor 로 — 플러그인(`robot.read`, plugins/grasp-guard)이 10Hz 로 폴링해도
    이벤트 루프를 안 문다 (`end_pose` 와 같은 이유).
    """
    import asyncio

    limits = await asyncio.to_thread(robot_manager_mod.get_load_limits, iface)
    if limits is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"limits": limits, "status": await asyncio.to_thread(robot_manager_mod.load_status, iface)}


@router.post("/load")
async def set_load(body: LoadLimitsRequest):
    # `exclude_none` 은 **필드**만 걷어낸다 — `per_joint` 안의 `None` 은 그대로
    # 남아 데몬까지 간다. 그게 필요하다: 관절 입력을 비운 것은 "이 관절은
    # 공통값을 쓴다" 는 뜻이라, 덮어쓰기를 지우라는 지시로 전달돼야 한다.
    patch = body.model_dump(exclude_none=True, exclude={"iface"})
    if not patch:
        raise HTTPException(400, "바꿀 값이 없습니다")
    out = robot_manager_mod.set_load_limits(body.iface, patch)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    return {"limits": out}


# ── 그리퍼 힘 (2026-10-07) ──


class GripperEffortRequest(BaseModel):
    iface: str
    effort_nm: float


@router.get("/gripper-effort")
async def get_gripper_effort(iface: str):
    """이 팔의 그리퍼 힘(N·m)과 범위. 저장은 robotd 가 한다(`gripper_store`)."""
    import asyncio

    out = await asyncio.to_thread(robot_manager_mod._call, "get_gripper_effort", iface)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if out.get("supported") is False:
        # 화면은 이걸 보고 슬라이더를 **아예 안 그린다**(사용자 요청 2026-10-07)
        raise HTTPException(404, "이 팔은 그리퍼 힘 조절을 지원하지 않습니다")
    return out


class GripperStrokeRequest(BaseModel):
    iface: str
    stroke_mm: int


@router.get("/gripper-stroke")
async def get_gripper_stroke(iface: str):
    """이 팔 그리퍼의 행정(70/100mm)과 고를 수 있는 값. 저장은 robotd 가 한다(`gripper_store`)."""
    import asyncio

    out = await asyncio.to_thread(robot_manager_mod._call, "get_gripper_stroke", iface)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 그리퍼 행정 설정을 지원하지 않습니다")
    return out


def _refuse_while_the_arm_moves(what: str) -> None:
    """그리퍼 변환 상한을 바꾸는 조작은 팔을 움직이는 활동 중에 거절한다.

    ⚠ 바꾸는 순간 정규화 값의 뜻이 달라진다 — 추론·텔레옵 도중이면 그리퍼가 튀고, 녹화 중이면 한
      데이터셋 안에서 같은 값의 뜻이 갈린다 (그 차이는 프레임 어디에도 안 남는다)."""
    from app.services import exclusivity as X

    movers = [a for a in (X.Activity.INFERENCE, X.Activity.RECORDING, X.Activity.TELEOP)
              if X.is_running(a)]
    if movers:
        names = " · ".join(X.LABELS[a] for a in movers)
        raise HTTPException(409, f"{names} 실행 중에는 {what}을(를) 바꿀 수 없습니다 — "
                                 f"같은 값이 다른 그리퍼 폭을 뜻하게 됩니다. 먼저 멈추세요.")


@router.post("/gripper-stroke")
async def set_gripper_stroke(body: GripperStrokeRequest):
    """그리퍼 행정을 고른다. **다음 읽기·명령부터** 그 상한으로 raw 를 변환한다.

    ⚠ **팔을 움직이는 활동 중에는 거절한다.** 정규화 값은 행정에 대한 비율이라, 바꾸는 순간
      같은 값이 다른 물리 폭이 된다 — 추론·텔레옵 도중이면 그리퍼가 튀고, 녹화 중이면 한
      데이터셋 안에서 같은 값의 뜻이 갈린다 (그 차이는 프레임 어디에도 안 남는다).
    """
    import asyncio

    from piper_robot.joints import GRIPPER_STROKES_MM

    if body.stroke_mm not in GRIPPER_STROKES_MM:
        raise HTTPException(400, f"행정은 {list(GRIPPER_STROKES_MM)} mm 중 하나여야 합니다")
    _refuse_while_the_arm_moves("그리퍼 행정")
    out = await asyncio.to_thread(robot_manager_mod._call, "set_gripper_stroke",
                                  body.iface, int(body.stroke_mm))
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 그리퍼 행정 설정을 지원하지 않습니다")
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


# ── 끝단 — 외부 그리퍼 (feature/pika.md §6) ──


@router.get("/grips")
async def list_grips():
    """고를 수 있는 외부 그리퍼 — 지금 상태가 오는 것과 장치 확장이 낸다고 선언한 것."""
    import asyncio

    from app.services import end_effector

    return {"grips": await asyncio.to_thread(end_effector.grips)}


@router.get("/end-effector")
async def get_end_effector(iface: str):
    """이 팔 끝에 무엇이 달렸나. `config` 가 null 이면 PIPER 그리퍼다."""
    import asyncio

    from app.services import end_effector

    out = await asyncio.to_thread(end_effector.get, iface)
    if out is None:
        raise HTTPException(503, "로봇 데몬이 응답하지 않습니다 — 떠 있나요? (옛 버전이면 재시작하세요)")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 끝단 설정을 지원하지 않습니다")
    return out


class EndEffectorRequest(BaseModel):
    model_config = {"extra": "forbid"}

    iface: str
    #: null = PIPER 그리퍼로 되돌린다
    grip: str | None = None
    stroke_mm: float | None = None
    tcp_mm: list[float] | None = None


@router.put("/end-effector")
async def set_end_effector(body: EndEffectorRequest):
    """외부 그리퍼를 달거나(grip·stroke_mm·tcp_mm) 떼어 낸다(grip=null).

    ⚠ **팔을 움직이는 활동 중에는 거절한다** — 행정과 같은 이유다. 집게 중심은 바닥 필터와 IK 의 말단이기도 하다.
    리더에는 안 단다: 리더의 그리퍼 자리는 사람이 쥔 핸들이다."""
    import asyncio

    from app.services import end_effector

    arm = robot_manager.arms.get(body.iface)
    if body.grip is not None and arm is not None and arm.role == "leader":
        raise HTTPException(400, "외부 그리퍼는 팔로워에 답니다 — 리더의 그리퍼 자리는 사람이 쥐는 핸들입니다")
    _refuse_while_the_arm_moves("끝단 설정")
    cfg = None
    if body.grip is not None:
        # 설정 파일이 데몬마다 따로라(robotd · simd) 여기서 한 번 더 본다
        owner = await asyncio.to_thread(end_effector.owner, body.grip)
        if owner not in (None, body.iface):
            raise HTTPException(409, f"{body.grip} 는 이미 {owner} 에 달려 있습니다")
        cfg = {"kind": "external", "grip": body.grip, "stroke_mm": body.stroke_mm, "tcp_mm": body.tcp_mm}
    out = await asyncio.to_thread(end_effector.set_, body.iface, cfg)
    if out is None:
        raise HTTPException(503, "로봇 데몬이 응답하지 않습니다 — 떠 있나요? (옛 버전이면 재시작하세요)")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 끝단 설정을 지원하지 않습니다")
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


class GripperEndRequest(BaseModel):
    iface: str
    clear: bool = False


@router.post("/gripper-stroke/end")
async def set_gripper_end(body: GripperEndRequest):
    """**리더** 그리퍼의 열림 끝을 맞춘다 — 끝까지 연 채로 부르면 그 값이 이 팔의 "100" 이 된다.

    70/100 은 달린 **그리퍼 모델**의 행정이다. 리더는 그리퍼가 아니라 티칭 핸들이고 자기 끝에서
    멈춘다(실기: 리더 지령이 최대 82860µm, 팔로워는 99500µm 까지 열렸다) — 비율로 매핑하니
    팔로워가 82% 에서 멈췄다. 리더의 끝을 재서 저장하면 둘 다 끝까지 열린다.

    ⚠ **팔로워는 거절한다.** 팔로워의 "100" 이 측정한 물리 끝이면 완전히 열 때마다 스톱을 힘 설정으로
      누른다 — 팔로워는 행정 선택(여유 2mm)을 쓴다. `clear` 는 역할을 안 따진다(되돌리는 길을
      막지 않는다). 행정을 바꾸면 이 값은 같이 버려진다.
    """
    import asyncio

    if not body.clear:
        arm = robot_manager.arms.get(body.iface)
        if arm is None or arm.role != "leader":
            raise HTTPException(400, "열림 끝 맞추기는 리더 팔에서만 합니다 — 팔로워는 행정(70/100mm)을 "
                                     "고르세요. 팔로워의 끝에서 저장하면 매번 스톱을 누르게 됩니다")
    _refuse_while_the_arm_moves("그리퍼 열림 끝")
    verb = "clear_gripper_end" if body.clear else "capture_gripper_end"
    out = await asyncio.to_thread(robot_manager_mod._call, verb, body.iface)
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 그리퍼 행정 설정을 지원하지 않습니다")
    if out.get("error"):
        raise HTTPException(400, out["error"])
    return out


@router.post("/gripper-effort")
async def set_gripper_effort(body: GripperEffortRequest):
    """그리퍼 힘을 바꾼다. 명령 프레임마다 실리는 값이라 **다음 프레임부터** 반영된다 —
    추론 도중 슬라이더가 그래서 된다.

    ⚠ **녹화 중에는 거절한다.** 한 데이터셋 안에서 잡는 힘이 바뀌면 같은 관절 궤적이
    다른 결과(놓침·찌그러짐)를 낳고, 그 차이는 프레임 어디에도 기록되지 않는다.
    추론은 다르다 — 바꿔 보며 맞는 힘을 찾는 것이 목적이다(사용자 요청).
    """
    import asyncio

    from app.services import exclusivity as X

    if X.is_running(X.Activity.RECORDING):
        raise HTTPException(409, "녹화 중에는 그리퍼 힘을 바꿀 수 없습니다 — "
                                 "한 데이터셋 안에서 잡는 힘이 달라집니다")
    out = await asyncio.to_thread(robot_manager_mod._call, "set_gripper_effort",
                                  body.iface, float(body.effort_nm))
    if out is None:
        raise HTTPException(503, "robotd 가 응답하지 않습니다 — 데몬이 떠 있나요?")
    if out.get("supported") is False:
        raise HTTPException(404, "이 팔은 그리퍼 힘 조절을 지원하지 않습니다")
    return out


# ── USB 진단 / 복구 ──

class UsbRecoverRequest(BaseModel):
    pci_addrs: list[str] | None = None


@router.get("/usb/info")
async def usb_info():
    """lsusb 출력(목록 + 트리) 및 xHCI 컨트롤러 목록."""
    from app.services.robot_manager import get_usb_info
    return get_usb_info()


@router.post("/usb/recover")
async def usb_recover(body: UsbRecoverRequest):
    """xHCI 컨트롤러를 재바인딩하여 'HC died'로 사라진 USB 트리를 복구."""
    import asyncio
    from app.services.robot_manager import recover_usb_controllers, get_usb_info
    loop = asyncio.get_event_loop()
    ok, msg, done = await loop.run_in_executor(None, recover_usb_controllers, body.pci_addrs)
    await asyncio.sleep(2)  # 재열거 대기
    return {"ok": ok, "message": msg, "rebound": done, "usb": get_usb_info()}


# ── CAN 인터페이스 관리 ──

class CanUpRequest(BaseModel):
    iface: str
    bitrate: int = 1_000_000


@router.get("/can/check/{iface}")
async def can_check_active(iface: str):
    """CAN 포트에 로봇이 연결되어 데이터를 보내고 있는지 확인."""
    import asyncio
    from app.services.robot_manager import check_can_active
    loop = asyncio.get_event_loop()
    active = await loop.run_in_executor(None, check_can_active, iface)
    return {"iface": iface, "active": active}


@router.get("/can/sniff/{iface}")
async def can_sniff(iface: str, duration: float = 1.2):
    """CAN 버스를 잠깐 청취해 ID 그룹 분포와 마스터/슬레이브 정황을 반환."""
    import asyncio
    from app.services.robot_manager import sniff_can_ids
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, sniff_can_ids, iface, duration)


@router.post("/can/up")
async def can_up(body: CanUpRequest):
    """CAN 인터페이스 UP."""
    from app.services.robot_manager import init_can_interface
    ok, msg = init_can_interface(body.iface, body.bitrate)
    if not ok:
        raise HTTPException(400, msg)
    arm = robot_manager.arms.get(body.iface)
    if arm:
        arm.state = "UP"          # 스캔 캐시도 사실을 따라간다
    return {"status": "ok", "iface": body.iface}


class CanRenameRequest(BaseModel):
    old_name: str
    new_name: str


@router.post("/can/rename")
async def can_rename(body: CanRenameRequest):
    """CAN 인터페이스 이름 변경."""
    from app.services.robot_manager import rename_can_interface
    ok, msg = rename_can_interface(body.old_name, body.new_name)
    if not ok:
        raise HTTPException(400, msg)
    # robot_manager의 arms 딕셔너리도 갱신
    if body.old_name in robot_manager.arms:
        arm = robot_manager.arms.pop(body.old_name)
        arm.iface = body.new_name
        robot_manager.arms[body.new_name] = arm
    # 팔의 키(iface)가 바뀌었다 — 세션은 그 이름으로 팔을 찾는다
    robot_manager.save_session()
    return {"status": "ok", "old_name": body.old_name, "new_name": body.new_name}


# ── 팔 연결/해제 ──

class ConnectRequest(BaseModel):
    iface: str


@router.post("/connect")
async def connect_arm(body: ConnectRequest):
    ok, msg = robot_manager.connect_arm(body.iface)
    if not ok:
        raise HTTPException(400, msg)
    arm = robot_manager.arms.get(body.iface)
    return arm.to_dict() if arm else {"status": "connected"}


@router.post("/attach")
async def attach_arm(body: ConnectRequest):
    """포트 카드의 [연결] — 연결 → **슬레이브 설정** → **토크 OFF** → follower 등록.

    초기화 기본값은 슬레이브다. 마스터는 명시적으로 세우는 모드이고(전원이
    끊기면 풀린다), 마스터로 잘못 남은 팔은 외부 명령을 통째로 무시해
    "조용히 안 움직이는" 사고가 된다 — 기본이 안전한 쪽이어야 한다.
    토크도 끈다: 연결 직후는 사람이 팔 옆에서 자세를 만지는 시간이다.

    슬레이브·토크는 best-effort 다 — 연결이 됐는데 그 둘 때문에 등록까지
    실패하면 화면에서 손 쓸 방법이 없어진다. 실패는 경고로 돌려준다.
    """
    import asyncio

    ok, msg = robot_manager.connect_arm(body.iface)
    if not ok:
        raise HTTPException(400, msg)
    arm = robot_manager.arms.get(body.iface)
    warnings: list[str] = []
    try:
        ok2, msg2 = await asyncio.to_thread(arm.set_master_slave, False)
        if not ok2:
            warnings.append(f"슬레이브 설정 실패: {msg2}")
    except Exception as exc:
        warnings.append(f"슬레이브 설정 실패: {exc}")
    try:
        if not await asyncio.to_thread(arm.disable_torque):
            warnings.append("토크 OFF 실패")
    except Exception as exc:
        warnings.append(f"토크 OFF 실패: {exc}")
    robot_manager.set_role(body.iface, "follower")
    if not robot_manager.register_arm(body.iface):
        warnings.append("등록 실패 — 역할을 확인하세요")
    # 로봇 타입 기본값 — UI 에는 타입을 고르는 자리가 없다(프리셋에 실려 오거나
    # 세션이 기억할 뿐). 세션이 지워진 뒤 여기로 등록만 하면 타입이 null 로
    # 남아 추론 시작이 "로봇이 선택되지 않았습니다"로 막힌다. 양팔은 wrapper 가
    # robot_ports 를 보고 bi 로 조립하므로 단일 기본값이면 된다.
    if not robot_manager.selected_type:
        robot_manager.selected_type = "piper_follower"
    robot_manager.save_session()
    # 시뮬 팔을 붙이는 순간이 **세계가 처음 도는 순간**이다(simd 가 World 를 그때 만든다).
    # ⚠ simd 는 가상환경 명세를 메모리에만 들고 있어 재시작하면 기본 가상환경으로 돌아온다
    #   (feature/sim-scene-editor.md §6). 여기서 안 보면 사람은 자기 세계가 올라가 있다고
    #   믿은 채 엉뚱한 가상환경에서 수집한다 — 게이트웨이 기동 때와 같은 확인을 한 번 더 한다.
    if body.iface.startswith("sim_"):
        try:
            from app.services import sim_scenes

            if await asyncio.to_thread(sim_scenes.ensure_applied):
                warnings.append("저장해 둔 가상환경을 다시 올렸습니다")
        except Exception as exc:                 # 연결을 막지 않는다 — 말만 한다
            warnings.append(f"가상환경 확인 실패: {exc}")
    return {**(arm.to_dict() if arm else {}), "warnings": warnings}


class SerialAttachRequest(BaseModel):
    by_id: str
    arm: str = ""          # 비우면 so101_leader1, 2, … 첫 빈 이름
    calib: str = ""        # 비우면 팔 이름으로 캘리브레이션을 찾는다


class SerialArmRequest(BaseModel):
    arm: str


@router.post("/serial/attach")
async def serial_attach(body: SerialAttachRequest):
    """시리얼 포트 카드의 [연결] — so101d 로 위임한다.

    실패 사유(케이블 힌트·캘리브레이션 거부)를 400 으로 그대로 올린다 —
    데몬이 만든 문구가 곧 화면 문구다. **이름은 짓지 않는다** — 같은 어댑터의
    죽은 브리지를 부활시킬지 새 이름을 줄지는 허브만 안다. 여기서 지으면
    재연결 클릭마다 leader2, 3… 이 생기는 사고(실측 11개)를 우회로 되살린다.
    """
    import asyncio

    from app.services.so101_client import so101_client

    try:
        return await asyncio.to_thread(
            so101_client.attach, body.by_id, body.arm, body.calib or None)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.post("/serial/release")
async def serial_release(body: SerialArmRequest):
    import asyncio

    from app.services.so101_client import so101_client

    if not await asyncio.to_thread(so101_client.release, body.arm):
        raise HTTPException(400, f"해제 실패: {body.arm}")
    return {"status": "released", "arm": body.arm}


class SerialSideRequest(BaseModel):
    arm: str
    side: Literal["left", "right", ""]


@router.post("/serial/side")
async def serial_set_side(body: SerialSideRequest):
    """SO-101 좌/우 지정 — 텔레옵 짝짓기의 재료. 데몬 세션에 남는다."""
    import asyncio

    from app.services.so101_client import so101_client

    try:
        return await asyncio.to_thread(so101_client.set_side, body.arm, body.side)
    except Exception as exc:
        raise HTTPException(400, str(exc))


class SerialFlippedRequest(BaseModel):
    arm: str
    flipped: bool


@router.post("/serial/flipped")
async def serial_set_flipped(body: SerialFlippedRequest):
    """SO-101 을 **180° 돌려 놓고** 쓰는지 (feature/so101-flipped.md).

    관절 매칭의 부호 표가 갈린다 — 요(joint1)와 롤(joint6)이 뒤집힌다.
    데몬 세션에 남으므로 재연결·재기동에도 유지된다.
    """
    import asyncio

    from app.services.relay import relays
    from app.services.so101_client import so101_client

    # ⚠ **도는 중에는 거절한다.** 부호가 바뀌면 같은 리더 각도가 다른 방향의
    #   목표가 되어 팔로워가 그 순간 튄다 — 사람이 리더를 쥐고 있는 자리다.
    #   앵커는 오프셋만 흡수하지 방향은 못 흡수하므로 재정합으로도 못 덮는다.
    if relays.by_leader(body.arm) is not None:
        raise HTTPException(
            409, f"{body.arm} 로 릴레이가 도는 중입니다 — 거치 방향을 바꾸면 "
                 "팔로워가 튑니다. 릴레이를 정지한 뒤 바꾸고 다시 정합하세요.")
    try:
        return await asyncio.to_thread(so101_client.set_flipped, body.arm, body.flipped)
    except Exception as exc:
        raise HTTPException(400, str(exc))


class SerialCalibRequest(BaseModel):
    arm: str
    step: Literal["begin", "save", "cancel"]


@router.post("/serial/calib")
async def serial_calib(body: SerialCalibRequest):
    """캘리브레이션 위저드 한 단계 진행 — so101d 로 위임.

    단계 이름을 자유 문자열로 받지 않는다(Literal) — 데몬 RPC 이름
    (`calib_<step>`)으로 이어지는 자리라 열어두면 임의 호출 창구가 된다.
    실패 사유(안 움직인 관절·쓰기 실패)는 데몬 문구 그대로 400.
    """
    import asyncio

    from app.services.so101_client import so101_client

    try:
        return await asyncio.to_thread(so101_client.calib, body.step, body.arm)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.get("/serial/calib/status")
async def serial_calib_status(arm: str):
    """위저드가 300ms 폴링하는 자리 — raw 위치·min/max·스팬 판정."""
    import asyncio

    from app.services.so101_client import so101_client

    try:
        return await asyncio.to_thread(so101_client.calib, "status", arm)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.post("/serial/estop")
async def serial_estop(body: SerialArmRequest):
    """SO-101 토크 차단. 팔 하나(arm)나 전부(arm="")."""
    import asyncio

    from app.services.so101_client import so101_client

    hit = await asyncio.to_thread(so101_client.estop, body.arm)
    return {"status": "estopped", "arms": hit}


class PortDownRequest(BaseModel):
    iface: str


@router.post("/can/down")
async def can_down(body: PortDownRequest):
    """CAN 인터페이스 DOWN. 연결된 팔이 있으면 거절 — 발밑을 파는 조작이다."""
    # ⚠ **robotd 를 거친다.** 컨테이너에는 `can0` 이 없다 — 여기서 직접 부르면 실기(NUC,
    #   2026-09-15)처럼 `bring-down failed: Cannot find device "can0"` 로 끝난다. UP 은
    #   처음부터 `init_interface` RPC 였고, DOWN 만 빠져 있었다.
    from app.services.robot_manager import down_can_interface

    arm = robot_manager.arms.get(body.iface)
    if arm and arm.connected:
        raise HTTPException(409, f"{body.iface} 에 연결된 로봇이 있습니다 — 먼저 등록해제/해제하세요")
    ok, msg = down_can_interface(body.iface)
    if not ok:
        raise HTTPException(400, msg)
    if arm:
        arm.state = "DOWN"        # 스캔 캐시도 사실을 따라간다
    return {"status": "down", "iface": body.iface}


@router.get("/ports")
async def list_ports():
    """포트 패널용 — **이미 스캔된** 포트에 버스 통계(Rx/Tx·bitrate·state)를 얹는다.

    스캔 자체는 [스캔] 버튼(`/robots/can`)의 몫이다 — 여기는 폴링되는 자리라
    robotd 스캔 RPC 를 매번 치면 안 된다. 카운터는 인터페이스를 다시 열면
    0 이 되므로 절대값 비교는 금물 (can.bus_stats 주석) — "지금 흐르나"의 감이다.
    """
    import asyncio

    from piper_robot.can import bus_stats

    # ⚠ **통계는 robotd 에게 묻는다.** 게이트웨이는 컨테이너라 `ip` 도 `/sys/class/net` 도
    #   안 보인다 — 여기서 `bus_stats` 를 직접 부르면 bitrate·can_state·Rx/Tx 가 전부 null 로
    #   나오고, 카드는 링크만 "UP" 으로 보여 **초기화가 안 된 것처럼 읽힌다.**
    #   실기(NUC, 2026-09-15): sudoers 를 고쳐 CAN 이 실제로 올라왔는데도(robotd 는
    #   `bitrate 1000000 · ERROR-ACTIVE · healthy` 로 보고) 화면만 비어 있어 "UP 을 눌러도
    #   초기화가 안 된다"로 읽혔다. `/robots/bus` 는 처음부터 robotd 를 거쳤다 — 같은 규칙을
    #   여기에도 적용한다. 저장소에서 직접 띄운 게이트웨이(호스트)는 robotd 가 없어도 돌아야
    #   하므로 지역 `bus_stats` 폴백을 남긴다.
    rows = await asyncio.to_thread(robot_manager_mod._call, "bus_status", 1)
    by_iface = {r.get("iface"): r for r in rows} if isinstance(rows, list) else {}
    # robotd 가 **답했다** = 호스트의 `ip link show type can` 목록을 받았다. 그 목록에 없는
    # 포트는 지금 호스트에 없는 것이다. 답이 없으면(None) 모르는 것이지 없는 게 아니다.
    robotd_answered = isinstance(rows, list)

    out = []
    sim_ports = []
    # 시뮬 팔은 lost 를 안 낸다 — simd 재시작으로 풀린 연결은 여기서 데몬 사실로
    # 내린다 (so101 의 lost 해제와 같은 자리·같은 규칙). simd scan 은 메모리 조회.
    await asyncio.to_thread(robot_manager.sync_sim_arms)
    for iface, arm in sorted(robot_manager.arms.items()):
        if getattr(arm, "transport", "can") == "sim":
            # 시뮬 팔 — CAN 통계가 없다. 카드 종류를 나눈다 (시리얼과 같은 규칙)
            sim_ports.append({"iface": iface, "scene": "piper_scene",
                              "connected": bool(arm.connected), "ready": bool(arm.ready)})
            continue
        # ⚠ **레지스트리(`arm`)는 한 번 본 포트를 잊지 않는다** — 어댑터가 USB 에서 빠져도
        #   카드가 남는다. 이때 `arm.state` 폴백을 쓰면 **마지막 스캔 때의 UP/DOWN 이 지금
        #   링크인 것처럼** 나가, 어댑터가 없는데 카드는 살아 있는 것처럼 읽힌다 (실기
        #   2026-10-08: 어댑터 4개가 16:56 에 빠졌는데 can1·can2 가 UP 으로 보였다).
        #   present=False 면 폴백을 쓰지 않고 상태를 비운다 — 화면이 "장치 없음" 으로 그린다.
        absent = robotd_answered and iface not in by_iface
        if absent:
            stats = {}
        else:
            stats = by_iface.get(iface) or await asyncio.to_thread(bus_stats, iface)
        # present: True 호스트에 있음 / False 없음 / None 모름(robotd 도 지역 조회도 못 봄)
        present = (False if absent
                   else True if iface in by_iface or stats.get("link")
                   else None)
        out.append({
            "iface": iface,
            "bus_info": arm.bus_info,
            "present": present,
            # UP/DOWN 은 **지금 링크 상태**(ip 가 방금 말한 것), can_state 는
            # 컨트롤러 상태(ERROR-ACTIVE 등) — 다른 층의 사실이라 둘 다 낸다.
            # 스캔 캐시(arm.state)는 폴백이다: UP/DOWN 버튼을 누른 순간 낡는다.
            # 없는 포트(present=False)는 폴백도 안 쓴다 — 위 주석.
            "state": None if absent else (stats.get("link") or arm.state),
            "can_state": stats.get("state"),
            "bitrate": stats.get("bitrate"),
            "rx_packets": stats.get("rx_packets"),
            "tx_packets": stats.get("tx_packets"),
            "connected": bool(arm.connected),
            "ready": bool(arm.ready),
        })

    # 시리얼(SO-101) 포트 — CAN 카드와 **종류가 다르다**: 링크 UP/DOWN 개념이
    # 없어 그 틀에 욱여넣지 않는다 (feature/so101d.md §4.3). so101d 의 scan 은
    # /dev 디렉토리 조회라 폴링해도 공짜고, 돌아온 어댑터의 lost 해제까지
    # 겸한다. 데몬이 없으면 빈 목록 — 화면이 패널 자체를 접는 근거다.
    from app.services.so101_client import so101_client

    serial = await asyncio.to_thread(so101_client.scan)
    if serial:
        arms_info = {a["arm"]: a
                     for a in (await asyncio.to_thread(so101_client.info))["arms"]}
        for entry in serial:
            entry["attached"] = arms_info.get(entry.get("arm"))
    return {"ports": out, "serial": serial, "sim": sim_ports}


@router.post("/disconnect")
async def disconnect_arm(body: ConnectRequest):
    robot_manager.disconnect_arm(body.iface)
    return {"status": "disconnected"}


# ── 슬롯 지정 ──

class AssignRequest(BaseModel):
    iface: str
    slot: str


@router.post("/assign")
async def assign_slot(body: AssignRequest):
    if not robot_manager.assign_slot(body.iface, body.slot):
        raise HTTPException(400, "Assignment failed")
    robot_manager.save_session()   # 슬롯은 세션이 저장하는 값이다
    return {"status": "assigned", "iface": body.iface, "slot": body.slot}


# ── 움직임 감지 ──

class MotionDetectRequest(BaseModel):
    slot: str


class IdentifyRequest(BaseModel):
    """`iface` 는 **버튼을 누른 그 팔**이다. `slot` 은 상태를 담아둘 키."""

    slot: str
    iface: str


@router.post("/identify")
async def start_identify(body: IdentifyRequest):
    """마스터/슬레이브를 **팔에 직접 물어서** 가린다.

    **부른 팔 하나에만** 작은 이동 명령을 넣고 반응을 본다 — 마스터는 외부 명령을 무시하고
    피드백도 안 보내므로 움직이지도, 관절값이 바뀌지도 않는다.

    ⚠ **팔이 실제로 움직인다.** 추론·녹화 중에는 막는다 — 돌고 있는 에피소드
    한가운데서 손목이 돌아가면 그 데이터는 못 쓴다.

    ⚠ 시작까지 10초를 기다린다. 부팅 중인 팔에 CAN 이 도착하면 부팅이 깨지는데,
    방금 전원을 넣었는지 여기서는 알 수 없다.
    """
    from app.services.exclusivity import Activity, require_idle

    require_idle(Activity.INFERENCE)
    require_idle(Activity.RECORDING)
    if not robot_manager.start_identify(body.slot, body.iface):
        raise HTTPException(400, f"{body.iface} 가 연결돼 있지 않습니다")
    return {"status": "started", "slot": body.slot}


@router.post("/find-by-motion")
async def start_motion_detect(body: MotionDetectRequest):
    if not robot_manager.start_motion_detect(body.slot):
        raise HTTPException(400, "No unassigned connected arms")
    return {"status": "started", "slot": body.slot}


@router.get("/find-by-motion/status")
async def motion_detect_status(slot: str):
    return robot_manager.get_motion_status(slot)


# ── 웹 조그 (feature/manual-control.md §2) ──


SIDE_NAMES = {"left": "왼쪽", "right": "오른쪽"}


def _side_label(side: str | None) -> str:
    return SIDE_NAMES.get(side or "", "미지정")


def _leader_on_side(side: str | None):
    """그 쪽의 리더 팔. 없으면 None.

    ⚠ **한 쪽에 리더는 하나뿐이다.** 둘이면 어느 쪽이 끄는지가 호출 순서에
      달리는데, 그건 사용자가 볼 수 없는 것이다 — 그래서 세는 쪽이 거절한다.
    """
    found = [a for a in robot_manager.arms.values()
             if a.role == "leader" and a.connected and a.side == side]
    if len(found) > 1:
        raise HTTPException(
            409, f"{_side_label(side)}에 리더 팔이 {len(found)}개입니다 "
                 f"({', '.join(a.iface for a in found)}) — 한 쪽에 하나여야 합니다.")
    return found[0] if found else None


def _require_paired(iface: str):
    """텔레오퍼레이션에 쓸 수 있는 팔인가 — **좌/우가 지정돼 있어야 한다.**

    ⚠ 지정 안 된 팔은 짝을 정할 수가 없다. 그런 팔로 릴레이를 열면 "아무 리더나"
      붙는 셈이고, 팔이 셋 이상이면 어느 것이 끄는지 화면으로는 알 수 없다.
      수동 조작(조그)은 짝이 필요 없으므로 그대로 쓴다.
    """
    arm = robot_manager.arms.get(iface)
    if arm is None or not arm.connected:
        raise HTTPException(400, f"{iface} 가 연결돼 있지 않습니다")
    if arm.side not in ("left", "right"):
        raise HTTPException(
            409, f"{iface} 는 좌/우가 지정되지 않았습니다 — [좌/우?] 로 정하세요. "
                 f"지정 전에는 수동 조작(조그)만 됩니다.")
    return arm


def _require_commandable(iface: str):
    """이 팔에 명령을 보내도 되는가. 아니면 **이유를 말하고 막는다.**

    ⚠ 마스터로 설정된 팔은 **외부 제어 명령을 무시한다** — 추정이 아니라 판별
    기능이 이용하는 측정된 성질이다. 보내면 에러도 안 나고 명령이 그냥 사라져서,
    사용자는 팔이 고장 났다고 생각하게 된다. 그래서 조용히 보내느니 막는다.
    """
    arm = robot_manager.arms.get(iface)
    if arm is None or not arm.connected:
        raise HTTPException(400, f"{iface} 가 연결돼 있지 않습니다")
    if arm.role == "leader":
        raise HTTPException(
            409, f"{iface} 는 마스터(리더)라 외부 명령을 무시합니다 — "
                 "슬레이브로 바꾸거나 팔로워 팔을 고르세요")
    if arm.role != "follower":
        raise HTTPException(
            409, f"{iface} 의 역할을 모릅니다 — 먼저 [찾기] 로 판별하세요")
    return arm


class JogStartRequest(BaseModel):
    iface: str


class JogGoalRequest(BaseModel):
    iface: str
    #: 정규화 목표. **부분 목표를 허용한다** — 세션이 직전 값과 병합한다.
    values: dict[str, float]


@router.post("/jog/start")
async def jog_start(body: JogStartRequest):
    """조그를 연다. 추론·녹화와 배타이고, 팔은 팔로워여야 한다."""
    from app.services.exclusivity import Activity, require_idle
    from app.services.jog import JogError, jog_session

    require_idle(Activity.TELEOP)
    arm = _require_commandable(body.iface)
    # 시작 목표는 **지금 자세**다 — 0 으로 채우면 첫 명령에 팔이 튄다
    current = arm.read_joints_normalized()
    if not current:
        raise HTTPException(400, f"{body.iface} 의 관절값을 읽지 못했습니다")
    try:
        jog_session.start(body.iface, current)
    except JogError as e:
        raise HTTPException(409, str(e))
    return {"status": "started", **jog_session.status()}


@router.post("/jog/goal")
async def jog_goal(body: JogGoalRequest):
    from app.services.jog import JogError, jog_session

    if jog_session.iface != body.iface:
        raise HTTPException(409, f"{body.iface} 는 조종 중이 아닙니다")
    try:
        return {"status": "ok", "goal": jog_session.set_goal(body.values)}
    except JogError as e:
        raise HTTPException(409, str(e))


@router.post("/jog/stop")
async def jog_stop():
    from app.services.jog import jog_session

    jog_session.stop()
    return {"status": "stopped"}


@router.get("/jog/status")
async def jog_status():
    from app.services.jog import jog_session

    return jog_session.status()


@router.get("/teleop/status")
async def teleop_status():
    """**누가 팔을 잡고 있나.** 조그·릴레이·말단 조그가 세션 하나를 공유한다.

    ⚠ 화면이 이걸 안 보면 버튼이 거짓말한다. 릴레이를 켜 둔 채 새로고침하면
    로컬 state 가 비어서 [조그 시작] 이 눌리는 것처럼 보이고, 누르면 409 만
    돌아온다 — "조그가 안 된다"로 보고된 게 이 경우다.
    """
    from app.services.teleop import teleop_session

    return teleop_session.to_dict()


# ── 말단 조그 (feature/teleoperation.md §3-C) ──


class EndPoseJogRequest(BaseModel):
    iface: str
    #: x|y|z (mm) 또는 rx|ry|rz (도)
    axis: str
    #: **상대** 이동량. 절대 좌표를 안 받는 이유는 오타 하나가 큰 이동이 되기 때문이다.
    delta: float


@router.post("/end-pose/jog")
async def end_pose_jog(body: EndPoseJogRequest):
    """말단을 한 걸음 움직인다 — **관절은 팔의 온보드 IK 가 정한다.**

    ⚠ 이 경로는 관절 안전 필터를 **타지 않는다.** 막는 것은 작업 공간 상자와
    걸음 상한뿐이라(`piper_robot.endpose`), 다른 모드보다 상자를 좁게 잡는다.
    """
    from app.services.exclusivity import Activity, require_idle

    import asyncio

    require_idle(Activity.TELEOP)
    _require_commandable(body.iface)
    # ⚠ 블로킹이다 — 명령을 보내고 도달을 2초 기다린다. 이벤트 루프에서 직접
    #   돌리면 그동안 heartbeat 를 포함한 모든 요청이 멈춘다.
    loop = asyncio.get_event_loop()
    report = await loop.run_in_executor(
        None, lambda: robot_manager.jog_end_pose(body.iface, body.axis, body.delta))
    if not report.get("ok"):
        raise HTTPException(409, report.get("error", "말단 조그에 실패했습니다"))
    return report


@router.get("/end-pose/{iface}")
async def end_pose(iface: str):
    """지금 말단 자세 + 작업 공간 상자. 화면이 한계를 알아야 한다.

    robotd RPC 라 executor 로 — 플러그인(`robot.read`)이 폴링해도 이벤트 루프를 안 문다.
    """
    import asyncio

    from piper_robot.endpose import WorkspaceBox

    pose = await asyncio.to_thread(robot_manager.read_end_pose, iface)
    return {"pose": pose, "box": WorkspaceBox().to_dict()}


# ── 리더 릴레이 (feature/teleoperation.md §3-A) ──


class RelayStartRequest(BaseModel):
    # ⚠ **모르는 필드를 거절한다.** 기본값(무시)이라 옛 게이트웨이가 `mode` 를
    #   조용히 버리고 관절 복제로 돌았다 — 화면은 6D 라고 표시하는데. 실제로
    #   그렇게 보고됐다("6D 인데 왜 관절이 따라 돌지"). 400 이 나면 바로 안다.
    model_config = {"extra": "forbid"}

    leader: str
    follower: str
    #: `joint` = 리더 관절을 그대로 복제
    #: `pose`  = 리더 관절 → FK → 말단 6D → **우리 IK** → 팔로워 관절
    mode: str = "joint"
    #: 기구학 모델. `pose` 모드에서만 쓴다 — **양쪽이 달라도 된다**(SO-101 등).
    leader_arm: str = "piper"
    follower_arm: str = "piper"


@router.post("/relay/start")
async def relay_start(body: RelayStartRequest):
    """리더 팔이 끄는 대로 팔로워를 따라 움직이게 한다.

    ⚠ 리더에게는 **아무것도 안 보낸다** — 읽기만 한다. 마스터는 외부 명령을
    무시하므로 보낼 이유도 없다.

    모드는 둘이다:

      `joint`  리더 관절을 그대로 복제한다. robotd 의 안전 필터를 탄다.
      `pose`   리더 관절 → FK → 말단 6D → **우리 IK** → 팔로워 관절.
               가운데 6D 자세만 건너가므로 **양쪽 팔이 달라도 된다**
               (`leader_arm`/`follower_arm`). 관절 목표로 끝나므로 robotd 의
               안전 필터를 그대로 탄다.
    """
    from app.services.exclusivity import Activity, require_idle
    from app.services.relay import RelayError, relays

    # 다른 쌍의 릴레이는 막지 않는다 — 양팔은 팔로워마다 하나씩 돈다(feature/bimanual.md §8).
    # 같은 팔·조그와의 충돌은 `teleop_session` 이 팔마다 가린다.
    require_idle(Activity.TELEOP, allow_self=True)
    _require_commandable(body.follower)
    follower = _require_paired(body.follower)

    # ⚠ **같은 쪽 리더만 쓴다.** 왼팔을 오른쪽 리더로 끄는 것은 조작자의 손과
    #   팔의 방향이 뒤집힌다는 뜻이고, 그건 사람이 실수하는 자리다.
    #
    #   리더가 PIPER 면 마스터 팔 등록부에서 찾고, 외부 리더(SO-101)면 그
    #   등록부에 없다 — 정체는 so101d 가 안다. PIPER 마스터 검사를 그대로
    #   적용하면 "마스터가 없다"로 막힌다 (실기에서 그렇게 막혔다: PIPER
    #   마스터가 없어서 SO-101 을 리더로 쓰려는 상황이 바로 그 경우다).
    # 거치 방향은 **외부 리더에만** 있다 — PIPER 마스터는 팔로워와 같은 방향에
    # 서고, 돌려 놓고 쓰는 것은 SO-101 을 손으로 잡는 구성의 이야기다.
    leader_flipped = False
    if body.leader_arm == "piper":
        same = _leader_on_side(follower.side)
        if same is None:
            raise HTTPException(
                409, f"{_side_label(follower.side)}에 리더 팔이 없습니다 — "
                     f"그 쪽 팔 하나를 [마스터] 로 설정하세요.")
        if same.iface != body.leader:
            raise HTTPException(
                409, f"{_side_label(follower.side)}의 리더는 {same.iface} 입니다 "
                     f"({body.leader} 아님) — 같은 쪽 리더만 쓸 수 있습니다.")
    else:
        import asyncio

        from app.services.so101_client import so101_client

        arms = {a["arm"]: a
                for a in (await asyncio.to_thread(so101_client.info))["arms"]}
        la = arms.get(body.leader)
        if la is None or not la.get("running"):
            raise HTTPException(
                409, f"{body.leader} 가 연결돼 있지 않습니다 — 디바이스 탭에서 "
                     "[연결]하세요")
        if not la.get("calibrated"):
            raise HTTPException(
                409, f"{body.leader} 는 캘리브레이션이 없습니다 — 카드의 "
                     "[캘리브레이션]을 완주하세요")
        # 좌우는 둘 다 지정됐을 때만 강제한다 — 팔이 하나뿐인 구성에서
        # 미지정을 막으면 지정할 이유가 없는 사람까지 막는다
        leader_flipped = bool(la.get("flipped"))
        lside, fside = str(la.get("side") or ""), str(follower.side or "")
        if lside and fside and lside != fside:
            raise HTTPException(
                409, f"리더는 {_side_label(lside)}, 팔로워는 "
                     f"{_side_label(fside)}입니다 — 같은 쪽끼리 이으세요")
    try:
        relays.start(body.leader, body.follower, body.mode,
                     body.leader_arm, body.follower_arm, leader_flipped)
    except RelayError as e:
        raise HTTPException(409, str(e))
    return {"status": "started", **relays.status(body.follower)}


@router.get("/relay/arms")
async def relay_arms():
    """붙일 수 있는 기구학 모델 목록. 6D 자세 모드에서 리더·팔로워를 고른다.

    새 팔은 URDF 를 구워서 늘린다:
        python3 tools/build_arm_geometry.py --urdf <그 팔 URDF> \
            --out robot/piper_robot/data/so101_geometry.npz
    """
    from piper_robot.armmodel import ArmModel

    return {"arms": ArmModel.available()}


class RelayTarget(BaseModel):
    """어느 쌍인가 — 팔로워로 가린다. 비우면: 정지는 **전부**, 정합·해제는 하나뿐일 때 그것."""
    model_config = {"extra": "forbid"}

    follower: str | None = None


@router.post("/relay/engage")
async def relay_engage(body: RelayTarget | None = None):
    """[정합] — 크로스 모델 릴레이의 클러치. 지금의 양쪽 자세를 앵커로 잡고
    전송을 켠다. 재정합 = 리더를 옮겨 작업 공간 이어 쓰기."""
    from app.services.relay import RelayError, relays

    follower = body.follower if body else None
    try:
        relays.engage(follower)
    except RelayError as exc:
        raise HTTPException(400, str(exc))
    return relays.status(follower)


@router.post("/relay/disengage")
async def relay_disengage(body: RelayTarget | None = None):
    """[해제] — 전송만 멈춘다 (세션 유지). 팔로워는 robotd 데드맨이 세운다."""
    from app.services.relay import RelayError, relays

    follower = body.follower if body else None
    try:
        relays.disengage(follower)
    except RelayError as exc:
        raise HTTPException(400, str(exc))
    return relays.status(follower)


@router.post("/relay/stop")
async def relay_stop(body: RelayTarget | None = None):
    """그 팔로워의 쌍을 끝낸다. 팔로워를 안 주면 **전부.**

    ⚠ 화면 하나가 자기 쌍만 닫을 때는 반드시 팔로워를 준다 — 비우면 양팔의 다른
      쪽까지 닫힌다."""
    from app.services.relay import relays

    stopped = relays.stop(body.follower if body else None)
    return {"status": "stopped", "stopped": stopped}


@router.get("/relay/status")
async def relay_status(follower: str | None = None):
    """팔로워를 주면 그 쌍. 안 주면 `pairs` 에 전부 — 한 쌍뿐이면 위층이 그 쌍이다."""
    from app.services.relay import relays

    return relays.status(follower)


# ── 양팔 리더 조종 (feature/bimanual.md §8) ──


def _side_pair(side: str) -> dict:
    """그 쪽의 쌍 — **등록(좌/우·역할)이 정한다.** 화면은 쌍을 고르지 않는다.

    고르게 하면 왼팔을 오른쪽 리더로 끄는 실수가 생긴다 — 단팔 릴레이가 같은 쪽
    리더만 받는 것과 같은 규칙이다. 못 이으면 `problem` 에 사람이 할 일을 적는다.
    """
    from app.services.relay import relays

    out = {"side": side, "leader": None, "follower": None, "problem": "", "relay": None}
    here = [a for a in robot_manager.arms.values() if a.side == side]
    try:
        leader = _leader_on_side(side)
    except HTTPException as exc:
        out["problem"] = str(exc.detail)
        return out
    followers = [a for a in here if a.role == "follower"]
    live = [a for a in followers if a.connected]
    if leader is not None:
        out["leader"] = leader.iface
    if len(live) == 1:
        out["follower"] = live[0].iface
    if leader is None:
        gone = next((a for a in here if a.role == "leader" and not a.connected), None)
        out["problem"] = (f"{gone.iface} 연결 끊김 — [연결]하세요" if gone else
                          f"{_side_label(side)}에 리더 팔이 없습니다 — 그 쪽 팔 하나를 [마스터] 로 설정하세요.")
    elif len(live) > 1:
        out["problem"] = (f"{_side_label(side)}에 팔로워가 {len(live)}개입니다 "
                          f"({', '.join(a.iface for a in live)}) — 한 쪽에 하나여야 합니다.")
    elif not live:
        out["problem"] = (f"{followers[0].iface} 연결 끊김 — [연결]하세요" if followers else
                          f"{_side_label(side)}에 팔로워가 없습니다 — 팔로워 팔 카드의 [좌/우?] 로 정하세요.")
    if out["follower"]:
        s = relays.get(out["follower"])
        if s is not None and s.leader != out["leader"]:
            # ⚠ 그 팔로워를 **다른 리더**가 끌고 있다(조종 창·SO-101). 도는 쌍으로 치면
            #   [양팔 시작]이 그 쪽을 건너뛰어, 이 쪽 리더를 움직여도 팔로워가 안 따라온다.
            out["problem"] = out["problem"] or (
                f"{out['follower']} 는 지금 {s.leader} 가 끌고 있습니다 — 그 조종을 먼저 끝내세요")
        elif s is not None:
            out["relay"] = s.status()
    return out


@router.get("/relay/pairs")
async def relay_pairs():
    """양팔 조종 패널의 재료 — 쪽마다 쌍·준비 상태·도는 릴레이."""
    return {"pairs": [_side_pair(side) for side in ("left", "right")]}


class RelayPairsStartRequest(BaseModel):
    model_config = {"extra": "forbid"}

    mode: str = "joint"


@router.post("/relay/pairs/start")
async def relay_pairs_start(body: RelayPairsStartRequest):
    """양팔을 **함께** 시작한다 — 한쪽이 실패하면 다른 쪽도 되감는다.

    이미 도는 쪽은 그대로 두고 빠진 쪽만 연다(상세 창에서 한쪽을 먼저 켰을 수 있다).
    """
    import asyncio

    from app.services.exclusivity import Activity, require_idle
    from app.services.relay import RelayError, relays

    require_idle(Activity.TELEOP, allow_self=True)
    pairs = [_side_pair(side) for side in ("left", "right")]
    bad = [p for p in pairs if p["problem"]]
    if bad:
        raise HTTPException(409, " / ".join(
            f"{_side_label(p['side'])}: {p['problem']}" for p in bad))
    todo = [(p["leader"], p["follower"]) for p in pairs if p["relay"] is None]
    # ⚠ 스레드로 연다 — 쌍마다 토크 켜기·버스 확인이 robotd RPC 다. 이벤트 루프에서 두 번
    #   기다리면 그동안 heartbeat 도 멈춘다.
    try:
        await asyncio.to_thread(relays.start_pairs, todo, body.mode)
    except RelayError as exc:
        raise HTTPException(409, str(exc))
    return {"status": "started", "pairs": [_side_pair(side) for side in ("left", "right")]}


# ── 설정 저장/로드 ──

class SaveConfigRequest(BaseModel):
    config_name: str


@router.post("/save")
async def save_config(body: SaveConfigRequest):
    ok, msg = robot_manager.save_config(body.config_name)
    if ok:
        robot_manager.save_session()   # `config_name` 이 세션에 실린다
    if not ok:
        raise HTTPException(400, msg)
    return {"status": "saved"}


@router.get("/config")
async def load_config():
    config = robot_manager.load_config()
    if not config:
        return {"status": "no_config"}
    return config


# ── 등록 (사용 가능 리스트) ──

class RegisterRequest(BaseModel):
    iface: str


@router.post("/register")
async def register_arm(body: RegisterRequest):
    if not robot_manager.register_arm(body.iface):
        raise HTTPException(400, "등록 실패: 연결되지 않았거나 역할이 미지정입니다")
    robot_manager.save_session()
    arm = robot_manager.arms.get(body.iface)
    return arm.to_dict() if arm else {"status": "registered"}


@router.post("/unregister")
async def unregister_arm(body: RegisterRequest):
    if not robot_manager.unregister_arm(body.iface):
        raise HTTPException(400, "Unknown arm")
    robot_manager.save_session()
    return {"status": "unregistered"}


@router.post("/clear")
async def clear_robots():
    """등록·역할·슬롯을 전부 버리고 처음 상태로 — 사용 가능·1단계·2단계가 다 빈다.

    ⚠ 팔이 움직이는 중이면 거절한다. 연결을 끊으면 **토크가 빠져** 드는 자세의
      팔이 주저앉는데, 추론·녹화·텔레옵이 도는 중이면 사람이 팔 근처에 있을
      뿐 아니라 그 활동도 팔을 잃는다. `/zero` 와 같은 판단이다.
    """
    from app.services.exclusivity import LABELS, Activity, running

    movers = [a for a in (Activity.INFERENCE, Activity.RECORDING, Activity.TELEOP)
              if a in running()]
    if movers:
        names = " · ".join(LABELS[a] for a in movers)
        raise HTTPException(
            409, f"{names} 실행 중입니다 — 지금 초기화하면 연결이 끊기며 팔이 "
                 f"힘을 잃습니다. 먼저 멈추세요.")
    return robot_manager.clear_all()


@router.get("/ready")
async def get_ready_arms():
    return robot_manager.get_ready_arms()


# ── 역할 수동 변경 ──

class RoleRequest(BaseModel):
    iface: str
    role: str  # "leader" | "follower"


@router.post("/role")
async def set_role(body: RoleRequest):
    if not robot_manager.set_role(body.iface, body.role):
        raise HTTPException(400, "Role change failed")
    robot_manager.save_session()
    arm = robot_manager.arms.get(body.iface)
    return arm.to_dict() if arm else {"status": "ok"}


# ── 좌/우 지정 (양팔) ──

class SideRequest(BaseModel):
    iface: str
    side: str | None  # "left" | "right" | null(해제)


@router.post("/side")
async def set_side(body: SideRequest):
    """좌/우는 사람의 해석이라 등록에 박제한다 — 세션 사이에 좌/우가 뒤바뀌면
    양팔 데이터셋이 거울상으로 오염된다 (feature/bimanual.md §3)."""
    if not robot_manager.set_side(body.iface, body.side):
        raise HTTPException(400, "Side change failed")
    robot_manager.save_session()
    arm = robot_manager.arms.get(body.iface)
    return arm.to_dict() if arm else {"status": "ok"}


# ── 마스터/슬레이브 모드 설정 ──

class MasterSlaveRequest(BaseModel):
    iface: str
    master: bool


@router.post("/master-slave")
async def set_master_slave(body: MasterSlaveRequest):
    """팔을 마스터(示教输入) 또는 슬레이브(运动输出)로 설정.

    ⚠ **한 쪽에 마스터는 하나뿐이다.** 둘이면 텔레오퍼레이션에서 어느 것이 끄는지가
      호출 순서에 달리는데, 그건 화면에 안 보인다. 세우는 자리에서 막는 것이
      릴레이를 시작할 때 막는 것보다 낫다 — 그때는 이미 둘 다 마스터라
      하나를 되돌려야 한다.
    """
    import asyncio
    arm = robot_manager.arms.get(body.iface)
    if not arm:
        raise HTTPException(404, "Unknown arm")
    if body.master and arm.side in ("left", "right"):
        other = [a for a in robot_manager.arms.values()
                 if a is not arm and a.role == "leader" and a.side == arm.side]
        if other:
            raise HTTPException(
                409, f"{_side_label(arm.side)}에 이미 리더가 있습니다 "
                     f"({other[0].iface}) — 먼저 그 팔을 슬레이브로 바꾸세요.")
    loop = asyncio.get_event_loop()
    ok, msg = await loop.run_in_executor(None, arm.set_master_slave, body.master)
    if not ok:
        raise HTTPException(400, msg)
    robot_manager.save_session()   # 이 호출은 역할도 같이 바꾼다
    return arm.to_dict()


# ── 팔 설정값 업데이트 ──

class ArmConfigRequest(BaseModel):
    iface: str
    config: dict


@router.post("/arm-config")
async def update_arm_config(body: ArmConfigRequest):
    if not robot_manager.update_arm_config(body.iface, body.config):
        raise HTTPException(400, "Unknown arm")
    robot_manager.save_session()   # `config` 가 세션에 실린다
    arm = robot_manager.arms.get(body.iface)
    return arm.to_dict() if arm else {"status": "ok"}


# ── 프리셋 ──

@router.get("/presets")
async def list_presets():
    return robot_manager.list_presets()


class PresetSaveRequest(BaseModel):
    name: str


@router.post("/presets/save")
async def save_preset(body: PresetSaveRequest):
    try:
        robot_manager.save_preset(body.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"status": "saved", "name": body.name}


class PresetLoadRequest(BaseModel):
    name: str


@router.post("/presets/load")
async def load_preset(body: PresetLoadRequest):
    # 프리셋 로드는 팔마다 CAN 을 여느라 초 단위로 블로킹한다 —
    # 이벤트 루프에서 돌리면 그동안 heartbeat 이 끊겨 E-stop 이 돈다.
    import asyncio

    loop = asyncio.get_event_loop()
    data = await loop.run_in_executor(None, robot_manager.load_preset, body.name)
    if not data:
        raise HTTPException(404, "Preset not found")
    # ⚠ **프리셋 로드가 곧 세션이 기억해야 할 상태다.** 이게 없어서, 팔을 등록
    #   해제했다가 프리셋으로 되살린 뒤 게이트웨이를 재시작하면 팔이 통째로
    #   사라졌다 — 화면에는 멀쩡히 있었으므로 재시작 전까지 아무도 몰랐다.
    robot_manager.save_session()
    return data


@router.delete("/presets/{name}")
async def delete_preset(name: str):
    if not robot_manager.delete_preset(name):
        raise HTTPException(404, "Preset not found")
    return {"status": "deleted"}


# ── 파킹 위치 보정 ──

@router.post("/parking/go")
async def parking_go(body: ConnectRequest):
    """파킹 위치로 이동."""
    arm = robot_manager.arms.get(body.iface)
    if not arm or not arm.connected:
        raise HTTPException(404, "Arm not connected")
    if not arm.go_parking(_load_custom_parking(body.iface)):
        raise HTTPException(500, "Parking failed")
    return {"status": "ok"}


@router.post("/parking/torque")
async def parking_torque(body: ConnectRequest, enable: bool = True):
    """토크 ON/OFF."""
    arm = robot_manager.arms.get(body.iface)
    if not arm or not arm.connected:
        raise HTTPException(404, "Arm not connected")
    if enable:
        arm.enable_torque()
    else:
        arm.disable_torque()
    return {"status": "torque_on" if enable else "torque_off"}


@router.get("/parking/joints/{iface}")
async def parking_read_joints(iface: str):
    """현재 관절 위치 읽기 (정규화값)."""
    arm = robot_manager.arms.get(iface)
    if not arm or not arm.connected:
        raise HTTPException(404, "Arm not connected")
    joints = arm.read_joints_normalized()
    if joints is None:
        raise HTTPException(500, "Failed to read joints")
    return joints


class ParkingSaveBody(BaseModel):
    iface: str
    positions: dict[str, float]


@router.post("/parking/save")
async def parking_save(body: ParkingSaveBody):
    """현재 관절 위치를 커스텀 파킹 위치로 저장."""
    arm = robot_manager.arms.get(body.iface)
    if not arm or not arm.connected:
        raise HTTPException(404, "Arm not connected")
    _save_custom_parking(body.iface, body.positions)
    return {"status": "saved", "positions": body.positions}


@router.get("/parking/saved/{iface}")
async def parking_get_saved(iface: str):
    """저장된 커스텀 파킹 위치 조회."""
    saved = _load_custom_parking(iface)
    return {"has_custom": saved is not None, "positions": saved}


# 하위 호환: 기존 GET /api/robots → types로 리다이렉트
@router.get("")
async def list_robots_compat():
    return _discover_types()
