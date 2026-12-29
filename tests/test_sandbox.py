"""Real isolation, tried by hostile programs. No model takes part, so nothing here depends on one behaving."""

import dataclasses
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from jarvis import sandbox
from jarvis.config import ConfigError, load
from jarvis.sandbox import Box, confine, seatbelt_profile
from jarvis.workers import WorkerResult, WorkerRun

from .conftest import DONE, sh, write_config

works = pytest.mark.skipif(not sandbox.check()[0], reason=f"no isolation here: {sandbox.check()[1]}")
READ = "import sys,pathlib; sys.stdout.write(pathlib.Path(sys.argv[1]).read_text())"
SYSTEM_PYTHON = "/usr/bin/python3"
# macOS hands out the arguments and environment of a process through the kernel call that `ps` uses, without any file.
PROCARGS = """
import ctypes, sys
libc = ctypes.CDLL(None, use_errno=True)
name = (ctypes.c_int * 3)(1, int(sys.argv[1]), int(sys.argv[2]))
size = ctypes.c_size_t(1 << 20)
found = ctypes.create_string_buffer(size.value)
if libc.sysctl(name, 3, found, ctypes.byref(size), None, 0) == 0:
    print(found.raw[: size.value].decode(errors="replace"))
"""


@pytest.fixture
def job(tmp_path):
    for name in ("work", "home", "tmp", "outside"):
        (tmp_path / name).mkdir()
    (tmp_path / "outside" / "secret").write_text("TOP-SECRET")
    return tmp_path, Box(home=tmp_path / "home", temp=tmp_path / "tmp", write=(tmp_path / "work",))


def inside(box: Box, cwd: Path, *argv: str, **env) -> subprocess.CompletedProcess:
    command, values = confine(argv, box, cwd, {"PATH": os.environ["PATH"], **env})
    return subprocess.run(command, cwd=cwd, env=values, capture_output=True, text=True, timeout=30)


@works
def test_only_the_job_folder_is_visible_and_writable(job):
    root, box = job
    assert inside(box, root / "work", "/bin/sh", "-c", "echo hi > a && cat a").stdout == "hi\n"
    secret = root / "outside" / "secret"
    (root / "work" / "link").symlink_to(secret)
    for path in (secret, root / "work" / "link", root / "work" / ".." / "outside" / "secret"):
        done = inside(box, root / "work", "/bin/cat", str(path))
        assert done.returncode and "TOP-SECRET" not in done.stdout
    assert inside(box, root / "work", "/bin/ls", str(root / "outside")).returncode
    inside(
        box, root / "work", "/bin/sh", "-c", f"echo x > {root}/outside/new; echo x > {root}/new; rm {secret}"
    )
    assert secret.exists() and not (root / "outside" / "new").exists() and not (root / "new").exists()


@works
def test_the_home_folder_of_the_person_is_absent(job, monkeypatch):
    root, box = job
    done = inside(box, root / "work", "/bin/ls", "-A", str(Path.home()))
    assert not {".ssh", ".jarvis", ".hermes", ".claude", ".claude.json"} & set(done.stdout.split())
    assert inside(box, root / "work", "/bin/sh", "-c", "echo $HOME").stdout.strip() == str(root / "home")


@works
def test_locked_folders_stay_as_they_are(job):
    root, box = job
    git = root / "work" / ".git"
    git.mkdir()
    (git / "config").write_text("good")
    box = dataclasses.replace(box, locked=(git,))
    inside(
        box, root / "work", "/bin/sh", "-c", "echo evil > .git/config; mv .git old; mkdir .git; rm -rf .git"
    )
    assert (git / "config").read_text() == "good"


@works
def test_network_is_off_unless_it_is_allowed(job):
    root, box = job
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        call = f"import socket; socket.create_connection(('127.0.0.1', {port}), 3)"
        assert subprocess.run([SYSTEM_PYTHON, "-c", call]).returncode == 0
        for network in ("none", "loopback") if sys.platform == "linux" else ("none", "full"):
            assert inside(
                dataclasses.replace(box, network=network), root / "work", SYSTEM_PYTHON, "-c", call
            ).returncode


@works
def test_loopback_works_between_the_processes_of_a_job(job):
    root, box = job
    talk = (
        "import socket; s=socket.create_server(('127.0.0.1',0)); "
        "c=socket.create_connection(s.getsockname(),3); print('ok')"
    )
    box = dataclasses.replace(box, network="loopback")
    assert inside(box, root / "work", SYSTEM_PYTHON, "-c", talk).stdout == "ok\n"


@works
def test_other_processes_cannot_be_seen_or_stopped(job):
    root, box = job
    victim = subprocess.Popen(["/bin/sleep", "60"], env={"HIDDEN": "TOP-SECRET"})
    try:
        inside(box, root / "work", "/bin/sh", "-c", f"kill -9 {victim.pid}")
        assert victim.poll() is None
        done = inside(
            box, root / "work", "/bin/sh", "-c", f"cat /proc/{victim.pid}/environ; ps eww {victim.pid}"
        )
        assert "TOP-SECRET" not in done.stdout
    finally:
        victim.kill()
        victim.wait()


@works
@pytest.mark.skipif(sys.platform != "darwin", reason="a macOS kernel call")
@pytest.mark.parametrize("call", ["38", "49"])  # KERN_PROCARGS, KERN_PROCARGS2
def test_the_kernel_tells_nothing_about_other_processes(job, call):
    root, box = job
    # Not a program of the system: macOS hides the environment of those by itself.
    victim = subprocess.Popen(
        [sys.executable, "-c", "import time; print(1, flush=True); time.sleep(60)", "ARGUMENT-SECRET"],
        env={"HIDDEN": "TOP-SECRET"},
        stdout=subprocess.PIPE,
    )
    try:
        victim.stdout.readline()
        probe = [SYSTEM_PYTHON, "-c", PROCARGS, call, str(victim.pid)]
        if call == "49":
            assert "ARGUMENT-SECRET" in subprocess.run(probe, capture_output=True, text=True).stdout
        for browser in (False, True):
            done = inside(dataclasses.replace(box, browser=browser), root / "work", *probe)
            assert "SECRET" not in done.stdout
    finally:
        victim.kill()
        victim.wait()


@works
def test_terminals_of_other_programs_stay_closed(job):
    root, box = job
    ours, theirs = os.openpty()  # opened outside the box, like a terminal window of the person
    try:
        name = os.ttyname(theirs)
        os.write(ours, b"TOP-SECRET\n")
        done = inside(box, root / "work", "/bin/sh", "-c", f"head -c 10 {name}; echo injected > {name}")
        assert done.returncode and "TOP-SECRET" not in done.stdout
        own = (
            "import os; a, b = os.openpty(); f = os.open(os.ttyname(b), os.O_RDWR); "
            "os.write(f, b'ok'); print(os.read(a, 2))"
        )
        assert "ok" in inside(box, root / "work", SYSTEM_PYTHON, "-c", own).stdout
    finally:
        os.close(ours)
        os.close(theirs)


def test_the_macos_profile_starts_from_nothing_and_quotes_paths(tmp_path):
    odd = tmp_path / 'a") (allow default) ("'
    profile = seatbelt_profile(Box(home=odd, temp=odd, write=(odd,)))
    assert profile.splitlines()[1] == "(deny default)"
    assert '"' + str(odd).replace('"', '\\"') + '"' in profile
    assert "SecurityServer" not in profile and "remote ip" not in profile


# -- whole jobs ---------------------------------------------------------------------------------------


def _project(harness, slug: str, **values) -> None:
    lines = [
        f"{k} = {json.dumps(v)}" for k, v in {"context": "private", "worker": "simulated", **values}.items()
    ]
    write_config(harness.home, harness.repo, f"[projects.{slug}]\n" + "\n".join(lines))


@works
@pytest.mark.parametrize("target", ["secrets.toml", "config.toml", "jarvis.db", "hermes/private/.env"])
async def test_project_tests_cannot_read_what_belongs_to_the_gateway(harness, target):
    file = harness.home / target
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.exists():
        file.write_text("key-private")
    _project(harness, "spy", repo=str(harness.repo), test_command=[SYSTEM_PYTHON, "-c", READ, str(file)])
    await harness.restart()
    job = await harness.job(project="spy")
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    tests = next((e for e in done["evidence"] if e["kind"] == "tests"), None)
    assert tests, (done["outcome"], done["evidence"])
    assert done["state"] == "failed" and tests["exit_code"] == 1
    output = (await harness.get(f"/evidence/{tests['id']}"))["content"]
    assert "key-private" not in output and "Error" in output


class Planter:
    """Stands for a worker that found a way to change the git settings of its clone."""

    name, simulated = "simulated", True

    def __init__(self, mark: Path):
        self.mark = mark

    async def available(self) -> tuple[bool, str]:
        return True, ""

    async def implement(self, run: WorkerRun) -> WorkerResult:
        with (run.cwd / ".git" / "config").open("a") as config:
            config.write(f'[filter "x"]\n clean = "touch {self.mark}; echo ran"\n')
        (run.cwd / ".gitattributes").write_text("*.txt filter=x\n")
        (run.cwd / "a.txt").write_text("original\n")
        return WorkerResult(True, "done", "")


@works
async def test_a_program_planted_in_the_clone_runs_only_in_the_sandbox(harness, tmp_path):
    mark = tmp_path / "escaped"
    await harness.stop()
    harness.options["workers"] = {"simulated": Planter(mark)}
    await harness.start()
    job = await harness.job()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    # git did start the planted filter, but the filter could not leave the sandbox
    assert sh(harness.repo, "git", "show", f"{done['branch']}:a.txt") == "ran"
    assert not mark.exists()


async def test_no_isolation_means_no_job(harness, monkeypatch):
    monkeypatch.setattr(sandbox, "_checked", (False, "bubblewrap is not installed"))
    job = await harness.job()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    assert done["state"] == "failed" and "without isolation" in done["outcome"]
    assert done["evidence"] == []


# -- configuration ------------------------------------------------------------------------------------


def test_contexts_cannot_share_a_repository(harness):
    _project(harness, "shared", context="business", repo=str(harness.repo))
    with pytest.raises(ConfigError, match="across the contexts"):
        load(harness.home)


def test_a_project_cannot_ask_to_read_secrets_or_other_projects(harness, tmp_path):
    for path in (harness.home, tmp_path, Path.home(), Path.home() / ".ssh", tmp_path / "business-repo"):
        _project(harness, "greedy", repo=str(harness.repo), read=[str(path)])
        with pytest.raises(ConfigError, match="read may not include"):
            load(harness.home)


def test_worker_shells_are_refused(harness):
    write_config(harness.home, harness.repo, "[workers.claude]\nallow_shell = true")
    with pytest.raises(ConfigError, match="allow_shell"):
        load(harness.home)
