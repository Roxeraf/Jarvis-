"""The rules for test machines, with a stand-in for NOCA's controllers. The real ones are used in test_live_noca.py."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from jarvis.computer import NOCA_COMMIT, NOCA_VERSION
from jarvis.computer.noca import NocaClient
from jarvis.computer.release import ReleaseError, verify
from jarvis.config import ConfigError, load

from .conftest import DONE, make_repo, write_config

TARGET = """
[targets.{slug}]
context = "{context}"
disposable = true
capabilities = {capabilities}
ask_each = {ask}
folder = "/work"
max_operations = 6
ports = {{ computer = {port}0, browser = {port}1, terminal = {port}2 }}
"""
ALL = '["see", "control", "browser", "files", "terminal"]'


class FakeMachine:
    """Files, a browser and a shell that only records commands. ``fail`` makes one route break after it acted."""

    def __init__(self):
        self.files: dict[str, str] = {}
        self.calls: list[str] = []
        self.commands: list[str] = []
        self.break_after: str | None = None
        self.slow = 0.0
        self.hang_commands = False
        self.tokens: set[str] = set()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path, body = request.url.path, json.loads(request.content or b"{}")
        self.tokens.add(request.headers["authorization"])
        self.calls.append(path)
        answer = await self.act(path, body)
        if self.slow and path in ("/file/write", "/navigation/go_to_url"):
            await asyncio.sleep(self.slow)
        if self.break_after == path:
            self.break_after = None
            raise httpx.ReadError("lost")
        return answer

    async def act(self, path: str, body: dict) -> httpx.Response:
        ok = lambda **data: httpx.Response(200, json=data)  # noqa: E731
        if path == "/session/initiate":
            return ok(session_id="browser-1")
        if path == "/file/read":
            if body["path"] not in self.files:
                return httpx.Response(404, json={"detail": "no such file"})
            return ok(success=True, output=self.files[body["path"]])
        if path == "/file/write":
            self.files[body["path"]] = body["content"]
            if body["path"].endswith("/stop"):
                self.files[body["path"].replace("/stop", "/end")] = "143 stopped\n"
            return ok(success=True)
        if path == "/command/execute-async":
            folder = body["command"].split(";")[0].removeprefix("d=")
            self.commands.append(folder)
            if not self.hang_commands:
                self.files[f"{folder}/end"] = "0 \n"
            return ok(operation_id="c1")
        if path.startswith("/operation/"):
            return ok(status="completed", result={"output": "hello"})
        if path == "/state/get_current_state":
            return ok(result={"url": "http://x/", "title": "X", "interactive_elements": "[1] button"})
        return ok(result="fine", status="ok")


@pytest.fixture
async def desk(harness):
    """JARVIS with two private machines, one business machine, and an open conversation that asks for work."""
    text = (harness.home / "config.toml").read_text()
    for slug, context, caps, ask, port in (
        ("lab", "private", ALL, "[]", 800),
        ("ask", "private", ALL, '["terminal"]', 801),
        ("office", "business", '["files"]', "[]", 802),
    ):
        text += TARGET.format(slug=slug, context=context, capabilities=caps, ask=ask, port=port)
    (harness.home / "config.toml").write_text(text)
    with (harness.home / "secrets.toml").open("a") as file:
        file.write("".join(f'target_token_{s} = "machine-secret-{s}"\n' for s in ("lab", "ask", "office")))
    desk = Desk(harness)
    await harness.restart()
    desk.attach()
    yield desk
    desk.release.set()


class Desk:
    def __init__(self, harness):
        self.harness = harness
        self.machine = FakeMachine()
        self.release = asyncio.Event()
        self.jobs: dict[str, str] = {}

        async def brain(body, run):
            if "Echo" in body["input"]:
                return "ok"
            await self.release.wait()
            return "The work is over."

        harness.hermes.brain = brain

    def attach(self):
        self.computer = self.harness.jarvis.computer
        self.computer._client = lambda target: NocaClient(
            target, target.token, httpx.MockTransport(self.machine.handle)
        )
        self.computer.settle_seconds = 0.2

    async def tool(self, path, body=None, *, context="private", cid=None, expect=200):
        async with self.harness.client(token=f"tool-{context}") as http:
            if body is None:
                answer = await http.get(f"/api/v1/hermes/computers{path}")
            else:
                sid = f"jarvis-{cid or self.cid}"
                answer = await http.post(
                    f"/api/v1/hermes/computers{path}", json={"session_id": sid, **body}, timeout=30
                )
        assert answer.status_code == expect, answer.text
        return answer.json()

    async def ask(self, slug="lab", capabilities=("files", "browser", "terminal"), expect=202, **extra):
        self.release.clear()
        self.cid = await self.harness.conversation("private")
        await self.harness.post(f"/conversations/{self.cid}/messages", 202, text="go", key="k" * 12)
        for _ in range(100):
            if self.harness.jarvis.store.active_user_message(f"jarvis-{self.cid}"):
                break
            await asyncio.sleep(0.02)
        body = {
            "title": "Report", "goal": "Write the report", "capabilities": list(capabilities),
            "result_file": "report.txt", "must_contain": ["total: 5"], **extra,
        }  # fmt: skip
        answer = await self.tool(f"/{slug}/jobs", body, expect=expect)
        self.release.set()  # Hermes ends the answer in which it asked
        await self.harness.reply(self.cid, 0)
        self.release = asyncio.Event()
        return answer

    async def open(self, slug="lab", capabilities=("files", "browser", "terminal")):
        job = await self.ask(slug, capabilities)
        assert job["state"] == "awaiting_approval"
        [approval] = [a for a in await self.harness.get("/approvals") if a["ref"] == job["id"]]
        await self.harness.post(f"/approvals/{approval['id']}", approve=True)
        for _ in range(200):
            if job["id"] in self.computer.sessions and self.computer.sessions[job["id"]].message:
                return job["id"]
            await asyncio.sleep(0.02)
        raise AssertionError(await self.harness.get(f"/jobs/{job['id']}"))

    async def do(self, jid, operation, expect=200, cid=None, context="private", **arguments):
        body = {"operation": operation, "arguments": arguments}
        return await self.tool(f"/jobs/{jid}/operations", body, expect=expect, cid=cid, context=context)

    async def finish(self, jid, expect=200):
        return await self.tool(f"/jobs/{jid}/finish", {}, expect=expect)

    async def ended(self, jid):
        return await self.harness.until(f"/jobs/{jid}", DONE)


async def test_a_session_from_approval_to_evidence(desk):
    jid = await desk.open()
    assert (await desk.do(jid, "browser_open", url="http://127.0.0.1:8080/"))["ok"]
    assert (await desk.do(jid, "write_file", path="report.txt", text="total: 4\n"))["ok"]
    wrong = await desk.finish(jid)
    assert not wrong["verified"] and "total: 5" in wrong["problem"]
    assert (await desk.do(jid, "write_file", path="report.txt", text=" total: 5\n"))["ok"]
    done = await desk.finish(jid)
    assert done["verified"] and done["content"] == " total: 5\n"  # nothing is trimmed on the way
    desk.release.set()
    job = await desk.ended(jid)
    assert job["state"] == "succeeded" and "itself" in job["outcome"]
    kinds = [e["kind"] for e in job["evidence"]]
    assert kinds == ["artifact", "operations"]
    assert job["evidence"][1]["meta"]["model_calls_by_noca"] == 0
    assert desk.machine.calls[-1] == "/session/cleanup"
    assert desk.machine.tokens == {"Bearer machine-secret-lab"}
    # The report belongs to the answer that is running, so no second one is sent.
    messages = (await desk.harness.get(f"/conversations/{desk.cid}"))["messages"]
    assert [m["kind"] for m in messages] == ["user", "computer"]


async def test_nothing_reaches_the_machine_before_the_approval(desk):
    job = await desk.ask()
    await desk.do(job["id"], "read_file", 409, path="report.txt")
    assert desk.machine.calls == []
    [approval] = await desk.harness.get("/approvals")
    assert "run commands" in approval["detail"] and "/work/report.txt" in approval["detail"]
    await desk.harness.post(f"/approvals/{approval['id']}", approve=False)
    assert (await desk.ended(job["id"]))["state"] == "cancelled"
    assert desk.machine.calls == []


async def test_machines_and_rights_that_were_not_granted(desk):
    assert [c["computer"] for c in (await desk.tool(""))["computers"]] == ["lab", "ask"]
    assert [c["computer"] for c in (await desk.tool("", context="business"))["computers"]] == ["office"]
    await desk.ask("office", ("files",), 404)  # a business machine from the private context
    await desk.ask("nowhere", ("files",), 404)
    await desk.ask("lab", ("files",), 409, result_file="../etc/passwd")
    jid = await desk.open(capabilities=("files",))
    before = len(desk.machine.calls)
    await desk.do(jid, "terminal", 403, command="id")
    await desk.do(jid, "browser_open", 403, url="http://x/")
    await desk.do(jid, "read_file", 403, path="../../etc/shadow")
    await desk.do(jid, "read_file", 403, path="/etc/shadow")
    await desk.do(jid, "lite_request", 403, path="/file/read")
    await desk.do(jid, "read_file", 403, path="a", encoding="x")
    await desk.do(jid, "read_file", 404, context="business", path="a")
    other = await desk.harness.conversation("private")
    await desk.do(jid, "read_file", 404, cid=other, path="a")
    assert len(desk.machine.calls) == before
    desk.release.set()
    job = await desk.ended(jid)
    assert job["state"] == "needs_attention"  # Hermes ended without a verified result
    assert next(e for e in job["evidence"] if e["kind"] == "operations")["meta"]["refused"] == 6


async def test_only_web_addresses(desk):
    jid = await desk.open()
    for url in ("file:///etc/passwd", "chrome://settings", "javascript:alert(1)", "view-source:http://x"):
        await desk.do(jid, "browser_open", 403, url=url)
    assert "/navigation/go_to_url" not in desk.machine.calls


async def test_an_unknown_outcome_blocks_changes_and_is_never_repeated(desk):
    jid = await desk.open()
    desk.machine.break_after = "/file/write"
    lost = await desk.do(jid, "write_file", path="report.txt", text="total: 5")
    assert (lost["ok"], lost["outcome"]) == (False, "unknown")
    assert desk.machine.calls.count("/file/write") == 1
    await desk.do(jid, "write_file", 403, path="report.txt", text="total: 5")
    await desk.finish(jid, 409)
    settle = {"operation": lost["operation"], "finding": "applied", "note": "The file has the text"}
    await desk.tool(f"/jobs/{jid}/reconcile", settle, expect=409)  # nobody has looked yet
    assert (await desk.do(jid, "read_file", path="report.txt"))["text"] == "total: 5"
    assert "looking at the machine" in (await desk.tool(f"/jobs/{jid}/reconcile", settle))["source"]
    assert (await desk.finish(jid))["verified"]
    assert desk.machine.calls.count("/file/write") == 1


async def test_an_unknown_outcome_outlives_the_session_and_jarvis(desk):
    jid = await desk.open()
    desk.machine.break_after = "/navigation/go_to_url"
    await desk.do(jid, "browser_open", url="http://x/")
    await desk.harness.restart()
    desk.attach()
    job = await desk.ended(jid)
    assert job["state"] == "needs_attention" and job["attempt"] == 1  # not started a second time
    jid = await desk.open()
    await desk.do(jid, "write_file", 403, path="report.txt", text="x")
    desk.release.set()
    await desk.ended(jid)
    assert (await desk.harness.post("/computers/lab/rebuilt")) == {"settled": 1}
    assert (await desk.harness.get("/computers"))[0]["unresolved"] == []


async def test_a_command_after_a_lost_answer_is_settled_by_the_machine(desk):
    jid = await desk.open()
    desk.machine.break_after = "/command/execute-async"
    result = await desk.do(jid, "terminal", command="echo hello")
    assert result["ok"] and result["exit_code"] == 0
    assert len(desk.machine.commands) == 1


async def test_cancelling_during_a_command_stops_it(desk):
    jid = await desk.open()
    desk.machine.hang_commands = True
    running = asyncio.create_task(desk.do(jid, "terminal", command="sleep 100"))
    while not desk.machine.commands:
        await asyncio.sleep(0.02)
    await desk.harness.post(f"/jobs/{jid}/cancel")
    result = await running
    assert result["ended"] == "stopped" and result["exit_code"] == 143
    job = await desk.ended(jid)
    assert job["state"] == "cancelled"
    await desk.do(jid, "read_file", 409, path="report.txt")
    assert (await desk.harness.reply(desk.cid))["state"] == "cancelled"  # Hermes' answer was stopped too


async def test_cancelling_during_another_change_leaves_an_open_question(desk):
    jid = await desk.open()
    desk.machine.slow = 5
    running = asyncio.create_task(desk.do(jid, "write_file", path="report.txt", text="x"))
    while "/file/write" not in desk.machine.calls:
        await asyncio.sleep(0.02)
    started = time.monotonic()
    await desk.harness.post(f"/jobs/{jid}/cancel")
    assert (await desk.ended(jid))["state"] == "cancelled" and time.monotonic() - started < 4
    with pytest.raises(AssertionError, match="outcome is unknown"):
        await running
    assert len((await desk.harness.get("/computers"))[0]["unresolved"]) == 1


async def test_each_command_waits_for_the_person(desk):
    jid = await desk.open("ask")

    async def decide(approve):
        running = asyncio.create_task(
            desk.do(jid, "terminal", 200 if approve else 403, command="rm report.txt")
        )
        while not (found := [a for a in await desk.harness.get("/approvals") if a["kind"] == "computer_op"]):
            await asyncio.sleep(0.02)
        assert found[0]["detail"] == "rm report.txt" and not desk.machine.commands
        async with desk.harness.client(token="tool-private") as tool:  # Hermes cannot say yes itself
            answer = await tool.post(f"/api/v1/approvals/{found[0]['id']}", json={"approve": True})
            assert answer.status_code == 401
        await desk.harness.post(f"/approvals/{found[0]['id']}", approve=approve)
        return await running

    await decide(False)
    assert not desk.machine.commands
    assert (await decide(True))["ok"]
    desk.computer.decision_seconds = 0.1
    await desk.do(jid, "terminal", 403, command="id")
    assert len(desk.machine.commands) == 1 and await desk.harness.get("/approvals") == []


async def test_limits_and_one_session_per_machine(desk):
    first = await desk.open()
    cid, release = desk.cid, desk.release
    job = await desk.ask()
    [approval] = await desk.harness.get("/approvals")
    await desk.harness.post(f"/approvals/{approval['id']}", approve=True)
    await asyncio.sleep(0.2)
    assert (await desk.harness.get(f"/jobs/{job['id']}"))["state"] == "queued"
    for _ in range(6):
        await desk.do(first, "browser_look", cid=cid)
    await desk.do(first, "browser_look", 403, cid=cid)
    await desk.harness.post(f"/jobs/{first}/cancel")
    await desk.ended(first)
    for _ in range(100):
        if job["id"] in desk.computer.sessions:
            break
        await asyncio.sleep(0.02)
    assert job["id"] in desk.computer.sessions
    release.set()


def test_targets_fail_closed(tmp_path):
    home = tmp_path / "home"
    make_repo(tmp_path / "repo")
    good = TARGET.format(slug="lab", context="private", capabilities=ALL, ask="[]", port=800)
    for text, words in [
        (good, "target_token_lab"),
        (good.replace("disposable = true", ""), "throwaway"),
        (good.replace('context = "private"', 'context = "nope"'), "unknown context"),
        (good.replace("disposable", 'host = "8.8.8.8"\ndisposable'), "not a private address"),
        (good.replace("disposable", 'host = "0.0.0.0"\ndisposable'), "not a private address"),
        (good.replace("disposable", 'host = "example.com"\ndisposable'), "IP address"),
        (good.replace('"terminal"]', '"root"]'), "unknown capabilities"),
        (good.replace('"/work"', '"/"'), "absolute path"),
    ]:
        write_config(home, tmp_path / "repo", text)
        with pytest.raises(ConfigError, match=words):
            load(home)
    twice = good + good.replace("targets.lab", "targets.copy")
    write_config(home, tmp_path / "repo", twice)
    with (home / "secrets.toml").open("a") as file:
        file.write('target_token_lab = "a"\ntarget_token_copy = "b"\n')
    with pytest.raises(ConfigError, match="same machine"):
        load(home)


def signed(tmp_path, content=b"archive", version=NOCA_VERSION, **changes):
    """An archive with a manifest in NVIDIA's format, signed with a key of this test."""
    key = Ed25519PrivateKey.generate()
    der = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    pem = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    archive = tmp_path / "noca-controllers-linux-x86_64-v0.0.2.tar.gz"
    archive.write_bytes(content)
    artifact = {
        "name": archive.name, "version": version, "platform": "linux", "architecture": "x86_64",
        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), **changes,
    }  # fmt: skip
    code = lambda data: base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")  # noqa: E731
    protected = code({"alg": "EdDSA", "kid": f"sha256:{hashlib.sha256(der).hexdigest()}"})
    payload = code({"artifact": artifact, "build": {"source_commit": NOCA_COMMIT}})
    signature = base64.urlsafe_b64encode(key.sign(f"{protected}.{payload}".encode())).decode().rstrip("=")
    return archive, {"protected": protected, "payload": payload, "signature": signature}, pem


def test_only_the_signed_pinned_release_is_accepted(tmp_path):
    archive, manifest, key = signed(tmp_path)
    assert verify(archive, manifest, "x86_64", key)["artifact"]["name"] == archive.name
    with pytest.raises(ReleaseError, match="NVIDIA's signature"):
        verify(archive, manifest, "x86_64")  # a valid signature, but by somebody else
    with pytest.raises(ReleaseError, match="NVIDIA's signature"):
        verify(archive, {**manifest, "payload": manifest["payload"][:-4] + "AAAA"}, "x86_64", key)
    with pytest.raises(ReleaseError, match="architecture"):
        verify(archive, manifest, "arm64", key)
    with pytest.raises(ReleaseError, match="cannot be read"):
        verify(archive, {}, "x86_64", key)
    archive.write_bytes(b"other!!")
    with pytest.raises(ReleaseError, match="content differs"):
        verify(archive, manifest, "x86_64", key)
    archive, manifest, key = signed(tmp_path, version="0.0.3")
    with pytest.raises(ReleaseError, match="version"):
        verify(archive, manifest, "x86_64", key)
