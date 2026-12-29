"""The gateway's side of memory: who may ask, what may be written when, and that nothing private is tracked."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import jarvis.memory
from jarvis.config import ConfigError
from jarvis.memory import read_profile

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "integrations" / "hermes" / "profile.example.toml"


@pytest.fixture
def plugin(monkeypatch):
    """Answers like the command of the plugin and notes what it was asked."""
    asked = []

    async def run(command, home, *args, stdin="", limit=60):
        request = json.loads(stdin)
        asked.append((home.name, args, request))
        if request.get("id") == "fact:1:1":
            return 'JARVIS-MEMORY {"error": "This entry changed", "code": "changed"}'
        return 'a notice of Hermes\nJARVIS-MEMORY {"entries": [], "limits": {}, "more": false}\n'

    monkeypatch.setattr(jarvis.memory, "hermes_cli", run)
    return asked


async def test_only_the_clients_of_a_context_reach_its_memory(harness, plugin):
    assert (await harness.get("/memory?context=private"))["context"] == "private"
    async with (
        harness.client("biz") as other,
        harness.client() as nobody,
        harness.client(token="tool-private") as tool,
    ):
        body = {"context": "private", "text": "x"}
        for client, status in ((other, 404), (nobody, 401), (tool, 401)):
            assert (await client.get("/api/v1/memory?context=private")).status_code == status
            assert (await client.patch("/api/v1/memory/fact:2:2", json=body)).status_code == status
            assert (await client.delete("/api/v1/memory/fact:2:2?context=private")).status_code == status
            assert (await client.get("/api/v1/follow-ups?context=private")).status_code == status
    assert [(home, request["do"]) for home, _, request in plugin] == [("private", "list")]


async def test_a_change_names_the_entry_and_never_shows_in_the_arguments(harness, plugin):
    changed = await harness.http.patch(
        "/api/v1/memory/fact:2:2", json={"context": "private", "text": "Ada likes tea"}
    )
    assert changed.is_success
    assert plugin == [
        ("private", ("jarvis-memory",), {"do": "edit", "id": "fact:2:2", "text": "Ada likes tea"})
    ]
    gone = await harness.http.delete("/api/v1/memory/fact:1:1?context=private")
    assert gone.status_code == 409 and gone.json()["detail"] == "This entry changed"


async def test_only_the_persons_own_message_opens_memory(harness, hermes):
    seen = {}

    async def brain(body, run):
        async with (
            harness.client(token="tool-private") as tool,
            harness.client(token="tool-business") as other,
        ):
            ids = {"session_ids": ["jarvis-unknown", body["session_id"]]}
            for name, client in (("own", tool), ("foreign", other)):
                answer = await client.post("/api/v1/hermes/answering", json=ids)
                seen[body["input"], name] = answer.json()["answering"]
        return "ok"

    hermes.brain = brain
    cid = await harness.conversation()
    await harness.post(f"/conversations/{cid}/messages", 202, text="hello", key="key-00000001")
    await harness.reply(cid)
    conversation = harness.jarvis.store.conversation(cid)
    for kind in ("job_report", "follow_up"):
        harness.jarvis.chat.send(conversation, kind, f"key-{kind}", kind=kind)
        await harness.reply(cid)
    assert seen == {
        ("hello", "own"): True, ("hello", "foreign"): False,
        ("job_report", "own"): False, ("job_report", "foreign"): False,
        ("follow_up", "own"): False, ("follow_up", "foreign"): False,
    }  # fmt: skip
    async with harness.client(token="tool-private") as tool:
        ids = {"session_ids": [conversation["session_id"]]}
        assert (await tool.post("/api/v1/hermes/answering", json=ids)).json() == {"answering": False}


async def test_a_project_conversation_points_to_earlier_decisions(harness, hermes):
    for extra, expected in (({"project": "demo"}, True), ({}, False)):
        cid = await harness.conversation(**extra)
        await harness.post(f"/conversations/{cid}/messages", 202, text="hi", key="key-00000001")
        await harness.reply(cid)
        assert ('entity "demo"' in hermes.requests[-1]["instructions"]) is expected


def test_the_example_profile_is_valid_and_mistakes_are_named(tmp_path):
    profile = read_profile(EXAMPLE)
    assert sum(len(text) + 3 for text in profile["always"]) < 1375 and profile["facts"]
    path = tmp_path / "p.toml"
    for text, problem in (
        ("allways = []", "allways"),
        ('always = "one"', "list of texts"),
        ("[[facts]]\nabout = []", "needs a text"),
        ('[[facts]]\ntext = "x"\ncategory = "secret"', "category"),
        ("always = [", "p.toml"),
    ):
        path.write_text(text)
        with pytest.raises(ConfigError, match=problem):
            read_profile(path)


def tracked() -> dict[str, str]:
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    found = {}
    for name in filter(None, names):
        try:
            found[name] = (ROOT / name).read_text("utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue  # an image or a font
    return found


def test_no_private_file_is_tracked():
    """Set JARVIS_PRIVATE_TERMS to a private file with one word per line to look for these words too."""
    files = tracked()
    private = re.compile(
        r"(^|/)(USER|MEMORY)\.md$|(^|/)(secrets|config)\.toml$|(^|/)\.env$|\.(db|sqlite3?|jsonl|pem|key)$"
        r"|(^|/)[^/]*profile[^/]*(?<!\.example)\.toml$"
    )
    assert not [name for name in files if private.search(name)]
    secret = re.compile(
        r"sk-(ant|proj)-[\w-]{20,}|gh[pousr]_\w{30,}|github_pat_\w{30,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY"
    )
    assert not [name for name, text in files.items() if secret.search(text)]
    if path := os.environ.get("JARVIS_PRIVATE_TERMS"):
        terms = [
            re.escape(line.strip()) for line in Path(path).read_text("utf-8").splitlines() if line.strip()
        ]
        assert terms
        private = re.compile(rf"(?<!\w)({'|'.join(terms)})(?!\w)", re.IGNORECASE)
        assert not [name for name, text in files.items() if private.search(text)]


@pytest.mark.parametrize(
    "name", ["USER.md", "x/MEMORY.md", "my-profile.toml", "secrets.toml", "memory_store.db"]
)
def test_git_ignores_private_files(name):
    assert subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0
