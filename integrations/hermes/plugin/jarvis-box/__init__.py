"""The terminal backend of JARVIS: Hermes' own shell, file and code tools inside a sandbox.

Hermes runs its shell as usual, and this plugin only puts the sandbox in front of each process. A
conversation sees one folder of its own and has no network. Hermes' keys and logins, the gateway, projects
and other conversations are not visible to it. `sandbox.py` is a copy of the module that JARVIS uses for its jobs.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from hermes_sdk import Plugin, ToolError
from hermes_sdk.hooks import RequestApproval, ToolBlock, approval, tool
from hermes_sdk.middleware import Forward, MiddlewareContext, Next, Return, ToolExecution, tool_execution
from hermes_sdk.providers import interrupted
from hermes_sdk.terminal import (
    EnvironmentConnectionError,
    HostLaunch,
    HostSandbox,
    TerminalEnvironment,
    TerminalEnvironmentProvider,
    sanitize_task_id_for_path,
)

from . import screen
from .browser import asks_to_send, browse
from .sandbox import Box, SandboxError, check, prefix

plugin = Plugin()
HOME = Path(__file__).resolve().parents[2]  # <hermes home>/plugins/jarvis-box
TASK = re.compile(r":jarvis-task-")
CONVERSATION = re.compile(r":jarvis-(?:task-job_[0-9a-f]{16}-\d+-)?(conv_[0-9a-f]{16})$")
JOB = re.compile(r":jarvis-(job_[0-9a-f]{16})-\d+$")
JOB_TOOLS = {"terminal", "process_manage", "read_file", "write_file", "patch", "search_files", "todo_list"}
JOB_TOOLS |= {"skills_list", "skill_view"}
LONGEST_STEP = 6000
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


def _names(event) -> tuple[str, ...]:
    # Hermes may continue a long session under a new ID, but not under a new conversation ID.
    names = (
        getattr(event, name, None) for name in ("session_id", "conversation_id", "task_id", "session_key")
    )
    return tuple(f":{name}" for name in names if name)


def _chat(event) -> str | None:
    return next((found[1] for name in _names(event) if (found := CONVERSATION.search(name))), None)


@plugin.on(tool.before_call)
def limit_jobs(ctx, event) -> ToolBlock | None:
    """A coding job works in its clone. It reads foreign code, so nothing that it can call reaches further."""
    if any(JOB.search(name) for name in _names(event)) and event.tool_name not in JOB_TOOLS:
        return ToolBlock(
            f"{event.tool_name} is not available in a coding job. Use the file and terminal tools."
        )
    return None


@plugin.on(tool.before_call)
def ask_for_the_screen(ctx, event) -> ToolBlock | RequestApproval | None:
    """Programs of the person cannot be put into a box, so the person decides: for one step, or for a short time."""
    if event.tool_name not in ("computer_use", "open_on_screen"):
        return None
    chat = _chat(event)
    if chat is None or any(TASK.search(name) for name in _names(event)):
        # A background task may start again after a crash, and nobody watches the screen for it.
        return ToolBlock(
            "Programs on this computer can only be used in a conversation, not in the background"
        )
    screen.remember(chat, event.args)
    if screen.allowed(HOME / "box" / chat):
        return None
    return RequestApproval(screen.question(event.tool_name, dict(event.args)), rule_key=f"screen:{chat}")


@plugin.tool(toolset="jarvis-screen", summary="Open a program or website in front of the person")
def open_on_screen(app: str = "", url: str = "") -> dict:
    """Open an installed program, or a website in a program, on the person's own screen.

    `computer_use` only works with windows that are already open, so start here when the program is not running.
    `app` is the English name, such as "Safari" or "Notes". Without `app` a website opens in the usual browser. The
    person is asked first. Afterwards look with `computer_use` before you say what is on the screen.
    """
    try:
        return {"opened": screen.open_now(app, url)}
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        return ToolError(str(exc), {"reason": "not_opened"})


@plugin.on(tool.before_call)
def ask_before_sending(ctx, event) -> ToolBlock | RequestApproval | None:
    """Reading websites is free. The proxy of the browser sends data only to the websites that the running code names,
    and the person agreed to each of them: for this step, or for a short time in this conversation."""
    if event.tool_name != "browser_exec" or not (chat := _chat(event)):
        return None
    code = str(event.args.get("code") or "")
    allowed = screen.permissions(HOME / "box" / chat)["send"]
    if not (hosts := asks_to_send(code, allowed)):
        return None
    if any(TASK.search(name) for name in _names(event)):
        return ToolBlock(
            "Data can only be sent to a website in a conversation, where the person can be asked"
        )
    if len(code) > LONGEST_STEP:
        return ToolBlock(
            f"The person has to see the whole step. Keep code that sends data below {LONGEST_STEP} characters"
        )
    return RequestApproval(f"Send data to {', '.join(hosts)}?\nThe step:\n{code}", rule_key=f"send:{chat}")


@plugin.on(approval.requested)
def name_the_step(ctx, event) -> None:
    step = str(event.command or "")
    if step.startswith("computer_use: ") and (chat := _chat(event)):
        screen.write_down(
            HOME / "box" / chat, str(event.session_id or ""), step.removeprefix("computer_use: ")
        )


@plugin.middleware(tool_execution)
def run_tools(ctx: MiddlewareContext, event: ToolExecution, next_call: Next) -> Forward | Return:
    if event.tool_name == "browser_exec":
        # Hermes' browser tool never runs outside of the sandbox. There is no way back to the original.
        if not (chat := _chat(event)):
            return Return('{"error": "The browser is only available in a conversation"}')
        folder = Path(os.environ["JARVIS_FILES"]).resolve() / chat
        # The call only gets here after the person agreed to every website that its code names.
        return Return(browse(chat, folder, dict(event.args), interrupted))
    return next_call()
