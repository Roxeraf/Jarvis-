"""Hermes' own work in the background: research, files and everyday tasks without a git repository.

A task runs in a Hermes session of its own and in the folder of the conversation that asked for it. JARVIS
notes which files really changed. What Hermes says about its work is stored as its own words.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from .hermes import HermesClient, HermesError
from .jobs import JobEngine
from .process import Output
from .workers.hermes import HermesWorker

LIMIT_SECONDS = 1800.0
MAX_FILES = 2000
MAX_HASHED = 50 * 1024 * 1024


def snapshot(folder: Path) -> dict[str, tuple[int, str]]:
    """Size and digest of each regular file. Links are left out, because they may point anywhere."""
    found: dict[str, tuple[int, str]] = {}
    if folder.is_symlink() or not folder.is_dir():
        return found
    for root, _, names in os.walk(folder):  # does not follow links to folders
        for name in names:
            path = Path(root, name)
            if path.is_symlink() or not path.is_file():
                continue
            size = path.stat().st_size
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if size <= MAX_HASHED else f"size {size}"
            found[path.relative_to(folder).as_posix()] = (size, digest)
            if len(found) >= MAX_FILES:
                return found
    return found


@dataclass
class _Feed:
    engine: JobEngine
    job: dict

    def progress(self, kind: str, data: dict) -> None:
        job = self.job
        self.engine.store.emit(
            job["context"], f"job.{kind}", data, job=job["id"], conversation=job["conversation_id"]
        )

    def take_steers(self) -> list[dict]:
        return self.engine.take_steers(self.job["id"])

    def steer_delivered(self, steer: int) -> None:
        self.engine.store.set_steer(steer, "delivered")


class HermesTasks:
    name = "hermes-task"
    simulated = False
    repeatable = True  # it only changes files in its own folder, and questions of Hermes wait for the person

    def __init__(self, engine: JobEngine, clients: dict[str, HermesClient]):
        self.engine = engine
        self.clients = clients
        self.hermes = HermesWorker(clients)
        self.limit_seconds = LIMIT_SECONDS

    async def available(self) -> tuple[bool, str]:
        return await self.hermes.available()

    async def run(self, job: dict) -> None:
        store, jid = self.engine.store, job["id"]
        client = self.clients[job["context"]]
        if job["worker_session"]:
            await self.hermes.abandon(job)
        conversation = store.conversation(job["conversation_id"])
        folder = self.engine.config.files / job["context"] / conversation["id"]
        start = self.engine.starts(jid)
        before = await asyncio.to_thread(snapshot, folder)
        run = await self.hermes.patient(
            lambda: client.start_run(
                text=job["instructions"],
                session_id=f"jarvis-task-{jid}-{start}-{conversation['id']}",
                key=f"{jid}:{start}",
                instructions="You work on one background task of JARVIS. Finish it without asking questions. Save results"
                " as files in the current folder, and end with a short summary that names them.",
                model=self.engine.config.hermes_worker.model,
            )
        )
        run_id = run["run_id"]
        store.update_job(jid, worker_session=run_id)

        approvals = self.engine.chat.approvals

        async def ask(_client: HermesClient, run_id: str, controls: list[dict]) -> None:
            approvals.reconcile(run_id, controls)
            for control in controls:
                await self.engine.chat.surface(conversation, run_id, control)

        log, error = Output(), None
        try:
            async with asyncio.timeout(self.limit_seconds):
                run = await self.hermes.follow(client, run_id, _Feed(self.engine, job), log, ask)
            if run.get("status") != "completed":
                error = run.get("error") or f"Hermes ended as {run.get('status')}"
                error = str(error.get("message") if isinstance(error, dict) else error)
        except TimeoutError:
            run, error = {}, f"Hermes was stopped after {self.limit_seconds:.0f} seconds"
        except HermesError as exc:
            run, error = {}, f"The Hermes run was lost: {exc}"
        finally:
            approvals.reconcile(run_id, [])
            await asyncio.shield(self.hermes.stop(client, run_id))

        after = await asyncio.to_thread(snapshot, folder)
        changed = {name: state for name, state in after.items() if before.get(name) != state}
        count = f"{len(changed)} new or changed file{'' if len(changed) == 1 else 's'}"
        summary = str(run.get("output") or "")
        log.add(f"\n{summary}\n")
        with store.tx():
            store.update_job(jid, summary=summary[:4000] or None)
            meta = {"usage": run.get("usage"), "runtime": run.get("runtime"), "run_id": run_id}
            store.add_evidence(job, "worker_log", "Hermes' own report", log.text(), meta=meta)
            store.add_evidence(
                job,
                "files",
                count,
                "\n".join(f"{digest[:16]}  {size} bytes  {name}" for name, (size, digest) in changed.items()),
                meta={"folder": str(folder), "files": list(changed)[:200]},
            )
        if error:
            self.engine.finish(jid, "failed", error)
        else:
            self.engine.finish(jid, "succeeded", f"Hermes finished. JARVIS recorded {count}")
