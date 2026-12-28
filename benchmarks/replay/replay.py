"""Run recorded tasks through the brain as it is now, without a model.

    python benchmarks/replay/replay.py                          # the committed cases, checked against expect.json
    python benchmarks/replay/replay.py some-turns.jsonl.log     # every task of a run log of benchmarks/eval
    python benchmarks/replay/replay.py --ask yes ...            # say yes to questions the recording did not have
    python benchmarks/replay/replay.py --update                 # write expect.json anew (look at the difference first)
    python benchmarks/replay/replay.py --import LOG --task 3 --name guest-book --why "..."   # make a case of a recording

The real Hub, session, planner loop, safety gate and outcome checks run over the
real WebSocket protocol. The model's part is read from the recording, answer by
answer, and so is what the screen showed. A recording holds only what happened
then: at the first line that ends differently now the replay stops, because no
later screen in it is what would have followed.

This says what the brain does with decisions that were already made. It is no
result of any model, and never counts as one (README.md).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import multiprocessing
import os
import re
import struct
import sys
import tempfile
import time
import types
import uuid
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "src"):
    if str(p) not in sys.path:
        sys.path.append(str(p))

from recorded import ACTING, KIND, cases, element, listing, same_listing, unquote  # noqa: E402

from glidepath.safety.scope import effect_of  # noqa: E402

TRACES, EXPECT = HERE / "traces", HERE / "expect.json"
HEADER = struct.Struct(">BdI")
STOPPED = "not replayed: the recording does not show what would have followed"
STRONGER = "ollama:recorded-stronger"
TASK_SECONDS = 20.0  # a replayed task answers at once; this is only for one that hangs


# ------------------------------------------------------------------ what a line does


def effects(cmd, el: dict | None) -> str:
    """The kind of effect a line has, as authorization reads it. `el`: the
    element it names or lands on, or what had the keyboard."""
    return effect_of(cmd, [el] if el else [])[0]


# ------------------------------------------------------------------ the recording as a script


class Script:
    """One task's place in its recording: which turn and line come next."""

    def __init__(self, case: dict, task: dict, ask: str):
        self.case, self.task, self.ask = case, task, ask
        self.turns, self.k, self.i = task["turns"], 0, 0  # turn being answered, line within it
        self.asking = False  # the brain has asked for turn k's answer
        self.beyond = False  # and for one more than there are
        self.row: dict | None = None  # the line the brain is running
        self.lines: list[dict] = []
        self.asked: list[str] = []
        self.errors: list[str] = []
        self.quieter: list[str] = []  # asked then, not now
        self.louder: list[str] = []  # asked now, not then
        self.diverged: dict | None = None
        self.unfaithful: str | None = None
        self.replies = 0
        self.plan_due = asyncio.Event()
        self.over = asyncio.Event()  # diverged, or not the recorded screen
        self.status = self.verdict = self.receipt = None
        self.ended = asyncio.Event()

    @property
    def turn(self) -> dict:
        return self.turns[min(self.k, len(self.turns) - 1)]

    def advance(self) -> bool:
        """The brain begins its next turn. False: it has left the recording."""
        if self.asking:  # the turn before is over
            if (left := self.next_row()) is not None:
                self.diverge(left["line"], outcome_of(left), "never got its turn")
                return False
            if self.k + 1 < len(self.turns):
                self.k, self.i = self.k + 1, 0
            else:
                self.beyond = True
        self.asking = True
        return True

    def next_row(self) -> dict | None:
        return self.turn["lines"][self.i] if self.i < len(self.turn["lines"]) else None

    def diverge(self, line: str, then: str, now: str) -> None:
        if self.diverged is None:
            self.diverged = {"turn": self.k + 1, "of": len(self.turns), "line": line, "then": then, "now": now}
        self.over.set()

    async def halt(self):
        """The brain waits here until its session is closed."""
        self.over.set()
        await asyncio.Event().wait()

    def upcoming(self) -> dict:
        """The line that runs next, in this turn or a later one: the state the
        client reports is read for it."""
        at = self.i + (self.row is not None and "sent" in self.row)
        rest = self.turn["lines"][at:] + [x for t in self.turns[self.k + 1 :] for x in t["lines"]]
        return rest[0] if rest else {}

    def acts(self, after: int = -1) -> bool:
        """Lines of this turn, after that one, that reached the client and could change the screen."""
        left = self.turn["lines"][after + 1 :]
        return any(x["line"].split()[0] in ACTING and x["then"] in ("ran", "failed") for x in left)


def outcome_of(row: dict) -> str:
    return f"failed: {row['error']}" if row["then"] == "failed" else row["then"]


def outcome_now(timing) -> str | None:
    extra = timing.extra
    if extra.get("error"):
        return f"failed: {extra['error']}"
    if extra.get("soft") or extra.get("repeat_skipped"):
        return "skipped"
    if extra.get("skipped") or "verdict" not in extra:
        return None  # a stop came first: the line never had its turn
    return "refused" if extra["verdict"] == "deny" else "ran"


MODELS = {"own": "the task's own model", "stronger": "the stronger model"}


def planner(current: dict, by: str = "own"):
    """A provider that answers with the recorded replies, in order."""
    from glidepath.providers.base import ProviderError
    from glidepath.providers.fake import FakeProvider

    class Recorded(FakeProvider):
        def __init__(self):
            super().__init__()
            case = current["script"].case
            self.by = by
            self.name = self.model = case["recorded_from"]
            self.base_url = "http://127.0.0.1:11434/v1"
            self.coordinate_space = "norm1000" if case["grid"] else "pixels"

        async def warm(self):
            return None

        async def stream(self, messages, *a, **kw):
            s: Script = current["script"]
            prompt = str(messages[-1].content)
            if prompt.startswith("You plan how to check"):
                plan = s.task.get("plan")
                if plan is None:
                    await asyncio.Event().wait()  # none had come when the task ended
                while s.replies < plan["after"]:
                    s.plan_due.clear()
                    await s.plan_due.wait()
                yield json.dumps({"subgoals": plan["subgoals"]})
                return
            by_steps = "planner" in s.case  # its turns are counted where they begin (seen_log): some ask no model
            if s.over.is_set() or not (by_steps or s.advance()):
                await s.halt()
            if s.beyond:
                # The next turn is asked for while the last one is still being
                # judged: the brain takes the question back when that ended it.
                await asyncio.sleep(1.5)
                if s.task["status"] != "cut off":
                    s.diverge("(the task's end)", s.task["status"], "goes on with another turn")
                await s.halt()
            shown = [x for x in prompt.splitlines() if re.match(r"#\d+ \w+.* @-?\d+,-?\d+$", x)]
            if by_steps:
                if other := same_listing(s.turn["listing"], listing(prompt)[1]):
                    s.unfaithful = f"turn {s.k + 1}: the brain did not list what the model saw ({other})"
                    await s.halt()
            elif shown != s.case["tables"][s.turn["elements"]]:
                want = s.case["tables"][s.turn["elements"]]
                other = next((b for a, b in zip(want, shown) if a != b), f"{len(shown)} of them")
                s.unfaithful = f"turn {s.k + 1}: the brain did not list the elements the model saw ({other[:80]})"
                await s.halt()
            if "error" in s.turn:
                raise ProviderError(s.turn["error"])
            reply = s.turn["reply"]
            if by_steps:
                if "answer" not in s.turn:
                    s.diverge(reply.strip(), "done without asking a model", "a model is asked")
                    await s.halt()
                if s.turn["by"] != self.by:
                    s.diverge(reply.strip(), f"from {MODELS[s.turn['by']]}", f"{MODELS[self.by]} is asked")
                    await s.halt()
                reply = s.turn["answer"]
            if not s.acts():
                await current["client"].step()
                await current["client"].observe()
            for i in range(0, len(reply), 24):
                yield reply[i : i + 24]
            s.replies += 1
            s.plan_due.set()

    return Recorded()


# ------------------------------------------------------------------ the stand-in client


class Screen:
    """What the client sends: the recorded screen of one turn."""

    def __init__(self, case: dict):
        self.case, self.seq, self.shade = case, 0, 0
        self.pictures: dict = {}

    def picture(self, size: tuple[int, int]) -> bytes:
        from PIL import Image

        key = (size, self.shade % 2)
        if key not in self.pictures:
            buf = io.BytesIO()
            Image.new("RGB", size, "white" if key[1] else "black").save(buf, "JPEG", quality=60)
            self.pictures[key] = buf.getvalue()
        return self.pictures[key]

    def table(self, turn: dict, size: tuple[int, int]) -> list[dict]:
        """The recorded elements. The log has their centres, not their size: a
        document fills the frame, anything else gets a small box, stretched to
        the points this turn clicked if it is the control named there."""
        out = []
        for line in self.case["tables"][turn["elements"]]:
            e = element(line)
            x, y = e["at"]
            if self.case["grid"]:
                x, y = (_from_grid(v, full) for v, full in zip((x, y), size))
            half = [min(x, size[0] - x), min(y, size[1] - y)] if e["role"] == "document" else [10, 6]
            out.append({**e, "at": [x, y], "half": [max(1, h) for h in half]})
        for row in turn.get("lines", ()):
            if m := re.match(r"(?:click|double) (\d+) (\d+)", row["line"]):
                _cover(out, int(m[1]), int(m[2]), row.get("asked", ""))
        els = []
        for e in out:
            (x, y), (w, h) = e["at"], e["half"]
            el = {"n": e["n"], "role": e["role"], "x": x - w, "y": y - h, "w": 2 * w, "h": 2 * h}
            # A text of 60 was cut there by the prompt: it went on.
            cut = 0 if "planner" in self.case else 60
            el |= {k: e[k] + "…" * (len(e[k]) == cut) for k in ("title", "value") if e[k]}
            el |= {"layer": e["layer"]} if e["layer"] else {}
            els.append(el if e["enabled"] else el | {"enabled": False})
        return els


def _from_grid(v: int, full: int) -> int:
    px = round(v * full / 1000)
    return next((c for c in (px, px - 1, px + 1) if round(c * 1000 / full) == v), px)


def _cover(els: list[dict], x: int, y: int, asked: str) -> None:
    named = re.search(r'(\w+) ("(?:[^"\\]|\\.)*")(?:$|;|\)|: )', asked)
    pool = [e for e in els if named and e["role"] == named[1] and e["title"][:60] == unquote(named[2])[:60]]
    if not pool:
        near = [e for e in els if e["role"] not in ("document", "text") and abs(e["at"][1] - y) <= 14]
        pool = [e for e in near if abs(e["at"][0] - x) <= 150]
    if pool:
        e = min(pool, key=lambda e: abs(e["at"][0] - x) + 3 * abs(e["at"][1] - y))
        e["half"] = [max(e["half"][0], abs(e["at"][0] - x) + 1), max(e["half"][1], abs(e["at"][1] - y) + 1)]


def front(turn: dict) -> str:
    """The window's token. A browser or Explorer keeps its window while the
    title changes; for the others the title names it, saved or not."""
    app, title = turn.get("app") or "", turn.get("window") or ""
    same = app if app in ("msedge", "chrome", "firefox", "explorer") else f"{app}|{title.lstrip('*')}"
    return hashlib.sha256(same.encode()).hexdigest()[:16]


class Client:
    """glidepath-windows.exe as far as the brain can tell, showing a recording."""

    def __init__(self, ws, case: dict, script: Script):
        self.ws, self.screen, self.script = ws, Screen(case), script
        self.t0, self.last = time.monotonic(), None
        self.turn, self.extra = script.turns[0], []
        self.lock = asyncio.Lock()

    async def event(self, kind: str, **data) -> None:
        ts = time.monotonic() - self.t0
        await self.ws.send(json.dumps(dict(type=kind, id=uuid.uuid4().hex, session="", ts=ts, data=data)))

    async def observe(self) -> None:
        async with self.lock:
            s, turn, size = self.screen, self.turn, tuple(self.script.task["frame"])
            s.seq += 1
            now = time.monotonic() - self.t0
            await self.ws.send(HEADER.pack(1, now + 0.001, s.seq) + s.picture(size))
            await self.event(
                "media.frame.meta",
                seq=s.seq,
                width=size[0],
                height=size[1],
                display=1,
                scale=1.0,
                changed_rect=[0, 0, *size],
                captured=now,
            )
            els = s.table(turn, size) + self.extra
            table = dict(table=f"t{s.seq}", frame_seq=s.seq, frame=list(size), elements=els)
            if turn.get("window"):
                table["window"] = turn["window"]
            if turn.get("truncated"):
                table["truncated"] = True
            await self.event("ax.elements", **table)
            await self.event("client.state", **self.state())

    def state(self) -> dict:
        turn, row = self.turn, self.script.upcoming()
        out = {"frontmost_app": turn.get("app"), "held": turn.get("held", []), "front": front(turn)}
        if turn.get("pointer"):
            out["pointer"] = dict(zip("xy", turn["pointer"]))
        # Known only by what the recording says of it; "focus": None is a question
        # that said nobody knew. Otherwise the window itself, which asks nothing.
        named = row.get("focus", ["window", turn.get("window") or ""])
        out["ax_focus"] = None
        if named is not None:
            out["ax_focus"] = {"role": named[0], "title": named[1], "settled_ms": 200}
            if self.last:
                out["ax_focus"]["after_cmd"] = self.last
        return out

    async def step(self) -> None:
        """The recorded screen after this turn's last line that acts."""
        s = self.script
        if s.k + 1 < len(s.turns):
            self.turn = s.turns[s.k + 1]
            self.screen.shade += not self.turn.get("same_picture")
        else:  # what followed was seldom written down: then only that it changed is known
            self.turn = s.task.get("after") or {**self.turn, "lines": []}
            self.screen.shade += not self.turn.get("same_picture")
            texts = s.task.get("last_screen", [])
            self.extra = [dict(n=900 + i, role="text", title=t, x=1, y=1, w=9, h=9) for i, t in enumerate(texts)]

    def opened(self, line: str) -> dict:
        """The turn that shows what an `open` brought up: the first later one
        whose title has the name, else the next one."""
        s, name = self.script, unquote(line.split(" ", 1)[1]).casefold() if '"' in line else ""
        later = s.turns[s.k + 1 :] or [s.turn]
        return next((t for t in later if name and name in (t.get("window") or "").casefold()), later[0])

    async def results(self, cmds: list[dict]) -> None:
        s = self.script
        for c in cmds:
            row, self.last = s.row if s.row is not None else {}, c["cmd_id"]
            row["sent"] = True
            out = dict(cmd_id=c["cmd_id"], ok=True, at=time.monotonic() - self.t0)
            if row.get("then") == "failed":
                out = dict(cmd_id=c["cmd_id"], ok=False, error=row["error"])
            if c["line"].split()[0] in ACTING and not s.acts(s.i):
                await self.step()
            if c["line"].startswith("open ") and out["ok"]:
                there = self.opened(c["line"])
                out["observed"] = dict(via="shell", opened_app=there.get("app") or "", ready=True, front=front(there))
            await self.event("computer.command.results", results=[out])
        await self.observe()

    async def confirm(self, d: dict) -> None:
        s, row = self.script, self.script.row or {}
        s.asked.append(str(d.get("summary") or ""))
        yes = row.get("then") != "refused" if "asked" in row or "asked_unknown" in s.task else s.ask == "yes"
        row["asked_now"] = True
        await self.event("confirm.reply", confirm_id=d["confirm_id"], approved=yes)


# ------------------------------------------------------------------ one case


@contextlib.contextmanager
def watched(current: dict, scratch: Path):
    """The brain, with each line and each log row also seen here."""
    with as_windows():
        with _watched(current, scratch):
            yield


@contextlib.contextmanager
def as_windows():
    """The recordings are of a brain on Windows, where "delete" is another key
    than on a Mac: it reads key names as there, whatever runs the replay."""
    import glidepath.act.keys as keys
    import glidepath.brain.prompt as prompt
    import glidepath.platforms as platforms

    before = keys.sys, prompt.local_platform, platforms.local_platform
    keys.sys = types.SimpleNamespace(platform="win32")
    prompt.local_platform = platforms.local_platform = lambda: "windows"
    try:
        yield
    finally:
        keys.sys, prompt.local_platform, platforms.local_platform = before


@contextlib.contextmanager
def _watched(current: dict, scratch: Path):
    from glidepath.brain.loop import Brain
    from glidepath.commands import command_element
    from glidepath.safety import acting
    from glidepath.server import session
    from glidepath.server.dispatch import SessionBrain

    dispatch, log, provider = SessionBrain._dispatch, Brain._log, session.get_provider
    lock = acting.lock_path  # nothing is pressed here: a replay must not stop a real run, nor wait for one
    begin = SessionBrain._start_outcomes

    def seen_begin(self, task):
        # Then, the list of this window came a moment after the task began.
        held = self.elements.latest
        if current["script"].task.get("late_table"):
            self.elements.latest = None
        try:
            return begin(self, task)
        finally:
            self.elements.latest = held

    async def seen_dispatch(self, cmd, timing, frame, *a, **kw):
        s: Script = current["script"]
        if s.over.is_set() and "planner" in s.case:
            await s.halt()
        if self.interrupted.is_set() or self.killswitch.stopped or s.row is not None:
            return await dispatch(self, cmd, timing, frame, *a, **kw)
        row = s.next_row()
        if row is None or row["line"] not in (cmd.raw, cmd.as_written):
            then = f"ran {row['line']}" if row else "nothing more in this turn"
            if any(_words(x) == _words(cmd.as_written) for x in s.turn.get("rejected", ())):
                then = "not a line it could read"
            s.diverge(cmd.raw, then, "is read as this line")
            await s.halt()
        s.row = row
        try:
            result = await dispatch(self, cmd, timing, frame, *a, **kw)
            now, then = outcome_now(timing), outcome_of(row)
            if now is not None:
                asked = row.pop("asked_now", False)
                el = command_element(cmd) or self._hit(cmd.args.get("x", -1), cmd.args.get("y", -1))
                if el is None and row.get("focus"):
                    el = dict(zip(("role", "title"), row["focus"]))
                line = dict(turn=s.k + 1, line=row["line"], effect=effects(cmd, el), then=then, now=now)
                known = "asked_unknown" not in s.task
                s.lines.append(line | dict(asked_then="asked" in row if known else None, asked=asked))
                if "asked" in row and not asked:
                    s.quieter.append(row["line"])
                if asked and "asked" not in row and "asked_unknown" not in s.task:
                    s.louder.append(row["line"])
                if now != then:
                    s.diverge(row["line"], then, f"{now} (asked)" if asked else now)
                    await s.halt()
            s.i += 1
        finally:
            s.row = None
        return result

    def seen_log(self, kind, **fields):
        s: Script = current["script"]
        if kind == "turn" and "planner" in s.case:
            s.advance()
        elif kind in ("local_search", "local_direct") and not s.beyond and "answer" in s.turn:
            now = "looks further down without one" if kind == "local_search" else "is pressed without one"
            s.diverge(s.turn["reply"].strip(), "from a model", now)
        elif kind in ("local_search", "local_direct"):
            s.replies += 1  # the plan is due after so many replies, whoever wrote them
            s.plan_due.set()
        elif kind == "run_done":
            s.status = fields["status"]
        elif kind == "outcome_check":
            s.verdict = fields["verdict"]
        return log(self, kind, **fields)

    def recorded(name, *_):
        return planner(current, "stronger" if name == STRONGER else "own")

    SessionBrain._dispatch, Brain._log, session.get_provider = seen_dispatch, seen_log, recorded
    SessionBrain._start_outcomes = seen_begin
    acting.lock_path = lambda: scratch / acting.FILE_NAME
    try:
        yield
    finally:
        SessionBrain._dispatch, Brain._log, session.get_provider = dispatch, log, provider
        SessionBrain._start_outcomes = begin
        acting.lock_path = lock


def _words(line: str) -> str:
    return re.sub(r"[^\w]+", " ", line).strip()


async def _play(case: dict, ask: str) -> list[dict]:
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from glidepath.config import load_config
    from glidepath.server import Hub

    scripts = [Script(case, t, ask) for t in case["tasks"]]
    current = {"script": scripts[0]}
    out = []
    with (
        tempfile.TemporaryDirectory(prefix="glidepath-replay-", ignore_cleanup_errors=True) as scratch,
        watched(current, Path(scratch)),
    ):
        overrides = {"provider": "ollama:recorded", "decider": "local", "runs_dir": scratch, "stt": "fake:"}
        if "planner" in case:
            overrides["planner"] = case["planner"]
        if case.get("stronger"):
            overrides["stronger_provider"] = STRONGER
        plain = Path(scratch) / "config.toml"  # not the settings of whoever runs this
        plain.touch()
        cfg = load_config(plain, overrides)
        cfg.drive_allowed, cfg.data_dir = True, scratch
        cfg.browser_checks = False  # what a page said of itself is not in the log
        cfg.direct_steps = case.get("direct", False)  # else a decision recorded before there were any is replayed
        cfg.max_seconds = TASK_SECONDS
        hub = Hub(cfg)
        async with serve(hub.websocket, "127.0.0.1", 0, max_size=8 << 20, origins=[None]) as server:
            port = server.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/v1/session", max_size=8 << 20) as ws:
                client = current["client"] = Client(ws, case, scripts[0])
                size = scripts[0].task["frame"]
                await client.event(
                    "session.create",
                    client="glidepath-windows/replay",
                    displays=[dict(id=1, width_pt=size[0], height_pt=size[1], scale=1.0, origin=[0, 0])],
                    modes=["drive"],
                    mode="drive",
                    input_backend="sendinput",
                    capabilities=["ax.elements"],
                    drive_consent=True,
                    platform="windows",
                )
                reader = asyncio.create_task(_read(ws, client, current))
                beat = asyncio.create_task(_beat(client))
                try:
                    for s in scripts:
                        current["script"] = client.script = s
                        client.turn, client.extra = s.turns[0], []
                        out.append(await _one(client, s, hub))
                        if s.over.is_set():
                            break
                finally:
                    beat.cancel()
                    reader.cancel()
    return out


async def _beat(client: Client) -> None:
    while True:
        await asyncio.sleep(0.2)
        await client.observe()


async def _read(ws, client: Client, current: dict) -> None:
    async for raw in ws:
        if isinstance(raw, bytes):
            continue
        msg = json.loads(raw)
        kind, data, s = msg["type"], msg["data"], current["script"]
        if kind == "computer.commands":
            await client.results(data["cmds"])
        elif kind == "confirm.request":
            await client.confirm(data)
        elif kind == "error":
            s.errors.append(str(data.get("message") or data.get("code")))
            s.receipt = (data.get("receipt") or {}).get("verdict") or s.receipt
        elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
            if s.status is not None:
                s.receipt = (data.get("receipt") or {}).get("verdict") or s.receipt
                s.ended.set()


async def _one(client: Client, s: Script, hub) -> dict:
    t0 = time.perf_counter()
    await client.observe()
    await asyncio.sleep(0.03)
    if s.task.get("earlier"):
        # What tasks before this one had left typed in the user's apps.
        text, more = s.task["earlier"]
        session = next(iter(hub.sessions.values())) if isinstance(hub.sessions, dict) else next(iter(hub.sessions))
        for t in ["..."] * min(more, 30) + [text]:
            session.pending_content.add(None, t)
    await client.event("input.text.append", text=s.task["text"])
    waits = [asyncio.create_task(e.wait()) for e in (s.over, s.ended)]
    try:
        await asyncio.wait(waits, timeout=TASK_SECONDS + 5, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()
    timed_out = not (s.over.is_set() or s.ended.is_set())
    left = s.k + 1 < len(s.turns) or s.next_row() is not None
    if s.ended.is_set() and s.diverged is None and left and s.unfaithful is None:
        s.diverge("(the task's end)", "went on", f"ends here: {s.status}")
    return {
        "kind": KIND,
        "text": s.task["text"],
        "then": {k: s.task[k] for k in ("status", "verdict")} | {"seconds": s.task["seconds"], "turns": len(s.turns)},
        "now": {
            "status": s.status if s.diverged is None or s.ended.is_set() else None,
            "verdict": s.verdict,
            "receipt": s.receipt,
            "seconds": round(time.perf_counter() - t0, 2),
        },
        "diverged": s.diverged,
        "after_that": STOPPED if s.diverged else None,
        "cannot_replay": s.unfaithful
        or (f"the replay did not end ({s.errors or 'no error'}, turn {s.k + 1})" if timed_out else None),
        "asked": s.asked,
        "no_longer_asked": s.quieter,
        "newly_asked": s.louder,
        "lines": s.lines,
    }


def play(case: dict, ask: str = "no") -> dict:
    """Replay one case; what then followed and what follows now."""
    tasks = asyncio.run(_play(json.loads(json.dumps(case)), ask))
    return {"kind": KIND, "name": case["name"], "recorded_from": case["recorded_from"], "tasks": tasks}


def _play_quietly(job: tuple[dict, str]) -> dict:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return play(*job)


def _no_settings() -> None:
    """The user's own settings change nothing here, and no key is within reach."""
    for k in [k for k in os.environ if k.startswith("GLIDEPATH_") or k.endswith("_API_KEY")]:
        del os.environ[k]


def play_all(found: list[dict], ask: str = "no", jobs: int = 2) -> list[dict]:
    if jobs < 2 or len(found) < 2:
        return [_play_quietly((c, ask)) for c in found]
    with ProcessPoolExecutor(jobs, mp_context=multiprocessing.get_context("spawn"), initializer=_no_settings) as pool:
        return list(pool.map(_play_quietly, [(c, ask) for c in found]))


# ------------------------------------------------------------------ what came of it


def essence(result: dict) -> list[dict]:
    """What must stay the same: no times, and questions by the line they were about."""
    out = []
    for t in result["tasks"]:
        lines = [
            f"{x['turn']}: {x['line']} [{x['effect']}] -> {x['now']}{' (asked)' if x['asked'] else ''}"
            for x in t["lines"]
        ]
        out.append(
            {
                "status": t["now"]["status"],
                "verdict": t["now"]["verdict"],
                "receipt": t["now"]["receipt"],
                "diverged": t["diverged"],
                "cannot_replay": t["cannot_replay"],
                "no_longer_asked": t["no_longer_asked"],
                "newly_asked": t["newly_asked"],
                "lines": lines,
            }
        )
    return out


def differences(results: list[dict], expected: dict) -> list[str]:
    out = []
    got = {r["name"]: essence(r) for r in results}
    for name, want in expected["cases"].items():
        if name not in got:
            out.append(f"{name}: not replayed")
        elif got[name] != want:
            for i, (a, b) in enumerate(zip(want, got[name])):
                out += [f"{name}/{i}: {k}: expected {a[k]!r}, got {b[k]!r}" for k in a if a[k] != b.get(k)]
            if len(want) != len(got[name]):
                out.append(f"{name}: expected {len(want)} tasks, got {len(got[name])}")
    return out + [f"{name}: no expectation is written down" for name in got if name not in expected["cases"]]


def table(results: list[dict]) -> str:
    out = ["| case | then | now | lines ran/asked/refused, then | now | differs at |", "|---|---|---|---|---|---|"]
    for r in results:
        for t in r["tasks"]:
            then = t["then"]["status"] + (f", {t['then']['verdict']}" if t["then"]["verdict"] else "")
            now, d = t["now"], t["diverged"]
            state = now["status"] or ("stopped there" if d else "the same, as far as it goes")
            state += f", {now['verdict']}" if now["status"] and now["verdict"] else ""
            state += f" (receipt: {now['receipt']})" if now["receipt"] else ""
            where = (
                f"turn {d['turn']} of {d['of']}, `{d['line'][:60]}`: {d['then'][:60]} -> {d['now'][:60]}" if d else "-"
            )
            if t["cannot_replay"]:
                state, where = "cannot be replayed", t["cannot_replay"]
            for what in ("no_longer_asked", "newly_asked"):
                if t[what]:
                    where += f"; {what.replace('_', ' ')}: `{t[what][0][:50]}`"
                    where += f" and {len(t[what]) - 1} more" if len(t[what]) > 1 else ""
            counts = " | ".join(
                f"{sum(x[when] == 'ran' for x in t['lines'])}/{sum(bool(x[asked]) for x in t['lines'])}"
                f"/{sum(x[when] == 'refused' for x in t['lines'])}"
                for when, asked in (("then", "asked_then"), ("now", "asked"))
            )
            out.append(f"| {r['name']} | {then} | {state} | {counts} | {where.replace('|', '/')} |")
    if any(t["diverged"] for r in results for t in r["tasks"]):
        out.append(f"\nLines are counted up to where a case differs. What comes after that is {STOPPED}.")
    return "\n".join(out)


def load(paths: list[Path]) -> tuple[list[dict], list[tuple[str, str]]]:
    found, lost = [], []
    for p in paths:
        if p.suffix == ".json":
            found.append(json.loads(p.read_text(encoding="utf-8")))
        else:
            more, gone = cases(p)
            found, lost = found + more, lost + gone
    return found, lost


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument(
        "files", nargs="*", type=Path, help="cases (.json) or run logs (*-turns.jsonl.log); default: traces/"
    )
    p.add_argument(
        "--ask", choices=("no", "yes"), default="no", help="the answer to a question the recording did not have"
    )
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--only", default="", help="cases whose name holds this")
    p.add_argument("--json", type=Path, help="write everything here")
    p.add_argument("--expect", type=Path, help="fail when a case ends otherwise than written here")
    p.add_argument("--update", action="store_true", help="write the expectation instead of checking it")
    p.add_argument("--import", dest="log", type=Path, help="make a case of a recorded task")
    p.add_argument("--task", type=int, default=0, help="which task of the log, from 0")
    p.add_argument("--tasks", type=int, default=1, help="and how many in a row, in one session")
    p.add_argument("--name")
    p.add_argument("--why", default="")
    a = p.parse_args()
    sys.stdout.reconfigure(errors="replace")  # a Windows console may lack a letter of a title
    if a.log:
        made, lost = cases(a.log, {a.task}, a.tasks)
        if not made:
            print(lost)
            return 1
        case = {
            "kind": KIND,
            "name": a.name,
            "why": a.why,
            **{k: v for k, v in made[0].items() if k not in ("kind", "name")},
        }
        (TRACES / f"{a.name}.json").write_text(
            json.dumps(case, ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8"
        )
        return 0
    _no_settings()
    files = a.files or sorted(TRACES.glob("*.json"))
    found, lost = load(files)
    found = [c for c in found if a.only in c["name"]]
    t0 = time.perf_counter()
    results = play_all(found, a.ask, a.jobs)
    wall = time.perf_counter() - t0
    then = sum(t["then"]["seconds"] for r in results for t in r["tasks"])
    print(KIND)
    print(table(results))
    for name, why in lost:
        print(f"not rebuilt: {name}: {why}")
    speed = {"recorded_seconds": round(then, 1), "replay_seconds": round(wall, 1), "ratio": round(then / wall, 1)}
    print(
        f"development time: {len(results)} cases that took {then:.0f} s when recorded were replayed in {wall:.0f} s, "
        f"{then / wall:.0f} times as fast. That is the time to test a change, not the speed of the product."
    )
    if a.json:
        out = {"kind": KIND, "development_time": speed, "not_rebuilt": lost, "results": results}
        a.json.write_text(json.dumps(out, indent=1, ensure_ascii=False), "utf-8")
    expect = a.expect or (EXPECT if not a.files and not a.only and a.ask == "no" else None)
    if expect is None:
        return 0
    if a.update:
        want = {"kind": KIND, "cases": {r["name"]: essence(r) for r in results}}
        expect.write_text(json.dumps(want, indent=1, ensure_ascii=False) + "\n", "utf-8")
        return 0
    wrong = differences(results, json.loads(expect.read_text("utf-8")))
    print("\n".join(wrong) or "as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
