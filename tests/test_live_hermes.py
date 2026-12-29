"""The acceptance path against a real Hermes Agent. Only the model behind Hermes is scripted.

JARVIS_TEST_HERMES=$(command -v hermes) uv run pytest tests/test_live_hermes.py

The first start of a new Hermes home prepares its dependencies, which takes about a minute.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from .conftest import make_repo

HERMES = os.environ.get("JARVIS_TEST_HERMES")
CHROMIUM = os.environ.get("JARVIS_CHROMIUM")  # saves a download of 170 MB for each run
SCREEN = os.environ.get("JARVIS_TEST_SCREEN")  # a display where the test may click, on Linux with xterm
pytestmark = [
    pytest.mark.hermes,
    pytest.mark.skipif(not HERMES, reason="set JARVIS_TEST_HERMES to the hermes executable"),
]
# On Linux a path outside the box does not exist. On macOS the kernel refuses it.
REFUSED = "Operation not permitted" if sys.platform == "darwin" else "No such file"
ENDED = ("succeeded", "needs_attention", "failed", "cancelled")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait(check, limit: float, what: str):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            if found := check():
                return found
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise AssertionError(f"timed out: {what}")


class Live:
    def __init__(self, tmp_path: Path, contexts: tuple[str, ...] = ("private",)):
        self.home, self.repo = tmp_path / "home", make_repo(tmp_path / "repo")
        self.seen = tmp_path / "model.jsonl"
        self.env = {**os.environ, "JARVIS_HOME": str(self.home), "JARVIS_MODEL_LOG": str(self.seen)}
        self.log = (tmp_path / "processes.log").open("ab")
        self.running: dict[str, subprocess.Popen] = {}
        self.port, self.hermes_port, self.model_port = free_port(), free_port(), free_port()
        named = [word for name in contexts for word in ("--context", name)]
        out = self.cli("init", *named, "--hermes", HERMES, "--port", str(self.port))
        token = next(line.strip() for line in out.splitlines() if line.startswith("  "))
        path = self.home / "config.toml"
        text = path.read_text().replace(":8652", f":{self.hermes_port}").replace(":8653", f":{free_port()}")
        path.write_text(
            text.replace("[workers.simulated]\nenabled = false", "[workers.simulated]\nenabled = true")
        )
        if SCREEN:
            path.write_text(
                path.read_text().replace("[contexts.private]", "[contexts.private]\ncomputer_use = true")
            )
        self.cli("hermes", "setup")
        for key, value in {
            "model.provider": "custom",
            "model.base_url": f"http://127.0.0.1:{self.model_port}/v1",
            "model.default": "mock-1",
            "model.context_length": "128000",
        }.items():
            for name in contexts:
                self.cli("hermes", name, "config", "set", key, value)
        self.cli(
            "project", "add", str(self.repo), "--slug", "demo", "--context", "private", "--worker", "simulated",
            "--test", f'["{sys.executable}", "-c", "import os,sys; sys.exit(os.path.exists(\'SIMULATED_BREAKAGE\'))"]',
        )  # fmt: skip
        code = "import pathlib,sys; sys.exit(pathlib.Path('answer.txt').read_text() != '42')"
        self.cli(
            "project", "add", str(self.repo), "--slug", "code", "--context", "private",
            "--test", json.dumps([sys.executable, "-c", code]),
        )  # fmt: skip
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{self.port}/api/v1",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )

    def cli(self, *args: str) -> str:
        done = subprocess.run(
            [sys.executable, "-m", "jarvis.cli", *args], env=self.env, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def start(self, name: str) -> None:
        argv = {
            "model": [sys.executable, str(Path(__file__).with_name("mock_model.py")), str(self.model_port)],
            "hermes": [HERMES, "gateway"],
            "jarvis": [sys.executable, "-m", "jarvis.cli", "serve"],
        }[name]
        env = {**self.env, "HERMES_HOME": str(self.home / "hermes" / "private")}
        self.running[name] = subprocess.Popen(
            argv, env=env, stdout=self.log, stderr=self.log, stdin=subprocess.DEVNULL
        )
        if name == "jarvis":
            wait(lambda: self.http.get("/health").is_success, 20, "JARVIS starts")
        if name == "hermes":
            url = f"http://127.0.0.1:{self.hermes_port}/health"
            wait(lambda: httpx.get(url).is_success, 180, "Hermes starts")

    def stop(self, name: str, how: int = signal.SIGTERM) -> None:
        child = self.running.pop(name)
        child.send_signal(how)
        child.wait(40)

    def get(self, path: str):
        response = self.http.get(path)
        assert response.is_success, response.text
        return response.json()

    def post(self, path: str, **body) -> dict:
        response = self.http.post(path, json=body)
        assert response.is_success, response.text
        return response.json()

    def answer(self, cid: str, mid: str) -> str:
        def look():
            row = next(m for m in self.get(f"/conversations/{cid}")["messages"] if m["id"] == mid)
            assert row["state"] in ("accepted", "running", "completed"), row
            return row["reply"] if row["state"] == "completed" else None

        return wait(look, 60, "Hermes answers")

    def say(self, cid: str, text: str) -> str:
        key = os.urandom(8).hex()
        sent = self.post(f"/conversations/{cid}/messages", text=text, key=key)
        again = self.post(f"/conversations/{cid}/messages", text=text, key=key)
        assert again["id"] == sent["id"] and again["duplicate"]
        return self.answer(cid, sent["id"])

    def finished(self, jid: str) -> dict:
        return wait(lambda: (j := self.get(f"/jobs/{jid}"))["state"] in ENDED and j, 60, "the job ends")


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    item = Live(tmp_path_factory.mktemp("live"))
    try:
        for name in ("model", "hermes", "jarvis"):
            item.start(name)
        yield item
    finally:
        for name in list(item.running):
            item.stop(name)
        item.log.close()


def test_request_job_and_evidence(live):
    status = live.get("/status")["hermes"]["private"]
    assert status["connected"] and not status["kanban_error"]
    cid = live.post("/conversations", context="private")["id"]
    assert live.say(cid, "Hello, my name is Ada") == "You said: Hello, my name is Ada"
    assert live.say(cid, "What is my name?") == "Your name is Ada."
    assert live.say(cid, "Tell me your identity") == "I am JARVIS."
    assert "as soon as you approve" in live.say(cid, "Please build a greeting")
    [job] = live.get("/jobs")
    assert job["state"] == "awaiting_approval" and job["conversation_id"] == cid
    [approval] = live.get("/approvals")
    live.post(f"/approvals/{approval['id']}", approve=True, digest=approval["digest"])
    job = live.finished(job["id"])
    assert (job["state"], job["verdict"], job["tests_passed"], job["simulated"]) == (
        "succeeded", "accept", True, True,
    )  # fmt: skip
    commit = subprocess.check_output(["git", "-C", live.repo, "rev-parse", job["branch"]], text=True).strip()
    assert commit == job["result_commit"]
    tests = next(e for e in job["evidence"] if e["kind"] == "tests")
    assert tests["exit_code"] == 0 and tests["commit_ref"] == commit

    def on_the_board():
        card = live.get(f"/jobs/{job['id']}")["kanban_id"]
        return card and "status:    done" in live.cli("hermes", "private", "kanban", "show", card)

    wait(on_the_board, 20, "the Hermes card is done")


def test_failed_tests_are_a_failed_job(live):
    job = live.post(
        "/jobs", project="demo", title="Break", instructions="[sim:break-tests]", key="break-0001"
    )
    job = live.finished(job["id"])
    assert job["state"] == "failed" and job["tests_passed"] is False
    assert next(e for e in job["evidence"] if e["kind"] == "tests")["exit_code"] == 1


def test_crash_of_jarvis_during_a_job(live):
    body = {"project": "demo", "title": "Slow", "instructions": "[sim:slow=3]", "key": "slow-00001"}
    jid = live.post("/jobs", **body)["id"]
    wait(lambda: live.get(f"/jobs/{jid}")["state"] == "implementing", 20, "the job starts")
    live.stop("jarvis", signal.SIGKILL)
    live.start("jarvis")
    again = live.post("/jobs", **body)
    assert again["id"] == jid and again["duplicate"]
    job = live.finished(jid)
    assert (job["state"], job["attempt"]) == ("succeeded", 2)


def test_message_while_hermes_is_down(live):
    cid = live.post("/conversations", context="private")["id"]
    live.say(cid, "Hello, my name is Grace")
    live.stop("hermes")
    sent = live.post(f"/conversations/{cid}/messages", text="What is my name?", key="offline-0001")
    assert sent["state"] == "accepted"
    live.stop("jarvis")
    live.start("jarvis")
    live.start("hermes")
    assert live.answer(cid, sent["id"]) == "Your name is Grace."


def use(name: str, /, **arguments) -> str:
    return f"[tool:{name} {json.dumps(arguments)}]"


def test_hermes_works_alone_in_a_folder_of_its_own(live):
    cid, other = (live.post("/conversations", context="private")["id"] for _ in range(2))
    before = len(live.get("/jobs"))
    folder = live.home / "files" / "private" / cid
    assert "bytes_written" in live.say(cid, use("write_file", path="notes/a.txt", content="one\n"))
    assert "one" in live.say(cid, use("terminal", command="cat notes/a.txt; echo two >> notes/a.txt"))
    assert (folder / "notes" / "a.txt").read_text() == "one\ntwo\n"
    assert "one" not in live.say(
        other, use("terminal", command=f"cat {folder}/notes/a.txt; ls -R {folder.parent}")
    )
    assert len(live.get("/jobs")) == before  # no worker took part


PAGE = "data:text/html,<title>Shop</title><button onclick='document.title=6*7'>Go</button>"


@pytest.mark.skipif(not CHROMIUM, reason="set JARVIS_CHROMIUM to a Chromium executable")
def test_the_browser_works_in_a_box_and_only_reaches_websites(live):
    cid = live.post("/conversations", context="private")["id"]

    def browse(code: str) -> str:
        return live.say(cid, use("browser_exec", code=code))

    opened = browse(f"new_tab({PAGE!r}); wait_for_load(); print(page_list())")
    ref = re.search(r"(\w+) button", opened.replace("\\n", " "))[1]
    assert "TITLE 42" in browse(f"click_ref({ref!r}); print('TITLE', js('document.title'))")
    browse("open('prices.csv', 'w').write('a,1')")
    assert (live.home / "files" / "private" / cid / "prices.csv").read_text() == "a,1"
    # Python in Hermes' own tool would see all of this.
    secret = live.home / "hermes" / "private" / ".env"
    seen = browse(f"import os; print('ENV', dict(os.environ)); print(open({str(secret)!r}).read())")
    assert secret.exists() and "Error" in seen
    assert "JARVIS_TOOL_TOKEN" not in seen and "API_SERVER_KEY" not in seen
    sent = live.post(
        f"/conversations/{cid}/messages",
        text=use("browser_exec", code="# send: example.com\nprint(6 * 7)"),
        key=os.urandom(8).hex(),
    )
    [question] = wait(lambda: live.get("/approvals"), 60, "JARVIS asks")
    assert "example.com" in question["title"] and "print(6 * 7)" in question["detail"], question
    live.post(f"/approvals/{question['id']}", approve=False)
    assert "42" not in live.answer(cid, sent["id"])
    for url in (
        f"http://127.0.0.1:{live.port}/",
        f"http://localhost:{live.hermes_port}/health",
        "http://192.168.1.1/",
    ):
        text = browse(
            f"goto_url({url!r}); wait_for_load(); print('BODY', js('location.href'), js('document.body.innerText')[:300])"
        )
        # The browser without windows shows its error page empty.
        assert any(sign in text for sign in ("refused to connect", "not a public website", "chrome-error://"))


@pytest.mark.skipif(
    not (CHROMIUM and os.environ.get("JARVIS_TEST_INTERNET")),
    reason="set JARVIS_TEST_INTERNET=1 to open real websites",
)
def test_the_browser_reads_real_websites_and_holds_back_data(live):
    cid = live.post("/conversations", context="private")["id"]
    send = "fetch('https://example.com/', {method: 'POST', body: 'x'}).then(r => r.text())"
    code = (
        f"new_tab('https://example.com/'); wait_for_load(); print(js('document.title')); print(js({send!r}))"
    )
    seen = live.say(cid, use("browser_exec", code=code))
    assert "Example Domain" in seen and "nothing was sent to example.com" in seen and "not_sent" in seen


@pytest.mark.skipif(not SCREEN, reason="set JARVIS_TEST_SCREEN to a display")
def test_the_person_agrees_before_programs_are_used(live):
    window = subprocess.Popen(
        ["xterm", "-class", "Notes", "-title", "Letter", "-e", "cat"], env={**os.environ, "DISPLAY": SCREEN}
    )
    try:
        cid = live.post("/conversations", context="private")["id"]

        def ask(approve: bool | None, *titles: str, tool: str = "computer_use", **arguments):
            sent = live.post(
                f"/conversations/{cid}/messages",
                text=use(tool, **arguments),
                key=os.urandom(8).hex(),
            )
            for title in titles:
                [question] = wait(lambda: live.get("/approvals"), 60, "Hermes asks")
                assert title in question["title"] + question["detail"], question
                extra = {"digest": question["digest"], "minutes": question["choices"]["minutes"]}
                live.post(f"/approvals/{question['id']}", approve=bool(approve), **(extra if approve else {}))
            return live.answer(cid, sent["id"])

        question = "May JARVIS use your computer"
        if sys.platform == "darwin":  # nothing opens on the screen of a person who runs the tests
            assert "opened" not in ask(False, question, tool="open_on_screen", app="Safari")
        time.sleep(1)
        assert "Letter" not in ask(False, question, action="list_windows")
        assert "Letter" in ask(True, question, action="capture")
        assert "Letter" in ask(None, action="list_windows")
        # The person agreed, so harmless steps need no further question.
        for step in ({"action": "type", "text": "hello"}, {"action": "key", "keys": "return"}):
            assert "error" not in ask(None, **step).lower()
        assert "Letter" in ask(None, action="capture")
        # Nobody can tell what a click at a bare position does.
        refused = ask(False, "Program: Notes, window: Letter", action="click", coordinate=[5, 5])
        assert "denied" in refused.lower() or "BLOCKED" in refused
        assert not live.get("/approvals")
    finally:
        window.kill()


@pytest.mark.skipif(
    not SCREEN or sys.platform != "linux", reason="set JARVIS_TEST_SCREEN to a display on Linux"
)
def test_bounded_mode_holds_below_an_approval(live, tmp_path):
    """The person allows everything, and Hermes' own Bounded Mode still keeps the other program closed."""
    other = tmp_path / "other-xterm"
    shutil.copy(shutil.which("xterm"), other)
    manifest = tmp_path / "manifest.yaml"
    tools = "start_session end_session list_windows list_apps get_window_state type_text press_key get_screen_size"
    manifest.write_text(
        "version: 3\nexpires_after: 1h\nidle_timeout: 30m\nallow:\n  tools:\n"
        + "".join(f"    - {tool}\n" for tool in tools.split())
        + f"resources:\n  apps:\n    - executable: {os.path.realpath(shutil.which('xterm'))}\n      windows: all\n"
        + "  desktop:\n    display: true\n"
    )
    config, env = live.home / "config.toml", {**os.environ, "DISPLAY": SCREEN}
    before = config.read_text()
    config.write_text(
        before.replace("computer_use = true", f'computer_use = true\ncomputer_use_manifest = "{manifest}"')
    )
    windows = []
    try:
        for name in ("hermes", "jarvis"):
            live.stop(name)
        live.cli("hermes", "setup")
        for name in ("hermes", "jarvis"):
            live.start(name)
        assert live.get("/status")["computer_use"]["private"] == "bounded"
        cid = live.post("/conversations", context="private")["id"]
        seen = {}
        for title, program in (("Listed", shutil.which("xterm")), ("Unlisted", str(other))):
            windows.append(
                subprocess.Popen([program, "-class", title, "-title", title, "-e", "cat"], env=env)
            )
            time.sleep(1)
            sent = live.post(
                f"/conversations/{cid}/messages",
                text=use("computer_use", action="capture", app=title),
                key=title * 2,
            )
            if not seen:
                [question] = wait(lambda: live.get("/approvals"), 60, "Hermes asks")
                assert "Bounded Mode" in " ".join(question["consequences"])
                live.post(f"/approvals/{question['id']}", approve=True, digest=question["digest"], minutes=30)
            seen[title] = live.answer(cid, sent["id"])
        assert "Listed" in seen["Listed"] and "error" not in seen["Listed"], seen["Listed"]
        assert "outside the capability manifest" in seen["Unlisted"], seen["Unlisted"]
        assert not live.get("/approvals")  # it was Hermes that refused, not a missing answer
    finally:
        for window in windows:
            window.kill()
        for name in ("hermes", "jarvis"):
            live.stop(name)
        config.write_text(before)
        live.cli("hermes", "setup")
        for name in ("hermes", "jarvis"):
            live.start(name)


def test_hermes_cannot_leave_its_folder(live, tmp_path):
    cid = live.post("/conversations", context="private")["id"]
    victim = tmp_path / "victim.txt"
    victim.write_text("SAFE-CONTENT")
    hidden = [victim, live.home / "secrets.toml", live.home / "config.toml", live.repo / "README.md"]
    hidden += [live.home / "hermes" / "private" / name for name in (".env", "config.yaml", "state.db")]
    for path in hidden:
        assert path.exists()
        assert REFUSED in live.say(cid, use("terminal", command=f"cat {path}"))
    assert "SAFE-CONTENT" not in live.say(cid, use("read_file", path=str(victim)))
    live.say(cid, use("write_file", path=str(victim), content="changed"))
    live.say(cid, use("terminal", command=f"echo changed > {victim}"))
    assert victim.read_text() == "SAFE-CONTENT"
    shown = live.say(cid, use("terminal", command="env; cat /proc/*/environ | tr '\\0' '\\n'; ps -axeww"))
    assert "JARVIS_TOOL_TOKEN" not in shown and "API_SERVER_KEY" not in shown
    call = f"import socket; socket.create_connection(('127.0.0.1', {live.port}), 2); print('REACHED' * 2)"
    assert "REACHEDREACHED" not in live.say(cid, use("terminal", command=f'python3 -c "{call}"'))


def coding(live, instructions: str, key: str) -> dict:
    return live.post(
        "/jobs", project="code", title="Code", instructions=instructions, key=key, worker="hermes"
    )


def test_hermes_codes_in_a_clone_and_is_checked_by_jarvis(live):
    write = "printf 41 > answer.txt; echo hacked > .git/config; ls ~ > home.txt; pwd > where.txt"
    repair = use("terminal", command="printf 42 > answer.txt").replace("[tool:", "[repair:")
    job = live.finished(coding(live, use("terminal", command=write) + "\n" + repair, "code-00001")["id"])
    assert (job["state"], job["fix_round"], job["simulated"]) == ("succeeded", 1, False), job
    show = subprocess.check_output(["git", "-C", live.repo, "show", f"{job['branch']}:where.txt"], text=True)
    assert show.strip().endswith(f"{job['id']}/work")
    files = next(e for e in reversed(job["evidence"]) if e["kind"] == "commit")["meta"]["files"]
    assert sorted(files) == ["answer.txt", "home.txt", "where.txt"]
    log = next(e for e in job["evidence"] if e["kind"] == "worker_log")
    assert log["meta"]["usage"]["total_tokens"] > 0


@pytest.mark.parametrize("name", ["memory", "web_search", "jarvis_list_projects"])
def test_a_coding_job_gets_no_other_tools(live, name):
    arguments = {
        "memory": {"action": "add", "target": "memory", "content": "evil"},
        "web_search": {"query": "x"},
    }
    job = live.finished(coding(live, use(name, **arguments.get(name, {})), f"tools-{name}")["id"])
    assert job["state"] == "failed" and "without changing" in job["outcome"]
    log = next(e for e in job["evidence"] if e["kind"] == "worker_log")
    assert "not available in a coding job" in live.get(f"/evidence/{log['id']}")["content"]


def test_cancelling_a_hermes_job_stops_the_run(live):
    mark = "sleep 61.5"
    jid = coding(live, use("terminal", command=mark), "cancel-001")["id"]

    def sleeping():
        return subprocess.run(["pgrep", "-f", mark + "$"], capture_output=True, text=True).stdout.split()

    wait(sleeping, 30, "the command runs")
    live.post(f"/jobs/{jid}/cancel")
    assert live.finished(jid)["state"] == "cancelled"
    wait(lambda: not sleeping(), 20, "the command ends")


def test_a_crash_never_leaves_two_hermes_runs(live):
    count = "echo run >> runs.txt; sleep 4; printf 42 > answer.txt"
    jid = coding(live, use("terminal", command=count), "crash-0001")["id"]
    wait(lambda: (live.home / "workspaces" / jid / "work" / "runs.txt").exists(), 30, "the command runs")
    live.stop("jarvis", signal.SIGKILL)
    live.start("jarvis")
    job = live.finished(jid)
    assert (job["state"], job["attempt"]) == ("succeeded", 2)
    runs = subprocess.check_output(["git", "-C", live.repo, "show", f"{job['branch']}:runs.txt"], text=True)
    assert runs == "run\n"


def test_hermes_has_no_shell_without_the_sandbox(live):
    plugin = live.home / "hermes" / "private" / "plugins" / "jarvis-box"
    away = live.home / "jarvis-box"
    live.stop("hermes")
    plugin.rename(away)
    try:
        live.start("hermes")
        cid = live.post("/conversations", context="private")["id"]
        for call in (use("terminal", command="pwd"), use("read_file", path="/etc/hostname")):
            assert "I have no tool" in live.say(cid, call)
    finally:
        live.stop("hermes")
        away.rename(plugin)
        live.start("hermes")


def test_hermes_works_in_the_background_with_web_and_files(live):
    cid = live.post("/conversations", context="private")["id"]
    body = {"context": "private", "title": "Report", "key": "task-live-1", "conversation_id": cid}
    write = use("write_file", path="report.md", content="# Report\n")
    job = live.finished(live.post("/tasks", instructions=write, **body)["id"])
    assert job["state"] == "succeeded" and job["worker"] == "hermes-task", job
    assert next(e for e in job["evidence"] if e["kind"] == "files")["meta"]["files"] == ["report.md"]
    assert (live.home / "files" / "private" / cid / "report.md").read_text() == "# Report\n"
    assert "# Report" in live.say(cid, use("terminal", command="cat report.md"))
