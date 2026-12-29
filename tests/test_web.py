"""The web client in a real browser, on top of the same scripted Hermes as the other tests."""

import asyncio
import json
import os
import re

import pytest
import uvicorn

import jarvis.memory

from .conftest import TOKENS
from .test_approvals import ACCESS, Asking, job_waiting, send_to, step

playwright = pytest.importorskip("playwright.async_api")
expect = playwright.expect
pytestmark = pytest.mark.browser

PHONE = {"viewport": {"width": 390, "height": 800}, "has_touch": True, "is_mobile": True}
DESKTOP = {"viewport": {"width": 1440, "height": 900}}


class Web:
    """Opens JARVIS on any number of devices. Every script error of a page fails the test at the end."""

    def __init__(self, harness, browser):
        self.harness, self.browser, self.problems, self.pages = harness, browser, [], []

    async def open(self, path: str = "", token: str = "all", device: dict = PHONE, **options):
        context = await self.browser.new_context(**device, **options)
        page = await context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: self.problems.append(str(error)))
        await page.goto(self.url)
        await page.fill("#token", TOKENS[token])
        await page.locator("#login button").click()
        await expect(page.locator(".welcome")).to_be_visible()
        if path:
            await page.goto(f"{self.url}#/{path}")
        self.pages.append(page)
        return page

    async def serve(self, port: int = 0) -> None:
        self.server = uvicorn.Server(
            uvicorn.Config(self.harness.app, port=port, log_level="error", lifespan="off")
        )
        self.task = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.02)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/"

    async def stop(self) -> None:
        """Also cuts the lines that are still open, as a lost network does."""
        self.server.force_exit = self.server.should_exit = True
        while not self.task.done():
            for line in list(self.server.server_state.connections):
                line.transport.abort()
            await asyncio.sleep(0.05)
        await self.task


@pytest.fixture
async def web(harness):
    async with playwright.async_playwright() as p:
        try:
            browser = await p.chromium.launch(executable_path=os.environ.get("JARVIS_TEST_CHROMIUM"))
        except playwright.Error as error:
            pytest.skip(f"No Chromium: {error.message.splitlines()[0]}")
        web = Web(harness, browser)
        await web.serve()
        yield web
        await browser.close()
        await web.stop()
    assert web.problems == []


def card(page):
    return page.locator(".ask")


def button(page, name: str):
    return page.get_by_role("button", name=name, exact=True)


# -- conversation and tasks ------------------------------------------------------------------------------------


async def test_talk_work_and_reopen(web):
    page = await web.open()
    await page.fill("#message", "Hello <img src=x onerror=alert(1)>")
    await button(page, "Send").click()
    await expect(page.locator(".answer p")).to_be_visible()
    await expect(page.locator(".mine")).to_contain_text("Hello <img src=x onerror=alert(1)>")
    assert await page.locator("#view img").count() == 0
    # The conversation and an accepted task survive closing the page.
    await page.click("#tabs >> text=Activity")
    await page.click("text=Start a coding task yourself")
    await page.fill("#t-title", "Slow task")
    await page.fill("#t-text", "[sim:slow=1]")
    await page.click("text=Start task")
    await page.wait_for_url("**/#/job/*")
    url = page.url
    await page.goto("about:blank")
    await page.goto(url)
    await expect(page.locator("#view .state.succeeded")).to_be_visible(timeout=20000)
    await expect(page.locator("#view .simulated").first).to_be_visible()
    await page.click(".proof summary:has-text('Tests passed')")
    assert "exit code 0" in await page.locator(".proof[open]").inner_text()
    await page.locator("#top").get_by_role("button", name="Conversations and projects").click()
    await page.click("#drawer >> text=Hello")
    await expect(page.locator(".mine")).to_be_visible()
    await expect(page.locator("#drawer")).to_be_hidden()


async def test_a_task_can_be_cancelled(web):
    page = await web.open()
    job = await web.harness.job("[sim:slow=60]")
    await page.goto(f"{web.url}#/job/{job['id']}")
    await button(page, "Cancel task").click()
    await expect(page.locator("#view .state").first).to_have_text(re.compile("Cancelled"))


async def test_the_page_catches_up_after_a_lost_connection(web):
    page = await web.open("approvals")
    port = web.port
    await web.stop()
    await expect(page.get_by_role("img", name="Offline")).to_be_visible()
    waiting = await job_waiting(web.harness)
    await web.serve(port)
    await expect(card(page)).to_contain_text(waiting["exact"].splitlines()[0], timeout=15000)
    await expect(page.get_by_role("img", name="Online")).to_be_visible()


async def test_a_simulated_call_works_from_the_big_button(web):
    page = await web.open()
    await button(page, "Talk to JARVIS").click()
    await expect(page.locator(".call")).to_contain_text("This call has no audio and no cost.")
    await page.fill(".call input", "What is new?")
    await button(page, "Say").click()
    await expect(page.locator(".mine")).to_contain_text("What is new?")
    await button(page, "Hang up").click()
    await expect(page.locator(".call")).to_have_count(0)


# -- approvals, from the tap to Hermes -------------------------------------------------------------------------


async def test_approve_once_reaches_hermes_as_once(web):
    asking = Asking(web.harness, send_to("forms.example.org", code="click('Reserve')"))
    page = await web.open(f"c/{await asking.start()}")
    await expect(card(page)).to_contain_text("Leaves this computer")
    await expect(card(page).locator(".exact")).to_contain_text("click('Reserve')")
    await expect(card(page)).to_contain_text("You asked: Go")
    await expect(card(page).locator("header")).to_contain_text("Private")
    await button(page, "Approve once").click()
    await expect(page.locator(".answer")).to_have_text("once")
    await expect(card(page)).to_have_count(0)
    assert await web.harness.get("/permissions") == []


async def test_the_action_is_seen_before_the_button(web):
    small = {**PHONE, "viewport": {"width": 375, "height": 600}}
    asking = Asking(web.harness, send_to("forms.example.org", code="click('Reserve')\n" * 5))
    page = await web.open(device=small)
    await page.goto(f"{web.url}#/c/{await asking.start()}")
    await expect(card(page).locator(".exact")).to_be_in_viewport(ratio=1)


async def test_decline_reaches_hermes_as_deny(web):
    asking = Asking(web.harness, ACCESS)
    page = await web.open(f"c/{await asking.start()}")
    await button(page, "Decline").click()
    await expect(page.locator(".answer")).to_have_text("deny")
    await page.goto(f"{web.url}#/approvals")
    await expect(page.locator(".past")).to_contain_text("Declined on all")


async def test_a_coding_task_starts_only_after_the_approval(web):
    page = await web.open("approvals")
    waiting = await job_waiting(web.harness)
    await expect(card(page)).to_contain_text("Low risk")
    await expect(card(page).locator(".simulated")).to_be_visible()
    await expect(button(page, "Allow for 30 minutes")).to_have_count(0)
    assert (await web.harness.get(f"/jobs/{waiting['ref']}"))["state"] == "awaiting_approval"
    await button(page, "Approve once").click()
    await expect(card(page)).to_have_count(0)
    await web.harness.until(f"/jobs/{waiting['ref']}", ("succeeded",))


async def test_30_minutes_cover_only_this_and_can_be_ended(web):
    asking = Asking(
        web.harness, ACCESS, step("click Search (button)"), step("click Send (button)", "Mail", "Letter")
    )
    page = await web.open(f"c/{await asking.start()}")
    await button(page, "Allow for 30 minutes").click()
    # The harmless step ran without a question. The one that sends still asks, and offers no longer permission.
    await expect(card(page).locator(".exact")).to_have_text("click Send (button)")
    await expect(button(page, "Allow for 30 minutes")).to_have_count(0)
    await page.goto(f"{web.url}#/approvals")
    await expect(page.locator(".row", has_text="Use your computer")).to_contain_text("left")
    await button(page, "End").click()
    await expect(button(page, "End")).to_have_count(0)
    assert await web.harness.get("/permissions") == [] and asking.file()["screen"] == 0
    await button(page, "Decline").click()
    await expect(card(page)).to_have_count(0)


async def test_what_cannot_be_undone_needs_two_taps(web):
    asking = Asking(web.harness, step("click Place order (button)", "Safari", "Checkout"))
    page = await web.open(f"c/{await asking.start()}")
    await expect(card(page)).to_contain_text("Hard to undo")
    await expect(card(page)).to_contain_text("May spend money")
    await button(page, "Approve once").click()
    await expect(card(page)).to_contain_text("This is hard to undo. Approve “click Place order (button)”?")
    assert (await web.harness.approval())["state"] == "pending"
    await button(page, "Back").click()
    await expect(button(page, "Decline")).to_be_visible()
    await button(page, "Approve once").click()
    await button(page, "Yes, approve once").click()
    await expect(page.locator(".answer")).to_have_text("once")


async def test_an_action_that_changed_must_be_read_again(web):
    page = await web.open("approvals")
    waiting = await job_waiting(web.harness)
    await expect(card(page)).to_be_visible()
    behind = True  # the guidance arrives, but the page does not see it before the tap

    async def news(route):
        await (route.abort() if behind else route.continue_())

    async def tap(route):
        nonlocal behind
        behind = False
        await route.continue_()

    await page.route("**/api/v1/approvals", news)
    await page.route("**/api/v1/approvals/apr*", tap)
    await web.harness.post(f"/jobs/{waiting['ref']}/steer", 202, text="Delete the old file too")
    await button(page, "Approve once").click()
    await expect(card(page).get_by_role("alert")).to_contain_text("This action changed")
    await expect(card(page).locator(".exact")).to_contain_text("Delete the old file too")
    await expect(button(page, "Approve once")).to_have_count(
        0
    )  # a second quick tap must not hit the new text
    assert (await web.harness.get(f"/jobs/{waiting['ref']}"))["state"] == "awaiting_approval"
    await button(page, "I have read it").click()
    await button(page, "Approve once").click()
    await expect(card(page)).to_have_count(0)


async def test_two_devices_make_one_decision(web):
    asking = Asking(web.harness, ACCESS)
    await asking.start()
    phone, desk = await web.open("approvals"), await web.open("approvals", device=DESKTOP)
    await expect(card(phone)).to_be_visible()
    await expect(card(desk)).to_be_visible()
    # Both tap in the same moment.
    await asyncio.gather(
        button(phone, "Approve once").dispatch_event("click"), button(desk, "Decline").dispatch_event("click")
    )
    await expect(card(phone)).to_have_count(0)
    await expect(card(desk)).to_have_count(0)
    decided = await web.harness.get("/approvals/history")
    assert len(decided) == 1
    assert web.harness.hermes.answers == [{"approved": "once", "declined": "deny"}[decided[0]["state"]]]
    await expect(phone.locator(".past")).to_have_count(1)
    await expect(desk.locator(".past")).to_have_count(1)


async def test_a_decision_elsewhere_takes_the_card_away(web):
    asking = Asking(web.harness, ACCESS)
    page = await web.open(f"c/{await asking.start()}")
    await expect(card(page)).to_be_visible()
    await web.harness.approve(await web.harness.approval())
    await expect(card(page)).to_have_count(0)
    await expect(page.locator(".answer")).to_have_text("once")


async def test_an_unknown_question_is_refused_and_shown(web):
    asking = Asking(web.harness, {"command": "<mail_send> (plugin approval rule)", "description": "Send it?"})
    page = await web.open(f"c/{await asking.start()}")
    await expect(page.locator(".answer")).to_have_text("deny")
    await page.goto(f"{web.url}#/approvals")
    await expect(page.locator(".past")).to_contain_text("Refused by JARVIS")
    await expect(card(page)).to_have_count(0)


async def test_contexts_stay_apart(web):
    await job_waiting(web.harness)
    both, business = await web.open("approvals"), await web.open("approvals", token="biz")
    await expect(card(both)).to_be_visible()
    await expect(business.locator("#view")).to_contain_text("Nothing waits for you.")
    await expect(business.locator("body")).not_to_contain_text("Private")
    await both.locator("#top").get_by_role("button", name="Conversations and projects").click()
    await both.locator("#drawer").get_by_role("radio", name="Business").click()
    await both.goto(f"{web.url}#/approvals")
    # In Business only the number is shown, and never what it is about.
    await expect(card(both)).to_have_count(0)
    await expect(both.locator(".elsewhere")).to_contain_text("1 waiting in Private")
    await expect(both.locator("#view")).not_to_contain_text("Change it")


async def test_the_keyboard_alone_is_enough(web):
    asking = Asking(web.harness, ACCESS)
    page = await web.open("approvals", device=DESKTOP)
    await asking.start()
    await expect(card(page)).to_be_visible()
    for _ in range(40):
        await page.keyboard.press("Tab")
        if await page.evaluate("document.activeElement.textContent") == "Decline":
            break
    outline = "getComputedStyle(document.activeElement).outlineStyle"
    assert await page.evaluate(outline) == "solid"
    await page.keyboard.press("Enter")
    await expect(card(page)).to_have_count(0)
    assert (await web.harness.get("/approvals/history"))[0]["state"] == "declined"


# -- accessibility and layout ----------------------------------------------------------------------------------

SMALL = """() => [...document.querySelectorAll('button, a[href], input, select, textarea, summary')]
  .filter((e) => e.checkVisibility() && !e.closest('p, .meta') && !e.matches('.job, .switch button, .strip a'))
  .map((e) => [e.textContent || e.ariaLabel, e.getBoundingClientRect()])
  .filter(([, r]) => r.height < 40 || r.width < 40).map(([name, r]) => `${name}: ${r.width}x${r.height}`)"""


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("device", [PHONE, DESKTOP], ids=["phone", "desktop"])
async def test_every_view_is_accessible_and_fits(web, remembered, theme, device):
    axe = pytest.importorskip("axe_playwright_python.async_playwright").Axe()
    done = await web.harness.job("Add a file")
    await web.harness.until(f"/jobs/{done['id']}", ("succeeded",))
    await web.harness.job("[sim:slow=60]", key="key-00000002")
    asking = Asking(web.harness, ACCESS, step("click Place order (button)", "Safari", "Checkout"))
    cid = await asking.start()
    page = await web.open(device=device, color_scheme=theme, reduced_motion="reduce")
    await web.harness.approve(await web.harness.approval(), minutes=30)
    await web.harness.approval()

    problems = []

    async def check(where: str) -> None:
        found = await axe.run(
            page,
            options={"runOnly": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]},
        )
        for rule in found.response["violations"]:
            problems.append((where, rule["id"], [node["html"][:160] for node in rule["nodes"]]))
        if not await page.evaluate("document.documentElement.scrollWidth <= innerWidth"):
            problems.append((where, "wider than the screen"))
        if device is PHONE:
            problems.extend((where, "too small to tap", name) for name in await page.evaluate(SMALL))

    await check("welcome")
    for where in (
        f"c/{cid}",
        "approvals",
        "activity",
        f"job/{done['id']}",
        "project/demo",
        "history",
        "memory",
        "system",
    ):
        await page.goto(f"{web.url}#/{where}")
        await expect(page.locator("#view h1, #view .mine").first).to_be_visible()
        if where in ("approvals", f"c/{cid}"):
            await expect(card(page)).to_be_visible()
        await check(where)
    if device is PHONE:
        await page.locator("#top").get_by_role("button", name="Conversations and projects").click()
        await check("drawer")
    await page.context.clear_cookies()
    await page.reload()
    await expect(page.locator("#login")).to_be_visible()
    await check("sign-in")
    assert problems == []


# -- memory ----------------------------------------------------------------------------------------------------


@pytest.fixture
def remembered(monkeypatch, hermes):
    """A memory with invented entries, as the plugin of Hermes would show them."""
    state = {
        "profile:a": "Name: Ada.",
        "fact:1:1": "Ada is learning Italian.",
        "fact:2:2": "Ada may prefer mornings.",
    }
    source = {"fact:1:1": "said", "fact:2:2": "inferred"}

    async def run(command, home, *args, stdin="", limit=60):
        request = json.loads(stdin)
        entry = request.get("id")
        if home.name != "private":
            return 'JARVIS-MEMORY {"entries": [], "limits": {}, "more": false}'
        if entry and entry not in state:
            return 'JARVIS-MEMORY {"error": "This entry changed or is gone. Load the list again", "code": "changed"}'
        if request["do"] == "edit":
            del state[entry]
            state["fact:1:9"], source["fact:1:9"] = request["text"], "said"
        if request["do"] == "delete":
            del state[entry]
        rows = [
            {
                "id": key,
                "kind": key.split(":")[0],
                "text": text,
                "source": source.get(key),
                "recorded_at": "2026-12-29",
            }
            for key, text in state.items()
        ]
        limits = {"profile": {"used": 10, "limit": 1375}}
        return "JARVIS-MEMORY " + json.dumps({"entries": rows, "limits": limits, "more": False})

    monkeypatch.setattr(jarvis.memory, "hermes_cli", run)
    hermes.cron["0"] = {
        "id": "0", "name": "jarvis conv_0123456789abcdef 0123456789abcdef", "script": "jarvis_clock.py",
        "prompt": "Check the oven", "schedule": {"kind": "once"}, "next_run_at": "2030-01-01T09:00:00+00:00",
    }  # fmt: skip
    return state


async def test_the_person_sees_corrects_and_deletes_memory(web, remembered):
    page = await web.open("memory")
    view = page.locator("#view")
    await expect(view).to_contain_text("Ada is learning Italian.")
    await expect(view).to_contain_text("A guess of JARVIS")
    await expect(view).to_contain_text("Check the oven")
    await button(page, "Correct: Ada is learning Italian.").click()
    await page.fill("#m-text", "Ada is learning Greek.")
    await web.harness.conversation()  # something else happens meanwhile, and the text stays
    await asyncio.sleep(0.4)
    await expect(page.locator("#m-text")).to_have_value("Ada is learning Greek.")
    await button(page, "Save").click()
    await expect(view).to_contain_text("Ada is learning Greek.")
    await button(page, "Forget: Ada may prefer mornings.").click()
    await button(page, "Not now").click()
    assert "fact:2:2" in remembered
    await button(page, "Forget: Ada may prefer mornings.").click()
    await button(page, "Forget").click()
    await expect(view).not_to_contain_text("mornings")
    remembered["profile:b"] = remembered.pop("profile:a")  # JARVIS changed it in the meantime
    await button(page, "Correct: Name: Ada.").click()
    await page.fill("#m-text", "Name: Eve.")
    await button(page, "Save").click()
    await expect(page.locator("#toast")).to_contain_text("changed or is gone")
    await expect(view).to_contain_text("Name: Ada.")
    await button(page, "Cancel: Check the oven").click()
    await expect(view).not_to_contain_text("oven")
    if folder := os.environ.get("JARVIS_SHOTS"):
        await page.screenshot(path=f"{folder}/memory-phone.png")
    await page.locator("#top").get_by_role("button", name="Conversations and projects").click()
    await page.locator("#drawer").get_by_role("radio", name="Business").click()
    await expect(view).to_contain_text("Nothing yet.")
    await expect(view).not_to_contain_text("Ada")


async def test_a_silent_follow_up_leaves_no_trace(web, hermes):
    cid = await web.harness.conversation()

    async def silent(body, run):
        return "[SILENT]" if "check" in body["input"] else "Your oven is hot."

    hermes.brain = silent
    for text in ("check", "tell"):
        conversation = web.harness.jarvis.store.conversation(cid)
        web.harness.jarvis.chat.send(
            conversation, text, f"followup:{text}", kind="follow_up", source="follow_up"
        )
    page = await web.open(f"c/{cid}")
    await expect(page.locator(".answer")).to_have_text(["Your oven is hot."])
