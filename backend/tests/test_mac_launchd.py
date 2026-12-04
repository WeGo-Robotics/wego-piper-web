"""macOS launchd 유닛(deploy/mac/launchd) — 설치 전에 잡을 수 있는 것은 여기서 잡는다 (feature/mac-host.md §4-5).

1. 전부 올바른 plist 다 — XML 주석 안의 `--` 하나로도 깨진다(camerad 에 실제로 있었다, Mac 의 plutil 은 넘어갔다)
2. 누가 어떤 사용자로 어디서 도는가 — root 는 rsd·RAM 디스크뿐, 카메라는 로그인 세션, 나머지는 사용자 LaunchDaemon
3. 게이트웨이는 로봇·카메라 전송 shm 을 **환경변수로** 박는다 — backend/.env 로 바꿀 수 없게(안전 필터·카메라 공유)
4. 자리(@@X@@)는 load-daemon.sh 가 채우는 모양만 쓴다
5. 제거기(piper-uninstall-mac.sh)가 유닛을 하나도 빠뜨리지 않는다
"""
import plistlib
import re
from pathlib import Path

import pytest

LAUNCHD = Path(__file__).resolve().parents[2] / "deploy" / "mac" / "launchd"
PLISTS = sorted(LAUNCHD.glob("*.plist"))


def _load(name: str) -> dict:
    return plistlib.loads((LAUNCHD / f"{name}.plist").read_bytes())


@pytest.mark.parametrize("path", PLISTS, ids=lambda p: p.stem)
def test_every_unit_is_a_valid_plist_labelled_by_its_file(path):
    d = plistlib.loads(path.read_bytes())
    assert d["Label"] == path.stem
    slots = set(re.findall(r"@@([A-Z_]+)@@", path.read_text()))
    assert slots <= {"USER", "PYTHON", "REPO", "SHM_DIR", "LOG_DIR", "VALKEY", "APP"}, slots


def test_who_runs_where():
    root = {"com.wego.piper.rsd", "com.wego.piper.shm"}
    as_user = {"com.wego.piper.gateway", "com.wego.piper.robotd", "com.wego.piper.estopd", "com.wego.piper.valkey"}
    names = {p.stem for p in PLISTS}
    assert root | as_user | {"com.wego.piper.camerad"} == names, "새 유닛이 생겼다 — 누가 어디서 도는지 여기 적는다"
    for n in root:
        assert "UserName" not in _load(n), f"{n} 은 root 여야 한다"
    for n in as_user:
        assert _load(n)["UserName"] == "@@USER@@", f"{n} 이 root 로 돈다"
    cam = _load("com.wego.piper.camerad")
    assert cam["LimitLoadToSessionType"] == "Aqua" and "UserName" not in cam, "카메라 권한은 로그인 세션에서만 받는다"
    assert cam["ProgramArguments"][0].startswith("@@APP@@/"), "camerad 는 권한 실행기의 자식이어야 한다"


def test_gateway_pins_the_safety_transports_in_its_environment():
    env = _load("com.wego.piper.gateway")["EnvironmentVariables"]
    assert env["PIPER_ROBOT_TRANSPORT"] == "shm", "direct 면 LeRobot 이 CAN 을 직접 열어 안전 필터가 빠진다"
    assert env["PIPER_CAMERA_TRANSPORT"] == "shm"
    assert env["PIPER_PROCESS_RUNNER"] == "local", "Mac 엔 systemd-run 이 없다"
    assert env["PIPER_SHM_DIR"] == "@@SHM_DIR@@", "녹화·추론 자식이 물려받아야 한다"
    assert env["PIPER_FRONTEND_DIST"] == "@@REPO@@/frontend/dist"


@pytest.mark.parametrize("name", ["gateway", "robotd", "estopd", "rsd", "camerad"])
def test_daemons_find_the_bus_and_the_ram_disk(name):
    env = _load(f"com.wego.piper.{name}")["EnvironmentVariables"]
    assert env["PIPER_REDIS_URL"] == "redis://127.0.0.1:6379/0"
    assert env["PIPER_SHM_DIR"] == "@@SHM_DIR@@"


def test_the_uninstaller_takes_down_every_unit():
    """유닛을 하나 더하고 제거기에 안 적으면, 지운 줄 알았던 데몬이 부팅마다 되살아난다."""
    src = (LAUNCHD.parent / "piper-uninstall-mac.sh").read_text()
    loop = re.search(r"^for d in ([a-z ]+); do$", src, re.M)
    assert loop, "부팅 데몬을 내리는 줄을 못 찾았다"
    system = {f"com.wego.piper.{d}" for d in loop.group(1).split()}
    agents = set(re.findall(r"gui/\$\(id -u\)/(com\.wego\.piper\.[a-z]+)", src))
    assert system | agents == {p.stem for p in PLISTS}


def test_root_python_never_writes_bytecode_into_the_users_tree():
    """root 데몬이 사용자 소유의 환경·저장소에 __pycache__ 를 만들면 사용자가 못 지운다 — 제거기가 거기서 멈췄다(2026-12-04)."""
    for p in PLISTS:
        d = plistlib.loads(p.read_bytes())
        if "UserName" in d or "LimitLoadToSessionType" in d:
            continue                       # 사용자로 돈다
        if "python" in d["ProgramArguments"][0].lower() or "@@PYTHON@@" in d["ProgramArguments"][0]:
            assert d["EnvironmentVariables"].get("PYTHONDONTWRITEBYTECODE") == "1", p.stem
