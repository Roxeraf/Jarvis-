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
    _texts[chat] = found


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


def describe(session: str, step: str) -> dict:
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

    return {
        "step": step,
        "named": re.sub(r"element #(\d+)", name, step),
        "app": window["app"],
        "window": window["title"],
    }


def write_down(folder: Path, session: str, step: str) -> None:
    """Runs right before Hermes asks. No box can write this file."""
    try:
        shown = describe(session, step)
        text = json.dumps({**shown, "named": in_full(folder.name, shown["named"])}, ensure_ascii=False)
    except Exception:  # whatever is different inside Hermes: without names the person decides
        text = "{}"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = folder / "screen.new"
    temporary.write_text(text, "utf-8")
    temporary.replace(folder / "screen.json")
