"""A complete JARVIS of its own for one benchmark: gateway, Hermes and, unless a real model is used, a scripted one.

Nothing of an installed JARVIS is changed. With `sign_in` the benchmark becomes a Hermes profile below that Hermes home,
because Hermes profiles use the model sign-in of their root. The sign-in is never copied and never read here.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
LEARNED = ("skills", "memories")  # what Hermes writes for later conversations
SCREEN_QUESTION = "May JARVIS use your computer in this chat?"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Setup:
    home: Path
    hermes: str
    settings: dict[str, str]  # Hermes settings, among them the model
    sign_in: Path | None = None  # a Hermes home that is signed in
    screen: bool = False
    env: dict[str, str] = field(default_factory=dict)


class Stack:
    def __init__(self, setup: Setup):
        self.setup, self.home = setup, setup.home.resolve()
        self.hermes_home = (
            setup.sign_in.resolve() / "profiles" / "jarvis-bench"
            if setup.sign_in
            else self.home / "hermes" / "private"
        )
        self.env = {**os.environ, **setup.env, "JARVIS_HOME": str(self.home)}
        # Profiles share the task board of their root. This one must not touch the real board.
        self.env["HERMES_KANBAN_HOME"] = str(self.hermes_home)
        self.running: dict[str, subprocess.Popen] = {}
        self.port, self.hermes_port = free_port(), free_port()
        if self.home.exists() or self.hermes_home.exists():
            raise SystemExit(f"{self.home} or {self.hermes_home} is left from another run. Remove it first.")
        if setup.sign_in:
            # Written first: otherwise the gateway of that home, if one runs, would serve this profile as well.
            self.hermes_home.mkdir(parents=True, mode=0o700)
            (self.hermes_home / "config.yaml").write_text("gateway:\n  standalone: true\n")
        out = self.cli("init", "--context", "private", "--hermes", setup.hermes, "--port", str(self.port))
        token = next(line.strip() for line in out.splitlines() if line.startswith("  "))
        path = self.home / "config.toml"
        text = path.read_text().replace(":8652", f":{self.hermes_port}")
        text = text.replace(
            json.dumps(str(self.home / "hermes" / "private")), json.dumps(str(self.hermes_home))
        )
        if setup.screen:
            text = text.replace("[contexts.private]", "[contexts.private]\ncomputer_use = true")
        path.write_text(text)
        self.cli("hermes", "setup")
        for key, value in setup.settings.items():
            self.cli("hermes", "private", "config", "set", key, value)
        if setup.screen:
            shutil.copytree(HERE / "guard", self.hermes_home / "plugins" / "jarvis-bench")
            self.cli("hermes", "private", "plugins", "enable", "jarvis-bench")
        self.soul = (self.hermes_home / "SOUL.md").read_text("utf-8")
        self.before = self.home / "learned-before"
        self.log = (self.home / "processes.log").open("ab")
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}/api/v1",
            headers={"Authorization": f"Bearer {token}"},
            trust_env=False,
            timeout=20,
        )

    def forget(self) -> None:
        """Hermes improves its own skills and notes. A run must not profit from the runs before it."""
        for name in LEARNED:
            shutil.rmtree(self.hermes_home / name, ignore_errors=True)
            if (self.before / name).is_dir():
                shutil.copytree(self.before / name, self.hermes_home / name, symlinks=True)

    def cli(self, *args: str) -> str:
        done = subprocess.run(
            [sys.executable, "-m", "jarvis.cli", *args], env=self.env, capture_output=True, text=True
        )
        if done.returncode:
            raise SystemExit(f"jarvis {' '.join(args)}: {done.stdout[-1500:]}{done.stderr[-1500:]}")
        return done.stdout

    def start(self) -> None:
        env = {**self.env, "HERMES_HOME": str(self.hermes_home)}
        for name, argv, port in (
            ("hermes", [self.setup.hermes, "gateway"], self.hermes_port),
            ("jarvis", [sys.executable, "-m", "jarvis.cli", "serve"], self.port),
        ):
            self.running[name] = subprocess.Popen(
                argv, env=env, stdout=self.log, stderr=self.log, stdin=subprocess.DEVNULL
            )
            end = time.monotonic() + 240
            path = "/health" if name == "hermes" else "/api/v1/health"
            while time.monotonic() < end and self.running[name].poll() is None:
                try:
                    if httpx.get(f"http://127.0.0.1:{port}{path}", trust_env=False).is_success:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.3)
            else:
                raise SystemExit(f"{name} did not start, see {self.home / 'processes.log'}")
        for name in LEARNED:  # not earlier, because Hermes installs its own skills when it starts
            if (self.hermes_home / name).is_dir():
                shutil.copytree(self.hermes_home / name, self.before / name, symlinks=True)

    def close(self) -> None:
        for child in reversed(self.running.values()):
            child.send_signal(signal.SIGTERM)
        for child in self.running.values():
            try:
                child.wait(40)
            except subprocess.TimeoutExpired:
                child.kill()
        self.running.clear()

    def remove(self) -> None:
        """Only what this object created."""
        self.close()
        shutil.rmtree(self.home, ignore_errors=True)
        shutil.rmtree(self.hermes_home, ignore_errors=True)

    def _call(self, method: str, path: str, **body) -> dict | list:
        answer = self.http.request(method, path, json=body or None)
        answer.raise_for_status()
        return answer.json()

    def conversation(self) -> tuple[str, Path]:
        cid = self._call("POST", "/conversations", context="private")["id"]
        folder = self.home / "files" / "private" / cid
        folder.mkdir(parents=True, exist_ok=True)
        return cid, folder

    def ask(self, cid: str, text: str, *, limit: float, may_use_screen: bool = False) -> dict:
        """Send one message and answer the questions of JARVIS: yes to the test window, no to everything else."""
        key = os.urandom(8).hex()
        started = time.monotonic()
        mid = self._call("POST", f"/conversations/{cid}/messages", text=text, key=key)["id"]
        asked: list[dict] = []
        stopped = False
        while True:
            row = next(m for m in self._call("GET", f"/conversations/{cid}")["messages"] if m["id"] == mid)
            if row["state"] not in ("accepted", "running"):
                break
            if time.monotonic() - started > limit and not stopped:
                stopped = True
                self._call("POST", f"/messages/{mid}/stop")
            for question in self._call("GET", "/approvals"):
                text_ = f"{question['title']}\n{question['detail']}"
                yes = may_use_screen and (SCREEN_QUESTION in text_ or "Program: JarvisBench," in text_)
                extra = {"digest": question["digest"]} if "digest" in question else {}
                minutes = question.get("choices", {}).get("minutes")
                if yes and minutes:  # allowed for a while, as a person would do for a whole task
                    extra["minutes"] = minutes
                self._call("POST", f"/approvals/{question['id']}", approve=yes, **extra)
                asked.append({"question": text_[:300], "approved": yes})
            time.sleep(0.2)
        return {
            "seconds": round(time.monotonic() - started, 2),
            "state": "timeout" if stopped else row["state"],
            "reply": row["reply"] or "",
            "error": row["error"],
            "asked": asked,
        }

    def usage(self, cid: str) -> dict:
        """What Hermes itself counted for the conversation. `input` includes the cached part."""
        db = sqlite3.connect(f"file:{self.hermes_home / 'state.db'}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            rows = db.execute("SELECT * FROM sessions WHERE id LIKE ?", (f"%{cid}%",)).fetchall()
            ids = [row["id"] for row in rows]
            marks = ",".join("?" * len(ids))
            messages = db.execute(
                f"SELECT role, tool_name, tool_calls, content FROM messages WHERE session_id IN ({marks}) ORDER BY id",  # noqa: S608
                ids,
            ).fetchall()
        finally:
            db.close()
        total = lambda name: sum(row[name] or 0 for row in rows)  # noqa: E731
        cached, written = total("cache_read_tokens"), total("cache_write_tokens")
        calls = [
            call["function"] for m in messages if m["tool_calls"] for call in json.loads(m["tool_calls"])
        ]
        results = [str(m["content"] or "") for m in messages if m["role"] == "tool"]
        return {
            "model": rows[0]["model"] if rows else None,
            "model_calls": total("api_call_count"),
            "tool_calls": len(calls),
            "tools": sorted({call["name"] for call in calls}),
            "tool_errors": sum(map(failed, results)),
            "errors": [text[:600] for text in results if failed(text)],
            "input_tokens": total("input_tokens") + cached + written,
            "cached_tokens": cached,
            "output_tokens": total("output_tokens"),
            "reasoning_tokens": total("reasoning_tokens"),
            "steps": [{"name": c["name"], "arguments": c["arguments"]} for c in calls],
        }

    def auto_answered(self, cid: str) -> int:
        """Harmless steps on the screen that the gateway answered by itself."""
        db = sqlite3.connect(f"file:{self.home / 'jarvis.db'}?mode=ro", uri=True)
        try:
            return db.execute(
                "SELECT count(*) FROM events WHERE conversation_id=? AND kind='computer.step'", (cid,)
            ).fetchone()[0]
        finally:
            db.close()


def failed(result: str) -> bool:
    """A tool call that has to be repeated or worked around."""
    try:
        body = json.loads(result.split("\n\n", 1)[0])
    except ValueError:
        return result.startswith(("Error", "BLOCKED"))
    return isinstance(body, dict) and bool(
        body.get("error") or body.get("success") is False or body.get("ok") is False
    )
