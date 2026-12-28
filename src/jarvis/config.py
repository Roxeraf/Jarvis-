"""Local configuration, read from ``$JARVIS_HOME/config.toml``.

Everything that grants access (clients, contexts, approved repositories, commands) lives here and
can only be changed on the machine itself. No HTTP route writes this file.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import NETWORKS

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ConfigError(Exception):
    pass


def jarvis_home() -> Path:
    return Path(os.environ.get("JARVIS_HOME") or Path.home() / ".jarvis").expanduser().resolve()


def hash_token(token: str) -> str:
    """Tokens are 256-bit random values, so a plain digest is enough to store them safely."""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Context:
    """A separated environment such as ``private`` or ``business``: its own Hermes home and keys."""

    name: str
    label: str
    hermes_url: str
    hermes_home: Path
    hermes_key: str = field(repr=False)
    hermes_token_sha256: str = field(repr=False)
    locked: bool = False


@dataclass(frozen=True)
class Client:
    name: str
    token_sha256: str = field(repr=False)
    contexts: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Project:
    slug: str
    name: str
    context: str
    repo: Path
    base: str
    description: str = ""
    test_command: tuple[str, ...] = ()
    setup_command: tuple[str, ...] = ()
    worker: str = "claude-code"
    reviewer: str = ""
    approval: str = "ask"  # "ask": jobs proposed by the assistant wait for a person. "auto": they run.
    node: str = "local"
    timeout_seconds: int = 1800
    read: tuple[Path, ...] = ()  # more folders that its jobs may read, such as a toolchain
    setup_network: str = "full"
    test_network: str = "none"
    workers: tuple[str, ...] = ()  # every worker that may be chosen for its jobs, the default one included
    reviewers: tuple[str, ...] = ()


CAPABILITIES = ("see", "control", "browser", "files", "terminal")
CONTROLLER = {
    "see": "computer",
    "control": "computer",
    "browser": "browser",
    "files": "terminal",
    "terminal": "terminal",
}


@dataclass(frozen=True)
class Target:
    """A machine that JARVIS may control through NOCA. Only this file can name one."""

    slug: str
    name: str
    context: str
    host: str
    ports: dict[str, int]  # controller -> port
    ca: Path
    token: str = field(repr=False)
    capabilities: frozenset[str] = frozenset()
    ask_each: frozenset[str] = frozenset({"terminal"})  # every single use waits for the person
    folder: str = "/home/agent/work"  # the only folder for the file tools
    max_operations: int = 60
    max_minutes: int = 15


@dataclass(frozen=True)
class WorkerConfig:
    command: str
    pass_env: tuple[str, ...] = ()
    max_budget_usd: float | None = None
    model: str = ""
    contexts: tuple[str, ...] = ()  # where its login may be used
    max_jobs_per_day: int = 0  # 0: no limit


@dataclass(frozen=True)
class VoiceConfig:
    provider: str = "off"  # off | mock | fish
    spending_authorized: bool = False
    language: str = "de"
    voice_id: str = ""
    url: str = "wss://api.fish.audio/v1/duplex/converse"


@dataclass(frozen=True)
class Config:
    home: Path
    host: str
    port: int
    allow_remote: bool
    allowed_hosts: tuple[str, ...]
    hermes_command: str
    contexts: dict[str, Context]
    clients: tuple[Client, ...]
    projects: dict[str, Project]
    claude: WorkerConfig
    codex: WorkerConfig
    hermes_worker: WorkerConfig
    voice: VoiceConfig
    targets: dict[str, Target] = field(default_factory=dict)
    enable_simulated: bool = False
    max_parallel_jobs: int = 2
    max_attempts: int = 2
    max_fix_rounds: int = 1
    kanban_sync: bool = True

    def worker_config(self, name: str) -> WorkerConfig | None:
        return {
            "claude-code": self.claude,
            "codex": self.codex,
            "hermes": self.hermes_worker,
            "hermes-task": self.hermes_worker,
        }.get(name)

    def routes(self, project: Project) -> tuple[str, ...]:
        """The workers that may do jobs of a project. This rule does not depend on what a model asks for."""
        named = project.workers or tuple(dict.fromkeys((project.worker, "claude-code", "hermes")))
        if project.worker == "simulated" and not project.workers:
            named = ("simulated",)
        rules = {name: self.worker_config(name) for name in named}
        return tuple(n for n, rule in rules.items() if rule is None or project.context in rule.contexts)

    @property
    def db_path(self) -> Path:
        return self.home / "jarvis.db"

    @property
    def workspaces(self) -> Path:
        return self.home / "workspaces"

    @property
    def files(self) -> Path:
        """What Hermes writes itself: one folder per context, with one folder per conversation in it."""
        return self.home / "files"

    def client_for_token(self, token: str) -> Client | None:
        digest = hash_token(token)
        found = None
        for client in self.clients:
            if hmac.compare_digest(client.token_sha256, digest):
                found = client
        return found

    def context_for_hermes_token(self, token: str) -> Context | None:
        digest = hash_token(token)
        found = None
        for context in self.contexts.values():
            if hmac.compare_digest(context.hermes_token_sha256, digest):
                found = context
        return found


def _argv(value: object, where: str) -> tuple[str, ...]:
    if value in (None, ""):
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError(f'{where} must be a list of arguments, such as ["npm", "test"]')
    return tuple(value)


def _slug(value: str, where: str) -> str:
    if not SLUG.match(value):
        raise ConfigError(f"{where} {value!r} must use lowercase letters, digits and dashes")
    return value


def _worker(raw: dict, command: str, contexts: tuple[str, ...]) -> WorkerConfig:
    if raw.get("allow_shell"):
        raise ConfigError(
            f"workers.{command}.allow_shell is no longer supported: commands would run beside the login of "
            f"{command}. JARVIS runs the tests itself. Remove the setting."
        )
    return WorkerConfig(
        command=raw.get("command", command),
        pass_env=tuple(raw.get("pass_env", ())),
        max_budget_usd=raw.get("max_budget_usd"),
        model=raw.get("model", ""),
        contexts=tuple(raw.get("contexts", contexts)),
        max_jobs_per_day=int(raw.get("max_jobs_per_day", 0)),
    )


def _targets(raw: dict, contexts: dict[str, Context], secrets: dict[str, str]) -> dict[str, Target]:
    targets: dict[str, Target] = {}
    used: dict[tuple[str, int], str] = {}
    for slug, item in raw.items():
        _slug(slug, "Target")
        where = f"Target {slug}"
        if item.get("context") not in contexts:
            raise ConfigError(f"{where} names an unknown context: {item.get('context')!r}")
        if item.get("disposable") is not True:
            raise ConfigError(
                f"{where}: this version controls only throwaway test machines. Set disposable = true if this is one."
            )
        host = item.get("host", "127.0.0.1")
        try:
            address = ipaddress.ip_address(host)
        except ValueError as exc:
            raise ConfigError(f"{where}: host must be an IP address") from exc
        if not (address.is_loopback or address.is_private) or address.is_unspecified:
            raise ConfigError(f"{where}: {host} is not a private address. Controllers must not be public.")
        capabilities = frozenset(item.get("capabilities", ()))
        ask_each = frozenset(item.get("ask_each", ("terminal",)))
        if unknown := (capabilities | ask_each) - set(CAPABILITIES):
            raise ConfigError(f"{where} names unknown capabilities: {', '.join(sorted(unknown))}")
        if not capabilities:
            raise ConfigError(f"{where} needs capabilities, some of: {', '.join(CAPABILITIES)}")
        ports = {"computer": 8000, "browser": 8001, "terminal": 8002, **item.get("ports", {})}
        ports = {name: ports[name] for name in sorted({CONTROLLER[c] for c in capabilities} | {"terminal"})}
        for port in ports.values():
            if other := used.get((host, port)):
                raise ConfigError(f"{where} and {other} are the same machine. Name it once.")
            used[(host, port)] = slug
        folder = item.get("folder", Target.folder)
        if not folder.startswith("/") or ".." in folder.split("/") or folder.rstrip("/") == "":
            raise ConfigError(f"{where}: folder must be an absolute path below /")
        token = secrets.get(f"target_token_{slug}", "")
        if not token:
            raise ConfigError(f"secrets.toml has no target_token_{slug}")
        targets[slug] = Target(
            slug=slug,
            name=item.get("name", slug),
            context=item["context"],
            host=host,
            ports=ports,
            ca=Path(item["ca"]).expanduser() if item.get("ca") else Path(),
            token=token,
            capabilities=capabilities,
            ask_each=ask_each,
            folder=folder.rstrip("/"),
            max_operations=int(item.get("max_operations", 60)),
            max_minutes=int(item.get("max_minutes", 15)),
        )
    return targets


def _check_separation(home: Path, contexts: dict[str, Context], projects: dict[str, Project]) -> None:
    """No project may see secrets, another project or a repository of another context."""

    def overlap(a: Path, b: Path) -> bool:
        a, b = a.resolve(), b.resolve()
        return a.is_relative_to(b) or b.is_relative_to(a)

    person = Path.home()
    secret = [home, *(c.hermes_home for c in contexts.values())]
    secret += [
        person / name for name in (".hermes", ".ssh", ".aws", ".gnupg", ".config", ".claude", ".codex")
    ]
    for project in projects.values():
        for other in projects.values():
            if other.context != project.context and overlap(project.repo, other.repo):
                raise ConfigError(
                    f"Projects {project.slug} and {other.slug} share files across the contexts "
                    f"{project.context} and {other.context}. Use separate clones."
                )
        others = [p.repo for p in projects.values() if p.repo.resolve() != project.repo.resolve()]
        for path in project.read:
            if not path.is_absolute():
                raise ConfigError(f"Project {project.slug}: read must list absolute paths")
            for taboo in (*secret, *others):
                if overlap(path, taboo):
                    raise ConfigError(
                        f"Project {project.slug}: read may not include {path}, because of {taboo}"
                    )


def read_secrets(home: Path) -> dict[str, str]:
    path = home / "secrets.toml"
    if not path.exists():
        return {}
    return {k: v for k, v in tomllib.loads(path.read_text("utf-8")).items() if isinstance(v, str)}


def load(home: Path | None = None) -> Config:
    home = home or jarvis_home()
    path = home / "config.toml"
    if not path.exists():
        raise ConfigError(f"No configuration at {path}. Run `jarvis init` first.")
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    secrets = read_secrets(home)

    contexts: dict[str, Context] = {}
    for name, item in raw.get("contexts", {}).items():
        _slug(name, "Context")
        key = secrets.get(f"hermes_key_{name}", "")
        if not key:
            raise ConfigError(f"secrets.toml has no hermes_key_{name}")
        contexts[name] = Context(
            name=name,
            label=item.get("label", name.title()),
            hermes_url=item["hermes_url"].rstrip("/"),
            hermes_home=Path(item.get("hermes_home", home / "hermes" / name)).expanduser(),
            hermes_key=key,
            hermes_token_sha256=hash_token(secrets[f"hermes_tool_token_{name}"]),
            locked=bool(item.get("locked", name == "business")),
        )
    if not contexts:
        raise ConfigError("config.toml defines no contexts")
    homes = [c.hermes_home.resolve() for c in contexts.values()]
    if len(set(homes)) != len(homes) or len({c.hermes_url for c in contexts.values()}) != len(contexts):
        raise ConfigError("Every context needs its own hermes_home and hermes_url")

    clients = []
    for name, item in raw.get("clients", {}).items():
        allowed = frozenset(item.get("contexts", ()))
        if unknown := allowed - contexts.keys():
            raise ConfigError(f"Client {name} names unknown contexts: {', '.join(sorted(unknown))}")
        clients.append(Client(name=name, token_sha256=item["token_sha256"], contexts=allowed))

    projects: dict[str, Project] = {}
    for slug, item in raw.get("projects", {}).items():
        _slug(slug, "Project")
        if item.get("context") not in contexts:
            raise ConfigError(f"Project {slug} names an unknown context: {item.get('context')!r}")
        if item.get("approval", "ask") not in ("ask", "auto"):
            raise ConfigError(f'Project {slug}: approval must be "ask" or "auto"')
        if item.get("node", "local") != "local":
            raise ConfigError(f"Project {slug}: only the local execution node exists in this version")
        projects[slug] = Project(
            slug=slug,
            name=item.get("name", slug),
            context=item["context"],
            repo=Path(item["repo"]).expanduser(),
            base=item.get("base", "main"),
            description=item.get("description", ""),
            test_command=_argv(item.get("test_command"), f"projects.{slug}.test_command"),
            setup_command=_argv(item.get("setup_command"), f"projects.{slug}.setup_command"),
            worker=item.get("worker", "claude-code"),
            reviewer=item.get("reviewer", ""),
            approval=item.get("approval", "ask"),
            timeout_seconds=int(item.get("timeout_seconds", 1800)),
            read=tuple(Path(p).expanduser() for p in _argv(item.get("read"), f"projects.{slug}.read")),
            setup_network=item.get("setup_network", "full"),
            test_network=item.get("test_network", "none"),
            workers=_argv(item.get("workers"), f"projects.{slug}.workers"),
            reviewers=_argv(item.get("reviewers"), f"projects.{slug}.reviewers"),
        )
        if not {projects[slug].setup_network, projects[slug].test_network} <= set(NETWORKS):
            raise ConfigError(f"Project {slug}: a network setting must be one of {', '.join(NETWORKS)}")
    _check_separation(home, contexts, projects)

    server = raw.get("server", {})
    host = server.get("host", "127.0.0.1")
    allow_remote = bool(server.get("allow_remote", False))
    if host not in LOOPBACK and not allow_remote:
        raise ConfigError(
            f"server.host is {host}. Set server.allow_remote = true to listen beyond this machine."
        )
    voice = raw.get("voice", {})
    provider = voice.get("provider", "off")
    if provider not in ("off", "mock", "fish"):
        raise ConfigError('voice.provider must be "off", "mock" or "fish"')
    jobs = raw.get("jobs", {})
    first = tuple(contexts)[:1]
    return Config(
        home=home,
        host=host,
        port=int(server.get("port", 8787)),
        allow_remote=allow_remote,
        allowed_hosts=tuple(server.get("allowed_hosts", ())),
        hermes_command=raw.get("hermes", {}).get("command", "hermes"),
        contexts=contexts,
        clients=tuple(clients),
        projects=projects,
        # One command-line login belongs to one context. Every other context has to be named on purpose.
        claude=_worker(raw.get("workers", {}).get("claude", {}), "claude", first),
        codex=_worker(raw.get("workers", {}).get("codex", {}), "codex", first),
        hermes_worker=_worker(raw.get("workers", {}).get("hermes", {}), "hermes", tuple(contexts)),
        voice=VoiceConfig(
            provider=provider,
            spending_authorized=bool(voice.get("spending_authorized", False)),
            language=voice.get("language", "de"),
            voice_id=voice.get("voice_id", ""),
            url=voice.get("url", VoiceConfig.url),
        ),
        targets=_targets(raw.get("targets", {}), contexts, secrets),
        enable_simulated=bool(raw.get("workers", {}).get("simulated", {}).get("enabled", False)),
        max_parallel_jobs=int(jobs.get("max_parallel", 2)),
        max_attempts=int(jobs.get("max_attempts", 2)),
        max_fix_rounds=int(jobs.get("max_fix_rounds", 1)),
        kanban_sync=bool(raw.get("hermes", {}).get("kanban_sync", True)),
    )
