"""Follow-ups: the clock of Hermes, the rules of the gateway."""

import asyncio
from datetime import datetime, timedelta

import pytest

import jarvis.followups
from jarvis.chat import SILENT
from jarvis.config import ConfigError, FollowUpRules, load
from jarvis.followups import Refused, quiet, schedule

NOON = datetime(2027, 3, 2, 12, 0).astimezone()


@pytest.mark.parametrize(
    ("when", "plan"),
    [
        ("every 6h", "every 6h"), ("every 2d", "every 2d"), ("Every day 09:00", "0 9 * * *"),
        ("every weekday 9:05", "5 9 * * 1-5"), ("every sunday 08:30", "30 8 * * 0"),
    ],
)  # fmt: skip
def test_what_repeats(when, plan):
    assert schedule(when, NOON) == (plan, True)


@pytest.mark.parametrize(
    ("when", "at"),
    [
        ("in 90m", NOON + timedelta(minutes=90)), ("in 3d", NOON + timedelta(days=3)),
        ("today 18:00", NOON.replace(hour=18)), ("tomorrow 07:15", datetime(2027, 3, 3, 7, 15).astimezone()),
        ("2027-08-01 09:00", datetime(2027, 8, 1, 9).astimezone()),
    ],
)  # fmt: skip
def test_what_comes_once(when, at):
    plan, repeats = schedule(when, NOON)
    assert datetime.fromisoformat(plan) == at and not repeats


@pytest.mark.parametrize(
    "when", ["", "30m", "in 0h", "every 30m", "* * * * *", "today 11:59", "2025-01-01 09:00", "in 400d", "soon", "today 25:00"]
)  # fmt: skip
def test_what_is_refused(when):
    with pytest.raises(Refused):
        schedule(when, NOON)


def test_quiet_hours(tmp_path):
    night, lunch = FollowUpRules(), FollowUpRules(quiet=(12 * 60, 13 * 60))
    assert [quiet(night, NOON.replace(hour=h)) for h in (21, 22, 3, 6, 7)] == [False, True, True, True, False]
    assert quiet(lunch, NOON) and not quiet(lunch, NOON.replace(hour=13))
    assert not quiet(FollowUpRules(quiet=None), NOON)


@pytest.fixture
def clock(harness, hermes, monkeypatch):
    """The scheduler of Hermes, whose jobs the test lets come due."""

    async def create(command, home, *args, **_):
        options = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
        plan, text = args[args.index("--") + 1 :]
        once = not plan.startswith(("every", "0"))
        hermes.cron[f"{len(hermes.cron):012x}"] = {
            "id": f"{len(hermes.cron):012x}", "name": options["name"], "script": options["script"], "prompt": text,
            "schedule": {"kind": "once", "run_at": plan} if once else {"kind": "cron"}, "schedule_display": plan,
            "repeat": {"times": int(options.get("repeat", 1)), "completed": 0},
            "created_at": "2027-03-02T10:00:00+00:00", "next_run_at": "2027-03-02T18:00:00+00:00", "last_run_at": None,
        }  # fmt: skip
        return "Created"

    monkeypatch.setattr(jarvis.followups, "hermes_cli", create)
    monkeypatch.setattr(jarvis.followups, "quiet", lambda rules, now: False)

    def ring(job: dict, at: str, last: bool = False) -> None:
        job["last_run_at"], job["next_run_at"] = at, None if last else "2027-03-03T18:00:00+00:00"

    return ring


async def plan(harness, hermes, cid: str, key: str, **body) -> list:
    answers = []

    async def brain(request, run):
        if key not in request["input"]:
            return "ok"
        async with harness.client(token="tool-private") as tool:
            for _ in range(2):  # a model may repeat a call
                call = {"session_id": request["session_id"], **body}
                answers.append(await tool.post("/api/v1/hermes/follow-ups", json=call))
        return "planned"

    hermes.brain = brain
    await harness.post(f"/conversations/{cid}/messages", 202, text=key, key=key)
    await harness.reply(cid)
    return answers


async def test_a_reminder_returns_once(harness, hermes, clock):
    cid = await harness.conversation()
    first, second = await plan(harness, hermes, cid, "key-00000001", when="in 6h", text="Call the bakery")
    assert first.status_code == 201 and first.json()["id"] == second.json()["id"] and first.json()["now"]
    hermes.cron["foreign"] = {"id": "foreign", "name": "of the person", "script": None, "last_run_at": "x"}
    [shown] = await harness.get("/follow-ups?context=private")
    assert (shown["text"], shown["repeats"], shown["conversation_id"]) == ("Call the bakery", None, cid)
    await harness.jarvis.follow_ups.tick("private")
    assert len(hermes.requests) == 1
    clock(hermes.cron[shown["id"]], "2027-03-02T18:00:04+00:00", last=True)
    for _ in range(3):
        await harness.jarvis.follow_ups.tick("private")
    answer = await harness.reply(cid)
    assert (answer["kind"], answer["source"], answer["text"], answer["reply"]) == (
        "follow_up",
        "follow_up",
        "",
        "ok",
    )
    assert len(hermes.requests) == 2 and list(hermes.cron) == ["foreign"]
    assert "Call the bakery" in hermes.requests[-1]["input"] and SILENT in hermes.requests[-1]["instructions"]


async def test_repeated_ones_have_an_end_a_daily_limit_and_quiet_hours(harness, hermes, clock, monkeypatch):
    cid = await harness.conversation()
    endless = await plan(harness, hermes, cid, "key-00000001", when="every day 09:00", text="Check")
    assert endless[0].status_code == 422 and "times" in endless[0].text and not hermes.cron
    await plan(harness, hermes, cid, "key-00000002", when="every day 09:00", text="Check", times=20)
    [job] = hermes.cron.values()

    async def silent(request, run):
        return SILENT

    hermes.brain = silent
    before = len(hermes.requests)
    for hour in range(9):
        clock(job, f"2027-03-02T0{hour}:00:00+00:00")
        await harness.jarvis.follow_ups.tick("private")
        assert (await harness.reply(cid))["reply"] is None or hour == 0
    assert len(hermes.requests) - before == harness.jarvis.config.follow_ups.per_day == 6
    with harness.jarvis.store.tx() as db:
        db.execute("UPDATE messages SET created_at=created_at-90000 WHERE kind='follow_up'")
    monkeypatch.setattr(jarvis.followups, "quiet", lambda rules, now: True)
    await harness.jarvis.follow_ups.tick("private")
    assert len(hermes.requests) - before == 6
    monkeypatch.setattr(jarvis.followups, "quiet", lambda rules, now: False)
    await harness.jarvis.follow_ups.tick("private")
    await asyncio.sleep(0.3)
    assert len(hermes.requests) - before == 7  # only the latest run of the night


async def test_only_the_person_agrees_and_can_remove(harness, hermes, clock):
    cid = await harness.conversation()
    session = harness.jarvis.store.conversation(cid)["session_id"]
    async with harness.client(token="tool-private") as tool, harness.client("biz") as other:
        call = {"session_id": session, "when": "in 2h", "text": "x"}
        assert (await tool.post("/api/v1/hermes/follow-ups", json=call)).status_code == 403
        await plan(harness, hermes, cid, "key-00000001", when="in 2h", text="x")
        [fid] = hermes.cron
        assert (await other.delete(f"/api/v1/follow-ups/{fid}?context=private")).status_code == 404
        assert (await harness.http.delete(f"/api/v1/follow-ups/{fid}?context=private")).status_code == 204
    assert not hermes.cron and await harness.get("/follow-ups?context=private") == []


async def test_there_is_a_most_of_open_ones(harness, hermes, clock):
    cid = await harness.conversation()
    for index in range(21):
        [first, _] = await plan(harness, hermes, cid, f"key-000001{index:02}", when="in 2h", text=f"n{index}")
    assert first.status_code == 422 and len(hermes.cron) == 20


def test_the_rules_come_from_the_configuration(harness):
    path = harness.home / "config.toml"
    text = path.read_text()
    path.write_text(text + '\n[follow_ups]\nquiet = "23:00-06:30"\nper_day = 2\n')
    assert load(harness.home).follow_ups == FollowUpRules(quiet=(1380, 390), per_day=2)
    path.write_text(text + '\n[follow_ups]\nquiet = "late"\n')
    with pytest.raises(ConfigError):
        load(harness.home)
