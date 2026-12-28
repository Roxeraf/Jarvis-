import pytest

from jarvis.config import ConfigError, load

from .conftest import DONE, ORIGIN, TOKENS, write_config


async def test_everything_needs_a_token(harness):
    async with harness.client() as nobody, harness.client(token="wrong-token-0123456789") as wrong:
        for path in (
            "/me",
            "/status",
            "/projects",
            "/jobs",
            "/conversations",
            "/approvals",
            "/events",
            "/evidence/x",
        ):
            assert (await nobody.get(f"/api/v1{path}")).status_code == 401, path
            assert (await wrong.get(f"/api/v1{path}")).status_code == 401, path
        assert (await nobody.get("/api/v1/hermes/projects")).status_code == 401
    # Client tokens and Hermes tool tokens are not interchangeable.
    assert (await harness.http.get("/api/v1/hermes/projects")).status_code == 401
    async with harness.client(token="tool-private") as tool:
        assert (await tool.get("/api/v1/projects")).status_code == 401


async def test_contexts_are_separated(harness):
    cid = await harness.conversation("private")
    job = await harness.job()
    done = await harness.until(f"/jobs/{job['id']}", DONE)
    async with harness.client("biz") as biz:
        assert [c["name"] for c in (await biz.get("/api/v1/me")).json()["contexts"]] == ["business"]
        assert [p["slug"] for p in (await biz.get("/api/v1/projects")).json()] == ["untested"]
        assert (await biz.get("/api/v1/jobs")).json() == []
        assert (await biz.get("/api/v1/conversations")).json() == []
        assert set((await biz.get("/api/v1/status")).json()["hermes"]) == {"business"}
        for path in (f"/conversations/{cid}", f"/jobs/{job['id']}", f"/evidence/{done['evidence'][0]['id']}"):
            assert (await biz.get(f"/api/v1{path}")).status_code == 404
        assert (await biz.post(f"/api/v1/jobs/{job['id']}/cancel")).status_code == 404
        body = {"project": "demo", "title": "x", "instructions": "y", "key": "key-00000009"}
        assert (await biz.post("/api/v1/jobs", json=body)).status_code == 404
    async with harness.client(token="tool-business") as tool:
        names = [p["slug"] for p in (await tool.get("/api/v1/hermes/projects")).json()["projects"]]
        assert names == ["untested"]
        assert (await tool.get(f"/api/v1/hermes/jobs/{job['id']}")).status_code == 404
    # A conversation of one context cannot carry a job of another.
    await harness.post(
        "/jobs", 409, project="untested", title="x", instructions="y", key="key-00000010", conversation_id=cid
    )


async def test_browser_login_and_cross_site_requests(harness):
    async with harness.client() as web:
        body = {"token": TOKENS["all"]}
        assert (await web.post("/api/v1/login", json=body)).status_code == 403
        evil = await web.post("/api/v1/login", json=body, headers={"Origin": "https://evil.example"})
        assert evil.status_code == 403
        good = await web.post("/api/v1/login", json=body, headers={"Origin": ORIGIN})
        assert good.status_code == 200
        cookie = good.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and TOKENS["all"] not in cookie
        assert (await web.get("/api/v1/me")).json()["client"] == "all"
        new = {"context": "private"}
        assert (await web.post("/api/v1/conversations", json=new)).status_code == 403
        ok = await web.post("/api/v1/conversations", json=new, headers={"Origin": ORIGIN})
        assert ok.status_code == 201
        await web.post("/api/v1/logout", headers={"Origin": ORIGIN})
        assert (await web.get("/api/v1/me")).status_code == 401


async def test_foreign_host_names_are_refused(harness):
    answer = await harness.http.get("/api/v1/me", headers={"Host": "evil.example"})
    assert answer.status_code == 400


async def test_responses_carry_no_secrets(harness):
    job = await harness.job()
    await harness.until(f"/jobs/{job['id']}", DONE)
    text = ""
    for path in ("/me", "/status", "/projects", "/jobs", f"/jobs/{job['id']}", "/conversations"):
        text += (await harness.http.get(f"/api/v1{path}")).text
    for secret in (
        "key-private",
        "tool-private",
        "key-business",
        "tool-business",
        TOKENS["biz"],
        str(harness.home),
    ):
        assert secret not in text


async def test_workers_and_tests_get_a_clean_environment(harness, monkeypatch):
    from jarvis.process import clean_env

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("GH_TOKEN", "secret")
    env = clean_env()
    assert "PATH" in env and not {"ANTHROPIC_API_KEY", "GH_TOKEN"} & env.keys()


def test_configuration_fails_closed(tmp_path):
    home = tmp_path / "home"
    for extra, words in [
        ('[server]\nhost = "0.0.0.0"', "allow_remote"),
        ('[projects.x]\ncontext = "nope"\nrepo = "/tmp"', "unknown context"),
        ('[projects.x]\ncontext = "private"\nrepo = "/tmp"\ntest_command = "npm test"', "list of arguments"),
        ('[clients.x]\ntoken_sha256 = "a"\ncontexts = ["nope"]', "unknown contexts"),
        ('[contexts.copy]\nhermes_url = "http://hermes-private"', "hermes_key_copy"),
    ]:
        write_config(home, tmp_path / "repo", extra)
        with pytest.raises(ConfigError, match=words):
            load(home)
