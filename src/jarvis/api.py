"""The client API. Web, a native iPhone app and desktop clients all use these same routes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import HERMES_VERSION, __version__
from .app import Jarvis
from .computer.operations import Refused
from .config import LOOPBACK, Client, Context, Project
from .hermes import HermesError
from .store import FINAL_JOB_STATES, Conflict, NotFound, Subscription, fingerprint
from .voice.mock import MockVoiceProvider
from .voice.session import VoiceSession

log = logging.getLogger("jarvis.api")

COOKIE = "jarvis_session"
LOGIN_SECONDS = 30 * 24 * 3600
KEEPALIVE = 15
Key = Field(min_length=8, max_length=128, pattern=r"^[\x21-\x7e]+$")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LoginBody(Body):
    token: str = Field(min_length=20, max_length=200)


class ConversationBody(Body):
    context: str
    project: str | None = None
    title: str = Field(default="", max_length=120)


class MessageBody(Body):
    text: str = Field(min_length=1, max_length=50_000)
    key: str = Key


class TextBody(Body):
    text: str = Field(min_length=1, max_length=10_000)


class JobBody(Body):
    project: str
    title: str = Field(min_length=1, max_length=120)
    instructions: str = Field(min_length=1, max_length=50_000)
    key: str = Key
    worker: str | None = None
    reviewer: str | None = None
    conversation_id: str | None = None


class TaskBody(Body):
    context: str
    title: str = Field(min_length=1, max_length=120)
    instructions: str = Field(min_length=1, max_length=50_000)
    key: str = Key
    conversation_id: str | None = None


class RetryBody(Body):
    key: str = Key


class DecisionBody(Body):
    approve: bool


class HermesTaskBody(Body):
    session_id: str = Field(max_length=200)
    alt_session_id: str = Field(default="", max_length=200)
    title: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=50_000)


class HermesJobBody(Body):
    session_id: str = Field(max_length=200)
    alt_session_id: str = Field(default="", max_length=200)
    project: str
    title: str = Field(min_length=1, max_length=300)
    instructions: str = Field(min_length=1, max_length=50_000)
    worker: str = Field(default="", max_length=40)
    reviewer: str = Field(default="", max_length=40)
    reason: str = Field(default="", max_length=1000)


class HermesBody(Body):
    session_id: str = Field(max_length=200)
    alt_session_id: str = Field(default="", max_length=200)


class ComputerJobBody(HermesBody):
    title: str = Field(min_length=1, max_length=300)
    goal: str = Field(min_length=1, max_length=8000)
    capabilities: list[str] = Field(min_length=1, max_length=10)
    result_file: str = Field(min_length=1, max_length=500)
    must_contain: list[str] = Field(min_length=1, max_length=20)


class OperationBody(HermesBody):
    # Typed text and file content must arrive exactly as Hermes wrote it.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    operation: str = Field(max_length=60)
    arguments: dict = {}


class ReconcileBody(HermesBody):
    operation: str = Field(max_length=60)
    finding: Literal["applied", "not_applied", "partly_applied"]
    note: str = Field(min_length=1, max_length=2000)


@dataclass(frozen=True)
class Caller:
    client: Client
    via_cookie: bool


def _jarvis(request: Request) -> Jarvis:
    return request.app.state.jarvis


def _bearer(value: str | None) -> str | None:
    return value[7:].strip() if value and value[:7].lower() == "bearer " else None


def _same_origin(origin: str | None, host: str | None) -> bool:
    return bool(origin and host and urlsplit(origin).netloc.lower() == host.lower())


def _identify(jarvis: Jarvis, authorization: str | None, cookie: str | None) -> Caller | None:
    if token := _bearer(authorization):
        client = jarvis.config.client_for_token(token)
        return Caller(client, False) if client else None
    if cookie and (name := jarvis.store.login_client(cookie)):
        client = next((c for c in jarvis.config.clients if c.name == name), None)
        return Caller(client, True) if client else None
    return None


def caller(request: Request, authorization: str | None = Header(default=None)) -> Caller:
    found = _identify(_jarvis(request), authorization, request.cookies.get(COOKIE))
    if found is None:
        raise HTTPException(401, "Sign in with a client token")
    if (
        found.via_cookie
        and request.method not in ("GET", "HEAD")
        and not _same_origin(request.headers.get("origin"), request.headers.get("host"))
    ):
        raise HTTPException(403, "This request came from another site")
    return found


def hermes_context(request: Request, authorization: str | None = Header(default=None)) -> Context:
    token = _bearer(authorization)
    context = _jarvis(request).config.context_for_hermes_token(token) if token else None
    if context is None:
        raise HTTPException(401, "Unknown Hermes tool token")
    return context


# A record of another context answers "not found", so its existence is not revealed.


def _conversation(jarvis: Jarvis, who: Caller, cid: str) -> dict:
    row = jarvis.store.conversation(cid)
    if row["context"] not in who.client.contexts:
        raise NotFound("Conversation not found")
    return row


def _message(jarvis: Jarvis, who: Caller, mid: str) -> dict:
    row = jarvis.store.message(mid)
    _conversation(jarvis, who, row["conversation_id"])
    return row


def _job(jarvis: Jarvis, contexts, jid: str) -> dict:
    row = jarvis.store.job(jid)
    if row["context"] not in contexts:
        raise NotFound("Job not found")
    return row


def _project(jarvis: Jarvis, contexts, slug: str) -> Project:
    project = jarvis.config.projects.get(slug)
    if project is None or project.context not in contexts:
        raise NotFound(f"There is no approved project {slug!r} here")
    return project


def message_view(row: dict) -> dict:
    keys = (
        "id",
        "conversation_id",
        "kind",
        "source",
        "state",
        "reply",
        "error",
        "usage",
        "heard_text",
        "job_id",
        "created_at",
        "updated_at",
    )
    return {**{k: row[k] for k in keys}, "text": row["text"] if row["kind"] == "user" else ""}


def job_view(jarvis: Jarvis, row: dict) -> dict:
    keys = (
        "id",
        "context",
        "project",
        "conversation_id",
        "title",
        "instructions",
        "worker",
        "reviewer",
        "source",
        "state",
        "outcome",
        "attempt",
        "fix_round",
        "cancel_requested",
        "base_commit",
        "result_commit",
        "branch",
        "tests_passed",
        "review_verdict",
        "summary",
        "kanban_id",
        "kanban_synced",
        "created_at",
        "updated_at",
        "finished_at",
    )
    view = {k: row[k] for k in keys}
    view["tests_passed"] = None if row["tests_passed"] is None else bool(row["tests_passed"])
    view["cancel_requested"] = bool(row["cancel_requested"])
    view["simulated"] = row["worker"] == "simulated"
    view["verdict"] = (row["evaluation"] or {}).get("verdict")
    return view


def evidence_view(row: dict, *, full: bool = False) -> dict:
    view = {
        k: row[k]
        for k in (
            "id",
            "job_id",
            "attempt",
            "kind",
            "title",
            "command",
            "exit_code",
            "commit_ref",
            "meta",
            "created_at",
        )
    }
    view["content" if full else "preview"] = row["content"] if full else row["content"][-600:]
    return view


def project_view(project: Project, workers: tuple[str, ...] = ()) -> dict:
    return {
        "slug": project.slug,
        "name": project.name,
        "context": project.context,
        "description": project.description,
        "repo": project.repo.name,
        "base": project.base,
        "test_command": list(project.test_command),
        "worker": project.worker,
        "workers": list(workers),
        "reviewer": project.reviewer or None,
        "approval": project.approval,
        "node": project.node,
    }


router = APIRouter(prefix="/api/v1")
Who = Depends(caller)


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response) -> dict:
    if not _same_origin(request.headers.get("origin"), request.headers.get("host")):
        raise HTTPException(403, "This request came from another site")
    jarvis = _jarvis(request)
    client = jarvis.config.client_for_token(body.token)
    if client is None:
        await asyncio.sleep(0.5)
        raise HTTPException(401, "This token is not valid")
    response.set_cookie(
        COOKIE,
        jarvis.store.create_login(client.name, LOGIN_SECONDS),
        max_age=LOGIN_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        path="/api/",
    )
    return {"client": client.name}


@router.post("/logout")
async def logout(request: Request, response: Response, who: Caller = Who) -> dict:
    if token := request.cookies.get(COOKIE):
        _jarvis(request).store.delete_login(token)
    response.delete_cookie(COOKIE, path="/api/")
    return {"client": who.client.name}


@router.get("/me")
async def me(request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    return {
        "client": who.client.name,
        "version": __version__,
        "cursor": jarvis.store.last_event_id(),
        "contexts": [
            {"name": c.name, "label": c.label}
            for c in jarvis.config.contexts.values()
            if c.name in who.client.contexts
        ],
    }


@router.get("/status")
async def status(request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    names = [name for name in jarvis.config.contexts if name in who.client.contexts]
    states = await asyncio.gather(*(jarvis.hermes_status(name) for name in names))
    return {
        "hermes": dict(zip(names, states, strict=True)),
        "hermes_expected": HERMES_VERSION,
        "workers": await jarvis.worker_status(),
        "voice": jarvis.voice_status(),
        "usage": _usage(jarvis, names),
    }


def _usage(jarvis: Jarvis, names: list[str]) -> dict:
    total = {
        "messages": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "worker_runs": 0,
        "worker_cost_estimate_usd": 0.0,  # the part that a subscription covers is only an estimate of its value
        "worker_api_cost_usd": 0.0,
        "by_provider": {},  # which account really answered, as Hermes reports it
    }

    def book(runtime: dict | None, usage: dict | None) -> None:
        name = (runtime or {}).get("provider") or "unknown"
        entry = total["by_provider"].setdefault(name, {"runs": 0, "input_tokens": 0, "output_tokens": 0})
        entry["runs"] += 1
        for key in ("input_tokens", "output_tokens"):
            entry[key] += (usage or {}).get(key) or 0

    marks = ",".join("?" * len(names))
    for row in jarvis.store.all(
        "SELECT m.usage, m.runtime FROM messages m JOIN conversations c ON c.id=m.conversation_id"  # noqa: S608
        f" WHERE c.context IN ({marks}) AND m.usage IS NOT NULL",
        *names,
    ):
        total["messages"] += 1
        book(row["runtime"], row["usage"])
        total["input_tokens"] += row["usage"].get("input_tokens") or 0
        total["output_tokens"] += row["usage"].get("output_tokens") or 0
    for row in jarvis.store.all(
        "SELECT e.meta FROM evidence e JOIN jobs j ON j.id=e.job_id"  # noqa: S608
        f" WHERE j.context IN ({marks}) AND e.kind='worker_log'",
        *names,
    ):
        if not row["meta"].get("simulated"):
            total["worker_runs"] += 1
            paid = (
                "worker_api_cost_usd" if row["meta"].get("billing") == "api" else "worker_cost_estimate_usd"
            )
            total[paid] += row["meta"].get("cost_estimate_usd") or 0
            if "runtime" in row["meta"]:
                book(row["meta"]["runtime"], row["meta"].get("usage"))
    return total


@router.get("/projects")
async def projects(request: Request, who: Caller = Who) -> list[dict]:
    return [
        project_view(p, _jarvis(request).config.routes(p))
        for p in _jarvis(request).config.projects.values()
        if p.context in who.client.contexts
    ]


@router.get("/conversations")
async def conversations(request: Request, who: Caller = Who) -> list[dict]:
    names = sorted(who.client.contexts)
    marks = ",".join("?" * len(names))
    return _jarvis(request).store.all(
        "SELECT id, context, project, title, created_at, updated_at FROM conversations"  # noqa: S608
        f" WHERE context IN ({marks}) ORDER BY updated_at DESC LIMIT 200",
        *names,
    )


@router.post("/conversations", status_code=201)
async def new_conversation(body: ConversationBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    if body.context not in who.client.contexts:
        raise NotFound("Context not found")
    if body.project:
        _project(jarvis, {body.context}, body.project)
    return jarvis.store.create_conversation(body.context, body.title, body.project)


@router.get("/conversations/{cid}")
async def conversation(cid: str, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    row = _conversation(jarvis, who, cid)
    cursor = jarvis.store.last_event_id()
    messages = jarvis.store.all(
        "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at, rowid", cid
    )
    jobs = jarvis.store.all("SELECT * FROM jobs WHERE conversation_id=? ORDER BY created_at, rowid", cid)
    return {
        **{k: row[k] for k in ("id", "context", "project", "title", "created_at", "updated_at")},
        "messages": [message_view(m) for m in messages],
        "jobs": [job_view(jarvis, j) for j in jobs],
        "cursor": cursor,
    }


@router.post("/conversations/{cid}/messages", status_code=202)
async def send_message(cid: str, body: MessageBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    message, created = jarvis.chat.send(_conversation(jarvis, who, cid), body.text, f"client:{body.key}")
    return {**message_view(message), "duplicate": not created}


@router.post("/messages/{mid}/stop")
async def stop_message(mid: str, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    return message_view(await jarvis.chat.stop(_message(jarvis, who, mid)))


@router.post("/messages/{mid}/steer")
async def steer_message(mid: str, body: TextBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    return message_view(await jarvis.chat.steer(_message(jarvis, who, mid), body.text))


@router.get("/jobs")
async def jobs(request: Request, project: str | None = None, who: Caller = Who) -> list[dict]:
    jarvis = _jarvis(request)
    return [job_view(jarvis, j) for j in jarvis.store.jobs(who.client.contexts, project=project)]


@router.post("/jobs", status_code=202)
async def start_job(body: JobBody, request: Request, who: Caller = Who) -> dict:
    """A job that the person starts directly. Sending it is the approval."""
    jarvis = _jarvis(request)
    project = _project(jarvis, who.client.contexts, body.project)
    if body.conversation_id:
        conv = _conversation(jarvis, who, body.conversation_id)
        if conv["context"] != project.context:
            raise Conflict("The conversation and the project belong to different contexts")
    with jarvis.store.tx():
        cid = body.conversation_id
        known = jarvis.store.one(
            "SELECT conversation_id FROM jobs WHERE context=? AND dedupe_key=?",
            project.context,
            f"client:{body.key}",
        )
        if known:
            cid = known["conversation_id"]
        if cid is None:
            cid = jarvis.store.create_conversation(project.context, body.title, project.slug)["id"]
        job, created = jarvis.engine.submit(
            project,
            title=body.title,
            instructions=body.instructions,
            source=f"client:{who.client.name}",
            dedupe_key=f"client:{body.key}",
            conversation_id=cid,
            worker=body.worker,
            reviewer=body.reviewer,
            authorized=True,
        )
    return {**job_view(jarvis, job), "duplicate": not created}


@router.post("/tasks", status_code=202)
async def create_task(body: TaskBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    if body.context not in who.client.contexts:
        raise NotFound("Context not found")
    with jarvis.store.tx():
        known = jarvis.store.one(
            "SELECT conversation_id FROM jobs WHERE context=? AND dedupe_key=?",
            body.context,
            f"client:{body.key}",
        )
        cid = known["conversation_id"] if known else body.conversation_id
        if cid is None:
            cid = jarvis.store.create_conversation(body.context, body.title, None)["id"]
        elif jarvis.store.conversation(cid)["context"] != body.context:
            raise NotFound("Conversation not found")
        job, created = jarvis.engine.submit_task(
            runner="hermes-task",
            context=body.context,
            project=f"task:{cid}",
            title=body.title,
            instructions=body.instructions,
            source=f"client:{who.client.name}",
            dedupe_key=f"client:{body.key}",
            conversation_id=cid,
            authorized=True,
        )
    return {**job_view(jarvis, job), "duplicate": not created}


@router.get("/jobs/{jid}")
async def job(jid: str, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    row = _job(jarvis, who.client.contexts, jid)
    events = jarvis.store.all(
        "SELECT id, kind, data, created_at FROM events WHERE job_id=? ORDER BY id DESC LIMIT 300", jid
    )
    return {
        **job_view(jarvis, row),
        "evidence": [evidence_view(e) for e in jarvis.store.evidence(jid)],
        "events": events[::-1],
    }


@router.post("/jobs/{jid}/cancel")
async def cancel_job(jid: str, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    _job(jarvis, who.client.contexts, jid)
    return job_view(jarvis, jarvis.engine.cancel(jid))


@router.post("/jobs/{jid}/steer", status_code=202)
async def steer_job(jid: str, body: TextBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    _job(jarvis, who.client.contexts, jid)
    return {"steer_id": jarvis.store.add_steer(jid, body.text)}


@router.post("/jobs/{jid}/retry", status_code=202)
async def retry_job(jid: str, body: RetryBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    _job(jarvis, who.client.contexts, jid)
    new, created = jarvis.engine.retry(jid, f"client:{body.key}")
    return {**job_view(jarvis, new), "duplicate": not created}


@router.get("/evidence/{eid}")
async def evidence(eid: str, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    row = jarvis.store.one("SELECT * FROM evidence WHERE id=?", eid)
    if row is None:
        raise NotFound("Evidence not found")
    _job(jarvis, who.client.contexts, row["job_id"])
    return evidence_view(row, full=True)


@router.get("/evidence/{eid}/image")
async def evidence_image(eid: str, request: Request, who: Caller = Who) -> FileResponse:
    jarvis = _jarvis(request)
    row = jarvis.store.one("SELECT * FROM evidence WHERE id=?", eid)
    if row is None:
        raise NotFound("Evidence not found")
    _job(jarvis, who.client.contexts, row["job_id"])
    return FileResponse(jarvis.computer.picture(row), media_type="image/png")


@router.get("/computers")
async def computers(request: Request, who: Caller = Who) -> list[dict]:
    jarvis = _jarvis(request)
    return [
        {**jarvis.computer.view(t), "context": t.context}
        for t in jarvis.config.targets.values()
        if t.context in who.client.contexts
    ]


@router.post("/computers/{slug}/rebuilt")
async def computer_rebuilt(slug: str, request: Request, who: Caller = Who) -> dict:
    """The person says that the machine was thrown away and started fresh, so old open questions are void."""
    jarvis = _jarvis(request)
    target = jarvis.config.targets.get(slug)
    if target is None or target.context not in who.client.contexts:
        raise NotFound("Computer not found")
    return {"settled": jarvis.computer.forget(slug)}


@router.get("/approvals")
async def approvals(request: Request, who: Caller = Who) -> list[dict]:
    return _jarvis(request).store.approvals(who.client.contexts)


@router.post("/approvals/{aid}")
async def decide(aid: str, body: DecisionBody, request: Request, who: Caller = Who) -> dict:
    jarvis = _jarvis(request)
    row = jarvis.store.approval(aid)
    if row["context"] not in who.client.contexts:
        raise NotFound("Approval not found")
    if row["state"] != "pending":
        raise Conflict(f"Already {row['state']}")
    if row["kind"] == "job":
        jarvis.engine.decide(row, body.approve, who.client.name)
    elif row["kind"] == "computer_op":
        jarvis.computer.decide(row, body.approve, who.client.name)
    else:
        await jarvis.chat.answer_approval(row, body.approve)
        jarvis.store.settle_approval(aid, "approved" if body.approve else "declined", who.client.name)
    return jarvis.store.approval(aid)


@router.get("/events")
async def events(
    request: Request,
    after: int | None = None,
    who: Caller = Who,
    last_event_id: str | None = Header(default=None),
) -> StreamingResponse:
    """All changes in the caller's contexts. ``after`` or ``Last-Event-ID`` replays what was missed."""
    store = _jarvis(request).store
    contexts = who.client.contexts
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    subscription = Subscription(store, lambda e: e["context"] in contexts)
    cursor = store.last_event_id() if start is None else start

    def frame(event: dict) -> str:
        head = f"id: {event['id']}\n" if event["id"] is not None else ""
        return f"{head}data: {json.dumps(event)}\n\n"

    async def stream():
        nonlocal cursor
        try:
            yield ": connected\n\n"
            while batch := store.events_after(cursor, contexts):
                for event in batch:
                    cursor = event["id"]
                    yield frame(event)
            while True:
                try:
                    event = await subscription.get(KEEPALIVE)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event is None:
                    return
                if event["id"] is not None:
                    if event["id"] <= cursor:
                        continue
                    cursor = event["id"]
                yield frame(event)
        finally:
            subscription.close()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.websocket("/voice")
async def voice(socket: WebSocket, conversation_id: str) -> None:
    """A call in one conversation: binary frames are 24 kHz PCM16 audio, text frames are JSON events."""
    jarvis: Jarvis = socket.app.state.jarvis
    who = _identify(jarvis, socket.headers.get("authorization"), socket.cookies.get(COOKIE))
    if who is None or (
        who.via_cookie and not _same_origin(socket.headers.get("origin"), socket.headers.get("host"))
    ):
        await socket.close(4401)
        return
    try:
        conv = _conversation(jarvis, who, conversation_id)
    except NotFound:
        await socket.close(4404)
        return
    await socket.accept()
    lock = asyncio.Lock()

    async def send(item: dict | bytes) -> None:
        async with lock:
            await (socket.send_bytes(item) if isinstance(item, bytes) else socket.send_json(item))

    session = VoiceSession(
        store=jarvis.store,
        chat=jarvis.chat,
        engine=jarvis.engine,
        conversation=conv,
        client=who.client.name,
        language=jarvis.config.voice.language,
        provider_factory=jarvis.voice_provider,
        send=send,
    )

    async def receive() -> None:
        while True:
            frame = await socket.receive()
            if frame["type"] == "websocket.disconnect":
                return
            if frame.get("bytes"):
                await session.audio(frame["bytes"][:131_072])
            elif frame.get("text"):
                with contextlib.suppress(ValueError, AttributeError):
                    message = json.loads(frame["text"])
                    if message.get("type") == "mock.turn" and isinstance(session.provider, MockVoiceProvider):
                        session.provider.say(str(message.get("text", ""))[:5000])

    tasks = [asyncio.create_task(session.run()), asyncio.create_task(receive())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if (exc := task.exception()) and not isinstance(exc, (WebSocketDisconnect, RuntimeError)):
                log.error("A voice call failed", exc_info=exc)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with contextlib.suppress(RuntimeError):
            await socket.close()


# -- tools for Hermes. This token cannot approve, retry or read conversations. ------------------------------

tools = APIRouter(prefix="/api/v1/hermes")
Ctx = Depends(hermes_context)


def tool_view(jarvis: Jarvis, row: dict, *, detail: bool = False) -> dict:
    keys = (
        "id",
        "project",
        "title",
        "state",
        "outcome",
        "result_commit",
        "branch",
        "review_verdict",
        "simulated",
        "tests_passed",
    )
    view = {k: v for k, v in job_view(jarvis, row).items() if k in keys}
    if detail:
        view["evidence"] = [
            {
                "kind": e["kind"],
                "title": e["title"],
                "command": e["command"],
                "exit_code": e["exit_code"],
                "output_end": e["content"][-1500:] if e["kind"] == "tests" else None,
            }
            for e in jarvis.store.evidence(row["id"])
            if e["kind"] != "worker_log"
        ]
    return view


@tools.get("/projects")
async def tool_projects(request: Request, context: Context = Ctx) -> dict:
    return {
        "projects": [
            project_view(p, _jarvis(request).config.routes(p))
            for p in _jarvis(request).config.projects.values()
            if p.context == context.name
        ]
    }


@tools.post("/jobs", status_code=202)
async def tool_start(body: HermesJobBody, request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    project = _project(jarvis, {context.name}, body.project)
    found = jarvis.store.active_user_message(body.session_id) or jarvis.store.active_user_message(
        body.alt_session_id
    )
    if found is None or found[0]["context"] != context.name:
        raise HTTPException(403, "Jobs can only be started while answering a request from the person")
    conv, message = found
    # One request plus the same work is one job, however often the model or the network repeats the call.
    key = f"hermes:{message['id']}:{fingerprint(project.slug, body.instructions)[:32]}"
    row, created = jarvis.engine.submit(
        project,
        title=body.title,
        instructions=body.instructions,
        source="hermes",
        worker=body.worker or None,
        reviewer=body.reviewer or None,
        reason=body.reason,
        dedupe_key=key,
        conversation_id=conv["id"],
        authorized=False,
    )
    return {**tool_view(jarvis, row), "duplicate": not created}


@tools.post("/tasks", status_code=202)
async def tool_task(body: HermesTaskBody, request: Request, context: Context = Ctx) -> dict:
    """Hermes puts work of its own into the background. It gets no rights that it does not have in the chat."""
    jarvis = _jarvis(request)
    found = jarvis.store.active_user_message(body.session_id) or jarvis.store.active_user_message(
        body.alt_session_id
    )
    if found is None or found[0]["context"] != context.name:
        raise HTTPException(403, "Tasks can only be started while answering a request from the person")
    conv, message = found
    row, created = jarvis.engine.submit_task(
        runner="hermes-task",
        context=context.name,
        project=f"task:{conv['id']}",
        title=body.title,
        instructions=body.instructions,
        source="hermes",
        dedupe_key=f"hermes:{message['id']}:{fingerprint('task', body.instructions)[:32]}",
        conversation_id=conv["id"],
        authorized=True,
    )
    return {**tool_view(jarvis, row), "duplicate": not created}


@tools.get("/jobs")
async def tool_jobs(request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    return {"jobs": [tool_view(jarvis, j) for j in jarvis.store.jobs([context.name], limit=10)]}


@tools.get("/jobs/{jid}")
async def tool_job(jid: str, request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    return tool_view(jarvis, _job(jarvis, {context.name}, jid), detail=True)


@tools.post("/jobs/{jid}/steer", status_code=202)
async def tool_steer(jid: str, body: TextBody, request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    _job(jarvis, {context.name}, jid)
    return {"steer_id": jarvis.store.add_steer(jid, body.text), "state": "accepted"}


@tools.post("/jobs/{jid}/cancel")
async def tool_cancel(jid: str, request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    row = _job(jarvis, {context.name}, jid)
    if row["state"] not in FINAL_JOB_STATES:
        row = jarvis.engine.cancel(jid)
    return tool_view(jarvis, row)


def _asking(jarvis: Jarvis, context: Context, body: HermesBody) -> list[dict]:
    """The conversations of this context that the calling Hermes session belongs to."""
    rows = [
        jarvis.store.one("SELECT * FROM conversations WHERE session_id=? AND context=?", sid, context.name)
        for sid in (body.session_id, body.alt_session_id)
        if sid
    ]
    return [row for row in rows if row]


@tools.get("/computers")
async def tool_computers(request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    return {
        "computers": [
            jarvis.computer.view(t) for t in jarvis.config.targets.values() if t.context == context.name
        ]
    }


@tools.post("/computers/{slug}/jobs", status_code=202)
async def tool_computer_start(
    slug: str, body: ComputerJobBody, request: Request, context: Context = Ctx
) -> dict:
    jarvis = _jarvis(request)
    target = jarvis.computer.target(context.name, slug)
    found = jarvis.store.active_user_message(body.session_id) or jarvis.store.active_user_message(
        body.alt_session_id
    )
    if found is None or found[0]["context"] != context.name:
        raise HTTPException(403, "A session can only be requested while answering the person")
    row, created = jarvis.computer.request(
        target,
        title=body.title,
        goal=body.goal,
        capabilities=body.capabilities,
        artifact=body.result_file,
        contains=body.must_contain,
        conversation=found[0],
        message=found[1],
    )
    return {"id": row["id"], "state": row["state"], "duplicate": not created}


@tools.post("/computers/jobs/{jid}/operations")
async def tool_computer_operation(
    jid: str, body: OperationBody, request: Request, context: Context = Ctx
) -> dict:
    jarvis = _jarvis(request)
    session = jarvis.computer.session(context.name, jid, {c["id"] for c in _asking(jarvis, context, body)})
    return await jarvis.computer.operate(session, body.operation, body.arguments)


@tools.post("/computers/jobs/{jid}/reconcile")
async def tool_computer_reconcile(
    jid: str, body: ReconcileBody, request: Request, context: Context = Ctx
) -> dict:
    jarvis = _jarvis(request)
    session = jarvis.computer.session(context.name, jid, {c["id"] for c in _asking(jarvis, context, body)})
    return await jarvis.computer.reconcile(session, body.operation, body.finding, body.note)


@tools.post("/computers/jobs/{jid}/finish")
async def tool_computer_finish(jid: str, body: HermesBody, request: Request, context: Context = Ctx) -> dict:
    jarvis = _jarvis(request)
    session = jarvis.computer.session(context.name, jid, {c["id"] for c in _asking(jarvis, context, body)})
    return await jarvis.computer.finish(session)


def create_app(jarvis: Jarvis) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await jarvis.start()
        yield
        await jarvis.close()

    app = FastAPI(
        title="JARVIS gateway",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/v1/openapi.json",
    )
    app.state.jarvis = jarvis

    def problem(status: int):
        async def handler(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status)

        return handler

    app.add_exception_handler(NotFound, problem(404))
    app.add_exception_handler(Conflict, problem(409))
    app.add_exception_handler(Refused, problem(403))
    app.add_exception_handler(HermesError, problem(502))

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        response.headers.setdefault(
            "Cache-Control", "no-store" if request.url.path.startswith("/api/") else "no-cache"
        )
        return response

    # Only known host names are served, which stops a hostile site from rebinding its name to this machine.
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=[*(LOOPBACK - {"::1"}), "[::1]", *jarvis.config.allowed_hosts]
    )
    app.include_router(router)
    app.include_router(tools)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True), name="web")
    return app
