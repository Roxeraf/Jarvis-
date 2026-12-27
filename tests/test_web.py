"""The web client in a real browser, on top of the same scripted Hermes as the other tests."""

import asyncio
import os

import pytest
import uvicorn

from .conftest import TOKENS

playwright = pytest.importorskip("playwright.async_api")
pytestmark = pytest.mark.browser


@pytest.fixture
async def page(harness):
    server = uvicorn.Server(uvicorn.Config(harness.app, port=0, log_level="error", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with playwright.async_playwright() as p:
        try:
            browser = await p.chromium.launch(executable_path=os.environ.get("JARVIS_TEST_CHROMIUM"))
        except playwright.Error as error:
            server.should_exit = True
            await task
            pytest.skip(f"No Chromium: {error.message.splitlines()[0]}")
        page = await browser.new_page(viewport={"width": 390, "height": 800})
        page.set_default_timeout(8000)
        page.problems = []
        page.on("pageerror", lambda error: page.problems.append(str(error)))
        await page.goto(f"http://127.0.0.1:{port}/")
        yield page
        await browser.close()
    server.force_exit = server.should_exit = True
    await task


async def test_talk_work_and_reopen(harness, page):
    await page.fill("#token", TOKENS["all"])
    await page.click("text=Sign in >> nth=-1")
    await page.fill("#message", "Hello <img src=x onerror=alert(1)>")
    await page.click(".composer button.primary")
    await page.wait_for_selector(".answer p")
    assert await page.locator(".mine").inner_text() == "Hello <img src=x onerror=alert(1)>"
    assert await page.locator("#view img").count() == 0
    # The conversation and an accepted task survive closing the page.
    await page.click("#tabs >> text=Work")
    await page.fill("#t-title", "Slow task")
    await page.fill("#t-text", "[sim:slow=1]")
    await page.click("text=Start task")
    await page.wait_for_url("**/#/job/*")
    url = page.url
    await page.goto("about:blank")
    await page.goto(url)
    await page.wait_for_selector(".state.succeeded", timeout=20000)
    await page.click(".proof summary:has-text('Tests passed')")
    assert "exit code 0" in await page.locator(".proof[open]").inner_text()
    await page.click("#tabs >> text=History")
    await page.click(".rows a[href^='#/c/'] >> text=Hello")
    await page.wait_for_selector(".mine")
    assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.problems == []
