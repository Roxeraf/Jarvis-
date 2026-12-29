"""Moves accepted messages to Hermes and brings the answers back.

A message is stored before anything is sent. Each one is submitted with its own ID as the Hermes
idempotency key, so after a crash the same message finds its original run instead of starting a second.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from pathlib import Path

from . import screen_rules
from .config import Config
from .hermes import TERMINAL_RUN, HermesClient, HermesError
from .store import Conflict, Store

log = logging.getLogger("jarvis.chat")

RETRY_DELAYS = (1, 2, 5, 10, 30)
KEY_RETENTION = 23 * 3600  # Hermes keeps idempotency keys for 24 hours


SILENT = "[SILENT]"
VERDICT = re.compile(r"^\W*VERDICT:\s*(ACCEPT|REJECT)\W*$", re.MULTILINE)


def split_verdict(reply: str) -> tuple[str | None, str | None]:
    """Take the machine-readable verdict out of a job report. Two different verdicts count as none."""
    found = set(VERDICT.findall(reply))
    return VERDICT.sub("", reply).strip() or None, found.pop().lower() if len(found) == 1 else None


def _on_screen(step: str, file: Path) -> tuple[str, str, str]:
    """Hermes asks about "click element #12". The jarvis-box plugin wrote down what that is, and where."""
    try:
        shown = json.loads(file.read_text("utf-8"))
        file.unlink()  # it describes this one step
        if shown["step"] == step:
            return shown["named"], shown["app"], shown["window"]
    except (OSError, ValueError, KeyError):
        pass
    return step, "", ""


class ChatService:
    def __init__(self, config: Config, store: Store, clients: dict[str, HermesClient]):
        self.config = config
        self.store = store
        self.clients = clients
        self._tasks: dict[str, asyncio.Task] = {}
        self._closing = False
        self.retry_delays = RETRY_DELAYS

    def start(self) -> None:
        for cid in dict.fromkeys(m["conversation_id"] for m in self.store.open_messages()):
            self._ensure(cid)

    async def close(self) -> None:
        self._closing = True
        for task in self._tasks.values():
            task.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    def send(self, conversation: dict, text: str, client_key: str, **kwargs) -> tuple[dict, bool]:
        message, created = self.store.accept_message(conversation, text, client_key, **kwargs)
        self._ensure(conversation["id"])
        return message, created

    def _ensure(self, cid: str) -> None:
        task = self._tasks.get(cid)
        if not self._closing and (task is None or task.done()):
            self._tasks[cid] = asyncio.create_task(self._drain(cid), name=f"chat-{cid}")

    async def _drain(self, cid: str) -> None:
        """Answer a conversation's messages one after another."""
        while True:
            message = self.store.one(
                "SELECT * FROM messages WHERE conversation_id=? AND state IN"
                " ('accepted','running') ORDER BY created_at, rowid LIMIT 1",
                cid,
            )
            if message is None:
                return
            try:
                await self._answer(message)
            except Exception:
                log.exception("Message %s failed", message["id"])
                self.store.update_message(
                    message["id"],
                    "message.failed",
                    state="failed",
                    error="Internal error. The gateway log has the details.",
                )

    def _instructions(self, conversation: dict, message: dict) -> str:
        context = self.config.contexts[conversation["context"]]
        lines = [f"You are answering in the {context.label} context of JARVIS."]
        project = self.config.projects.get(conversation["project"] or "")
        if project and project.context == conversation["context"]:
            lines.append(
                f"This conversation belongs to the project `{project.slug}` ({project.name})."
                + (f" {project.description}" if project.description else "")
                + f" Before you plan or decide something in it, look up what was decided earlier: `fact_store` with"
                f' `probe` and the entity "{project.slug}", then `session_search`. Say so when you find nothing.'
            )
        if message["source"] == "voice":
            lines.append(
                "This is a spoken conversation. Answer in one to three short sentences without Markdown,"
                " lists, links, colons or semicolons."
            )
        if message["kind"] == "job_report":
            lines.append(
                "This turn is an automatic report about a finished job, not a request from the person."
                " Do not start, steer or cancel jobs in it."
            )
        if message["kind"] == "follow_up":
            lines.append(
                "This turn is a follow-up that you agreed on with the person earlier, not a message from them. Do"
                " what it says now, within what you may do anyway. A reminder is always passed on. A check that"
                f" finds nothing the person needs to know or decide is answered with only {SILENT}. When the"
                " reason for a repeated follow-up is gone, remove it with `jarvis_follow_up`."
            )
        return "\n".join(lines)

    async def _submit(self, conversation: dict, message: dict, client: HermesClient) -> str | None:
        waited = False
        attempt = 0
        while True:
            message = self.store.message(message["id"])
            if message["state"] not in ("accepted", "running"):
                return None  # the person withdrew it while Hermes was away
            if message["submitted_at"] and time.time() - message["submitted_at"] > KEY_RETENTION:
                self.store.update_message(
                    message["id"],
                    "message.failed",
                    state="failed",
                    error=(
                        "Hermes may or may not have handled this request before the interruption. It was not sent again."
                    ),
                )
                return None
            if not message["submitted_at"]:
                message = self.store.update_message(message["id"], submitted_at=time.time())
            try:
                run = await client.start_run(
                    text=message["text"],
                    session_id=conversation["session_id"],
                    key=message["id"],
                    instructions=self._instructions(conversation, message),
                )
                return run["run_id"]
            except HermesError as exc:
                if not exc.retryable:
                    self.store.update_message(message["id"], "message.failed", state="failed", error=str(exc))
                    return None
                if exc.unsent:
                    self.store.update_message(message["id"], submitted_at=None)
                if not waited:
                    waited = True
                    self.store.update_message(message["id"], "message.waiting", error=str(exc))
            await asyncio.sleep(self.retry_delays[min(attempt, len(self.retry_delays) - 1)])
            attempt += 1

    async def _answer(self, message: dict) -> None:
        conversation = self.store.conversation(message["conversation_id"])
        client = self.clients[conversation["context"]]
        run_id = message["run_id"]
        if not run_id:
            # "running" is set first: a tool call from this very run may reach the gateway before
            # Hermes has answered the submission.
            self.store.update_message(message["id"], state="running")
            run_id = await self._submit(conversation, message, client)
            if run_id is None:
                return
            self.store.update_message(message["id"], "message.running", run_id=run_id, error=None)
        await self._follow(conversation, message["id"], run_id, client)

    async def _follow(self, conversation: dict, mid: str, run_id: str, client: HermesClient) -> None:
        context, cid = conversation["context"], conversation["id"]
        # The answer to a follow-up may turn out to be nothing, so it only shows when it is complete.
        live = self.store.message(mid)["kind"] != "follow_up"
        poll = asyncio.create_task(self._poll(conversation, mid, run_id, client))
        try:
            async for event in client.events(run_id):
                kind = event.get("event", "")
                if kind == "message.delta" and live:
                    self.store.broadcast(
                        context,
                        "message.delta",
                        {"message_id": mid, "delta": event.get("delta", "")},
                        conversation=cid,
                    )
                elif kind in ("tool.started", "tool.completed"):
                    self.store.emit(
                        context,
                        kind,
                        {"message_id": mid, "tool": event.get("tool"), "error": bool(event.get("error"))},
                        conversation=cid,
                    )
                if poll.done():
                    break
            await poll
        finally:
            poll.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll

    async def _poll(self, conversation: dict, mid: str, run_id: str, client: HermesClient) -> None:
        """Wait for the final status, surfacing approvals that Hermes asks for on the way."""
        delay = 0.3
        while True:
            try:
                run = await client.run(run_id)
            except HermesError as exc:
                if exc.status == 404:
                    self.store.update_message(
                        mid,
                        "message.failed",
                        state="failed",
                        error="Hermes no longer knows this run, so its result is unknown.",
                    )
                    return
                await asyncio.sleep(3)
                continue
            status = run.get("status")
            if status in TERMINAL_RUN:
                self._settle(mid, run_id, run)
                return
            if status == "unknown":
                await client.resolve_unknown(run)
                self._settle(
                    mid,
                    run_id,
                    {
                        "status": "interrupted",
                        "error": (
                            "Hermes restarted during this answer. Actions it already took may have happened."
                        ),
                    },
                )
                return
            for control in run.get("pending_controls") or []:
                if await self.surface(conversation, run_id, control):
                    delay = 0.3
            await asyncio.sleep(delay)
            delay = min(delay * 1.4, 2)

    async def surface(self, conversation: dict, run_id: str, control: dict) -> bool:
        """Show a question of Hermes to the person. True means that the gateway answered it by itself."""
        prompt = control.get("prompt_id") or control.get("request_id")
        if not prompt or control.get("execution_generation") is None:
            return False
        body = control.get("payload") if isinstance(control.get("payload"), dict) else control
        title = body.get("description") or "Hermes asks for permission"
        detail = str(body.get("command") or body.get("question") or "")
        if detail.endswith("(plugin approval rule)"):
            title, _, detail = title.partition("\n")
        payload = {"run_id": run_id, "prompt_id": prompt, "generation": control["execution_generation"]}
        if detail.startswith("computer_use: "):
            title = "Do this on your computer?"
            box = self.config.contexts[conversation["context"]].hermes_home / "box" / conversation["id"]
            step, app, window = _on_screen(detail.removeprefix("computer_use: "), box / "screen.json")
            if self._may_use_computer(conversation["id"]) and not screen_rules.needs_person(
                step, app, window
            ):
                with contextlib.suppress(HermesError):  # asked again with the next look at the run
                    await self.clients[conversation["context"]].approve(
                        run_id, prompt, control["execution_generation"], "once"
                    )
                    self.store.emit(
                        conversation["context"],
                        "computer.step",
                        {"step": step, "app": app},
                        conversation=conversation["id"],
                    )
                return True
            detail = f"{step}\nProgram: {app}, window: {window}" if app else step
        self.store.request_approval(
            context=conversation["context"],
            conversation_id=conversation["id"],
            kind="hermes",
            ref=f"{run_id}:{prompt}",
            title=title,
            detail=detail,
            payload=payload,
        )
        return False

    def _may_use_computer(self, conversation_id: str) -> bool:
        return bool(
            self.store.one(
                "SELECT 1 FROM approvals WHERE conversation_id=? AND kind='hermes' AND title=? AND state='approved'",
                conversation_id,
                screen_rules.QUESTION,
            )
        )

    def _settle(self, mid: str, run_id: str, run: dict) -> None:
        self.store.expire_approvals("hermes", f"{run_id}:")
        state = {"completed": "completed", "cancelled": "cancelled"}.get(run["status"], "failed")
        error = (
            None if state == "completed" else run.get("error") or f"Hermes ended this run as {run['status']}."
        )
        if isinstance(error, dict):
            error = error.get("message") or str(error)
        reply = run.get("output") or None
        message = self.store.message(mid)
        if message["kind"] == "job_report":
            reply, verdict = split_verdict(reply or "")
            with self.store.tx():
                self.store.update_job(
                    message["job_id"],
                    evaluation={
                        "status": "answered" if state == "completed" else "unavailable",
                        "verdict": verdict,
                        "error": error,
                    },
                )
        if message["kind"] == "follow_up" and (reply or "").strip().strip("`*.") == SILENT:
            reply = None
        self.store.update_message(
            mid,
            f"message.{state}",
            state=state,
            reply=reply,
            error=error,
            usage=run.get("usage"),
            runtime=run.get("runtime"),
        )

    async def stop(self, message: dict) -> dict:
        if message["state"] not in ("accepted", "running"):
            raise Conflict(f"Message is already {message['state']}")
        if not message["run_id"]:
            if message["submitted_at"]:
                raise Conflict("Hermes is receiving this message right now. Try again in a moment.")
            return self.store.update_message(message["id"], "message.cancelled", state="cancelled")
        conversation = self.store.conversation(message["conversation_id"])
        await self.clients[conversation["context"]].stop(message["run_id"])
        return self.store.message(message["id"])

    async def steer(self, message: dict, text: str) -> dict:
        if message["state"] != "running" or not message["run_id"]:
            raise Conflict("This answer is not running any more")
        conversation = self.store.conversation(message["conversation_id"])
        await self.clients[conversation["context"]].steer(message["run_id"], text)
        self.store.emit(
            conversation["context"],
            "message.steered",
            {"message_id": message["id"], "text": text},
            conversation=conversation["id"],
        )
        return message

    async def answer_approval(self, approval: dict, approved: bool) -> None:
        payload = approval["payload"]
        await self.clients[approval["context"]].approve(
            payload["run_id"], payload["prompt_id"], payload["generation"], "once" if approved else "deny"
        )
