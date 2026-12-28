"""Hermes tools for an approved test machine. Hermes chooses each step, and the gateway checks it.

This plugin knows no address, certificate or token of a machine. Its own token reaches the JARVIS gateway only, and
the gateway decides about machine, rights, approval, limits and open questions. No other model is involved.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Literal
from urllib.parse import quote

from hermes_sdk import Plugin, SetupContext, ToolCall, ToolError

plugin = Plugin()
_services = None


@plugin.setup
def setup(ctx: SetupContext) -> None:
    global _services
    _services = ctx.services


def _call(ctx: ToolCall, path: str, body: dict | None = None, seconds: int = 700):
    url = _services.secrets.get("JARVIS_GATEWAY_URL") if _services else None
    token = _services.secrets.get("JARVIS_TOOL_TOKEN") if _services else None
    if not url or not token:
        return ToolError("JARVIS is not configured in this Hermes home", {"reason": "not_configured"})
    if body is not None:
        body = {"session_id": ctx.conversation_id or ctx.session_id, "alt_session_id": ctx.session_id, **body}
    request = urllib.request.Request(  # noqa: S310 - the URL comes from this home's own .env
        f"{url.rstrip('/')}/api/v1/hermes/computers{path}",
        method="GET" if body is None else "POST",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=seconds) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("detail")
        except ValueError:
            detail = None
        return ToolError(str(detail or f"JARVIS answered HTTP {exc.code}"), {"status": exc.code})
    except OSError as exc:
        # The gateway may have passed the step on. It keeps the record, so nothing is repeated from here.
        return ToolError(
            f"No answer from the JARVIS gateway: {exc}. Do not repeat this step.", {"reason": "unknown"}
        )


def _operate(ctx: ToolCall, job_id: str, name: str, **arguments: object):
    given = {k: v for k, v in arguments.items() if v is not None}
    return _call(ctx, f"/jobs/{quote(job_id, safe='')}/operations", {"operation": name, "arguments": given})


@plugin.tool(toolset="jarvis", summary="List test computers")
def jarvis_computer_list(ctx: ToolCall) -> dict:
    """List the computers approved for this context, with their capabilities and work folder."""
    return _call(ctx, "")


@plugin.tool(toolset="jarvis", summary="Ask for a computer session")
def jarvis_computer_start(
    ctx: ToolCall,
    computer: str,
    title: str,
    goal: str,
    capabilities: list[Literal["see", "control", "browser", "files", "terminal"]],
    result_file: str,
    must_contain: list[str],
) -> dict:
    """Ask the person for one session on an approved test computer.

    Use it only when the work needs that computer's screen, browser or files. Your own tools are better for
    everything else. Ask for as few capabilities as possible. `result_file` is a file in the computer's work folder
    that will exist when the work is done, and `must_contain` lists exact texts that prove its content: JARVIS checks
    both itself. The answer is `awaiting_approval`. Then stop and tell the person. When the person has approved,
    you get a message that opens the session.
    """
    return _call(
        ctx,
        f"/{quote(computer, safe='')}/jobs",
        {
            "title": title,
            "goal": goal,
            "capabilities": capabilities,
            "result_file": result_file,
            "must_contain": must_contain,
        },
        20,
    )


@plugin.tool(toolset="jarvis", summary="Read windows on the computer")
def jarvis_computer_look(ctx: ToolCall, job_id: str, root_id: str = "", query: str = "") -> dict:
    """List the windows, or with `root_id` read one window's controls. `query` searches in that window.

    The answer has a `state_id` and a `ref` for each control. Both are valid for a few seconds only.
    """
    if not root_id:
        return _operate(ctx, job_id, "windows")
    return _operate(ctx, job_id, "look", root_id=root_id, query=query)


@plugin.tool(toolset="jarvis", summary="Use a control in a window")
def jarvis_computer_act(
    ctx: ToolCall,
    job_id: str,
    state_id: str,
    ref: str,
    action: Literal["press", "invoke", "focus", "select", "set_text"],
    text: str | None = None,
) -> dict:
    """Do one action that the control lists in its `actions`. Only `set_text` takes `text`, and replaces the content."""
    return _operate(ctx, job_id, "act", state_id=state_id, ref=ref, action=action, text=text)


@plugin.tool(toolset="jarvis", summary="Use the computer's browser")
def jarvis_computer_browser(
    ctx: ToolCall,
    job_id: str,
    step: Literal["open", "look", "click", "type", "choose", "scroll"],
    url: str | None = None,
    index: int | None = None,
    text: str | None = None,
    option: str | None = None,
    down: int | None = None,
) -> dict:
    """Do one step in the browser of the computer.

    open: `url`. look: page text and numbered elements. click: `index`. type: `index` and `text`.
    choose: `index` and the number of the `option`. scroll: `down` in pixels. Numbers change with the page, so
    look again after each step that changes it.
    """
    return _operate(ctx, job_id, f"browser_{step}", url=url, index=index, text=text, option=option, down=down)


@plugin.tool(toolset="jarvis", summary="Read or write a file on the computer")
def jarvis_computer_file(ctx: ToolCall, job_id: str, path: str, text: str | None = None) -> dict:
    """Read a text file in the computer's work folder, or replace its content when `text` is given."""
    if text is None:
        return _operate(ctx, job_id, "read_file", path=path)
    return _operate(ctx, job_id, "write_file", path=path, text=text)


@plugin.tool(toolset="jarvis", summary="Run a command on the computer")
def jarvis_computer_terminal(ctx: ToolCall, job_id: str, command: str, seconds: int = 60) -> dict:
    """Run one command on the computer, in its work folder. The person may have to allow each command first."""
    return _operate(ctx, job_id, "terminal", command=command, seconds=seconds)


@plugin.tool(toolset="jarvis", summary="Settle an unknown outcome")
def jarvis_computer_reconcile(
    ctx: ToolCall,
    job_id: str,
    operation: str,
    finding: Literal["applied", "not_applied", "partly_applied"],
    seen: str,
) -> dict:
    """Record what the computer shows about a step whose outcome was unknown.

    Look at the computer first. `seen` says what you saw there. Until then no other change is accepted.
    """
    body = {"operation": operation, "finding": finding, "note": seen}
    return _call(ctx, f"/jobs/{quote(job_id, safe='')}/reconcile", body)


@plugin.tool(toolset="jarvis", summary="Have the result checked")
def jarvis_computer_finish(ctx: ToolCall, job_id: str) -> dict:
    """Let JARVIS read the result file itself and close the session. Only `verified: true` means that it is done."""
    return _call(ctx, f"/jobs/{quote(job_id, safe='')}/finish", {})
