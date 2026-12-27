import asyncio

import msgpack
import pytest
from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.http11 import Response

from jarvis.app import Jarvis
from jarvis.config import VoiceConfig
from jarvis.voice.base import Closed, ReplyDone, Started, TurnCommitted, VoiceError
from jarvis.voice.fish import FishDuplexProvider, split_text
from jarvis.voice.mock import MockVoiceProvider
from jarvis.voice.session import VoiceSession, decision, speakable

from .conftest import DONE


class Call:
    def __init__(self, harness, cid: str, **mock):
        self.providers: list[MockVoiceProvider] = []
        self.sent: list = []
        jarvis = harness.jarvis

        def factory():
            self.providers.append(MockVoiceProvider(**mock))
            return self.providers[-1]

        async def send(item):
            self.sent.append(item)

        self.session = VoiceSession(
            store=jarvis.store, chat=jarvis.chat, engine=jarvis.engine, conversation=jarvis.store.conversation(cid),
            client="phone", language="de", provider_factory=factory, send=send, reconnect_delays=(0.05, 0.05),
        )  # fmt: skip
        self.task = asyncio.create_task(self.session.run())

    @property
    def voice(self) -> MockVoiceProvider:
        return self.providers[-1]

    async def until(self, check, limit: float = 10):
        async with asyncio.timeout(limit):
            while not (found := check()):
                await asyncio.sleep(0.02)
        return found

    async def ready(self, count: int = 1) -> "Call":
        await self.until(lambda: len([s for s in self.sent if s.get("type") == "started"]) >= count)
        return self

    async def hang_up(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


async def test_german_turn_gets_a_spoken_answer(harness):
    cid = await harness.conversation()
    call = await Call(harness, cid).ready()
    call.voice.say("Wie ist der Stand?", turn_id="t1")
    call.voice.say("Wie ist der Stand?", turn_id="t1")  # a repeated event is the same turn
    call.voice.say("Nicht für dich", aside=True)
    await call.until(lambda: call.voice.spoken)
    await asyncio.sleep(0.2)
    assert [text for _, text in call.voice.spoken] == ["Echo: Wie ist der Stand?"]
    assert len(harness.hermes.requests) == 1
    assert "spoken conversation" in harness.hermes.requests[0]["instructions"]
    message = (await harness.get(f"/conversations/{cid}"))["messages"][0]
    assert message["source"] == "voice" and message["heard_text"] == "Echo: Wie ist der Stand?"
    await call.hang_up()


async def test_hanging_up_keeps_the_job(harness):
    async def brain(body, run):
        if "job report" in body["input"]:
            return "Fertig.\nVERDICT: ACCEPT"
        if "Datei" not in body["input"]:
            return "Bitte sag bestätigen oder ablehnen."
        async with harness.client(token="tool-private") as tool:
            job = {"session_id": body["session_id"], "project": "demo", "title": "Neue Datei"}
            await tool.post("/api/v1/hermes/jobs", json={**job, "instructions": "[sim:slow=1]"})
        return "Ich habe einen Auftrag vorbereitet."

    harness.hermes.brain = brain
    cid = await harness.conversation()
    call = await Call(harness, cid).ready()
    call.voice.say("Leg eine neue Datei an")
    await call.until(lambda: len(call.voice.spoken) == 2)
    assert any("Freigabe nötig. Neue Datei" in text for _, text in call.voice.spoken)
    call.voice.say("Ja.")  # not explicit enough, so it is an ordinary message
    await asyncio.sleep(0.3)
    assert len(await harness.get("/approvals")) == 1
    call.voice.say("Ja, bestätigen.")
    await call.until(lambda: call.voice.spoken[-1][1] == "Freigegeben.")
    (job, *_) = [j for j in await harness.get("/jobs") if j["instructions"] == "[sim:slow=1]"][::-1]
    await harness.until(f"/jobs/{job['id']}", ("implementing",))
    await call.hang_up()
    assert (await harness.until(f"/jobs/{job['id']}", DONE))["state"] == "succeeded"


async def test_unheard_approval_cannot_be_confirmed(harness):
    cid = await harness.conversation()
    call = await Call(harness, cid, auto_finish=False).ready()
    project = harness.jarvis.config.projects["demo"]
    job, _ = harness.jarvis.engine.submit(
        project, title="Löschen", instructions="x", source="hermes", dedupe_key="k", conversation_id=cid,
        authorized=False,
    )  # fmt: skip
    (reply_id, _) = await call.until(lambda: call.voice.spoken and call.voice.spoken[0])
    call.voice.interrupt(reply_id, "Freigabe")
    call.voice.say("Bestätigen")
    await asyncio.sleep(0.3)
    assert harness.jarvis.store.job(job["id"])["state"] == "awaiting_approval"
    await call.hang_up()


async def test_interruption_stops_speech_only(harness):
    cid = await harness.conversation()
    job = await harness.job("[sim:slow=1]", conversation_id=cid)
    call = await Call(harness, cid, auto_finish=False).ready()
    call.voice.say("Erzähl mir viel")
    (reply_id, _) = await call.until(lambda: call.voice.spoken and call.voice.spoken[0])
    call.voice.interrupt(reply_id, "Echo: Erz")
    await call.until(lambda: [s for s in call.sent if s.get("type") == "spoken"])
    voice = [m for m in (await harness.get(f"/conversations/{cid}"))["messages"] if m["source"] == "voice"]
    assert voice[0]["heard_text"] == "Echo: Erz" and voice[0]["reply"] == "Echo: Erzähl mir viel"
    assert (await harness.until(f"/jobs/{job['id']}", DONE))["state"] == "succeeded"
    await call.hang_up()


async def test_lost_connection_is_replaced(harness):
    cid = await harness.conversation()
    call = await Call(harness, cid).ready()
    call.voice.push(Closed("restarting", True))
    await call.ready(2)
    call.voice.say("Bist du da?")
    await call.until(lambda: call.voice.spoken)
    assert len(call.providers) == 2 and call.providers[0].spoken == []
    call.voice.push(Closed("limit", False))
    await asyncio.wait_for(call.task, 5)
    assert call.sent[-1] == {"type": "ended", "reason": "limit"}


def test_only_explicit_words_decide():
    for text in (
        "Bestätigen",
        "Ja, bestätigen!",
        "Ich bestätige das.",
        "Genehmigt",
        "ok, confirm",
        "Approve it please",
    ):
        assert decision(text) is True, text
    for text in ("Ablehnen.", "Nein, ablehnen", "Ich lehne das ab", "Reject it"):
        assert decision(text) is False, text
    for text in ("Ja", "Nein, nicht bestätigen", "Bestätigen, aber erst morgen", "Was soll ich bestätigen?",
                 "Nein, bestätigen", "Ich will das nicht genehmigen", "Bestätigen oder ablehnen"):  # fmt: skip
        assert decision(text) is None, text


def test_speakable_text():
    text = "**Fertig**: siehe [PR](https://x.y/z) `a1b2c3d4e5f60718`\n- eins\n```py\ncode\n```"
    assert speakable(text) == "Fertig: siehe PR a1b2c3d eins"


class FakeFish:
    """A local server that follows the documented Fish Duplex protocol and rejects anything else."""

    def __init__(self):
        self.received: list[dict] = []
        self.auth = ""
        self.refuse: int | None = None
        self.close_code = 1000

    def gate(self, connection, request):
        self.auth = request.headers.get("Authorization", "")
        if self.refuse:
            return Response(self.refuse, "refused", Headers({"Retry-After": "7"}), b"")
        return None

    async def talk(self, socket):
        seq = 0

        async def send(name, **fields):
            nonlocal seq
            await socket.send(msgpack.packb({"seq": seq, "type": name, **fields}, use_bin_type=True))
            seq += 1

        async for frame in socket:
            assert isinstance(frame, bytes), "every frame must be binary"
            message = msgpack.unpackb(frame, raw=False)
            self.received.append(message)
            kind = message["type"]
            if len(self.received) == 1:
                assert kind == "session.start" and message["audio"]["encoding"] == "pcm_s16le"
                await send(
                    "session.started",
                    session_id="s-1",
                    audio={"sample_rate": 24000, "output_sample_rate": 24000},
                )
            elif kind == "audio":
                assert isinstance(message["data"], bytes)
                await send("audio", data=b"\0\0" * 480)
                await send("turn.interim", turn_id="t1", text="Guten")
                await send("turn.eager", eager_id="e1", turn_id="t1", text="Guten", agent={})
                await send("turn.resumed", eager_id="e1")
                await send("some.future.event", x=1)
                await send("turn.committed", turn_id="t1", text="Guten Tag", kind="turn", agent={})
            elif kind == "reply.text" and message.get("last"):
                text = "".join(m["text"] for m in self.received if m["type"] == "reply.text")
                await send("reply.done", reply_id=message["reply_id"], status="completed", heard_text=text)
                await socket.close(self.close_code)


@pytest.fixture
async def fish():
    fake = FakeFish()
    async with serve(fake.talk, "127.0.0.1", 0, process_request=fake.gate) as server:
        port = server.sockets[0].getsockname()[1]
        fake.config = VoiceConfig(
            provider="fish", spending_authorized=True, url=f"ws://127.0.0.1:{port}/v1/duplex/converse"
        )
        yield fake


async def test_fish_protocol(fish):
    provider = FishDuplexProvider(fish.config, "secret", ("JARVIS",))
    assert await provider.connect() == Started("s-1", 24000, 24000)
    assert fish.auth == "Bearer secret"
    assert fish.received[0]["language"] == "de" and fish.received[0]["keyterms"] == ["JARVIS"]
    await provider.send_audio(b"\1\0" * 480)
    seen = []
    async for event in provider.events():
        seen.append(event)
        if isinstance(event, TurnCommitted):
            await provider.speak("r-1", "Hallo Ada")
    names = [type(e).__name__ for e in seen]
    assert names == ["Audio", "Interim", "TurnCommitted", "ReplyDone", "Closed"]
    assert seen[3] == ReplyDone("r-1", "Hallo Ada", True) and seen[4].retryable is False


async def test_fish_close_codes_and_refusals(fish):
    fish.close_code = 1012
    provider = FishDuplexProvider(fish.config, "secret")
    await provider.connect()
    await provider.speak("r-1", "x")
    assert [e async for e in provider.events()][-1].retryable is True
    for status, retryable in ((401, False), (402, False), (429, True)):
        fish.refuse = status
        with pytest.raises(VoiceError) as caught:
            await FishDuplexProvider(fish.config, "secret").connect()
        assert caught.value.retryable is retryable and caught.value.retry_after == 7


def test_long_text_is_split_by_bytes():
    parts = split_text("ä" * 5000)
    assert "".join(parts) == "ä" * 5000 and all(len(p.encode()) <= 4000 for p in parts)


async def test_no_paid_call_without_permission(harness):
    text = (harness.home / "config.toml").read_text().replace('provider = "mock"', 'provider = "fish"')
    (harness.home / "config.toml").write_text(text)
    from jarvis.config import load

    async def refused(words):
        jarvis = Jarvis(load(harness.home), clients=harness.jarvis.clients)
        with pytest.raises(VoiceError, match=words):
            jarvis.voice_provider()
        jarvis.store.close()

    await refused("no fish_api_key")
    with (harness.home / "secrets.toml").open("a") as file:
        file.write('fish_api_key = "x"\n')
    await refused("spending_authorized")
