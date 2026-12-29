"""Hermes' own browser tool, moved into a sandbox.

Hermes runs the Python of `browser_exec` unprotected on this machine, whatever terminal backend is chosen. Here the
same harness and its Chromium run together in a box that belongs to one conversation. The browser is signed in
nowhere, starts empty each time, reaches public websites only, and sends data only after the person agreed.
"""

from __future__ import annotations

import atexit
import hashlib
import importlib.util
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .sandbox import Box, SandboxError, check, confine
from .web_proxy import WebProxy

HERE = Path(__file__).resolve().parent
HOME = HERE.parents[1]
MINE = f"jb-{hashlib.sha256(str(HOME).encode()).hexdigest()[:8]}-"  # one gateway runs for each Hermes home
IDLE = 600  # seconds after which an unused browser closes
LONGEST = 600
# Hermes names a website in the first lines of its code. The person is asked before that code runs.
SEND = re.compile(r"^# send: *([a-z0-9.-]+\.[a-z0-9-]+) *$", re.M | re.I)
KEEP = ("PATH", "LANG", "LC_ALL", "TZ")
PATTERNS = (
    # The full Chromium does not start on macOS without the window server, which a box must not reach.
    "browser/chrome-headless-shell-*/chrome-headless-shell",
    "tools/chromium-*/**/chrome-linux*/chrome",
)


def chromium() -> Path | None:
    """The one that `jarvis hermes setup` installed, or the one that JARVIS_CHROMIUM names."""
    if named := os.environ.get("JARVIS_CHROMIUM"):
        return Path(named) if Path(named).is_file() else None
    return next((path for pattern in PATTERNS for path in sorted(HOME.glob(pattern), reverse=True)), None)


def named(code: object) -> list[str]:
    """The websites to which this code wants to send."""
    return list(dict.fromkeys(host.lower() for host in SEND.findall(str(code or ""))))


def covers(host: str, website: str) -> bool:
    return host == website or host.endswith(f".{website}")


def asks_to_send(code: object, allowed: dict[str, float]) -> list[str]:
    """The named websites that need a question. `allowed` has the end of each permission that the person gave."""
    good = [website for website, until in allowed.items() if time.time() < until]
    return [host for host in named(code) if not any(covers(host, website) for website in good)]


def _python_paths() -> list[Path]:
    """Where Hermes' interpreter finds its modules. A folder that contains the Hermes home is never among them."""
    names = [Path(name).resolve() for name in sys.path if name and Path(name).exists()]
    return [path for path in dict.fromkeys(names) if not HOME.is_relative_to(path)]


def _free_ports(count: int) -> list[int]:
    probes = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [probe.getsockname()[1] for probe in probes]
    for probe in probes:
        probe.close()
    return ports


class Browser:
    def __init__(self, chat: str, work: Path):
        safe, reason = check()
        program, shot = chromium(), importlib.util.find_spec("tools.browser_use_shot")
        if not safe:
            raise SandboxError(f"The sandbox does not work here: {reason}")
        if not program or not shot or not shot.origin:
            raise SandboxError("Chromium is not installed. Run `jarvis hermes setup`.")
        work.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock, self.used = threading.Lock(), time.monotonic()
        self.sending: list[str] = []  # the websites that the running code named, after the person agreed
        # A short path, because names of socket files may only have about 100 characters.
        self.temp = Path(tempfile.mkdtemp(prefix=MINE, dir="/tmp")).resolve()  # noqa: S108
        self.keys = Path(tempfile.mkdtemp(prefix=MINE, dir="/tmp"))  # noqa: S108 - stays outside of the box
        self.proxy = WebProxy(self.temp / "proxy", self.keys, self.may_send)
        trusted = self.temp / "ca.pem"
        trusted.write_bytes(self.proxy.certificates.pem)
        port, proxy_port = _free_ports(2)
        tools = Path(shot.origin).resolve()
        read = [
            HERE,
            program.resolve().parent,
            tools,
            tools.with_name("browser_use_page.py"),
            *_python_paths(),
        ]
        read += [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()]
        box = Box(
            home=self.temp, temp=self.temp, write=(work, self.temp), read=tuple(read), ports=(port, proxy_port),
            browser=True,
        )  # fmt: skip
        given = {
            "chromium": str(program.resolve()), "shot": str(tools), "work": str(work), "temp": str(self.temp),
            "port": port, "proxy_port": proxy_port, "proxy": str(self.temp / "proxy"),
            "pin": self.proxy.certificates.pin,
        }  # fmt: skip
        proxy = f"http://127.0.0.1:{proxy_port}"
        env = {name: os.environ[name] for name in KEEP if name in os.environ} | {
            "PYTHONPATH": os.pathsep.join(map(str, _python_paths())),
            "PYTHONDONTWRITEBYTECODE": "1",
            "BU_CDP_URL": f"http://127.0.0.1:{port}",
            "BH_AGENT_WORKSPACE": str(work),
            "BH_RUNTIME_DIR": str(self.temp / "run"),
            "BH_TMP_DIR": str(self.temp / "shots"),
            "BH_HOME": str(self.temp / "harness"),
            "BH_UPDATE_CHECK": "0",
            "BH_OWNER": "jarvis",
            "BH_TAB_MARKER": "0",
            "ANONYMIZED_TELEMETRY": "false",
            "SSL_CERT_FILE": str(trusted),
            "REQUESTS_CA_BUNDLE": str(trusted),
            "HTTP_PROXY": proxy,
            "HTTPS_PROXY": proxy,
            "http_proxy": proxy,
            "https_proxy": proxy,
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
        argv, env = confine(
            [sys.executable, str(HERE / "browser_inside.py"), json.dumps(given)], box, work, env
        )
        self.log = (self.temp / "box.log").open("wb")
        try:
            self.process = _starter.submit(
                subprocess.Popen,
                argv, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
                start_new_session=True,
            ).result()  # fmt: skip
        except OSError:
            self.close()
            raise

    def alive(self) -> bool:
        return self.process.poll() is None

    def may_send(self, host: str) -> bool:
        return any(covers(host.lower(), website) for website in self.sending)

    def run(self, code: str, timeout: float, stopped) -> dict:
        self.sending = named(code)
        try:
            return self._run(code, timeout, stopped)
        finally:
            self.sending = []

    def _run(self, code: str, timeout: float, stopped) -> dict:
        self.used = time.monotonic()
        self.proxy.not_sent.clear()
        self.process.stdin.write(json.dumps({"code": code, "timeout": timeout}).encode() + b"\n")
        self.process.stdin.flush()
        answer, end = b"", time.monotonic() + timeout + 90
        while not answer.endswith(b"\n"):
            if stopped():
                self.close()
                return {
                    "exit_code": 130,
                    "output": "",
                    "stderr": "Stopped by the person. The browser is closed.",
                }
            if time.monotonic() > end or len(answer) > 20_000_000:
                self.close()
                raise SandboxError("The browser did not answer and was closed")
            if select.select([self.process.stdout], [], [], 0.5)[0]:
                data = os.read(self.process.stdout.fileno(), 1 << 20)
                if not data:
                    why = (self.temp / "box.log").read_text("utf-8", "replace")[-1500:]
                    self.close()
                    raise SandboxError(f"The browser box ended: {why}")
                answer += data
        self.used = time.monotonic()
        answer = json.loads(answer)
        if hosts := list(self.proxy.not_sent)[:8]:
            answer["not_sent"] = (
                f"JARVIS held back data for {', '.join(hosts)}. Pages often send statistics, so ignore this unless "
                "the task needs it. If it does, put a line `# send: <website>` at the top of the code for that step. "
                "The person is then asked."
            )
        return answer

    def close(self) -> None:
        if process := getattr(self, "process", None):
            process.stdin.close()  # the box then ends its own processes
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        self.proxy.close()
        self.log.close()
        for folder in (self.temp, self.keys):
            shutil.rmtree(folder, ignore_errors=True)


# On Linux a box ends with the thread that started it, and Hermes' threads end with each answer.
_starter = ThreadPoolExecutor(1)
_open: dict[str, Browser] = {}
_guard = threading.Lock()
_started: list[bool] = []


def _sweep() -> None:
    while True:
        time.sleep(30)
        with _guard:
            for name, browser in list(_open.items()):
                if time.monotonic() - browser.used > IDLE and browser.lock.acquire(blocking=False):
                    del _open[name]
                    browser.close()


def _close_all() -> None:
    for browser in _open.values():
        browser.close()


def browse(name: str, work: Path, args: dict, stopped) -> dict | str:
    """One call of `browser_exec`. The browser of a conversation stays open between calls."""
    code = str(args.get("code") or "")
    if not code.strip():
        return json.dumps({"error": "code is missing"})
    try:
        timeout = min(max(float(args.get("timeout_s") or 120), 5), LONGEST)
    except (TypeError, ValueError):
        timeout = 120
    try:
        with _guard:
            if not _started:
                _started.append(True)
                atexit.register(_close_all)
                for left in Path("/tmp").glob(f"{MINE}*"):  # noqa: S108 - from a gateway that was killed
                    shutil.rmtree(left, ignore_errors=True)
                threading.Thread(target=_sweep, daemon=True).start()
            browser = _open.get(name)
            if browser is None or not browser.alive():
                if browser:
                    browser.close()
                browser = _open[name] = Browser(name, work)
        with browser.lock:
            answer = browser.run(code, timeout, stopped)
    except (SandboxError, OSError, ValueError) as exc:
        return json.dumps({"error": str(exc)})
    image, kind = answer.pop("image", None), answer.pop("image_type", "png")
    answer = {"success": answer["exit_code"] == 0, **answer, "workspace": str(work)}
    text = json.dumps(answer, ensure_ascii=False)
    if not image:
        return text
    return {
        "_multimodal": True,
        "text_summary": text,
        "content": [
            {"type": "text", "text": text + "\n\nThe screenshot of this call is attached."},
            {"type": "image_url", "image_url": {"url": f"data:image/{kind};base64,{image}"}},
        ],
    }
