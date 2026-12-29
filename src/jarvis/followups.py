"""Reminders and follow-ups that JARVIS agreed on with the person.

The scheduler of Hermes is the clock and the only storage. Its job runs an empty script, so waiting costs no
model call. When a job came due, the gateway writes the follow-up into the conversation where it was agreed.
JARVIS then answers it there with its usual identity, memory, tools and approvals.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta

from .chat import ChatService
from .config import Config, FollowUpRules
from .hermes import HermesClient, HermesError, hermes_cli
from .store import NotFound, Store, fingerprint

log = logging.getLogger("jarvis.followups")

SCRIPT = "jarvis_clock.py"
NAME = re.compile(r"^jarvis (conv_[0-9a-f]{16}) ([0-9a-f]{16})$")
POLL_SECONDS = 20
MOST_TIMES = 60
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
HELP = (
    "Use one of: `in 2h`, `in 3d`, `today 18:00`, `tomorrow 09:00`, `2027-01-31 09:00`, `every 6h`, `every 2d`,"
    " `every day 09:00`, `every weekday 09:00`, `every monday 09:00`"
)


class Refused(Exception):
    """The follow-up breaks a rule. The text tells the model what is possible."""


def schedule(when: str, now: datetime) -> tuple[str, bool]:
    """Translate `when` into a schedule of Hermes, and say whether it repeats."""
    words = when.strip().lower().split()
    if len(words) == 2 and (found := re.fullmatch(r"(\d{1,4})(m|h|d)", words[1])):
        amount, unit = int(found[1]), found[2]
        if words[0] == "in" and amount:
            delta = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}[
                unit
            ] * amount
            return _once(now + delta, now), False
        if words[0] == "every" and amount and unit != "m":
            return f"every {amount}{unit}", True
        if words[0] == "every":
            raise Refused("A follow-up can come once an hour at most")
    if len(words) == 2 and (clock := CLOCK.match(words[1])):
        hour, minute = int(clock[1]), int(clock[2])
        day = {"today": now, "tomorrow": now + timedelta(days=1)}.get(words[0])
        if day is None:
            try:
                day = datetime.strptime(words[0], "%Y-%m-%d").replace(tzinfo=now.tzinfo)
            except ValueError:
                raise Refused(HELP) from None
        # astimezone() takes the offset of that day, which differs from today's after a clock change.
        at = datetime(day.year, day.month, day.day, hour, minute).astimezone()
        return _once(at, now), False
    if len(words) == 3 and words[0] == "every" and (clock := CLOCK.match(words[2])):
        names = {"day": "*", "weekday": "1-5", **{day: str((i + 1) % 7) for i, day in enumerate(DAYS)}}
        if words[1] in names:
            return f"{int(clock[2])} {int(clock[1])} * * {names[words[1]]}", True
    raise Refused(HELP)


def _once(at: datetime, now: datetime) -> str:
    if at <= now:
        raise Refused(f"That time has passed. It is {now:%A, %Y-%m-%d %H:%M} now")
    if at - now > timedelta(days=366):
        raise Refused("A follow-up can lie one year ahead at most")
    return at.isoformat(timespec="seconds")


def quiet(rules: FollowUpRules, now: datetime) -> bool:
    if rules.quiet is None:
        return False
    start, end = rules.quiet
    minute = now.hour * 60 + now.minute
    return start <= minute < end if start < end else minute >= start or minute < end


class FollowUps:
    def __init__(self, config: Config, store: Store, clients: dict[str, HermesClient], chat: ChatService):
        self.config = config
        self.store = store
        self.clients = clients
        self.chat = chat
        self._task: asyncio.Task | None = None
        self._adding = asyncio.Lock()

    def start(self) -> None:
        self._task = asyncio.create_task(self._watch(), name="follow-ups")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _watch(self) -> None:
        while True:
            for context in self.config.contexts:
                try:
                    await self.tick(context)
                except HermesError:
                    pass  # Hermes is away. It keeps its schedule, so nothing is lost
                except Exception:
                    log.exception("Follow-ups of %s", context)
            await asyncio.sleep(POLL_SECONDS)

    async def _jobs(self, context: str) -> list[tuple[dict, str, str]]:
        """Our jobs in the scheduler of Hermes, with their conversation and key. Other jobs stay untouched."""
        found = []
        for job in await self.clients[context].cron_jobs():
            name = NAME.match(str(job.get("name") or ""))
            if name and job.get("script") == SCRIPT:
                found.append((job, name[1], name[2]))
        return found

    @staticmethod
    def _view(job: dict, conversation: str) -> dict:
        repeats = (job.get("schedule") or {}).get("kind") != "once"
        times = job.get("repeat") or {}
        left = max(0, times["times"] - times.get("completed", 0)) if repeats and times.get("times") else None
        return {
            "id": job["id"],
            "conversation_id": conversation,
            "text": job.get("prompt") or "",
            "next_at": job.get("next_run_at"),
            "repeats": job.get("schedule_display") if repeats else None,
            "times_left": left,
        }

    async def list(self, context: str) -> list[dict]:
        rows = [self._view(job, cid) for job, cid, _ in await self._jobs(context) if job.get("next_run_at")]
        return sorted(rows, key=lambda row: datetime.fromisoformat(row["next_at"]))

    async def add(self, conversation: dict, message: dict, *, when: str, text: str, times: int) -> dict:
        """Agree on one follow-up. The same call during the same request gives the same follow-up."""
        context = conversation["context"]
        plan, repeats = schedule(when, datetime.now().astimezone())
        if repeats and not 1 <= times <= MOST_TIMES:
            raise Refused(f"Say in `times` after how many times it ends, {MOST_TIMES} at most")
        key = fingerprint(message["id"], when.strip().lower(), text)[:16]
        name = f"jarvis {conversation['id']} {key}"
        async with self._adding:
            jobs = await self._jobs(context)
            if not any(mark == key for _, _, mark in jobs):
                active = sum(bool(job.get("next_run_at")) for job, _, _ in jobs)
                if active >= self.config.follow_ups.active:
                    raise Refused(
                        f"{active} follow-ups are waiting already. Remove one that is no longer needed"
                    )
                await self._create(
                    self.config.hermes_command,
                    self.config.contexts[context].hermes_home,
                    "cron", "create", f"--name={name}", f"--script={SCRIPT}", "--no-agent", "--deliver=local",
                    "--catch-up=on", *([f"--repeat={times}"] if repeats else []), "--", plan, text,
                )  # fmt: skip
                jobs = await self._jobs(context)
        found = next((self._view(job, cid) for job, cid, mark in jobs if mark == key), None)
        if found is None:
            raise HermesError("Hermes did not keep the follow-up")
        self.store.emit(context, "follow_up.added", found, conversation=conversation["id"])
        return found

    @staticmethod
    async def _create(*args, **options) -> None:
        try:
            await hermes_cli(*args, **options)
        except TimeoutError as exc:
            raise HermesError("Hermes took too long to plan the follow-up") from exc

    async def remove(self, context: str, fid: str) -> None:
        for job, cid, _ in await self._jobs(context):
            if job["id"] == fid:
                await self.clients[context].remove_cron_job(fid)
                self.store.emit(context, "follow_up.removed", {"id": fid}, conversation=cid)
                return
        raise NotFound("Follow-up not found")

    def _told(self, context: str) -> int:
        """How many repeated follow-ups came in the last 24 hours."""
        return self.store.one(
            "SELECT COUNT(*) AS n FROM messages JOIN conversations c ON c.id=conversation_id"
            " WHERE c.context=? AND kind='follow_up' AND client_key LIKE 'followup:r:%' AND messages.created_at>?",
            context,
            time.time() - 24 * 3600,
        )["n"]

    async def tick(self, context: str) -> None:
        rules = self.config.follow_ups
        for job, cid, _ in await self._jobs(context):
            if not (ran := job.get("last_run_at")):
                continue
            repeats = (job.get("schedule") or {}).get("kind") != "once"
            key = f"followup:{'r' if repeats else 'o'}:{job['id']}:{ran}"
            told = self.store.one(
                "SELECT id FROM messages WHERE conversation_id=? AND client_key=?", cid, key
            )
            if not told:
                # A time that the person chose is kept. What repeats waits for the morning, and only its
                # latest run counts, so nothing piles up.
                if repeats and (quiet(rules, datetime.now()) or self._told(context) >= rules.per_day):
                    continue
                self.chat.send(
                    self.store.conversation(cid), self._text(job), key, kind="follow_up", source="follow_up"
                )
            if not job.get("next_run_at"):
                await self.clients[context].remove_cron_job(job["id"])

    @staticmethod
    def _text(job: dict) -> str:
        agreed = str(job.get("created_at") or "")[:10]
        due = str((job.get("schedule") or {}).get("run_at") or job["last_run_at"])[:16].replace("T", " ")
        return f"[JARVIS follow-up {job['id']}] Agreed on {agreed}, due {due}:\n{job.get('prompt') or ''}"
