"""One voice call. It turns committed speech into ordinary messages and reads the answers aloud.

A call owns nothing. Messages and jobs live in the gateway, so ending, interrupting or losing a call
never stops accepted work, and the next call or the text client simply continues.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..chat import ChatService
from ..jobs import JobEngine
from ..store import Conflict, NotFound, Store, Subscription
from .base import (
    Audio,
    Closed,
    Ending,
    Interim,
    ReplyDone,
    ReplyInterrupted,
    TurnCommitted,
    VoiceError,
    VoiceProvider,
)

log = logging.getLogger("jarvis.voice")

RECONNECT_DELAYS = (0.5, 1, 2, 4, 8)
_FILLER = r"(?:ja|yes|ok|okay|bitte|please|jarvis|nein|no)"
_OBJECT = r"(?:\s+(?:das|es|ihn|sie|den auftrag|den job|it|that|the job))?"
CONFIRM = re.compile(
    rf"^(?:{_FILLER}\s+)*(?:ich\s+|i\s+)?(?:bestätigen?|bestätigt|genehmigen?|genehmigt|freigeben|"
    rf"confirm(?:ed)?|approved?){_OBJECT}(?:\s+{_FILLER})*$",
    re.IGNORECASE,
)
DECLINE = re.compile(
    rf"^(?:{_FILLER}\s+)*(?:ich\s+|i\s+)?(?:ablehnen|lehne|abgelehnt|decline[d]?|reject(?:ed)?)"
    rf"{_OBJECT}(?:\s+ab)?(?:\s+{_FILLER})*$",
    re.IGNORECASE,
)
TEXTS = {
    "de": {
        "approval": "Freigabe nötig. {title}. Sag bestätigen oder ablehnen.",
        "look": "Freigabe nötig. {title}. Bitte sieh sie dir in JARVIS an.",
        "approved": "Freigegeben.",
        "declined": "Abgelehnt.",
        "failed": "Das hat nicht geklappt. {error}",
    },
    "en": {
        "approval": "Approval needed. {title}. Say confirm or decline.",
        "look": "Approval needed. {title}. Please look at it in JARVIS.",
        "approved": "Approved.",
        "declined": "Declined.",
        "failed": "That did not work. {error}",
    },
}


def decision(text: str) -> bool | None:
    """An explicit spoken decision, or None. A plain "ja" is never enough to approve something."""
    words = " ".join(re.sub(r"[^\w\s]", " ", text).split())
    if CONFIRM.match(words) and not re.search(r"\b(nein|no)\b", words, re.IGNORECASE):
        return True
    return False if DECLINE.match(words) else None


def speakable(text: str) -> str:
    """Drop what sounds wrong when it is read aloud: code, links and Markdown signs."""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"^\s*(?:[-*+]|#+|\d+\.)\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\b([0-9a-f]{7})[0-9a-f]{5,33}\b", r"\1", text)
    return " ".join(re.sub(r"[*_`|>#]", "", text).split())


@dataclass
class Speech:
    text: str
    message_id: str | None = None
    approval_id: str | None = None
    digest: str | None = None  # the action that this speech described


class VoiceSession:
    def __init__(
        self,
        *,
        store: Store,
        chat: ChatService,
        engine: JobEngine,
        conversation: dict,
        client: str,
        language: str,
        provider_factory: Callable[[], VoiceProvider],
        send: Callable[[dict | bytes], Awaitable[None]],
        reconnect_delays: tuple[float, ...] = RECONNECT_DELAYS,
    ):
        self.store, self.chat, self.engine = store, chat, engine
        self.conversation, self.client = conversation, client
        self.texts = TEXTS.get(language, TEXTS["en"])
        self._factory, self._send, self._delays = provider_factory, send, reconnect_delays
        self.provider: VoiceProvider | None = None
        self._session_id = ""
        self._queue: deque[Speech] = deque()
        self._speaking: dict[str, Speech] = {}
        self._announced: dict[str, str | None] = {}  # approval to the digest of what was heard

    async def run(self) -> None:
        """Hold the call until it ends. Lost connections are replaced without repeating old speech."""
        cid = self.conversation["id"]
        events = Subscription(self.store, lambda e: e["conversation_id"] == cid and e["id"] is not None)
        speaker = asyncio.create_task(self._follow(events))
        failures = 0
        try:
            while True:
                try:
                    provider = self._factory()
                    started = await provider.connect()
                except VoiceError as exc:
                    if not exc.retryable or failures >= len(self._delays):
                        await self._send({"type": "ended", "reason": str(exc)})
                        return
                    await self._send({"type": "reconnecting", "reason": str(exc)})
                    await asyncio.sleep(exc.retry_after or self._delays[failures])
                    failures += 1
                    continue
                self.provider, self._session_id = provider, started.session_id
                self._speaking.clear()
                await self._send(
                    {
                        "type": "started",
                        "provider": provider.name,
                        "billable": provider.billable,
                        "input_rate": started.input_rate,
                        "output_rate": started.output_rate,
                    }
                )
                for approval in self.store.approvals([self.conversation["context"]]):
                    if approval["conversation_id"] == cid and approval["id"] not in self._announced:
                        self._announce(approval)
                await self._speak_next()
                closed = await self._listen(provider)
                self.provider = None
                await provider.close()
                if not closed.retryable or failures >= len(self._delays):
                    await self._send({"type": "ended", "reason": closed.reason})
                    return
                await self._send({"type": "reconnecting", "reason": closed.reason})
                await asyncio.sleep(self._delays[failures])
                failures += 1
        finally:
            speaker.cancel()
            events.close()
            if self.provider:
                with contextlib.suppress(Exception):
                    await self.provider.close()

    async def audio(self, pcm: bytes) -> None:
        if self.provider:
            with contextlib.suppress(VoiceError):  # the listener sees the same loss and reconnects
                await self.provider.send_audio(pcm)

    async def _listen(self, provider: VoiceProvider) -> Closed:
        async for event in provider.events():
            if isinstance(event, Audio):
                await self._send(event.data)
            elif isinstance(event, Interim):
                await self._send({"type": "interim", "text": event.text})
            elif isinstance(event, TurnCommitted):
                await self._turn(event)
            elif isinstance(event, ReplyInterrupted):
                # Only the speech stops. Whatever it talked about keeps running, and the text stays readable.
                self._queue.clear()
                await self._send({"type": "interrupted", "reply_id": event.reply_id})
            elif isinstance(event, ReplyDone):
                await self._reply_done(event)
            elif isinstance(event, Ending):
                await self._send({"type": "ending", "seconds": event.seconds_left})
            elif isinstance(event, Closed):
                return event
        return Closed("The call was lost", True)

    async def _turn(self, turn: TurnCommitted) -> None:
        await self._send({"type": "turn", "text": turn.text, "aside": turn.aside})
        if turn.aside:
            return
        choice = decision(turn.text)
        if choice is not None and await self._decide(choice):
            return
        # The provider's turn ID makes a repeated event the same message.
        with contextlib.suppress(Conflict):
            self.chat.send(
                self.store.conversation(self.conversation["id"]),
                turn.text,
                f"voice:{self._session_id}:{turn.turn_id}",
                source="voice",
            )

    async def _decide(self, approved: bool) -> bool:
        """Apply a spoken decision, but only to one single request that was read out to the end."""
        cid = self.conversation["id"]
        pending = [
            a for a in self.store.approvals([self.conversation["context"]]) if a["conversation_id"] == cid
        ]
        if len(pending) != 1 or pending[0]["id"] not in self._announced or pending[0]["kind"] != "job":
            return False
        try:
            await self.chat.approvals.decide(
                pending[0]["id"],
                approved,
                f"{self.client} (voice)",
                digest=self._announced[pending[0]["id"]],
            )
        except (Conflict, NotFound):
            return False
        await self._say(Speech(self.texts["approved" if approved else "declined"]))
        return True

    def _announce(self, approval: dict) -> None:
        # What happens on the computer or leaves it has to be seen, so only a coding task can be approved by voice.
        text = self.texts["approval" if approval["kind"] == "job" else "look"]
        self._queue.append(
            Speech(
                text.format(title=speakable(approval["title"])),
                approval_id=approval["id"],
                digest=self.chat.approvals.digest(approval),
            )
        )

    async def _follow(self, events: Subscription) -> None:
        while True:
            try:
                event = await events.get(3600)
            except TimeoutError:
                continue
            if event is None:
                return
            try:
                data = event["data"]
                if event["kind"] == "approval.requested":
                    approval = self.store.approval(data["approval_id"])
                    if approval["state"] == "pending":
                        self._announce(approval)
                        await self._speak_next()
                elif event["kind"] in ("message.completed", "message.failed"):
                    message = self.store.message(data["message_id"])
                    if message["source"] == "text":
                        continue  # typed on another device during the call
                    text = (
                        message["reply"]
                        if message["state"] == "completed"
                        else self.texts["failed"].format(error=message["error"] or "")
                    )
                    if text and (text := speakable(text)):
                        await self._say(Speech(text, message_id=message["id"]))
            except Exception:
                log.exception("A voice announcement failed")

    async def _say(self, speech: Speech) -> None:
        self._queue.append(speech)
        await self._speak_next()

    async def _speak_next(self) -> None:
        """Speak one thing at a time, because a new reply would cut off the current one."""
        if not self.provider or self._speaking or not self._queue:
            return
        speech = self._queue.popleft()
        reply_id = f"r-{secrets.token_hex(8)}"
        self._speaking[reply_id] = speech
        await self._send({"type": "speaking", "reply_id": reply_id, "text": speech.text})
        try:
            await self.provider.speak(reply_id, speech.text)
        except VoiceError:
            self._speaking.pop(reply_id, None)

    async def _reply_done(self, event: ReplyDone) -> None:
        speech = self._speaking.pop(event.reply_id, None)
        if speech and speech.message_id:
            self.store.update_message(speech.message_id, heard_text=event.heard_text)
        if speech and speech.approval_id and event.completed:
            self._announced[speech.approval_id] = speech.digest
        await self._send({"type": "spoken", "reply_id": event.reply_id, "completed": event.completed})
        await self._speak_next()
