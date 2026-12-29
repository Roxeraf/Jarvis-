"""Who may do the work. The gateway decides that from the configuration, whatever a model or client asks for."""

import asyncio
import json

import pytest

from jarvis.config import load
from jarvis.hermes import HermesError

from .conftest import DONE, write_config


@pytest.fixture
async def routed(harness, tmp_path):
    other = tmp_path / "business-repo"
    extra = f"""
[projects.open]
context = "private"
repo = {json.dumps(str(harness.repo))}
workers = ["simulated", "hermes"]
worker = "simulated"
test_command = ["/bin/true"]
[projects.office]
context = "business"
repo = {json.dumps(str(other))}
"""
    write_config(harness.home, harness.repo, extra)
    await harness.restart()
    return harness


def test_a_login_belongs_to_one_context(harness):
    config = load(harness.home)
    assert config.claude.contexts == config.codex.contexts == ("private",)


async def test_only_allowed_workers_are_taken(routed):
    routes = {p["slug"]: p["workers"] for p in await routed.get("/projects")}
    assert routes["open"] == ["simulated", "hermes"] and routes["office"] == ["hermes"]
    for project, worker in (
        ("open", "claude-code"),
        ("office", "claude-code"),
        ("office", None),
        ("open", "sh"),
    ):
        body = {"project": project, "title": "x", "instructions": "y", "key": f"route-{project}-{worker}"}
        answer = await routed.post("/jobs", 409, worker=worker, **body)
        assert "not allowed" in answer["detail"]
    body = {"project": "open", "title": "x", "instructions": "y", "key": "review-0001"}
    assert "reviewer" in (await routed.post("/jobs", 409, reviewer="codex", **body))["detail"]
    assert await routed.get("/jobs") == []


async def test_hermes_can_choose_and_explain_a_route(routed, hermes):
    answers = []

    async def brain(body, run):
        if "VERDICT" in body["input"]:
            return "VERDICT: ACCEPT"
        async with routed.client(token="tool-private") as tool:
            base = {
                "session_id": body["session_id"],
                "project": "open",
                "title": "t",
                "instructions": "do it",
            }
            for worker in ("claude-code", "simulated"):
                given = {**base, "worker": worker, "reason": "It is  small"}
                answers.append(await tool.post("/api/v1/hermes/jobs", json=given))
        return "ok"

    hermes.brain = brain
    cid = await routed.conversation()
    sent = await routed.post(f"/conversations/{cid}/messages", 202, text="please", key="please-0001")
    await routed.reply(cid)
    assert sent["state"] and [a.status_code for a in answers] == [409, 202]
    [approval] = await routed.get("/approvals")
    assert {"label": "Done by", "value": "simulated"} in approval["target"]
    assert approval["reason"] == "It is small"


async def test_the_daily_limit_holds_and_nothing_else_takes_over(harness):
    write_config(
        harness.home,
        harness.repo,
        f"[workers.hermes]\nmax_jobs_per_day = 1\n[projects.h]\ncontext='private'\nworker='hermes'\n"
        f"repo={json.dumps(str(harness.repo))}",
    )
    await harness.restart()
    states = []
    for index in (1, 2):
        job = await harness.job(project="h", key=f"limit-000{index}")
        states.append(await harness.until(f"/jobs/{job['id']}", DONE))
    assert "without changing" in states[0]["outcome"] and "limit of 1" in states[1]["outcome"]
    assert len(harness.hermes.runs) == 3  # one job, two reports


async def test_an_abandoned_run_is_stopped_first(harness):
    worker = harness.jarvis.engine.workers["hermes"]
    client = worker.clients["private"]

    async def brain(body, run):
        await asyncio.sleep(60)

    harness.hermes.brain = brain
    run = await client.start_run(text="x", session_id="s", key="k", instructions="")
    await asyncio.sleep(0.05)
    await worker.abandon({"context": "private", "worker_session": run["run_id"]})
    assert (await client.run(run["run_id"]))["status"] == "cancelled"
    await worker.abandon({"context": "private", "worker_session": "run_unknown"})
    with pytest.raises(HermesError):
        await client.run("run_unknown")
