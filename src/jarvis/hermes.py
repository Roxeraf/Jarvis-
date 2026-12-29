"""Client for the documented Hermes surfaces: the API server (Runs API) and the `hermes kanban` CLI."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx

from .config import Config, Context

REQUIRED_FEATURES = ("run_submission", "run_status", "run_events_sse", "run_stop", "run_steer")
TERMINAL_RUN = ("completed", "failed", "cancelled", "interrupted")


class HermesError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str = "", unsent: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        # Hermes certainly did not take the request: no connection, or an explicit "not now" answer.
        self.unsent = unsent or status in (429, 503)

    @property
    def retryable(self) -> bool:
        """True when sending the same request again with the same idempotency key makes sense."""
        return self.status is None or self.status in (429, 502, 503, 504)


class HermesClient:
    def __init__(self, context: Context, transport: httpx.AsyncBaseTransport | None = None):
        self.context = context
        # trust_env is off so that a system proxy never sees requests to the local Hermes instance.
        self._http = httpx.AsyncClient(
            base_url=context.hermes_url,
            headers={"Authorization": f"Bearer {context.hermes_key}"},
            timeout=httpx.Timeout(20, connect=5),
            transport=transport,
            trust_env=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _json(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise HermesError(
                f"Hermes cannot be reached at {self.context.hermes_url}",
                unsent=isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)),
            ) from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400:
            error = body.get("error") if isinstance(body, dict) else None
            error = error if isinstance(error, dict) else {"message": error or f"HTTP {response.status_code}"}
            raise HermesError(
                str(error.get("message")), status=response.status_code, code=str(error.get("code") or "")
            )
        return body

    async def status(self) -> dict:
        """Connection health and version, plus any feature this gateway needs that is missing."""
        try:
            health = await self._json("GET", "/health")
            capabilities = await self._json("GET", "/v1/capabilities")
        except HermesError as exc:
            return {"connected": False, "error": str(exc)}
        features = capabilities.get("features", {})
        missing = [name for name in REQUIRED_FEATURES if not features.get(name)]
        if not (features.get("runs_idempotency") or {}).get("durable"):
            missing.append("runs_idempotency")
        return {
            "connected": not missing,
            "version": health.get("version"),
            "missing": missing,
            "error": f"Hermes lacks: {', '.join(missing)}" if missing else None,
        }

    async def start_run(
        self, *, text: str, session_id: str, key: str, instructions: str, model: str = ""
    ) -> dict:
        body = {"input": text, "session_id": session_id, "instructions": instructions}
        if model:
            body["model"] = model
        return await self._json(
            "POST",
            "/v1/runs",
            headers={"Idempotency-Key": key},
            json=body,
        )

    async def run(self, run_id: str) -> dict:
        return await self._json("GET", f"/v1/runs/{run_id}")

    async def stop(self, run_id: str) -> dict:
        try:
            return await self._json("POST", f"/v1/runs/{run_id}/cancel", json={})
        except HermesError as exc:
            if exc.code != "run_not_cancellable" and exc.status != 409:
                raise
        return await self._json("POST", f"/v1/runs/{run_id}/stop", json={})

    async def steer(self, run_id: str, text: str) -> dict:
        return await self._json("POST", f"/v1/runs/{run_id}/steer", json={"input": text})

    async def approve(self, run_id: str, prompt_id: str, generation: int, choice: str) -> dict:
        return await self._json(
            "POST",
            f"/v1/runs/{run_id}/approval",
            json={"request_id": prompt_id, "execution_generation": generation, "choice": choice},
        )

    async def skip_question(self, run_id: str, prompt_id: str, generation: int) -> dict:
        """An empty answer is Hermes' documented way to leave a question of the model open."""
        return await self._json(
            "POST",
            f"/v1/runs/{run_id}/clarify",
            json={"request_id": prompt_id, "execution_generation": generation, "answer": ""},
        )

    async def resolve_unknown(self, run: dict) -> dict:
        return await self._json(
            "POST",
            f"/v1/runs/{run['run_id']}/resolve-unknown",
            json={"admission_id": run["admission_id"], "execution_generation": run["execution_generation"]},
        )

    async def cron_jobs(self) -> list[dict]:
        """Every job of Hermes' own scheduler, the finished ones included."""
        return (await self._json("GET", "/api/jobs", params={"include_disabled": "true"})).get("jobs") or []

    async def remove_cron_job(self, job_id: str) -> None:
        await self._json("DELETE", f"/api/jobs/{job_id}")

    async def events(self, run_id: str) -> AsyncIterator[dict]:
        """Live run events. The stream may end early; the run status stays the source of truth."""
        timeout = httpx.Timeout(20, read=45)  # Hermes sends a keepalive every 10 seconds
        try:
            async with self._http.stream("GET", f"/v1/runs/{run_id}/events", timeout=timeout) as response:
                if response.status_code != 200:
                    return
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            yield json.loads(line[5:])
                        except ValueError:
                            continue
        except httpx.HTTPError:
            return


async def hermes_cli(command: str, home: Path, *args: str, stdin: str = "", limit: float = 60) -> str:
    """Run one documented Hermes command in one Hermes home and return what it printed."""
    try:
        process = await asyncio.create_subprocess_exec(
            command,
            *args,
            env={**os.environ, "HERMES_HOME": str(home), "HERMES_NONINTERACTIVE": "1"},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise HermesError(f"Cannot run {command}: {exc}") from exc
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin.encode()), limit)
    except (TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise
    if process.returncode:
        problem = (err or out).decode(errors="replace").strip()[-300:]
        raise HermesError(f"hermes {' '.join(args[:2])}: {problem}")
    return out.decode(errors="replace")


class KanbanBoard:
    """Mirrors JARVIS jobs to Hermes Kanban cards through the documented CLI.

    A card belongs to the assignee ``jarvis-worker``. No Hermes agent has that name, so the Hermes
    dispatcher never starts one for it, and JARVIS claims and closes the card itself.
    """

    ASSIGNEE = "jarvis-worker"

    def __init__(self, config: Config, context: Context):
        self._command, self._home = config.hermes_command, context.hermes_home

    async def _run(self, *args: str) -> str:
        return await hermes_cli(self._command, self._home, "kanban", *args)

    async def create(self, job: dict) -> str:
        out = await self._run(
            "create",
            f"--idempotency-key={job['id']}",
            f"--assignee={self.ASSIGNEE}",
            f"--tenant={job['project']}",
            "--created-by=jarvis",
            f"--body={job['instructions']}",
            "--json",
            "--",
            job["title"],
        )
        return json.loads(out[out.index("{") :])["id"]

    async def show(self, card: str) -> dict:
        out = await self._run("show", card, "--json")
        body = json.loads(out[out.index("{") :])
        return body.get("task", body)

    async def claim(self, card: str, ttl: int) -> None:
        await self._run("claim", card, "--ttl", str(ttl))

    async def complete(self, card: str, summary: str, metadata: dict) -> None:
        await self._run(
            "complete", card, "--force", f"--summary={summary}", f"--metadata={json.dumps(metadata)}"
        )

    async def block(self, card: str, reason: str) -> None:
        await self._run("block", card, reason)

    async def archive(self, card: str) -> None:
        await self._run("archive", card)
