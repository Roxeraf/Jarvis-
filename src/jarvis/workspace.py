"""Isolated git clones for workers and for verification.

A worker gets its own clone, not a linked worktree, so nothing it does can reach the `.git` directory
of the approved repository. JARVIS commits the result, checks it in a second clean clone and only then
adds a `jarvis/<job>` branch to the approved repository. The checked-out branch is never touched.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .process import clean_env, run


class WorkspaceError(Exception):
    pass


@dataclass(frozen=True)
class Change:
    commit: str
    stat: str
    diff: str
    files: tuple[str, ...]


async def git(cwd: Path, *args: str, check: bool = True) -> str:
    env = clean_env(GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    argv = [
        "git",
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
    code, out = await run(argv, cwd, env, limit_seconds=300)
    if check and code:
        raise WorkspaceError(f"git {args[0]} failed: {out.strip()[-500:]}")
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

    async def base_commit(self, base: str) -> str:
        if not self.repo.is_dir():
            raise WorkspaceError(f"The repository {self.repo} does not exist")
        return await git(self.repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}")

    async def prepare(self, commit: str) -> Path:
        _remove(self.root)
        self.root.mkdir(parents=True, mode=0o700)
        await git(
            self.root, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(self.repo), str(self.work)
        )
        await git(self.work, "checkout", "--quiet", "-B", self.branch, commit)
        await git(self.work, "remote", "remove", "origin")
        return self.work

    async def collect(self, base: str, title: str, job_id: str) -> Change | None:
        """Commit what the worker left behind. Returns None when nothing differs from the base."""
        await git(self.work, "add", "--all")
        if await git(self.work, "status", "--porcelain"):
            await git(self.work, "commit", "--quiet", "-m", f"{title}\n\nJARVIS-Job: {job_id}")
        commit = await git(self.work, "rev-parse", "HEAD")
        if await git(self.work, "merge-base", base, commit) != base:
            raise WorkspaceError("The worker rewrote history before the base commit")
        files = tuple(
            f for f in (await git(self.work, "diff", "--name-only", "-z", base, commit)).split("\0") if f
        )
        if not files:
            return None
        return Change(
            commit=commit,
            files=files,
            stat=await git(self.work, "diff", "--stat", base, commit),
            diff=await git(self.work, "diff", "--no-ext-diff", "--no-textconv", base, commit),
        )

    async def clean_checkout(self, commit: str) -> Path:
        """A fresh clone of exactly this commit, so files that were never committed cannot help the tests."""
        _remove(self.check)
        await git(
            self.root, "clone", "--quiet", "--no-hardlinks", "--no-checkout", str(self.work), str(self.check)
        )
        await git(self.check, "checkout", "--quiet", "--detach", commit)
        return self.check

    async def publish(self, commit: str) -> str:
        await git(
            self.repo,
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            str(self.work),
            f"+{commit}:refs/heads/{self.branch}",
        )
        return self.branch

    def remove(self) -> None:
        _remove(self.root)
