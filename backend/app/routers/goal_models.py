"""길 모델 API — 굽기 · 기록 · 확인 · 쓰는 것 바꾸기 (feature/ai-ik-solver.md §5-6).

`/sim/*` 만 팔을 움직인다. 시뮬 팔이다 — 실물 팔이 길을 걷는 입구는 여기 없다.
"""

import asyncio
import functools
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import goal_models as GM
from app.services import goal_sim as GS
from app.services import goal_trial as GT

router = APIRouter(prefix="/api/goal-models", tags=["goal-models"])


def _wrap(fn):
    @functools.wraps(fn)
    async def inner(*a, **kw):
        try:
            return await fn(*a, **kw)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except PermissionError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
    return inner


class BakeRequest(BaseModel):
    name: str = ""
    datasets: list[str]


class EditRequest(BaseModel):
    name: str | None = None
    # `note` 는 번역기가 시스템 문장으로 옮기는 키다 — 사람이 쓴 글을 담지 않는다
    memo: str | None = None


class CheckRequest(BaseModel):
    key: str
    done: bool = True


class FrameRef(BaseModel):
    dataset: str
    episode: int
    frame: int
    #: 양팔 데이터셋만 — `left` · `right`
    side: str = ""


class Pose(BaseModel):
    """말단(link6) 자세. mm · 도, 팔 기준."""
    x: float
    y: float
    z: float
    rx: float
    ry: float
    rz: float


class Start(BaseModel):
    kind: Literal["park", "arm", "frame"] = "park"
    arm: str = ""
    frame: FrameRef | None = None


class Target(BaseModel):
    kind: Literal["pose", "frame"]
    pose: Pose | None = None
    frame: FrameRef | None = None


class PlanRequest(BaseModel):
    model: str
    start: Start
    target: Target

    def ends(self) -> tuple[dict, dict]:
        for x in (self.start, self.target):
            if x.kind != "park" and not getattr(x, x.kind):
                raise ValueError("출발이나 목표가 비어 있습니다")
        return self.start.model_dump(), self.target.model_dump()


class SimRequest(BaseModel):
    kind: Literal["walk", "pick"]
    model: str
    start: Start | None = None
    target: Target | None = None
    rounds: int = 20


@router.get("")
async def list_models():
    """기록 목록과 릴리스에 실려 온 기본. `current` 는 고른 것, `using` 은 실제로 쓰는 것(고른 것을 못 쓰면 기본)."""
    return await asyncio.to_thread(GM.listing)


@router.post("")
@_wrap
async def start_bake(body: BakeRequest):
    """굽기 시작. GPU 를 쓰므로 학습 · 추론 · 검출 학습 · 가중치 평가가 돌면 409."""
    return {"id": await GM.start(body.name, body.datasets)}


@router.get("/datasets")
async def bake_datasets():
    """배울 수 있는 데이터셋. `skip` 이 있으면 화면이 처음부터 꺼 둔다."""
    items = [{k: v for k, v in c.items() if k not in ("path", "print")} for c in await asyncio.to_thread(GM.candidates)]
    return {"items": items, "min_frames": GM.MIN_FRAMES, "min_episodes": GM.MIN_EPISODES}


# ── 시험 창 — `/{rid}` 보다 앞에 있어야 한다 ──


@router.get("/arms")
async def trial_arms():
    """지금 자세를 출발로 쓸 수 있는 팔. 읽기만 하므로 실물도 나온다."""
    return {"items": await asyncio.to_thread(GT.arms)}


@router.get("/episodes")
@_wrap
async def trial_episodes(dataset: str):
    """프레임 고르기 — 팔 이름과 에피소드마다의 길이."""
    return await asyncio.to_thread(GT.episodes, dataset)


@router.post("/plan")
@_wrap
async def plan(body: PlanRequest):
    """길을 내 본다. 팔을 움직이지 않는다. 보는 모델 · 쓰는 중인 모델 · 관절 직선 · 시연을 같이 준다."""
    return await asyncio.to_thread(GT.plan, body.model, *body.ends())


@router.get("/sim")
async def sim_status():
    return await asyncio.to_thread(GS.goal_sim.status)


@router.post("/sim/start")
@_wrap
async def sim_start(body: SimRequest):
    """가상환경에서 걷기(`walk`) · 집어 옮기기(`pick`). 시뮬 팔만 움직인다."""
    start = target = None
    if body.kind == "walk":
        if not body.start or not body.target:
            raise ValueError("출발이나 목표가 비어 있습니다")
        start, target = PlanRequest(model=body.model, start=body.start, target=body.target).ends()
    return await asyncio.to_thread(GS.goal_sim.start, body.kind, body.model, start, target, body.rounds)


@router.post("/sim/stop")
async def sim_stop():
    return await asyncio.to_thread(GS.goal_sim.stop)


@router.get("/{rid}/cases")
@_wrap
async def trial_cases(rid: str):
    """견줄 목표 열과 관절 직선으로 물러선 이동들. 기록마다 한 번 뽑는다 — 처음에는 몇 초 걸린다."""
    return await asyncio.to_thread(GT.cases, rid)


@router.get("/{rid}/trials")
@_wrap
async def trial_history(rid: str):
    return await asyncio.to_thread(GS.history, rid)


@router.get("/{rid}")
@_wrap
async def get_model(rid: str):
    return await asyncio.to_thread(GM.detail, rid)


@router.put("/{rid}")
@_wrap
async def edit_model(rid: str, body: EditRequest):
    GM.edit(rid, body.name, body.memo)
    return {"ok": True}


@router.delete("/{rid}")
@_wrap
async def delete_model(rid: str):
    """버리기. 쓰는 중 · 굽는 중 · 기본은 409."""
    GM.delete(rid)
    return {"ok": True}


@router.get("/{rid}/curve")
@_wrap
async def bake_curve(rid: str):
    return {"points": GM.curve(rid)}


@router.get("/{rid}/log")
@_wrap
async def bake_log(rid: str):
    return {"lines": GM.log_tail(rid)}


@router.post("/{rid}/stop")
@_wrap
async def stop_bake(rid: str):
    await GM.stop(rid)
    return {"ok": True}


@router.post("/{rid}/checks")
@_wrap
async def set_check(rid: str, body: CheckRequest):
    GM.check(rid, body.key, body.done)
    return {"ok": True}


@router.post("/{rid}/use")
@_wrap
async def use_model(rid: str):
    """쓰기로 바꾸기. 확인이 덜 찼거나 낡았으면 409. `default` 로 부르면 실려 온 것으로 되돌린다."""
    await asyncio.to_thread(GM.use, rid)
    return {"ok": True}
