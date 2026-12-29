"""Hands-free, phrases follow each other faster than a speech model on this
computer works them out: none is lost, they keep their order, and "stop" does
not queue behind the others."""

import asyncio

from test_early_stt import quiet, speak, voiced
from test_server import client, frame, send, until


def hear(monkeypatch, run, *texts, early="off", caps=("voice.handsfree",)):
    """`gates[i]` opens when phrase i has been worked out."""

    class Slow:
        name = "fake:slow"

        def __init__(self):
            self.calls, self.gates = 0, [asyncio.Event() for _ in texts]

        async def transcribe(self, pcm, rate):
            i, self.calls = self.calls, self.calls + 1
            await self.gates[i].wait()
            return texts[i]

    async def main():
        stt = Slow()
        monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)
        async with client() as (ws, s):
            s.cfg.stt_early = early
            s.capabilities.update(caps)
            await run(ws, s, stt)

    asyncio.run(asyncio.wait_for(main(), 10))


async def phrases(ws, n, seq=1):
    for _ in range(n):
        seq = await speak(ws, voiced(200), quiet(60), seq=seq)
        await send(ws, "input.audio.end")
    return seq


def titles(s):
    return [t.title for t in s.tasks.list()]


def test_a_phrase_said_while_the_last_is_worked_out_follows_it(monkeypatch):
    async def run(ws, s, stt):
        await phrases(ws, 2)
        await asyncio.sleep(0.1)
        stt.gates[1].set()  # the second is known first, and waits
        await asyncio.sleep(0.1)
        assert stt.calls == 2 and not titles(s)
        stt.gates[0].set()
        await until(ws, "task.updated", title="open notepad")
        await ws.send(frame(seq=900))
        await until(ws, "task.updated", title="open calculator")
        assert titles(s) == ["open notepad", "open calculator"]

    hear(monkeypatch, run, "open notepad", "open calculator")


def test_stop_does_not_wait_and_drops_what_was_said_before_it(monkeypatch):
    async def run(ws, s, stt):
        await phrases(ws, 2)
        await asyncio.sleep(0.1)
        stt.gates[1].set()
        assert (await until(ws, "computer.label.updated"))["label"] == "Paused"
        stt.gates[0].set()
        await asyncio.sleep(0.1)
        assert not titles(s), "a request from before the stop ran after it"

    hear(monkeypatch, run, "open notepad", "stop")


def test_an_app_said_in_the_second_phrase_does_not_open_before_the_first_is_dealt_with(monkeypatch):
    async def run(ws, s, stt):
        await phrases(ws, 1)
        await speak(ws, voiced(300), quiet(400), seq=500)  # no end yet: only a pause
        stt.gates[1].set()
        await asyncio.sleep(0.15)
        assert stt.calls == 2 and not titles(s)

    hear(monkeypatch, run, "scroll down", "open notepad", early="on")


def test_what_is_being_said_survives_a_change_of_mind(monkeypatch):
    async def run(ws, s, stt):
        s.job = at_work = asyncio.create_task(asyncio.sleep(60))
        s.status = "Working"
        seq = await phrases(ws, 1)
        await speak(ws, voiced(200), seq=seq)  # they go on talking
        await asyncio.sleep(0.05)
        stt.gates[0].set()
        await asyncio.sleep(0.1)
        await ws.send(frame(seq=900))  # nothing acts on a screen from before the change
        await until(ws, "task.updated", title="open notepad")
        assert s.job is not at_work and at_work.cancelled()
        assert len(s.audio) == len(voiced(200))

    hear(monkeypatch, run, "open notepad")


def test_too_many_at_once_are_asked_for_again(monkeypatch):
    async def run(ws, s, stt):
        await phrases(ws, 4)
        assert (await until(ws, "error"))["code"] == "audio_busy"
        assert stt.calls == 3

    hear(monkeypatch, run, *["open notepad"] * 4)
