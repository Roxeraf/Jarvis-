"""The person's screen and programs: when to ask, and what the later questions need to be understood.

Hermes asks before each input, but only names a number, such as "click element #12". This file writes down what that
is. The gateway then answers for harmless steps and asks the person about the others, see `screen_rules.py` there.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

QUESTION = "May JARVIS use your computer in this chat?"
_texts: dict[
    str, list[str]
] = {}  # the last texts that a conversation wanted to type, because Hermes shortens them
_before: dict[str, list[str]] = {}  # the steps of the running call that were asked about so far
_POINT = re.compile(r"click at \((\d+), (\d+)\)(?= \[FOREGROUND|$)")
# These only show something. If nothing else is at a position, nobody knows what a click there does.
_PASSIVE = re.compile(
    r"(?:ax)?(?:label|static ?text|text ?label|image|icon|separator|paragraph|heading|panel|section|filler|group(?:ing)?|pane"
    r"|list(?: ?item)?|table(?: ?(?:row|cell))?|row|cell|outline|column|data ?item|scroll ?(?:pane|area)|split ?(?:pane|group)"
    r"|viewport|frame|layered ?pane|document(?: web| frame)?|web ?area|window|unknown)",
    re.I,
)
_FILLS = re.compile(
    r"click .*\((?:ax)?(?:text|entry|text ?field|text ?area|edit)\)|set_value.*|key ['\"]tab['\"]", re.I
)
_FORM = re.compile(
    r"click .*\((?:ax)?(?:text|entry|text ?field|text ?area|edit|search ?field|check ?box|radio ?button)\)",
    re.I,
)


def permissions(folder: Path) -> dict:
    """What the person allowed for a short time. The gateway writes this file, and no box can reach it."""
    try:
        given = json.loads((folder / "permissions.json").read_text("utf-8"))
        return {"screen": float(given["screen"]), "send": {k: float(v) for k, v in given["send"].items()}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"screen": 0.0, "send": {}}


def allowed(folder: Path) -> bool:
    return time.time() < permissions(folder)["screen"]


def question(tool: str, args: dict) -> str:
    """The question before the first use, with the step that comes first."""
    if tool == "open_on_screen":
        try:
            step = f"open {what_to_open(str(args.get('app') or ''), str(args.get('url') or ''))[1]}"
        except ValueError:
            step = "open a program or a website that JARVIS will refuse"
    else:
        given = {name: value for name, value in args.items() if name != "action" and value not in (None, "")}
        step = str(args.get("action") or "use the screen")
        step = {"capture": "look at the screen", "list_windows": "list the open windows"}.get(step, step)
        step += f" {json.dumps(given, ensure_ascii=False)}" if given else ""
    return f"{QUESTION}\nThe step: {step}"


def remember(chat: str, args: object) -> None:
    found: list[str] = []

    def collect(value: object) -> None:
        if isinstance(value, dict):
            found.extend(str(value[name]) for name in ("text", "value") if value.get(name) is not None)
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(args)
    _texts[chat], _before[chat] = found, []


def in_full(chat: str, step: str) -> str:
    """The whole text that a step types. Hermes shows 60 characters of it."""
    body, sign, foreground = step.partition(" [FOREGROUND")
    if body == "set_value" and len(set(_texts.get(chat, ()))) == 1:
        body = f"set_value {_texts[chat][0]!r}"
    for text in _texts.get(chat, ()):
        if len(text) > 60 and body == f"type {text[:60]!r}...":
            if (
                sum(other[:60] == text[:60] for other in set(_texts[chat])) == 1
            ):  # otherwise nobody knows which
                body = f"type {text!r}"
            break
    return body + sign + foreground


def what_to_open(app: str, url: str) -> tuple[list[str], str]:
    """The command that opens a program or a website in front of the person, and how to name that in a question."""
    app, url = app.strip(), url.strip()
    if sys.platform != "darwin":
        raise ValueError("Programs can only be opened on macOS")
    if app and not re.fullmatch(r"[\w][\w .&+-]{0,60}", app):
        raise ValueError("app is the name of an installed program, such as Safari")
    if url:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
            raise ValueError("url is the full address of a website and starts with https://")
        if re.search(r"[\s\x00-\x1f\x7f]", url) or len(url) > 2000:
            raise ValueError("this is not a valid address")
    if not app and not url:
        raise ValueError("Name an app, a url or both")
    command = ["/usr/bin/open", *(["-a", app] if app else []), *([url] if url else [])]
    return command, " in ".join(part for part in (url, app or "your usual browser") if part)


def open_now(app: str, url: str) -> str:
    command, name = what_to_open(app, url)
    env = {key: os.environ[key] for key in ("HOME", "USER", "LOGNAME", "LANG", "TMPDIR") if key in os.environ}
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
    if done.returncode:
        raise ValueError(f"macOS could not open {name}: {done.stderr.strip()[-300:]}")
    return name


def at_point(read: dict, x: int, y: int) -> str | None:
    """What a click at this position of the window presses, or None if that is not certain."""
    if not _all_listed(read):
        return None  # something that nobody listed could be there
    if read.get("popups") or read.get("dialogs") or read.get("screenshot_frame_valid") is False:
        return None  # an open menu can lie above the window
    if not (0 <= x < read["screenshot_width"] and 0 <= y < read["screenshot_height"]):
        return None
    rows, there = {row["element_index"]: row for row in read["elements"]}, []
    for row in rows.values():
        if box := _box(row.get("screenshot_frame")):
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                there.append((box, row))
        elif (box := _box(row.get("frame"))) and _overlap(box, _box(read["window_bounds"])):
            return None  # it is visible, but nobody knows where in the picture
    for row in read.get("observations") or []:  # texts and groups, which only have a place on the screen
        if (
            (box := _in_the_picture(_box(row.get("frame")), read))
            and box[0] <= x <= box[2]
            and box[1] <= y <= box[3]
        ):
            there.append((box, row))
    controls = [item for item in there if not _PASSIVE.fullmatch(_role(item[1]))]
    if not controls:
        return None
    inner, control = min(controls, key=lambda item: (item[0][2] - item[0][0]) * (item[0][3] - item[0][1]))
    linked = "depth" in control or "parent_index" in control  # otherwise only the places are known
    above, parent = set(), control.get("parent_index")
    while parent in rows and parent not in above:
        above.add(parent)
        parent = rows[parent].get("parent_index")
    known = f"{control.get('label') or ''}\n{control.get('value') or ''}"
    for box, row in there:
        if row is control:
            continue
        if _within(inner, box):  # behind the control
            passive = _PASSIVE.fullmatch(_role(row))
            if not passive and (box == inner or (linked and row["element_index"] not in above)):
                return None
        elif not _within(box, inner, 4 if _PASSIVE.fullmatch(_role(row)) else 0):
            return None  # it lies across the control
        elif str(row.get("label") or "") not in known:
            return None  # it says something else than the control
    return f"{' '.join(str(control.get('label') or '').split()) or 'without a name'} ({_role(control)})"


def _all_listed(read: dict) -> bool:
    """The driver never says so on macOS, not even for a full list. Hermes compares the numbers then, and so do we."""
    if read.get("truncated") is not False:
        return False
    counts = [read.get(f"{name}element_count") for name in ("", "total_", "returned_")]
    by_number = sys.platform == "darwin" and counts == [len(read["elements"])] * 3
    return read.get("elements_complete") is True or (read.get("elements_complete") is False and by_number)


def _role(row: dict) -> str:
    return str(row.get("role") or "unknown")


def _box(frame: object) -> tuple | None:
    """Left, top, right, bottom."""
    if not isinstance(frame, dict):
        return None
    x, y = frame["x"], frame["y"]
    w, h = frame.get("w", frame.get("width")), frame.get("h", frame.get("height"))
    return (x, y, x + w, y + h) if w > 0 and h > 0 else None


def _within(small: tuple, large: tuple, slack: int = 0) -> bool:
    return all(
        a - b <= slack for a, b in zip((*large[:2], *small[2:]), (*small[:2], *large[2:]), strict=True)
    )


def _in_the_picture(box: tuple | None, read: dict) -> tuple | None:
    """A place on the screen as a place in the picture of the window."""
    if box is None:
        return None
    left, top, right, bottom = _box(read["window_bounds"])
    wide, high = read["screenshot_width"] / (right - left), read["screenshot_height"] / (bottom - top)
    return (box[0] - left) * wide, (box[1] - top) * high, (box[2] - left) * wide, (box[3] - top) * high


def _overlap(a: tuple, b: tuple | None) -> bool:
    return not b or (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])


def look_again(backend) -> dict:
    """The window as it is now, on the same scale as the picture that the model saw.

    Under a name of its own, because a second look would make the numbers of the first one invalid. And under another
    one for each conversation: on macOS all of them share one driver, and there a name belongs to one connection.
    """
    request, bounds = backend._snapshot_read
    name = f"{request['session']}-look-{backend._session._transport_generation}"
    request = {**request, "session": name, "max_elements": 2000, "include_screenshot": True}
    if backend._session.supports_input_value("get_window_state", "timeout_ms", 1500):
        request["timeout_ms"] = 1500
    answer = backend._session.call_tool("get_window_state", request)
    read = answer.get("structuredContent") or {}
    target = backend._last_target
    same = all(read.get(key) == request[key] == target[key] for key in ("pid", "window_id"))
    if answer.get("isError") or not same or read.get("window_bounds") != bounds:
        raise ValueError("another window, or it moved")
    return read


def name_the_point(backend, step: str, before: list[str]) -> str:
    """The name of what lies at a bare position. Hermes asks about all steps of a call before it does the first one, so
    a later position only has a name if the steps before it just fill in a form, and if it belongs to that form."""
    found = _POINT.match(step)
    if not found or not all(_FILLS.fullmatch(earlier) for earlier in before):
        return step
    try:
        name = at_point(look_again(backend), int(found[1]), int(found[2]))
    except Exception:  # whatever is different inside Hermes: the person decides
        name = None
    if name is None or (before and not _FORM.fullmatch(f"click {name}")):
        return step
    return f"click {name}{step[found.end() :]}"


def fills(step: str) -> str:
    """A step in the form that `_FILLS` compares. Text with a line break can send a form."""
    step = step.partition(" [FOREGROUND")[0]
    if step.startswith("type ") and not re.search(r"\\[nrt]", step) and not step.endswith("..."):
        return "set_value"
    return step


def describe(session: str, step: str, before: list[str] | None = None) -> dict:
    """Which program, window and button a step means, from what Hermes itself knows at this moment.

    Hermes has no interface for this. If its inside changes, the names are missing, and then the person is asked.
    """
    from tools.computer_use import observation, tool

    backend = tool._backends[tool._scoped_sid(session)]
    book, target = backend.notebook, backend._last_target
    windows = observation.inventory(backend, target)  # as it is now: the title changes with each page
    if named := re.search(r" in window (\d+)", step):
        window = next(row for row in windows if row["window_id"] == int(named[1]))
    else:
        window = next(
            row for row in windows if (row["pid"], row["window_id"]) == (target["pid"], target["window_id"])
        )

    def name(found: re.Match) -> str:
        if book.target != target:
            return found[0]
        row = next((row for row in book.elements if row["index"] == int(found[1])), None)
        if row is None:
            return found[0]
        label = " ".join(str(row["label"]).split()) or "without a name"
        return f"{label} ({row['role']})"

    named = re.sub(r"element #(\d+)", name, step)
    if book.target == target:
        named = name_the_point(backend, named, before or [])
    return {
        "step": step,
        "named": named,
        "app": window["app"],
        "window": window["title"],
    }


def write_down(folder: Path, session: str, step: str) -> None:
    """Runs right before Hermes asks. No box can write this file."""
    before = _before.setdefault(folder.name, [])
    try:
        shown = describe(session, step, before)
        shown["named"] = in_full(folder.name, shown["named"])
        text = json.dumps(shown, ensure_ascii=False)
        before.append(fills(shown["named"]))
    except Exception:  # whatever is different inside Hermes: without names the person decides
        text = "{}"
        before.append(step)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = folder / "screen.new"
    temporary.write_text(text, "utf-8")
    temporary.replace(folder / "screen.json")
