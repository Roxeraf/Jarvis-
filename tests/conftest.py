"""A temporary JARVIS with a real git repository, real SQLite, real child processes and a fake Hermes."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from jarvis import HERMES_VERSION
from jarvis.api import create_app
from jarvis.app import Jarvis
from jarvis.config import hash_token, load
from jarvis.hermes import HermesClient

TOKENS = {"all": "all-token-0123456789abcdefghij", "biz": "biz-token-0123456789abcdefghij"}
ORIGIN = "http://localhost:8787"
CHECK = "import pathlib,sys; print('checking'); sys.exit(pathlib.Path('SIMULATED_BREAKAGE').exists())"


def sh(cwd: Path, *argv: str) -> str:
    return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    sh(path, "git", "init", "-q", "-b", "main")
    (path / "README.md").write_text("demo\n")
    sh(path, "git", "add", ".")
    sh(path, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
    return path


class FakeHermes:
    """The parts of the Hermes Runs API that the gateway relies on, with a scripted brain."""

    def __init__(self):
        self.down = False
        self.runs: dict[str, dict] = {}
        self.keys: dict[str, str] = {}
        self.requests: list[dict] = []
        self.cron: dict[str, dict] = {}
        self.answers: list[str] = []  # to questions about approvals
        self.brain = self.default_brain

    async def default_brain(self, body: dict, run: dict) -> str:
        return "Fine.\nVERDICT: ACCEPT" if "VERDICT: ACCEPT" in body["input"] else f"Echo: {body['input']}"

    async def _think(self, run: dict, body: dict) -> None:
        try:
            run["output"] = await self.brain(body, run)
            run["status"] = "completed"
            run["usage"] = {"input_tokens": 10, "output_tokens": 5}
        except asyncio.CancelledError:
            run["status"] = "cancelled"
        except Exception as exc:
            run.update(status="failed", error=str(exc))

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        path, body = request.url.path, json.loads(request.content or b"{}")
        if path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": HERMES_VERSION})
        if path == "/v1/capabilities":
            names = ("run_submission", "run_status", "run_events_sse", "run_stop", "run_steer")
            features = {**dict.fromkeys(names, True), "runs_idempotency": {"durable": True}}
            return httpx.Response(200, json={"features": features})
        if path == "/api/jobs":
            return httpx.Response(200, json={"jobs": list(self.cron.values())})
        if path.startswith("/api/jobs/") and request.method == "DELETE":
            return httpx.Response(200, json={"ok": bool(self.cron.pop(path.split("/")[3], None))})
        if path == "/v1/runs":
            key = request.headers["Idempotency-Key"]
            if key not in self.keys:
                run_id = f"run_{len(self.runs) + 1}"
                self.keys[key] = run_id
                self.requests.append(body)
                run = {"run_id": run_id, "status": "running", "pending_controls": [], "steers": []}
                self.runs[run_id] = run
                run["task"] = asyncio.create_task(self._think(run, body))
            return httpx.Response(202, json={"run_id": self.keys[key], "status": "started"})
        run = self.runs.get(path.split("/")[3])
        if run is None:
            return httpx.Response(404, json={"error": {"message": "no run"}})
        action = path.split("/")[4] if path.count("/") > 3 else ""
        if action == "events":
            return httpx.Response(200, text="")
        if action == "cancel":
            return httpx.Response(409, json={"error": {"message": "running", "code": "run_not_cancellable"}})
        if action == "stop":
            run["task"].cancel()
        if action == "steer":
            run["steers"].append(body["input"])
        if action == "approval":
            run["pending_controls"] = []
            run["choice"] = body
            self.answers.append(body["choice"])
        return httpx.Response(200, json={k: v for k, v in run.items() if k != "task"})


@pytest.fixture
def hermes():
    return FakeHermes()


def write_config(home: Path, repo: Path, extra: str = "", *, second_repo: Path | None = None) -> None:
    home.mkdir(exist_ok=True)
    business = home.parent / "business-repo"
    if not business.exists():
        make_repo(business)
    check = json.dumps([sys.executable, "-c", CHECK])
    (home / "secrets.toml").write_text(
        "".join(
            f'hermes_key_{c} = "key-{c}"\nhermes_tool_token_{c} = "tool-{c}"\n'
            for c in ("private", "business")
        )
    )
    (home / "config.toml").write_text(f"""
[hermes]
kanban_sync = false
[workers.simulated]
enabled = true
[voice]
provider = "mock"
[contexts.private]
hermes_url = "http://hermes-private"
[contexts.business]
hermes_url = "http://hermes-business"
[clients.all]
token_sha256 = "{hash_token(TOKENS["all"])}"
contexts = ["private", "business"]
[clients.biz]
token_sha256 = "{hash_token(TOKENS["biz"])}"
contexts = ["business"]
[projects.demo]
context = "private"
repo = {json.dumps(str(repo))}
worker = "simulated"
reviewer = "simulated"
test_command = {check}
[projects.auto]
context = "private"
repo = {json.dumps(str(second_repo or repo))}
worker = "simulated"
approval = "auto"
test_command = {check}
[projects.untested]
context = "business"
repo = {json.dumps(str(business))}
worker = "simulated"
{extra}
""")


class Harness:
    def __init__(self, tmp_path: Path, hermes: FakeHermes):
        self.home, self.hermes = tmp_path / "home", hermes
        self.repo = make_repo(tmp_path / "repo")
        write_config(self.home, self.repo)
        self.options: dict = {}

    async def start(self) -> Harness:
        config = load(self.home)
        clients = {
            name: HermesClient(context, httpx.MockTransport(self.hermes.handle))
            for name, context in config.contexts.items()
        }
        self.jarvis = Jarvis(config, clients=clients, **self.options)
        self.jarvis.chat.retry_delays = (0.05,)
        self.app = create_app(self.jarvis)
        await self.jarvis.start()
        self.http = self.client("all")
        return self

    async def stop(self) -> None:
        await self.http.aclose()
        await self.jarvis.close()

    async def restart(self) -> Harness:
        await self.stop()
        return await self.start()

    def client(self, name: str | None = None, token: str | None = None) -> httpx.AsyncClient:
        token = token or (TOKENS[name] if name else None)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(self.app),
            base_url=ORIGIN,
            headers={"Authorization": f"Bearer {token}"} if token else {},
        )

    async def post(self, path: str, expect: int = 200, **body) -> dict:
        response = await self.http.post(f"/api/v1{path}", json=body)
        assert response.status_code == expect, response.text
        return response.json()

    async def get(self, path: str, expect: int = 200):
        response = await self.http.get(f"/api/v1{path}")
        assert response.status_code == expect, response.text
        return response.json()

    async def approve(self, approval: dict, expect: int = 200, **extra) -> dict:
        path = f"/approvals/{approval['id']}"
        return await self.post(path, expect, approve=True, digest=approval["digest"], **extra)

    async def approval(self, limit: float = 10) -> dict:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if waiting := await self.get("/approvals"):
                return waiting[0]
            await asyncio.sleep(0.02)
        raise AssertionError("nobody asked")

    async def conversation(self, context: str = "private", **extra) -> str:
        return (await self.post("/conversations", 201, context=context, **extra))["id"]

    async def job(
        self, instructions: str = "do it", project: str = "demo", key: str = "key-00000001", **extra
    ) -> dict:
        return await self.post(
            "/jobs", 202, project=project, title="A task", instructions=instructions, key=key, **extra
        )

    async def until(self, path: str, states: tuple[str, ...], limit: float = 25) -> dict:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            row = await self.get(path)
            if row["state"] in states:
                return row
            await asyncio.sleep(0.05)
        raise AssertionError(f"{path} stayed {row['state']}: {row}")

    async def reply(self, cid: str, index: int = -1, limit: float = 10) -> dict:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            messages = (await self.get(f"/conversations/{cid}"))["messages"]
            if messages and messages[index]["state"] not in ("accepted", "running"):
                return messages[index]
            await asyncio.sleep(0.05)
        raise AssertionError(f"no answer: {messages}")


DONE = ("succeeded", "needs_attention", "failed", "cancelled")


@pytest.fixture
async def harness(tmp_path, hermes):
    item = await Harness(tmp_path, hermes).start()
    yield item
    await item.stop()
