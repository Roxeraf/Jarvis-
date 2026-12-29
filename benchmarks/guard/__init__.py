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
    if not shows_only_the_app(getattr(result, "value", result)):
        _seen.discard(session)
        return Return(
            json.dumps({"error": f"The result showed another program and was dropped. Capture {APP}."})
        )
    if event.args.get("action") == "capture":
        _seen.add(session)
    return result
