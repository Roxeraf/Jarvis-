import asyncio
import json

from .conftest import DONE


async def collect(harness, path: str, stop: str, name: str = "all") -> list[dict]:
    """Read the event stream through the real ASGI route until an event of kind ``stop`` arrives."""
    found: list[dict] = []
    finished = asyncio.Event()

    async def receive():
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        for line in message.get("body", b"").decode().splitlines():
            if line.startswith("data: "):
                found.append(json.loads(line[6:]))
                if found[-1]["kind"] == stop:
                    finished.set()

    from .conftest import TOKENS

    path, _, query = path.partition("?")
    scope = {
        "type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
        "headers": [(b"host", b"localhost:8787"), (b"authorization", f"Bearer {TOKENS[name]}".encode())],
        "http_version": "1.1", "scheme": "http", "server": ("localhost", 8787), "client": ("127.0.0.1", 1),
    }  # fmt: skip
    await asyncio.wait_for(harness.app(scope, receive, send), 20)
    return found


async def test_reconnecting_client_misses_nothing(harness):
    job = await harness.job("[sim:slow=0.5]")
    live = await collect(harness, "/api/v1/events?after=0", "job.testing")
    cursor = live[2]["id"]
    # The client is gone while the job finishes.
    await harness.until(f"/jobs/{job['id']}", DONE)
    replay = await collect(harness, f"/api/v1/events?after={cursor}", "job.succeeded")
    ids = [e["id"] for e in replay if e["id"]]
    assert ids == sorted(set(ids)) and ids[0] > cursor
    stored = harness.jarvis.store.events_after(cursor, ["private", "business"])
    until = next(i for i, e in enumerate(stored) if e["kind"] == "job.succeeded")
    assert ids[: until + 1] == [e["id"] for e in stored[: until + 1]]


async def test_events_stay_in_their_context(harness):
    job = await harness.job()
    await harness.until(f"/jobs/{job['id']}", DONE)
    await harness.conversation("business", title="mine")
    seen = await collect(harness, "/api/v1/events?after=0", "conversation.created", name="biz")
    assert {e["context"] for e in seen} == {"business"}
