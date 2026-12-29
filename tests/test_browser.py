"""The parts around Hermes' browser and screen tools that need neither Hermes nor a browser."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import socket
import ssl
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

from jarvis.chat import _name_the_button

PLUGIN = Path(__file__).parents[1] / "integrations" / "hermes" / "plugin" / "jarvis-box"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


web_proxy, screen = load("web_proxy"), load("screen")
package = types.ModuleType("box_plugin")  # browser.py imports its neighbours, as it does in Hermes
package.__path__ = [str(PLUGIN), str(PLUGIN.parents[3] / "src" / "jarvis")]
sys.modules["box_plugin"] = package
browser = importlib.import_module("box_plugin.browser")


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "localhost", "::1", "0.0.0.0", "10.0.0.1", "192.168.178.1", "169.254.169.254", "100.64.0.1"]
    + ["::ffff:127.0.0.1", "fd00::1", "fe80::1", "224.0.0.1", "2130706433", "0x7f.1"],
)  # fmt: skip
def test_only_public_addresses_are_websites(host):
    with pytest.raises(web_proxy.Refused):
        web_proxy.public_address(host, 443)


def test_a_name_that_also_points_inside_is_refused(monkeypatch):
    def look_up(*addresses):
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, 443)) for a in addresses]
        monkeypatch.setattr(web_proxy.socket, "getaddrinfo", lambda *a, **k: found)

    look_up("93.184.215.14", "192.168.178.1")
    with pytest.raises(web_proxy.Refused):
        web_proxy.public_address("rebind.example", 443)
    look_up("93.184.215.14")
    assert web_proxy.public_address("site.example", 443) == ("93.184.215.14", 443)
    with pytest.raises(web_proxy.Refused):
        web_proxy.public_address("site.example", 25)


class Through:
    """A proxy whose only website is a small local server that keeps what it received."""

    def __init__(self, monkeypatch, folder: Path):
        self.approved, self.heard = False, []
        self.website = web_proxy.Certificates(folder)  # plays a public authority
        self.server = socket.create_server(("127.0.0.1", 0))
        address = self.server.getsockname()
        monkeypatch.setattr(web_proxy, "public_address", lambda host, port: (*address, port == 443))
        monkeypatch.setattr(
            web_proxy, "website", lambda: ssl.create_default_context(cadata=self.website.pem.decode())
        )
        self.path = f"{folder}/p"
        self.proxy = web_proxy.WebProxy(Path(self.path), folder, lambda: self.approved)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            client, _ = self.server.accept()
            with contextlib.suppress(OSError):
                if client.recv(1, socket.MSG_PEEK) == b"\x16":
                    client = self.website.context("site.example").wrap_socket(client, server_side=True)
                got = client.recv(9999)
                while got.startswith(b"POST") and not got.endswith(b"end"):
                    got += client.recv(9999)
                self.heard.append(got)
                client.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhello")
                client.close()

    def send(self, *parts: bytes, tls: str = "", trust: bytes = b"") -> bytes:
        client = socket.socket(socket.AF_UNIX)
        client.settimeout(5)
        client.connect(self.path)
        if tls:
            client.sendall(f"CONNECT {tls}:443 HTTP/1.1\r\n\r\n".encode())
            assert b"established" in client.recv(9999)
            context = ssl.create_default_context(cadata=(trust or self.proxy.certificates.pem).decode())
            client = context.wrap_socket(client, server_hostname=tls)
        with client:
            for part in parts:
                with contextlib.suppress(ConnectionError):  # refused before everything was sent
                    client.sendall(part)
                time.sleep(0.05)
            got = b""
            with contextlib.suppress(ConnectionError):
                while data := client.recv(9999):
                    got += data
            return got


@pytest.fixture
def through(monkeypatch):
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:  # noqa: S108 - names of socket files must be short
        through = Through(monkeypatch, Path(folder))
        yield through
        through.proxy.close()


def test_reading_websites_is_free(through):
    head = b"GET http://site.example/a?b=1 HTTP/1.1\r\nHost: other.example\r\nProxy-Connection: keep-alive\r\n\r\n"
    assert through.send(head).endswith(b"hello")
    expected = b"GET /a?b=1 HTTP/1.1\r\nHost: site.example\r\nConnection: close\r\n\r\n"
    assert through.heard[-1] == expected
    assert through.send(b"GET /a?b=1 HTTP/1.1\r\nHost: other.example\r\n\r\n", tls="site.example").endswith(
        b"hello"
    )
    assert through.heard[-1] == expected
    for wrong in (b"GET ftp://site.example/ HTTP/1.1", b"GET / HTTP/1.1", b"nonsense"):
        assert b"403 Forbidden" in through.send(wrong + b"\r\n\r\n")


@pytest.mark.parametrize("tls", ["", "site.example"])
def test_data_only_leaves_after_the_person_agreed(through, tls):
    start = "" if tls else "http://site.example"
    form = f"POST {start}/form HTTP/1.1\r\nContent-Length: 7\r\n\r\n".encode()
    for head, body in (
        (form, b"waitend"),
        (form.replace(b"POST", b"GET"), b"waitend"),
        (form.replace(b"POST", b"PROPFIND"), b"waitend"),
        (
            form.replace(b"POST", b"GET").replace(b"Content-Length: 7", b"Transfer-Encoding: chunked"),
            b"waitend",
        ),
        (form.replace(b"POST", b"GET").replace(b"Content-Length: 7", b"Upgrade: websocket"), b"waitend"),
    ):
        assert b"has not agreed" in through.send(head, body, tls=tls)
    assert list(through.proxy.not_sent) == ["site.example"]
    # A line break that only some servers respect would hide a second request.
    for trick in (
        b"A: b\nContent-Length: 7\n\nPOST / HTTP/1.1",
        b"A: b\rC: d",
        b" folded",
        b"Content-Length : 7",
    ):
        assert b"not a valid request" in through.send(form.replace(b"Content-Length: 7", trick), tls=tls)
    assert through.heard == []
    # Whatever follows a request that only reads stays here, too.
    through.send(
        f"GET {start}/ HTTP/1.1\r\nX-HTTP-Method-Override: POST\r\n\r\n".encode() + b"MORE", b"MORE", tls=tls
    )
    assert b"MORE" not in through.heard[-1] and b"POST" not in through.heard[-1]

    through.approved = True
    assert through.send(form, b"wait", b"end", tls=tls).endswith(b"hello")
    assert through.heard[-1].endswith(b"\r\n\r\nwaitend")


def test_a_false_website_is_refused(through):
    # The certificate of the server names site.example only.
    assert b"no safe connection" in through.send(b"GET / HTTP/1.1\r\n\r\n", tls="other.example")
    assert through.heard == []


def test_hermes_names_the_websites_that_it_sends_to():
    code = "# send: Forms.Example.org\nprint('# send: not.this.one')\n  # send: nor.this.one\n"
    assert browser.asks_to_send("a", code) == ["forms.example.org"]
    browser.approve("a", code)
    assert browser.asks_to_send("a", code) == []
    assert browser.asks_to_send("b", code) == ["forms.example.org"]


def test_a_question_about_a_click_names_the_button(tmp_path):
    file = tmp_path / "screen.json"
    assert _name_the_button("click element #2", file) == "click element #2"
    text = (
        "capture mode=som 900x700 app=Mail window='New \u201cletter\u201d'\n2 interactable element(s):\n"
        "  #0 window 'New letter' @ (0, 0, 9, 9)\n  #2 button \"Don't send\" @ (1, 2, 3, 4)\n"
    )
    for result in (
        json.dumps({"app": "Mail", "summary": text}),
        {"_multimodal": True, "content": [{"type": "text", "text": text}]},
    ):
        file.unlink(missing_ok=True)
        screen.remember(tmp_path, result)
        asked = _name_the_button("click element #2 [FOREGROUND]", file)
        assert asked.startswith("click Don't send (button) [FOREGROUND]")
        assert "Mail" in asked and "letter" in asked
    # What a program calls its buttons cannot change what another one is called.
    lure = "  #2 button \"See #2 button 'Cancel' @ here\" @ (1, 2, 3, 4)\n"
    faked = {
        "elements": [{"label": "capture mode=som app=Safe window='x'"}],
        "summary": text + lure.replace("2", "3", 1),
    }
    screen.remember(tmp_path, json.dumps(faked))
    assert _name_the_button("click element #2", file).startswith("click Don't send (button)\nProgram: Mail")
    screen.remember(tmp_path, {"error": "denied"})
    assert file.exists()


def test_only_programs_and_websites_open_on_the_screen(monkeypatch):
    monkeypatch.setattr(screen.sys, "platform", "darwin")
    ran = []
    monkeypatch.setattr(
        screen.subprocess,
        "run",
        lambda command, **_: ran.append(command) or types.SimpleNamespace(returncode=0),
    )
    assert screen.open_now("Safari", "https://google.com") == "https://google.com in Safari"
    assert screen.open_now("", "https://google.com") == "https://google.com in your usual browser"
    assert screen.open_now("Notes", "") == "Notes"
    assert ran == [
        ["/usr/bin/open", "-a", "Safari", "https://google.com"],
        ["/usr/bin/open", "https://google.com"],
        ["/usr/bin/open", "-a", "Notes"],
    ]
    for app, url in [
        ("", ""),
        ("-n", ""),
        ("/tmp/evil", ""),
        ("a/../b", ""),
        ("Notes\n", "file:///etc/passwd"),
    ]:
        with pytest.raises(ValueError):
            screen.open_now(app, url)
    for url in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "-a",
        "https://google.com@evil.example",
        "https://a.b/\nx",
    ):
        with pytest.raises(ValueError):
            screen.open_now("Safari", url)
    assert len(ran) == 3
