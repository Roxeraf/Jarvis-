import stat
import tomllib

import httpx
import pytest

import jarvis.cli
from jarvis.cli import main
from jarvis.config import hash_token, load

from .conftest import make_repo


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))

    def run(*args: str) -> str:
        monkeypatch.setattr("sys.argv", ["jarvis", *args])
        try:
            main()
        except SystemExit as stop:
            assert not stop.code, stop.code
        return capsys.readouterr().out

    return run


def test_init_project_and_client(cli, tmp_path):
    out = cli("init")
    home = tmp_path / "home"
    token = next(line.strip() for line in out.splitlines() if line.startswith("  "))
    for file in ("config.toml", "secrets.toml"):
        assert stat.S_IMODE((home / file).stat().st_mode) == 0o600
    assert token not in (home / "config.toml").read_text() + (home / "secrets.toml").read_text()
    config = load()
    assert config.client_for_token(token).contexts == {"private", "business"}
    keys = tomllib.loads((home / "secrets.toml").read_text())
    assert len(set(keys.values())) == 4 and not config.enable_simulated

    repo = make_repo(tmp_path / 'odd "name"')
    cli(
        "project",
        "add",
        str(repo),
        "--context",
        "business",
        "--test",
        '["npm", "test"]',
        "--reviewer",
        "codex",
    )
    project = load().projects["odd-name"]
    assert (project.repo, project.context, project.approval) == (repo, "business", "ask")
    assert list(project.test_command) == ["npm", "test"]

    out = cli("client", "add", "phone", "--context", "private")
    phone = next(line.strip() for line in out.splitlines() if line.startswith("  "))
    assert load().client_for_token(phone).contexts == {"private"}
    assert hash_token(phone) in (home / "config.toml").read_text()


def test_mistakes_change_nothing(cli, tmp_path):
    cli("init")
    before = (tmp_path / "home" / "config.toml").read_text()
    (tmp_path / "empty").mkdir()
    for args in (
        ("init",),
        ("project", "add", str(tmp_path / "empty"), "--context", "private"),
        ("project", "add", str(make_repo(tmp_path / "repo")), "--context", "nowhere"),
        ("client", "add", "web"),
    ):
        with pytest.raises(AssertionError):
            cli(*args)
    assert (tmp_path / "home" / "config.toml").read_text() == before


def test_the_business_context_gets_no_login(cli, tmp_path):
    cli("init")
    contexts = load(tmp_path / "home").contexts
    assert contexts["business"].locked and not contexts["private"].locked
    for command in ("model", "auth", "login"):
        with pytest.raises(AssertionError, match="locked"):
            cli("hermes", "business", command)


def test_setup_prepares_a_hermes_that_keeps_packages_per_home(cli, tmp_path, monkeypatch):
    programs = tmp_path / "programs"
    programs.mkdir()
    hermes = programs / "hermes"
    hermes.write_text(
        "#!/bin/sh\n"
        'if [ "$1 $2" = "pm repair" ]; then mkdir -p "$HERMES_HOME"; echo x >> "$HERMES_HOME/repaired"; exit 0; fi\n'
        '[ -e "$HERMES_HOME/repaired" ] || { echo "Run: hermes pm repair" >&2; exit 1; }\n'
        '[ "$1" != --version ] || echo "Hermes Agent v1.1.2"\n'
    )
    hermes.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:/usr/bin:/bin")
    monkeypatch.setenv("JARVIS_CHROMIUM", "/bin/sh")  # nothing is downloaded
    cli("init")
    cli("hermes", "setup")
    cli("hermes", "setup", "--force")
    for context in load().contexts.values():
        assert (context.hermes_home / "repaired").read_text() == "x\n"


def test_a_changed_browser_download_is_not_installed(tmp_path, monkeypatch, capsys):
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"something else"))
    )
    monkeypatch.setattr(jarvis.cli.httpx, "stream", client.stream)
    assert "not the expected file" in jarvis.cli._install_shell(tmp_path)
    assert list((tmp_path / "browser").iterdir()) == []
