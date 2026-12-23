"""Early transcription (audio/early.py): transcribe in the pause before push
to talk is released, and use it only when nothing was said after the pause."""

import asyncio
import json
import math

import pytest

from glidepath.audio.early import EarlyTranscriber, early_enabled
from glidepath.audio.voice import VoicePipeline
from glidepath.config import Config
from test_server import HEADER, client, frame, send, until

RATE = 24000


def voiced(ms, rate=RATE):
    # A square wave at about -18 dBFS: speech to any energy check.
    return b"\x00\x10\x00\xf0" * (rate * ms // 1000 // 2)


def quiet(ms, rate=RATE):
    return b"\x00\x00" * (rate * ms // 1000)


def tone(ms, dbfs, rate=RATE, hz=200):
    # A sine whose RMS is `dbfs` (200 Hz: whole periods in every 30 ms window).
    amp = 32768 * 10 ** (dbfs / 20) * math.sqrt(2)
    n = rate * ms // 1000
    return b"".join(
        int(amp * math.sin(2 * math.pi * hz * i / rate)).to_bytes(2, "little", signed=True) for i in range(n)
    )


class CountingSTT:
    name = "fake:counting"

    def __init__(self, text="search for jev", delay=0.0, fail=False):
        self.text, self.delay, self.fail = text, delay, fail
        self.calls: list[int] = []

    async def transcribe(self, pcm, rate):
        self.calls.append(len(pcm))
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("STT HTTP 500")
        return self.text


def feed_all(early, *chunks):
    audio = bytearray()
    for c in chunks:
        # 20 ms pieces, the way a microphone delivers them.
        for i in range(0, len(c), RATE * 2 // 50):
            piece = c[i : i + RATE * 2 // 50]
            audio.extend(piece)
            early.feed(piece, audio)
    return bytes(audio)


def test_pause_then_release_uses_the_early_transcript():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        speech = voiced(600)
        feed_all(early, speech, quiet(400))
        assert early.stats.started == 1
        assert await early.take() == "search for jev"
        # Transcribed once, as soon as the pause was long enough: the speech
        # and the 250 ms of quiet that showed the pause, not the rest.
        assert len(stt.calls) == 1
        assert len(speech) < stt.calls[0] < len(speech) + len(quiet(400))
        assert early.stats.used == 1

    asyncio.run(run())


def test_speaking_again_after_the_pause_discards_the_early_transcript():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, voiced(600), quiet(300), voiced(400))
        assert early.stats.started == 1 and early.stats.discarded == 1
        assert await early.take() is None

    asyncio.run(run())


def test_a_soft_last_word_over_a_fan_drops_the_early_transcript():
    """code-keeper's probe on #280: a fan at -48 dBFS, the request at -30, a
    pause, then its end said softly at -40. -40 is under the voice threshold
    the fan's floor sets (-36), but the full recording counts it as sound
    (above SILENCE_DBFS, -55), so the early transcript of everything before
    it must not be used."""

    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        fan = lambda ms: tone(ms, -48, hz=120)  # noqa: E731
        audio = feed_all(early, fan(1000), tone(800, -30), fan(500), tone(600, -40), fan(400))
        assert len(audio) == 158_400
        assert early.stats.started >= 1 and early.stats.discarded >= 1
        assert await early.take() is None  # the caller transcribes all 158,400 bytes

    asyncio.run(run())


def test_the_fan_alone_after_the_pause_keeps_the_early_transcript():
    """The same room without the soft last word: the fan is quiet enough."""

    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        fan = lambda ms: tone(ms, -48, hz=120)  # noqa: E731
        feed_all(early, fan(1000), tone(800, -30), fan(900))
        assert await early.take() == "search for jev"
        assert len(stt.calls) == 1

    asyncio.run(run())


def test_a_soft_last_word_in_a_quiet_room_drops_the_early_transcript():
    async def run():
        early = EarlyTranscriber(CountingSTT(), RATE)
        feed_all(early, quiet(300), tone(800, -30), quiet(400), tone(500, -50), quiet(300))
        assert await early.take() is None

    asyncio.run(run())


def test_a_second_pause_starts_a_new_early_run():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, voiced(500), quiet(300))
        await asyncio.sleep(0.01)  # the first run finishes
        feed_all(early, voiced(400), quiet(300))
        assert early.stats.started == 2
        assert await early.take() == "search for jev"

    asyncio.run(run())


def test_silence_alone_never_starts_a_transcription():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, quiet(2000))
        assert await early.take() is None
        assert stt.calls == []

    asyncio.run(run())


def test_a_failed_early_run_falls_back_to_the_full_transcription():
    async def run():
        early = EarlyTranscriber(CountingSTT(fail=True), RATE)
        feed_all(early, voiced(500), quiet(300))
        assert await early.take() is None

    asyncio.run(run())


def test_no_event_loop_means_no_early_run():
    early = EarlyTranscriber(CountingSTT(), RATE)
    feed_all(early, voiced(500), quiet(300))
    assert early.stats.started == 0


@pytest.mark.parametrize(
    "stt,mode,expected",
    [
        ("openai:gpt-4o-mini-transcribe", "auto", False),
        ("whisper-local", "auto", True),
        ("whisper:small", "auto", True),
        ("openai:gpt-4o-mini-transcribe", "on", True),
        ("whisper-local", "off", False),
    ],
)
def test_auto_is_on_only_when_speech_stays_on_this_computer(stt, mode, expected):
    assert early_enabled(Config(stt=stt, stt_early=mode)) is expected


def test_an_unknown_setting_is_an_error():
    with pytest.raises(ValueError):
        early_enabled(Config(stt_early="sometimes"))


def test_an_unknown_setting_is_a_config_error_naming_the_choices(monkeypatch):
    from glidepath.config import ConfigError, load_config

    monkeypatch.setenv("GLIDEPATH_STT_EARLY", "sometimes")
    with pytest.raises(ConfigError, match="stt_early must be auto, on or off"):
        load_config(overrides={})
    monkeypatch.setenv("GLIDEPATH_STT_EARLY", " ON ")
    assert load_config(overrides={}).stt_early == "on"


def test_push_to_talk_is_transcribed_once_when_the_release_comes_after_a_pause(monkeypatch):
    stt = CountingSTT(delay=0.05)
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            for chunk in (voiced(600), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await asyncio.sleep(0.1)  # the early run finishes before the keys are released
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")

    asyncio.run(run())
    assert len(stt.calls) == 1, stt.calls


def test_push_to_talk_that_continues_after_a_pause_is_transcribed_in_full(monkeypatch):
    stt = CountingSTT()
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            total = 0
            for chunk in (voiced(500), quiet(300), voiced(400)):
                total += len(chunk)
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")
            return total

    total = asyncio.run(run())
    # The early run, then the whole recording.
    assert len(stt.calls) == 2 and stt.calls[-1] == total, stt.calls


def test_early_transcription_is_off_for_cloud_speech_by_default(monkeypatch):
    stt = CountingSTT()
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            assert s.cfg.stt_early == "auto"  # stt is fake:search, not local
            seq = 1
            for chunk in (voiced(500), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")

    asyncio.run(run())
    assert len(stt.calls) == 1 and stt.calls[0] == len(voiced(500)) + len(quiet(400))


def test_voice_pipeline_transcribes_the_final_during_the_hangover():
    async def run():
        stt = CountingSTT(delay=0.0)
        finals = []
        pipe = VoicePipeline(stt, None, partial_every_s=60, on_final=finals.append, early=True)

        async def chunks():
            for c in (quiet(200, 16000), voiced(700, 16000), quiet(900, 16000)):
                for i in range(0, len(c), 640):
                    yield c[i : i + 640], 16000
                    await asyncio.sleep(0)

        await pipe.run(chunks())
        return stt, finals

    stt, finals = asyncio.run(run())
    assert finals == ["search for jev"]
    # One run, started in the pause before the VAD's 500 ms hangover closed
    # the utterance; the final did not transcribe again.
    assert len(stt.calls) == 1, stt.calls


def test_nothing_is_planned_or_run_before_push_to_talk_is_released(monkeypatch):
    """The early transcript is ready while the talk keys are still held, but
    it only waits: no task, no plan, no command and no confirmation reaches
    the client until input.audio.end, and none if the recording is dropped."""
    stt = CountingSTT(text="click the send button")
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            for chunk in (voiced(600), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await asyncio.sleep(0.2)  # the early transcript is long done
            seen = []
            while True:
                try:
                    seen.append(json.loads(await asyncio.wait_for(ws.recv(), 0.2))["type"])
                except TimeoutError:
                    break
            acting = {"task.updated", "computer.commands", "confirm.request", "computer.label.updated"}
            assert not acting & set(seen), seen
            assert len(stt.calls) == 1 and s.early is not None and s.early._task.done()
            assert s.job is None and s.transcription is None and not s.tasks.list()
            # Released: now, and only now, the request starts.
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="click the send button")
            assert len(stt.calls) == 1

    asyncio.run(run())


async def speak(ws, *chunks, seq=1):
    for chunk in chunks:
        for i in range(0, len(chunk), 960):
            await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
            seq += 1
    return seq


def handsfree(monkeypatch, run, *texts, delay=0.0):
    """`run(ws, s, stt)` with a client whose recordings silence ends, and a
    speech-to-text that hears `texts` one after the other."""

    class Hears(CountingSTT):
        async def transcribe(self, pcm, rate):
            self.text = texts[min(len(self.calls), len(texts) - 1)]
            return await super().transcribe(pcm, rate)

    stt = Hears(delay=delay)
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def main():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            s.capabilities.add("voice.handsfree")
            await run(ws, s, stt)

    asyncio.run(main())


def test_hands_free_an_app_begins_to_open_while_the_silence_is_still_awaited(monkeypatch):
    async def run(ws, s, stt):
        seq = await speak(ws, voiced(600), quiet(300))
        assert (await until(ws, "task.updated"))["title"] == "open notepad"  # no input.audio.end yet
        await speak(ws, quiet(450), seq=seq)
        await send(ws, "input.audio.end")
        await asyncio.sleep(0.2)
        assert [t.title for t in s.tasks.list()] == ["open notepad"], "not a second time"
        assert len(stt.calls) == 1

    handsfree(monkeypatch, run, "open notepad")


def test_hands_free_more_words_after_the_pause_are_the_whole_request(monkeypatch):
    async def run(ws, s, stt):
        seq = await speak(ws, voiced(600), quiet(300))
        await until(ws, "task.updated", title="open notepad")
        await speak(ws, voiced(500), quiet(750), seq=seq)
        await send(ws, "input.audio.end")
        opened = []
        async with asyncio.timeout(3):
            while True:
                event = json.loads(await ws.recv())
                if event["type"] == "computer.commands":  # the app opens while they go on talking
                    opened += [c["line"] for c in event["data"]["cmds"]]
                    done = [{"cmd_id": c["cmd_id"], "ok": True, "at": 1.0} for c in event["data"]["cmds"]]
                    await send(ws, "computer.command.results", results=done)
                if event["type"] == "task.updated" and "poem" in event["data"]["title"]:
                    break
        assert opened == ['open "notepad"']
        assert [t.title for t in s.tasks.list()] == ["open notepad", "open notepad and write a poem about the sea"]

    handsfree(monkeypatch, run, "open notepad", "open notepad and write a poem about the sea")


@pytest.mark.parametrize(
    "text",
    [
        "click the send button",
        "press enter",
        "type hello",
        "scroll down",
        "close the window",
        "delete everything",
        "open https://example.com/unsubscribe",
        "go to example.com",
        "open mail and send it",
        "open notepad and",
        "stop",  # nothing runs: nothing to stop
    ],
)
def test_hands_free_nothing_else_begins_before_the_request_is_over(monkeypatch, text):
    async def run(ws, s, stt):
        await speak(ws, voiced(600), quiet(400))
        await asyncio.sleep(0.15)
        assert len(stt.calls) == 1 and s.early._task.done()
        assert s.job is None and not s.tasks.list() and s.status == "Listening"

    handsfree(monkeypatch, run, text)


def test_hands_free_stop_works_in_the_pause_and_says_nothing_at_the_end(monkeypatch):
    async def run(ws, s, stt):
        s.job = asyncio.create_task(asyncio.sleep(60))  # a task at work
        s.status = "Working"
        seq = await speak(ws, voiced(400), quiet(300))
        assert (await until(ws, "computer.label.updated"))["label"] == "Paused"
        assert s.job.cancelled()
        # The silence that ends the recording is not "No speech heard".
        await speak(ws, quiet(450), seq=seq)
        await send(ws, "input.audio.end")
        await asyncio.sleep(0.1)
        assert s.transcription is None and not s.audio
        # The next request is a new recording. (Nothing acts after a stop
        # before a new frame.)
        await ws.send(frame(seq=900))
        await speak(ws, voiced(400), seq=seq + 100)
        await send(ws, "input.audio.end")
        await until(ws, "task.updated", title="open notepad")

    handsfree(monkeypatch, run, "stop", "open notepad")


def test_a_dropped_recording_never_uses_its_early_transcript(monkeypatch):
    stt = CountingSTT(text="delete everything")
    monkeypatch.setattr("glidepath.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            for chunk in (voiced(600), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await asyncio.sleep(0.1)
            await s.stop()  # Esc while the keys are held: the recording is dropped
            assert s.early is None and not s.audio
            await send(ws, "input.audio.end")
            assert (await until(ws, "error"))["code"] == "audio_empty"
            assert not s.tasks.list()

    asyncio.run(run())
