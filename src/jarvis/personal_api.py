"""Routes for what is personal: memory and follow-ups. The person's clients may read and change them.

Hermes itself has only the small second router: it may ask whether it answers the person right now, and it may
agree on follow-ups. It has no way to these routes for memory.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .api import Body, Caller, Ctx, Who, _jarvis
from .config import Context
from .followups import Refused
from .memory import MemoryRefused
from .store import NotFound

router = APIRouter(prefix="/api/v1")
STATUS = {"missing": 404, "changed": 409, "too_long": 422, "invalid": 422, "unavailable": 503}


class MemoryBody(Body):
    context: str
    text: str = Field(min_length=1, max_length=2000)


def _allowed(who: Caller, context: str) -> str:
    if context not in who.client.contexts:
        raise NotFound("Context not found")
    return context


async def _memory(request: Request, who: Caller, context: str, **what) -> dict:
    name = _allowed(who, context)
    try:
        return {"context": name, **await _jarvis(request).memory.ask(name, **what)}
    except MemoryRefused as exc:
        raise HTTPException(STATUS.get(exc.code, 422), str(exc)) from exc


@router.get("/memory")
async def memory(request: Request, context: str, who: Caller = Who) -> dict:
    return await _memory(request, who, context, do="list")


@router.patch("/memory/{entry}")
async def edit_memory(entry: str, body: MemoryBody, request: Request, who: Caller = Who) -> dict:
    return await _memory(request, who, body.context, do="edit", id=entry, text=body.text)


@router.delete("/memory/{entry}")
async def delete_memory(entry: str, request: Request, context: str, who: Caller = Who) -> dict:
    return await _memory(request, who, context, do="delete", id=entry)


@router.get("/follow-ups")
async def follow_ups(request: Request, context: str, who: Caller = Who) -> list[dict]:
    return await _jarvis(request).follow_ups.list(_allowed(who, context))


@router.delete("/follow-ups/{fid}", status_code=204)
async def remove_follow_up(fid: str, request: Request, context: str, who: Caller = Who) -> None:
    await _jarvis(request).follow_ups.remove(_allowed(who, context), fid)


# -- for Hermes -------------------------------------------------------------------------------------------

tools = APIRouter(prefix="/api/v1/hermes")


class AnsweringBody(Body):
    session_ids: list[str] = Field(max_length=4)


class FollowUpBody(Body):
    session_id: str = Field(max_length=200)
    alt_session_id: str = Field(default="", max_length=200)
    when: str = Field(max_length=60)
    text: str = Field(min_length=1, max_length=1000)
    times: int = 0


def _live(request: Request, context: Context, *sessions: str) -> tuple[dict, dict] | None:
    """The person's own message that Hermes answers in one of these sessions right now."""
    for session in sessions:
        found = _jarvis(request).store.active_user_message(session)
        if found and found[0]["context"] == context.name:
            return found
    return None


@tools.post("/answering")
async def answering(body: AnsweringBody, request: Request, context: Context = Ctx) -> dict:
    return {"answering": _live(request, context, *body.session_ids) is not None}


def _now() -> str:
    return datetime.now().astimezone().strftime("%A, %Y-%m-%d %H:%M %z")


@tools.get("/follow-ups")
async def tool_follow_ups(request: Request, context: Context = Ctx) -> dict:
    return {"now": _now(), "follow_ups": await _jarvis(request).follow_ups.list(context.name)}


@tools.post("/follow-ups", status_code=201)
async def tool_add_follow_up(body: FollowUpBody, request: Request, context: Context = Ctx) -> dict:
    found = _live(request, context, body.session_id, body.alt_session_id)
    if found is None:
        raise HTTPException(403, "A follow-up can only be agreed on while you answer the person")
    try:
        added = await _jarvis(request).follow_ups.add(
            *found, when=body.when, text=body.text, times=body.times
        )
    except Refused as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"now": _now(), **added}


@tools.delete("/follow-ups/{fid}")
async def tool_remove_follow_up(fid: str, request: Request, context: Context = Ctx) -> dict:
    await _jarvis(request).follow_ups.remove(context.name, fid)
    return {"removed": fid}
