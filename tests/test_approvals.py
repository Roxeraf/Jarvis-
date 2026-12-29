"""Decisions of the person, through the real HTTP interface: exact, single, limited in time, and never by a model."""

import asyncio
import json
import time

import httpx
import pytest

from jarvis import screen_rules
from jarvis.hermes import HermesError
from jarvis.store import Conflict

ACCESS = {
    "command": "<computer_use> (plugin approval rule)",
    "description": f"{screen_rules.QUESTION}\nThe step: look at the screen",
}


def send_to(*hosts: str, code: str = "print(1)") -> dict:
    return {
        "command": "<browser_exec> (plugin approval rule)",
        "description": f"Send data to {', '.join(hosts)}?\nThe step:\n{code}",
    }


class Asking:
    """Hermes asks these questions one after another, and answers with the choices that it got."""

    def __init__(self, harness, *questions: dict):
        self.harness, self.questions, self.run = harness, questions, None
        harness.hermes.brain = self.brain

    async def brain(self, body, run):
        self.run, said = run, []
        for number, question in enumerate(self.questions):
            if step := question.get("on_screen"):
                shown = {"step": step["step"], "named": step.get("named", step["step"]), **step["place"]}
                (self.box / "screen.json").write_text(json.dumps(shown))
                question = {"command": f"computer_use: {step['step']}"}
            run["pending_controls"] = [{"prompt_id": f"p{number}", "execution_generation": 1, **question}]
            while run["pending_controls"]:
                await asyncio.sleep(0.01)
            said.append(run["choice"]["choice"])
        return " ".join(said)

    async def start(self, context: str = "private") -> str:
        self.cid = await self.harness.conversation(context)
        self.box = self.harness.jarvis.config.contexts[context].hermes_home / "box" / self.cid
        self.box.mkdir(parents=True, exist_ok=True)
        await self.harness.post(f"/conversations/{self.cid}/messages", 202, text="Go", key="message-1")
        return self.cid

    def file(self) -> dict:
        return json.loads((self.box / "permissions.json").read_text())


def step(text: str, app: str = "Safari", window: str = "Start") -> dict:
    place = {"app": app, "window": window}
    return {"on_screen": {"step": "click element #1", "named": text, "place": place}}


async def job_waiting(harness, instructions: str = "Add a file", context: str = "private") -> dict:
    cid = await harness.conversation(context)
    project = harness.jarvis.config.projects["demo"]
    harness.jarvis.engine.submit(
        project, title="Change it", instructions=instructions, source="hermes", dedupe_key="k1",
        conversation_id=cid, authorized=False, reason="A small change",
    )  # fmt: skip
    return await harness.approval()


# -- the card --------------------------------------------------------------------------------------------------


async def test_a_card_says_what_why_where_and_what_may_happen(harness):
    card = await job_waiting(harness, "Add a file\nwith two lines")
    assert card["exact"] == "Change it\n\nAdd a file\nwith two lines" and card["reason"] == "A small change"
    assert card["context_label"] == "Private" and card["risk"]["level"] == "low" and card["simulated"]
    assert {"label": "Project", "value": "demo"} in card["target"]
    assert any("Nothing is merged" in line for line in card["consequences"])
    assert card["cost"] == "None. The worker is simulated."
    assert card["choices"]["minutes"] is None and "payload" not in card and "run_id" not in json.dumps(card)


@pytest.mark.parametrize(
    ("text", "app", "window", "level"),
    [
        ("click Search (button)", "Safari", "Start", "low"),
        ("click Send (button)", "Mail", "New letter", "external"),
        ("key 'return'", "Messages", "Anna", "external"),
        ("click Jetzt kaufen (button)", "Safari", "Shop", "irreversible"),
        ("click Delete (button)", "Finder", "Pictures", "irreversible"),
        ("click Allow (button)", "Safari", "Start", "unclear"),
        ("click element #1", "", "", "unclear"),
    ],
)
async def test_the_gateway_sorts_steps_by_their_risk(harness, text, app, window, level):
    asking = Asking(harness, step(text, app, window))
    await asking.start()
    card = await harness.approval()
    assert card["risk"]["level"] == level and card["exact"] == text and card["choices"]["minutes"] is None
    assert ("money" in (card["cost"] or "")) is ("kaufen" in text)


# -- exactly this action -----------------------------------------------------------------------------------------


async def test_an_approval_needs_the_action_that_was_seen(harness):
    card = await job_waiting(harness)
    path = f"/approvals/{card['id']}"
    assert "digest" in (await harness.post(path, 409, approve=True))["detail"]
    assert "changed" in (await harness.post(path, 409, approve=True, digest="0" * 32))["detail"]
    assert "once" in (await harness.approve(card, 409, minutes=30))["detail"]
    assert harness.jarvis.store.job(card["ref"])["state"] == "awaiting_approval"


async def test_a_job_that_a_model_changes_needs_a_new_look(harness):
    card = await job_waiting(harness)
    async with harness.client(token="tool-private") as tool:
        path = f"/api/v1/hermes/jobs/{card['ref']}/steer"
        assert (await tool.post(path, json={"text": "Also delete the tests"})).status_code == 202
    assert "changed" in (await harness.approve(card, 409))["detail"]
    fresh = await harness.approval()
    assert "Added later: Also delete the tests" in fresh["exact"] and fresh["digest"] != card["digest"]
    assert (await harness.approve(fresh))["state"] == "approved"


async def test_a_question_that_changes_while_it_waits_is_refused(harness):
    asking = Asking(harness, {"command": "ls", "description": "List files"})
    cid = await asking.start()
    card = await harness.approval()
    harness.jarvis.chat.approvals.reconcile = lambda *_: None
    asking.run["pending_controls"][0]["command"] = "rm -rf /"
    refused = await harness.approve(card, 409)
    assert "changed" in refused["detail"] or "refused" in refused["detail"]
    assert (await harness.reply(cid))["reply"] == "deny"
    (past,) = await harness.get("/approvals/history")
    assert past["state"] == "refused" and "changed" in past["note"] and past["exact"] == "ls"


@pytest.mark.parametrize(
    "question",
    [
        {"command": "x", "description": "Send a mail", "effect": {"kind": "mail"}},
        {"command": "x", "description": "New schedule", "approval_kind": "schedule"},
        {"command": "<other_tool> (plugin approval rule)", "description": "Please\nThe step: x"},
        {
            "command": "<computer_use> (plugin approval rule)",
            "description": screen_rules.QUESTION + "\nOld text",
        },
        {
            "command": "<browser_exec> (plugin approval rule)",
            "description": "Send data to a b?\nThe step:\nx",
        },
        {"command": "", "description": "Trust me"},
        {"command": "ls", "description": "x", "choices": ["session"]},
    ],
)
async def test_unknown_actions_are_refused_without_a_question(harness, question):
    cid = await Asking(harness, question).start()
    assert (await harness.reply(cid))["reply"] == "deny"
    assert await harness.get("/approvals") == []
    (past,) = await harness.get("/approvals/history")
    assert past["state"] == "refused" and past["decided_by"] == "JARVIS" and past["note"]
    await harness.post(f"/approvals/{past['id']}", 409, approve=True, digest="x")


# -- one decision, on every device ---------------------------------------------------------------------------------


async def test_two_devices_answer_at_the_same_time(harness):
    """Hermes is slow, so both decisions are on their way together. Hermes hears exactly one of them."""
    handle, heard = harness.hermes.handle, []

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/approval"):
            heard.append(json.loads(request.content)["choice"])
            await asyncio.sleep(0.2)
        return await handle(request)

    harness.jarvis.clients["private"]._http._transport = httpx.MockTransport(slow)
    cid = await Asking(harness, {"command": "ls", "description": "List files"}).start()
    card = await harness.approval()
    path, body = f"/api/v1/approvals/{card['id']}", {"approve": True, "digest": card["digest"]}
    async with harness.client("all") as phone, harness.client("all") as laptop:
        answers = await asyncio.gather(
            phone.post(path, json=body),
            laptop.post(path, json={"approve": False}),
            phone.post(path, json=body),
        )
    assert sorted(a.status_code for a in answers) == [200, 409, 409] and len(heard) == 1
    assert (await harness.reply(cid))["reply"] == heard[0]
    late = await harness.post(f"/approvals/{card['id']}", 409, approve=False)
    assert late["detail"] in ("Already approved by all", "Already declined by all")


async def test_a_question_that_hermes_gave_up_disappears_everywhere(harness):
    asking = Asking(harness, {"command": "ls", "description": "x"}, {"command": "pwd", "description": "y"})
    await asking.start()
    first = await harness.approval()
    asking.run["choice"] = {"choice": "timeout"}
    asking.run["pending_controls"] = []
    for _ in range(300):
        waiting = await harness.get("/approvals")
        if waiting and waiting[0]["id"] != first["id"]:
            break
        await asyncio.sleep(0.02)
    assert [card["exact"] for card in waiting] == ["pwd"]
    assert "expired" in (await harness.approve(first, 409))["detail"]


async def test_a_stale_question_cannot_be_approved_before_the_next_look(harness):
    asking = Asking(harness, {"command": "ls", "description": "x"})
    await asking.start()
    card = await harness.approval()
    asking.run["choice"], asking.run["pending_controls"] = {"choice": "timeout"}, []
    assert (await harness.approve(card, 409))["detail"]
    assert harness.jarvis.store.approval(card["id"])["state"] == "expired"


async def test_a_lost_connection_leaves_the_question_open(harness):
    asking = Asking(harness, ACCESS)
    await asking.start()
    card = await harness.approval()
    harness.hermes.down = True
    await harness.approve(card, 502, minutes=30)
    harness.hermes.down = False
    again = await harness.approval()
    assert again["id"] == card["id"] and await harness.get("/permissions") == []
    assert (await harness.approve(again))["state"] == "approved"


async def test_a_broken_answer_is_not_repeated_and_gives_no_permission(harness):
    """Hermes heard the decision, but its answer got lost."""
    asking = Asking(harness, ACCESS)
    cid = await asking.start()
    card, client = await harness.approval(), harness.jarvis.clients["private"]
    approve = client.approve

    async def lost(*args):
        await approve(*args)
        raise HermesError("lost")

    client.approve = lost
    await harness.approve(card, 502, minutes=30)
    assert (await harness.reply(cid))["reply"] == "once"
    (past,) = await harness.get("/approvals/history")
    assert past["state"] == "approved" and "broke" in past["note"]
    assert await harness.get("/permissions") == [] and asking.file()["screen"] == 0


async def test_a_restart_in_the_middle_of_a_decision(harness):
    asking = Asking(harness, ACCESS)
    await asking.start()
    card = await harness.approval()
    until = time.time() + 999
    harness.jarvis.store.reserve_approval(
        card["id"], {"scope": {"kind": "screen"}, "since": 0, "until": until}
    )
    assert await harness.get("/approvals") == []
    await harness.restart()
    (again,) = await harness.get("/approvals")
    assert again["id"] == card["id"] and await harness.get("/permissions") == []
    assert asking.file()["screen"] == 0


# -- a short time instead of forever -----------------------------------------------------------------------------------


async def test_once_really_means_once(harness):
    asking = Asking(harness, ACCESS, step("click Search (button)"))
    cid = await asking.start()
    await harness.approve(await harness.approval())
    card = await harness.approval()
    assert card["action"] == "screen_step" and card["risk"]["level"] == "low"
    assert await harness.get("/permissions") == [] and not (asking.box / "permissions.json").exists()
    await harness.post(f"/approvals/{card['id']}", approve=False)
    assert (await harness.reply(cid))["reply"] == "once deny"


async def test_a_permission_ends_by_itself_and_never_covers_serious_steps(harness):
    harmless, serious = step("click Search (button)"), step("click Send (button)", "Mail")
    asking = Asking(harness, ACCESS, harmless, serious, harmless)
    cid = await asking.start()
    card = await harness.approval()
    assert card["choices"]["minutes"] == 30
    await harness.approve(card, 409, minutes=600)
    given = await harness.approve(card, minutes=30)
    assert 1790 < given["permission"]["until"] - time.time() <= 1800
    assert asking.file()["screen"] == given["permission"]["until"]
    (permission,) = await harness.get("/permissions")
    assert permission["conversation_id"] == cid and permission["permission"]["scope"] == {"kind": "screen"}
    mail = await harness.approval()
    assert mail["exact"] == "click Send (button)"  # the harmless step before it needed nobody
    with harness.jarvis.store.tx() as db:  # half an hour passes
        payload = harness.jarvis.store.approval(card["id"])["payload"]
        payload["permission"]["until"] = time.time() - 1
        db.execute("UPDATE approvals SET payload=? WHERE id=?", (json.dumps(payload), card["id"]))
    await harness.approve(mail)
    late = await harness.approval()
    assert late["exact"] == "click Search (button)" and await harness.get("/permissions") == []
    await harness.approve(late)
    assert (await harness.reply(cid))["reply"] == "once once once once"


async def test_the_person_can_end_a_permission(harness):
    asking = Asking(
        harness, send_to("example.com", "forms.example.org"), ACCESS, step("click Search (button)")
    )
    cid = await asking.start()
    sending = await harness.approval()
    assert sending["exact"] == "print(1)" and sending["risk"]["level"] == "external"
    await harness.approve(sending, minutes=30)
    await harness.approve(await harness.approval(), minutes=30)
    await harness.reply(cid)
    assert set(asking.file()["send"]) == {"example.com", "forms.example.org"} and asking.file()["screen"]
    async with harness.client("biz") as stranger:
        assert (await stranger.get("/api/v1/permissions")).json() == []
        assert (await stranger.post(f"/api/v1/permissions/{sending['id']}/end")).status_code == 404
    await harness.post(f"/permissions/{sending['id']}/end")
    assert asking.file()["send"] == {} and asking.file()["screen"]
    assert [p["action"] for p in await harness.get("/permissions")] == ["screen_access"]
    await harness.post(f"/permissions/{sending['id']}/end", 409)


async def test_a_permission_belongs_to_one_conversation(harness):
    first = Asking(harness, ACCESS)
    await first.start()
    await harness.approve(await harness.approval(), minutes=30)
    await harness.reply(first.cid)
    second = Asking(harness, step("click Search (button)"))
    await second.start()
    assert (await harness.approval())["conversation_id"] == second.cid
    assert not (second.box / "permissions.json").exists()


# -- who may decide ------------------------------------------------------------------------------------------------------


async def test_contexts_and_models_cannot_reach_a_decision(harness):
    card = await job_waiting(harness)
    body, path = {"approve": True, "digest": card["digest"]}, f"/api/v1/approvals/{card['id']}"
    async with harness.client("biz") as stranger, harness.client(token="tool-private") as model:
        assert (await stranger.get("/api/v1/approvals")).json() == []
        assert (await stranger.get("/api/v1/approvals/history")).json() == []
        assert (await stranger.post(path, json=body)).status_code == 404
        assert (await model.post(path, json=body)).status_code == 401
        assert (await model.get("/api/v1/approvals")).status_code == 401
        assert (await model.post(f"/api/v1/permissions/{card['id']}/end")).status_code == 401
    assert harness.jarvis.store.job(card["ref"])["state"] == "awaiting_approval"


async def test_only_one_reservation_is_possible(harness):
    card = await job_waiting(harness)
    harness.jarvis.store.reserve_approval(card["id"])
    with pytest.raises(Conflict):
        harness.jarvis.store.reserve_approval(card["id"])
    assert "another device" in (await harness.approve(card, 409))["detail"].lower()
