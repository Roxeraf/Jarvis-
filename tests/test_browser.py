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
import truststore

from jarvis import screen_rules
from jarvis.approvals import _on_screen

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
        self.proxy = web_proxy.WebProxy(Path(self.path), folder, lambda _: self.approved)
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


def test_the_proxy_works_inside_of_hermes(tmp_path):
    truststore.inject_into_ssl()  # as Hermes' gateway does when it starts
    try:
        certificates = web_proxy.Certificates(tmp_path)
        inside = certificates.context("site.example")
    finally:
        truststore.extract_from_ssl()
    assert type(inside).__module__ == "ssl"  # the other class only fails on macOS
    a, b = socket.socketpair()

    def answer():
        with inside.wrap_socket(a, server_side=True) as server:
            server.sendall(b"hello")

    thread = threading.Thread(target=answer)
    thread.start()
    outside = ssl.create_default_context(cadata=certificates.pem.decode())
    with outside.wrap_socket(b, server_hostname="site.example") as client:
        assert client.recv(9) == b"hello"
    thread.join(5)


def test_a_silent_website_does_not_block_the_others(through, monkeypatch, tmp_path):
    def website():
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # what Hermes' gateway puts in its place
        context.load_verify_locations(cadata=through.website.pem.decode())
        return context

    silent, normal = socket.create_server(("127.0.0.1", 0)), web_proxy.public_address
    monkeypatch.setattr(web_proxy, "website", website)
    monkeypatch.setattr(
        web_proxy,
        "public_address",
        lambda host, port: silent.getsockname() if host == "silent.example" else normal(host, port),
    )
    through.proxy.close()
    through.path += "2"
    through.proxy = web_proxy.WebProxy(Path(through.path), tmp_path, lambda _: False)
    get = b"GET / HTTP/1.1\r\n\r\n"
    waiting = threading.Thread(target=through.send, args=[get], kwargs={"tls": "silent.example"})
    waiting.start()
    held, _ = silent.accept()
    assert held.recv(1)  # the proxy now waits for an answer
    assert b"HTTP/1.1 " in through.send(get, tls="site.example")
    held.close()
    waiting.join(5)
    silent.close()


def test_a_false_website_is_refused(through):
    # The certificate of the server names site.example only.
    assert b"no safe connection" in through.send(b"GET / HTTP/1.1\r\n\r\n", tls="other.example")
    assert through.heard == []


def test_hermes_names_the_websites_that_it_sends_to():
    code = "# send: Forms.Example.org\nprint('# send: not.this.one')\n  # send: nor.this.one\n"
    later, over = time.time() + 60, time.time() - 1
    assert browser.asks_to_send(code, {}) == ["forms.example.org"]
    assert browser.asks_to_send(code, {"forms.example.org": later}) == []
    assert browser.asks_to_send(code, {"example.org": later}) == []
    assert browser.asks_to_send(code, {"forms.example.org": over}) == ["forms.example.org"]
    assert browser.asks_to_send(code, {"ample.org": later, "a.forms.example.org": later}) == [
        "forms.example.org"
    ]


def test_data_only_goes_to_the_websites_of_the_running_step():
    box = browser.Browser.__new__(browser.Browser)
    box.sending, seen = [], []

    def step(code, timeout, stopped):
        seen.append(
            [box.may_send(h) for h in ("api.example.org", "EXAMPLE.org", "badexample.org", "other.net")]
        )

    box._run = step
    assert not box.may_send("example.org")
    box.run("# send: example.org\nprint(1)", 5, lambda: False)
    assert seen == [[True, True, False, False]]
    assert not box.may_send("example.org")  # the step is over, whatever the page still tries


def test_permissions_come_from_a_file_that_only_the_gateway_writes(tmp_path):
    assert screen.permissions(tmp_path) == {"screen": 0.0, "send": {}} and not screen.allowed(tmp_path)
    file = tmp_path / "permissions.json"
    for broken in ("", "[]", '{"screen": "x", "send": {}}', '{"screen": 1}', '{"screen": 1, "send": []}'):
        file.write_text(broken)
        assert not screen.allowed(tmp_path)
    file.write_text(json.dumps({"screen": time.time() - 1, "send": {}}))
    assert not screen.allowed(tmp_path)
    file.write_text(json.dumps({"screen": time.time() + 9, "send": {}}))
    assert screen.allowed(tmp_path)


def test_the_person_sees_the_whole_text():
    long = "Dear Anna, " + "please read all of this. " * 5
    shown = f"type {long[:60]!r}..."
    screen.remember("a", {"action": "run_steps", "steps": [{"action": "type", "text": long}]})
    assert screen.in_full("a", shown) == f"type {long!r}"
    assert screen.in_full("b", shown) == shown
    screen.remember("a", {"steps": [{"text": long}, {"text": long + "and one word more"}]})
    assert screen.in_full("a", shown) == shown  # two texts begin like this, so the question stays open
    screen.remember("a", {"action": "set_value", "value": "42"})
    assert screen.in_full("a", "set_value") == "set_value '42'"


def test_the_first_question_names_the_step():
    asked = screen.question("computer_use", {"action": "click", "coordinate": [5, 6]})
    assert asked == screen.QUESTION + '\nThe step: click {"coordinate": [5, 6]}'
    assert screen.question("computer_use", {"action": "capture"}).endswith("The step: look at the screen")


def test_what_a_step_means_comes_from_hermes_itself(tmp_path, monkeypatch):
    rows = [{"index": 1, "role": "button", "label": "Send\nnow"}, {"index": 2, "role": "button", "label": ""}]
    here, other = {"pid": 1, "window_id": 10}, {"pid": 2, "window_id": 20}
    windows = [{**here, "app": "Mail", "title": "New letter"}, {**other, "app": "Notes", "title": "Ideas"}]
    book = types.SimpleNamespace(target=here, elements=rows)
    backend = types.SimpleNamespace(notebook=book, _last_target=here)
    inside = types.SimpleNamespace(_backends={"s": backend}, _scoped_sid=lambda name: name)
    monkeypatch.setitem(sys.modules, "tools", types.ModuleType("tools"))
    package = types.ModuleType("tools.computer_use")
    package.tool, package.observation = inside, types.SimpleNamespace(inventory=lambda *_: windows)
    monkeypatch.setitem(sys.modules, "tools.computer_use", package)
    file = tmp_path / "screen.json"

    def named(step: str) -> tuple:
        screen.write_down(tmp_path, "s", step)
        return _on_screen(step, file)

    assert named("click element #1") == ("click Send now (button)", "Mail", "New letter")
    assert not file.exists()
    assert named("click element #2")[0] == "click without a name (button)"
    assert named("click element #3")[0] == "click element #3"
    assert named("click named control 'Go' in window 20")[1:] == ("Notes", "Ideas")
    backend._last_target = other  # another window was chosen, so the numbers mean nothing now
    assert named("click element #1") == ("click element #1", "Notes", "Ideas")
    backend._last_target = {"pid": 3, "window_id": 30}
    assert named("type 'a'") == ("type 'a'", "", "")
    screen.write_down(tmp_path, "s", "click element #1")
    assert _on_screen("click element #2", file) == ("click element #2", "", "")


def control(index: int, role: str, label: str, x: int, y: int, w: int, h: int, **more) -> dict:
    return {
        "element_index": index,
        "role": role,
        "label": label,
        "screenshot_frame": {"x": x, "y": y, "w": w, "h": h},
        "frame": {
            "x": 100 + 2 * x,
            "y": 50 + 2 * y,
            "w": 2 * w,
            "h": 2 * h,
        },  # a screen with twice the pixels
        **more,
    }


def look(*rows: dict, **more) -> dict:
    return {
        "elements": list(rows),
        "elements_complete": True,
        "truncated": False,
        "screenshot_width": 400,
        "screenshot_height": 300,
        "window_bounds": {"x": 100, "y": 50, "width": 800, "height": 600},
        "pid": 1,
        "window_id": 10,
        **more,
    }


SAVE = control(2, "AXButton", "Save", 10, 100, 80, 20, parent_index=1)
TOOLBAR = control(1, "AXGroup", "", 0, 90, 400, 40)


def test_a_position_gets_the_name_of_what_is_there():
    at = screen.at_point
    assert at(look(TOOLBAR, SAVE), 50, 110) == "Save (AXButton)"
    assert at(look(SAVE, control(3, "AXStaticText", "Save", 20, 102, 30, 10, parent_index=2)), 30, 105)
    assert at(look(control(3, "AXTextField", "", 10, 10, 90, 20)), 20, 20) == "without a name (AXTextField)"
    away = {**control(3, "AXButton", "Far down", 0, 0, 9, 9), "screenshot_frame": None}
    away["frame"] = {"x": 100, "y": 5000, "w": 50, "h": 20}  # scrolled away
    assert at(look(SAVE, away), 50, 110) == "Save (AXButton)"
    link = control(1, "AXLink", "Report", 0, 90, 400, 40)
    assert at(look(link, SAVE), 50, 110) == "Save (AXButton)"  # a button inside of a link
    assert at(look(link, SAVE), 200, 110) == "Report (AXLink)"


@pytest.mark.parametrize(
    "read",
    [
        look(TOOLBAR),  # nothing that can be pressed is known there
        look(SAVE, elements_complete=False),
        look(SAVE, truncated=True),
        look(SAVE, popups=[{"window_id": 11}]),
        look(SAVE, dialogs=[{"window_id": 11}]),
        look(SAVE, screenshot_frame_valid=False),
        look(SAVE, control(3, "AXButton", "Delete", 45, 105, 90, 30, parent_index=1)),  # half above it
        look(SAVE, control(3, "AXGroup", "", 45, 105, 90, 30)),  # a part of the page lies across it
        look(SAVE, {**SAVE, "element_index": 3, "label": "Delete"}),
        look(SAVE, control(3, "AXButton", "Delete", 0, 0, 400, 300)),  # not its parent, so maybe in front
        look(SAVE, control(3, "AXStaticText", "Delete", 40, 105, 30, 10, parent_index=2)),
        look(SAVE, {**control(3, "AXButton", "Delete", 0, 0, 9, 9), "screenshot_frame": None}),
    ],
)
def test_a_position_without_a_certain_name_has_none(read):
    assert screen.at_point(read, 50, 110) is None


def test_on_macos_the_numbers_show_that_the_list_is_complete(monkeypatch):
    counts = {"element_count": 1, "total_element_count": 1, "returned_element_count": 1}
    read = look(SAVE, elements_complete=False, **counts)
    monkeypatch.setattr(screen.sys, "platform", "linux")
    assert screen.at_point(read, 50, 110) is None
    monkeypatch.setattr(screen.sys, "platform", "darwin")
    assert screen.at_point(read, 50, 110) == "Save (AXButton)"
    for change in (
        {"total_element_count": 2},
        {"element_count": 2},
        {"truncated": True},
        {"truncated": None},
    ):
        assert screen.at_point({**read, **change}, 50, 110) is None
    assert screen.at_point(look(SAVE, elements_complete=False), 50, 110) is None


def test_the_practice_form_as_macos_describes_it(monkeypatch):
    monkeypatch.setattr(screen.sys, "platform", "darwin")
    places = {
        "Title (AXTextField)": (246, 238, 644, 52),
        "Person (AXTextField)": (246, 310, 644, 52),
        "Place (AXTextField)": (246, 382, 644, 52),
        "Note (AXTextField)": (246, 454, 644, 52),
        "Urgent (AXCheckBox)": (246, 526, 132, 36),
        "Save entry (AXButton)": (246, 582, 181, 52),
    }
    rows = [
        {"element_index": 0, "role": "AXWindow", "label": "JarvisBench", "depth": 0}
        | {"screenshot_frame": {"x": 0, "y": 0, "w": 1040, "h": 864}},
        {"element_index": 1, "role": "AXMenuBarItem", "label": "Apple", "depth": 1, "parent_index": 2},
        {"element_index": 2, "role": "AXMenuBar", "label": "", "depth": 0}
        | {"screenshot_frame": {"x": -1208, "y": -392, "w": 3024, "h": 66}},
    ]
    for name, (x, y, w, h) in places.items():
        label, role = name.rstrip(")").split(" (")
        rows.append(
            {"element_index": len(rows), "role": role, "label": label, "depth": 1, "parent_index": 0}
            | {"screenshot_frame": {"x": x, "y": y, "w": w, "h": h}}
        )
    counts = dict.fromkeys(("element_count", "total_element_count", "returned_element_count"), len(rows))
    bounds = {"x": 604, "y": 196, "width": 520, "height": 432}
    title = {"role": "AXStaticText", "label": "Title", "frame": {"x": 640, "y": 320, "w": 60, "h": 17}}
    read = look(*rows, elements_complete=False, window_bounds=bounds, observations=[title], **counts)
    read |= {"screenshot_width": 1040, "screenshot_height": 864}
    for name, (x, y, w, h) in places.items():
        assert screen.at_point(read, x + w // 2, y + h // 2) == name
    assert screen.at_point(read, 90, 260) is None  # the text in front of the field


def text(label: str, x: int, y: int, w: int, h: int) -> dict:
    """The driver lists texts apart, with their place on the screen only."""
    return {
        key: v
        for key, v in control(0, "AXStaticText", label, x, y, w, h).items()
        if key in ("role", "label", "frame")
    }


def test_texts_count_that_the_driver_lists_apart():
    window = {**text("Ideas", 0, 0, 400, 300), "role": "AXWindow"}
    at = lambda *texts: screen.at_point(look(SAVE, observations=[window, *texts]), 50, 110)  # noqa: E731
    assert at(text("Save", 20, 102, 40, 15), text("Delete", 200, 100, 60, 20)) == "Save (AXButton)"
    assert at(text("Save", 8, 98, 84, 24)) == "Save (AXButton)"  # its own text is a little larger
    assert at(text("Delete", 20, 102, 40, 15)) is None
    assert at(text("Save", 45, 102, 90, 15)) is None


def test_only_the_outside_of_the_window_is_refused():
    everywhere = control(3, "AXButton", "Save", -10, -10, 900, 900)
    assert screen.at_point(look(everywhere), 399, 299)
    for x, y in ((400, 10), (10, 300)):
        assert screen.at_point(look(everywhere), x, y) is None


@pytest.fixture
def form(monkeypatch, tmp_path):
    """Hermes with one window that holds a form. `steps(...)` gives what the gateway gets to know about each step."""
    seen = types.SimpleNamespace(
        read=look(
            control(0, "AXTextField", "Title", 10, 10, 200, 20),
            control(1, "AXTextField", "Note", 10, 40, 200, 20),
            control(2, "AXCheckBox", "Urgent", 10, 70, 200, 20),
            control(3, "AXButton", "Save", 10, 100, 80, 20),
            control(4, "AXButton", "Send", 100, 100, 80, 20),
        ),
        requests=[],
    )

    def call(tool, request):
        assert tool == "get_window_state"
        seen.requests.append(request)
        return {"structuredContent": seen.read, "isError": False}

    target = {"pid": 1, "window_id": 10}
    session = types.SimpleNamespace(
        call_tool=call, supports_input_value=lambda *_: False, _transport_generation=1
    )
    request = {**target, "session": "hermes-1", "max_elements": 200}
    seen.backend = types.SimpleNamespace(
        notebook=types.SimpleNamespace(target=target, elements=[]),
        _last_target=target,
        _session=session,
        _snapshot_read=(request, seen.read["window_bounds"]),
    )
    package = types.ModuleType("tools.computer_use")
    package.tool = types.SimpleNamespace(_backends={"s": seen.backend}, _scoped_sid=lambda name: name)
    windows = [{**target, "app": "Notes", "title": "Ideas"}]
    package.observation = types.SimpleNamespace(inventory=lambda *_: windows)
    monkeypatch.setitem(sys.modules, "tools", types.ModuleType("tools"))
    monkeypatch.setitem(sys.modules, "tools.computer_use", package)

    def steps(*wanted: str, new_call: bool = True) -> list[str]:
        if new_call:
            screen.remember(tmp_path.name, {})
        named = []
        for step in wanted:
            screen.write_down(tmp_path, "s", step)
            named.append(_on_screen(step, tmp_path / "screen.json")[0])
        return named

    seen.steps = steps
    return seen


def test_filling_a_form_by_position_needs_no_question(form):
    title, note, urgent = "click at (50, 20)", "click at (50, 50)", "click at (50, 80)"
    named = form.steps(title, "type 'Tea'", note, "type 'Green'", urgent)
    assert named == [
        "click Title (AXTextField)",
        "type 'Tea'",
        "click Note (AXTextField)",
        "type 'Green'",
        "click Urgent (AXCheckBox)",
    ]
    assert not any(screen_rules.needs_person(step, "Notes", "Ideas") for step in named)
    # A look under another name leaves the numbers valid that the model has.
    assert {request["session"] for request in form.requests} == {"hermes-1-look-1"}
    assert form.requests[0]["include_screenshot"] is True
    # In the driver a name belongs to one connection, and other conversations have theirs open as well.
    form.backend._session._transport_generation = 2
    form.steps(title)
    assert form.requests[-1]["session"] == "hermes-1-look-2"


def test_a_button_by_position_is_judged_by_its_name(form):
    save, send = "click at (50, 110)", "click at (150, 110)"
    assert form.steps(save) == ["click Save (AXButton)"]
    assert form.steps(send + " [FOREGROUND x]") == ["click Send (AXButton) [FOREGROUND x]"]
    assert screen_rules.needs_person("click Send (AXButton)", "Notes", "Ideas")
    # Only a plain click has a name. The others can open a menu or select more than one thing.
    for other in (
        "right_click at (50, 110)",
        "double_click at (50, 110)",
        "click at (50, 110) holding 'cmd'",
        "click at (50, 110) with the right button",
    ):
        assert form.steps(other) == [other] and screen_rules.needs_person(other, "Notes", "Ideas")


def test_a_later_position_can_mean_something_else_by_then(form):
    title, save, urgent = "click at (50, 20)", "click at (50, 110)", "click at (50, 80)"
    # Hermes asks about all steps before the first one runs. A button lies next to other buttons, so a small shift counts.
    assert form.steps(title, "type 'a'", save)[-1] == save
    for before in (save, urgent, "key 'return'", "type 'a\\n'", "scroll down x3", "click at (300, 200)"):
        assert form.steps(before, title)[-1] == title, before
    assert form.steps(save) == ["click Save (AXButton)"]
    assert form.steps(title, new_call=False) == [title]  # a program that goes on is still the same call


def test_without_a_sure_look_the_person_decides(form):
    save = "click at (50, 110)"
    form.read["window_bounds"] = {**form.read["window_bounds"], "x": 101}  # it moved since the picture
    form.backend._snapshot_read = (
        form.backend._snapshot_read[0],
        {"x": 100, "y": 50, "width": 800, "height": 600},
    )
    assert form.steps(save) == [save]
    form.backend._snapshot_read = None  # Hermes is different inside
    assert form.steps(save) == [save]


@pytest.mark.parametrize(
    ("step", "app", "window", "asks"),
    [
        ("click Search (textfield)", "Safari", "Start", False),
        ("click New Note (button)", "Notes", "", False),
        (
            "click Bookmarks (button) [FOREGROUND \u2014 briefly raises the window / changes focus]",
            "Safari",
            "",
            False,
        ),
        ("type 'google.com\\n'", "Safari", "Start", False),
        (
            "key 'return' [FOREGROUND \u2014 briefly raises the window / changes focus]",
            "Safari",
            "Start",
            False,
        ),
        ("scroll down x3", "Mail", "Inbox", False),
        ("focus 'Notes' (raise)", "Safari", "Start", False),
        ("type 'Hello'", "Messages", "Anna", False),
        ("key 'cmd+a'", "Mail", "New letter", False),
        ("click Send (button)", "Mail", "New letter", True),
        ("click Jetzt kaufen (button)", "Safari", "Shop", True),
        ("click named control 'L\u00f6schen' in window 3", "Finder", "Bilder", True),
        ("double_click Place order (button)", "Safari", "Shop", True),
        ("click without a name (button)", "Safari", "Start", True),
        ("click element #3", "Safari", "Start", True),
        ("click at (3, 4)", "Safari", "Start", True),
        ("key 'return'", "Messages", "Anna", True),
        ("key 'cmd+shift+d'", "Mail", "New letter", True),
        ("key 'return'", "Google Chrome", "WhatsApp Web", True),
        ("type 'Hello\\n'", "Slack", "general", True),
        ("key 'cmd+backspace'", "Finder", "Bilder", True),
        ("type 'ls'", "Terminal", "zsh", True),
        ("click Search (textfield)", "Systemeinstellungen", "", True),
        ("click Work (link)", "Google Chrome", "JARVIS", True),
        ("focus 'Safari' (raise)", "Google Chrome", "JARVIS", False),
        ("scroll down x3", "", "", False),
        ("click Posteingang (AXButton)", "Mail", "", False),
        ("click without a name (AXSearchField)", "Safari", "", False),
        ("key 'backspace'", "Notes", "", False),
        ("type 'a'", "", "", True),
        ("click Lo\u0308schen (AXButton)", "Notes", "", True),
        ("click OK (AXButton)", "Notes", "", True),
        ("click without a name (AXGroup)", "Safari", "", True),
        ("drag 3 \u2192 5", "Finder", "Bilder", True),
        ("key 'delete'", "Photos", "", True),
        ("key 'space'", "Mail", "New letter", True),
        ("something new", "Safari", "Start", True),
        # A button whose name is not known as harmless, in words that nobody thought of.
        ("click Launch the rocket (AXButton)", "Safari", "Start", True),
        ("click Backup now (AXButton)", "Safari", "Start", True),
        ("click Valider (AXMenuItem)", "Safari", "Compte", True),
        ("click named control 'Deploy' in window 3", "Safari", "Hosting", True),
        ("click named control 'Search' in window 3", "Safari", "Start", False),
        ("click Close (AXButton)", "Safari", "Start", False),
        ("click Close my account (AXButton)", "Safari", "Account", True),
        ("click Don\u2019t Save (AXButton)", "Pages", "Letter", True),
        ("click 9,99 \u20ac (AXButton)", "Music", "Store", True),
        ("click Weiter (AXButton)", "Safari", "Warenkorb", True),
        ("click Logs (AXLink)", "Safari", "Dashboard", False),
    ],
)
def test_only_serious_steps_on_the_screen_need_a_question(step, app, window, asks):
    assert screen_rules.needs_person(step, app, window) is asks


def test_both_sides_know_the_same_question():
    assert screen.QUESTION.split("\n")[0] == screen_rules.QUESTION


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
