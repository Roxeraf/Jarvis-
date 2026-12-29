"""Hermes itself as an implementation worker, through the same Runs API that answers conversations.

A job gets its own Hermes session. The `jarvis-box` plugin recognizes the session by its name, puts the
shell and file tools into the clone of that job, and refuses every other tool that could reach further.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Callable
from typing import Protocol

from ..hermes import TERMINAL_RUN, HermesClient, HermesError
from ..process import Output
from .base import WorkerBusy, WorkerResult, WorkerRun

POLL = 0.5


class Followed(Protocol):
    progress: Callable[[str, dict], None]
    take_steers: Callable[[], list[dict]]
    steer_delivered: Callable[[int], None]


ANSWER_WITHIN = 60.0  # Hermes may still be starting


class HermesWorker:
    name = "hermes"
    simulated = False
    runs_commands = True

    def __init__(self, clients: dict[str, HermesClient], model: str = ""):
        self.clients = clients
        self.model = model

    async def available(self) -> tuple[bool, str]:
        states = await asyncio.gather(*(client.status() for client in self.clients.values()))
        ready = [name for name, state in zip(self.clients, states, strict=True) if state["connected"]]
        return bool(ready), f"Connected: {', '.join(ready)}" if ready else str(states[0]["error"])

    async def patient(self, call):
        """Repeat a request that is safe to repeat while Hermes is away for a moment."""
        end = time.monotonic() + ANSWER_WITHIN
        while True:
            try:
                return await call()
            except HermesError as exc:
                if not exc.retryable or time.monotonic() > end:
                    raise
                await asyncio.sleep(1)

    async def abandon(self, job: dict) -> None:
        """Stop the run of an earlier attempt, so that two runs never work on the same job."""
        client, run_id = self.clients[job["context"]], job["worker_session"]
        try:
            run = await self.patient(lambda: client.run(run_id))
            if run.get("status") not in (*TERMINAL_RUN, "unknown"):
                await client.stop(run_id)
                await asyncio.wait_for(self._ended(client, run_id), ANSWER_WITHIN)
        except (HermesError, TimeoutError) as exc:
            if getattr(exc, "status", None) != 404:
                raise WorkerBusy("An earlier Hermes run of this job could not be stopped") from exc

    async def _ended(self, client: HermesClient, run_id: str) -> None:
        while (await self.patient(lambda: client.run(run_id))).get("status") not in (
            *TERMINAL_RUN,
            "unknown",
        ):
            await asyncio.sleep(POLL)

    async def implement(self, job: WorkerRun) -> WorkerResult:
        client = self.clients[job.context]
        box = {
            "work": str(job.cwd),
            "home": str(job.box.home),
            "temp": str(job.box.temp),
            "read": [str(path) for path in job.box.read],
        }
        # The plugin reads this file. It lies outside of everything that the job can write.
        (job.cwd.parent / "box.json").write_text(json.dumps(box), "utf-8")
        try:
            run = await self.patient(
                lambda: client.start_run(
                    text=job.prompt,
                    session_id=f"jarvis-{job.job_id}-{job.start}",
                    key=f"{job.job_id}:{job.start}:{job.round}",
                    instructions="You are the coding worker of one JARVIS job. The current folder is an isolated clone."
                    " Use your file and terminal tools. There is no network. Work without asking questions.",
                    model=self.model,
                )
            )
        except HermesError as exc:
            return WorkerResult(False, "", "", error=f"Hermes did not take the job: {exc}")
        run_id = run["run_id"]
        job.on_session(run_id)
        log = Output()
        try:
            async with asyncio.timeout(job.limit_seconds):
                run = await self.follow(client, run_id, job, log)
        except TimeoutError:
            return WorkerResult(
                False,
                "",
                log.text(),
                run_id,
                error=f"Hermes was stopped after {job.limit_seconds:.0f} seconds",
            )
        except HermesError as exc:
            return WorkerResult(False, "", log.text(), run_id, error=f"The Hermes run was lost: {exc}")
        finally:
            await asyncio.shield(self.stop(client, run_id))
        summary, error = str(run.get("output") or ""), run.get("error")
        log.add(f"\n{summary}\n")
        meta = {"usage": run.get("usage"), "runtime": run.get("runtime"), "run_id": run_id}
        if run.get("status") != "completed":
            text = error.get("message") if isinstance(error, dict) else error
            return WorkerResult(
                False, summary, log.text(), run_id, str(text or f"Hermes ended as {run.get('status')}"), meta
            )
        return WorkerResult(True, summary, log.text(), run_id, meta=meta)

    async def stop(self, client: HermesClient, run_id: str) -> None:
        with contextlib.suppress(HermesError):
            if (await client.run(run_id)).get("status") not in TERMINAL_RUN:
                await client.stop(run_id)

    async def deny(self, client: HermesClient, run_id: str, controls: list[dict]) -> None:
        """Nobody is asked in the middle of a coding job. What needs a question is outside of its limits."""
        for control in controls:
            prompt = control.get("prompt_id") or control.get("request_id")
            if prompt and control.get("execution_generation") is not None:
                await client.approve(run_id, prompt, control["execution_generation"], "deny")

    async def follow(self, client: HermesClient, run_id: str, job: Followed, log: Output, ask=None) -> dict:
        """Wait for the end of a run. ``ask`` gets the open questions of Hermes each time, and without it they are refused."""
        ask = ask or self.deny

        async def listen() -> None:
            async for event in client.events(run_id):
                if event.get("event") == "tool.started":
                    line = str(event.get("preview") or "")[:200]
                    log.add(f"[{event.get('tool')}] {line}\n")
                    job.progress("tool", {"tool": event.get("tool"), "target": line})

        listener = asyncio.create_task(listen())
        try:
            while True:
                run = await self.patient(lambda: client.run(run_id))
                if run.get("status") == "unknown":
                    await client.resolve_unknown(run)
                    return {"status": "interrupted", "error": "Hermes restarted during the job"}
                if run.get("status") in TERMINAL_RUN:
                    return run
                await ask(client, run_id, run.get("pending_controls") or [])
                for steer in job.take_steers():
                    await client.steer(run_id, steer["text"])
                    job.steer_delivered(steer["id"])
                await asyncio.sleep(POLL)
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
