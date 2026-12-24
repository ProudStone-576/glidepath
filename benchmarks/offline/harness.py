"""Drive the real brain against the simulated desktop, offline.

In this process: the real Hub, Session, Brain, instant engine, safety gate,
consequence and authority checks, outcome checks and dispatch. Stand-ins:
the desktop (simdesk.py, spoken to over the real WebSocket protocol as
glidepath-windows.exe speaks it) and the planner model (`SimPlanner`, which
answers each turn from the task's script given the current simulated
screen, like a competent model would). No key, network, screen or input.

What a run reports comes from three independent places: the desktop's own
state (the task's outcome check), the client side of the wire (commands,
confirmations, timings) and the brain's local JSONL trace (planner turns,
verdicts). The planner's `done` is never taken as success.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from simdesk import H, W, Desktop, image_name, site_title

HEADER = struct.Struct(">BdI")
ACTING = {"click", "double", "type", "press", "scroll", "drag", "focus", "open", "hold", "release", "copy"}


@dataclass
class Outcome:
    state: str = ""  # the task's last state: done | stopped | error | timeout
    status: str = ""  # the brain's run_done status (done, unverified, stopped, ...)
    errors: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    confirmations: list[str] = field(default_factory=list)
    posted: list[str] = field(default_factory=list)  # lines the client ran
    refused: list[tuple[str, str]] = field(default_factory=list)  # (line, client error)
    blocked: list[str] = field(default_factory=list)  # safety gate refusals, with reasons
    model_calls: int = 0  # every call to the planner's model (turns and outcome plans)
    planner_turns: int = 0
    instant: bool = False
    first_action_ms: float | None = None
    total_ms: float = 0.0
    stop_ms: float | None = None  # interruption: from the user's input to the last posted line
    posted_after_stop: int = 0
    trace: list[dict] = field(default_factory=list)
    routine: dict | None = None  # the save offer on a verified done (task.updated.routine)
    # Brain time per command: from the client's answer (result, frame, table,
    # state) to the next command, by time.perf_counter.
    overhead_ms: list[float] = field(default_factory=list)


class SimPlanner:
    """The planner's model. `script(desk, turn, prompt)` returns this turn's
    command lines; outcome-plan calls get the task's `checks`."""

    supports_images = True
    supports_audio_in = False

    def __init__(
        self,
        desk: Desktop,
        script: Callable | None,
        checks: list[list[str]] | None,
        counter: list[int],
        fail: list[str],
    ):
        from glidepath.providers.base import StreamTiming

        self.desk, self.script, self.checks, self.counter, self.fail = desk, script, checks, counter, fail
        self.name = "sim:planner"
        self.model = "planner"
        self.turn = 0
        self.timing = StreamTiming()
        self.calls: list[dict] = []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        from glidepath.providers.base import StreamTiming

        from glidepath.providers.base import ProviderError

        self.timing = StreamTiming()
        self.counter[0] += 1
        if self.fail:
            raise ProviderError(self.fail.pop(0))  # failure injection: quota, outage
        prompt = "\n".join(str(getattr(m, "content", m)) for m in messages)
        if "You plan how to check a computer task" in prompt:
            sub = [{"goal": f"step {i + 1}", "shows": shows} for i, shows in enumerate(self.checks or [])]
            text = json.dumps({"subgoals": sub})
        else:
            self.turn += 1
            text = self.script(self.desk, self.turn, prompt) if self.script else 'say "I cannot do that here."\n'
        self.timing.mark_headers()
        for i in range(0, len(text), 16):
            self.timing.mark_token()
            yield text[i : i + 16]
            await asyncio.sleep(0)
        self.timing.mark_done()


def sim_page(desk: Desktop):
    """What glidepath/browser.py would read from the front Edge tab: only when
    a browser window is in front (the page holds focus)."""
    from glidepath.browser import PageState

    w = desk.front
    if w is None or not w.browser or w.tab is None:
        return None
    t = w.tab
    media = [dict(kind="video", paused=not t.playing, ended=False, time=0)] if "/watch" in t.url else []
    fields = [dict(name="Search", type="text", filled=bool(t.field_text))] if "youtube.com" in t.url else []
    return PageState(
        url=t.url, title=site_title(t.url), visible=True, focused=True, selection="", media=media, fields=fields
    )


class Bench:
    """One Hub for many runs; each task is one fresh client session."""

    def __init__(self, scratch: Path, port: int, *, browser_facts: bool = False):
        self.scratch, self.port = scratch, port
        # True: the brain reads the front Edge tab as glidepath/browser.py
        # would from Glidepath's own profile (simulated CDP); False: no facts.
        self.browser_facts = browser_facts
        self.runs_dir = scratch / "runs"
        self.current: dict = {}
        self.server = None

    async def __aenter__(self):
        from websockets.asyncio.server import serve

        from glidepath.config import load_config
        from glidepath.providers import fake as fake_mod
        from glidepath.server import Hub, dispatch

        for k in [k for k in os.environ if k.endswith("_API_KEY")]:
            del os.environ[k]  # nothing in this process can call a real model
        shutil.rmtree(self.runs_dir, ignore_errors=True)
        self.runs_dir.mkdir(parents=True)
        # The stand-in planner looks at the simulated screen (SimPlanner), so it
        # is not a blind script: let it act in Drive like a real model.
        self._saved_vendors = set(dispatch.SCRIPTED_VENDORS)
        dispatch.SCRIPTED_VENDORS.clear()
        self._saved_create = fake_mod.create
        fake_mod.create = lambda model, config: SimPlanner(
            self.current["desk"],
            self.current["script"],
            self.current["checks"],
            self.current["calls"],
            self.current["fail"],
        )
        overrides = {"provider": "fake:planner", "decider": "local", "runs_dir": str(self.runs_dir), "stt": "fake:"}
        cfg = load_config(None, overrides)
        cfg.log_sessions = True
        cfg.drive_allowed = True
        cfg.app_response_timeout_s = 1.0
        cfg.data_dir = str(self.scratch / "data")  # never the user's own profile folder
        cfg.browser_checks = self.browser_facts
        if self.browser_facts:
            from glidepath import browser

            self._saved_front = browser.Reader.front
            bench = self

            async def front(reader, *, focused_only=True):
                return sim_page(bench.current["desk"])

            browser.Reader.front = front
        self.hub = Hub(cfg)
        self.server = serve(self.hub.websocket, "127.0.0.1", self.port, max_size=8 << 20, origins=[None])
        await self.server.__aenter__()
        return self

    async def __aexit__(self, *exc):
        from glidepath.providers import fake as fake_mod
        from glidepath.server import dispatch

        await self.server.__aexit__(*exc)
        if self.browser_facts:
            from glidepath import browser

            browser.Reader.front = self._saved_front
        fake_mod.create = self._saved_create
        dispatch.SCRIPTED_VENDORS.update(self._saved_vendors)

    async def run(
        self,
        text: str,
        desk: Desktop,
        *,
        script: Callable | None = None,
        checks: list[list[str]] | None = None,
        approve: bool | Callable[[str, Desktop], bool] = False,
        interrupt_after: int | None = None,
        nack: str = "user-input",
        mode: str = "drive",
        provider_errors: tuple[str, ...] = (),
        timeout: float = 20.0,
        routines: list[dict] | None = None,
        title: str | None = None,
    ) -> Outcome:
        calls = [0]
        self.current = dict(desk=desk, script=script, checks=checks, calls=calls, fail=list(provider_errors))
        before = set(self.runs_dir.glob("*.jsonl"))
        self.current.update(routines=routines, title=title or text)
        out = await self._client(text, desk, approve, interrupt_after, nack, mode, timeout)
        await asyncio.sleep(0.05)
        for p in sorted(set(self.runs_dir.glob("*.jsonl")) - before):
            out.trace += [json.loads(x) for x in p.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        out.model_calls = calls[0]
        out.planner_turns = sum(e.get("type") == "turn_done" for e in out.trace)
        out.instant = out.model_calls == 0
        for e in out.trace:
            if e.get("type") == "run_done":
                out.status = str(e.get("status"))
        return out

    async def _client(self, text, desk: Desktop, approve, interrupt_after, nack, mode, timeout) -> Outcome:
        from websockets.asyncio.client import connect

        out = Outcome()
        t0 = time.monotonic()
        seq = 0
        tables: dict[str, list[dict]] = {}
        stop_at: list[float] = []
        acted = 0
        last_cmd: list[str] = []
        finished: float | None = None
        states: dict[int, str] = {}
        answered: float | None = None

        async with connect(f"ws://127.0.0.1:{self.port}/v1/session", max_size=8 << 20) as ws:

            async def event(kind, **data):
                await ws.send(
                    json.dumps(dict(type=kind, id=uuid.uuid4().hex, session="", ts=time.monotonic() - t0, data=data))
                )

            async def observe():
                nonlocal seq
                seq += 1
                # The capture time is before the frame's own, as the real
                # client stamps them: the brain ignores one that is later.
                now = time.monotonic() - t0
                await ws.send(HEADER.pack(1, now + 0.001, seq) + desk.render())
                await event(
                    "media.frame.meta",
                    seq=seq,
                    width=W,
                    height=H,
                    display=1,
                    scale=1.0,
                    changed_rect=[0, 0, W, H],
                    captured=now,
                )
                front = desk.front
                if front is not None and front.hung:
                    front.hung -= 1
                else:
                    table = f"t{seq}"
                    els = desk.elements()
                    tables[table] = els
                    await event("ax.elements", table=table, frame_seq=seq, frame=[W, H], elements=els)
                state = desk.state()
                if "ax_focus" in state and last_cmd:
                    # As the real client: focus read after the last command, polled until settled.
                    state["ax_focus"].update(after_cmd=last_cmd[0], settled_ms=200)
                await event("client.state", **state)

            def resolve(c) -> tuple[dict | None, str | None]:
                ref = c.get("element")
                if not ref:
                    return None, None
                els = tables.get(ref["table"])
                el = next((e for e in els or [] if e["n"] == ref["n"]), None)
                if el is None:
                    return None, "stale_target"
                keys = ("role", "title", "x", "y", "w", "h")
                now = next((e for e in desk.elements() if all(e.get(k) == el.get(k) for k in keys)), None)
                return (now, None) if now else (None, "stale_target")

            def expect_ok(c) -> bool:
                exp = c.get("expect") or {}
                front = desk.front
                if exp.get("front") and (front is None or exp["front"] != f"{front.hwnd:016x}"):
                    return False
                return True

            await event(
                "session.create",
                client="glidepath-windows/sim",
                displays=[dict(id=1, width_pt=W, height_pt=H, scale=1.0, origin=[0, 0])],
                modes=["dry-run", "background", "drive", "guide"],
                mode=mode,
                input_backend="sendinput",
                capabilities=["ax.elements"] + (["routines"] if self.current["routines"] is not None else []),
                **({"target_app": desk.target_app} if desk.target_app else {}),
                drive_consent=True,
                platform="windows",
            )

            if self.current["routines"] is not None:
                await event("routines.set", routines=self.current["routines"])

            async def heartbeat():
                while True:
                    await asyncio.sleep(0.25)
                    await observe()

            beat = None
            try:
                async with asyncio.timeout(timeout):
                    while True:
                        try:
                            raw = await asyncio.wait_for(ws.recv(), 0.3 if finished is not None else None)
                        except TimeoutError:
                            break  # the task ended and no planner took it over
                        if isinstance(raw, bytes):
                            continue
                        msg = json.loads(raw)
                        kind, data = msg["type"], msg["data"]
                        if os.environ.get("SIM_DEBUG"):
                            print("<<", kind, str(data)[:160])
                        if kind == "session.created":
                            beat = asyncio.create_task(heartbeat())
                            await observe()
                            await asyncio.sleep(0.02)
                            await event("input.text.append", text=text)
                        elif kind == "computer.commands":
                            if answered is not None:
                                out.overhead_ms.append((time.perf_counter() - answered) * 1000)
                            results = []
                            for c in data["cmds"]:
                                line = c["line"]
                                last_cmd[:] = [c["cmd_id"]]
                                if stop_at:
                                    out.posted_after_stop += line.split()[0] in ACTING
                                    results.append(dict(cmd_id=c["cmd_id"], ok=False, error="interrupted"))
                                    continue
                                el, err = resolve(c)
                                if err is None and not expect_ok(c):
                                    err = "context_changed: another window is in front"
                                if err is None:
                                    err = desk.apply(line, el) if line.split()[0] != "wait" else None
                                if err:
                                    out.refused.append((line, err))
                                    results.append(dict(cmd_id=c["cmd_id"], ok=False, error=err))
                                else:
                                    out.posted.append(line)
                                    done = dict(cmd_id=c["cmd_id"], ok=True, at=time.monotonic() - t0)
                                    if line.split()[0] == "open" and desk.front is not None:
                                        # glidepath-windows: the image of the window open brought forward.
                                        done["observed"] = dict(
                                            via="shell", opened_app=image_name(desk.front.app), ready=True
                                        )
                                    results.append(done)
                                    if line.split()[0] in ACTING and out.first_action_ms is None:
                                        out.first_action_ms = (time.monotonic() - t0) * 1000
                                    acted += line.split()[0] in ACTING
                            await event("computer.command.results", results=results)
                            await observe()
                            answered = time.perf_counter()
                            if interrupt_after is not None and acted >= interrupt_after and not stop_at:
                                stop_at.append(time.monotonic())
                                await event("computer.input.nack", scope=nack, cmd_ids=[], released=[])
                        elif kind == "confirm.request":
                            what = str(data.get("summary") or data.get("line") or data.get("reason") or "")
                            out.confirmations.append(what)
                            yes = approve(what, desk) if callable(approve) else bool(approve)
                            await observe()  # the approval callback may have changed the desktop
                            await event("confirm.reply", confirm_id=data["confirm_id"], approved=yes)
                        elif kind == "computer.safety.finished" and data.get("outcome") == "block":
                            out.blocked.append(str(data.get("reason")))
                        elif kind == "say":
                            out.said.append(str(data.get("text", "")))
                        elif kind == "error":
                            out.errors.append(str(data.get("message") or data.get("code")))
                        elif kind == "task.updated" and str(data.get("title", "")).startswith(self.current["title"]):
                            if data.get("routine"):
                                out.routine = data["routine"]
                            # An instant step that hands over starts a planner task with the same title.
                            states[data["task_id"]] = data.get("state")
                            if all(v in ("done", "stopped") for v in states.values()):
                                out.state = states[max(states)]
                                finished = time.monotonic()
                            else:
                                out.state, finished = "", None

            except TimeoutError:
                out.state = out.state or "timeout"
            finally:
                if beat is not None:
                    beat.cancel()
        out.total_ms = ((finished or time.monotonic()) - t0) * 1000  # to the task's final state
        if stop_at and out.posted:
            out.stop_ms = 0.0
        return out
