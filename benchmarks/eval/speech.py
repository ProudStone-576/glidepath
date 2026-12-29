"""What voice.py speaks and hears with: the recordings, the app's side of the
microphone (the gate that cuts phrases), and how wrong a transcript is. Only
`Voices` and `Air` need Windows."""

from __future__ import annotations

import array
import contextlib
import ctypes
import json
import math
import queue
import random
import re
import statistics
import struct
import subprocess
import threading
import time
import wave
from collections import deque
from collections.abc import Callable
from pathlib import Path

from glidepath.audio.utterance import clean_transcript

RATE, PIECE = 24000, 2400  # signed 16-bit mono; 50 ms


def loudness(pcm: bytes) -> float:
    xs = array.array("h", pcm)
    return math.sqrt(sum(x * x for x in xs) / max(1, len(xs)))


class Gate:
    """SpeechGate in clients/windows/desktop/Voice.cs, line for line: which 50 ms
    pieces of the microphone are sent, and when a phrase is over (None)."""

    def __init__(self, send: Callable[[bytes | None], None]):
        self.send = send
        self.lead: deque[bytes] = deque()
        self.recent: deque[float] = deque(maxlen=40)
        self.frames = self.quiet = 0

    def feed(self, data: bytes) -> bool:
        rms = loudness(data)
        self.recent.append(rms)
        speaking = rms >= 200 and (len(self.recent) < 40 or rms >= 2 * min(self.recent))
        if self.frames == 0 and not speaking:
            self.lead.append(data)
            if len(self.lead) > 5:
                self.lead.popleft()
            return speaking
        while self.lead:
            self.send(self.lead.popleft())
        self.send(data)
        self.quiet = 0 if speaking else self.quiet + 1
        self.frames += 1
        if self.frames >= 550 or self.quiet >= 15:
            self.send(None)
            self.frames = self.quiet = 0
        return speaking


def pieces(pcm: bytes) -> list[bytes]:
    return [pcm[i : i + PIECE].ljust(PIECE, b"\0") for i in range(0, len(pcm), PIECE)]


def phrases(pcm: bytes) -> list[bytes]:
    """What the gate cuts out of a recording."""
    out, now = [], []

    def send(piece: bytes | None) -> None:
        if piece is None:
            out.append(b"".join(now))
            now.clear()
        else:
            now.append(piece)

    gate = Gate(send)
    for piece in pieces(pcm):
        gate.feed(piece)
    return out


def silence(seconds: float) -> bytes:
    return bytes(int(RATE * seconds) * 2)


def hiss(seconds: float, level: float, seed: int = 1) -> bytes:
    """A fan: steady white noise."""
    r = random.Random(seed)
    return array.array("h", (round(r.gauss(0, level)) for _ in range(int(RATE * seconds)))).tobytes()


def noisy(pcm: bytes, below_db: float) -> bytes:
    """`pcm` with a fan this far below the louder part of the speech."""
    levels = [x for p in pieces(pcm) if (x := loudness(p)) >= 200]
    level = sorted(levels)[len(levels) // 2] / 10 ** (below_db / 20)
    both = zip(array.array("h", pcm), array.array("h", hiss(len(pcm) / 2 / RATE + 0.01, level)), strict=False)
    return array.array("h", (max(-32768, min(32767, a + b)) for a, b in both)).tobytes()


def ends_at(pcm: bytes) -> float:
    """The second in a recording after which nothing is said."""
    loud = [i for i, p in enumerate(pieces(pcm)) if loudness(p) >= 200]
    return (loud[-1] + 1) * 0.05 if loud else 0.0


def read_wav(path: Path) -> bytes:
    with wave.open(str(path)) as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise ValueError(f"{path.name}: need 24 kHz 16-bit mono")
        return w.readframes(w.getnframes())


def write_wav(path: Path, pcm: bytes) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(pcm)
    return path


NUMBERS = dict(zip("zero one two three four five six seven eight nine ten".split(), map(str, range(11)), strict=True))


def words(text: str) -> list[str]:
    """What was said, however it is written: no case, no punctuation, digits for small numbers."""
    return [NUMBERS.get(w, w) for w in re.sub(r"[^\w\s']", " ", text.lower().replace("’", "'")).split()]


def word_errors(said: str, heard: str) -> int:
    """Words wrong, missing or added (the numerator of the word error rate)."""
    a, b = words(said), words(heard)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


class NotRun(Exception):
    """Hardware or a key this needs is not here."""


SYNTH = r"""param($Jobs, $Out)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = @($s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq 'en' } | ForEach-Object { $_.VoiceInfo.Name })
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$n = 0
foreach ($j in (Get-Content -Raw -Encoding UTF8 $Jobs | ConvertFrom-Json)) {
  $s.SelectVoice($voices[$j.voice % $voices.Count]); $s.Rate = $j.rate
  $s.SetOutputToWaveFile((Join-Path $Out "$n.wav"), $f); $s.Speak($j.text); $s.SetOutputToNull(); $n++
}
ConvertTo-Json -Compress -InputObject $voices"""


class Voices:
    """Windows speech synthesis: `how` is (which voice, how fast -10..10)."""

    def __init__(self, folder: Path, lines: list[tuple[str, int, int]]):
        script, jobs = folder / "synth.ps1", folder / "lines.json"
        script.write_text(SYNTH, encoding="utf-8-sig")
        jobs.write_text(json.dumps([dict(text=t, voice=v, rate=r) for t, v, r in lines]), encoding="utf-8")
        shell = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
        done = subprocess.run([*shell, "-Jobs", str(jobs), "-Out", str(folder)], capture_output=True, text=True)
        if done.returncode or not done.stdout.strip():
            raise NotRun(f"Windows speech synthesis did not work: {done.stderr.strip()[:300]}")
        self.names: list[str] = json.loads(done.stdout.strip().splitlines()[-1])
        self.said = {line: read_wav(folder / f"{i}.wav") for i, line in enumerate(lines)}


class Ear:
    """The app's side of the microphone: every piece through the gate, what the
    gate lets through to the host, and when the user was last heard."""

    def __init__(self):
        self.send: Callable[[bytes], object] | None = None
        self.gate, self.now, self.heard = Gate(self._out), [], []
        self.last_loud = self.closed = self.loudest = 0.0

    def feed(self, piece: bytes) -> None:
        self.loudest = max(self.loudest, loudness(piece))
        if self.gate.feed(piece):
            self.last_loud = time.perf_counter()

    def _out(self, piece: bytes | None) -> None:
        if piece is None:
            self.heard.append(b"".join(self.now))
            self.now.clear()
            self.closed = time.perf_counter()
        else:
            self.now.append(piece)
        if self.send:
            with contextlib.suppress(OSError):  # the host may have ended
                self.send(b"\x03" if piece is None else b"\x02" + piece)


class Wire:
    """No hardware: a microphone that hears exactly the recording, in a quiet room."""

    how = "synthesized voice, sent as the microphone's pieces"

    def __init__(self, ear: Ear):
        self.ear, self.waiting, self.on = ear, queue.SimpleQueue(), True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        r, due = random.Random(3), time.perf_counter()
        room = pieces(hiss(1, 12))
        while self.on:
            try:
                piece = self.waiting.get_nowait()
            except queue.Empty:
                piece = r.choice(room)
            self.ear.feed(piece)
            due += 0.05
            time.sleep(max(0.0, due - time.perf_counter()))

    def say(self, text: str, pcm: bytes) -> None:
        for piece in pieces(pcm):
            self.waiting.put(piece)

    def close(self) -> None:
        self.on = False


class _Header(ctypes.Structure):
    _fields_ = [
        *(("data", ctypes.c_void_p), ("length", ctypes.c_uint32), ("recorded", ctypes.c_uint32)),
        *(("user", ctypes.c_void_p), ("flags", ctypes.c_uint32), ("loops", ctypes.c_uint32)),
        *(("next", ctypes.c_void_p), ("reserved", ctypes.c_void_p)),
    ]


class Air:
    """The default microphone, opened as Voice.cs opens it (24 kHz mono, 50 ms
    buffers), and the default speakers."""

    how = "synthesized voice, speakers to microphone"

    def __init__(self, ear: Ear, folder: Path):
        self.ear, self.folder, self.on, self.n = ear, folder, True, 0
        self.mm = ctypes.WinDLL("winmm")
        self.device = ctypes.c_void_p()
        form = struct.pack("<HHIIHHH", 1, 1, RATE, RATE * 2, 2, 16, 0)
        if not self.mm.waveInGetNumDevs():
            raise NotRun("no microphone is connected")
        if code := self.mm.waveInOpen(ctypes.byref(self.device), ctypes.c_uint(0xFFFFFFFF), form, None, None, 0):
            raise NotRun(f"the microphone did not open (code {code}); is it allowed in Windows privacy settings?")
        self.buffers = [ctypes.create_string_buffer(PIECE) for _ in range(8)]
        self.headers = [_Header(ctypes.addressof(b), PIECE) for b in self.buffers]
        for h in self.headers:
            self.mm.waveInPrepareHeader(self.device, ctypes.byref(h), ctypes.sizeof(h))
            self.mm.waveInAddBuffer(self.device, ctypes.byref(h), ctypes.sizeof(h))
        self.mm.waveInStart(self.device)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        i = 0
        while self.on:
            h = self.headers[i]
            if not h.flags & 1:  # WHDR_DONE
                time.sleep(0.005)
                continue
            self.ear.feed(self.buffers[i].raw[: h.recorded].ljust(PIECE, b"\0"))
            h.flags &= ~1
            self.mm.waveInAddBuffer(self.device, ctypes.byref(h), ctypes.sizeof(h))
            i = (i + 1) % len(self.headers)

    def say(self, text: str, pcm: bytes) -> None:
        import winsound

        self.n += 1
        path = write_wav(self.folder / f"play{self.n}.wav", pcm)
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)

    def close(self) -> None:
        self.on = False
        self.thread.join(1)
        self.mm.waveInReset(self.device)
        self.mm.waveInClose(self.device)


class Person(Air):
    how = "a person at the microphone"

    def say(self, text: str, pcm: bytes) -> None:
        print(f'\a      Say now:  "{text}"', flush=True)


async def recognition(stt, said: dict, texts: list[str], fan: float) -> list[dict]:
    """The speech model alone, on every phrase as the gate cuts it."""
    await stt.transcribe(silence(1), RATE)  # loads it
    rows = []
    for text in texts:
        for how, under in (((0, 0), None), ((1, 0), None), ((1, 3), None), ((0, 0), fan)):
            pcm = silence(2.2) + said[text, *how] + silence(1)
            cut = phrases(noisy(pcm, under) if under else pcm)
            t0 = time.perf_counter()
            heard = " ".join([clean_transcript(await stt.transcribe(p, RATE)) for p in cut])
            ms = round((time.perf_counter() - t0) * 1000)
            row = dict(said=text, heard=heard, voice=how[0], rate=how[1], fan_db=under, phrases=len(cut), ms=ms)
            rows.append(row | dict(words=len(words(text)), words_wrong=word_errors(text, heard)))
    return rows


def summary(rows: list[dict], alone: list[dict]) -> dict:
    def rate(some: list[dict]) -> float | None:
        n = sum(r["words"] for r in some if "words" in r)
        return round(sum(r["words_wrong"] for r in some if "words" in r) / n, 3) if n else None

    def times(key: str) -> dict | None:
        xs = [r[key] for r in rows if r.get(key) is not None]
        return (
            {"n": len(xs), "p50": statistics.median(xs), "p95": sorted(xs)[-(-95 * len(xs) // 100) - 1]} if xs else None
        )

    keys = ("transcript_ms", "first_action_ms", "stop_ms", "changed_mind_ms", "answer_ms", "barge_in_ms")
    return {
        "cases": len(rows),
        "passed": sum(r["passed"] is True for r in rows),
        "failed": sum(r["passed"] is False for r in rows),
        "not_run": {r["name"]: r["why"] for r in rows if r["passed"] is None},
        "word_error_rate": rate(rows),
        "word_error_rate_recognition_alone": {
            "clean": rate([r for r in alone if not r["fan_db"]]),
            "over a fan": rate([r for r in alone if r["fan_db"]]),
        },
        **{k: t for k in keys if (t := times(k))},
    }
