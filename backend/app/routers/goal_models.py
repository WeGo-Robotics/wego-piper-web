"""길 모델 API — 굽기 · 기록 · 확인 · 쓰는 것 바꾸기 (feature/ai-ik-solver.md §5-6). 팔을 움직이지 않는다."""

import asyncio
import functools

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services import goal_models as GM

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
