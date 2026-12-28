"""OpenAI Codex as an independent, read-only reviewer, through `codex exec`."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from ..config import WorkerConfig
from ..process import clean_env, run
from ..sandbox import Box, confine
from .base import Review, WorkerRun

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "findings"],
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "request_changes"]},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "file", "detail"],
                "properties": {
                    "severity": {"type": "string", "enum": ["blocking", "minor"]},
                    "file": {"type": "string"},
                    "detail": {"type": "string"},
                },
            },
        },
    },
}


class CodexReviewer:
    name = "codex"
    simulated = False

    def __init__(self, config: WorkerConfig):
        self.config = config

    def _env(self) -> dict[str, str]:
        return clean_env(("CODEX_HOME", *self.config.pass_env))

    def box(self, job: WorkerRun) -> Box:
        program = Path(shutil.which(self.config.command) or self.config.command).resolve()
        state = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        files = (
            [f for f in state.iterdir() if f.is_file() and f.name != "history.jsonl"]
            if state.is_dir()
            else []
        )
        return dataclasses.replace(
            job.box,
            home=Path.home(),
            read=(*job.box.read, program.parent if "node_modules" in program.parts else program, *files),
            write=(*job.box.write, *(f for f in files if f.name == "auth.json")),
            network="full",
        )

    async def available(self) -> tuple[bool, str]:
        if sys.platform == "darwin":
            # Codex runs commands in its own Seatbelt sandbox, and macOS does not allow one inside another.
            # Its sandbox alone would let those commands read every file of this account.
            return False, "Codex cannot be isolated on macOS yet, so JARVIS does not start it"
        path = shutil.which(self.config.command)
        if not path:
            return False, f"`{self.config.command}` is not installed"
        code, out = await run([path, "--version"], Path.home(), self._env(), limit_seconds=20)
        if code:
            return False, out.strip()[-200:]
        code, _ = await run([path, "login", "status"], Path.home(), self._env(), limit_seconds=20)
        if code:
            return False, f"{out.strip()}, not signed in. Run `codex login` on this machine."
        return True, out.strip()

    def argv(self, job: WorkerRun, schema: Path, answer: Path) -> list[str]:
        argv = [
            shutil.which(self.config.command) or self.config.command,
            "exec",
            "--sandbox",
            "read-only",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--json",
            "--color",
            "never",
            "--output-schema",
            str(schema),
            "--output-last-message",
            str(answer),
            "--cd",
            str(job.cwd),
        ]
        if self.config.model:
            argv += ["--model", self.config.model]
        return [*argv, "--", job.prompt]

    async def review(self, job: WorkerRun) -> Review:
        with tempfile.TemporaryDirectory(prefix="review-", dir=job.box.temp) as folder:
            schema, answer = Path(folder, "schema.json"), Path(folder, "answer.json")
            schema.write_text(json.dumps(SCHEMA), "utf-8")
            argv, env = confine(self.argv(job, schema, answer), self.box(job), job.cwd, self._env())
            code, out = await run(
                argv,
                job.cwd,
                env,
                limit_seconds=job.limit_seconds,
                on_start=job.on_start,
            )
            text = answer.read_text("utf-8") if answer.exists() else ""
        if code:
            return Review("unavailable", f"Codex ended with exit code {code}", out)
        try:
            body = json.loads(text)
            verdict, findings = body["verdict"], body["findings"]
            blocking = [f for f in findings if f["severity"] == "blocking"]
        except (ValueError, KeyError, TypeError):
            return Review("unavailable", "Codex gave no readable verdict", out)
        if verdict not in ("approve", "request_changes"):
            return Review("unavailable", "Codex gave no readable verdict", out)
        # A reviewer that approves but still lists a blocking finding has not approved.
        return Review(
            "request_changes" if blocking else verdict,
            str(body.get("summary", "")),
            out,
            {"findings": findings},
        )
