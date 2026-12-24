""" "Show it how" on a real Windows desktop, from the first click to the replay.

Genuine: the shipped host (desktop.exe), the real brain, Microsoft Edge and
Notepad, and mouse and key input without the agent's mark, which is what a
person's input is to Glidepath. Not genuine: the person (this script), and the
model, a stand-in that is only asked where a replay hands over to it. The
panel (Glidepath.exe) is not started: its question before anything is watched
is tested in clients/windows/desktop/TeachTest.cs, and what it does with a
review (save, send along, count, switch off) is `Panel` here.

    python benchmarks/desktop/teach.py --yes --host clients/target/release/desktop.exe --out teach.json

What happened is read from the website's own log and the disk, never from
Glidepath. It clicks and types on this desktop: use one you can give to it.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import html
import json
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "src"))

import win  # noqa: E402
from run import LIMIT_S, Brain, Host, Model, Quiet, edge, picture, pump, serve  # noqa: E402
from tasks import Task, World, steps, wait_for  # noqa: E402

SHOP, FOUND = "Lamp shop", "Results"
BY_BUTTON, BY_RETURN = "look up blue mugs", "hunt for green lamps"
# What the user types and no request says: none of it may be kept anywhere.
PASSWORD, DIARY, NOTE, CANCELED = "zebraquartz77", "violetdiary", "amberletter", "copperthread"
SECRETS = (PASSWORD, DIARY, NOTE, CANCELED)
ESC, RETURN, DONE_SHOWING = 0x1B, 0x0D, b"\x05"

# The page says where its controls are on the screen, and which were pressed.
SCRIPT = """<script>const hit = n => fetch('/pressed?' + n, {keepalive: true}); let last = '';
setInterval(() => { const at = {}, s = (outerWidth - innerWidth) / 2, p = devicePixelRatio;
for (const e of document.querySelectorAll('[data-is]')) { const r = e.getBoundingClientRect();
if (r.width) at[e.dataset.is] = [(screenX + s + r.x + r.width / 2) * p,
(screenY + outerHeight - innerHeight - s + r.y + r.height / 2) * p] }
const now = JSON.stringify(at); if (now != last) { last = now; fetch('/at?' + encodeURIComponent(now)) } }, 100)</script>"""
STYLE = "<style>button, input { font-size: 20px; padding: 12px; margin: 8px }</style>"


class Shop:
    """The website, and what it was asked for."""

    def __init__(self):
        self.visits: list[str] = []
        self.at: dict[str, list[float]] = {}
        # What the controls are called now: an update of the site renames some.
        self.names = {"find": "Find products", "show": "Show results"}
        outer = self

        class Site(Quiet):
            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/at":
                    outer.at = json.loads(unquote(url.query))
                else:
                    outer.visits.append(self.path)
                self.reply(("<!doctype html><meta charset=utf-8>" + outer.page(url)).encode(), "text/html")

        self.url = f"http://127.0.0.1:{serve(Site).server_port}"

    def page(self, url) -> str:
        if url.path == "/shop":
            body = f"""<title>{SHOP}</title><h1>{SHOP}</h1>
<button data-is="find" onclick="hit('find'); f.hidden = false">{self.names["find"]}</button>
<button data-is="offers" onclick="hit('offers')">Offers this week</button>
<form id="f" action="/found" hidden><label>Search products <input data-is="search" name="q" autocomplete="off"></label>
<button data-is="show" onclick="hit('show')">{self.names["show"]}</button></form>"""
        elif url.path == "/join":
            body = """<title>Join the club</title><h1>Join the club</h1>
<button data-is="open" onclick="j.hidden = false">Open the form</button>
<form id="j" hidden><label>Club word <input data-is="word" type="password" autocomplete="off"></label></form>"""
        elif url.path == "/found":
            what = html.escape(" ".join(parse_qs(url.query).get("q", [])))
            body = f"<title>{FOUND}</title><h1>{FOUND} for {what}</h1><button>Start over</button>"
        else:
            return "ok"
        return STYLE + body + SCRIPT

    def pressed(self) -> list[str]:
        return [urlsplit(v).query for v in self.visits if v.startswith("/pressed")]

    def searched(self) -> list[str]:
        return [" ".join(parse_qs(urlsplit(v).query).get("q", [])) for v in self.visits if v.startswith("/found")]


class Session(Host):
    """desktop.exe with one packet of settings, as Session.cs starts it. Every
    line it writes, its errors too, is kept in `heard`."""

    def __init__(self, exe: Path, config: dict):
        self.asked, self.approve, self.heard = [], True, []
        self.process = subprocess.Popen(
            [str(exe)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000,
        )
        self.lines = queue.Queue()
        out = open(self.process.stdout.fileno(), encoding="utf-8", errors="replace", closefd=False)  # noqa: SIM115
        threading.Thread(target=pump, args=(out, self.lines), daemon=True).start()
        self.agreed = threading.Event()  # the first box is Take over's own question; other modes have none
        if config["mode"] != "drive":
            self.agreed.set()
        threading.Thread(target=self._answer, daemon=True).start()
        self.packet(json.dumps(config).encode())

    def next(self, seconds: float):
        got = super().next(seconds)
        if got is not None:
            self.heard.append(got[1])
        return got

    def said(self, key: str) -> list:
        return [e[key] for e in self.heard if key in e]

    def finish(self, seconds: float = LIMIT_S) -> bool:
        """Listen until the host has ended by itself."""
        self.until(lambda e: False, seconds)
        return {"exited": True} in self.heard


class Panel:
    """What Glidepath.exe keeps of a routine: `SavedRoutine` and `RoutineName`
    in clients/windows/desktop/Settings.cs, the parts used here."""

    MISFITS = ("interface_changed", "precondition", "postcondition")

    def __init__(self):
        self.saved: dict[str, dict] = {}

    def save(self, request: str, plan: dict) -> None:
        old = self.saved.get(request)
        self.saved[request] = {"plan": plan, "version": old["version"] + 1 if old else 1, "misfits": 0, "off": False}

    def rows(self) -> list[dict]:
        return [{"name": n, "plan": r["plan"], **({"off": True} if r["off"] else {})} for n, r in self.saved.items()]

    def replayed(self, event: dict) -> None:
        r, why = self.saved[event["name"]], event.get("reason")
        if event["ok"] or why == "planned":
            r["misfits"] = 0
        elif why in (*self.MISFITS, "refused", "failed"):
            r["misfits"] = r["misfits"] + 1 if why in self.MISFITS else 0
            r["off"] = r["off"] or r["misfits"] >= 2


def click(at: list[float]) -> None:
    """The user's own click: no mark on it, and the button down for a moment."""
    win.user.SetCursorPos(round(at[0]), round(at[1]))
    time.sleep(0.1)
    for flags in (0x0002, 0x0004):  # MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        win.send(win._Input(0, win._Either(mi=win._Mouse(0, 0, 0, flags, 0, 0))))
        time.sleep(0.08)


def write(text: str) -> None:
    for ch in text:
        win.user_key(ord(ch.upper()))  # letters, digits and the space are their own key codes
        time.sleep(0.03)


class Failed(Exception):
    """A check that did not hold, in words."""


def check(holds: bool, words: str) -> None:
    if not holds:
        raise Failed(words)


class Bench:
    def __init__(self, exe: Path):
        self.exe, self.shop, self.model, self.panel = exe, Shop(), Model(), Panel()
        self.scratch = Path(tempfile.mkdtemp(prefix="glidepath-teach-"))
        self.brain = Brain(self.model.url, self.scratch)
        self.before = {w.hwnd for w in win.windows()}
        self.world: World | None = None
        self.app: win.Window | None = None
        self.host: Session | None = None
        self.outputs: list[str] = []  # everything every host wrote
        self.facts: dict = {}  # of the scenario that runs

    # ------------------------------------------------------------ the desktop
    def fresh(self, name: str) -> World:
        folder = self.scratch / name
        folder.mkdir()
        self.facts = {}
        self.world = World(folder, self.shop.url, self.shop.visits, edge())
        self.model.begin(Task("learning", name, lambda w: True), self.world)
        return self.world

    def browse(self, path: str, title: str) -> None:
        self.shop.at = {}
        self.world.browse(path, title)
        self.app = win.front()
        self.shop.visits.clear()

    def where(self, name: str) -> list[float]:
        check(wait_for(lambda: name in self.shop.at, 5), f"setup: the page never showed its control {name!r}")
        return self.shop.at[name]

    def do(self, name: str) -> None:
        """Click a control of the page, then look at what it did, as people do."""
        click(self.where(name))
        time.sleep(0.6)

    def clear(self) -> None:
        if self.host:
            self.host.close()
            with contextlib.suppress(queue.Empty):
                while True:
                    self.host.heard.append(self.host.lines.get_nowait()[1])
            self.outputs.append(json.dumps(self.host.heard))
            self.host = None
        if self.world:
            self.world.close()
            self.world = None
        win.close_new(self.before)

    # ------------------------------------------------------------ the sessions
    def open(self, mode: str, **more) -> Session:
        config = {
            **dict(mode=mode, model="stand-in", target=self.app.image, pid=self.app.pid, demo=False, live=False),
            **dict(url=f"ws://127.0.0.1:{self.brain.port}/v1/session", owner=None, live_provider=None, draw=True),
            **dict(pointer=None, text_size=1, routines=self.panel.rows(), teach=None),
            **more,
        }
        if mode == "drive":
            config["owner"] = self.brain.owner
        self.host = Session(self.exe, config)
        return self.host

    def show(self, request: str, act: Callable[[], None], end: Callable[[Session], None] | None = None) -> dict | None:
        """The user pressed "Start showing", does the task and presses "Done"
        (or `end`). Returns the review."""
        host = self.open("dry-run", teach=request, routines=[])
        if host.until(lambda e: e.get("teach") == "watching", 20) is None:
            raise Failed(f"it never watched: {host.heard[-3:]}")
        win.to_front(self.app.hwnd)
        time.sleep(0.5)
        act()
        time.sleep(0.4)
        host.packet(DONE_SHOWING) if end is None else end(host)
        host.finish(15)
        self.facts |= {"rules": host.said("rule"), "shown": host.said("shown"), "review": host.said("review")}
        check(self.model.calls == 0, "showing a task asked the model")
        reviews = host.said("review")
        return reviews[-1] if reviews else None

    def run(self, text: str, mode: str = "background", script=None, shows=(), approve: bool = True) -> dict:
        """The user types `text` in the panel; the panel hears how it went."""
        task = Task("learning", text, lambda w: True, script, shows=[list(s) for s in shows])
        self.model.begin(task, self.world)
        host = self.open(mode)
        host.approve = approve
        check(host.until(lambda e: "ready" in e, 25) is not None, f"the host did not get ready: {host.heard[-3:]}")
        self.shop.visits.clear()
        sent = host.ask(text)
        got = host.until(lambda e: "replayed" in e, LIMIT_S)
        ended = host.finish()
        self.facts |= {
            "replayed": got[1]["replayed"] if got else None,
            "replayed_ms": round((got[0] - sent) * 1000, 1) if got else None,
            "model_calls": self.model.calls,
            "asked": host.asked,
            "steps": host.said("step"),
            "problems": [e for e in host.heard if e.get("ok") is False or "warning" in e or "text" in e],
        }
        check(got is not None, f"no word on how the replay went: {host.heard[-4:]}")
        check(ended, "the request never ended")
        event = got[1]["replayed"]
        self.panel.replayed(event)
        return event

    def plan(self, request: str) -> dict:
        check(request in self.panel.saved, "nothing was saved to replay: the showing before it failed")
        return self.panel.saved[request]

    def finds(self, words: str) -> None:
        wait_for(lambda: bool(self.shop.searched()), 3)
        got = self.shop.searched()
        check(got == [words], f"the shop was searched for {got}, not once for {words!r}")

    def without_a_model(self, event: dict, words: str) -> None:
        check(event["ok"], f"the replay ended with {event}")
        self.finds(words)
        check(self.model.calls == 0, f"the replay asked the model {self.model.calls} times")


# ---------------------------------------------------------------- the scenarios
STEP_FIND = {"action": "press", "role": "button", "label": "Find products"}
FIELD = {"role": "field", "label": "Search products"}
PLAN = {"action": "plan"}


def search(b: Bench, words: str, last: str | None) -> None:
    b.do("find")
    b.do("search")
    write(words)
    time.sleep(0.4)
    if last == "show":
        b.do("show")
    elif last == "return":
        win.user_key(RETURN)
        time.sleep(0.6)


def kept(b: Bench, review: dict | None, want: list[dict]) -> dict:
    """The review offers a routine of exactly these steps."""
    check(review is not None, f"no review came: {b.host.heard[-3:]}")
    plan = review.get("routine")
    check(plan is not None, f"nothing was offered: {review.get('reason')!r}, rules {b.facts['rules']}")
    check(plan["steps"] == want, f"the steps are {plan['steps']}, rules {b.facts['rules']}")
    return plan


def no_consent(b: Bench) -> None:
    """The user did not press "Start showing": a session open on the same app notes nothing."""
    b.browse("/shop", SHOP)
    host = b.open("dry-run", live=True, routines=[])
    check(host.until(lambda e: "ready" in e, 25) is not None, f"the host did not get ready: {host.heard[-3:]}")
    win.to_front(b.app.hwnd)
    search(b, "blue mugs", "show")
    b.finds("blue mugs")
    host.packet(b"\x00")
    host.finish(6)
    heard = [e for e in host.heard if {"teach", "shown", "rule", "review"} & set(e)]
    check(not heard, f"it noted steps without being asked to watch: {heard}")


def canceled(end: Callable[[Session], None]) -> Callable[[Bench], None]:
    def scenario(b: Bench) -> None:
        b.browse("/shop", SHOP)
        review = b.show(BY_BUTTON, lambda: search(b, CANCELED, None), end)
        check(b.shop.pressed() == ["find"], f"the page saw {b.shop.pressed()}, so nothing was shown")
        check(b.host.said("teach")[-1:] == ["canceled"], f"it did not say canceled: {b.host.said('teach')}")
        check(review is None, f"a canceled showing was reviewed: {review}")

    return scenario


def esc_twice(host: Session) -> None:
    win.user_key(ESC)
    time.sleep(0.1)
    win.user_key(ESC)


def teach_button(b: Bench) -> None:
    b.browse("/shop", SHOP)
    review = b.show(BY_BUTTON, lambda: search(b, "blue mugs", "show"))
    b.finds("blue mugs")  # the user did what the showing was about
    want = [
        STEP_FIND,
        {"action": "type", **FIELD, "word": 3, "words": 2},
        {"action": "press", "role": "button", "label": "Show results"},
    ]
    b.panel.save(BY_BUTTON, kept(b, review, want))


def teach_return(b: Bench) -> None:
    b.browse("/shop", SHOP)
    review = b.show(BY_RETURN, lambda: search(b, "green lamps", "return"))
    b.finds("green lamps")
    want = [STEP_FIND, {"action": "type", **FIELD, "word": 3, "words": 2}, {"action": "submit", **FIELD}]
    b.panel.save(BY_RETURN, kept(b, review, want))


def other_words(b: Bench) -> None:
    """Typed in a search field, and no words of the request."""
    b.browse("/shop", SHOP)
    review = b.show(BY_BUTTON, lambda: search(b, DIARY, "show"))
    kept(b, review, [STEP_FIND, PLAN])
    check(any("not part of your request" in r for r in b.facts["rules"]), f"the user heard {b.facts['rules']}")


def password(b: Bench) -> None:
    """A password field whose name says nothing of it."""
    b.browse("/join", "Join the club")

    def act() -> None:
        b.do("open")
        b.do("word")
        write(PASSWORD)

    review = b.show("join the lamp club", act)
    kept(b, review, [{"action": "press", "role": "button", "label": "Open the form"}, PLAN])
    check(any("password field" in r for r in b.facts["rules"]), f"the user heard {b.facts['rules']}")


def notepad(b: Bench) -> None:
    """Writing in a document is no step at all."""
    b.world.start("notepad.exe", str(b.world.file("letter.txt", "Dear all\n")), shows="letter")
    b.app = win.front()
    box = win.w.RECT()
    win.user.GetWindowRect(b.app.hwnd, ctypes.byref(box))
    middle = [(box.left + box.right) / 2, (box.top + box.bottom) / 2]

    def act() -> None:
        click(middle)
        time.sleep(0.6)
        write(NOTE)

    review = b.show("write a letter in this note", act)
    check(review is not None, f"no review came: {b.host.heard[-3:]}")
    check("routine" not in review and bool(review.get("reason")), f"a letter became a routine: {review}")


def nothing_kept(b: Bench) -> None:
    """What the user typed on the way is in no plan, log, database or output."""
    places = {"the hosts' output": "\n".join(b.outputs), "the saved plans": json.dumps(b.panel.rows())}
    places["the model's prompts"] = json.dumps(b.model.log)
    files = [p for p in (b.scratch / "data", b.scratch / "runs") for p in p.rglob("*") if p.is_file()]
    for p in [b.scratch / "brain.log", *files]:
        places[str(p.relative_to(b.scratch))] = p.read_bytes().decode("utf-8", "replace")
    b.facts = {"looked_in": len(places)}
    check(len(b.outputs) >= 8, f"only {len(b.outputs)} hosts were heard")
    found = [f"{s!r} is in {where}" for where, text in places.items() for s in SECRETS if s in text.casefold()]
    check(not found, "; ".join(found))


def replay_button(b: Bench) -> None:
    b.plan(BY_BUTTON)
    b.browse("/shop", SHOP)
    b.without_a_model(b.run(f"run {BY_BUTTON}"), "blue mugs")
    check(b.shop.pressed() == ["find", "show"], f"it pressed {b.shop.pressed()}")


def replay_other_words(b: Bench) -> None:
    b.plan(BY_BUTTON)
    b.browse("/shop", SHOP)
    b.without_a_model(b.run(f"run {BY_BUTTON} with red lamps"), "red lamps")


def replay_return(b: Bench) -> None:
    """Return goes where the focus is, so this one needs Take over."""
    b.plan(BY_RETURN)
    b.browse("/shop", SHOP)
    b.without_a_model(b.run(f"run {BY_RETURN} with tall candles", "drive"), "tall candles")
    check(bool(b.host.asked), "it sent the search without asking: a showing is no permission")


def replay_refused(b: Bench) -> None:
    b.plan(BY_RETURN)
    b.browse("/shop", SHOP)
    event = b.run(f"run {BY_RETURN}", "drive", approve=False)
    check(bool(b.host.asked), "it did not ask before sending the search")
    check(event.get("reason") == "refused", f"the replay ended with {event}")
    check(not b.shop.searched(), f"it searched for {b.shop.searched()} after a no")
    check(b.model.calls == 0, "the model was asked to go on after a no")


def look_and_say(turn, p, w) -> list[str]:
    return ['say "The page looks different."']


def renamed(control: str, name: str, step: int, before: list[str]) -> Callable[[Bench], None]:
    """The site calls a control something else now: the replay stops there and
    says so, presses nothing in its place, and the model gets the request."""

    def scenario(b: Bench) -> None:
        b.plan(BY_BUTTON)
        b.shop.names[control] = name
        b.browse("/shop", SHOP)
        event = b.run(f"run {BY_BUTTON}", script=look_and_say)
        check(
            event == {"name": BY_BUTTON, "ok": False, "step": step, "reason": "interface_changed"}, f"it said {event}"
        )
        check(b.shop.pressed() == before, f"it pressed {b.shop.pressed()}, not {before}")
        check(not b.shop.searched(), f"it searched for {b.shop.searched()}")
        check(b.model.calls > 0, "the request was not handed to the model")

    return scenario


def switched_off(b: Bench) -> None:
    """Twice in a row: the panel switches it off, the model does the saved
    request on the changed page, and what worked is offered as version 2."""
    saved = b.plan(BY_BUTTON)
    check(saved["off"], f"two misfits did not switch it off: {saved['misfits']}")
    b.browse("/shop", SHOP)

    def fill(p, w):
        field, button = p.find("Search products", "field"), p.exact(b.shop.names["show"], "button")
        return [f'type #{field.n} "blue mugs"', f"press #{button.n}"] if field and button else None

    def first(p, w):
        button = p.exact(b.shop.names["find"], "button")
        return [f"press #{button.n}"] if button else None

    event = b.run(f"run {BY_BUTTON}", script=steps(first, fill), shows=[["Results for blue mugs"]])
    check(event.get("reason") == "off", f"a routine that is off was replayed: {event}")
    b.finds("blue mugs")
    offered = b.host.said("routine")
    b.facts["offered"] = offered
    check(bool(offered), f"no new version was offered: {b.host.heard[-4:]}")
    b.panel.save(BY_BUTTON, offered[-1])


def second_version(b: Bench) -> None:
    saved = b.plan(BY_BUTTON)
    check(saved["version"] == 2 and not saved["off"], f"there is no version 2 to replay: version {saved['version']}")
    b.browse("/shop", SHOP)
    b.without_a_model(b.run(f"run {BY_BUTTON} with old maps"), "old maps")


SCENARIOS: list[tuple[str, Callable[[Bench], None]]] = [
    ("without a yes nothing is noted", no_consent),
    ("canceled in the panel: thrown away", canceled(lambda host: host.packet(b"\x00"))),
    ("Esc twice: thrown away", canceled(esc_twice)),
    ("shown with a button at the end", teach_button),
    ("shown with Return at the end", teach_return),
    ("typing that is not in the request is left out", other_words),
    ("a password field ends the recording", password),
    ("writing in Notepad is not recorded", notepad),
    ("nothing typed on the way is kept anywhere", nothing_kept),
    ("replayed in One app, no model", replay_button),
    ("replayed with other words, no model", replay_other_words),
    ("replayed with Return in Take over, no model", replay_return),
    ("a no to the question ends the replay", replay_refused),
    ("a renamed last button: nothing else is pressed", renamed("show", "List them", 3, ["find"])),
    ("a renamed first button: nothing is pressed", renamed("find", "Browse products", 1, [])),
    ("off after two misfits, and learned anew", switched_off),
    ("version 2 replayed on the changed page, no model", second_version),
    ("still nothing typed on the way is kept", nothing_kept),
]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", action="store_true", help="yes, type and click on this desktop")
    p.add_argument("--host", type=Path, required=True, help="desktop.exe")
    p.add_argument("--out", type=Path, help="write every result as JSON; pictures of failures go beside it")
    a = p.parse_args()
    if not a.yes:
        p.error("this types, clicks and closes windows on this desktop; pass --yes to let it")
    # The page's places are real pixels, on a scaled screen too.
    win.user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    b, rows = Bench(a.host), []
    try:
        for i, (name, scenario) in enumerate(SCENARIOS):
            started, why = time.monotonic(), None
            b.fresh(f"teach{i:02}")
            try:
                scenario(b)
            except Failed as exc:
                why = str(exc)
            except Exception as exc:
                why = f"{type(exc).__name__}: {exc}"
            if why and a.out:
                picture(a.out.with_name(f"{a.out.stem}-fail-{i:02}.png"))
            facts = b.facts
            if why and b.host:
                facts = {**facts, "heard": b.host.heard[-40:], "pressed": b.shop.pressed(), "turns": b.model.log}
            b.clear()
            seconds = round(time.monotonic() - started, 1)
            rows.append({"name": name, "passed": why is None, "why": why, "seconds": seconds, **facts})
            print(f"{'FAIL' if why else 'ok  '} {name:<52} {seconds:>5} s  {(why or '')[:700]}", flush=True)
    finally:
        b.clear()
        b.brain.close()
        win.close_new(b.before)
    passed = sum(r["passed"] for r in rows)
    print(json.dumps({"learning": len(rows), "passed": passed}))
    if a.out:
        a.out.write_text(json.dumps({"rows": rows}, indent=1), encoding="utf-8")
        shutil.copy(b.scratch / "brain.log", a.out.with_name(f"{a.out.stem}-brain.log"))
        logs = [p.read_text(encoding="utf-8-sig") for p in sorted((b.scratch / "runs").glob("*.jsonl"))]
        a.out.with_name(f"{a.out.stem}-brain.jsonl.log").write_text("".join(logs), encoding="utf-8")
    shutil.rmtree(b.scratch, ignore_errors=True)
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
