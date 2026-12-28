"""Hermes tools that hand development work to the JARVIS gateway.

The gateway owns every guarantee: which projects are approved, whether a job needs the person's
approval, and that one request creates one job. This plugin only forwards calls. Its token cannot
approve anything and reaches the projects of this Hermes home's context only.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import quote

from hermes_sdk import Plugin, SetupContext, ToolCall, ToolError

plugin = Plugin()
_services = None


@plugin.setup
def setup(ctx: SetupContext) -> None:
    global _services
    _services = ctx.services


def _call(method: str, path: str, body: dict | None = None):
    url = _services.secrets.get("JARVIS_GATEWAY_URL") if _services else None
    token = _services.secrets.get("JARVIS_TOOL_TOKEN") if _services else None
    if not url or not token:
        return ToolError("JARVIS is not configured in this Hermes home", {"reason": "not_configured"})
    request = urllib.request.Request(  # noqa: S310 - the URL comes from this home's own .env
        f"{url.rstrip('/')}/api/v1/hermes{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=20) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("detail")
        except ValueError:
            detail = None
        return ToolError(str(detail or f"JARVIS answered HTTP {exc.code}"), {"status": exc.code})
    except OSError as exc:
        return ToolError(f"The JARVIS gateway cannot be reached: {exc}", {"reason": "unreachable"})


@plugin.tool(toolset="jarvis", summary="List approved projects")
def jarvis_list_projects() -> dict:
    """List the projects approved for this context, with their repository, tests and approval rule."""
    return _call("GET", "/projects")


@plugin.tool(toolset="jarvis", summary="Start a development job")
def jarvis_start_job(
    ctx: ToolCall,
    project: str,
    title: str,
    instructions: str,
    worker: str = "",
    reviewer: str = "",
    reason: str = "",
) -> dict:
    """Start one durable background development job in an approved project.

    Use it when the person asks for code to be written, changed or fixed. A coding worker implements
    the instructions in an isolated clone, then JARVIS runs the project's tests itself and has the
    change reviewed. Put everything the worker needs into `instructions`: the goal, constraints and
    acceptance criteria, because it does not see this chat. `worker` is one of the project's `workers`:
    `hermes` is you in a separate session with a shell, good for small and medium changes and for work
    that needs trying things out. `claude-code` is a specialist without a shell, good for larger or difficult
    changes. A worker that the person names always wins. If JARVIS refuses it, tell the person and do not
    choose another one. Without a wish pick the simplest one that does the work well, and say why in `reason`
    in one short sentence. Leave it empty for the project's default. Name a `reviewer` only if the person
    asked for a review. claude-code cannot run commands. So describe the wanted behaviour and tests, and do not ask it to run tests, reproduce
    a failure, commit, or report command output: JARVIS runs the tests on the result. `project` is a slug from
    jarvis_list_projects. The answer has a job ID and a state. `awaiting_approval` means nothing runs
    until the person approves it. Never say that the work is finished when this returns.
    """
    return _call(
        "POST",
        "/jobs",
        {
            "session_id": ctx.conversation_id or ctx.session_id,
            "alt_session_id": ctx.session_id,
            "project": project,
            "title": title,
            "instructions": instructions,
            "worker": worker,
            "reviewer": reviewer,
            "reason": reason,
        },
    )


@plugin.tool(toolset="jarvis", summary="Work in the background")
def jarvis_start_task(ctx: ToolCall, title: str, instructions: str) -> dict:
    """Put longer work of your own into the background, such as research with a written result.

    A separate session of you does it with the web, file and terminal tools, in the folder of this
    conversation. Use it for work of more than a few minutes, or when the person wants to go on talking.
    Do short work directly instead. It cannot see this chat, so put everything it needs into `instructions`.
    It is no way into an approved project: use jarvis_start_job for that. Never say that it is finished
    when this returns.
    """
    return _call(
        "POST",
        "/tasks",
        {
            "session_id": ctx.conversation_id or ctx.session_id,
            "alt_session_id": ctx.session_id,
            "title": title,
            "instructions": instructions,
        },
    )


@plugin.tool(toolset="jarvis", summary="Check development jobs")
def jarvis_job_status(job_id: str = "") -> dict:
    """Read the recorded state, evidence and result of one job, or of the latest jobs without an ID."""
    return _call("GET", f"/jobs/{quote(job_id, safe='')}" if job_id else "/jobs")


@plugin.tool(toolset="jarvis", summary="Steer a running job")
def jarvis_steer_job(job_id: str, guidance: str) -> dict:
    """Pass the person's extra guidance to a job that is still being implemented."""
    return _call("POST", f"/jobs/{quote(job_id, safe='')}/steer", {"text": guidance})


@plugin.tool(toolset="jarvis", summary="Cancel a job")
def jarvis_cancel_job(job_id: str) -> dict:
    """Cancel a job. Only call this when the person asked to stop that job."""
    return _call("POST", f"/jobs/{quote(job_id, safe='')}/cancel", {})
