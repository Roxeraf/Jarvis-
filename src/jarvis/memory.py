"""What Hermes remembers, for the person: read, correct, delete, and load a profile.

Hermes stores all of it. This module only runs the command of the `jarvis` plugin inside one Hermes home, so
each context can reach its own memory and no other one.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

from .config import Config, ConfigError
from .hermes import HermesError, hermes_cli

MARK = "JARVIS-MEMORY "
CATEGORIES = ("user_pref", "project", "tool", "general")


class MemoryRefused(Exception):
    """`code` is one of: missing, changed, too_long, invalid, unavailable."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Memory:
    def __init__(self, config: Config):
        self.config = config
        self._locks = {name: asyncio.Lock() for name in config.contexts}

    async def ask(self, context: str, **request) -> dict:
        """The request goes through standard input, so its text is in no list of processes and in no log."""
        async with self._locks[context]:
            try:
                out = await hermes_cli(
                    self.config.hermes_command,
                    self.config.contexts[context].hermes_home,
                    "jarvis-memory",
                    stdin=json.dumps(request),
                )
            except TimeoutError as exc:
                raise HermesError("Hermes took too long to open its memory") from exc
        line = next((line for line in out.splitlines() if line.startswith(MARK)), None)
        if line is None:
            raise HermesError("Hermes gave no answer about its memory. Run `jarvis hermes setup` again")
        answer = json.loads(line.removeprefix(MARK))
        if "error" in answer:
            raise MemoryRefused(answer["code"], answer["error"])
        return answer


def read_profile(path: Path) -> dict:
    """A profile that the person wrote: `always` is known in every conversation, `facts` only when they matter."""
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc

    def texts(value: object, what: str) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            raise ConfigError(f"{path}: {what} must be a list of texts")
        return [" ".join(v.split()) for v in value]

    if unknown := raw.keys() - {"always", "facts"}:
        raise ConfigError(f"{path}: unknown entries {', '.join(sorted(unknown))}")
    facts = []
    for item in raw.get("facts", []):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ConfigError(f"{path}: every [[facts]] needs a text")
        if unknown := item.keys() - {"text", "about", "keywords", "category"}:
            raise ConfigError(f"{path}: unknown entries in [[facts]]: {', '.join(sorted(unknown))}")
        if item.get("category", "user_pref") not in CATEGORIES:
            raise ConfigError(f"{path}: category must be one of {', '.join(CATEGORIES)}")
        facts.append(
            {
                "text": " ".join(item["text"].split()),
                "about": texts(item.get("about", []), "about"),
                "keywords": texts(item.get("keywords", []), "keywords"),
                "category": item.get("category", "user_pref"),
            }
        )
    return {"always": texts(raw.get("always", []), "always"), "facts": facts}
