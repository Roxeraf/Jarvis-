"""The parts around Hermes' browser and screen tools that need neither Hermes nor a browser."""

from __future__ import annotations

import importlib.util
import json
import socket
import tempfile
import threading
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


@pytest.fixture
def through(monkeypatch):
    """A proxy whose only website is a small local server that keeps what it received."""
    server, heard = socket.create_server(("127.0.0.1", 0)), []

    def serve():
        while True:
            client, _ = server.accept()
            with client:
                heard.append(client.recv(9999))
                client.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nhello")

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(web_proxy, "public_address", lambda host, port: server.getsockname())
    folder = tempfile.TemporaryDirectory(dir="/tmp")  # noqa: S108 - names of socket files must be short
    path = f"{folder.name}/p"
    proxy = web_proxy.WebProxy(Path(path))

    def send(text: bytes) -> bytes:
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(path)
            client.settimeout(5)
            client.sendall(text)
            got = b""
            while data := client.recv(9999):
                got += data
                if b"established" in data:
                    client.sendall(b"secret bytes")
            return got

    yield send, heard
    proxy.close()


def test_the_proxy_passes_websites_on(through):
    send, heard = through
    head = b"GET http://site.example/a?b=1 HTTP/1.1\r\nHost: site.example\r\nProxy-Connection: keep-alive\r\n\r\n"
    assert send(head).endswith(b"hello")
    assert heard[-1] == b"GET /a?b=1 HTTP/1.1\r\nHost: site.example\r\nConnection: close\r\n\r\n"
    assert send(b"CONNECT site.example:443 HTTP/1.1\r\n\r\n").endswith(b"hello")
    assert heard[-1] == b"secret bytes"
    for wrong in (b"GET ftp://site.example/ HTTP/1.1", b"GET / HTTP/1.1", b"nonsense"):
        assert b"403 Forbidden" in send(wrong + b"\r\n\r\n")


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
