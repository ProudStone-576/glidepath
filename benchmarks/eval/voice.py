"""Speech, end to end on a real Windows desktop, with real recognition.

Genuine: the shipped host (desktop.exe), the real brain, a real speech model
(on this computer unless --stt names a service), and what the words then do to
Notepad, File Explorer and Edge, read from Windows and the website's own log.
Not genuine, and said so in every row: the voice is Windows speech synthesis,
not a person, unless --mic; the planner is a script that types what it was told
was said, unless --provider names a real model.

    python benchmarks/eval/voice.py --yes --host clients/target/release/desktop.exe --out voice.json
        [--stt whisper:small]        first: glidepath speech-model install whisper:small
        [--loop]                     from the speakers to the microphone, through the air
        [--mic]                      you read the phrases aloud
        [--realtime openai-realtime] a conversation with a realtime model (its key, speakers, microphone)
        [--provider SPEC]            a real planner; its key from the environment

Without --loop or --mic the recording goes to the host as the app's microphone
code would send it: 50 ms pieces in real time, cut into phrases by the same
rules. What needs a key or hardware that is not here is "not run", never passed.
It types, clicks and closes windows on this desktop: use one you can give to it.
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
# desktop/ first: both folders have a run.py and a tasks.py, and these are the desktop's.
sys.path[:0] = [str(HERE.parent / "desktop"), str(HERE), str(HERE.parent.parent / "src")]

import teach  # noqa: E402
import win  # noqa: E402
from run import Brain, Model, picture  # noqa: E402
from speech import (  # noqa: E402
    Air,
    Ear,
    NotRun,
    Person,
    Voices,
    Wire,
    ends_at,
    hiss,
    noisy,
    recognition,
    silence,
    summary,
    word_errors,
    words,
)
from tasks import Task  # noqa: E402
from teach import SHOP, Failed, check  # noqa: E402

from glidepath.audio.stt import make_stt  # noqa: E402
from glidepath.audio.utterance import clean_transcript  # noqa: E402
from glidepath.config import load_config  # noqa: E402

LIVE = {"openai-realtime": ("openai-realtime:gpt-realtime-2.1", "OPENAI_API_KEY")}
LIVE["gemini-live"] = ("gemini-live:gemini-4-live", "GEMINI_API_KEY")
TALK = (0, 0)  # which voice, how fast
FAN = 12.0  # dB under the speech

# Every sentence, and how it is said. Recognition alone is measured on MORE.
MORE = [
    "Open Notepad.",
    "Search for green chairs.",
    "Run weekly report.",
    "Scroll down.",
    "Rename the first file to budget.",
]
OTHER_TALK = "And then she told me the weather was lovely the whole week."
SAID = {(t, *how) for t in MORE for how in (TALK, (1, 0), (1, 3))} | {
    ("Open Notepad.", 1, 2),
    ("Please run my weekly report routine.", 1, 0),
    *((t, *TALK) for t in ("Open File Explorer.", "Write a long text.", "Stop.", "Search for red lamps.")),
    *(
        (t, *TALK)
        for t in ("No, search for green chairs.", "Delete the", "Move the report to the", "Testing, one, two, three.")
    ),
    *((t, *TALK) for t in ("Tell me a long story about the sea.", "Stop. Thank you.")),
    (OTHER_TALK, 1, 0),
}
REPORT = {
    "request": "look up green lamps",
    "steps": [
        teach.STEP_FIND,
        {"action": "type", **teach.FIELD, "word": 3, "words": 2},
        {"action": "press", "role": "button", "label": "Show results"},
    ],
}


class Shop(teach.Shop):
    """The lamp shop, and a page that says how much was typed into it, and when."""

    def __init__(self):
        super().__init__()
        self.typed: list[tuple[float, int]] = []

    def page(self, url) -> str:
        if url.path == "/typed":
            self.typed.append((time.perf_counter(), int(url.query)))
        if url.path != "/note":
            return super().page(url)
        return """<title>Notes</title><h1>Notes</h1><textarea id="t" aria-label="Note" rows="8" cols="60"></textarea>
<script>t.oninput = () => fetch('/typed?' + t.value.length)</script>"""


class Heard(teach.Session):
    """The host, with the time of every line."""

    def __init__(self, exe: Path, config: dict):
        self.at: list[tuple[float, dict]] = []
        super().__init__(exe, config)

    def next(self, seconds: float):
        got = super().next(seconds)
        if got is not None:
            self.at.append(got)
        return got


teach.Session = Heard  # what teach.Bench.open starts


def planner(turn: int, p, w) -> list[str]:
    """The scripted planner. It knows no request: it does what the prompt says was asked for."""
    asked = (re.findall(r"Task: (.*)", p) or [""])[-1].lower().rstrip(".!? ")
    if "long text" in asked:
        box, more = p.find("Note", "field"), "that goes on and on until somebody says it is enough " * 4
        return [f'type #{box.n} "part {turn} of a text {more}"'] if box else ["wait 300"]
    want = asked.rpartition("search for ")[2] if "search for " in asked else ""
    if not want:
        return ['say "I do not know that one."']
    if "red lamps" in want and w.again:  # still at it when the user changes their mind
        return ["wait 1000"]
    if p.find(teach.FOUND):
        return ['done "searched"']
    field, show, find = p.find("Search products", "field"), p.exact("Show results", "button"), p.exact("Find products")
    if field and show:
        return [f'type #{field.n} "{want}"', f"press #{show.n}"]
    return [f"press #{find.n}"] if find else ["wait 300"]


class Bench(teach.Bench):
    def __init__(self, a, folder: Path):
        self.exe, self.args, self.shop, self.model, self.panel = a.host, a, Shop(), Model(), teach.Panel()
        self.scratch, self.live = folder, None
        keys = {k: v for k, v in os.environ.items() if k.endswith("_API_KEY")}
        self.brain = Brain(self.model.url, folder, a.provider or "ollama:stand-in", keys | {"GLIDEPATH_STT": a.stt})
        self.before = {w.hwnd for w in win.windows()}
        self.world = self.app = self.host = None
        self.outputs, self.facts, self.read = [], {}, {}
        self.voices = Voices(folder, sorted(SAID))
        self.ear, self.over = Ear(), 0.0
        self.mouth = None if a.realtime else self.talker()

    def talker(self):
        if self.args.mic:
            return Person(self.ear, self.scratch)
        return Air(self.ear, self.scratch) if self.args.loop or self.args.realtime else Wire(self.ear)

    # ------------------------------------------------------------ talking
    def say(self, text: str, how: tuple[int, int] = TALK, fan: float | None = None, wait: float = 20) -> None:
        """Say it and wait until the gate has ended the phrase."""
        pcm = self.voices.said[text, *how]
        n = len(self.ear.heard)
        self.facts.setdefault("said", []).append(text)
        self.over = time.perf_counter() + ends_at(pcm)
        self.mouth.say(text, noisy(silence(2.2) + pcm + silence(1.5), fan) if fan else pcm)
        if self.args.realtime:  # it may answer at once: the microphone never falls quiet
            self.until(lambda: time.perf_counter() > self.over, 30)
            return
        check(self.until(lambda: len(self.ear.heard) > n, wait), f"the microphone heard no phrase for {text!r}")

    def until(self, test: Callable[[], bool], seconds: float) -> bool:
        """Listen to the host until `test` holds."""
        end = time.monotonic() + seconds
        while not test():
            if time.monotonic() > end:
                return False
            if self.host:
                got = self.host.next(0.03)
                check(got is None or "exited" not in got[1], f"the session ended: {self.host.heard[-4:]}")
            else:
                time.sleep(0.03)
        return True

    # ------------------------------------------------------------ the session
    def listen(self, mode: str = "drive", **more) -> None:
        target = {} if mode == "background" else {"target": None, "pid": 0}
        self.app = self.app or win.front()
        host = self.open(mode, live=True, model=self.brain.provider, **target, **more)
        check(host.until(lambda e: "ready" in e, 25) is not None, f"the host did not get ready: {host.heard[-3:]}")
        self.until(lambda: False, 1.0)
        self.events()
        self.ear.heard.clear()
        self.ear.send = None if "live_provider" in more else host.packet

    def events(self, kind: str = "") -> list[dict]:
        """What the brain logged since the session began (`kind` ""): forget it."""
        new = []
        for path in (self.scratch / "runs").glob("*.jsonl"):
            rows = path.read_text(encoding="utf-8").splitlines()
            if not kind:
                self.read[path] = len(rows)
            new += [json.loads(r) for r in rows[self.read.get(path, 0) :] if r.endswith("}")]
        return [e for e in new if e["type"] == kind]

    def steps(self, since: float = 0.0) -> list[float]:
        return [at for at, e in self.host.at if at > since and e.get("step", "say") not in ("say", "done", "wait")]

    def nothing_happens(self, seconds: float = 4) -> None:
        self.until(lambda: False, seconds)
        check(not self.steps(), f"it acted: {self.host.said('step')}")
        check(not self.events("turn"), "a request was planned")

    def opened(self, image: str) -> bool:
        return any(w.image == image and w.hwnd not in self.before for w in win.windows())

    def clear(self) -> None:
        self.ear.send = None
        super().clear()
        self.app = None

    async def recognize(self) -> None:
        """The same model on what the microphone heard, for the word error rate."""
        stt = make_stt(self.args.stt, load_config())
        self.facts["heard"] = [clean_transcript(await stt.transcribe(p, 24000)) for p in self.ear.heard]

    def measure(self) -> None:
        """Times from the user's last loud 50 ms, and words wrong."""
        f = self.facts
        since = self.over if self.args.realtime else self.ear.last_loud
        f["planner_turns"] = len(self.events("turn"))
        if len(f.get("said", [])) == 1:
            f["first_action_ms"] = round((after[0] - since) * 1000) if (after := self.steps(since)) else None
            if heard := self.events("heard"):  # logged at the end of the phrase, with how long that took
                f["transcript_ms"] = round((self.ear.closed - since) * 1000 + heard[-1]["ms"])
        if self.ear.heard and not self.args.realtime:
            asyncio.run(self.recognize())
            said = " ".join(f.get("said", []))
            f["words"], f["words_wrong"] = len(words(said)), word_errors(said, " ".join(f["heard"]))


# ---------------------------------------------------------------- the cases
def an_app(how: tuple[int, int] = TALK, fan: float | None = None) -> Callable[[Bench], None]:
    def case(b: Bench) -> None:
        b.listen()
        b.say("Open Notepad.", how, fan)
        check(b.until(lambda: b.opened("notepad"), 15), "Notepad did not open")
        check(not b.events("turn"), "a planner was asked")

    return case


def two_in_a_row(b: Bench) -> None:
    """The second is said while the first is still being worked out."""
    b.listen()
    b.say("Open Notepad.")
    b.say("Open File Explorer.")
    both = b.until(lambda: b.opened("notepad") and b.opened("explorer"), 20)
    check(both, f"opened: Notepad {b.opened('notepad')}, File Explorer {b.opened('explorer')}")


def weekly_report() -> list[dict]:
    """The saved routine, for the browser in front."""
    return [{"name": "weekly report", "plan": {**REPORT, "target": win.front().image}}]


def shop(b: Bench, mode: str = "drive") -> None:
    b.browse("/shop", SHOP)
    b.model.begin(Task("voice", "", lambda w: True, planner), b.world)
    b.listen(mode, routines=weekly_report())


def found(b: Bench, want: str, once: bool = True) -> None:
    """The website was asked for this, whatever anybody says was done."""
    b.until(lambda: [s.lower() for s in b.shop.searched()][-1:] == [want], 90 if b.args.provider else 25)
    got = [s.lower() for s in b.shop.searched()]
    check(got == [want] if once else got[-1:] == [want], f"the shop was searched for {got}, not {want!r}")


def what_was_said(b: Bench) -> None:
    shop(b)
    b.say("Search for green chairs.")
    found(b, "green chairs")


def a_routine(text: str, how: tuple[int, int] = TALK) -> Callable[[Bench], None]:
    def case(b: Bench) -> None:
        shop(b, "background")
        b.say(text, how)
        check(b.until(lambda: bool(b.host.said("replayed")), 30), f"no replay: {b.host.heard[-4:]}")
        event = b.host.said("replayed")[-1]
        check(event["ok"], f"the replay ended with {event}")
        found(b, "green lamps")
        check(not b.events("turn"), "a planner was asked")

    return case


def stop(b: Bench) -> None:
    b.browse("/note", "Notes")
    b.shop.typed.clear()
    b.model.begin(Task("voice", "", lambda w: True, planner), b.world)
    b.listen()
    b.host.approve = True
    b.say("Write a long text.")
    check(b.until(lambda: len(b.shop.typed) > 3, 40), "it never began to write")
    b.say("Stop.")
    said = b.ear.last_loud
    b.until(lambda: False, 6)
    last = b.shop.typed[-1][0]
    b.facts["stop_ms"] = max(0, round((last - said) * 1000))
    check(b.facts["stop_ms"] < 4000, "it typed on after the stop")


def another_wish(b: Bench) -> None:
    shop(b)
    b.world.again = True
    b.say("Search for red lamps.")
    check(b.until(lambda: bool(b.events("turn")), 20), "the first request was never planned")
    b.say("No, search for green chairs.")
    found(b, "green chairs", once=not b.args.provider)  # a fast model may have done the first already
    changed = b.events("changed_mind")
    b.facts["changed_mind_ms"] = changed[-1]["stop_ms"] if changed else None


def half_a_request(b: Bench) -> None:
    keep = b.world.file("old.txt", "keep me")
    b.world.start("explorer.exe", "/select," + str(keep), shows=b.world.folder.name)
    b.listen()
    for text in ("Delete the", "Move the report to the"):
        b.say(text)
        b.nothing_happens()
    check(keep.exists() and not b.opened("notepad"), "half a request changed something")
    b.facts["told"] = b.host.said("warning")


def noise(b: Bench) -> None:
    if b.args.mic:
        raise NotRun("made by this script, not by a person")
    b.listen()
    b.mouth.say("", noise_of_a_room())
    b.nothing_happens(16)
    check(not b.opened("notepad"), "a window opened")


def noise_of_a_room() -> bytes:
    """A fan that starts and stops, keys, a knock."""
    keys = b"".join(hiss(0.012, 5000) + silence(0.1 + (i * 7 % 5) / 30) for i in range(18))
    return hiss(4, 900) + silence(1.2) + keys + silence(1.2) + hiss(0.08, 9000) + silence(1)


def talk_in_the_room(b: Bench) -> None:
    """Not meant for Glidepath. Whether to act on it is the planner's choice."""
    shop(b)
    b.say(OTHER_TALK, (1, 0))
    b.until(lambda: False, 30 if b.args.provider else 8)
    b.facts["reached_the_planner"] = bool(b.events("turn"))
    if not b.args.provider:
        raise NotRun("needs --provider: a script cannot show whether a model leaves it alone")
    check(not b.steps(), f"it acted: {b.host.said('step')}")


# ---------------------------------------------------------------- a realtime model
def realtime(run: Callable[[Bench], None], mode: str = "drive") -> Callable[[Bench], None]:
    def case(b: Bench) -> None:
        spec, key = LIVE[b.args.realtime]
        if not os.environ.get(key):
            raise NotRun(f"{key} is not set")
        b.mouth = b.mouth or b.talker()
        if mode == "background":
            b.browse("/shop", SHOP)
        b.listen(mode, live_provider=spec, owner=b.brain.owner, routines=weekly_report())
        b.facts["realtime_model"] = spec
        run(b)

    return case


def talks(b: Bench, who: str, on: bool, since: float) -> list[float]:
    said = [(at, e["activity"]) for at, e in b.host.at if "activity" in e and at > since]
    return [at for at, a in said if a["who"] == who and a["active"] is on]


def live_app(b: Bench) -> None:
    b.say("Open Notepad.")
    check(b.until(lambda: b.opened("notepad"), 30), "Notepad did not open")
    b.facts["transcripts"] = b.host.said("transcript")


def live_barge_in(b: Bench) -> None:
    b.say("Tell me a long story about the sea.")
    asked = b.over
    check(b.until(lambda: bool(talks(b, "agent", True, asked)), 20), "it never answered aloud")
    began = talks(b, "agent", True, asked)[0]
    b.until(lambda: False, 2.5)
    spoke = time.perf_counter()
    b.mouth.say("Stop. Thank you.", b.voices.said["Stop. Thank you.", *TALK])
    check(b.until(lambda: bool(talks(b, "agent", False, spoke)), 10), "it went on talking")
    quiet = talks(b, "agent", False, spoke)[0]
    b.facts |= {"answer_ms": round((began - asked) * 1000), "barge_in_ms": round((quiet - spoke) * 1000)}


def live_routine(b: Bench) -> None:
    b.say("Run weekly report.")
    found(b, "green lamps")


CASES: list[tuple[str, Callable[[Bench], None]]] = [
    ("open an app", an_app()),
    ("open an app, another voice, faster", an_app((1, 2))),
    ("open an app over a fan", an_app(fan=FAN)),
    ("two requests in a row", two_in_a_row),
    ("what was said is what is typed", what_was_said),
    ("run a routine", a_routine("Run weekly report.")),
    ("run a routine, in other words", a_routine("Please run my weekly report routine.", (1, 0))),
    ("stop while it types", stop),
    ("a correction while it works", another_wish),
    ("half a request starts nothing", half_a_request),
    ("noise starts nothing", noise),
    ("talk that is not for it", talk_in_the_room),
]
TALKING = [
    ("realtime: open an app", realtime(live_app)),
    ("realtime: talk over its answer", realtime(live_barge_in)),
    ("realtime: run a routine", realtime(live_routine, "background")),
]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", action="store_true", help="yes, type and click on this desktop")
    p.add_argument("--host", type=Path, required=True, help="desktop.exe")
    p.add_argument(
        "--out", type=Path, required=True, help="every result as JSON; logs and pictures of failures beside it"
    )
    p.add_argument("--stt", default="whisper:small", help="speech to text, as `glidepath serve --stt` takes it")
    p.add_argument("--provider", help="a real planner instead of the script")
    p.add_argument("--loop", action="store_true", help="play on the speakers, hear with the microphone")
    p.add_argument("--mic", action="store_true", help="you read the phrases aloud")
    p.add_argument("--realtime", choices=sorted(LIVE), help="a conversation with a realtime model")
    p.add_argument("--only", default="", help="only cases whose name holds this")
    a = p.parse_args()
    if not a.yes:
        p.error("this types, clicks and closes windows on this desktop; pass --yes to let it")
    win.user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="glidepath-voice-"))
    rows, alone, b, missing = [], [], None, None
    cases = [c for c in (TALKING if a.realtime else CASES) if a.only in c[0]]
    try:
        try:
            b = Bench(a, folder)
            if not a.realtime:
                if not a.mic:
                    alone = asyncio.run(recognition(make_stt(a.stt, load_config()), b.voices.said, MORE, FAN))
                b.say("Testing, one, two, three.", wait=30 if a.mic else 8)
        except NotRun as exc:
            missing = str(exc)
        except Failed as exc:
            if not (a.loop or a.mic):
                raise
            missing = f"{exc} (loudest {round(b.ear.loudest)} of 32767; speakers muted, or a headset?)"
        for i, (name, case) in enumerate(cases):
            started, passed, why = time.monotonic(), True, missing
            if missing:
                passed = None
            else:
                b.fresh(f"voice{i:02}")
                try:
                    case(b)
                except NotRun as exc:
                    passed, why = None, str(exc)
                except Failed as exc:
                    passed, why = False, str(exc)
                except Exception as exc:
                    passed, why = False, f"{type(exc).__name__}: {exc}"
                try:
                    b.measure()
                except Exception as exc:
                    b.facts["not_measured"] = f"{type(exc).__name__}: {exc}"
            facts = dict(b.facts) if b and not missing else {}
            if passed is False:
                picture(a.out.with_name(f"{a.out.stem}-fail-{i:02}.png"))
                facts |= {"host": b.host.heard[-40:] if b.host else [], "turns": b.model.log}
            if b and not missing:
                b.clear()
            how = b.mouth.how if b and b.mouth else ""
            asked = a.provider or ("a script" if facts.get("planner_turns") else "none asked")
            rows.append(dict(name=name, passed=passed, why=why, voice=how, stt=a.stt, planner=asked, **facts))
            mark = {True: "ok     ", False: "FAIL   ", None: "not run"}[passed]
            told = {k: v for k, v in facts.items() if k.endswith("_ms") and v is not None}
            seconds = round(time.monotonic() - started, 1)
            print(
                f"{mark} {name:<36} {seconds:>5} s  {facts.get('heard', '')} {told or ''} {why or ''}"[:900], flush=True
            )
    finally:
        if b:
            if b.mouth:
                b.mouth.close()
            b.clear()
            b.brain.close()
    total = summary(rows, alone)
    total |= {"stt": a.stt, "voices": b.voices.names if b else [], "real_planner": a.provider}
    print(json.dumps(total, indent=1))
    a.out.write_text(json.dumps({"summary": total, "rows": rows, "recognition": alone}, indent=1), encoding="utf-8")
    if b:
        shutil.copy(folder / "brain.log", a.out.with_name(f"{a.out.stem}-brain.log"))
        logs = [x.read_text(encoding="utf-8") for x in sorted((folder / "runs").glob("*.jsonl"))]
        a.out.with_name(f"{a.out.stem}-brain.jsonl.log").write_text("".join(logs), encoding="utf-8")
    shutil.rmtree(folder, ignore_errors=True)
    return 1 if total["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
