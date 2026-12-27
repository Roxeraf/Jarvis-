"""Child processes with a scrubbed environment, a time limit and reliable cleanup of the whole tree."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path

import psutil

# Everything else, such as API keys and tokens, never reaches a worker or a project's tests.
SAFE_ENV = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)
MAX_OUTPUT = 200_000


def clean_env(extra: Iterable[str] = (), **values: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in (*SAFE_ENV, *extra) if name in os.environ}
    return {**env, **values}


class Output:
    """Keeps the start and the end of a long output."""

    def __init__(self, limit: int = MAX_OUTPUT):
        self._head: list[str] = []
        self._tail: list[str] = []
        self._head_size = self._tail_size = self._dropped = 0
        self._half = limit // 2

    def add(self, text: str) -> None:
        if self._head_size < self._half:
            self._head.append(text)
            self._head_size += len(text)
            return
        self._tail.append(text)
        self._tail_size += len(text)
        while self._tail_size > self._half and len(self._tail) > 1:
            gone = self._tail.pop(0)
            self._tail_size -= len(gone)
            self._dropped += len(gone)

    def text(self) -> str:
        middle = f"\n[{self._dropped} characters left out]\n" if self._dropped else ""
        return "".join(self._head) + middle + "".join(self._tail)


def kill_tree(pid: int, started: float | None = None, grace: float = 3) -> bool:
    """Stop a process and its descendants. ``started`` protects against a reused process ID."""
    try:
        root = psutil.Process(pid)
        if started is not None and abs(root.create_time() - started) > 1:
            return False
        family = [*root.children(recursive=True), root]
    except psutil.Error:
        return False
    for process in family:
        with contextlib.suppress(psutil.Error):
            process.terminate()
    _, alive = psutil.wait_procs(family, timeout=grace)
    for process in alive:
        with contextlib.suppress(psutil.Error):
            process.kill()
    psutil.wait_procs(alive, timeout=grace)
    return True


class Child:
    def __init__(self, process: asyncio.subprocess.Process):
        self.process = process
        self.pid = process.pid
        try:
            self.started = psutil.Process(process.pid).create_time()
        except psutil.Error:
            self.started = time.time()

    async def stop(self) -> None:
        await asyncio.to_thread(kill_tree, self.pid, self.started)
        with contextlib.suppress(ProcessLookupError):
            await self.process.wait()


async def spawn(
    argv: Iterable[str], cwd: Path, env: dict[str, str], *, stdin: bool = False, merge_stderr: bool = True
) -> Child:
    options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        limit=16 * 1024 * 1024,
        stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        **options,
    )
    return Child(process)


async def run(
    argv: Iterable[str],
    cwd: Path,
    env: dict[str, str],
    *,
    limit_seconds: float,
    on_start: Callable[[Child], None] | None = None,
) -> tuple[int, str]:
    """Run a command to its end. Returns the exit code and output; 124 means that it ran too long."""
    try:
        child = await spawn(argv, cwd, env)
    except OSError as exc:
        return 127, f"Cannot start the command: {exc}"
    if on_start:
        on_start(child)
    output = Output()

    async def pump() -> int:
        while chunk := await child.process.stdout.read(65536):
            output.add(chunk.decode("utf-8", "replace"))
        return await child.process.wait()

    try:
        return await asyncio.wait_for(pump(), limit_seconds), output.text()
    except TimeoutError:
        return 124, output.text() + f"\n[stopped after {limit_seconds:.0f} seconds]"
    finally:
        # Also after a normal exit: tests may leave servers behind that would outlive the job.
        await child.stop()
