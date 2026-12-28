"""Isolated git clones for workers and for verification.

A worker gets its own clone, not a linked worktree, so nothing it does can reach the `.git` directory
of the approved repository. JARVIS commits the result, checks it in a second clean clone and only then
adds a `jarvis/<job>` branch to the approved repository. The checked-out branch is never touched.

Git can start programs that a repository names in its files, so once a worker had the clone, JARVIS only
uses git on it inside a sandbox. The commit leaves that sandbox as a bundle file.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .process import clean_env, run
from .sandbox import Box, confine


class WorkspaceError(Exception):
    pass


@dataclass(frozen=True)
class Change:
    commit: str
    stat: str
    diff: str
    files: tuple[str, ...]


def _git_program() -> str:
    """A git in a system folder, because one in a home folder does not exist inside a sandbox.

    On macOS `/usr/bin/git` only looks up the real program, which fails noisily inside a sandbox."""
    path = (
        shutil.which("git", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        or shutil.which("git")
        or "git"
    )
    if sys.platform == "darwin" and path == "/usr/bin/git":
        found = subprocess.run(["/usr/bin/xcrun", "-f", "git"], capture_output=True, text=True)
        path = found.stdout.strip() or path
    return path


async def git(cwd: Path, *args: str, box: Box | None = None) -> str:
    env = clean_env(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    argv = [
        _git_program(),
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "user.name=JARVIS",
        "-c",
        "user.email=jarvis@localhost",
        *args,
    ]
    if box:
        argv, env = confine(argv, box, cwd, env)
    code, out = await run(argv, cwd, env, limit_seconds=300)
    if code:
        name = args[2] if args[0] == "-c" else args[0]
        raise WorkspaceError(f"git {name} failed: {out.strip()[-500:]}")
    return out.strip()


def _remove(path: Path) -> None:
    def retry(function, target, _exc):
        os.chmod(target, stat.S_IWRITE)  # git marks its objects read-only, which blocks deletion on Windows
        function(target)

    if path.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=retry)
        else:
            shutil.rmtree(path, onerror=retry)


class Workspace:
    def __init__(self, root: Path, job_id: str, repo: Path):
        self.root = root / job_id
        self.repo = repo
        self.branch = f"jarvis/{job_id}"
        self.work = self.root / "work"
        self.check = self.root / "check"
        self.home = self.root / "home"
        self.temp = self.root / "tmp"
        self.ignored = self.root / "ignored"  # outside of the clone, where no worker can change it

    def box(self, folder: Path, **options) -> Box:
        """What the processes of this job may touch: one clone, an empty home and a temporary folder."""
        return Box(home=self.home, temp=self.temp, write=(folder, self.home), **options)

    async def _git(self, cwd: Path, *args: str) -> str:
        return await git(
            cwd,
            "-c",
            f"core.excludesFile={self.ignored}",
            *args,
            box=Box(home=self.home, temp=self.temp, write=(self.root,)),
        )

    async def base_commit(self, base: str) -> str:
        if not self.repo.is_dir():
            raise WorkspaceError(f"The repository {self.repo} does not exist")
        return await git(self.repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")

    async def prepare(self, commit: str) -> Path:
        _remove(self.root)
        self.root.mkdir(parents=True, mode=0o700)
        self.home.mkdir()
        self.temp.mkdir()
        await git(
            self.root, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(self.repo), str(self.work)
        )
        await git(self.work, "checkout", "--quiet", "-B", self.branch, commit)
        await git(self.work, "remote", "remove", "origin")
        return self.work

    async def ignore_untracked(self) -> None:
        """Keep what the project setup created, such as dependencies, out of the later commit."""
        found = await self._git(self.work, "ls-files", "--others", "--exclude-standard", "--directory", "-z")
        names = ["/" + re.sub(r"([\\*?\[ ])", r"\\\1", name) for name in found.split("\0") if name]
        self.ignored.write_text("".join(f"{name}\n" for name in names), "utf-8")

    async def collect(self, base: str, title: str, job_id: str) -> Change | None:
        """Commit what the worker left behind. Returns None when nothing differs from the base."""
        await self._git(self.work, "add", "--all")
        if await self._git(self.work, "status", "--porcelain"):
            await self._git(self.work, "commit", "--quiet", "-m", f"{title}\n\nJARVIS-Job: {job_id}")
        commit = await self._git(self.work, "rev-parse", "HEAD")
        if await self._git(self.work, "merge-base", base, commit) != base:
            raise WorkspaceError("The worker rewrote history before the base commit")
        files = tuple(
            f
            for f in (await self._git(self.work, "diff", "--name-only", "-z", base, commit)).split("\0")
            if f
        )
        if not files:
            return None
        return Change(
            commit=commit,
            files=files,
            stat=await self._git(self.work, "diff", "--stat", base, commit),
            diff=await self._git(self.work, "diff", "--no-ext-diff", "--no-textconv", base, commit),
        )

    async def clean_checkout(self, commit: str) -> Path:
        """A fresh clone of exactly this commit, so files that were never committed cannot help the tests."""
        _remove(self.check)
        await self._git(
            self.root, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(self.work), str(self.check)
        )
        await self._git(self.check, "checkout", "--quiet", "--detach", commit)
        return self.check

    async def publish(self, commit: str) -> str:
        bundle, ref = self.root / "result.bundle", f"refs/heads/{self.branch}"
        await self._git(self.work, "bundle", "create", "--quiet", str(bundle), ref)
        (found,) = (
            line.split()[0]
            for line in (await git(self.root, "bundle", "list-heads", str(bundle))).splitlines()
        )
        if found != commit:
            raise WorkspaceError("The job branch does not point at the recorded commit")
        await git(
            self.repo,
            "-c",
            "fetch.fsckObjects=true",
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            str(bundle),
            f"+{ref}:{ref}",
        )
        return self.branch

    def remove(self) -> None:
        _remove(self.root)
