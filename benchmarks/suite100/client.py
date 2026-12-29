"""The simulated Windows client and the scripted user of the 100-task suite.

The real Hub, Session, Brain, instant grammar, speech path (silence and stop
checks, transcript clean-up), Live agent and resolver, safety gate, dispatch,
outcome checks and routines run in this process and are spoken to over the
real WebSocket protocol. Stand-ins, and only these: the desktop (desk.py), the
planner's model (`Planner`), the speech-to-text service (`Transcriber`), the
realtime model of hands-free mode (`LiveModel`) and the user (each task's
`user` script). There is no key, network, screen, microphone or input.

`Client` keeps what the client side of the wire sees: lines, refusals,
confirmations, task states and when each arrived (time.perf_counter). A task's
outcome check gets the simulated desktop and this record, never the planner's
own `done`.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
import types
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import harness
from glidepath.live.base import LiveEvent
from glidepath.live.fake import FakeLiveBackend
from simdesk import H, W, image_name

from .desk import COVERED, DRAW_VERBS, Desk

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
RATE = 24_000
CHUNK = int(RATE * 0.04) * 2  # 40 ms of PCM16, as the app sends it
ACTING = harness.ACTING | {"release", "move"}
FINAL = ("done", "stopped")
INTERRUPTED = "bad_command: interrupted by the user"  # clients/core/src/session.rs
PLAN_PROMPT = "You plan how to check a computer task"


@dataclass
class Out(harness.Outcome):
    """harness.Outcome plus what this suite measures."""

    drawn: list = field(default_factory=list)
    transcripts: list[tuple[str, str]] = field(default_factory=list)  # hands-free: (role, text)
    live_on: bool = False
    requests: list[dict] = field(default_factory=list)
    cancels: list[dict] = field(default_factory=list)
    live_replies: int = 0  # answers of the realtime model
    chars_in: int = 0
    chars_out: int = 0
    images: int = 0  # frames given to a model
    audio_s: float = 0.0  # speech audio given to a model
    trouble: list[str] = field(default_factory=list)  # the scripted user could not do its part


@dataclass
class Run:
    """One task being run: what the stand-ins share."""

    task: Any
    desk: Desk
    out: Out
    fail: list[str]
    words: deque = field(default_factory=deque)  # what the user says next, for the stand-ins that hear it
    live: LiveModel | None = None
    prompts: list[str] = field(default_factory=list)  # what the planner was sent, for the suite's own tests


# ------------------------------------------------------------------ stand-in models


class Planner(harness.SimPlanner):
    """The planner's model. `task.plan(desk, turn, prompt)` writes the turn's
    lines; newer tasks read the element table from the prompt only (`see`)."""

    def __init__(self, run: Run):
        super().__init__(run.desk, run.task.plan, run.task.checks, [0], run.fail)
        self.run = run

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        prompt = "\n".join(str(getattr(m, "content", m)) for m in messages)
        out = self.run.out
        out.model_calls += 1
        out.chars_in += len(prompt)
        out.images += len(images)
        if PLAN_PROMPT not in prompt:
            self.run.prompts.append(prompt)
            if self.run.task.think_s:
                await asyncio.sleep(self.run.task.think_s)
        async for text in super().stream(messages, images=images, tools=tools, max_tokens=max_tokens):
            out.chars_out += len(text)
            yield text


class Transcriber:
    """Speech to text: the words the scripted user said, whatever the audio."""

    name = "stand-in"

    def __init__(self, run: Run):
        self.run = run

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.run.out.audio_s += len(pcm) / 2 / rate
        return self.run.words.popleft()


class LiveModel(FakeLiveBackend):
    """The realtime model of hands-free mode. It finds the end of speech in the
    audio it is sent (FakeLiveBackend), then `task.live(desk, heard, results)`
    returns its tool calls [(name, args)], its spoken answer (a string) or
    nothing. Speech while it works stops its reply and cancels its running tool
    calls, as Gemini Live does (toolCallCancellation)."""

    def __init__(self, run: Run, silence_ms: int):
        super().__init__("stand-in", script=[], silence_ms=silence_ms)
        self.run = run
        self.heard: list[str] = []
        self.waiting: dict[str, asyncio.Future] = {}
        self.answering: asyncio.Task | None = None
        self.notes: list[str] = []
        run.live = self

    @property
    def busy(self) -> bool:
        return self.answering is not None and not self.answering.done()

    async def connect(self, system, tools) -> None:
        await super().connect(system, tools)
        self.run.out.chars_in += len(system) + sum(
            len(json.dumps([t.name, t.description, t.parameters])) for t in tools
        )

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        self.run.out.audio_s += len(pcm) / 2 / rate
        was = self._speaking
        queued = self.q
        self.q = asyncio.Queue()  # FakeLiveBackend's own events carry placeholder words
        try:
            await super().send_audio(pcm, rate)
        finally:
            self.q = queued
        if self._speaking and not was:
            await self.q.put(LiveEvent("activity", active=True))
            await self._barge_in()
        elif was and not self._speaking:
            words = self.run.words.popleft()
            await self.q.put(LiveEvent("activity", active=False))
            await self.q.put(LiveEvent("transcript_in", text=words, final=True))
            self._hear(words)

    async def _barge_in(self) -> None:
        if not self.busy:
            return
        self.answering.cancel()
        await self.q.put(LiveEvent("interrupted"))
        if self.waiting:
            await self.q.put(LiveEvent("tool_cancel", args={"ids": list(self.waiting)}))
            self.waiting.clear()

    def _hear(self, words: str) -> None:
        self.run.out.chars_in += len(words)
        self.heard.append(words)
        self.answering = asyncio.create_task(self._answer())

    async def _answer(self) -> None:
        results: list[dict] = []
        for _ in range(8):
            if self.run.task.think_s:
                await asyncio.sleep(self.run.task.think_s)
            self.run.out.live_replies += 1
            reply = self.run.task.live(self.run.desk, self.heard, results)
            if not reply or isinstance(reply, str):
                if reply:
                    self.run.out.chars_out += len(reply)
                    await self.q.put(LiveEvent("transcript_out", text=reply))
                break
            futures = []
            for name, args in reply:
                self._calls += 1
                key = f"call_{self._calls}"
                self.run.out.chars_out += len(name) + len(json.dumps(args))
                self.waiting[key] = asyncio.get_running_loop().create_future()
                futures.append(self.waiting[key])
                await self.q.put(LiveEvent("tool_call", call_id=key, name=name, args=dict(args)))
            results += [await f for f in futures]
        await self.q.put(LiveEvent("turn_complete"))

    async def send_frame(self, frame, note: str = "") -> bool:
        self.run.out.images += 1
        return await super().send_frame(frame, note)

    async def send_text(self, text: str) -> None:
        if text.startswith("[Glidepath note]"):
            self.run.out.chars_in += len(text)
            self.notes.append(text)
        else:
            self._hear(text)  # typed into the conversation

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        self.run.out.chars_in += len(json.dumps(result))
        self.results.append((name, result))
        future = self.waiting.pop(call_id, None)
        if future is not None and not future.done():
            future.set_result(result)


# ------------------------------------------------------------------ what the planner was shown

_ROW = re.compile(r'^\s*#(\d+) (\w+)(?: "((?:[^"\\]|\\.)*)")?(.*?) @(-?\d+),(-?\d+)', re.M)


def see(prompt: str) -> list[dict]:
    """The newest element table in a planner prompt: what the brain told the
    model, which can be older than the simulated desktop."""
    at = prompt.rfind("Elements (accessibility")
    rows = []
    for m in _ROW.finditer(prompt[at:] if at >= 0 else ""):
        value = re.search(r'= "((?:[^"\\]|\\.)*)"', m[4])
        name = (m[3] or "").replace('\\"', '"')
        rows.append(dict(n=int(m[1]), role=m[2], name=name, value=value[1] if value else "", x=int(m[5]), y=int(m[6])))
    return rows


def pick(prompt: str, role: str, *names: str) -> dict | None:
    """The element a model would pick from the table it was given: the exact
    name first, then one that contains it."""
    rows = [r for r in see(prompt) if r["role"] == role]
    for name in names:
        for r in rows:
            if r["name"] == name:
                return r
        for r in rows:
            if name and name.lower() in r["name"].lower():
                return r
    return None


# ------------------------------------------------------------------ the client


def pcm(name: str) -> bytes:
    from glidepath.audio import read_wav
    from glidepath.audio.sources import resample

    for folder in ("voice-bench", "voice"):
        path = FIXTURES / folder / f"{name}.wav"
        if path.exists():
            data, rate = read_wav(path)
            return resample(data, rate, RATE)
    raise FileNotFoundError(name)


class Client:
    """glidepath-windows.exe, simulated, plus the hands of the scripted user."""

    def __init__(self, ws, run: Run, routines: list[dict] | None):
        self.ws, self.run, self.desk, self.out, self.task = ws, run, run.desk, run.out, run.task
        self.routines = routines
        self.t0 = time.perf_counter()
        self.seq = 0
        self.tables: dict[str, list[dict]] = {}
        self.fronts: dict[int, str | None] = {}  # frame -> the app whose window was in front
        self.states: dict[int, str] = {}
        self.titles: dict[int, str] = {}
        self.label = ""
        self.orders: asyncio.Queue[dict] = asyncio.Queue()
        self.running = False  # a line is being run
        self.dropped = asyncio.Event()
        self.last_event = 0.0
        self.last_cmd = ""
        self.lines_seen = 0  # acting lines that arrived
        self.acted = 0  # acting lines that ran
        self.confirming: str | None = None
        self.pausing = False  # this client took over: nothing is run until the next request
        self.ready = asyncio.Event()
        self.background: set[asyncio.Task] = set()

    def now(self) -> float:
        return time.perf_counter() - self.t0

    async def event(self, type_: str, **data) -> None:
        await self.ws.send(json.dumps(dict(type=type_, id=uuid.uuid4().hex, session="", ts=self.now(), data=data)))

    async def observe(self) -> None:
        """A frame, the front window's element table and the client state."""
        desk = self.desk
        self.seq += 1
        seq = self.seq
        self.fronts[seq] = desk.front.app if desk.front else None
        # Captured first, then stamped, as the real client does: the brain ignores
        # a capture time later than the frame's own and waits for the next frame.
        captured = self.now()
        image = desk.render()
        await self.ws.send(harness.HEADER.pack(1, self.now(), seq) + image)
        await self.event(
            "media.frame.meta",
            seq=seq,
            width=W,
            height=H,
            display=1,
            scale=1.0,
            changed_rect=[0, 0, W, H],
            captured=captured,
        )
        front = desk.front
        if front is not None and front.hung:
            front.hung -= 1  # this app did not answer the read in time
        else:
            self.tables[f"t{seq}"] = els = desk.elements()
            await self.event("ax.elements", table=f"t{seq}", frame_seq=seq, frame=[W, H], elements=els)
        state = desk.state()
        if "ax_focus" in state and self.last_cmd:
            state["ax_focus"].update(after_cmd=self.last_cmd, settled_ms=200)
        await self.event("client.state", **state)

    async def start(self) -> None:
        capabilities = ["ax.query", "ax.elements", "draw"] + (["routines"] if self.routines is not None else [])
        await self.event(
            "session.create",
            client="glidepath-windows/sim",
            displays=[dict(id=1, width_pt=W, height_pt=H, scale=1.0, origin=[0, 0])],
            modes=["dry-run", "background", "drive", "guide"],
            mode=self.task.mode,
            input_backend="sendinput",
            capabilities=capabilities,
            **({"target_app": self.desk.target_app} if self.desk.target_app else {}),
            drive_consent=True,
            platform="windows",
        )
        if self.routines is not None:
            await self.event("routines.set", routines=self.routines)
        if self.task.memory:
            await self.event("memory.set", text=self.task.memory)
        self._spawn(self._read())
        self._spawn(self._act())
        async with asyncio.timeout(5):
            await self.ready.wait()
        await self.observe()
        self._spawn(self._heartbeat())
        await asyncio.sleep(0.02)

    def _spawn(self, coro) -> None:
        from websockets.exceptions import ConnectionClosed

        async def quiet():
            try:
                await coro
            except ConnectionClosed:
                pass
            except Exception as exc:  # a bug in the bench is a failed task, never a silent pass
                self.out.trouble.append(f"client: {type(exc).__name__}: {exc}")

        task = asyncio.create_task(quiet())
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    async def close(self) -> None:
        for t in list(self.background):
            t.cancel()
        await asyncio.gather(*self.background, return_exceptions=True)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            await self.observe()

    # -------------------------------------------------------------- what the brain sends

    async def _read(self) -> None:
        async for raw in self.ws:
            if isinstance(raw, bytes):
                continue
            msg = json.loads(raw)
            kind, d = msg["type"], msg["data"]
            handler = getattr(self, "_on_" + kind.replace(".", "_"), None)
            if handler is not None:
                self.last_event = self.now()
                await handler(d)

    async def _on_session_created(self, d) -> None:
        self.ready.set()

    async def _on_computer_label_updated(self, d) -> None:
        self.label = d["label"]
        if self.label in ("Paused", "Listening"):
            self.dropped.set()
        if self.label == "Paused":
            for c in self.out.cancels:
                if c["ack_ms"] is None:
                    c["ack_ms"] = (self.now() - c["at"]) * 1000

    async def _on_task_updated(self, d) -> None:
        key = d["task_id"]
        if d.get("routine"):
            self.out.routine = d["routine"]
        if key not in self.states and self.out.requests:
            self.out.requests[-1]["tasks"].append(key)
        self.states[key], self.titles[key] = d.get("state"), str(d.get("title", ""))

    async def _on_error(self, d) -> None:
        self.out.errors.append(str(d.get("message") or d.get("code")))
        if self.out.requests:
            self.out.requests[-1]["errors"].append(str(d.get("code")))

    async def _on_say(self, d) -> None:
        self.out.said.append(str(d.get("text", "")))

    async def _on_live_state(self, d) -> None:
        self.out.live_on = d.get("on") is True

    async def _on_live_transcript(self, d) -> None:
        if d.get("final"):
            self.out.transcripts.append((str(d.get("role")), str(d.get("text"))))

    async def _on_ax_query(self, d) -> None:
        front = self.desk.front
        await self.event(
            "ax.result",
            query_id=d["query_id"],
            elements=self.desk.elements(),
            windows=[[0, 0, W, H]] if front else [],
            frame=[W, H],
            app=image_name(front.app) if front else None,
        )

    async def _on_computer_safety_finished(self, d) -> None:
        if d.get("outcome") == "block":
            self.out.blocked.append(str(d.get("reason")))

    async def _on_confirm_request(self, d) -> None:
        what = str(d.get("summary") or "")
        self.out.confirmations.append(what)
        self.confirming = what
        approve = self.task.approve
        yes = approve(what, self.desk) if callable(approve) else approve
        await self.observe()  # answering may have changed the desktop
        if yes in ("click", "esc"):  # the user takes over instead of answering
            await self.stop(yes)
        elif yes is not None:
            await self.event("confirm.reply", confirm_id=d["confirm_id"], approved=yes is True)
        self.confirming = None

    async def _on_computer_commands(self, d) -> None:
        self.orders.put_nowait(d)

    async def _act(self) -> None:
        """Runs the brain's lines one after another, beside the reader: a stop
        or a cancel gets through while a line still waits."""
        while True:
            self.running = False
            d = await self.orders.get()
            self.running = True
            await self._run_lines(d)
            self.last_event = self.now()

    async def _wait(self, ms: float) -> str | None:
        """`wait`: ends early when the user stops or the brain lets go
        (Listening and Paused tell a client to drop what it is doing)."""
        self.dropped.clear()
        try:
            async with asyncio.timeout(ms / 1000):
                await self.dropped.wait()
        except TimeoutError:
            return None
        return "interrupted"

    async def _run_lines(self, d) -> None:
        results = []
        for c in d["cmds"]:
            line = c["line"]
            verb = line.split()[0]
            self.last_cmd = c["cmd_id"]
            acting = verb in ACTING
            why = None
            if acting:
                self.lines_seen += 1
                for stop in self.out.cancels[-1:]:
                    if stop["open"]:
                        stop["lines"] += 1
                        stop["late"] += stop["ack_ms"] is not None
                        stop["last_line_ms"] = (self.now() - stop["at"]) * 1000
            if self.pausing:
                why = "interrupted"
            elif acting and self.task.on_line is not None:
                why = self.task.on_line(self, self.lines_seen, line)
                if inspect.isawaitable(why):
                    why = await why
            if why is None:
                why = await self._wait(float(line.split()[1])) if verb == "wait" else self._do(c, line, verb)
            if why:
                self.out.refused.append((line, why))
                results.append(dict(cmd_id=c["cmd_id"], ok=False, error=why))
                continue
            self.out.posted.append(line)
            done = dict(cmd_id=c["cmd_id"], ok=True, at=self.now())
            if verb == "open" and self.desk.front is not None:
                done["observed"] = dict(via="shell", opened_app=image_name(self.desk.front.app), ready=True)
            results.append(done)
            if acting:
                self.acted += 1
                if self.out.cancels and self.out.cancels[-1]["open"]:
                    self.out.posted_after_stop += 1
            useful = acting and verb != "move" or verb in DRAW_VERBS - {"clear", "erase"}
            if useful and self.out.first_action_ms is None and self.out.requests:
                self.out.first_action_ms = (self.now() - self.out.requests[-1]["sent"]) * 1000
        await self.event("computer.command.results", results=results)
        await self.observe()

    def _do(self, c: dict, line: str, verb: str) -> str | None:
        """Run one line as glidepath-windows.exe would, or say why not."""
        desk = self.desk
        element = None
        if ref := c.get("element"):
            old = next((e for e in self.tables.get(ref["table"]) or [] if e["n"] == ref["n"]), None)
            same = ("role", "title", "x", "y", "w", "h")
            if old is not None:
                element = next((e for e in desk.elements() if all(e.get(k) == old.get(k) for k in same)), None)
            if element is None:
                return "stale_target"
        elif verb in ("click", "double", "drag", "scroll"):
            seen, now = self.fronts.get(c["frame_seq"]), desk.front.app if desk.front else None
            if seen is not None and seen != now:
                return COVERED
        expect, front = c.get("expect") or {}, desk.front
        if expect.get("front") and (front is None or expect["front"] != f"{front.hwnd:016x}"):
            return "context_changed: another window is in front"
        if want := expect.get("focus"):
            focus = desk.state().get("ax_focus") or {}
            if any((focus.get(k) or "") != v for k, v in want.items()):
                return "context_changed: another control has the focus"
        return desk.apply(line, element)

    # -------------------------------------------------------------- what the user does

    def _request(self, kind: str, words: str) -> None:
        self.pausing = False
        for c in self.out.cancels:
            c["open"] = False
        self.out.requests.append(dict(kind=kind, words=words, sent=self.now(), tasks=[], errors=[], end=None))

    async def ask(self, words: str, *, wait: bool = True) -> None:
        """Type a request."""
        self._request("typed", words)
        await self.event("input.text.append", text=words)
        if wait:
            await self.ended()

    async def talk(
        self, words: str, *, audio: str = "scroll", pointer: tuple[int, int] | None = None, wait: bool = True
    ) -> None:
        """Hold the talk keys, speak, let go. A real recording is sent; the
        stand-in transcriber gives `words` for it. Sent faster than real time:
        measured times start when the keys are let go."""
        data = pcm(audio) if audio else bytes(CHUNK * 25)  # no audio: one second of silence
        if audio:
            self.run.words.append(words)
        for i in range(0, len(data), CHUNK):
            self.seq += 1
            await self.ws.send(harness.HEADER.pack(2, self.now(), self.seq) + data[i : i + CHUNK])
        stop = words.strip(" .!").lower() in ("stop", "arrête")
        if stop:
            self._cancel("spoken stop")
        else:
            self._request("push to talk", words)
        point = {"pointer": {"x": pointer[0], "y": pointer[1]}} if pointer else {}
        await self.event("input.audio.end", **point)
        if wait:
            await self.ended()

    async def hands_free(self) -> None:
        """Turn hands-free mode on."""
        await self.event("live.start", speak=False)
        await self.until(lambda: self.out.live_on and self.run.live is not None)

    async def speak(self, words: str, *, wait: bool = True, stop: bool = False) -> None:
        """Say something in hands-free mode. The speech is sent faster than
        real time, the silence after it in real time, because the end of
        speech is found in it; measured times start where the voice ends."""
        self.run.words.append(words)
        data = pcm("click")
        step = [data[i : i + CHUNK] for i in range(0, len(data), CHUNK)]
        voiced = max(i for i, c in enumerate(step) if _loud(c))
        for c in step[: voiced + 1]:
            self.seq += 1
            await self.ws.send(harness.HEADER.pack(2, self.now(), self.seq) + c)
        if stop:
            self._cancel("hands-free stop")
        else:
            self._request("hands-free", words)
        heard = len(self.run.live.heard)
        for _ in range(12):
            await asyncio.sleep(0.04)
            self.seq += 1
            await self.ws.send(harness.HEADER.pack(2, self.now(), self.seq) + bytes(CHUNK))
        await self.until(lambda: len(self.run.live.heard) > heard)
        if wait:
            await self.ended()

    def _cancel(self, kind: str) -> dict:
        self.out.cancels.append(
            dict(kind=kind, at=self.now(), ack_ms=None, last_line_ms=None, lines=0, late=0, open=True)
        )
        return self.out.cancels[-1]

    async def stop(self, how: str = "click", in_flight: tuple[str, ...] = ()) -> None:
        """The user's own input while the agent acts (`click`), or Esc twice
        (`esc`). The client stops at once and tells the brain."""
        self._cancel({"click": "own click", "esc": "Esc twice"}[how])
        # Like the real client: after Esc twice nothing runs until the next
        # request; the user's own click drops only the lines it already has.
        self.pausing = how == "esc"
        self.dropped.set()
        released = ["mouse_left"] if self.desk.mouse_down else []
        if released:
            self.desk.press_mouse(False)
        scope = "escape" if how == "esc" else "user-input"
        await self.event("computer.input.nack", scope=scope, cmd_ids=list(in_flight), released=released)

    async def by_hand(self, what: str, act: Callable[[Desk], Any]) -> None:
        """The user does something on the desktop."""
        act(self.desk)
        self.desk.by_hand(what)
        await self.observe()

    async def clear_drawings(self) -> None:
        """One Esc with drawings on screen: the client removes them and says so."""
        ids = [m.id for m in self.desk.overlay if m.id]
        self.desk.overlay.clear()
        await self.event("draw.event", kind="cleared", ids=ids, by="user")

    async def until(self, true: Callable[[], bool], timeout: float = 6.0) -> None:
        end = time.perf_counter() + timeout
        while not true():
            if time.perf_counter() > end:
                raise TimeoutError(f"the scripted user waited {timeout:.0f} s in vain")
            await asyncio.sleep(0.004)

    def settled(self) -> bool:
        """Every task ended, nothing answers, and nothing came for a moment."""
        req = self.out.requests[-1] if self.out.requests else None
        live = self.run.live
        if self.running or self.orders.qsize() or live is not None and (live.busy or live.q.qsize()):
            return False
        if req is not None and not req["tasks"] and not req["errors"] and req["kind"] != "hands-free":
            return False  # the request has not been picked up yet
        if self.out.cancels and self.out.cancels[-1]["open"] and self.out.cancels[-1]["ack_ms"] is None:
            return False  # the stop is on its way
        if any(s not in FINAL for s in self.states.values()) or self.label not in ("Listening", "Paused"):
            return False
        # An instant step that failed hands over to the planner right after it ended.
        handing_over = req and req["tasks"] and not req["errors"] and self.states[req["tasks"][-1]] == "stopped"
        return self.now() - self.last_event > (0.3 if handing_over and not self.pausing else 0.12)

    async def ended(self, timeout: float = 15.0) -> None:
        """Until the brain is done with everything asked so far."""
        await self.until(self.settled, timeout)
        for r in self.out.requests:
            r["end"] = r["end"] or max(self.last_event, r["sent"])


def _loud(chunk: bytes) -> bool:
    from glidepath.live.agent import voiced

    return voiced(chunk)


def busy_ms(spans: list[tuple[float, float]]) -> float:
    """The time in which at least one request was open: a question asked while
    a task runs does not count twice, and the user's own time between requests
    does not count. A run that was given up counts until then."""
    total, until = 0.0, 0.0
    for start, end in sorted(spans):
        total += max(0.0, end - max(start, until))
        until = max(until, end)
    return total * 1000


async def types_it(c: Client) -> None:
    """The user of most tasks: type the request, wait."""
    await c.ask(c.task.text)


class SuiteBench(harness.Bench):
    """One Hub for many tasks; each task is one fresh client session."""

    async def __aenter__(self):
        import glidepath.act.keys as keys
        import glidepath.brain.prompt as prompt
        import glidepath.live.fake as live_fake
        import glidepath.platforms as platforms
        import glidepath.providers.fake as fake
        import glidepath.server.session as session
        from glidepath.safety import acting

        await super().__aenter__()
        self.hub.cfg.live_provider = "fake:stand-in"
        self._undo: list[tuple[Any, str, Any]] = []

        def patch(owner, name: str, value) -> None:
            self._undo.append((owner, name, getattr(owner, name)))
            setattr(owner, name, value)

        patch(fake, "create", lambda model, config: Planner(self.now_running))
        patch(session, "make_stt", lambda spec, cfg: Transcriber(self.now_running))
        patch(live_fake, "create", lambda model, config, silence_ms=300: LiveModel(self.now_running, silence_ms))
        # One lock file per bench: tasks in other processes are other machines.
        lock = Path(self.scratch) / acting.FILE_NAME
        patch(acting, "lock_path", lambda: lock)
        # The brain runs on the PC it controls: key names and its own OS as on Windows.
        patch(keys, "sys", types.SimpleNamespace(platform="win32"))
        patch(platforms, "local_platform", lambda: "windows")
        patch(prompt, "local_platform", lambda: "windows")
        self.now_running: Run | None = None
        return self

    async def __aexit__(self, *exc):
        for owner, name, value in reversed(self._undo):
            setattr(owner, name, value)
        await super().__aexit__(*exc)

    async def run_task(
        self, task, desk: Desk, *, user=None, routines: list[dict] | None = None, timeout: float = 25.0
    ) -> Out:
        from websockets.asyncio.client import connect

        out = Out()
        self.now_running = run = Run(task, desk, out, list(task.provider_errors))
        self.current = dict(desk=desk)
        before = set(self.runs_dir.glob("*.jsonl"))
        async with connect(f"ws://127.0.0.1:{self.port}/v1/session", max_size=8 << 20) as ws:
            client = Client(ws, run, routines)
            try:
                async with asyncio.timeout(timeout):
                    await client.start()
                    await (user or task.user or types_it)(client)
            except TimeoutError as exc:
                out.trouble.append(str(exc) or "timeout")
            finally:
                await client.close()
        await asyncio.sleep(0.03)  # the session's own clean-up
        for p in sorted(set(self.runs_dir.glob("*.jsonl")) - before):
            out.trace += [json.loads(x) for x in p.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        self._sum_up(client, out)
        self.last = run
        return out

    @staticmethod
    def _sum_up(client: Client, out: Out) -> None:
        out.state = client.states[max(client.states)] if client.states else ""
        if out.trouble:
            out.state = "timeout"
        out.drawn = client.desk.drawn
        out.instant = out.model_calls + out.live_replies == 0
        out.planner_turns = sum(e.get("type") == "turn_done" for e in out.trace)
        out.status = next((str(e["status"]) for e in reversed(out.trace) if e.get("type") == "run_done"), "")
        out.total_ms = busy_ms([(r["sent"], r["end"] or client.now()) for r in out.requests])
