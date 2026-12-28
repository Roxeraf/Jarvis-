"""The small interface that every implementation and review worker follows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..process import Child
from ..sandbox import Box


class WorkerBusy(Exception):
    """An earlier attempt may still be working, so a new one must not begin."""


@dataclass
class WorkerRun:
    job_id: str
    context: str
    start: int  # a new number for each start, for names that must not repeat
    round: int  # 0 for the first try, then one per repair
    cwd: Path
    box: Box  # what the worker may touch. A worker adds only what its own program needs.
    prompt: str
    limit_seconds: float
    test_command: tuple[str, ...]
    on_start: Callable[[Child], None]
    on_session: Callable[
        [str], None
    ]  # remembers a run outside of this process, so that it can be stopped later
    progress: Callable[[str, dict], None]
    take_steers: Callable[[], list[dict]]
    steer_delivered: Callable[[int], None]
    resume: str | None = None


@dataclass
class WorkerResult:
    """What a worker says about itself. It is recorded, but it never decides whether a job succeeded."""

    ok: bool
    summary: str
    log: str
    session: str | None = None
    error: str | None = None
    meta: dict = field(default_factory=dict)


@dataclass
class Review:
    verdict: str  # approve | request_changes | unavailable
    summary: str
    log: str
    meta: dict = field(default_factory=dict)


class Worker(Protocol):
    name: str
    simulated: bool

    async def available(self) -> tuple[bool, str]: ...

    async def implement(self, run: WorkerRun) -> WorkerResult: ...


class Reviewer(Protocol):
    name: str
    simulated: bool

    async def available(self) -> tuple[bool, str]: ...

    async def review(self, run: WorkerRun) -> Review: ...


class Runner(Protocol):
    """Work without a git repository. It shares approval, states, events, evidence and cancelling with coding jobs.

    ``run`` does the whole work and ends it with ``JobEngine.finish``. Cancelling raises ``CancelledError`` in it.
    """

    name: str
    simulated: bool
    repeatable: bool  # False: after an interruption the job is never started again, because it may have acted

    async def available(self) -> tuple[bool, str]: ...

    async def run(self, job: dict) -> None: ...
