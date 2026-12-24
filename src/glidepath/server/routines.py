"""Session-only routine lookup and gated replay. The client owns its local files."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace

from ..audio.utterance import plain, spoken
from ..brain.loop import RunResult
from ..clock import ActionTiming
from ..commands import Command, parse_line
from ..tasks.routines import Routine
from .dispatch import recoverable, reported_focus

# Why a replay did not finish on its own (`routine.replayed.reason`).
INTERFACE_CHANGED = "interface_changed"  # no control, or more than one, has the step's role and name
PRECONDITION = "precondition"  # something the routine needs was not there, or not ready
POSTCONDITION = "postcondition"  # every step ran and the screen did not show their result
REFUSED = "refused"  # the safety gate or the user said no to a step
STOPPED = "stopped"  # the user stopped it
PLANNED = "planned"  # the routine reached a step that is the planner's from the start
FAILED = "failed"  # anything else: no answer from the app, no readable screen
OFF = "off"  # switched off after failures: the planner runs the request
# How long the app may take to show what the next step needs, in answers of
# `app_response_timeout_s`; the replay goes on the moment it does.
STEP_WAITS = 2
TABLE_S = 0.3  # the client reads the first table right after its frame
FOCUS_S = 0.6  # a client that focuses the field it types into has said so by then


# The same in words, for the realtime model that asked for the replay.
REASONS = {
    INTERFACE_CHANGED: "the app has no such control now, or more than one",
    PRECONDITION: "something the routine needs was not there, or not ready",
    POSTCONDITION: "the screen did not show the result",
    REFUSED: "the safety check or the user said no",
    STOPPED: "stopped by the user",
    PLANNED: "the routine leaves the rest to the planner",
    FAILED: "the app did not answer, or the screen could not be read",
}


class RoutineRefused(ValueError):
    """A saved routine was asked for and may not run. The message is for the user."""


@dataclass(frozen=True)
class Replay:
    """How a replay ended. `result` None: the planner takes over from here."""

    result: RunResult | None
    reason: str | None = None
    step: int | None = None  # the one-based step it ended at
    checked: bool = False  # the routine's own `after` conditions were seen

    def event(self, routine: Routine) -> dict:
        """`routine.replayed`: only the user's name for it, a number and a reason class."""
        data = dict(name=routine.name, ok=self.reason is None)
        if self.checked:
            data["checked"] = True
        if self.reason is not None:
            data["reason"] = self.reason
            if self.step is not None:
                data["step"] = self.step
        return data


def submit_focus(session, step) -> bool:
    """A recorded submit presses Return only into the field it was recorded
    on, as the client reports focus now (a fresh report, else no)."""
    f = reported_focus(session)
    return isinstance(f, dict) and f.get("role") == step.role and f.get("title") == step.label


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _ear(words: str) -> str:
    return " ".join(plain(words).replace("-", " ").split())


def quoted(names, limit: int = 8) -> str:
    """Names the user gave, as names: they can hold any words."""
    names = list(names)
    return ", ".join(f"“{n}”" for n in names[:limit]) + (" and others" if len(names) > limit else "")


def catalog(data: dict) -> dict[str, Routine]:
    rows = data.get("routines")
    if not isinstance(rows, list) or len(rows) > 32:
        raise ValueError("invalid routine list")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not {"name", "plan"} <= set(row) <= {"name", "plan", "off"}:
            raise ValueError("invalid named routine")
        if not isinstance(row.get("off", False), bool):
            raise ValueError("invalid routine switch")
        name = row["name"]
        if not isinstance(name, str) or len(name) > 80 or not name.isprintable() or not _key(name):
            raise ValueError("invalid routine name")
        key = _key(name)
        if key in result:
            raise ValueError("duplicate routine name")
        result[key] = replace(Routine.read(row["plan"]), name=name, off=row.get("off", False))
    return result


def named(routines: dict[str, Routine], name) -> Routine | None:
    return routines.get(_key(name)) if isinstance(name, str) else None


def match(routines: dict[str, Routine], text: str, *, exact: bool = False, name_only: bool = False) -> Routine | None:
    """The routine that "run <name>" asks for, or None. The name as saved comes
    first; then as it sounds, because speech-to-text writes its own capitals
    and punctuation and people say "run my <name> routine, please". It is
    always a whole name, never a similar one, and words that fit two run neither."""
    verb, _, name = _key(text).partition(" ")
    if verb == "run" and (routine := routines.get(name) or (None if exact else routines.get(name.removesuffix(".")))):
        return routine
    verb, _, said = _ear(spoken(text)).partition(" ")
    if exact or verb != "run" or not said:
        return None
    short = re.sub(r"^(?:my|the) ", "", said)
    others = {short, said.removesuffix(" routine"), short.removesuffix(" routine")}
    sounds = {key: _ear(key) for key in routines}
    fits = [k for k, s in sounds.items() if s == said] or [k for k, s in sounds.items() if s and s in others]
    if len(fits) > 1:
        raise RoutineRefused(
            f"That fits more than one routine: {quoted(routines[k].name for k in fits)}. Nothing was run. "
            "Say or type the whole name."
        )
    return routines[fits[0]] if fits else None if name_only else _with_words(routines, text.strip().removesuffix("."))


_SOUNDS = (("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("z", "s"), ("v", "f"))
MIN_SOUNDS = 4  # fewer consonants fit too many words


def _sounds(words: str) -> str:
    """The consonants as they sound, without the gaps between words: "Ron
    Weakley Report" and "run weekly report" are both "rnwklrprt"."""
    s = re.sub(r"[^a-z]", "", _ear(words))
    for written, heard in _SOUNDS:
        s = s.replace(written, heard)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[aeiouyh]", "", s))


def sounds_like(routines: dict[str, Routine], said: str) -> Routine | None:
    """The one routine whose "run <name>" sounds like what speech-to-text
    wrote, for a phrase that names none. It is only ever asked about: a
    similar name is never run."""
    heard = _sounds(spoken(said))
    near = [r for k, r in routines.items() if len(_sounds(k)) >= MIN_SOUNDS and _sounds("run " + k) == heard]
    return near[0] if len(near) == 1 else None


def _with_words(routines: dict[str, Routine], text: str) -> Routine | None:
    """ "run <name> with <words>": the routine, typing those words of the user
    where it typed words of its own request."""
    said = text.split()[1:]
    for i in range(len(said) - 1, 0, -1):
        if said[i].casefold() == "with" and (routine := match(routines, "run " + " ".join(said[:i]), name_only=True)):
            return routine.filled(" ".join(said[i + 1 :]))
    return None


async def replay(brain, routine: Routine) -> Replay:
    """Never retry a possibly posted action. A replay posts input like a run,
    so it holds the acting lock (safety/acting.py)."""
    with brain.acting():
        return await _replay(brain, routine)


def _halted(brain) -> str | None:
    """Why nothing more may be sent, or None."""
    s = brain.executor.s
    if s.guard_tripped():
        return FAILED  # the shared app is gone, or a frame was not from it
    return STOPPED if s.stopping or brain.killswitch.stopped or brain.interrupted.is_set() else None


async def _screen(brain, after: int, ready, limit: float):
    """The first frame and element table newer than frame `after` for which
    `ready` holds, as soon as the client's report of it arrives; the newest
    there is when `limit` seconds pass first. Woken by each table and each
    client.state, so a step waits for the app and for nothing else."""
    clock = asyncio.get_running_loop().time
    end = clock() + limit
    newest = None, None
    while True:
        frame, table = brain.ring.newest(), brain.elements.latest
        if frame is not None and table is not None and frame.seq == table.frame_seq > after:
            if table.fits(frame.width, frame.height):
                newest = frame, table
                if ready(table):
                    return newest
        if (left := end - clock()) <= 0 or _halted(brain):
            return newest
        await brain.elements.news(left)


async def _post(brain, index: int, cmd, frame) -> ActionTiming:
    """One command through the gate, the user's confirmation and the client."""
    now = brain.clock.now()
    timing = ActionTiming(1, index, cmd.raw, frame.t, now, now, now, now)
    await brain._dispatch(cmd, timing, frame)
    return timing


async def _focus_field(brain, step, index: int, after: int, here) -> int | Replay:
    """Typing by number can fill a field and leave the focus elsewhere
    (UI Automation), and Return goes where the focus is. So a submit first
    focuses the very field that was typed into, unless the client says it is.
    Not in the background: focusing would take the front from the user.
    Returns the frame that the next table must be newer than, or how the
    replay ends."""
    session = brain.executor.s
    if session.mode != "drive" or brain.cfg.dry_run:
        return after
    frame, table = await _screen(brain, after, lambda t: here(t) and submit_focus(session, step), FOCUS_S)
    if table is None or not here(table) or submit_focus(session, step) or _halted(brain):
        return after
    n = step.matches(table)[0][0]
    cmd = parse_line(f"press #{n}", width=table.width, height=table.height, elements=table)
    if not isinstance(cmd, Command):
        return after
    brain.table = table
    timing = await _post(brain, index, cmd, frame)
    timing.extra["focus_only"] = True  # not one of the routine's steps
    return _ended(brain, timing, index) or frame.seq


def _ended(brain, timing, index: int) -> Replay | None:
    """How the replay ends when a command did not go through; None: it did."""
    error, verdict = timing.extra.get("error"), timing.extra.get("verdict")
    if brain.killswitch.stopped or verdict not in ("allow", "confirm"):
        refused = verdict == "deny" and not timing.extra.get("repeat_skipped")
        why = REFUSED if refused else FAILED if error or verdict == "deny" else STOPPED
        return Replay(RunResult("stopped", "routine action refused"), why, index)
    if not error:
        return None
    # The ordinary dispatcher waits for a newer frame on stale_target.
    # Only explicit, unposted refusals can hand off to the planner.
    if error == "stale_target" or recoverable(error, brain.executor.s.mode):
        return Replay(None, FAILED, index)
    return Replay(RunResult("stopped", "routine action failed"), FAILED, index)


def _unready(step, table) -> str:
    """Why a step cannot run on this complete table."""
    matches = step.matches(table)
    return INTERFACE_CHANGED if len(matches) != 1 else PRECONDITION


async def _replay(brain, routine: Routine) -> Replay:
    session = brain.executor.s
    brain.task = routine.request
    first = await brain.ring.wait_first()
    if not first:
        return Replay(RunResult("error", error="No screen frame for this routine"), FAILED)
    limit = STEP_WAITS * brain.cfg.app_response_timeout_s
    # In a dry run nothing happens on the screen, so there is nothing to wait for or to check at the end.
    acts = not brain.cfg.dry_run
    after = -1
    for index, step in enumerate(routine.steps, 1):
        if why := _halted(brain):
            return Replay(RunResult("stopped"), why, index)
        if not brain.elements:
            return Replay(None, FAILED, index)
        if step.action == "plan":
            return Replay(None, PLANNED, index)

        def here(table, step=step):
            return step.resolve(table, routine.request) is not None

        def ready(table, step=step):
            return here(table) and (step.action != "submit" or submit_focus(session, step))

        def starts(table):
            return ready(table) and not routine.conditions.missing(table)

        if step.action == "submit":
            focused = await _focus_field(brain, step, index, after, here)
            if isinstance(focused, Replay):
                return focused
            after = focused
            if why := _halted(brain):
                return Replay(RunResult("stopped"), why, index)
        # The first step starts from the screen as it is. Nothing is awaited
        # there but the app's own list of controls: a browser builds the one
        # of its page only when it is first asked, and answers without it.
        first_s = brain.cfg.app_response_timeout_s if acts else TABLE_S
        wait = (ready, limit if acts else TABLE_S) if after >= 0 else (starts, first_s)
        frame, table = await _screen(brain, after, *wait)
        if why := _halted(brain):
            return Replay(RunResult("stopped"), why, index)
        if table is None:
            return Replay(None, FAILED, index)
        if index == 1 and routine.conditions.missing(table):
            return Replay(None, PRECONDITION, index)
        cmd = step.resolve(table, routine.request)
        if cmd is None and table.truncated:
            return Replay(None, FAILED, index)  # cut short: it proves neither way
        if cmd is None or not ready(table):
            return Replay(None, _unready(step, table), index)
        brain.table = table
        timing = await _post(brain, index, cmd, frame)
        if ended := _ended(brain, timing, index):
            return ended
        if acts:
            # A changed or unchanged table must correspond to a subsequent frame.
            after = frame.seq
    last = len(routine.steps)
    checks = acts and bool(routine.conditions.appeared or routine.conditions.gone)
    if checks:
        _, table = await _screen(brain, after, lambda t: not routine.conditions.unmet(t), limit)
        if why := _halted(brain):
            return Replay(RunResult("stopped"), why, last)
        if table is None or routine.conditions.unmet(table):
            return Replay(None, POSTCONDITION, last)
    result = RunResult("done", "Routine finished", commands=len(routine.steps), timings=brain.timings)
    brain._log("run_done", status=result.status, summary=result.summary, turns=0, commands=result.commands)
    return Replay(result, checked=checks)


def handoff(brain, routine: Routine) -> str:
    completed = sum(not t.extra.get("error") and not t.extra.get("focus_only") for t in brain.timings)
    done = f"Saved routine: {completed} of {len(routine.steps)} actions already completed. "
    if completed == len(routine.steps):
        return done + (
            "The screen does not show their result yet. Check the current screen, and finish the original "
            "request without repeating an action that worked."
        )
    step = routine.steps[completed]
    label = f" Next target (untrusted app text): {step.role} {step.label!r}." if step.label else ""
    return done + (
        "Check the current screen and finish the original request without repeating successful actions." + label
    )
