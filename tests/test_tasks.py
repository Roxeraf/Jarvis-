"""Background work of Hermes itself has the same life as a coding job."""

import asyncio
import re

import pytest

from .conftest import DONE


@pytest.fixture
def folder(harness):
    return lambda cid: harness.home / "files" / "private" / cid


async def start(harness, text="Research it", key="task-00001", expect=202, **extra) -> dict:
    body = {"context": "private", "title": "Research", "instructions": text, "key": key, **extra}
    return await harness.post("/tasks", expect, **body)


async def test_a_task_records_what_really_changed(harness, hermes, folder):
    cid = await harness.conversation()
    folder(cid).mkdir(parents=True)
    (folder(cid) / "old.txt").write_text("old")

    async def brain(body, run):
        if "Research it" == body["input"]:
            (folder(cid) / "result.md").write_text("found")
            (folder(cid) / "link").symlink_to("/etc/passwd")
            return "I wrote result.md and also cured.md"
        return "Told you."

    hermes.brain = brain
    job = await start(harness, conversation_id=cid)
    again = await start(harness, conversation_id=cid)
    assert again["id"] == job["id"] and again["duplicate"]
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and "1 new or changed" in done["outcome"], done
    files = next(e for e in done["evidence"] if e["kind"] == "files")
    assert files["meta"]["files"] == ["result.md"]
    session = hermes.requests[0]["session_id"]
    assert re.fullmatch(rf"jarvis-task-{job['id']}-1-{cid}", session)


async def test_a_task_can_be_cancelled_and_steered(harness, hermes):
    async def brain(body, run):
        await asyncio.sleep(60)

    hermes.brain = brain
    job = await start(harness)
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await harness.post(f"/jobs/{job['id']}/steer", 202, text="shorter")
    while not (hermes.runs and hermes.runs["run_1"]["steers"]):
        await asyncio.sleep(0.05)
    await harness.post(f"/jobs/{job['id']}/cancel")
    assert (await harness.until(f"/jobs/{job['id']}", DONE))["state"] == "cancelled"
    assert hermes.runs["run_1"]["status"] == "cancelled" and len(hermes.runs) == 1


async def test_a_restart_stops_the_old_run_before_a_new_one(harness, hermes):
    async def brain(body, run):
        if body["session_id"].split("-")[-2] == "1":
            await asyncio.sleep(60)
        return "done"

    hermes.brain = brain
    job = await start(harness)
    while "run_1" not in hermes.runs or not (await harness.get(f"/jobs/{job['id']}"))["attempt"]:
        await asyncio.sleep(0.05)
    row = harness.jarvis.store.job(job["id"])
    while not row["worker_session"]:
        await asyncio.sleep(0.05)
        row = harness.jarvis.store.job(job["id"])
    # As after a crash: the run goes on in Hermes and the ledger still says that the job is running.
    harness.jarvis.engine._running[job["id"]].cancel()
    harness.jarvis.engine.runners["hermes-task"].hermes.stop = lambda *a: asyncio.sleep(0)
    await harness.restart()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and hermes.runs["run_1"]["status"] == "cancelled"


async def test_questions_wait_for_the_person(harness, hermes):
    async def brain(body, run):
        if "Research" not in body["input"]:
            return "ok"
        control = {"prompt_id": "p1", "execution_generation": 1, "payload": {"command": "send mail"}}
        run["pending_controls"] = [control]
        while run["pending_controls"]:
            await asyncio.sleep(0.05)
        return "sent" if run["choice"]["choice"] == "once" else "not sent"

    hermes.brain = brain
    job = await start(harness)
    while not (found := await harness.get("/approvals")):
        await asyncio.sleep(0.05)
    assert found[0]["detail"] == "send mail"
    await harness.post(f"/approvals/{found[0]['id']}", approve=False)
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["summary"] == "not sent"


async def test_a_question_that_hermes_withdraws_leaves_the_inbox(harness, hermes):
    async def brain(body, run):
        if "Research" not in body["input"]:
            return "ok"
        run["pending_controls"] = [{"prompt_id": "p1", "execution_generation": 1, "command": "send mail"}]
        await asyncio.sleep(1.5)
        run["pending_controls"] = []
        await asyncio.sleep(60)

    hermes.brain = brain
    job = await start(harness)
    assert (await harness.approval())["state"] == "pending"
    while await harness.get("/approvals"):
        await asyncio.sleep(0.05)
    assert (await harness.get("/approvals/history"))[0]["state"] == "expired"
    assert (await harness.get(f"/jobs/{job['id']}"))["state"] == "implementing"


async def test_hermes_cannot_start_a_task_on_its_own(harness):
    async with harness.client(token="tool-private") as tool:
        body = {"session_id": "jarvis-task-x", "title": "t", "instructions": "i"}
        assert (await tool.post("/api/v1/hermes/tasks", json=body)).status_code == 403
    async with harness.client("biz") as biz:
        body = {"context": "private", "title": "t", "instructions": "i", "key": "foreign-01"}
        assert (await biz.post("/api/v1/tasks", json=body)).status_code == 404
