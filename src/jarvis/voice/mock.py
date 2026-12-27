"""A provider without audio, network or cost. Tests and the web client feed it finished turns."""

from __future__ import annotations

import asyncio
import itertools
import secrets
from collections.abc import AsyncIterator

from .base import Closed, ReplyDone, ReplyInterrupted, Started, TurnCommitted, VoiceEvent


class MockVoiceProvider:
    name = "mock"
    billable = False
    _sessions = itertools.count(1)

    def __init__(self, *, auto_finish: bool = True):
        self.spoken: list[tuple[str, str]] = []
        self.cancelled: list[str] = []
        self.audio_bytes = 0
        self._auto_finish = auto_finish
        self._queue: asyncio.Queue[VoiceEvent] = asyncio.Queue()
        self._turns = itertools.count(1)

    async def connect(self) -> Started:
        self.session_id = f"mock-{next(self._sessions)}-{secrets.token_hex(4)}"
        return Started(self.session_id, 24000, 24000)

    async def events(self) -> AsyncIterator[VoiceEvent]:
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, Closed):
                return

    async def send_audio(self, pcm: bytes) -> None:
        self.audio_bytes += len(pcm)

    async def speak(self, reply_id: str, text: str) -> None:
        self.spoken.append((reply_id, text))
        if self._auto_finish:
            self.push(ReplyDone(reply_id, text, True))

    async def cancel(self, reply_id: str) -> None:
        self.cancelled.append(reply_id)

    async def close(self) -> None:
        self.push(Closed("closed", False))

    # Controls for tests and the mock mode of the web client.

    def push(self, event: VoiceEvent) -> None:
        self._queue.put_nowait(event)

    def say(self, text: str, *, turn_id: str | None = None, aside: bool = False) -> None:
        self.push(TurnCommitted(turn_id or f"t{next(self._turns)}", text, aside))

    def interrupt(self, reply_id: str, heard: str) -> None:
        self.push(ReplyInterrupted(reply_id))
        self.push(ReplyDone(reply_id, heard, False))
