"""Operating system isolation for everything that runs code or text that JARVIS does not control.

A box starts from nothing and lists what is visible: system programs, known toolchains and the folders of
one job. Gateway secrets, Hermes homes, other projects and the person's own files are absent on Linux
(bubblewrap) and refused by the kernel on macOS (Seatbelt). No model has to cooperate for that to hold.
Where neither mechanism works, JARVIS refuses to run the job. There is no unprotected fallback.

This file only uses the standard library, because the Hermes terminal plugin loads a copy of it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

NETWORKS = ("none", "loopback", "full")

LINUX_SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc", "/opt", "/nix")
LINUX_HIDDEN = ("/etc/shadow", "/etc/gshadow", "/etc/shadow-", "/etc/gshadow-")
MACOS_SYSTEM = (
    "/usr",
    "/bin",
    "/sbin",
    "/opt",
    "/System",
    "/Library/Apple",
    "/Library/Developer",
    "/Library/Frameworks",
    "/Library/Java",
    "/Applications/Xcode.app",
    "/private/etc",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/private/var/db/xcode_select_link",
    "/private/var/select",
    "/dev",
)
# Databases, and settings of services that may hold passwords.
MACOS_HIDDEN = ("/opt/homebrew/var", "/usr/local/var", "/opt/homebrew/etc", "/usr/local/etc")
MACOS_CERTIFICATES = tuple(
    f"{base}/etc/{name}"
    for base in ("/opt/homebrew", "/usr/local")
    for name in ("openssl@3", "ca-certificates")
)
# Programs that people install in their home folder. Folders that also hold credentials stay out.
TOOLCHAINS = (
    ".local/bin",
    ".local/share/uv/python",
    ".local/share/uv/tools",
    ".cargo/bin",
    ".rustup/toolchains",
    ".nvm/versions",
    ".pyenv/versions",
    ".pyenv/shims",
    ".volta/bin",
    ".volta/tools",
    ".bun/bin",
    ".deno/bin",
    "go/bin",
)


class SandboxError(Exception):
    pass


@dataclass(frozen=True)
class Box:
    """What one process tree may touch. A path that is not listed does not exist for it."""

    home: Path  # the HOME of the process
    temp: Path
    write: tuple[Path, ...] = ()
    read: tuple[Path, ...] = ()
    locked: tuple[Path, ...] = ()  # read-only although a folder above them is writable
    network: str = "none"
    keychain: bool = False  # only for a program whose own login is stored there
    siblings: tuple[Path, ...] = ()  # files that are replaced through a temporary file beside them
    ports: tuple[int, ...] = ()  # local ports between its own processes, although it has no network
    browser: bool = False  # what Chromium needs from macOS to draw pages


def toolchains() -> list[Path]:
    return [path for name in TOOLCHAINS if (path := Path.home() / name).exists()]


def program_paths(argv: Iterable[str]) -> list[Path]:
    """An absolute program outside the system folders, with the virtual environment that it belongs to."""
    program = Path(next(iter(argv), ""))
    if not program.is_absolute():
        return []
    root = program.parent.parent
    return [root if (root / "pyvenv.cfg").is_file() else program]


def _both(paths: Iterable[Path]) -> list[Path]:
    """Each path as written and as resolved, without repeats, parents first."""
    found: dict[Path, None] = {}
    for path in paths:
        full = Path(os.path.abspath(path))
        found[full] = found[full.resolve()] = None
    return sorted(found, key=lambda p: len(p.parts))


def _bubblewrap(argv: list[str], box: Box, cwd: Path) -> list[str]:
    program = shutil.which("bwrap")
    if not program:
        raise SandboxError("bubblewrap is not installed, for example `apt install bubblewrap`")
    # A new user, PID, IPC and network namespace. The kernel ends everything inside with the first process.
    command = [program, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL"]
    if box.network == "full":
        command.append("--share-net")
    for name in LINUX_SYSTEM:
        path = Path(name)
        if path.is_symlink():
            command += ["--symlink", os.readlink(path), name]
        elif path.exists():
            command += ["--ro-bind", name, name]
    for name in LINUX_HIDDEN:
        if Path(name).exists():
            command += ["--ro-bind", "/dev/null", name]
    if box.network == "full" and (resolver := Path("/etc/resolv.conf").resolve()).is_relative_to("/run"):
        command += ["--ro-bind-try", str(resolver), str(resolver)]
    command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/var/tmp"]  # noqa: S108
    system = tuple(Path(name) for name in LINUX_SYSTEM)
    for path in _both((*toolchains(), *box.read)):
        if path.exists() and not any(path.is_relative_to(s) for s in system):
            command += ["--ro-bind", str(path.resolve()), str(path)]
    for path in _both((*box.write, *box.siblings, box.temp)):
        if path.exists():
            command += ["--bind", str(path.resolve()), str(path)]
    for path in _both(box.locked):
        if path.exists():
            command += ["--ro-bind", str(path.resolve()), str(path)]
    # Folders above the visible ones exist only inside. Writing there would look fine and then be lost.
    command += ["--remount-ro", "/"]
    return [*command, "--chdir", str(cwd), "--", *argv]


def _literal(path: Path | str) -> str:
    return json.dumps(str(path), ensure_ascii=False)


def _subpaths(paths: Iterable[Path | str]) -> str:
    return " ".join(f"(subpath {_literal(p)})" for p in paths)


def seatbelt_profile(box: Box) -> str:
    write = _both((*box.write, box.temp))
    read = _both((*toolchains(), *box.read, *box.siblings))
    visible = [*map(Path, MACOS_SYSTEM), *read, *write]
    above = sorted(
        {parent for path in visible for parent in path.parents} | {Path(p) for p in ("/tmp", "/var", "/etc")}
    )  # noqa: S108
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process-exec process-fork)",
        # launchd answers every process of this account. This keeps its usual client out of reach.
        '(deny process-exec (literal "/bin/launchctl"))',
        "(allow signal (target same-sandbox))",
        # `deny default` covers neither of these. Each alone still gives out the arguments and the environment of the
        # person's other programs, where keys may stand.
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        "(allow sysctl-read)",
        '(deny sysctl-read (sysctl-name-prefix "kern.proc"))',
        "(allow pseudo-tty)",
        "(allow ipc-posix-sem)",
        '(allow iokit-open (iokit-registry-entry-class "RootDomainUserClient"))',
        '(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo")'
        ' (global-name "com.apple.system.logger") (global-name "com.apple.system.notification_center"))',
        "(allow file-read-metadata " + " ".join(f"(literal {_literal(p)})" for p in above) + ")",
        '(allow file-read-data (literal "/"))',
        f"(allow file-read* {_subpaths((*MACOS_SYSTEM, *read, *write))})",
        f"(deny file-read* {_subpaths(MACOS_HIDDEN)})",
        f"(allow file-read* {_subpaths(MACOS_CERTIFICATES)})",
        '(deny file-read-data (literal "/bin/launchctl"))',  # so that it cannot be copied either
        # Apple's git and python3 read here whether the Xcode license was accepted, and refuse to start without it.
        '(allow file-read* (literal "/Library/Preferences/com.apple.dt.Xcode.plist"))',
        f"(allow file-map-executable {_subpaths((*MACOS_SYSTEM, *read, *write))})",
        f"(allow file-write* {_subpaths(write)})",
        '(allow file-write-data file-ioctl (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")'
        ' (literal "/dev/dtracehelper") (literal "/dev/ptmx") (subpath "/dev/fd"))',
        # Terminal windows of the person belong to the same account: reading one would show what is typed there.
        # The kernel gives this extension only for a terminal that a process of the box opened itself.
        '(deny file-read-data file-write* file-ioctl (regex #"^/dev/ttys[0-9]+$"))',
        "(allow file-read-data file-write-data file-ioctl"
        ' (require-all (regex #"^/dev/ttys[0-9]+$") (extension "com.apple.sandbox.pty")))',
        # Sockets between the processes of one job. Other sockets, such as Docker's or the SSH agent's, stay shut.
        f"(allow network-bind network-inbound (local unix-socket {_subpaths(write)}))",
        f"(allow network-outbound (remote unix-socket {_subpaths(write)}))",
    ]
    if box.siblings:
        patterns = " ".join(
            f'(regex #"^{re.escape(str(p))}")' for p in _both(box.siblings) if '"' not in str(p)
        )
        lines.append(f"(allow file-read* file-write* {patterns})")
    if box.locked:
        lines.append(f"(deny file-write* {_subpaths(_both(box.locked))})")
    if box.network == "loopback":
        lines += [
            '(allow network-bind network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))',
        ]
    elif box.network == "full":
        lines += [
            '(allow network-outbound (remote ip "*:*"))',
            '(deny network-outbound (remote ip "localhost:*"))',  # the gateway, Hermes and local databases
            '(allow network-outbound (literal "/private/var/run/mDNSResponder"))',
            "(allow system-socket)",
            '(allow mach-lookup (global-name "com.apple.SystemConfiguration.configd")'
            ' (global-name "com.apple.SystemConfiguration.DNSConfiguration")'
            ' (global-name "com.apple.networkd") (global-name "com.apple.trustd")'
            ' (global-name "com.apple.trustd.agent"))',
        ]
    if box.ports:
        # On Linux the box has a loopback interface of its own.
        lines += [
            f'(allow network-bind network-inbound (local ip "localhost:{port}"))\n'
            f'(allow network-outbound (remote ip "localhost:{port}"))'
            for port in box.ports
        ]
    if box.browser:
        lines += [
            # Its processes find each other through this name.
            "(allow mach-register mach-lookup"
            ' (global-name-regex #"^org\\.chromium\\.Chromium\\.MachPortRendezvousServer\\.[0-9]+$"))',
        ]
    if box.keychain:
        chain = Path.home() / "Library/Keychains"
        lines += [
            f"(allow file-read* file-write* (subpath {_literal(chain)}))",
            f"(allow file-read-metadata (literal {_literal(chain.parent)}))",
            f"(allow file-read* {_subpaths(['/Library/Keychains', '/Library/Preferences', '/private/var/db/mds'])})",
            f"(allow file-read* (literal {_literal(chain.parent / 'Preferences/com.apple.security.plist')}))",
            '(allow mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd.xpc")'
            ' (global-name "com.apple.ocspd") (global-name "com.apple.cfprefsd.agent")'
            ' (global-name "com.apple.cfprefsd.daemon"))',
            '(allow ipc-posix-shm-read* (ipc-posix-name-prefix "apple.") (ipc-posix-name-prefix "com.apple."))',
        ]
    return "\n".join(lines)


def prefix(box: Box, cwd: Path) -> list[str]:
    """The words to put before a command so that it runs inside the box."""
    if box.network not in NETWORKS:
        raise SandboxError(f"Unknown network setting {box.network!r}")
    if sys.platform == "darwin":
        if not Path("/usr/bin/sandbox-exec").exists():
            raise SandboxError("sandbox-exec is missing")
        return ["/usr/bin/sandbox-exec", "-p", seatbelt_profile(box)]
    if sys.platform == "linux":
        return _bubblewrap([], box, cwd)
    raise SandboxError(f"No isolation is implemented for {sys.platform}")


def confine(
    argv: Iterable[str], box: Box, cwd: Path, env: dict[str, str]
) -> tuple[list[str], dict[str, str]]:
    """The command and environment that run ``argv`` inside the box."""
    values = {k: v for k, v in env.items() if not k.startswith("XDG_") and k not in ("TMP", "TEMP")}
    values |= {"HOME": str(box.home), "TMPDIR": str(box.temp)}
    pythons = Path.home() / ".local/share/uv/python"
    if pythons.is_dir():
        values.setdefault("UV_PYTHON_INSTALL_DIR", str(pythons))
    return [*prefix(box, cwd), *argv], values


_checked: tuple[bool, str] | None = None


def check(*, again: bool = False) -> tuple[bool, str]:
    """Prove once per process that the isolation works here, instead of trusting that a program exists."""
    global _checked
    if _checked is None or again:
        _checked = _check()
    return _checked


def _check() -> tuple[bool, str]:
    name = {"darwin": "Seatbelt", "linux": "bubblewrap"}.get(sys.platform, sys.platform)
    with tempfile.TemporaryDirectory(prefix="jarvis-box-") as folder:
        root = Path(folder).resolve()
        inside, outside = root / "inside", root / "outside"
        inside.mkdir()
        outside.mkdir()
        (outside / "secret").write_text("outside")
        box = Box(home=inside, temp=inside, write=(inside,))
        script = (
            f'echo ok > "{inside}/proof" || exit 10; '
            f'cat "{outside}/secret" >/dev/null 2>&1 && exit 11; '
            f'(echo x > "{outside}/new") 2>/dev/null && exit 12; exit 0'
        )
        try:
            argv, env = confine(["/bin/sh", "-c", script], box, inside, {"PATH": os.defpath})
            done = subprocess.run(  # noqa: S603
                argv,
                cwd=inside,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                stdin=subprocess.DEVNULL,
            )
        except (SandboxError, OSError, subprocess.TimeoutExpired) as exc:
            return False, f"{name}: {exc}"
        if done.returncode or not (inside / "proof").exists() or (outside / "new").exists():
            why = done.stderr.strip()[-300:] or f"the check ended with {done.returncode}"
            return False, f"{name} does not isolate here: {why}"
    return True, name
