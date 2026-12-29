"""The person's screen and programs: one question per conversation, and what the later ones need to be understood.

Hermes asks before each input, but only names a number, such as "click element #12". This file writes down what that
is. The gateway then answers for harmless steps and asks the person about the others, see `screen_rules.py` there.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

QUESTION = (
    "May JARVIS use your computer in this chat?\n"
    "It sees your screen, opens programs, clicks and types. The pictures go to the model that you chose for this "
    "context. It asks again before it sends, buys, pays, deletes or publishes something, and in programs for "
    "passwords, settings and commands."
)
_allowed: set[str] = set()


def allowed(chat: str) -> bool:
    return chat in _allowed


def allow(chat: str) -> None:
    _allowed.add(chat)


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
        text = json.dumps(describe(session, step), ensure_ascii=False)
    except Exception:  # whatever is different inside Hermes: without names the person decides
        text = "{}"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = folder / "screen.new"
    temporary.write_text(text, "utf-8")
    temporary.replace(folder / "screen.json")
