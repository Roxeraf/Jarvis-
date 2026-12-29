"""What JARVIS may remember, and how the person sees and changes it.

Hermes stores everything itself: `USER.md` and `MEMORY.md`, which it shows to the model in every session, and
the fact store of its memory provider, which it searches for each message. This module adds no storage. It
decides when Hermes may write, keeps personal memory out of coding jobs, and gives the gateway one command
that reads and changes what is stored.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any

from hermes_sdk.commands import CliResult
from hermes_sdk.hooks import ModifyArgs, ToolBlock
from hermes_sdk.middleware import BlockRequest, ReplaceRequest

PROVIDER = "holographic"
GATEWAY = re.compile(r"^jarvis-")
JOB = re.compile(r"^jarvis-job_[0-9a-f]{16}-\d+$")
FACT_READS = {"search", "probe", "related", "reason", "contradict", "history", "list", "stats", "help"}
FACT_READS |= {"review", "entities"}
ORIGINS = {"said", "confirmed", "inferred"}
MARK = "JARVIS-MEMORY "  # Hermes may print notices of its own around the answer


def _sessions(event) -> list[str]:
    names = (getattr(event, name, None) for name in ("session_id", "conversation_id", "task_id"))
    return [str(name) for name in names if name]


def writes(tool: str, args: Mapping[str, Any]) -> bool:
    if tool == "fact_store":
        return str(args.get("action") or "") not in FACT_READS
    if tool == "skill_manage":
        return True  # a skill steers later conversations just as a memory does
    return tool in ("memory", "fact_feedback")


def guard(event, answering: Callable[[list[str]], bool]) -> ToolBlock | None:
    """Only the person's own message can lead to a change of memory. Reports, tasks and web pages cannot."""
    args = event.args or {}
    if event.tool_name == "session_search":
        # Another profile is another person or another context. Hermes itself would open it.
        named = str(args.get("profile") or "").strip()
        if named or "/" in str(args.get("session_id") or ""):
            return ToolBlock("Conversations of other profiles are not available here")
        return None
    if not writes(event.tool_name, args):
        return None
    sessions = [name for name in _sessions(event) if GATEWAY.match(name)]
    if any(JOB.match(name) for name in sessions):
        return ToolBlock("Memory is not available in a coding job")
    if sessions and not answering(sessions):
        return ToolBlock(
            "Memory can only change while you answer a message from the person. Tell them what you would"
            " remember, and save it when they reply."
        )
    return None


def name_the_origin(event) -> ModifyArgs | None:
    """A fact without a named origin counts as a guess, never as something that the person said."""
    args = event.args or {}
    if event.tool_name == "fact_store" and args.get("action") in ("add", "change"):
        more = args.get("more") if isinstance(args.get("more"), dict) else {}
        if args.get("origin") not in ORIGINS and more.get("origin") not in ORIGINS:
            return ModifyArgs({"origin": "inferred"})
    return None


# -- no personal memory in coding jobs --------------------------------------------------------------------

BLOCK = re.compile(
    r"═{46}\n(?:MEMORY \(your personal notes\)|USER PROFILE \(who the user is\)) "
    r"\[\d+% — ([\d,]+)/[\d,]+ chars\]\n═{46}\n"
)
HEADS = ("MEMORY (your personal notes)", "USER PROFILE (who the user is)", "<memory-context>")
RECALLED = re.compile(r"<memory-context>.*?</memory-context>\s*", re.DOTALL)


def _without_memory(text: str) -> str:
    while found := BLOCK.search(text):
        text = text[: found.start()] + text[found.end() + int(found[1].replace(",", "")) :]
    return RECALLED.sub("", text)


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _without_memory(value)
    if isinstance(value, Mapping):
        return {key: _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value


def keep_out_of_jobs(event) -> ReplaceRequest | BlockRequest | None:
    """A coding job reads foreign code and its result may be published, so it never sees personal memory."""
    if not any(JOB.match(name) for name in _sessions(event)):
        return None
    prompt = {key: event.request[key] for key in ("system", "instructions") if key in event.request}
    for key in ("messages", "input"):
        if key in event.request:
            prompt[key] = event.request[key]
    cleaned = _clean(prompt)
    # What the job itself reads may quote these words. The parts that Hermes writes may not.
    own = json.dumps([v for k, v in cleaned.items() if k in ("system", "instructions")], ensure_ascii=False)
    own += json.dumps(
        [m for k in ("messages", "input") if isinstance(cleaned.get(k), list) for m in cleaned[k]
         if isinstance(m, dict) and m.get("role") in ("system", "developer")],
        ensure_ascii=False,
    )  # fmt: skip
    if any(head in own for head in HEADS):
        return BlockRequest("JARVIS could not remove personal memory from this coding job, so it was stopped")
    return ReplaceRequest({**event.request, **cleaned})


# -- one command for the gateway --------------------------------------------------------------------------


def _version(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Refused(Exception):
    """A request that cannot be done. `code` is one of: missing, changed, too_long, invalid, unavailable."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class Builtin:
    """`USER.md` (always known) and `MEMORY.md` (Hermes' own notes), through Hermes' own store and its lock."""

    KINDS = {"profile": "user", "note": "memory"}

    def __init__(self):
        from tools.memory_tool import load_on_disk_store

        self.store = load_on_disk_store()

    def entries(self) -> list[dict]:
        found = []
        for kind, target in self.KINDS.items():
            for text in self.store._entries_for(target):
                found.append({"id": f"{kind}:{_version(text)}", "kind": kind, "text": text, "category": None,
                              "source": None, "conversation": None, "recorded_at": None, "trust": None})  # fmt: skip
        return found

    def limits(self) -> dict:
        return {
            {"profile": "profile", "note": "notes"}[kind]: {
                "used": self.store._char_count(target),
                "limit": self.store._char_limit(target),
            }
            for kind, target in self.KINDS.items()
        }

    def _entry(self, kind: str, version: str) -> str:
        for text in self.store._entries_for(self.KINDS[kind]):
            if _version(text) == version:
                return text
        raise Refused("changed", "This entry changed or is gone. Load the list again")

    def _checked(self, kind: str, result: dict) -> None:
        if result.get("success"):
            return
        message = str(result.get("error"))
        if " chars" not in message:
            raise Refused("invalid", message)
        used, limit = self.store._char_count(self.KINDS[kind]), self.store._char_limit(self.KINDS[kind])
        raise Refused("too_long", f"This text is too long. {used} of {limit} characters are in use")

    def add(self, kind: str, text: str) -> None:
        self._checked(kind, self.store.add(self.KINDS[kind], text))

    def edit(self, kind: str, version: str, text: str) -> None:
        old = self._entry(kind, version)
        self._checked(kind, self.store.replace(self.KINDS[kind], old, text, old))

    def delete(self, kind: str, version: str) -> None:
        old = self._entry(kind, version)
        self._checked(kind, self.store.remove(self.KINDS[kind], old, old))


class Facts:
    """The fact store, through the tool of Hermes' memory provider."""

    CATEGORIES = ("user_pref", "project", "tool", "general")
    MOST = 100  # what the tool lists at once

    def __init__(self, home: str):
        from hermes_cli.config import load_config_readonly
        from plugins.memory import load_memory_provider

        memory = (load_config_readonly() or {}).get("memory") or {}
        self.provider = load_memory_provider(PROVIDER) if memory.get("provider") == PROVIDER else None
        if self.provider is not None:
            self.provider.initialize("jarvis-person", hermes_home=home, platform="cli")

    def call(self, **args) -> dict:
        if self.provider is None:
            raise Refused("unavailable", "The fact store is not set up. Run `jarvis hermes setup` again")
        answer = json.loads(self.provider.handle_tool_call("fact_store", args))
        if answer.get("changed_since") or "No current fact" in str(answer.get("error")):
            raise Refused("changed", "This entry changed or is gone. Load the list again")
        if answer.get("error") or answer.get("refused"):
            raise Refused("invalid", str(answer.get("error") or answer.get("refused")))
        return answer

    def entries(self) -> tuple[list[dict], bool]:
        """Every fact that holds now, and whether there are more than the tool can list."""
        if self.provider is None:
            return [], False
        found, more = [], False
        for category in self.CATEGORIES:
            rows = self.call(action="list", category=category, limit=self.MOST)["facts"]
            more = more or len(rows) == self.MOST
            for row in rows:
                source = row.get("source") or {}
                found.append(
                    {
                        "id": f"fact:{row['fact_id']}:{row['version_id']}",
                        "kind": "fact",
                        "text": row["content"],
                        "category": category,
                        "source": source.get("origin"),
                        "conversation": source.get("session_id"),
                        "recorded_at": source.get("recorded_on"),
                        "trust": row.get("trust_score"),
                    }
                )
        return found, more

    def edit(self, fact: int, version: int, text: str) -> None:
        self.call(action="correct", fact_id=fact, content=text, origin="said", expect={str(fact): version})

    def delete(self, fact: int, version: int) -> None:
        self.call(action="forget", fact_id=fact, expect={str(fact): version})

    def close(self) -> None:
        if self.provider is not None:
            self.provider.shutdown()


def _load(builtin: Builtin, facts: Facts, request: dict) -> dict:
    """Take over a profile that the person wrote. Loading the same file again changes nothing."""
    always = [str(text).strip() for text in request.get("always") or []]
    known = {e["text"] for e in builtin.entries()}
    new = [text for text in always if text not in known]
    limits = builtin.limits()["profile"]
    size = limits["used"] + sum(len(text) + 3 for text in new)
    if size > limits["limit"]:
        raise Refused(
            "too_long",
            f"The part that JARVIS always knows would have {size} of {limits['limit']} characters. Nothing was"
            " loaded. Move entries to the facts",
        )
    stored = {e["text"] for e in facts.entries()[0]}
    wanted = [fact for fact in request.get("facts") or [] if str(fact["text"]).strip() not in stored]
    for text in new:
        builtin.add("profile", text)
    for fact in wanted:
        facts.call(
            action="add",
            content=str(fact["text"]).strip(),
            origin="said",
            category=fact.get("category") or "user_pref",
            entities=list(fact.get("about") or []),
            keywords=list(fact.get("keywords") or []),
            dates="keep",
        )
    return {"added": {"profile": len(new), "facts": len(wanted)}}


def serve(request: dict, home: str) -> dict:
    """Answer one request that the person made in the JARVIS app or with `jarvis memory`."""
    builtin, facts = Builtin(), Facts(home)
    try:
        do = request.get("do")
        if do == "load":
            return _load(builtin, facts, request)
        if do in ("edit", "delete"):
            kind, _, rest = str(request.get("id")).partition(":")
            text = str(request.get("text") or "").strip()
            if do == "edit" and not text:
                raise Refused("invalid", "An entry cannot be empty. Delete it instead")
            if kind in Builtin.KINDS:
                builtin.edit(kind, rest, text) if do == "edit" else builtin.delete(kind, rest)
            elif kind == "fact" and re.fullmatch(r"\d+:\d+", rest):
                fact, version = map(int, rest.split(":"))
                facts.edit(fact, version, text) if do == "edit" else facts.delete(fact, version)
            else:
                raise Refused("missing", "There is no such entry")
        elif do != "list":
            raise Refused("invalid", f"Unknown request {do!r}")
        found, more = facts.entries()
        return {"entries": [*builtin.entries(), *found], "limits": builtin.limits(), "more": more}
    finally:
        facts.close()


def command(ctx, args) -> CliResult:
    """The request comes through standard input, so that no personal text shows up in the list of processes."""
    try:
        answer = serve(json.loads(sys.stdin.read()), os.environ["HERMES_HOME"])
    except Refused as exc:
        answer = {"error": str(exc), "code": exc.code}
    return CliResult(MARK + json.dumps(answer, ensure_ascii=False))
