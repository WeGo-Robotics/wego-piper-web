"""목표 리더 — "집게를 이 자리로" 로 팔을 움직인다 (feature/llm-direct-control.md §6).

| 경로 | 하는 일 |
|---|---|
| `GET /api/leader/goal/status` | 외부 조종 문의 상태 + 도는 세션(예산·최근 호출·요약) + 방금 닫힌 세션과 그 이유 |
| `POST /api/leader/goal/start` | `{follower}` — 다른 수동 조작·녹화·추론과 배타. 실물 팔은 `PIPER_EXT_MOTION=on` 일 때만, **대기**로 열린다. `real_rules` 면 시뮬 팔도 그 규칙이다 |
| `POST /api/leader/goal/approve` | `{follower, password}` — 대기 중인 세션을 허락한다. 그 전에는 팔에 아무것도 안 나간다. `again` 이면 세 번 닿아 닫힌 뒤 다시 여는 것은 10분 안에 세 번까지 안 묻는다. **외부 API 에는 없다** |
| `POST /api/leader/goal/move` | 자세 하나 또는 `path`(넷까지). **팔이 설 때까지 기다린다.** 안 가는 목표는 200 + `ok:false` + `code` |
| `POST /api/leader/goal/step` | 조작판의 클릭 하나 — 자세 하나, **안 기다린다**. 가는 중이면 뒤에 잇고(한 걸음 치까지), 결과는 `status` 의 기록에 채워진다 |
| `POST /api/leader/goal/halt` | 그 자리에 선다. 세션은 살아 있다. **외부가 연 것도 선다** |
| `GET /api/leader/goal/axes` | 카메라 화면에서 팔의 앞·왼쪽이 어느 쪽인가 (시뮬의 고정 카메라) |
| `GET /api/leader/goal/look` | 카메라 화면과 팔 상태 |
| `GET /api/leader/goal/locate` | 받은 화면의 한 점이 팔 기준 어디인가(mm) — 높이를 주거나, 깊이로 읽거나, 두 카메라로. 카메라 자세를 아는 곳에서만 |
| `GET /api/leader/goal/views` | 그 팔에서 본 카메라들의 자세와 렌즈, 또는 지금 못 믿는 까닭 — 읽기만 하고 실물 팔도 된다 |
| `POST /api/leader/goal/stop` | 그 팔의 세션 — **외부가 연 것도 닫는다**(사람이 세우는 길) |
| `GET /api/leader/goal/journal` · `/{id}` | 지난 세션들 · 그 세션의 호출 |

외부 에이전트의 입구는 `/api/ext/v1/motion/*` 이고 문(`PIPER_EXT_MOTION`)이 따로 있다. 이쪽은 로그인 쿠키다.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.services import goal_leader as G
from app.services.goal_leader import goal_leaders

router = APIRouter(prefix="/api/leader/goal", tags=["goal-leader"])


class PoseSpec(BaseModel):
    """자세 하나. 안 준 값은 앞 자세의 것이다. mm·도, 팔 기준(x 앞·y 왼쪽·z 위), 집게 중심.
    `orient` 는 `down` 이나 `demo1`~`demo3`(그 자리에서 사람이 쓴 방향, 많이 쓴 것부터).
    `down` 에는 `yaw` 를 같이 줄 수 있다 — 아래를 본 채 그 yaw 로."""

    model_config = {"extra": "forbid"}

    x: float | None = None
    y: float | None = None
    z: float | None = None
    roll: float | None = None
    pitch: float | None = None
    yaw: float | None = None
    dx: float | None = None
    dy: float | None = None
    dz: float | None = None
    droll: float | None = None
    dpitch: float | None = None
    dyaw: float | None = None
    orient: str | None = None
    gripper: float | None = None
    #: 한 걸음 상한을 넘는 이동을 청한다 — 집게가 곧게 가지 않는다
    far: bool | None = None


class StartRequest(BaseModel):
    model_config = {"extra": "forbid"}

    follower: str
    #: 시뮬 팔을 실물 규칙으로 연다 — 대기·작은 걸음·접촉 정지
    real_rules: bool = False


class ApproveRequest(BaseModel):
    model_config = {"extra": "forbid"}

    follower: str
    password: str
    #: 이어서 허락 — 세 번 닿아 닫힌 세션을 다시 열 때 안 묻는다. 멈추거나 닫으면 끝난다
    again: bool = False


class MoveRequest(PoseSpec):
    follower: str | None = None
    path: list[PoseSpec] | None = None
    look: bool = True
    cameras: list[str] | None = None

    def specs(self) -> list[dict]:
        one = self.model_dump(exclude={"follower", "path", "look", "cameras"}, exclude_none=True)
        if self.path is None:
            return [one]
        if one:
            raise HTTPException(400, "path 를 줄 때는 자세를 그 안에만 적습니다")
        return [p.model_dump(exclude_none=True) for p in self.path]


class StepRequest(PoseSpec):
    follower: str | None = None


class StopRequest(BaseModel):
    model_config = {"extra": "forbid"}

    follower: str | None = None


# ── 두 입구(내부·외부)가 같이 쓰는 몸통 ──

async def start_session(follower: str, owner: str, real_rules: bool = False) -> dict:
    from app.services import exclusivity as ex

    ex.require_idle(ex.Activity.TELEOP, allow_self=True)
    try:
        return await asyncio.to_thread(goal_leaders.start, follower.strip(), owner, real_rules)
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


async def move_session(body: MoveRequest, owner: str) -> dict:
    specs = body.specs()
    try:
        s = goal_leaders.get(body.follower, owner)
        return await asyncio.to_thread(s.move, specs, body.look, body.cameras)
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


async def look_session(follower: str | None, cameras: str | None, long_side: int, owner: str) -> dict:
    names = [c.strip() for c in (cameras or "").split(",") if c.strip()] or None
    try:
        s = goal_leaders.get(follower, owner)
        return await asyncio.to_thread(s.look, names, max(160, min(1280, long_side)))
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


class LocateQuery(BaseModel):
    """`u`·`v` 는 마지막으로 받은 그 카메라 화면의 화소(왼쪽 위가 0,0). `z` 를 안 주면 깊이로 읽는다. `cam2`·`u2`·`v2` 를 주면 `z` 는 안 쓴다."""

    model_config = {"extra": "forbid", "allow_inf_nan": False}

    cam: str
    u: float
    v: float
    z: float | None = None
    cam2: str | None = None
    u2: float | None = None
    v2: float | None = None
    follower: str | None = None


async def locate_session(q: LocateQuery, owner: str) -> dict:
    try:
        s = goal_leaders.get(q.follower, owner)
        return await asyncio.to_thread(s.locate, **q.model_dump(exclude={"follower"}))
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


# ── 내부 ──

@router.get("/status")
async def status():
    return await asyncio.to_thread(goal_leaders.status)


@router.post("/start")
async def start(body: StartRequest):
    return await start_session(body.follower, "web", body.real_rules)


@router.post("/approve")
async def approve(body: ApproveRequest, request: Request):
    """사람의 허락. **비밀번호를 다시 받는다** — 로그인된 브라우저를 누르는 모델이 스스로 허락하지 못하게(§5-10)."""
    from app.services import auth
    from app.services import exclusivity as ex

    who = (request.client.host if request.client else "-") or "-"
    wait = auth.throttle_s(who)
    if wait > 0:
        raise HTTPException(429, f"시도가 너무 잦습니다 — {wait:.0f}초 뒤에 다시 해 주세요")
    if not await asyncio.to_thread(auth.verify, body.password, who):
        raise HTTPException(403, "비밀번호가 맞지 않습니다")       # 401 이면 화면이 로그아웃된 줄 안다
    ex.require_idle(ex.Activity.TELEOP, allow_self=True)          # 기다리는 사이 다른 것이 시작됐을 수 있다
    try:
        return await asyncio.to_thread(goal_leaders.approve, body.follower, body.again)
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


@router.post("/move")
async def move(body: MoveRequest):
    return await move_session(body, "web")


@router.post("/step")
async def step(body: StepRequest):
    spec = body.model_dump(exclude={"follower"}, exclude_none=True)
    try:
        s = goal_leaders.get(body.follower, "web")
        return await asyncio.to_thread(s.push, spec)
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


@router.post("/halt")
async def halt(body: StopRequest | None = None):
    try:
        return {"halted": await asyncio.to_thread(goal_leaders.halt, body.follower if body else None)}
    except G.GoalError as exc:
        raise HTTPException(409, str(exc))


@router.get("/axes")
async def axes(cameras: str):
    names = [c for c in cameras.split(",") if c.startswith(G.SIM_PREFIX)][:8]
    return {"axes": await asyncio.to_thread(G.camera_axes, names)}


@router.get("/views")
async def views(follower: str):
    return {"views": await asyncio.to_thread(G.camera_views, follower)}


@router.get("/look")
async def look(follower: str | None = None, cameras: str | None = None, long_side: int = 768):
    return await look_session(follower, cameras, long_side, "web")


@router.get("/locate")
async def locate(q: Annotated[LocateQuery, Query()]):
    return await locate_session(q, "web")


@router.post("/stop")
async def stop(body: StopRequest | None = None):
    """누가 열었든 닫는다. 팔로워를 비우면 전부."""
    done = await asyncio.to_thread(goal_leaders.close, body.follower if body else None, why="사람이 화면에서 닫았다")
    return {"stopped": done}


@router.get("/journal")
async def journal(limit: int = 50):
    return {"sessions": await asyncio.to_thread(G.sessions_log, max(1, min(500, limit)))}


@router.get("/journal/{sid}")
async def journal_one(sid: str):
    calls = await asyncio.to_thread(G.session_calls, sid)
    if calls is None:
        raise HTTPException(404, "그런 기록이 없습니다")
    return {"id": sid, "calls": calls}
