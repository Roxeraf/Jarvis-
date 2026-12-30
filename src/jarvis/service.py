"""JARVIS as a background service of macOS: launchd starts it at login and again whenever it stops.

One service runs `jarvis up`, so both Hermes gateways and JARVIS live and stop together, as in a terminal. Hermes can
install a service of its own (`hermes gateway install`), but only for one gateway and without JARVIS.
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import Config, ConfigError

# launchd passes on nothing of a terminal. Keys are not in this list, because the file is readable for other programs.
PASSED_ON = ("LANG", "LC_ALL", "JARVIS_CHROMIUM", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
STOP_SECONDS = 60  # as much as launchd gives a service before it kills it
START_SECONDS = 90


def running(config: Config) -> bool:
    """Whether something answers at the address of JARVIS."""
    host = "127.0.0.1" if config.host in ("", "0.0.0.0", "::") else config.host  # noqa: S104
    try:
        socket.create_connection((host, config.port), 1).close()
    except OSError:
        return False
    return True


def label(config: Config) -> str:
    if config.home == (Path.home() / ".jarvis").resolve():
        return "local.jarvis"
    return "local.jarvis." + hashlib.sha256(str(config.home).encode()).hexdigest()[:8]


def path(config: Config) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label(config)}.plist"


def definition(config: Config) -> dict:
    folders = dict.fromkeys(p for p in os.environ.get("PATH", "").split(":") if p.startswith("/"))
    log = str(config.home / "logs" / "jarvis.log")
    return {
        "Label": label(config),
        "ProgramArguments": [sys.executable, "-m", "jarvis.cli", "up"],
        "WorkingDirectory": str(config.home),
        "EnvironmentVariables": {
            "PATH": ":".join(p for p in folders if Path(p).is_dir()),
            "JARVIS_HOME": str(config.home),
            **{name: os.environ[name] for name in PASSED_ON if os.environ.get(name)},
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ExitTimeOut": STOP_SECONDS,
        "ProcessType": "Interactive",  # otherwise macOS slows a service down in favour of open programs
        "SoftResourceLimits": {"NumberOfFiles": 8192},  # launchd allows 256, too few for a browser
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/launchctl", *args], capture_output=True, text=True, timeout=STOP_SECONDS + 30, check=False
    )


def _target(config: Config) -> str:
    if sys.platform != "darwin":
        raise ConfigError(
            "The background service exists only on macOS. Here, keep `jarvis up` running yourself."
        )
    return f"gui/{os.getuid()}/{label(config)}"


def _stop(config: Config) -> None:
    target = _target(config)
    if _launchctl("print", target).returncode:
        return
    _launchctl("bootout", target)
    end = time.monotonic() + STOP_SECONDS + 10
    while not _launchctl("print", target).returncode:
        if time.monotonic() > end:
            raise ConfigError("The service does not stop. Try again in a minute.")
        time.sleep(1)


def install(config: Config) -> None:
    """Write the service, then start or restart it."""
    target = _target(config)
    _stop(config)
    if running(config):
        raise ConfigError("JARVIS is already running outside of the service. Stop that `jarvis up` first.")
    file = path(config)
    file.parent.mkdir(parents=True, exist_ok=True)
    (config.home / "logs").mkdir(exist_ok=True)
    file.write_bytes(plistlib.dumps(definition(config)))
    _launchctl("enable", target)
    if (result := _launchctl("bootstrap", target.rpartition("/")[0], str(file))).returncode:
        raise ConfigError(f"launchd did not take the service: {result.stderr.strip()}")
    end = time.monotonic() + START_SECONDS
    while not running(config):
        if time.monotonic() > end:
            raise ConfigError(f"The service does not answer yet. See {config.home / 'logs'}.")
        time.sleep(1)


def remove(config: Config) -> None:
    _stop(config)
    path(config).unlink(missing_ok=True)


def status(config: Config) -> str:
    result = _launchctl("print", _target(config))
    if result.returncode:
        return "installed, but not loaded" if path(config).exists() else "not installed"
    pid = re.search(r"^\s*pid = (\d+)", result.stdout, re.MULTILINE)
    return f"running (process {pid[1]})" if pid else "installed, but not running right now"
