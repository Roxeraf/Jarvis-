"""Wires the parts together. Tests replace the workers, the voice provider or the Hermes transport."""

from __future__ import annotations

import time
from collections.abc import Callable

from .chat import ChatService
from .config import Config, read_secrets
from .followups import FollowUps
from .hermes import HermesClient
from .jobs import JobEngine
from .memory import Memory
from .store import Store
from .tasks import HermesTasks
from .voice.base import VoiceError, VoiceProvider
from .voice.fish import FishDuplexProvider
from .voice.mock import MockVoiceProvider
from .workers import Reviewer, Worker, build_reviewers, build_workers


class Jarvis:
    def __init__(
        self,
        config: Config,
        *,
        clients: dict[str, HermesClient] | None = None,
        workers: dict[str, Worker] | None = None,
        reviewers: dict[str, Reviewer] | None = None,
        voice_factory: Callable[[], VoiceProvider] | None = None,
    ):
        self.config = config
        self.store = Store(config.db_path)
        self.clients = clients or {name: HermesClient(context) for name, context in config.contexts.items()}
        self.chat = ChatService(config, self.store, self.clients)
        self.engine = JobEngine(
            config,
            self.store,
            self.chat,
            workers or build_workers(config, self.clients),
            reviewers or build_reviewers(config),
        )
        self.approvals = self.chat.approvals
        self.approvals.engine = self.engine
        self.engine.runners["hermes-task"] = HermesTasks(self.engine, self.clients)
        self.memory = Memory(config)
        self.follow_ups = FollowUps(config, self.store, self.clients, self.chat)
        self._voice_factory = voice_factory
        self._fish_key = read_secrets(config.home).get("fish_api_key", "")
        self._cache: dict[str, tuple[float, object]] = {}

    async def start(self) -> None:
        self.chat.start()
        await self.engine.start()
        self.follow_ups.start()

    async def close(self) -> None:
        await self.follow_ups.close()
        await self.engine.close()
        await self.chat.close()
        for client in self.clients.values():
            await client.close()
        self.store.close()

    async def _cached(self, key: str, seconds: float, load):
        found = self._cache.get(key)
        if found is None or time.monotonic() - found[0] > seconds:
            found = (time.monotonic(), await load())
            self._cache[key] = found
        return found[1]

    async def hermes_status(self, context: str) -> dict:
        status = await self._cached(f"hermes:{context}", 5, self.clients[context].status)
        return {**status, "kanban_error": self.engine.kanban_error.get(context)}

    async def worker_status(self) -> list[dict]:
        async def load() -> list[dict]:
            rows = []
            for role, group in (("implements", self.engine.workers), ("reviews", self.engine.reviewers)):
                for name, worker in group.items():
                    ready, detail = await worker.available()
                    rows.append(
                        {
                            "name": name,
                            "role": role,
                            "available": ready,
                            "detail": detail,
                            "simulated": worker.simulated,
                        }
                    )
            return rows

        return await self._cached("workers", 60, load)

    def voice_status(self) -> dict:
        voice = self.config.voice
        if self._voice_factory or voice.provider == "mock":
            return {"provider": "mock", "available": True, "billable": False, "reason": None}
        reason = None
        if voice.provider == "off":
            reason = "Voice is switched off in config.toml"
        elif not self._fish_key:
            reason = "secrets.toml has no fish_api_key"
        elif not voice.spending_authorized:
            reason = "Fish calls cost money. Set voice.spending_authorized = true to allow them"
        return {
            "provider": voice.provider,
            "available": reason is None,
            "billable": voice.provider == "fish",
            "reason": reason,
        }

    def voice_provider(self) -> VoiceProvider:
        """Create the configured provider. There is never a fallback from one provider to another."""
        if self._voice_factory:
            return self._voice_factory()
        status = self.voice_status()
        if not status["available"]:
            raise VoiceError(status["reason"])
        if self.config.voice.provider == "mock":
            return MockVoiceProvider()
        return FishDuplexProvider(
            self.config.voice, self._fish_key, ("JARVIS", *(p.name for p in self.config.projects.values()))
        )
