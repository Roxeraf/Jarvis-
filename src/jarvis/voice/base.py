"""The provider interface. A provider handles audio, turns and interruptions and nothing else."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


class VoiceError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class Started:
    session_id: str
    input_rate: int
    output_rate: int


@dataclass(frozen=True)
class Audio:
    data: bytes


@dataclass(frozen=True)
class Interim:
    """Unfinished speech, for captions only."""

    text: str


@dataclass(frozen=True)
class TurnCommitted:
    """The final text of one spoken turn. Only this event may lead to an action."""

    turn_id: str
    text: str
    aside: bool = False


@dataclass(frozen=True)
class ReplyInterrupted:
    reply_id: str


@dataclass(frozen=True)
class ReplyDone:
    reply_id: str
    heard_text: str
    completed: bool


@dataclass(frozen=True)
class Ending:
    seconds_left: int


@dataclass(frozen=True)
class Closed:
    reason: str
    retryable: bool


VoiceEvent = Started | Audio | Interim | TurnCommitted | ReplyInterrupted | ReplyDone | Ending | Closed


class VoiceProvider(Protocol):
    name: str
    billable: bool

    async def connect(self) -> Started: ...

    def events(self) -> AsyncIterator[VoiceEvent]:
        """Yield events until the connection ends. The last one is always ``Closed``."""
        ...

    async def send_audio(self, pcm: bytes) -> None: ...

    async def speak(self, reply_id: str, text: str) -> None: ...

    async def cancel(self, reply_id: str) -> None: ...

    async def close(self) -> None: ...
