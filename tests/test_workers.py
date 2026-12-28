import json
import shutil
import sys
from pathlib import Path

import pytest

from .conftest import DONE, Harness, sh, write_config

HERE = Path(__file__).parent
ANSWER = "import pathlib,sys; t=pathlib.Path('answer.txt').read_text(); print(t); sys.exit(t != '42\\n')"


@pytest.fixture
async def real(tmp_path, hermes, monkeypatch):
    """The real Claude Code and Codex adapters, talking to stand-ins for the two programs."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("claude", "codex"):
        shutil.copy(HERE / f"fake_{name}.py", tools / name)
        (tools / name).chmod(0o755)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-state"))
    monkeypatch.setattr("jarvis.workers.codex.NESTS", True)  # the stand-in has no sandbox of its own
    item = Harness(tmp_path, hermes)
    write_config(
        item.home,
        item.repo,
        f"""
[workers.claude]
command = {json.dumps(str(tools / "claude"))}
[workers.codex]
command = {json.dumps(str(tools / "codex"))}
[projects.real]
context = "private"
repo = {json.dumps(str(item.repo))}
reviewer = "codex"
test_command = {json.dumps([sys.executable, "-c", ANSWER])}
""",
    )
    await item.start()
    item.tools, item.state = tools, tmp_path / "claude-state"
    yield item
    await item.stop()


def calls(item) -> list[dict]:
    return [json.loads(line) for line in (item.state / "sessions" / "calls.jsonl").read_text().splitlines()]


async def test_claude_implements_and_codex_reviews(real, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    job = await real.job("Write the answer", project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and done["simulated"] is False, done
    assert sh(real.repo, "git", "show", f"{done['result_commit']}:answer.txt") == "42"
    review = next(e for e in done["evidence"] if e["kind"] == "review")
    assert review["title"] == "codex: approve" and review["meta"]["summary"] == "answer is 42"
    (call,) = calls(real)
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert Path(call["cwd"]).parts[-3:] == ("workspaces", job["id"], "work")
    assert "--restricted" in call["args"] and "Bash" not in " ".join(call["args"])
    assert {"tool": "Write", "target": "answer.txt"} in [e["data"] for e in done["events"]]


async def test_failed_tests_resume_the_same_claude_session(real):
    job = await real.job("Write the wrong answer", project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and done["fix_round"] == 1
    first, second = calls(real)
    assert "--resume" not in first["args"] and "--resume" in second["args"]
    assert "41" in second["text"]


async def test_guidance_reaches_a_running_claude(real):
    job = await real.job("[slow] Write the answer", project="real")
    await real.until(f"/jobs/{job['id']}", ("implementing",))
    await real.post(f"/jobs/{job['id']}/steer", 202, text="and be kind")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded"
    assert sh(real.repo, "git", "show", f"{done['branch']}:steered.txt") == "and be kind"
    assert "job.steer_delivered" in [e["kind"] for e in done["events"]]


async def test_claude_errors_are_failures(real):
    for index, (text, words) in enumerate(
        [("[auth-error]", "Authentication error"), ("[crash]", "exit code 9")]
    ):
        job = await real.job(text, project="real", key=f"error-00{index}")
        done = await real.until(f"/jobs/{job['id']}", DONE)
        assert done["state"] == "failed" and words in done["outcome"]


async def test_signed_out_claude_is_named(real):
    (real.tools / "signed-out").touch()
    job = await real.job(project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "failed" and "claude auth login" in done["outcome"]


@pytest.mark.parametrize(
    ("marker", "verdict"), [("[blocking]", "request_changes"), ("[garbage]", "unavailable")]
)
async def test_unclear_or_negative_reviews_do_not_pass(real, marker, verdict):
    job = await real.job(f"Write the answer {marker}", project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and done["review_verdict"] == verdict


async def test_codex_is_not_started_where_it_cannot_be_isolated(real, monkeypatch):
    monkeypatch.setattr("jarvis.workers.codex.NESTS", False)
    job = await real.job("Write the answer", project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and "cannot be isolated" in done["outcome"]


async def test_missing_reviewer_is_not_skipped(real):
    (real.tools / "codex").unlink()
    job = await real.job("Write the answer", project="real")
    done = await real.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and "not installed" in done["outcome"]
