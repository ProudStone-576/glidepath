"""Never act on speech that ends mid-thought ("send the report to")."""

import array
import asyncio
import json
import math
from types import SimpleNamespace

import pytest

from glidepath.audio import FakeSTT, VoicePipeline, write_wav
from glidepath.audio.sources import wav_chunks
from glidepath.audio.utterance import cut_off
from glidepath.config import Config
from glidepath.decide.fake import FakeDecider
from glidepath.server.session import HEADER, Session

from test_server import frame

RATE = 16000


@pytest.mark.parametrize(
    "text, mark",
    [
        ("send the report to", "to"),
        ("open Notepad and", "and"),
        ("search youtube for", "for"),
        ("type hello to the", "the"),
        ("tell Sam that I will be late because", "because"),
        ("reply to Mom,", ","),
        ("write down the following:", ":"),
        ("search for cats...", "..."),
        ("envía el mensaje a Sam y", "y"),
        ("ouvre le dossier de", "de"),
        ("Delete.", "delete"),
        ("please open", "open"),
    ],
)
def test_a_transcript_that_ends_mid_thought_is_cut_off(text, mark):
    assert cut_off(text) == mark


@pytest.mark.parametrize(
    "text",
    [
        "turn the volume up",
        "copy that",
        "delete it",
        "switch it off",
        "log in",
        "scroll down a lot",
        "send the report to Dana",
        "open notepad and type hello",
        "search youtube for tame impala",
        "what's on my screen?",
        "stop.",
        "[BLANK_AUDIO]",
        "",
    ],
)
def test_a_complete_request_is_not(text):
    assert cut_off(text) is None


def _push_to_talk(monkeypatch, heard: str):
    async def run():
        events = []

        async def transcribe(pcm, rate):
            return heard

        async def send(raw):
            events.append(json.loads(raw))

        monkeypatch.setattr("glidepath.server.session.make_stt", lambda *_: SimpleNamespace(transcribe=transcribe))
        session = Session(Config(provider="fake", decider="fake", stt="fake"), ws=SimpleNamespace(send=send))
        started = []
        real_start = session.start

        async def start(text, **kw):
            started.append(text)
            return await real_start(text, **kw)

        session.start = start
        try:
            await session.receive(frame())
            await session.receive(HEADER.pack(2, 0.6, 1) + b"\x00\x20" * 2400)  # loud enough to transcribe
            await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
            await session.phrases[0]
            return started, events
        finally:
            await session.close()

    return asyncio.run(asyncio.wait_for(run(), 5))


def test_push_to_talk_starts_nothing_from_a_cut_off_request(monkeypatch):
    started, events = _push_to_talk(monkeypatch, "send the report to")
    assert started == []
    errors = [e["data"]["message"] for e in events if e["type"] == "error"]
    assert errors and "cut off" in errors[0] and '"to"' in errors[0]


def test_push_to_talk_still_starts_a_complete_request(monkeypatch):
    started, _ = _push_to_talk(monkeypatch, "send the report to Dana")
    assert started == ["send the report to Dana"]


def _speech(tmp_path, seconds):
    def tone(s):
        return array.array("h", (int(8000 * math.sin(2 * math.pi * 220 * i / RATE)) for i in range(int(s * RATE))))

    path = tmp_path / "speech.wav"
    pcm = array.array("h", [0] * int(0.3 * RATE)) + tone(seconds) + array.array("h", [0] * int(0.8 * RATE))
    write_wav(path, pcm.tobytes(), RATE)
    return path


def test_continuous_listening_starts_nothing_from_a_cut_off_utterance(tmp_path):
    intents, finals = [], []
    pipe = VoicePipeline(
        FakeSTT("send the report to"),
        FakeDecider({"addressed_to_agent": 0.95, "intent_complete": 0.95}),
        partial_every_s=0.3,
        on_intent=intents.append,
        on_final=finals.append,
    )
    events = asyncio.run(pipe.run(wav_chunks(_speech(tmp_path, 2.0), realtime=True, chunk_ms=30)))
    assert intents == [] and finals == []
    assert [e.kind for e in events][-1] == "cut_off"


def test_continuous_listening_never_acts_early_on_a_partial_that_ends_mid_thought(tmp_path):
    """Partials grow word by word: "open notepad and" must not fire, the whole
    request may."""
    intents = []
    pipe = VoicePipeline(
        FakeSTT("open notepad and type hello"),
        FakeDecider({"addressed_to_agent": 0.95, "intent_complete": 0.95}),
        partial_every_s=0.3,
        on_intent=intents.append,
    )
    asyncio.run(pipe.run(wav_chunks(_speech(tmp_path, 2.5), realtime=True, chunk_ms=30)))
    assert intents and all(cut_off(text) is None for text in intents)


def test_no_request_of_the_offline_suite_reads_as_cut_off():
    """False positives: every one of the 100 benchmark requests is complete."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "offline"))
    from tasks import TASKS

    assert [t.text for t in TASKS if cut_off(t.text)] == []
