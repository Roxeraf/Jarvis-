"""Keeps a benchmark inside its own window: no picture, title or list of the person's other programs reaches a model.

The approvals of JARVIS stay in place behind this. A step that is blocked here never gets that far.
"""

from __future__ import annotations

import json
import re

from hermes_sdk import Plugin
from hermes_sdk.hooks import ToolBlock, tool
from hermes_sdk.middleware import Forward, MiddlewareContext, Next, Return, ToolExecution, tool_execution

APP = "JarvisBench"
plugin = Plugin()
_seen: set[str] = set()  # the sessions whose current window is the test window
# These would show or choose other windows. `bindApp()` stays: it means the window that was captured.
_OTHERS = re.compile(r"\bwindows\b|\bbind\s*\(|\bstep\s*\(")


def refusal(args: dict, captured: bool) -> str | None:
    """Why this call is outside of the benchmark, or None."""
    action = args.get("action")
    if action == "capture":
        if args.get("app") != APP or args.get("pid") or args.get("window_id"):
            return f'Only the window of {APP} is part of this test. Use action="capture", app="{APP}".'
        return None
    if action in ("list_apps", "list_windows", "focus_app"):
        return f'{action} is not part of this test. Start with action="capture", app="{APP}".'
    if not captured:
        return f'Start with action="capture", app="{APP}".'
    if args.get("app") not in (None, "", APP):
        return f"Only {APP} is part of this test."
    if action == "program" and _OTHERS.search(str(args.get("code") or "")):
        return "Other windows are not part of this test. Use bindApp() for the captured window."
    return None


_ROW = re.compile(
    r'\{"pid": ?\d+, ?"window_id": ?\d+, ?"app": ?"((?:[^"\\]|\\.)*)", ?"title": ?"(?:[^"\\]|\\.)*"\}(?:, ?)?'
)


def without_other_windows(result: object) -> object:
    """Hermes adds the list of all windows to each answer of a `program`. Only our rows may stay in it."""
    if isinstance(result, dict):
        return {key: without_other_windows(value) for key, value in result.items()}
    if isinstance(result, list):
        rows = [row for row in result if not (isinstance(row, dict) and "window_id" in row and "app" in row)]
        ours = [row for row in result if row not in rows and row["app"] in ("", APP)]
        return [without_other_windows(row) for row in rows] + ours
    if not isinstance(result, str):
        return result
    try:
        whole = json.loads(result)
    except ValueError:
        left = _ROW.sub(lambda row: row[0] if row[1] in ("", APP) else "", result)
        return re.sub(r"\}, ?\]", "}]", left)
    return json.dumps(without_other_windows(whole)) if isinstance(whole, dict | list) else result


def shows_only_the_app(result: object) -> bool:
    """A result that names a program must name ours. Results without a name carry no picture of another one."""
    text = result if isinstance(result, str) else json.dumps(result, default=str)
    names = re.findall(r'\\*"app\\*":\s*\\*"([^"\\]*)', text)
    names += re.findall(r"capture mode=\w+ \d+x\d+ app=(.*?) window=", text)
    return all(name in ("", APP) for name in names)


@plugin.on(tool.before_call)
def stay_in_the_window(ctx, event) -> ToolBlock | None:
    if event.tool_name == "open_on_screen":
        return ToolBlock(f"{APP} is already open.")
    if event.tool_name != "computer_use":
        return None
    reason = refusal(dict(event.args), str(event.session_id) in _seen)
    return ToolBlock(reason) if reason else None


@plugin.middleware(tool_execution)
def check_the_result(ctx: MiddlewareContext, event: ToolExecution, next_call: Next) -> Forward | Return:
    result = next_call()
    if event.tool_name != "computer_use":
        return result
    session = str(event.session_id)
    value = getattr(result, "value", result)
    if event.args.get("action") == "program" and not shows_only_the_app(value):
        value = without_other_windows(value)
        result = Return(value)
    if not shows_only_the_app(value):
        _seen.discard(session)
        return Return(
            json.dumps({"error": f"The result showed another program and was dropped. Capture {APP}."})
        )
    if event.args.get("action") == "capture":
        _seen.add(session)
    return result
