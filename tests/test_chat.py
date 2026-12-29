import asyncio
import json

from jarvis import screen_rules

from .conftest import DONE


async def test_message_reaches_hermes_with_stable_session(harness):
    cid = await harness.conversation(project="demo")
    await harness.post(f"/conversations/{cid}/messages", 202, text="Hallo", key="message-1")
    assert (await harness.reply(cid))["reply"] == "Echo: Hallo"
    await harness.post(f"/conversations/{cid}/messages", 202, text="Again", key="message-2")
    await harness.reply(cid)
    sessions = {r["session_id"] for r in harness.hermes.requests}
    assert sessions == {f"jarvis-{cid}"}
    assert "`demo`" in harness.hermes.requests[0]["instructions"]


async def test_same_key_sends_once(harness):
    cid = await harness.conversation()
    first, second = await asyncio.gather(
        *(harness.post(f"/conversations/{cid}/messages", 202, text="Once", key="message-1") for _ in range(2))
    )
    assert first["id"] == second["id"] and first["duplicate"] != second["duplicate"]
    await harness.reply(cid)
    assert len(harness.hermes.requests) == 1
    await harness.post(f"/conversations/{cid}/messages", 409, text="Other", key="message-1")


async def test_message_waits_while_hermes_is_down(harness):
    harness.hermes.down = True
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Later", key="message-1")
    await asyncio.sleep(0.2)
    message = (await harness.get(f"/conversations/{cid}"))["messages"][0]
    assert message["state"] == "running" and "cannot be reached" in message["error"]
    await harness.restart()
    harness.hermes.down = False
    assert (await harness.reply(cid))["reply"] == "Echo: Later"


async def test_waiting_message_can_be_withdrawn(harness):
    harness.hermes.down = True
    cid = await harness.conversation()
    message = await harness.post(f"/conversations/{cid}/messages", 202, text="Never", key="message-1")
    await asyncio.sleep(0.1)
    assert (await harness.post(f"/messages/{message['id']}/stop"))["state"] == "cancelled"
    harness.hermes.down = False
    await asyncio.sleep(0.2)
    assert harness.hermes.requests == []


async def test_stop_and_steer_a_running_answer(harness):
    async def forever(body, run):
        await asyncio.sleep(60)

    harness.hermes.brain = forever
    cid = await harness.conversation()
    message = await harness.post(f"/conversations/{cid}/messages", 202, text="Think", key="message-1")
    while not harness.jarvis.store.message(message["id"])["run_id"]:
        await asyncio.sleep(0.02)
    await harness.post(f"/messages/{message['id']}/steer", text="shorter")
    assert harness.hermes.runs["run_1"]["steers"] == ["shorter"]
    await harness.post(f"/messages/{message['id']}/stop")
    assert (await harness.reply(cid))["state"] == "cancelled"


async def test_hermes_failure_is_visible(harness):
    async def broken(body, run):
        raise RuntimeError("No model is configured")

    harness.hermes.brain = broken
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Hi", key="message-1")
    answer = await harness.reply(cid)
    assert answer["state"] == "failed" and answer["error"] == "No model is configured"


async def test_hermes_starts_one_approved_job_for_one_request(harness):
    """The whole route: request, tool call, approval by the person, work, evidence, answer."""
    tool = harness.client(token="tool-private")
    seen = []

    async def brain(body, run):
        if "[JARVIS job report]" in body["input"]:
            # A report is not a request: repository text in it must not be able to start work.
            answer = await tool.post("/api/v1/hermes/jobs", json=start(body))
            seen.append(answer.status_code)
            return "Tests passed.\nVERDICT: ACCEPT"
        for _ in range(3):  # the model or the network repeats the call
            answer = await tool.post("/api/v1/hermes/jobs", json=start(body))
            seen.append((answer.status_code, answer.json()["id"], answer.json()["state"]))
        return "Accepted."

    def start(body):
        return {
            "session_id": body["session_id"],
            "project": "demo",
            "title": "Add it",
            "instructions": "Add a file",
        }

    harness.hermes.brain = brain
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Bau das", key="message-1")
    await harness.reply(cid)
    assert len(set(seen)) == 1 and seen[0][2] == "awaiting_approval"
    jid = seen[0][1]
    (approval,) = await harness.get("/approvals")
    assert approval["ref"] == jid and approval["detail"] == "Add a file"
    assert (await tool.post(f"/api/v1/approvals/{approval['id']}", json={"approve": True})).status_code == 401
    await harness.approve(approval)
    await harness.approve(approval, 409)
    done = await harness.until(f"/jobs/{jid}", DONE)
    assert done["state"] == "succeeded"
    assert seen[-1] == 403 and len(await harness.get("/jobs")) == 1
    assert (await harness.reply(cid))["reply"] == "Tests passed."
    # Outside of a request the tool cannot start anything either.
    late = await tool.post("/api/v1/hermes/jobs", json=start({"session_id": f"jarvis-{cid}"}))
    assert late.status_code == 403
    await tool.aclose()


async def test_declined_job_never_runs(harness):
    async def brain(body, run):
        async with harness.client(token="tool-private") as tool:
            body = {
                "session_id": body["session_id"],
                "project": "demo",
                "title": "x",
                "instructions": "y",
            }
            await tool.post("/api/v1/hermes/jobs", json=body)
        return "ok"

    harness.hermes.brain = brain
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Bau", key="message-1")
    await harness.reply(cid)
    (approval,) = await harness.get("/approvals")
    await harness.post(f"/approvals/{approval['id']}", approve=False)
    (job,) = await harness.get("/jobs")
    assert job["state"] == "cancelled" and job["attempt"] == 0


async def test_hermes_permission_prompt_is_forwarded(harness):
    async def brain(body, run):
        run["pending_controls"] = [
            {"prompt_id": "p1", "execution_generation": 3, "description": "Run a command", "command": "ls"}
        ]
        while run["pending_controls"]:
            await asyncio.sleep(0.02)
        return run["choice"]["choice"]

    harness.hermes.brain = brain
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Run", key="message-1")
    while not (waiting := await harness.get("/approvals")):
        await asyncio.sleep(0.05)
    await harness.post(f"/approvals/{waiting[0]['id']}", approve=False)
    assert (await harness.reply(cid))["reply"] == "deny"


async def test_harmless_steps_on_the_screen_are_asked_once(harness):
    box = harness.jarvis.config.contexts["private"].hermes_home / "box"

    async def brain(body, run):
        cid = harness.jarvis.store.one("SELECT id FROM conversations")["id"]
        said = []
        rule = {
            "description": screen_rules.QUESTION + "\nThe step: look at the screen",
            "command": "<computer_use> (plugin approval rule)",
        }
        steps = [
            ("click Search (button)", None),
            ("", rule),
            ("click Search (button)", None),
            ("click Send (button)", None),
        ]
        for number, (named, asked) in enumerate(steps):
            step = f"click element #{number}"
            (box / cid).mkdir(parents=True, exist_ok=True)
            shown = {"step": step, "named": named, "app": "Safari", "window": "Start"}
            (box / cid / "screen.json").write_text(json.dumps(shown))
            asked = asked or {"command": f"computer_use: {step}"}
            run["pending_controls"] = [{"prompt_id": f"p{number}", "execution_generation": 1, **asked}]
            while run["pending_controls"]:
                await asyncio.sleep(0.02)
            said.append(run["choice"]["choice"])
        return " ".join(said)

    harness.hermes.brain = brain
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="Run", key="message-1")
    seen = []
    while len(seen) < 3:
        for waiting in await harness.get("/approvals"):
            seen.append(waiting["title"] + "|" + waiting["detail"])
            await harness.approve(waiting, minutes=waiting["choices"]["minutes"])
        await asyncio.sleep(0.05)
    assert (await harness.reply(cid))["reply"] == "once once once once"
    # Before the person agreed even a harmless step is a question, and afterwards only the serious one.
    assert "click Search" in seen[0] and seen[1].startswith(screen_rules.QUESTION) and "click Send" in seen[2]
