"""benchmarks/eval/speech.py: what the speech benchmark measures with, and the
parts of voice.py that need no Windows."""

import array
import asyncio
import importlib.util
import math
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("eval_speech", ROOT / "benchmarks/eval/speech.py")
speech = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(speech)


def tone(seconds, level):
    n = int(speech.RATE * seconds)
    return array.array("h", (round(level * math.sqrt(2) * math.sin(i / 20)) for i in range(n))).tobytes()


def test_the_gate_is_the_one_in_the_app():
    """Compared piece by piece with the compiled C# once; this keeps the numbers together."""
    app = (ROOT / "clients/windows/desktop/Voice.cs").read_text(encoding="utf-8")
    for rule in (
        "rms >= 200 && (recent.Count < 40 || rms >= 2 * recent.Min())",
        "if (recent.Count > 40) recent.Dequeue();",
        "if (lead.Count > 5) lead.Dequeue();",
        "if (++frames >= 550 || quiet >= 15)",
    ):
        assert rule in app, rule


def test_a_phrase_keeps_the_moment_before_it_and_ends_after_a_pause():
    quiet, word = speech.silence(1), tone(0.5, 2000)
    assert speech.phrases(quiet * 3) == []
    (one,) = speech.phrases(quiet + word + speech.silence(0.5) + word + quiet)
    assert len(one) / 2 / speech.RATE == pytest.approx(0.25 + 0.5 + 0.5 + 0.5 + 0.75)
    assert len(speech.phrases(quiet + word + quiet + word + quiet)) == 2


def test_a_fan_does_not_keep_a_phrase_open():
    """At a fixed level the phrase went on for 27 s, until its longest."""
    talk = speech.silence(4) + tone(0.6, 3000) + speech.silence(2)
    got = speech.phrases(speech.noisy(talk, 12))
    assert speech.loudness(speech.hiss(0.05, 750)) > 200  # the fan alone is louder than the fixed level
    assert len(got[-1]) / 2 / speech.RATE < 2, [len(p) for p in got]


def test_the_longest_phrase_is_cut():
    assert len(speech.phrases(b"".join(tone(0.2, 2000) + speech.silence(0.1) for _ in range(100)))[0]) == 550 * 2400


def test_recordings_are_read_back_as_written(tmp_path):
    pcm = tone(0.3, 500) + speech.silence(0.2)
    assert speech.read_wav(speech.write_wav(tmp_path / "a.wav", pcm)) == pcm
    assert speech.ends_at(pcm) == pytest.approx(0.3)
    import wave

    with wave.open(str(tmp_path / "b.wav"), "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
    with pytest.raises(ValueError, match="24 kHz"):
        speech.read_wav(tmp_path / "b.wav")


@pytest.mark.parametrize(
    ("said", "heard", "wrong"),
    [
        ("Open Notepad.", "open notepad", 0),
        ("Testing, one, two, three.", "Testing 1, 2, 3.", 0),
        ("Search for green chairs.", "Search for greenchairs.", 2),
        ("Stop.", "", 1),
        ("", "Thank you.", 2),
        ("Run weekly report.", "Please run the weekly report.", 2),
    ],
)
def test_words_wrong(said, heard, wrong):
    assert speech.word_errors(said, heard) == wrong


def test_the_microphone_reaches_the_host_as_the_app_sends_it():
    ear, sent = speech.Ear(), []
    ear.send = sent.append
    talk = speech.silence(0.2) + tone(0.4, 2000) + speech.silence(1)
    for piece in speech.pieces(talk):
        ear.feed(piece)
    assert {p[0] for p in sent[:-1]} == {2} and sent[-1] == b"\x03"
    assert ear.heard == [b"".join(p[1:] for p in sent[:-1])]
    assert ear.closed >= ear.last_loud > 0


def test_what_was_not_run_is_never_counted_as_passed():
    rows = [
        dict(name="a", passed=True, why=None, words=4, words_wrong=1, transcript_ms=900),
        dict(name="b", passed=False, why="it acted", transcript_ms=1100),
        dict(name="c", passed=None, why="OPENAI_API_KEY is not set"),
    ]
    got = speech.summary(rows, [dict(words=5, words_wrong=0, fan_db=None), dict(words=5, words_wrong=2, fan_db=12.0)])
    assert (got["cases"], got["passed"], got["failed"]) == (3, 1, 1)
    assert got["not_run"] == {"c": "OPENAI_API_KEY is not set"}
    assert got["word_error_rate"] == 0.25
    assert got["word_error_rate_recognition_alone"] == {"clean": 0.0, "over a fan": 0.4}
    assert got["transcript_ms"] == {"n": 2, "p50": 1000, "p95": 1100}
    assert "stop_ms" not in got


def test_recognition_is_measured_on_the_phrases_the_gate_cuts():
    got = []

    class STT:
        async def transcribe(self, pcm, rate):
            got.append((len(pcm), rate))
            return "Stop"

    said = {("Stop now.", *how): tone(0.5, 3000) for how in ((0, 0), (1, 0), (1, 3))}
    rows = asyncio.run(speech.recognition(STT(), said, ["Stop now."], 12.0))
    assert [(r["voice"], r["rate"], r["fan_db"]) for r in rows] == [
        (0, 0, None),
        (1, 0, None),
        (1, 3, None),
        (0, 0, 12.0),
    ]
    assert all(r["words"] == 2 and r["words_wrong"] >= 1 for r in rows)
    assert got[1] == (round(48000 * 1.5), 24000)


def test_the_script_asks_for_what_the_words_say():
    """In a process of its own: benchmarks/desktop and benchmarks/eval have files of the same name."""
    check = """
import ctypes, sys
from unittest.mock import MagicMock
if not hasattr(ctypes, "WinDLL"):
    ctypes.WinDLL = MagicMock()
sys.path.insert(0, "benchmarks/eval")
import voice
from glidepath.server import routines
assert "desktop" in sys.modules["run"].__file__ and "desktop" in sys.modules["tasks"].__file__
plan = {**voice.REPORT, "target": "msedge"}
saved = routines.catalog({"routines": [{"name": "weekly report", "plan": plan}]})
assert routines.match(saved, "Please run my weekly report routine.")
assert {t for t, *_ in voice.SAID} >= set(voice.MORE)

class Screen(str):
    def find(self, name, role=None):
        return voice.re.search(name, self) and type("E", (), {"n": 1})
    exact = find

class World:
    again = False

shown = Screen("Task: Search for red lamps.; then, while that was being done: No, search for green chairs.\\n"
               "Search products Show results Find products")
assert voice.planner(1, shown, World)[0] == 'type #1 "green chairs"', voice.planner(1, shown, World)
assert voice.planner(1, Screen("Task: What a lovely week."), World)[0].startswith("say")
"""
    done = subprocess.run([sys.executable, "-c", check], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
