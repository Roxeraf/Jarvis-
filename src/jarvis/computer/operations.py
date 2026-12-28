"""The complete list of what Hermes can do on a target machine. Anything that is not here does not exist.

Each operation names its capability, whether it can change the machine, and one documented NOCA route. NOCA's
raw routes, coordinates, clipboard, downloads and debug pages are not passed on.
"""

from __future__ import annotations

import asyncio
import base64
import posixpath
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..config import Target
from .noca import NocaClient, NocaError

TEXT = 20_000
KEY = r"^[A-Za-z0-9_]{1,20}$"


class Refused(Exception):
    """JARVIS did not pass the operation on. The machine was not touched."""


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Nothing(Arguments):
    pass


class Window(Arguments):
    root_id: str = Field(min_length=1, max_length=256)
    query: str = Field(default="", max_length=200)


class DesktopAction(Arguments):
    state_id: str = Field(min_length=1, max_length=256)
    action: Literal["press", "invoke", "focus", "select", "set_text"]
    ref: str = Field(min_length=1, max_length=512)
    text: str | None = Field(default=None, max_length=TEXT)


class Address(Arguments):
    url: str = Field(max_length=2000)

    @field_validator("url")
    @classmethod
    def web_only(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("only http and https addresses are allowed")
        return value


class Element(Arguments):
    index: int = Field(ge=0, le=100_000)


class ElementText(Element):
    text: str = Field(max_length=TEXT)


class ElementOption(Element):
    option: str = Field(pattern=r"^\d{1,5}$")


class Scroll(Arguments):
    down: int = Field(default=500, ge=-5000, le=5000)


class FilePath(Arguments):
    path: str = Field(min_length=1, max_length=1000)


class FileText(FilePath):
    text: str = Field(max_length=200_000)


class Command(Arguments):
    command: str = Field(min_length=1, max_length=8000)
    seconds: int = Field(default=60, ge=1, le=300)


@dataclass
class Call:
    """One operation on its way to the machine."""

    id: str
    target: Target
    client: NocaClient
    browser: str | None  # NOCA's browser session, opened by JARVIS for this job
    stop: asyncio.Event
    note: Callable[[str], None]


@dataclass(frozen=True)
class Operation:
    capability: str
    changes: bool
    arguments: type[Arguments]
    run: Callable[[Call, Any], Awaitable[dict]]
    title: str


def inside(target: Target, path: str) -> str:
    """A path in the target's work folder. This is a rule of the file tools; a terminal is not bound by it."""
    full = posixpath.normpath(posixpath.join(target.folder, path))
    if full != target.folder and not full.startswith(target.folder + "/"):
        raise Refused(f"File tools work only in {target.folder}")
    return full


# -- desktop ---------------------------------------------------------------------------------------------


async def _windows(call: Call, args: Nothing) -> dict:
    answer = await call.client.call("computer", "GET", "/accessibility/windows")
    keep = ("root_id", "title", "app_name", "active")
    # A window is listed once per way to reach it. Only the accessibility one has controls with names.
    roots = [r for r in answer["data"]["roots"] if "semantic_observe" in r["capabilities"]]
    return {"windows": [{k: r[k] for k in keep if k in r} for r in roots][:40]}


def _node(node: dict) -> dict:
    out = {"ref": node.get("ref"), "role": node.get("role"), "actions": node.get("actions")}
    for name in ("name", "value", "text"):
        field = node.get(name) or {}
        text = str(field.get("value") or "").replace("\ufffc", "").strip()  # U+FFFC stands for a child
        if field.get("status") == "present" and text and text not in out.values():
            out[name] = text[:2000]
    if node.get("protected"):
        out["protected"] = True
    return out


async def _look(call: Call, args: Window) -> dict:
    body = {
        "scope": {"type": "root", "root_id": args.root_id},
        "view": "actionable",
        "retain": True,
        "max_nodes": 1000,
        "max_depth": 25,
    }
    state = (await call.client.call("computer", "POST", "/accessibility/snapshot", body=body))["data"][
        "state"
    ]
    state_id = state["header"]["state_id"]
    if not args.query:
        nodes = [n for n in map(_node, state["outline"]) if n["actions"] or len(n) > 3]
        return {"state_id": state_id, "elements": nodes[:150], "left_out": max(0, len(nodes) - 150)}
    found = await call.client.call(
        "computer",
        "POST",
        "/accessibility/search",
        body={"state_id": state_id, "query": args.query, "limit": 50},
    )
    return {"state_id": state_id, "elements": [_node(m["node"]) for m in found["data"]["matches"]]}


async def _act(call: Call, args: DesktopAction) -> dict:
    action: dict = {"action": args.action, "target": {"ref": args.ref}}
    if (args.action == "set_text") != (args.text is not None):
        raise Refused("set_text needs `text`, and no other action takes it")
    if args.text is not None:
        action["text"] = args.text
    body = {"state_id": args.state_id, "idempotency_key": call.id, "deadline_ms": 30_000, "actions": [action]}
    data = (await call.client.call("computer", "POST", "/actions", body=body, limit=60))["data"]
    result = data["results"][0]
    status, cleanup = result["execution"]["status"], result["cleanup"]["status"]
    if status in ("refused", "not_dispatched", "not_run"):
        error = result.get("error") or {}
        raise NocaError(f"The machine refused the action: {error.get('message') or status}", uncertain=False)
    if status != "dispatched" or cleanup not in ("not_needed", "completed"):
        raise NocaError(f"The action ended as {status}, its cleanup as {cleanup}", uncertain=True)
    return {"done": "sent to the application. Look again to see its effect."}


async def screenshot(call: Call) -> bytes:
    """A picture of the first display, for the person. Hermes gets the text of a window instead."""
    screen = (await call.client.call("computer", "GET", "/screenshot/screen"))["data"]
    display = screen["displays"][0]["display_id"]
    answer = await call.client.call("computer", "GET", "/screenshot/", params={"display_id": display})
    return base64.b64decode(answer["data"]["state"]["image"]["base64"], validate=True)


# -- browser ---------------------------------------------------------------------------------------------


async def _page(call: Call, path: str, limit: float = 60, **fields: Any) -> dict:
    return await call.client.call(
        "browser", "POST", path, body={"session_id": call.browser, **fields}, limit=limit
    )


async def _open(call: Call, args: Address) -> dict:
    return {"done": str((await _page(call, "/navigation/go_to_url", 90, url=args.url)).get("result"))[:600]}


async def _state(call: Call, args: Nothing) -> dict:
    state = (await _page(call, "/state/get_current_state", 90))["result"]
    return {
        "url": state.get("url"),
        "title": state.get("title"),
        "elements": str(state.get("interactive_elements"))[:TEXT],
    }


async def _click(call: Call, args: Element) -> dict:
    return {
        "done": str((await _page(call, "/interaction/click_element", index=args.index)).get("result"))[:600]
    }


async def _type(call: Call, args: ElementText) -> dict:
    answer = await _page(call, "/interaction/input_text", index=args.index, text=args.text)
    return {"done": str(answer.get("result"))[:600]}


async def _choose(call: Call, args: ElementOption) -> dict:
    answer = await _page(
        call, "/interaction/select_dropdown_option", index=args.index, option_index=args.option
    )
    return {"done": str(answer.get("result"))[:600]}


async def _scroll(call: Call, args: Scroll) -> dict:
    return {"done": str((await _page(call, "/interaction/scroll", x=0, y=args.down)).get("result"))[:600]}


# -- files and terminal ----------------------------------------------------------------------------------


async def read(call: Call, path: str) -> str:
    body = {"path": path, "encoding": "utf-8"}
    return (await call.client.call("terminal", "POST", "/file/read", body=body))["output"] or ""


async def _read(call: Call, args: FilePath) -> dict:
    text = await read(call, inside(call.target, args.path))
    return {"text": text[:TEXT], "length": len(text)}


async def _write(call: Call, args: FileText) -> dict:
    path = inside(call.target, args.path)
    await call.client.call(
        "terminal", "POST", "/file/write", body={"path": path, "content": args.text, "encoding": "utf-8"}
    )
    return {"done": f"Wrote {len(args.text)} characters to {path}"}


# NOCA cannot stop a running command, and after a lost connection it cannot say how one ended. So a command runs
# in a process group of its own, beside a loop that looks for a stop file and leaves the exit code in another.
SCRIPT = """d={folder}; mkdir -p -m 700 "$d"; cd {cwd} 2>/dev/null || cd ~
setsid bash -c "$(printf %s {command} | base64 -d)" >"$d/out" 2>&1 </dev/null & p=$!
e=$((SECONDS+{seconds})); w=
while kill -0 $p 2>/dev/null; do
if [ -e "$d/stop" ]; then w=stopped; elif [ $SECONDS -ge $e ]; then w=timeout; fi
if [ -n "$w" ]; then kill -TERM -- -$p 2>/dev/null; sleep 1; kill -KILL -- -$p 2>/dev/null; break; fi
sleep 0.2; done
wait $p 2>/dev/null; echo "$? $w" >"$d/end"; tail -c 60000 "$d/out" """


def folder_of(operation: str) -> str:
    return f"/tmp/.jarvis-{operation}"  # noqa: S108 - a path on the target


async def ending(call: Call, operation: str) -> tuple[int, str] | None:
    """How a command ended according to the machine itself, or None while that is not known."""
    try:
        code, _, how = (await read(call, f"{folder_of(operation)}/end")).strip().partition(" ")
        return int(code), how
    except (NocaError, ValueError):
        return None


async def _command(call: Call, args: Command) -> dict:
    script = SCRIPT.format(
        folder=shlex.quote(folder_of(call.id)),
        cwd=shlex.quote(call.target.folder),
        command=base64.b64encode(args.command.encode()).decode(),
        seconds=args.seconds,
    )
    body = {"command": script, "timeout": args.seconds + 30}
    try:
        admitted = await call.client.call("terminal", "POST", "/command/execute-async", body=body)
        running = admitted["operation_id"]
    except NocaError as exc:
        if not exc.uncertain:
            raise
        running = None  # the start may have arrived: the end file decides
    deadline = time.monotonic() + args.seconds + 45
    asked = False
    while time.monotonic() < deadline:
        if call.stop.is_set() and not asked:
            try:
                await call.client.call(
                    "terminal", "POST", "/file/write",
                    body={"path": f"{folder_of(call.id)}/stop", "content": "stop", "encoding": "utf-8"},
                )  # fmt: skip
                asked = True
                call.note("The command was told to stop")
                deadline = min(deadline, time.monotonic() + 20)
            except NocaError:
                pass  # the folder may not exist yet, or the connection is down. Try again.
        if end := await ending(call, call.id):
            code, how = end
            output = ""
            if running:
                for _ in range(20):
                    record = await call.client.call("terminal", "GET", f"/operation/{running}")
                    if record["status"] in ("completed", "failed", "cancelled"):
                        output = (record.get("result") or {}).get("output") or ""
                        break
                    await asyncio.sleep(0.3)
            return {"exit_code": code, "ended": how or "by itself", "output": output[-TEXT:]}
        await asyncio.sleep(0.4)
    raise NocaError("The machine did not say how the command ended", uncertain=True)


OPERATIONS: dict[str, Operation] = {
    "windows": Operation("see", False, Nothing, _windows, "List windows"),
    "look": Operation("see", False, Window, _look, "Read a window"),
    "act": Operation("control", True, DesktopAction, _act, "Use a control"),
    "browser_open": Operation("browser", True, Address, _open, "Open a page"),
    "browser_look": Operation("browser", False, Nothing, _state, "Read the page"),
    "browser_click": Operation("browser", True, Element, _click, "Click on the page"),
    "browser_type": Operation("browser", True, ElementText, _type, "Type on the page"),
    "browser_choose": Operation("browser", True, ElementOption, _choose, "Choose an option"),
    "browser_scroll": Operation("browser", False, Scroll, _scroll, "Scroll the page"),
    "read_file": Operation("files", False, FilePath, _read, "Read a file"),
    "write_file": Operation("files", True, FileText, _write, "Write a file"),
    "terminal": Operation("terminal", True, Command, _command, "Run a command"),
}
