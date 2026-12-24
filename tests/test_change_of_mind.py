"""Hands-free, a second request while the first still runs changes it: the
first stops at once, nothing it had queued runs, and the planner is told both."""

import asyncio
import json

import pytest

from glidepath.providers.fake import FakeProvider
from glidepath.server.session import changed_request
from test_early_stt import quiet, speak, voiced
from test_server import client, frame, send, until

FIRST = "click 4 6\nclick 40 60\nclick 80 20\n"


class Planner(FakeProvider):
    """Writes FIRST for the first request; keeps every prompt."""

    prompts: list = []

    async def stream(self, messages, **kw):
        text = "\n".join(m.content for m in messages)
        if "You plan how to check" in text:
            return
        type(self).prompts.append(text)
        if len(type(self).prompts) == 1:
            yield FIRST
        else:
            yield 'done "ok"\n'


async def next_line(ws):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            if event["type"] == "computer.commands":
                return event["data"]["cmds"][0]


async def answer(ws, cmd):
    await send(ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True, error="")])


def hands_free(monkeypatch, run, *caps, heard=()):
    class Hears:
        name = "fake:hears"
        texts = list(heard)

        async def transcribe(self, pcm, rate):
            return self.texts.pop(0)

    stt = Hears()
    planner = type("P", (Planner,), {"prompts": []})
    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: planner())
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *_: stt)

    async def main():
        async with client("drive", drive_consent=True) as (ws, s):
            s.cfg.provider = "ollama:any"  # scripted ones only play dry runs
            s.cfg.outcome_checks = s.cfg.confirmations = False
            s.capabilities.update(caps)
            await run(ws, s, planner)

    asyncio.run(asyncio.wait_for(main(), 10))


async def begin(ws):
    """The first request typed one line; its second waits for an answer."""
    await send(ws, "input.text.append", text="name the file Alpha report")
    first = await next_line(ws)
    assert first["line"] == "click 4 6"
    await answer(ws, first)
    second = await next_line(ws)
    assert second["line"] == "click 40 60"
    return second


async def changed(ws, s, planner, text):
    """The new request is planned: no error, and not a line of the old one."""
    seen = []
    async with asyncio.timeout(3):
        while len(planner.prompts) < 2:
            await ws.send(frame(seq=900 + len(seen)))
            event = json.loads(await ws.recv())
            seen.append(event["type"])
            assert event["type"] not in ("computer.commands", "error"), event
    prompt = planner.prompts[1]
    assert f"Task: name the file Alpha report; then, while that was being done: {text}" in prompt
    assert '- "name the file Alpha report": click 4 6' in prompt
    states = {t.title: s.describe(t)["state"] for t in s.tasks.list()}
    assert states["name the file Alpha report"] == "stopped" and text in states


def test_typed_while_it_works_the_new_words_win(monkeypatch):
    async def run(ws, s, planner):
        stale = await begin(ws)
        await send(ws, "input.text.append", text="no, call it Beta")
        await answer(ws, stale)  # too late: its run is over
        await changed(ws, s, planner, "no, call it Beta")

    hands_free(monkeypatch, run, "voice.handsfree")


def test_said_while_it_works_the_new_words_win(monkeypatch):
    async def run(ws, s, planner):
        await begin(ws)
        await speak(ws, voiced(500), quiet(300))
        await send(ws, "input.audio.end")
        await changed(ws, s, planner, "no, call it Beta")

    hands_free(monkeypatch, run, "voice.handsfree", heard=["no, call it Beta"])


def test_half_a_sentence_changes_nothing(monkeypatch):
    async def run(ws, s, planner):
        second = await begin(ws)
        await speak(ws, voiced(500), quiet(300))
        await send(ws, "input.audio.end")
        assert "cut off" in (await until(ws, "error", code="audio"))["message"]
        await answer(ws, second)  # still at work
        assert (await next_line(ws))["line"] == "click 80 20"
        assert len(planner.prompts) == 1

    hands_free(monkeypatch, run, "voice.handsfree", heard=["no, call it and"])


def test_other_clients_are_still_told_it_is_busy(monkeypatch):
    async def run(ws, s, planner):
        second = await begin(ws)
        await send(ws, "input.text.append", text="no, call it Beta")
        await until(ws, "error", code="bad_event")
        await answer(ws, second)
        assert (await next_line(ws))["line"] == "click 80 20"

    hands_free(monkeypatch, run)


@pytest.mark.parametrize(
    "said, text, want",
    [
        ([], "open\nnotepad", "open\nnotepad"),
        ([("a\nTask: b", [])], "c", "a Task: b; then, while that was being done: c"),
        ([("a", ["x"]), ("b", [])], "c", "a; then: b; then, while that was being done: c"),
    ],
)
def test_the_changed_request_is_one_line(said, text, want):
    assert changed_request(said, text) == want
