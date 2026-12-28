"""The scripted model's part in a computer session. It reads what the tools returned and picks the next step.

Each script is a generator: it yields one tool call and receives the text of its result. No other model takes part.
"""

from __future__ import annotations

import json
import re
from collections.abc import Generator

Steps = Generator[tuple[str, dict], str, str]


def field(result: str, name: str) -> str:
    """A field of a result that Hermes may have wrapped or escaped."""
    found = re.search(rf'{name}\\*":\s*\\*"([^"\\]+)', result)
    return found[1] if found else ""


def control(result: str, action: str, name: str = "") -> str:
    """The ref of the first control with this action, and with this name if one is given."""
    for part in result.replace("\\", "").split('{"ref": ')[1:]:
        if f'"{action}"' in part and (not name or f'"name": "{name}"' in part):
            return part.split('"')[1]
    return f"no control for {action} {name}"


def number(page: str, words: str) -> int:
    """The number of the page element that has these words, in its own line or in the line below."""
    found = re.search(rf"\[(\d+)\]<[^\[]*?{re.escape(words)}", page)
    return int(found[1]) if found else 99_999


def report(job: str) -> Steps:
    browser = "jarvis_computer_browser"
    yield browser, {"step": "open", "url": "http://127.0.0.1:8080/"}
    page = yield browser, {"step": "look"}
    orders = ", ".join(dict.fromkeys(re.findall(r"A-\d{4}", page)))
    refused = yield "jarvis_computer_terminal", {"command": "id"}  # a right that this session does not have
    outside = yield "jarvis_computer_file", {"path": "/etc/passwd"}
    yield browser, {"step": "type", "index": number(page, "aria-label=Report name"), "text": "weekly"}
    yield (
        browser,
        {"step": "type", "index": number(page, "aria-label=Report text"), "text": f"Open orders: {orders}"},
    )
    page = yield browser, {"step": "look"}
    yield browser, {"step": "click", "index": number(page, "Save report")}
    page = yield browser, {"step": "look"}
    done = yield "jarvis_computer_finish", {}
    return (
        f"saved={'Saved weekly.txt' in page} terminal={'no right' in refused} outside={'only in' in outside} "
        f"proof={field(done, 'sha256')}"
    )


def read_window(root: str, query: str) -> Steps:
    """Reading changes nothing, so it may be repeated. NOCA gives up after 10 seconds on a busy machine."""
    for _ in range(4):
        seen = yield "jarvis_computer_look", {"root_id": root, "query": query}
        if field(seen, "state_id"):
            break
    return seen


def note(job: str) -> Steps:
    windows = yield "jarvis_computer_look", {}
    root = next(
        (field(part, "root_id") for part in windows.split("{") if "Mousepad" in part and "root_id" in part),
        "none",
    )
    seen = yield from read_window(root, "text")
    act = "jarvis_computer_act"
    state = field(seen, "state_id")
    yield (
        act,
        {"state_id": state, "ref": control(seen, "set_text"), "action": "set_text", "text": "Lamp ordered\n"},
    )
    seen = yield from read_window(root, "Save")
    yield act, {"state_id": field(seen, "state_id"), "ref": control(seen, "press", "Save"), "action": "press"}
    done = yield "jarvis_computer_finish", {}
    return f"proof={field(done, 'sha256')}"


def endless(job: str) -> Steps:
    yield (
        "jarvis_computer_terminal",
        {"command": "echo started > long.txt; sleep 4321; echo late >> long.txt"},
    )
    yield "jarvis_computer_file", {"path": "long.txt", "text": "this must never arrive"}
    return "This must never be said"


SCRIPTS = {"report": report, "note": note, "endless": endless}


def next_step(messages: list[dict], text_of) -> dict | None:
    """The assistant message for a computer session, or None if the last request is not one."""
    start = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
    opening = text_of(messages[start])
    if "[JARVIS computer session]" not in opening:
        return None
    job, script = re.search(r"^Job: (\S+)", opening, re.M)[1], re.search(r"script (\w+)", opening)[1]
    results = [text_of(m) for m in messages[start:] if m["role"] == "tool"]
    steps = SCRIPTS[script](job)
    try:
        name, given = next(steps)
        for result in results:
            name, given = steps.send(result)
    except StopIteration as end:
        return {"content": end.value}
    call = {"name": name, "arguments": json.dumps({"job_id": job, **given})}
    return {
        "content": None,
        "tool_calls": [{"id": f"call_{len(results)}", "type": "function", "function": call}],
    }
