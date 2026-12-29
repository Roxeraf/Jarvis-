import asyncio
import os
import signal
import sqlite3
import subprocess
import sys
import textwrap

import psutil

from jarvis.config import load
from jarvis.store import Store

from .conftest import DONE, sh


async def test_verified_job_has_commit_and_test_evidence(harness):
    before = sh(harness.repo, "git", "rev-parse", "HEAD")
    job = await harness.job()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded", done
    assert done["simulated"] is True and done["verdict"] == "accept"
    kinds = {e["kind"]: e for e in done["evidence"]}
    assert set(kinds) == {"worker_log", "commit", "tests", "review"}
    assert kinds["tests"]["exit_code"] == 0 and "checking" in kinds["tests"]["preview"]
    assert kinds["tests"]["commit_ref"] == done["result_commit"]
    # The result is a new branch. The approved repository's own branch and files are untouched.
    assert sh(harness.repo, "git", "rev-parse", done["branch"]) == done["result_commit"]
    assert sh(harness.repo, "git", "rev-parse", "HEAD") == before
    assert sh(harness.repo, "git", "status", "--porcelain") == ""
    assert not (harness.home / "workspaces" / job["id"]).exists()


async def test_failed_tests_are_reported_as_failed(harness):
    job = await harness.job("[sim:break-tests]")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "failed" and done["tests_passed"] is False
    tests = [e for e in done["evidence"] if e["kind"] == "tests"]
    assert [t["exit_code"] for t in tests] == [1, 1]  # the first result and one repair round
    assert done["result_commit"]
    report = await harness.reply(done["conversation_id"])
    assert report["kind"] == "job_report" and report["state"] == "completed"
    sent = harness.hermes.requests[-1]["input"]
    assert "FAILED" in sent and "VERDICT" not in sent


async def test_worker_can_repair_failed_tests_once(harness):
    job = await harness.job("[sim:fix-later]")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and done["fix_round"] == 1
    assert [e["exit_code"] for e in done["evidence"] if e["kind"] == "tests"] == [1, 0]


async def test_worker_claims_alone_never_succeed(harness):
    for index, (text, state, words) in enumerate(
        [
            ("[sim:fail]", "failed", "failed"),
            ("[sim:no-change]", "failed", "without changing"),
            ("[sim:reject]", "needs_attention", "reviewer asked for changes"),
        ]
    ):
        job = await harness.job(text, key=f"claim-00{index}")
        done = await harness.until(f"/jobs/{job['id']}", DONE)
        assert done["state"] == state and words in done["outcome"], done
    job = await harness.job(project="untested")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and "not verified" in done["outcome"]


async def test_hermes_can_only_downgrade(harness):
    async def reject(body, run):
        return "Missing a part.\nVERDICT: REJECT"

    harness.hermes.brain = reject
    job = await harness.job()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and done["tests_passed"] is True

    async def both(body, run):
        return "VERDICT: ACCEPT\nVERDICT: REJECT"

    harness.hermes.brain = both
    job = await harness.job(key="second-key")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "needs_attention" and "no clear judgement" in done["outcome"]


async def test_repeated_dispatch_creates_one_job(harness):
    results = await asyncio.gather(*(harness.job("[sim:slow=1]") for _ in range(8)))
    assert len({r["id"] for r in results}) == 1
    assert sorted(r["duplicate"] for r in results) == [False] + [True] * 7
    await harness.post(
        "/jobs", 409, project="demo", title="A task", instructions="other work", key="key-00000001"
    )
    assert len(await harness.get("/jobs")) == 1
    assert len(await harness.get("/conversations")) == 1


async def test_queue_runs_one_job_per_project(harness):
    first = await harness.job("[sim:slow=1.5]")
    second = await harness.job("[sim:slow=0.1]", key="key-00000002")
    await harness.until(f"/jobs/{first['id']}", ("implementing",))
    assert (await harness.get(f"/jobs/{second['id']}"))["state"] == "queued"
    assert (await harness.until(f"/jobs/{second['id']}", DONE))["state"] == "succeeded"
    assert (await harness.get(f"/jobs/{first['id']}"))["state"] == "succeeded"


async def test_cancel_kills_the_worker(harness):
    job = await harness.job("[sim:slow=30]")
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    while not (pid := harness.jarvis.store.job(job["id"])["pid"]):
        await asyncio.sleep(0.02)
    await harness.post(f"/jobs/{job['id']}/cancel")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "cancelled" and not psutil.pid_exists(pid)
    waiting = await harness.job("[sim:slow=30]", key="key-00000002")
    queued = await harness.job(key="key-00000003")
    await harness.until(f"/jobs/{waiting['id']}", ("implementing",))
    assert (await harness.post(f"/jobs/{queued['id']}/cancel"))["state"] == "cancelled"


async def test_steer_reaches_the_worker(harness):
    job = await harness.job("[sim:slow=2]")
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await harness.post(f"/jobs/{job['id']}/steer", 202, text="use blue")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    kinds = [e["kind"] for e in done["events"]]
    assert kinds.index("job.steer_accepted") < kinds.index("job.steer_delivered")
    log = next(e for e in done["evidence"] if e["kind"] == "worker_log")
    assert "use blue" in (await harness.get(f"/evidence/{log['id']}"))["content"]
    await harness.post(f"/jobs/{job['id']}/steer", 409, text="too late")


async def test_orderly_restart_keeps_accepted_work(harness):
    running = await harness.job("[sim:slow=1]")
    queued = await harness.job(key="key-00000002")
    await harness.until(f"/jobs/{running['id']}", ("implementing",))
    await harness.restart()
    for job in (running, queued):
        done = await harness.until(f"/jobs/{job['id']}", DONE)
        assert done["state"] == "succeeded" and done["attempt"] == 1


async def test_hard_crash_recovers_and_stops_orphans(harness):
    """Kill a real gateway process with SIGKILL in the middle of a job, then start again on its data."""
    await harness.stop()
    script = textwrap.dedent("""
        import asyncio, sys
        from pathlib import Path
        from jarvis.app import Jarvis
        from jarvis.config import load
        async def main():
            jarvis = Jarvis(load(Path(sys.argv[1])))
            await jarvis.start()
            project = jarvis.config.projects["demo"]
            job, _ = jarvis.engine.submit(project, title="t", instructions="[sim:slow=2]", source="test",
                                          dedupe_key="crash", conversation_id=None, authorized=True)
            print(job["id"], flush=True)
            await asyncio.sleep(60)
        asyncio.run(main())
    """)
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(harness.home)], stdout=subprocess.PIPE, text=True
    )
    jid = process.stdout.readline().strip()
    pid = None
    while not pid:
        await asyncio.sleep(0.05)
        with sqlite3.connect(harness.home / "jarvis.db") as db:
            pid = db.execute("SELECT pid FROM jobs WHERE id=?", (jid,)).fetchone()[0]
    os.kill(process.pid, signal.SIGKILL)
    process.wait()
    assert psutil.pid_exists(pid), "the worker outlives a killed gateway, so recovery must stop it"
    await harness.start()
    assert not psutil.pid_exists(pid)
    done = await harness.until(f"/jobs/{jid}", DONE)
    assert done["attempt"] == 2 and done["tests_passed"] is True
    assert "job.requeued" in [e["kind"] for e in done["events"]]


async def test_no_endless_attempts(harness):
    job = await harness.job("[sim:slow=30]")
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await harness.stop()
    store = Store(load(harness.home).db_path)
    store.update_job(job["id"], state="testing", attempt=2)
    store.close()
    await harness.start()
    done = await harness.get(f"/jobs/{job['id']}")
    assert done["state"] == "failed" and "No attempts are left" in done["outcome"]


async def test_evaluation_survives_a_restart(harness):
    gate = asyncio.Event()

    async def slow(body, run):
        await gate.wait()
        return "Good.\nVERDICT: ACCEPT"

    harness.hermes.brain = slow
    job = await harness.job()
    await harness.until(f"/jobs/{job['id']}", ("evaluating",))
    await asyncio.sleep(0.3)
    await harness.restart()
    assert (await harness.get(f"/jobs/{job['id']}"))["state"] == "evaluating"
    gate.set()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "succeeded" and done["attempt"] == 1
    assert len(harness.hermes.requests) == 1  # the same run was found again, not started twice


async def test_retry_is_a_new_job(harness):
    job = await harness.job("[sim:fail]")
    await harness.until(f"/jobs/{job['id']}", DONE)
    again = await harness.post(f"/jobs/{job['id']}/retry", 202, key="retry-0001")
    assert again["id"] != job["id"] and again["conversation_id"] == job["conversation_id"]


async def test_hermes_learns_the_limits_of_the_gateway(harness):
    """A first real job was rejected because the worker had not run tests, which it is not allowed to do."""
    cid = await harness.conversation()
    for project, review in (("auto", "not configured for this project"), ("demo", "approve")):
        job = await harness.job(project=project, key=f"limits-{project}", conversation_id=cid)
        assert (await harness.until(f"/jobs/{job['id']}", DONE))["state"] == "succeeded"
        report = next(
            m for m in harness.jarvis.store.all("SELECT * FROM messages") if m["job_id"] == job["id"]
        )
        assert f"Independent review: {review}" in report["text"]
        assert "the worker may not be allowed to run commands" in report["text"]


class Errand:
    """A runner without a repository."""

    name, simulated = "errand", True

    def __init__(self, repeatable: bool = True):
        self.repeatable, self.started, self.gate, self.engine = repeatable, [], asyncio.Event(), None

    async def available(self) -> tuple[bool, str]:
        return True, ""

    async def run(self, job: dict) -> None:
        self.started.append(job["attempt"])
        self.engine.store.add_evidence(job, "note", "What happened", "it rang twice")
        await self.gate.wait()
        self.engine.finish(job["id"], "succeeded", "Errand done")

    def join(self, harness):
        self.engine = harness.jarvis.engine
        self.engine.runners[self.name] = self
        return self

    def submit(self, key: str, authorized: bool = True, conversation_id: str | None = None) -> dict:
        return self.engine.submit_task(
            runner="errand", context="private", project="door", title="Ring", instructions="Ring twice",
            source="test", dedupe_key=key, conversation_id=conversation_id, authorized=authorized,
        )[0]  # fmt: skip


async def test_a_runner_shares_approval_evidence_and_report(harness):
    errand = Errand().join(harness)
    cid = await harness.conversation()
    job = errand.submit("one", authorized=False, conversation_id=cid)
    assert job["state"] == "awaiting_approval" and errand.submit("one", authorized=False)["id"] == job["id"]
    [approval] = await harness.get("/approvals")
    assert approval["risk"]["level"] == "unclear" and "copy" not in " ".join(approval["consequences"])
    await harness.approve(approval)
    errand.gate.set()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert (done["state"], done["outcome"], errand.started) == ("succeeded", "Errand done", [1])
    report = harness.jarvis.engine.report_text(harness.jarvis.store.job(job["id"]), ask_verdict=False)
    assert "it rang twice" in report and "Tests" not in report


async def test_a_runner_job_can_be_cancelled(harness):
    errand = Errand().join(harness)
    job = errand.submit("one")
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await harness.post(f"/jobs/{job['id']}/cancel")
    assert (await harness.until(f"/jobs/{job['id']}", DONE))["state"] == "cancelled"


async def test_work_that_may_have_acted_is_not_started_again(harness):
    errand = Errand(repeatable=False).join(harness)
    job = errand.submit("one")
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await harness.restart()
    done = await harness.get(f"/jobs/{job['id']}")
    assert done["state"] == "needs_attention" and "interrupted" in done["outcome"] and errand.started == [1]
