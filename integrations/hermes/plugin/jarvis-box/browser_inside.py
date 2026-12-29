"""Runs inside a browser box: one Chromium, and one run of Hermes' browser harness for each call.

The caller sends one JSON object per line and gets one back. This file has nothing to protect: whatever it or the
model's Python does, the box around it decides what can be reached.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

IMAGE = re.compile(r"(/[^\s\"']+?\.(?:png|jpe?g|webp))", re.IGNORECASE)
CHILD = """
import importlib.util, runpy, sys
spec = importlib.util.spec_from_file_location("hermes_browser_use_shot", sys.argv.pop(1))
shot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shot)
import browser_harness.helpers
shot.install(browser_harness.helpers)
runpy.run_module("browser_harness.run", run_name="__main__", alter_sys=True)
"""


def relay(port: int, path: str) -> None:
    """Chromium speaks to a port, the proxy outside listens on a socket file."""
    server = socket.create_server(("127.0.0.1", port))

    def copy(a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass
        for end in (a, b):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    while True:
        client, _ = server.accept()
        out = socket.socket(socket.AF_UNIX)
        try:
            out.connect(path)
        except OSError:
            client.close()
            continue
        for pair in ((client, out), (out, client)):
            threading.Thread(target=copy, args=pair, daemon=True).start()


def start_chromium(given: dict) -> subprocess.Popen:
    profile = Path(given["temp"]) / "profile"
    argv = [
        given["chromium"],
        "--headless=new",
        f"--remote-debugging-port={given['port']}",
        f"--user-data-dir={profile}",
        f"--proxy-server=http://127.0.0.1:{given['proxy_port']}",
        # The proxy outside reads what leaves, and it checks the certificates of the websites.
        f"--ignore-certificate-errors-spki-list={given['pin']}",
        "--disable-quic",
        "--window-size=1280,900",
        # Chromium cannot build its own sandbox inside another one. The box takes its place.
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-breakpad",
        "--disable-crash-reporter",
        "--password-store=basic",
        "--use-mock-keychain",
        "about:blank",
    ]
    with (Path(given["temp"]) / "chromium.log").open("wb") as log:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    end = time.monotonic() + 60
    while time.monotonic() < end and child.poll() is None:
        try:
            socket.create_connection(("127.0.0.1", given["port"]), 1).close()
            return child
        except OSError:
            time.sleep(0.1)
    log = (Path(given["temp"]) / "chromium.log").read_text("utf-8", "replace")[-1500:]
    child.kill()
    raise RuntimeError(f"Chromium did not start: {log}")


def run(given: dict, code: str, timeout: float) -> dict:
    started = time.time()
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, given["shot"]],
        cwd=given["work"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,
    )
    try:
        out, err = child.communicate(code, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(child.pid, signal.SIGKILL)
        out, err = child.communicate()
        err += (
            f"\nStopped after {timeout:.0f} seconds. Clicks and submits may already have taken effect. "
            "Look at the page before you repeat anything."
        )
    answer = {"exit_code": child.returncode, "output": out[-100_000:], "stderr": err.strip()[-4000:]}
    for name in reversed(IMAGE.findall(out)):
        shot = Path(name)
        if shot.is_file() and shot.stat().st_mtime >= started - 1 and shot.stat().st_size < 3_000_000:
            answer["image"] = base64.b64encode(shot.read_bytes()).decode()
            answer["image_type"] = "png" if name.lower().endswith("png") else "jpeg"
            break
    return answer


def seen(pid: int) -> bool:
    """macOS: whether this program may look at that process. In a box it may look at those of the box only."""
    info = ctypes.create_string_buffer(136)
    return ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(pid, 3, 0, info, 136) > 0


def end() -> None:
    """Take along what Chromium and the harness started. On Linux the box itself does that."""
    if sys.platform == "darwin":
        for _ in range(20):
            found = [pid for pid in range(2, 100_000) if pid != os.getpid() and seen(pid)]
            if not found:
                break
            for pid in found:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.05)
    os._exit(0)


def main() -> None:
    # Checked while Hermes still runs (1 means that it is gone). Without a box, end() would meet the programs of the person.
    if sys.platform == "darwin" and (os.getppid() == 1 or seen(os.getppid())):
        sys.exit("There is no box around the browser")
    given = json.loads(sys.argv[1])
    calls, answers = queue.Queue(), os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # nothing but answers may reach the caller

    def listen() -> None:
        for line in sys.stdin:
            calls.put(json.loads(line))
        end()  # also in the middle of a call

    threading.Thread(target=listen, daemon=True).start()
    threading.Thread(target=relay, args=(given["proxy_port"], given["proxy"]), daemon=True).start()
    child = None
    while True:
        call = calls.get()
        try:
            if child is None or child.poll() is not None:
                child = start_chromium(given)
            answer = run(given, call["code"], call["timeout"])
        except (OSError, RuntimeError) as exc:
            answer = {"exit_code": 1, "output": "", "stderr": str(exc)}
        answers.write(json.dumps(answer) + "\n")
        answers.flush()


if __name__ == "__main__":
    main()
