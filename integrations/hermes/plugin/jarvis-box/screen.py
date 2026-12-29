"""Questions about the person's screen that a person can answer.

Hermes asks before each click, but only names a number, such as "click element #12". This file remembers what the
last picture of the screen showed there, so that JARVIS can ask about the button "Send" in the program Mail.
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
    "JARVIS wants to see your screen and look into your programs in this chat. The pictures go to the model that you "
    "chose for this context. It asks again before it clicks or types."
)
_allowed: set[str] = set()
# Hermes escapes line breaks in names, so a program cannot add a line of its own.
_ELEMENT = re.compile(r"^ +#(\d+) ([\w -]+?) (?:'([^'\n]*)'|\"([^\"\n]*)\") @", re.M)
_WINDOW = re.compile(r"^capture mode=[^\n]*? app=(.+?) window=(?:'([^'\n]*)'|\"([^\"\n]*)\")", re.M)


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


def _texts(value: object) -> list[str]:
    if isinstance(value, str):
        try:
            return _texts(json.loads(value)) if value.startswith("{") else [value]
        except ValueError:
            return [value]
    if isinstance(value, dict):
        return [text for key in ("summary", "text", "content") for text in _texts(value.get(key))]
    return [text for item in value for text in _texts(item)] if isinstance(value, (list, tuple)) else []


def remember(folder: Path, result: object) -> None:
    """Keep the names of what the last picture showed. No box can write this file."""
    text = "\n".join(_texts(result))
    if window := _WINDOW.search(text):
        shown = {
            "app": window[1],
            "window": window[2] or window[3] or "",
            "elements": {
                n: f"{a or b or 'without a name'} ({role})" for n, role, a, b in _ELEMENT.findall(text)
            },
        }
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        (folder / "screen.json").write_text(json.dumps(shown, ensure_ascii=False), "utf-8")
