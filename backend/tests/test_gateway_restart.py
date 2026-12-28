"""[게이트웨이 재시작]이 정말 고치나 — 컨테이너 배포에서는 컨테이너째 다시 떠야 한다.

.117 에서 버스가 끊기고(12-08) GPU 를 잃었을 때(12-15) 이 버튼은 프로세스만 갈아입어 아무것도 못 고쳤다.
"""

import asyncio
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from app.routers import system
from app.services import device_watch as W
from app.services import exclusivity as ex
from app.services import resources, units
from app.services.exclusivity import Activity
from app.services.training import train_manager

_REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def died(monkeypatch):
    """진짜로 꺼지지 않게 — 무엇을 하려 했는지만 적는다."""
    calls = []
    monkeypatch.setattr(system.os, "_exit", lambda code: calls.append(("exit", code)))
    monkeypatch.setattr(system.os, "execv", lambda exe, argv: calls.append(("execv", argv)))
    monkeypatch.setattr(ex, "running", lambda: [])
    return calls


def _press():
    async def go():
        out = await system.restart_gateway()
        await asyncio.sleep(0.7)
        return out

    return asyncio.run(go())


def test_the_promise_and_the_restart_policy_stay_together():
    """약속만 남고 정책이 빠지면 버튼을 누른 게이트웨이가 꺼진 채로 남는다."""
    backend = yaml.safe_load((_REPO / "docker-compose.yml").read_text())["services"]["backend"]
    assert "PIPER_GATEWAY_RESPAWN=container" in backend["environment"]
    assert backend["restart"] in ("unless-stopped", "always")     # on-failure 는 정상 종료(0)를 안 살린다


def test_a_container_goes_down_so_docker_brings_up_a_new_one(died, monkeypatch):
    monkeypatch.setenv("PIPER_GATEWAY_RESPAWN", "container")
    assert _press()["mode"] == "container" and died == [("exit", 0)]


def test_without_the_promise_it_never_just_dies(died, monkeypatch):
    """소스 실행·옛 compose — 되살려 줄 사람이 있는지 모르면 예전처럼 갈아입는다."""
    monkeypatch.delenv("PIPER_GATEWAY_RESPAWN", raising=False)
    assert _press()["mode"] == "exec" and [c[0] for c in died] == ["execv"]


def test_work_inside_the_container_is_not_killed_by_surprise(died, monkeypatch):
    monkeypatch.setenv("PIPER_GATEWAY_RESPAWN", "container")
    monkeypatch.setattr(ex, "running", lambda: [Activity.PLUGIN, Activity.TELEOP])
    with pytest.raises(HTTPException) as e:
        _press()
    assert e.value.status_code == 409 and "플러그인, 수동 조작" in e.value.detail and died == []


def test_remote_training_does_not_block(died, monkeypatch):
    """다른 기계에서 돌고 다시 뜬 뒤 재부착된다."""
    monkeypatch.setenv("PIPER_GATEWAY_RESPAWN", "container")
    monkeypatch.setattr(ex, "running", lambda: [Activity.TRAINING])
    monkeypatch.setattr(train_manager.runner, "occupies_local_gpu", False, raising=False)
    assert _press()["mode"] == "container"
    monkeypatch.setattr(train_manager.runner, "occupies_local_gpu", True, raising=False)
    with pytest.raises(HTTPException):
        _press()


def test_the_alert_offers_the_button_only_where_it_works(monkeypatch):
    monkeypatch.setenv("PIPER_GATEWAY_RESPAWN", "container")
    for a in (W._bus_down(True), W._gpu_down("lost", "x")):
        assert a.to_dict()["action"] == "restart_gateway" and "docker" not in a.text
    # Redis 자체가 죽었거나 드라이버 고장이면 다시 떠도 안 풀린다
    assert W._bus_down(False).action is None and W._gpu_down("error", "x").action is None
    monkeypatch.delenv("PIPER_GATEWAY_RESPAWN")
    for a in (W._bus_down(True), W._gpu_down("lost", "x")):
        assert a.action is None and "docker restart piper-web-backend" in a.text


def test_gpu_state_does_not_claim_what_it_has_not_seen(monkeypatch):
    for k, v in (("_gpu_fault", None), ("_gpu_fails", 0), ("_gpu_last", "unknown")):
        monkeypatch.setattr(resources, k, v)
    assert resources.gpu_state() == "unknown"
    resources._note_gpu(0, "")
    assert resources.gpu_state() == "ok"
    monkeypatch.setattr(resources.os, "open", lambda *a: (_ for _ in ()).throw(PermissionError(1, "no")))
    resources._note_gpu(255, "NVML")
    assert resources.gpu_state() == "unknown"
    resources._note_gpu(255, "NVML")
    assert resources.gpu_state() == "lost"

    def missing(*a, **k):
        raise FileNotFoundError

    resources._note_gpu(0, "")
    monkeypatch.setattr(resources.subprocess, "run", missing)
    assert resources.gpus() == [] and resources.gpu_state() == "none"


def test_restart_state_tells_a_new_process_from_the_old_one(monkeypatch):
    from app.services.estop_bridge import estop_bridge

    monkeypatch.setattr(estop_bridge, "probe", lambda: False)
    s = asyncio.run(system.restart_state())
    assert s["started"] == units._STARTED and s["bus"] is False and set(s) == {"started", "mode", "bus", "gpu"}
