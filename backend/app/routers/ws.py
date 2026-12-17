import asyncio
import json
import re

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core import ws_messages as M
from app.services import inference_state, trends
from app.services.estop_bridge import estop_bridge
from app.services.process_manager import ProcessState, process_manager
from app.services.training import train_manager
from app.services.record_manager import record_manager
from app.services.policy_server_manager import policy_server_manager

router = APIRouter()

_clients: set[WebSocket] = set()

# robot_client.py 로그에서 텔레메트리 추출용 정규식
_RE_FPS = re.compile(r"Avg FPS:\s*([\d.]+)")
_RE_OBS = re.compile(r"Sent observation #(\d+)")
_RE_LOOP = re.compile(r"Control loop \(ms\):\s*([\d.]+)")
_RE_ACTION = re.compile(r"Action #(\d+) performed")

# 서버 모드 텔레메트리 상태
_server_telemetry = {"step": 0, "fps": 0.0, "inference_ms": 0.0}


async def broadcast(message: dict) -> None:
    for client in list(_clients):
        try:
            await client.send_json(message)
        except Exception:
            _clients.discard(client)

async def broadcast_job_list() -> None:
    """학습 job 목록을 민다.

    프론트가 어떤 job 을 보고 있는지 고르는 근거다. 목록이 없으면 `job_id` 를 붙여도
    프론트가 '내가 볼 job' 을 정할 수 없다 (feature/cloud-training.md 3단계).
    """
    from app.services.training.jobs import job_registry

    await broadcast({
        "type": M.JOB_LIST,
        "data": [j.to_dict() for j in job_registry.list()],
    })


async def broadcast_device_alert(added: list, cleared: list) -> None:
    """장치가 사라졌다/돌아왔다 — **전이에서만** 부른다.

    같은 사실을 2초마다 반복해 띄우면 아무도 안 읽는다. 지금 목록 전체를 함께
    싣는 이유는 화면이 배너를 갈아끼우기 쉬워서다 (`job_list` 와 같은 형태).
    """
    from app.services.device_watch import device_watch

    await broadcast({
        "type": M.DEVICE_ALERT,
        "data": {
            "alerts": device_watch.alerts(),
            "added": [a.to_dict() for a in added],
            "cleared": [a.to_dict() for a in cleared],
        },
    })


async def broadcast_cloud_orphans(orphans: list[dict]) -> None:
    """빌린 GPU 가 관리 밖에서 살아 있다 — **전이에서만** 부른다 (§6-3).

    ⚠ 화면은 이걸로 파기하지 않는다. 자동 파기는 남의 학습을 끌 수 있어서 안 한다
    (§10 결정 5) — 알리는 데까지가 서버 몫이고, 누르는 것은 사람이다.
    """
    await broadcast({"type": M.CLOUD_ORPHAN_ALERT, "data": {"orphans": orphans}})


async def broadcast_agent_chat(event: dict) -> None:
    """웹 채팅의 에이전트 턴 사건 (feature/agent-cli.md §4-6) — `turn` 으로 묶인 init·delta·text·tool_use·tool_result·result."""
    await broadcast({"type": M.AGENT_CHAT, "data": event})


async def broadcast_load_alert(alerts: list[dict]) -> None:
    """관절 과부하 — **사건마다 한 번.** 상태가 아니라 지난 일을 알린다.

    robotd 는 이걸 이미 잡아 로그에 적고 있었는데 화면까지 오는 길이 없었다
    (`app/services/load_alerts.py` 머리말).
    """
    await broadcast({"type": M.ROBOT_LOAD_ALERT, "data": {"alerts": alerts}})


def _post(coro, loop: asyncio.AbstractEventLoop) -> None:
    """`run_coroutine_threadsafe` 인데 **닫힌 루프면 버린다.** 콜백은 기동 때 그 루프에 묶이는데
    (setup_callbacks), 루프가 먼저 끝나면(종료 중, 테스트의 TestClient) 프로세스 스레드가 부른
    콜백이 "Event loop is closed" 로 터진다 — 화면에 보낼 곳이 없으니 버리는 게 맞다."""
    if loop.is_closed():
        coro.close()
        return
    asyncio.run_coroutine_threadsafe(coro, loop)


def setup_callbacks() -> None:
    """프로세스 로그·상태 → 화면 방송 + 로그 파싱(녹화 상태·텔레메트리). 게이트웨이 기동 때(main.lifespan)
    한 번, `/ws` 접속 때마다 다시 — 지금 이벤트 루프에 묶는다. 여러 번 불러도 콜백을 바꿔 끼울 뿐이다."""
    loop = asyncio.get_running_loop()

    def on_log(line: str) -> None:
        # stderr 로그: [STDERR] 접두사 제거 후 처리
        is_stderr = line.startswith("[STDERR] ")
        clean_line = line[9:] if is_stderr else line

        # 1. wrapper 텔레메트리 JSON
        if clean_line.startswith("{"):
            try:
                data = json.loads(clean_line)
                msg_type = data.get("t")
                if msg_type == "telemetry":
                    # 추이 그래프용 — 샘플러가 4초마다 마지막 값을 줍는다
                    if isinstance(data.get("fps"), (int, float)):
                        trends.note_fps(data["fps"])
                    # 지금 정책·유지 (feature/multi-policy.md) — wrapper 가 갈아끼운 뒤에야 여기 실린다
                    inference_state.note(data.get("policy"), bool(data.get("holding")))
                    _post(
                        broadcast({"type": M.TELEMETRY, "data": data}), loop
                    )
                    return
                if msg_type == "log_saved":
                    _post(
                        broadcast({"type": M.LOG_SAVED, "data": data}), loop
                    )
                    return
            except json.JSONDecodeError:
                pass

        # 2. robot_client.py 로그에서 텔레메트리 추출
        m = _RE_FPS.search(clean_line)
        if m:
            _server_telemetry["fps"] = float(m.group(1))
            trends.note_fps(_server_telemetry["fps"])

        m = _RE_OBS.search(clean_line)
        if m:
            _server_telemetry["step"] = int(m.group(1))

        m = _RE_LOOP.search(clean_line)
        if m:
            _server_telemetry["inference_ms"] = float(m.group(1))

        # FPS가 파싱되면 텔레메트리 브로드캐스트
        if _RE_FPS.search(clean_line) or _RE_OBS.search(clean_line):
            telemetry = {
                "t": "telemetry",
                "step": _server_telemetry["step"],
                "fps": _server_telemetry["fps"],
                "inference_ms": _server_telemetry["inference_ms"],
                "joints": [],
                "action": [],
                "task": "",
            }
            _post(
                broadcast({"type": M.TELEMETRY, "data": telemetry}), loop
            )

        # 3. 일반 로그로 전송 (접두사 없이)
        _post(
            broadcast({"type": M.LOG, "data": clean_line}), loop
        )

    def on_state_change(state: ProcessState) -> None:
        # estopd 가 죽일 PID 를 갱신한다 (추론 프로세스가 뜨고 질 때마다)
        estop_bridge.sync_activities()
        _post(
            broadcast({"type": M.STATE, "data": state.value}), loop
        )

    process_manager.set_log_callback(on_log)
    process_manager.set_state_callback(on_state_change)

    # ── 학습 콜백 ──
    # 학습 메시지는 **누구 것인지 밝힌다.** 단일 job 가정으로 두면 클라우드 job 2개가
    # 서로의 상태를 덮어쓴다 (feature/cloud-training.md 3단계).
    # 로컬도 `job_id="local"` 이라 프론트는 원격과 같은 코드로 처리한다.
    def on_train_log(line: str) -> None:
        _post(
            broadcast({"type": M.TRAIN_LOG, "job_id": train_manager.job_id, "data": line}),
            loop,
        )

    def on_train_state(state: ProcessState) -> None:
        _post(
            broadcast({
                "type": M.TRAIN_STATE,
                "job_id": train_manager.job_id,
                "data": state.value,
            }),
            loop,
        )
        # 상태가 바뀌면 목록도 바뀐다 — 프론트가 따로 폴링하지 않게 같이 밀어준다.
        _post(broadcast_job_list(), loop)

    def on_train_metrics(metrics: dict) -> None:
        _post(
            broadcast({
                "type": M.TRAIN_METRICS,
                "job_id": train_manager.job_id,
                "data": metrics,
            }),
            loop,
        )

    train_manager.set_log_callback(on_train_log)
    train_manager.set_state_callback(on_train_state)
    train_manager.set_metrics_callback(on_train_metrics)

    # ── 녹화 콜백 ──
    def on_record_log(line: str) -> None:
        _post(
            broadcast({"type": M.RECORD_LOG, "data": line}), loop
        )

    def on_record_state(state: ProcessState) -> None:
        estop_bridge.sync_activities()
        _post(
            broadcast({"type": M.RECORD_STATE, "data": state.value}), loop
        )

    def on_record_status(status: dict) -> None:
        _post(
            broadcast({"type": M.RECORD_STATUS, "data": status}), loop
        )

    record_manager.set_log_callback(on_record_log)
    record_manager.set_state_callback(on_record_state)
    record_manager.set_status_callback(on_record_status)

    # ── 정책 서버 콜백 ──
    def on_ps_log(line: str) -> None:
        _post(
            broadcast({"type": M.PS_LOG, "data": line}), loop
        )

    def on_ps_state(state: ProcessState) -> None:
        _post(
            broadcast({"type": M.PS_STATE, "data": state.value}), loop
        )

    policy_server_manager.pm.set_log_callback(on_ps_log)
    policy_server_manager.pm.set_state_callback(on_ps_state)

    # ── 플러그인 콜백 (feature/plugins.md §8-1) ──
    from app.services.plugins import registry as _plugins

    def on_plugin_log(name: str, line: str) -> None:
        _post(
            broadcast({"type": M.PLUGIN_LOG, "name": name, "data": line}), loop
        )

    def on_plugin_state(name: str, state: ProcessState) -> None:
        _post(
            broadcast({"type": M.PLUGIN_STATE, "name": name, "data": state.value}), loop
        )

    _plugins.set_log_callback(on_plugin_log)
    _plugins.set_state_callback(on_plugin_state)

    # ── 데이터셋 업로드 콜백 ──
    from app.routers.datasets import _upload_pm

    def on_upload_log(line: str) -> None:
        _post(
            broadcast({"type": M.UPLOAD_LOG, "data": line}), loop
        )

    def on_upload_state(state: ProcessState) -> None:
        _post(
            broadcast({"type": M.UPLOAD_STATE, "data": state.value}), loop
        )

    _upload_pm.set_log_callback(on_upload_log)
    _upload_pm.set_state_callback(on_upload_state)


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    setup_callbacks()
    process_manager.ensure_log_reader()

    await ws.accept()
    _clients.add(ws)
    await ws.send_json({"type": M.STATE, "data": process_manager.state.value})
    await ws.send_json({
        "type": M.TRAIN_STATE,
        "job_id": train_manager.job_id,
        "data": train_manager.state.value,
    })
    await ws.send_json({"type": M.RECORD_STATE, "data": record_manager.state.value})
    # 재접속한 브라우저가 곧바로 job 목록을 갖도록 (새로고침해도 학습이 보인다)
    from app.services.training.jobs import job_registry
    await ws.send_json({
        "type": M.JOB_LIST,
        "data": [j.to_dict() for j in job_registry.list()],
    })

    try:
        while True:
            data = await ws.receive_json()
            if data.get("type") == "ping":
                await ws.send_json({"type": M.PONG})
            elif data.get("type") == M.HEARTBEAT:
                # ⚠ **응답하지 않는다.** heartbeat 는 살아 있다는 신호지 질문이
                #   아니고, 이 소켓은 로그를 밀어내느라 이미 바쁘다.
                #   HTTP 경로(`routers/estop.py`)와 **같은 브리지**로 들어간다 —
                #   두 경로가 각자 세면 순번 추적이 갈린다.
                estop_bridge.heartbeat(data)
    except WebSocketDisconnect:
        pass
    finally:
        _clients.discard(ws)
