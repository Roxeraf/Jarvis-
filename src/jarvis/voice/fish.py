"""Fish Audio Duplex (`/v1/duplex/converse`, model live-3): binary WebSocket frames with MessagePack maps.

Protocol: https://docs.fish.audio/api-reference/endpoint/websocket/duplex-api-converse
The API key stays on this server. Sessions are billed by the second while they are open.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import msgpack
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from ..config import VoiceConfig
from .base import (
    Audio,
    Closed,
    Ending,
    Interim,
    ReplyDone,
    ReplyInterrupted,
    Started,
    TurnCommitted,
    VoiceError,
    VoiceEvent,
)

SAMPLE_RATE = 24000
TEXT_BYTES = 4000  # one reply.text frame may carry 4,096 bytes
CLOSE_REASONS = {
    1000: ("The voice service ended the call", False),
    1009: ("A frame was too large", False),
    1012: ("The voice service is restarting", True),
    4002: ("The spend limit of the Fish API key is reached", False),
    4400: ("The voice service rejected a message", False),
    4408: ("The call was idle for too long", False),
    4409: ("Audio was not read fast enough", True),
    4413: ("The call reached its time limit", False),
    4429: ("The voice service is busy", True),
    4500: ("The voice service failed", True),
}
REFUSALS = {
    401: "The Fish API key is missing or invalid",
    402: "The Fish account has no credit left",
    403: "The Fish API key lacks the realtime:write scope",
    429: "Fish is at its call limit",
}


def split_text(text: str, limit: int = TEXT_BYTES) -> list[str]:
    parts, current = [], ""
    for char in text:
        if len((current + char).encode()) > limit:
            parts.append(current)
            current = ""
        current += char
    return [*parts, current]


class FishDuplexProvider:
    name = "fish"
    billable = True

    def __init__(self, config: VoiceConfig, api_key: str, keyterms: tuple[str, ...] = ()):
        self._config = config
        self._key = api_key
        self._keyterms = [k[:32] for k in keyterms][:100]
        self._socket: ClientConnection | None = None
        self._error = ""

    async def _send(self, **message) -> None:
        if self._socket is None:
            raise VoiceError("The call is not connected")
        try:
            await self._socket.send(msgpack.packb(message, use_bin_type=True))
        except ConnectionClosed as exc:
            raise VoiceError("The call has ended") from exc

    @staticmethod
    def _decode(frame: str | bytes) -> dict:
        if isinstance(frame, str):
            return {}
        try:
            message = msgpack.unpackb(frame, raw=False)
        except (ValueError, msgpack.exceptions.UnpackException):
            return {}
        return message if isinstance(message, dict) else {}

    async def connect(self) -> Started:
        try:
            self._socket = await connect(
                self._config.url,
                additional_headers={"Authorization": f"Bearer {self._key}"},
                max_size=1024 * 1024,
                open_timeout=10,
            )
        except InvalidStatus as exc:
            status = exc.response.status_code
            after = exc.response.headers.get("Retry-After", "")
            raise VoiceError(
                REFUSALS.get(status, f"Fish refused the call (HTTP {status})"),
                retryable=status == 429 or status >= 500,
                retry_after=float(after) if after.isdigit() else None,
            ) from exc
        except (OSError, InvalidHandshake, TimeoutError) as exc:
            raise VoiceError("Fish cannot be reached", retryable=True) from exc
        start = {
            "type": "session.start",
            "language": self._config.language,
            "audio": {"encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE, "noise_cancellation": True},
            "turns": {"eager": False, "interim": True, "backchannel": True},
            "keyterms": self._keyterms,
            "playback": {"delay_ms": 260},
            "session_ending": True,
        }
        if self._config.voice_id:
            start["voice"] = {"reference_id": self._config.voice_id}
        try:
            await self._send(**start)
            async with asyncio.timeout(15):
                async for frame in self._socket:
                    message = self._decode(frame)
                    if message.get("type") == "session.started":
                        audio = message.get("audio", {})
                        return Started(
                            message["session_id"],
                            audio.get("sample_rate", SAMPLE_RATE),
                            audio.get("output_sample_rate", SAMPLE_RATE),
                        )
                    if message.get("type") == "error":
                        self._error = str(message.get("message", ""))
        except TimeoutError as exc:
            await self.close()
            raise VoiceError("Fish did not start the call in time", retryable=True) from exc
        except (ConnectionClosed, VoiceError):
            pass
        await self.close()
        raise VoiceError(self._error or "Fish closed the call before it started", retryable=not self._error)

    async def events(self) -> AsyncIterator[VoiceEvent]:
        code = 1000
        try:
            async for frame in self._socket:
                event = self._translate(self._decode(frame))
                if event is not None:
                    yield event
        except ConnectionClosed:
            pass
        if self._socket.close_code:
            code = self._socket.close_code
        reason, retryable = CLOSE_REASONS.get(code, (f"The call was lost (code {code})", True))
        yield Closed(f"{reason}: {self._error}" if self._error and code != 1000 else reason, retryable)

    def _translate(self, message: dict) -> VoiceEvent | None:
        kind = message.get("type")
        if kind == "audio":
            return Audio(message["data"])
        if kind == "turn.interim":
            return Interim(message.get("text") or "")
        if kind == "turn.committed" and (message.get("text") or "").strip():
            return TurnCommitted(message["turn_id"], message["text"].strip(), message.get("kind") == "aside")
        if kind == "reply.interrupted":
            return ReplyInterrupted(message["reply_id"])
        if kind == "reply.done":
            return ReplyDone(
                message["reply_id"], message.get("heard_text") or "", message.get("status") == "completed"
            )
        if kind == "session.ending":
            return Ending(int(message.get("in_s") or 0))
        if kind == "error" and not message.get("recoverable"):
            self._error = str(message.get("message", ""))
        return None

    async def send_audio(self, pcm: bytes) -> None:
        await self._send(type="audio", data=pcm)

    async def speak(self, reply_id: str, text: str) -> None:
        parts = split_text(text)
        for index, part in enumerate(parts):
            await self._send(type="reply.text", reply_id=reply_id, text=part, last=index == len(parts) - 1)

    async def cancel(self, reply_id: str) -> None:
        await self._send(type="reply.cancel", reply_id=reply_id)

    async def close(self) -> None:
        if self._socket is not None:
            await self._socket.close()
