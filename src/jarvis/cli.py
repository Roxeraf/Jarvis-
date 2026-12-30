"""Command line: set up this machine, approve projects and clients, and start JARVIS."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import httpx

from . import HERMES_COMMIT, HERMES_VERSION, __version__, sandbox, service
from .config import SLUG, Config, ConfigError, hash_token, jarvis_home, load
from .followups import SCRIPT
from .hermes import HermesError
from .memory import Memory, MemoryRefused, read_profile
from .sandbox import check

PORTS = 8652
LOGIN_COMMANDS = ("model", "auth", "login", "setup", "portal", "connections")
HERMES_SETTINGS = {
    "terminal.backend": "jarvis_box",
    "platform_toolsets.api_server": '["jarvis", "web", "file", "terminal", "browser-use", "memory", "session_search", "skills", "todo"]',
    # Installed by default, and not limited by the list above: tools for a paired phone.
    "agent.disabled_toolsets": '["mobile_device"]',
    # The person decides, never a second model.
    "approvals.mode": "manual",
    "tools.tool_search.enabled": "off",
    "fallback_providers": "[]",  # another account could cost money, so Hermes never changes to one by itself
    # Hermes would let a model guess about the person every ten messages, with a copy of the whole conversation.
    # JARVIS remembers what the person says, while they say it (see memory.py in the plugin).
    "memory.nudge_interval": "0",
    "skills.creation_nudge_interval": "0",
    "auxiliary.title_generation.model_upgrade_enabled": "false",  # saves a request for each conversation
}
# The fact store: a memory provider from the catalog of Hermes, on this machine only and without network use.
# The commit is the one that was read and tested. A newer one needs both again.
MEMORY_COMMIT = "377f9e6b231b430c784c23694072a7f22b60b0af"
MEMORY_SETTINGS = {
    "plugins.hermes-memory-store.compact_tools": "true",
    "plugins.hermes-memory-store.recall_indicator": "false",
    "plugins.hermes-memory-store.prefetch_max_tokens": "300",
    "memory.provider": "holographic",
}


def _quote(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_quote(v) for v in value) + "]"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)  # a JSON string is also a valid TOML string


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    temporary.replace(path)


def _append_table(path: Path, header: str, values: dict[str, object]) -> None:
    lines = [f"\n[{header}]", *(f"{k} = {_quote(v)}" for k, v in values.items() if v not in (None, "", ()))]
    text = path.read_text("utf-8").rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    tomllib.loads(text)  # never leave a broken file behind
    _write_private(path, text)


def _assets() -> Path:
    packaged = Path(__file__).parent / "hermes_assets"
    return packaged if packaged.exists() else Path(__file__).resolve().parents[2] / "integrations" / "hermes"


def _set_env(path: Path, values: dict[str, str]) -> None:
    """Set our own names in a Hermes .env file and leave every other line as it is."""
    lines = path.read_text("utf-8").splitlines() if path.exists() else []
    lines = [line for line in lines if line.split("=", 1)[0].strip() not in values]
    _write_private(path, "\n".join([*lines, *(f"{k}={v}" for k, v in values.items())]) + "\n")


def cmd_init(args: argparse.Namespace) -> None:
    home = jarvis_home()
    path = home / "config.toml"
    if path.exists():
        raise ConfigError(
            f"{path} already exists. Edit it, or use `jarvis project add` and `jarvis client add`."
        )
    contexts = args.context or ["private", "business"]
    for name in contexts:
        if not SLUG.match(name):
            raise ConfigError(f"Context {name!r} must use lowercase letters, digits and dashes")
    home.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    keys = {
        f"{kind}_{name}": secrets.token_urlsafe(32)
        for name in contexts
        for kind in ("hermes_key", "hermes_tool_token")
    }
    token = secrets.token_urlsafe(32)
    command = shutil.which(args.hermes) or args.hermes
    lines = [
        "# JARVIS on this machine. Restart `jarvis up` after a change.",
        "",
        "[server]",
        'host = "127.0.0.1"',
        f"port = {args.port}",
        "",
        "[hermes]",
        f"command = {_quote(command)}",
        "",
        "[jobs]",
        "max_parallel = 2",
        "max_attempts = 2",
        "max_fix_rounds = 1",
        "",
        "[workers.claude]",
        'command = "claude"',
        "",
        "[workers.codex]",
        'command = "codex"',
        "",
        "[workers.simulated]",
        "enabled = false",
        "",
        "[voice]",
        'provider = "mock" # off, mock or fish',
        'language = "de"',
        "spending_authorized = false # Fish calls cost money",
        "",
    ]
    for index, name in enumerate(contexts):
        lines += [
            f"[contexts.{name}]",
            f"label = {_quote({'private': 'Private', 'business': 'Business'}.get(name, name))}",
            f'hermes_url = "http://127.0.0.1:{PORTS + index}"',
            f"hermes_home = {_quote(home / 'hermes' / name)}",
            *(["locked = true # no model and no login, see docs/SETUP.md"] if name == "business" else []),
            "",
        ]
    lines += ["[clients.web]", f'token_sha256 = "{hash_token(token)}"', f"contexts = {_quote(contexts)}", ""]
    _write_private(
        home / "secrets.toml",
        "# Keep this file private.\n" + "".join(f"{k} = {_quote(v)}\n" for k, v in keys.items()),
    )
    _write_private(path, "\n".join(lines))
    print(f"Created {path}\n\nYour sign-in token for the web client, shown only once:\n\n  {token}\n")
    print("Next: `jarvis hermes setup`")


def _hermes(config: Config, context: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "HERMES_HOME": str(config.contexts[context].hermes_home)}
    return subprocess.run([config.hermes_command, *args], env=env, check=check, stdin=subprocess.DEVNULL)


def _hermes_version(config: Config) -> str | None:
    try:
        out = subprocess.run(
            [config.hermes_command, "--version"],
            capture_output=True,
            text=True,
            timeout=300,
            env={**os.environ, "HERMES_HOME": str(next(iter(config.contexts.values())).hermes_home)},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"Hermes Agent v(\S+)", out.stdout)
    return found[1] if found else None


# On macOS the Chromium of Hermes needs the window server, and with it all programs of the person. This is the official
# build of the same browser without windows. Hermes has no package for it.
SHELL_VERSION = "158.0.8127.88"
SHELL_URL = "https://storage.googleapis.com/chrome-for-testing-public/{version}/mac-{cpu}/chrome-headless-shell-mac-{cpu}.zip"
SHELL_SHA256 = {
    "arm64": "69320f6869c4defbbdac8b8fa83aef65dc63975e83bbd06899b75dbea5c464b3",
    "x64": "dc1ac31965cb2ec7794aed8c66127aceea304ae15353cd56fc4b8bde44091548",
}


def _install_shell(hermes_home: Path) -> str | None:
    """Install the browser for macOS once. Returns what went wrong."""
    target = hermes_home / "browser" / f"chrome-headless-shell-{SHELL_VERSION}"
    if (target / "chrome-headless-shell").is_file():
        return None
    cpu = "arm64" if platform.machine() == "arm64" else "x64"
    print(f"  Installing Chromium {SHELL_VERSION} (about 105 MB)", flush=True)
    target.parent.mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        archive, digest = Path(folder) / "browser.zip", hashlib.sha256()
        try:
            with (
                httpx.stream("GET", SHELL_URL.format(version=SHELL_VERSION, cpu=cpu), timeout=60) as answer,
                archive.open("wb") as file,
            ):
                answer.raise_for_status()
                for part in answer.iter_bytes():
                    digest.update(part)
                    file.write(part)
        except (httpx.HTTPError, OSError) as exc:
            return f"the download failed: {exc}"
        if digest.hexdigest() != SHELL_SHA256[cpu]:
            return "the download is not the expected file and was deleted"
        done = subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive), folder], capture_output=True, text=True
        )
        unpacked = Path(folder) / f"chrome-headless-shell-mac-{cpu}"
        if done.returncode or not (unpacked / "chrome-headless-shell").is_file():
            return f"the download could not be unpacked: {done.stderr.strip()[-300:]}"
        shutil.rmtree(target, ignore_errors=True)
        unpacked.rename(target)
    return None


def _install_memory(config: Config, name: str) -> bool:
    note = config.contexts[name].hermes_home / "plugins" / "holographic" / ".hermes-catalog.json"
    try:
        if json.loads(note.read_text("utf-8"))["sha"] == MEMORY_COMMIT:
            return True
    except (OSError, ValueError, KeyError):
        pass
    command = ("plugins", "install", "holographic", "--ref", MEMORY_COMMIT)
    return not _hermes(config, name, *command, "--force", "--enable", "--yes-deps", check=False).returncode


def cmd_hermes_setup(args: argparse.Namespace) -> None:
    """Prepare one separate Hermes home per context through the documented Hermes commands."""
    config = load()
    for name, context in config.contexts.items():
        # A Hermes from the installer keeps its Python packages per home, and starts in a new one only after this.
        try:
            first = subprocess.run(
                [config.hermes_command, "--version"],
                capture_output=True,
                text=True,
                env={**os.environ, "HERMES_HOME": str(context.hermes_home)},
            )
        except OSError:
            break  # reported below
        if first.returncode and "hermes pm repair" in first.stderr:
            _hermes(config, name, "pm", "repair")
    version = _hermes_version(config)
    if version is None:
        raise ConfigError(
            f"Cannot run {config.hermes_command}. Install Hermes {HERMES_VERSION} first, see docs/SETUP.md."
        )
    if version != HERMES_VERSION:
        print(
            f"Warning: Hermes {version} is installed. JARVIS is tested with {HERMES_VERSION} ({HERMES_COMMIT[:10]})."
        )
    stored = tomllib.loads((config.home / "secrets.toml").read_text("utf-8"))
    for name, context in config.contexts.items():
        if args.context and name not in args.context:
            continue
        print(f"\nPreparing Hermes for {name} in {context.hermes_home}")
        context.hermes_home.mkdir(parents=True, exist_ok=True)
        context.hermes_home.chmod(0o700)
        _set_env(
            context.hermes_home / ".env",
            {
                "API_SERVER_ENABLED": "true",
                "API_SERVER_HOST": "127.0.0.1",
                "API_SERVER_PORT": context.hermes_url.rsplit(":", 1)[1],
                "API_SERVER_KEY": context.hermes_key,
                "JARVIS_GATEWAY_URL": f"http://127.0.0.1:{config.port}",
                "JARVIS_TOOL_TOKEN": stored[f"hermes_tool_token_{name}"],
                "JARVIS_FILES": str(config.files / name),
                "JARVIS_WORKSPACES": str(config.workspaces),
            },
        )
        soul = context.hermes_home / "SOUL.md"
        ours = (_assets() / "SOUL.md").read_text("utf-8")
        if not soul.exists() or args.force:
            soul.write_text(ours, "utf-8")
        elif soul.read_text("utf-8") != ours:
            print(f"  Kept your {soul}. Use --force to replace it with the JARVIS identity.")
        parts = {
            "jarvis": ("memory.py",),
            "jarvis-box": ("browser.py", "browser_inside.py", "screen.py", "web_proxy.py"),
        }
        for item, modules in parts.items():
            plugin = context.hermes_home / "plugins" / item
            plugin.mkdir(parents=True, exist_ok=True)
            for file in ("plugin.yaml", *modules, "__init__.py"):
                shutil.copyfile(_assets() / "plugin" / item / file, plugin / file)
            _hermes(config, name, "plugins", "enable", item)
        (context.hermes_home / "scripts").mkdir(exist_ok=True)
        shutil.copyfile(_assets() / "scripts" / SCRIPT, context.hermes_home / "scripts" / SCRIPT)
        shutil.copyfile(Path(sandbox.__file__), plugin / "sandbox.py")
        # The shell, file and code tools of Hermes run in the sandbox of the jarvis-box plugin. Without that
        # plugin the backend does not exist, and Hermes refuses the tools instead of using this machine.
        settings = dict(HERMES_SETTINGS)
        if context.computer_use:
            toolsets = json.loads(settings["platform_toolsets.api_server"])
            settings["platform_toolsets.api_server"] = json.dumps(
                [*toolsets, "computer_use", "jarvis-screen"]
            )
        # Otherwise Hermes refuses the screen of this machine, because its terminal runs in a sandbox.
        settings["bot_desktop.placement"] = "gateway" if context.computer_use else "auto"
        if _install_memory(config, name):
            settings |= MEMORY_SETTINGS
        else:
            print("  The fact store is missing, so JARVIS only has short notes. Run this again later.")
        # Bounded Mode belongs to the start of the driver. It can only take rights away, and questions stay.
        manifest = context.computer_use_manifest
        settings["computer_use.permission_mode"] = "bounded" if manifest else "standard"
        settings["computer_use.capability_manifest"] = str(manifest or "")
        for key, value in settings.items():
            _hermes(config, name, "config", "set", key, value)
        own = bool(os.environ.get("JARVIS_CHROMIUM"))
        if sys.platform == "darwin" and not own and (problem := _install_shell(context.hermes_home)):
            print(f"  The browser is missing, {problem}. Everything else works. Run this again later.")
        packages = [] if own or sys.platform == "darwin" else ["chromium"]
        packages += ["cua-driver"] if context.computer_use else []
        if packages and _hermes(config, name, "pm", "install", *packages, check=False).returncode:
            print(
                f"  Hermes could not install {' and '.join(packages)}. Everything else works. Run this again later."
            )
        _hermes(config, name, "kanban", "init")
    print("\nNow choose a model for each context, for example:")
    for name in config.contexts:
        print(f"  jarvis hermes {name} model")
    print("Then approve a project with `jarvis project add` and start everything with `jarvis up`.")


def cmd_hermes(args: argparse.Namespace) -> None:
    if args.target == "setup":
        parser = argparse.ArgumentParser(prog="jarvis hermes setup")
        parser.add_argument("--context", action="append")
        parser.add_argument("--force", action="store_true", help="replace an existing SOUL.md")
        cmd_hermes_setup(parser.parse_args(args.arguments))
        return
    config = load()
    if args.target not in config.contexts:
        raise ConfigError(f"Use `setup` or a context name: {', '.join(config.contexts)}")
    context = config.contexts[args.target]
    if context.locked and any(word in LOGIN_COMMANDS for word in args.arguments[:2]):
        raise ConfigError(
            f"The {context.name} context is locked: it gets no model and no login until its separation is proven. "
            f"To open it, set locked = false under [contexts.{context.name}] in config.toml."
        )
    env = {**os.environ, "HERMES_HOME": str(context.hermes_home)}
    raise SystemExit(subprocess.run([config.hermes_command, *args.arguments], env=env).returncode)


def cmd_project_add(args: argparse.Namespace) -> None:
    config = load()
    repo = Path(args.repo).expanduser().resolve()
    slug = args.slug or re.sub(r"[^a-z0-9]+", "-", repo.name.lower()).strip("-")
    if not SLUG.match(slug):
        raise ConfigError("Choose a --slug with lowercase letters, digits and dashes")
    if slug in config.projects:
        raise ConfigError(f"The project {slug} already exists")
    if args.context not in config.contexts:
        raise ConfigError(f"Unknown context. Choose one of: {', '.join(config.contexts)}")
    probe = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--end-of-options", f"{args.base}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if probe.returncode:
        raise ConfigError(f"{repo} is not a git repository with a branch {args.base!r}")

    def argv(text: str | None) -> list[str]:
        if not text:
            return []
        value = json.loads(text) if text.lstrip().startswith("[") else text.split()
        if not all(isinstance(v, str) for v in value):
            raise ConfigError("A command must be a list of strings")
        return value

    _append_table(
        config.home / "config.toml",
        f"projects.{slug}",
        {
            "name": args.name or repo.name,
            "context": args.context,
            "repo": str(repo),
            "base": args.base,
            "description": args.description,
            "test_command": argv(args.test),
            "setup_command": argv(args.setup),
            "worker": args.worker,
            "reviewer": args.reviewer,
            "approval": args.approval,
        },
    )
    load()
    print(f"Approved {slug} in the {args.context} context. Restart `jarvis up` to use it.")
    if not args.test:
        print("Without --test JARVIS cannot verify changes, so jobs will end as `needs_attention`.")


def cmd_client_add(args: argparse.Namespace) -> None:
    config = load()
    if not SLUG.match(args.name) or any(c.name == args.name for c in config.clients):
        raise ConfigError("Choose a new client name with lowercase letters, digits and dashes")
    contexts = args.context or list(config.contexts)
    if unknown := set(contexts) - config.contexts.keys():
        raise ConfigError(f"Unknown contexts: {', '.join(sorted(unknown))}")
    token = secrets.token_urlsafe(32)
    _append_table(
        config.home / "config.toml",
        f"clients.{args.name}",
        {"token_sha256": hash_token(token), "contexts": contexts},
    )
    print(f"Token for {args.name} ({', '.join(contexts)}), shown only once:\n\n  {token}\n")


def cmd_memory(args: argparse.Namespace) -> None:
    """See and change what Hermes stores about the person in one context."""
    config = load()
    context = args.context or next(iter(config.contexts))
    if context not in config.contexts:
        raise ConfigError(f"Unknown context. Choose one of: {', '.join(config.contexts)}")
    request = {"do": args.action}
    if args.action == "load":
        request |= read_profile(Path(args.file).expanduser())
    if args.action in ("edit", "delete"):
        request["id"] = args.id
    if args.action == "edit":
        request["text"] = args.text
    try:
        answer = asyncio.run(Memory(config).ask(context, **request))
    except (HermesError, MemoryRefused) as exc:
        raise ConfigError(str(exc)) from exc
    if args.action == "load":
        added = answer["added"]
        print(
            f"Added {added['profile']} entries that are always known and {added['facts']} facts to {context}."
        )
        return
    if args.action != "list":
        print("Done.")
        return
    titles = {
        "profile": "Always known",
        "note": "Notes of JARVIS",
        "fact": "Facts, recalled when they matter",
    }
    for kind, title in titles.items():
        rows = [entry for entry in answer["entries"] if entry["kind"] == kind]
        print(f"{title} ({len(rows)})")
        for row in rows:
            origin = f"  [{row['source']}, {row['recorded_at']}]" if row["source"] else ""
            print(f"  {row['id']}  {row['text']}{origin}")
    if answer["more"]:
        print("There are more facts than this list can show.")


async def _doctor(config: Config) -> bool:
    from .app import Jarvis

    jarvis = Jarvis(config)
    try:
        good, detail = check(again=True)
        print(f"JARVIS {__version__}, configuration {config.home / 'config.toml'}")
        print(f"  Isolation: {detail if good else 'not working, no job can run. ' + detail}")
        for name, context in config.contexts.items():
            status = await jarvis.hermes_status(name)
            good &= status["connected"]
            print(
                f"  Hermes {name}: "
                + (f"connected, version {status['version']}" if status["connected"] else status["error"])
                + (", locked: no model and no login" if context.locked else "")
                + (", may use your screen and programs after asking" if context.computer_use else "")
                + (", in Bounded Mode" if context.computer_use_manifest else "")
            )
        for worker in await jarvis.worker_status():
            print(
                f"  {worker['name']} ({worker['role']}): {'ready' if worker['available'] else 'not ready'}, {worker['detail']}"
            )
        voice = jarvis.voice_status()
        print(f"  Voice: {voice['provider']}" + (f", {voice['reason']}" if voice["reason"] else ""))
        for project in config.projects.values():
            present = (project.repo / ".git").exists()
            good &= present
            print(
                f"  Project {project.slug} ({project.context}): {'ok' if present else f'{project.repo} is missing'}"
            )
        return good
    finally:
        for client in jarvis.clients.values():
            await client.close()
        jarvis.store.close()


def cmd_doctor(_: argparse.Namespace) -> None:
    raise SystemExit(0 if asyncio.run(_doctor(load())) else 1)


def cmd_serve(_: argparse.Namespace) -> None:
    import uvicorn

    from .api import create_app
    from .app import Jarvis

    config = load()
    print(f"JARVIS is at http://{config.host}:{config.port}", flush=True)
    uvicorn.run(
        create_app(Jarvis(config)),
        host=config.host,
        port=config.port,
        log_level="warning",
        timeout_graceful_shutdown=5,
        server_header=False,
    )


def cmd_up(_: argparse.Namespace) -> None:
    """Run every Hermes gateway and JARVIS together until Ctrl+C. Logs go to $JARVIS_HOME/logs."""
    config = load()
    if service.running(config):  # before a second Hermes starts on the same files
        raise ConfigError(f"Something already runs at {config.host}:{config.port}, probably JARVIS itself.")
    logs = config.home / "logs"
    logs.mkdir(exist_ok=True)
    children: list[tuple[str, subprocess.Popen]] = []
    for name, context in config.contexts.items():
        with (logs / f"hermes-{name}.log").open("ab") as log:
            children.append(
                (
                    f"Hermes {name}",
                    subprocess.Popen(
                        [config.hermes_command, "gateway"],
                        env={**os.environ, "HERMES_HOME": str(context.hermes_home)},
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    ),
                )
            )
    children.append(("JARVIS", subprocess.Popen([sys.executable, "-m", "jarvis.cli", "serve"])))
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        while True:
            for name, child in children:
                try:
                    child.wait(0.5)
                except subprocess.TimeoutExpired:
                    continue
                raise ConfigError(f"{name} stopped with exit code {child.returncode}. See {logs}.")
    except KeyboardInterrupt:
        print("\nStopping")
    finally:
        for _, child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for _, child in children:
            try:
                child.wait(30)
            except subprocess.TimeoutExpired:
                child.kill()


def cmd_service(args: argparse.Namespace) -> None:
    config = load()
    if args.action == "install":
        service.install(config)
        print(
            f"JARVIS runs in the background at http://{config.host}:{config.port} and starts at every login."
        )
    elif args.action == "remove":
        service.remove(config)
        print("The service is stopped and removed. `jarvis up` starts JARVIS by hand.")
    else:
        print(f"Background service: {service.status(config)}")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="jarvis", description="JARVIS on top of Hermes Agent")
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(required=True, metavar="command")

    init = commands.add_parser("init", help="create the configuration and the first sign-in token")
    init.add_argument(
        "--context", action="append", help="a separated environment (default: private and business)"
    )
    init.add_argument("--hermes", default="hermes", help="path of the hermes command")
    init.add_argument("--port", type=int, default=8787)
    init.set_defaults(run=cmd_init)

    hermes = commands.add_parser("hermes", help="`setup`, or run any hermes command inside one context")
    hermes.add_argument("target", help="setup, or a context name")
    hermes.add_argument("arguments", nargs=argparse.REMAINDER)
    hermes.set_defaults(run=cmd_hermes)

    project = commands.add_parser("project", help="approve repositories").add_subparsers(
        required=True, metavar="action"
    )
    add = project.add_parser("add", help="approve one local repository")
    add.add_argument("repo")
    add.add_argument("--context", required=True)
    add.add_argument("--slug")
    add.add_argument("--name")
    add.add_argument("--description", default="")
    add.add_argument("--base", default="main", help="branch that jobs start from")
    add.add_argument("--test", help="test command, as words or as a JSON list")
    add.add_argument("--setup", help="command that prepares a clean clone, such as `npm ci`")
    add.add_argument("--worker", default="claude-code")
    add.add_argument("--reviewer", default="", help="codex, or empty for no independent review")
    add.add_argument(
        "--approval",
        choices=("ask", "auto"),
        default="ask",
        help="whether jobs that JARVIS proposes wait for you",
    )
    add.set_defaults(run=cmd_project_add)

    client = commands.add_parser("client", help="manage devices").add_subparsers(
        required=True, metavar="action"
    )
    add = client.add_parser("add", help="create a token for one more device")
    add.add_argument("name")
    add.add_argument("--context", action="append")
    add.set_defaults(run=cmd_client_add)

    memory = commands.add_parser(
        "memory", help="see, correct or delete what JARVIS remembers"
    ).add_subparsers(dest="action", required=True, metavar="action")
    for action, about in (
        ("list", "show every entry with its ID"),
        ("edit", "correct one entry"),
        ("delete", "delete one entry"),
        ("load", "take over a profile that you wrote"),
    ):
        item = memory.add_parser(action, help=about)
        item.add_argument("--context", help="default: the first one in config.toml")
        if action in ("edit", "delete"):
            item.add_argument("id")
        if action == "edit":
            item.add_argument("text")
        if action == "load":
            item.add_argument("file", help="a TOML file, see integrations/hermes/profile.example.toml")
        item.set_defaults(run=cmd_memory)

    commands.add_parser("doctor", help="check every connection").set_defaults(run=cmd_doctor)
    commands.add_parser("serve", help="start only the JARVIS gateway").set_defaults(run=cmd_serve)
    commands.add_parser("up", help="start Hermes for every context and JARVIS").set_defaults(run=cmd_up)
    background = commands.add_parser("service", help="keep JARVIS running in the background (macOS)")
    background.add_argument(
        "action",
        choices=("install", "remove", "status"),
        help="install also restarts it, after an update or a change in config.toml",
    )
    background.set_defaults(run=cmd_service)
    return root


def main() -> None:
    args = parser().parse_args()
    try:
        args.run(args)
    except (ConfigError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"jarvis: {exc}") from exc


if __name__ == "__main__":
    main()
