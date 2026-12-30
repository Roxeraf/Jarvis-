"""The background service, with a stand-in for launchd."""

import plistlib
import socket
import subprocess
from types import SimpleNamespace

import pytest

from jarvis import service
from jarvis.cli import main
from jarvis.config import ConfigError, load


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac whose launchd only notes what it is told. A loaded service answers at the port of JARVIS."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / ".jarvis"))
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:relative:/not/there:/usr/bin")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setattr("sys.argv", ["jarvis", "init"])
    main()
    state = SimpleNamespace(loaded=False, by_hand=False, calls=[], refuse="", config=load())

    def launchctl(*args):
        state.calls.append(args[0])
        code, out = 0, ""
        if args[0] == "print":
            code, out = (0, "\tpid = 4711\n") if state.loaded else (113, "")
        elif args[0] == "bootout":
            state.loaded = False
        elif args[0] == "bootstrap":
            assert args[1].startswith("gui/")
            assert plistlib.loads(service.path(state.config).read_bytes())["RunAtLoad"]
            code = 5 if state.refuse else 0
            state.loaded = not state.refuse
        return subprocess.CompletedProcess(args, code, out, state.refuse)

    monkeypatch.setattr(service.sys, "platform", "darwin")
    monkeypatch.setattr(service, "_launchctl", launchctl)
    monkeypatch.setattr(service, "running", lambda _: state.loaded or state.by_hand)
    return state


def test_install_restart_and_remove(mac, monkeypatch, capsys):
    def run(action):
        monkeypatch.setattr("sys.argv", ["jarvis", "service", action])
        main()
        return capsys.readouterr().out

    assert "not installed" in run("status")
    run("install")
    assert "bootout" not in mac.calls
    assert "running (process 4711)" in run("status")
    run("install")  # after an update
    assert mac.calls.index("bootout") < len(mac.calls) - mac.calls[::-1].index("bootstrap")
    assert mac.loaded
    run("remove")
    assert not mac.loaded
    assert not service.path(mac.config).exists()


def test_the_file_names_this_installation_and_holds_no_keys(mac, tmp_path):
    service.install(mac.config)
    text = service.path(mac.config).read_text()
    assert "sk-secret" not in text
    found = plistlib.loads(text.encode())
    assert found["Label"] == "local.jarvis"
    assert found["ProgramArguments"][1:] == ["-m", "jarvis.cli", "up"]
    assert found["KeepAlive"] is True
    assert found["EnvironmentVariables"]["PATH"] == f"{tmp_path}:/usr/bin"
    assert found["EnvironmentVariables"]["JARVIS_HOME"] == str(mac.config.home)


def test_a_jarvis_started_by_hand_is_left_alone(mac):
    mac.by_hand = True
    with pytest.raises(ConfigError, match="already running outside"):
        service.install(mac.config)
    assert not service.path(mac.config).exists()


def test_a_refusal_of_launchd_is_reported(mac):
    mac.refuse = "Input/output error"
    with pytest.raises(ConfigError, match="Input/output error"):
        service.install(mac.config)


def test_there_is_no_service_on_other_systems(mac, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "linux")
    with pytest.raises(ConfigError, match="only on macOS"):
        service.install(mac.config)


def test_up_does_not_start_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    with socket.create_server(("127.0.0.1", 0)) as other:
        monkeypatch.setattr("sys.argv", ["jarvis", "init", "--port", str(other.getsockname()[1])])
        main()
        monkeypatch.setattr("subprocess.Popen", lambda *_, **__: pytest.fail("started a second one"))
        monkeypatch.setattr("sys.argv", ["jarvis", "up"])
        with pytest.raises(SystemExit, match="already runs"):
            main()
