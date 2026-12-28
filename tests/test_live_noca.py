"""Hermes controls the disposable test machine through NOCA's real controllers. Only Hermes' model is scripted.

JARVIS_TEST_HERMES=$(command -v hermes) JARVIS_TEST_NOCA=<folder of tools/noca-vm/build.sh> \
    uv run pytest tests/test_live_noca.py

The machine must run: tools/noca-vm/run.sh <folder>. No Claude, no Codex and no model of NOCA takes part. The
recorded times go to <folder>/latency.json.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

import pytest

from jarvis.computer.noca import NocaClient, NocaError
from jarvis.computer.operations import Call, _command, read
from jarvis.computer.operations import Command as Shell
from jarvis.config import load

from .test_live_hermes import HERMES, Live, wait

VM = os.environ.get("JARVIS_TEST_NOCA")
PORT = int(os.environ.get("JARVIS_TEST_NOCA_PORT", "18000"))
pytestmark = [
    pytest.mark.hermes,
    pytest.mark.skipif(not (HERMES and VM), reason="set JARVIS_TEST_HERMES and JARVIS_TEST_NOCA"),
]


class LiveDesk(Live):
    def prepare(self) -> None:
        text = "".join(
            f"\n[targets.{slug}]\ncontext = \"private\"\ndisposable = true\nca = \"{VM}/ca.pem\"\n"
            f"capabilities = {json.dumps(rights)}\nports = {{ computer = {port}, browser = {port + 1}, "
            f"terminal = {port + 2} }}\n"
            for slug, rights, port in (
                ("lab", ["see", "control", "browser", "files", "terminal"], PORT),
                ("files-only", ["files"], 1),
            )
        )  # fmt: skip
        with (self.home / "config.toml").open("a") as file:
            file.write(text)
        with (self.home / "secrets.toml").open("a") as file:
            file.write(f'target_token_lab = "{Path(VM, "token").read_text().strip()}"\n')
            file.write('target_token_files-only = "unused"\n')
        self.cli("hermes", "setup", "--force")

    def ask(
        self, computer: str, script: str, rights: list[str], file: str, *contains: str
    ) -> tuple[str, str]:
        given = {
            "computer": computer, "title": script, "goal": f"Follow the script {script}", "capabilities": rights,
            "result_file": file, "must_contain": list(contains),
        }  # fmt: skip
        cid = self.post("/conversations", context="private")["id"]
        return cid, self.say(cid, f"[tool:jarvis_computer_start {json.dumps(given)}]")

    def session(self, script: str, rights: list[str], file: str, *contains: str) -> tuple[str, str]:
        cid, said = self.ask("lab", script, rights, file, *contains)
        assert "as soon as you approve" in said
        [approval] = self.get("/approvals")
        self.post(f"/approvals/{approval['id']}", approve=True)
        return cid, approval["ref"]

    def ends(self, jid: str, limit: float = 170) -> dict:
        ended = ("succeeded", "needs_attention", "failed", "cancelled")
        return wait(
            lambda: (j := self.get(f"/jobs/{jid}"))["state"] in ended and j, limit, "the session ends"
        )

    def on_machine(self, command: str = "", file: str = "") -> str:
        """The test's own look at the machine, past JARVIS' rules and records.

        NOCA runs one command at a time, so during a command only a file can be read.
        """

        async def look():
            target = load(self.home).targets["lab"]
            client = NocaClient(target, target.token)
            call = Call(f"test{time.time_ns()}", target, client, None, asyncio.Event(), print)
            try:
                if file:
                    return await read(call, file)
                return (await _command(call, Shell(command=command)))["output"]
            finally:
                await client.close()

        return asyncio.run(look())

    def times(self) -> list[tuple]:
        with sqlite3.connect(self.home / "jarvis.db") as db:
            return db.execute(
                "SELECT job_id, name, state, milliseconds FROM computer_operations ORDER BY seq"
            ).fetchall()


@pytest.fixture(scope="module")
def desk(tmp_path_factory):
    item = LiveDesk(tmp_path_factory.mktemp("desk"))
    item.prepare()
    try:
        for name in ("model", "hermes", "jarvis"):
            item.start(name)
        yield item
        Path(VM, "latency.json").write_text(json.dumps(item.times(), indent=1))
    finally:
        for name in list(item.running):
            item.stop(name)
        item.log.close()


def test_other_machines_and_rights_are_refused(desk):
    _, said = desk.ask("office", "report", ["browser"], "x.txt", "x")
    assert "no approved computer" in said
    _, said = desk.ask("files-only", "report", ["terminal"], "x.txt", "x")
    assert "does not allow: terminal" in said
    assert desk.get("/approvals") == [] and desk.get("/jobs") == []


def test_hermes_files_a_report_in_the_browser(desk):
    orders = "A-1001, A-1002, A-1003"
    cid, jid = desk.session("report", ["see", "browser", "files"], "weekly.txt", orders)
    job = desk.ends(jid)
    assert job["state"] == "succeeded", (job, desk.times())
    evidence = {e["kind"]: desk.get(f"/evidence/{e['id']}") for e in job["evidence"]}
    assert orders in evidence["artifact"]["content"]
    assert evidence["operations"]["meta"]["refused"] == 2 and evidence["operations"]["meta"]["uncertain"] == 0
    assert evidence["operations"]["meta"]["model_calls_by_noca"] == 0
    picture = desk.http.get(f"/evidence/{evidence['screenshot']['id']}/image").content
    assert picture.startswith(b"\x89PNG")
    Path(VM, "report.png").write_bytes(picture)
    message = desk.get(f"/conversations/{cid}")["messages"][-1]
    said = desk.answer(cid, message["id"])
    proof = evidence["artifact"]["meta"]["sha256"]
    assert said == f"saved=True terminal=True outside=True proof={proof}"
    # The machine itself agrees, and the form was sent exactly once.
    assert (
        re.sub(r"\s", "", desk.on_machine("sha256sum weekly.txt; grep -c weekly submissions.log"))
        == f"{proof}weekly.txt1"
    )


def test_hermes_edits_a_file_in_a_desktop_application(desk):
    _, jid = desk.session("note", ["see", "control", "files"], "note.txt", "Lamp ordered")
    job = desk.ends(jid)
    assert job["state"] == "succeeded", (job, desk.times())
    assert "Lamp ordered" in desk.on_machine("cat note.txt")


def test_cancelling_stops_the_command_on_the_machine(desk):
    cid, jid = desk.session("endless", ["files", "terminal"], "long.txt", "late")
    [approval] = wait(lambda: desk.get("/approvals"), 60, "Hermes asks for the command")
    assert approval["kind"] == "computer_op" and "sleep 4321" in approval["detail"]
    assert "4321" not in desk.on_machine("ps -eo args | grep -v grep | grep '^sleep'")  # not before the yes
    desk.post(f"/approvals/{approval['id']}", approve=True)

    def runs():
        with contextlib.suppress(NocaError):
            return desk.on_machine(file="/home/agent/work/long.txt") == "started\n"

    wait(runs, 30, "the command runs")
    started = time.monotonic()
    desk.post(f"/jobs/{jid}/cancel")
    job = desk.ends(jid, 40)
    print("cancelled after", round(time.monotonic() - started, 1), "s")
    assert job["state"] == "cancelled"
    assert "4321" not in desk.on_machine("ps -eo args | grep -v grep | grep '^sleep'")
    assert desk.on_machine("cat long.txt").strip() == "started"
    message = desk.get(f"/conversations/{cid}")["messages"][-1]
    assert message["state"] in ("cancelled", "stopped") or not message["reply"], message
    assert [
        row for row in desk.times() if row[0] == jid and row[1] == "write_file" and row[2] == "done"
    ] == []
