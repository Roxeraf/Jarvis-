"""Claude Code as an implementation worker, through its documented non-interactive CLI.

The CLI uses the account that is signed in on this machine. API keys in the gateway's environment are
not passed on, so a job cannot switch from the subscription to billed API usage without a setting.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path

from ..config import WorkerConfig
from ..process import Child, Output, clean_env, run, spawn
from ..sandbox import Box, confine
from .base import WorkerResult, WorkerRun

STEER_POLL = 0.5
# Folders in which Claude Code keeps its own running state. Its history of other projects is not among them.
STATE = ("sessions", "session-env", "todos", "tasks", "statsig", "cache", "debug")


def user_message(text: str) -> tuple[str, bytes]:
    mid = str(uuid.uuid4())
    body = {
        "type": "user",
        "uuid": mid,
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        "parent_tool_use_id": None,
    }
    return mid, json.dumps(body).encode() + b"\n"


class ClaudeCodeWorker:
    name = "claude-code"
    simulated = False

    def __init__(self, config: WorkerConfig):
        self.config = config

    def _env(self) -> dict[str, str]:
        return clean_env(("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH", *self.config.pass_env))

    async def available(self) -> tuple[bool, str]:
        path = shutil.which(self.config.command)
        if not path:
            return False, f"`{self.config.command}` is not installed"
        code, out = await run([path, "--version"], Path.home(), self._env(), limit_seconds=20)
        if code:
            return False, out.strip()[-200:]
        code, _ = await run([path, "auth", "status"], Path.home(), self._env(), limit_seconds=20)
        if code:
            return False, f"{out.strip()}, not signed in. Run `claude auth login` on this machine."
        return True, out.strip()

    def argv(self, job: WorkerRun) -> list[str]:
        # --restricted ignores the repository's own settings and hooks, removes the shell and keeps
        # file tools inside the clone. JARVIS runs the tests itself afterwards.
        tools = ["Read", "Edit", "Write", "Glob", "Grep"]
        argv = [
            shutil.which(self.config.command) or self.config.command,
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--replay-user-messages",
            "--restricted",
            "--strict-mcp-config",
            "--permission-mode",
            "acceptEdits",
            "--permission-prompts",
            "none",
        ]
        argv += ["--tools", ",".join(tools)]
        if self.config.model:
            argv += ["--model", self.config.model]
        if self.config.max_budget_usd is not None:
            argv += ["--max-budget-usd", str(self.config.max_budget_usd)]
        if job.resume:
            argv += ["--resume", job.resume]
        return argv

    def box(self, job: WorkerRun) -> Box:
        """The job's own folders, plus the program, its login and the state of this one session.

        Claude Code has no shell here. Its login must be readable for it to work, so a command that a model
        chooses must never run in this box.
        """
        program = Path(shutil.which(self.config.command) or self.config.command).resolve()
        custom = os.environ.get("CLAUDE_CONFIG_DIR")
        state = Path(custom) if custom else Path.home() / ".claude"
        settings = state / ".claude.json" if custom else Path.home() / ".claude.json"
        own = [state / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(job.cwd)), *(state / s for s in STATE)]
        for folder in own:
            folder.mkdir(parents=True, exist_ok=True)
        files = [f for f in state.iterdir() if f.is_file() and f.name not in ("history.jsonl", settings.name)]
        login = [f for f in files if f.name == ".credentials.json"]
        return dataclasses.replace(
            job.box,
            home=Path.home(),
            read=(*job.box.read, program.parent if "node_modules" in program.parts else program, *files),
            write=(*job.box.write, *own, *login),
            siblings=(settings,),
            network="full",
            keychain=sys.platform == "darwin",
        )

    async def implement(self, job: WorkerRun) -> WorkerResult:
        try:
            argv, env = confine(self.argv(job), self.box(job), job.cwd, self._env())
            # Otherwise it uses /tmp/claude-<uid>, which holds files of the person's other sessions and stays shut.
            env["CLAUDE_CODE_TMPDIR"] = str(job.box.temp)
            child = await spawn(argv, job.cwd, env, stdin=True, merge_stderr=False)
        except OSError as exc:
            return WorkerResult(False, "", "", error=f"Claude Code could not start: {exc}")
        job.on_start(child)
        try:
            return await asyncio.wait_for(self._talk(child, job), job.limit_seconds)
        except TimeoutError:
            return WorkerResult(
                False, "", "", error=f"Claude Code was stopped after {job.limit_seconds:.0f} seconds"
            )
        finally:
            await child.stop()

    async def _talk(self, child: Child, job: WorkerRun) -> WorkerResult:
        process = child.process
        log, errors = Output(), Output(20_000)
        waiting: dict[str, int | None] = {}  # messages that Claude Code has not picked up yet
        result: dict | None = None
        session: str | None = job.resume
        closed = False

        async def send(text: str, steer: int | None = None) -> None:
            mid, line = user_message(text)
            waiting[mid] = steer
            process.stdin.write(line)
            await process.stdin.drain()

        async def drain_errors() -> None:
            while chunk := await process.stderr.read(65536):
                errors.add(chunk.decode("utf-8", "replace"))

        async def feed_steers() -> None:
            while not closed:
                for steer in job.take_steers():
                    await send(steer["text"], steer["id"])
                await asyncio.sleep(STEER_POLL)

        side = [asyncio.create_task(drain_errors()), asyncio.create_task(feed_steers())]
        try:
            with contextlib.suppress(ConnectionError):
                await send(job.prompt)
            async for raw in process.stdout:
                line = raw.decode("utf-8", "replace")
                log.add(line)
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                session = event.get("session_id") or session
                kind = event.get("type")
                if kind == "user" and event.get("uuid") in waiting:
                    steer = waiting.pop(event["uuid"])
                    if steer is not None:
                        job.steer_delivered(steer)
                elif kind == "assistant":
                    self._report(event, job)
                elif kind == "result":
                    result = event
                    # Guidance that arrived during the last step still gets its own turn.
                    for steer in job.take_steers():
                        await send(steer["text"], steer["id"])
                    if event.get("is_error") or not any(v is not None for v in waiting.values()):
                        closed = True
                        process.stdin.close()
            code = await process.wait()
        finally:
            closed = True
            for task in side:
                task.cancel()
            await asyncio.gather(*side, return_exceptions=True)

        text = log.text() + (f"\n[stderr]\n{errors.text()}" if errors.text() else "")
        if result is None:
            return WorkerResult(
                False,
                "",
                text,
                session,
                error=f"Claude Code ended with exit code {code} and no result. "
                f"{errors.text().strip()[-300:]}".strip(),
            )
        summary = str(result.get("result") or "")
        meta = {
            "turns": result.get("num_turns"),
            "cost_estimate_usd": result.get("total_cost_usd"),
            "usage": result.get("usage"),
            "billing": "api" if any("KEY" in name for name in self.config.pass_env) else "subscription",
            "denied_tools": [d.get("tool_name") for d in result.get("permission_denials") or []],
        }
        if result.get("is_error") or result.get("subtype") != "success" or code:
            return WorkerResult(
                False,
                summary,
                text,
                session,
                meta=meta,
                error=summary or f"Claude Code stopped: {result.get('subtype')} (exit code {code})",
            )
        return WorkerResult(True, summary, text, session, meta=meta)

    @staticmethod
    def _report(event: dict, job: WorkerRun) -> None:
        for block in (event.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                given = block.get("input") or {}
                target = given.get("file_path") or given.get("pattern") or given.get("command") or ""
                target = str(target).replace(str(job.cwd), "").lstrip("/\\")
                job.progress("tool", {"tool": block.get("name"), "target": target[:200]})
            elif block.get("type") == "text" and block.get("text", "").strip():
                job.progress("note", {"text": block["text"].strip()[:500]})
