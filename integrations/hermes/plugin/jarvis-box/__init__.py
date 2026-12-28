"""The terminal backend of JARVIS: Hermes' own shell, file and code tools inside a sandbox.

Hermes runs its shell as usual, and this plugin only puts the sandbox in front of each process. A
conversation sees one folder of its own and has no network. Hermes' keys and logins, the gateway, projects
and other conversations are not visible to it. `sandbox.py` is a copy of the module that JARVIS uses for its jobs.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from hermes_sdk import Plugin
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
CONVERSATION = re.compile(r":jarvis-(conv_[0-9a-f]{16})$")
KEEP = {"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ", "USER", "LOGNAME", "SHELL"}


class ConversationBox(HostSandbox):
    def __init__(self, box: Box):
        self.box = box

    def prefix(self, launch: HostLaunch) -> tuple[str, ...]:
        # Hermes already removes the credentials that it knows. This also drops what only JARVIS knows.
        drop = [word for name in os.environ if name not in KEEP for word in ("-u", name)]
        values = (f"HOME={self.box.home}", f"TMPDIR={self.box.temp}")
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
        chat = CONVERSATION.search(task_id)  # the gateway names each Hermes session after its conversation
        name = chat[1] if chat else sanitize_task_id_for_path(task_id)
        files = Path(os.environ["JARVIS_FILES"]).resolve() / name
        state = HOME / "box" / name
        for folder in (files, state / "tmp"):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        box = Box(
            home=files,
            temp=state / "tmp",
            write=(files,),
            read=(HOME / "skills",),
        )
        try:
            return ConversationBox(box).open(cwd=str(files), timeout=timeout, scratch=str(state / "tmp"))
        except SandboxError as exc:
            raise EnvironmentConnectionError(str(exc)) from exc


plugin.provider(JarvisBox())
