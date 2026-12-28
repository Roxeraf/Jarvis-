"""The terminal backend of JARVIS: Hermes' own shell, file and code tools inside a sandbox.

Hermes runs its shell as usual, and this plugin only puts the sandbox in front of each process. A
conversation sees one folder of its own and has no network. Hermes' keys and logins, the gateway, projects
and other conversations are not visible to it. `sandbox.py` is a copy of the module that JARVIS uses for its jobs.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from hermes_sdk import Plugin
from hermes_sdk.hooks import ToolBlock, tool
from hermes_sdk.terminal import (
    EnvironmentConnectionError,
    HostLaunch,
    HostSandbox,
    TerminalEnvironment,
    TerminalEnvironmentProvider,
    sanitize_task_id_for_path,
)

from .sandbox import Box, SandboxError, check, prefix

plugin = Plugin()
HOME = Path(__file__).resolve().parents[2]  # <hermes home>/plugins/jarvis-box
CONVERSATION = re.compile(r":jarvis-(?:task-job_[0-9a-f]{16}-\d+-)?(conv_[0-9a-f]{16})$")
JOB = re.compile(r":jarvis-(job_[0-9a-f]{16})-\d+$")
JOB_TOOLS = {"terminal", "process_manage", "read_file", "write_file", "patch", "search_files", "todo_list"}
JOB_TOOLS |= {"skills_list", "skill_view"}
KEEP = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "SHELL"}


class ConversationBox(HostSandbox):
    def __init__(self, box: Box):
        self.box = box

    def prefix(self, launch: HostLaunch) -> tuple[str, ...]:
        # Hermes already removes the credentials that it knows. This also drops what only JARVIS knows.
        drop = [word for name in os.environ if name not in KEEP for word in ("-u", name)]
        # For Hermes "~" is the working folder. What programs cache goes elsewhere, so that it is not a result.
        state = self.box.home
        values = (
            f"HOME={self.box.write[0]}",
            f"TMPDIR={self.box.temp}",
            f"XDG_CACHE_HOME={state}/cache",
            f"XDG_CONFIG_HOME={state}/config",
            f"XDG_DATA_HOME={state}/data",
            f"XDG_STATE_HOME={state}/state",
            f"PYTHONPYCACHEPREFIX={state}/pycache",
            f"npm_config_cache={state}/npm",
        )
        return (*prefix(self.box, Path(launch.cwd)), "/usr/bin/env", *drop, *values)

    def accept_cwd(self, cwd: str) -> bool:
        return any(Path(cwd).resolve().is_relative_to(path) for path in self.box.write)


class JarvisBox(TerminalEnvironmentProvider):
    is_remote = False
    # Hermes then resolves relative paths inside and skips its questions about dangerous commands: a command
    # reaches one folder and no network.
    is_container = True
    default_cwd = "~"  # the folder of the conversation, which is also the home folder inside

    @property
    def name(self) -> str:
        return "jarvis_box"

    @property
    def display_name(self) -> str:
        return "JARVIS sandbox"

    def is_available(self) -> bool:
        return sys.platform in ("darwin", "linux")

    def create_environment(
        self, *, cwd: str, timeout: int, task_id: str = "default", **kwargs: object
    ) -> TerminalEnvironment:
        safe, reason = check()
        if not safe:
            raise EnvironmentConnectionError(f"The sandbox does not work here: {reason}")
        job = JOB.search(task_id)
        work, box = self._job(job[1]) if job else self._conversation(task_id)
        for folder in (*box.write, box.temp):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            return ConversationBox(box).open(cwd=str(work), timeout=timeout, scratch=str(box.temp))
        except SandboxError as exc:
            raise EnvironmentConnectionError(str(exc)) from exc

    @staticmethod
    def _conversation(task_id: str) -> tuple[Path, Box]:
        chat = CONVERSATION.search(task_id)  # the gateway names each Hermes session after its conversation
        name = chat[1] if chat else sanitize_task_id_for_path(task_id)
        files = Path(os.environ["JARVIS_FILES"]).resolve() / name
        state = HOME / "box" / name
        home = state / "home"
        return files, Box(home=home, temp=state / "tmp", write=(files, home), read=(HOME / "skills",))

    @staticmethod
    def _job(job_id: str) -> tuple[Path, Box]:
        """The gateway describes the box of a coding job in a file that no job can write."""
        try:
            given = json.loads(
                (Path(os.environ["JARVIS_WORKSPACES"]) / job_id / "box.json").read_text("utf-8")
            )
        except (OSError, ValueError, KeyError) as exc:
            raise EnvironmentConnectionError(f"JARVIS has no workspace for {job_id}") from exc
        work, home = Path(given["work"]), Path(given["home"])
        return work, Box(
            home=home,
            temp=Path(given["temp"]),
            write=(work, home),
            read=(HOME / "skills", *map(Path, given["read"])),
            locked=(work / ".git",),
        )


plugin.provider(JarvisBox())


@plugin.on(tool.before_call)
def limit_jobs(ctx, event) -> ToolBlock | None:
    """A coding job works in its clone. It reads foreign code, so nothing that it can call reaches further."""
    # Hermes may continue a long session under a new ID, but not under a new conversation ID.
    names = (event.session_id, event.conversation_id, event.task_id)
    if any(JOB.search(f":{name}") for name in names) and event.tool_name not in JOB_TOOLS:
        return ToolBlock(
            f"{event.tool_name} is not available in a coding job. Use the file and terminal tools."
        )
    return None
