"""Workers do the work. JARVIS decides whether the result counts."""

from __future__ import annotations

from ..config import Config
from ..hermes import HermesClient
from .base import Review, Reviewer, Runner, Worker, WorkerBusy, WorkerResult, WorkerRun
from .claude_code import ClaudeCodeWorker
from .codex import CodexReviewer
from .hermes import HermesWorker
from .simulated import SimulatedReviewer, SimulatedWorker

__all__ = [
    "Review",
    "Reviewer",
    "Runner",
    "Worker",
    "WorkerBusy",
    "WorkerResult",
    "WorkerRun",
    "build_reviewers",
    "build_workers",
]


def build_workers(config: Config, clients: dict[str, HermesClient]) -> dict[str, Worker]:
    workers: dict[str, Worker] = {
        "claude-code": ClaudeCodeWorker(config.claude),
        "hermes": HermesWorker(clients, config.hermes_worker.model),
    }
    if config.enable_simulated:
        workers["simulated"] = SimulatedWorker()
    return workers


def build_reviewers(config: Config) -> dict[str, Reviewer]:
    reviewers: dict[str, Reviewer] = {"codex": CodexReviewer(config.codex)}
    if config.enable_simulated:
        reviewers["simulated"] = SimulatedReviewer()
    return reviewers
