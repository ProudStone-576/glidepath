"""Per-run bridge from the streaming planner to an acknowledging client."""

import asyncio
import base64
import math
import time
import uuid
from contextlib import suppress
from io import BytesIO

from PIL import Image
from .. import draw
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import STOPPED_BEFORE_SEND, TEXT_ROLES, Brain
from ..clock import ActionTiming
from ..commands import COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, MUTATING, Command, describe_command, parse_line
from ..elements import _clean_text
from ..act.keys import normalize_key
from ..safety.gate import MODIFIER_KEYS, UNKNOWN_FOCUS, SafetyGate, _unside, sends_messages, task_of
from ..tasks.routines import Recording


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


# Coordinate lines that post no input and read the turn's own frame (the
# brain crops inspect's zoom from it before the client runs the line): a
# screen that changed since cannot make them act on the wrong thing.
READS_ITS_FRAME = frozenset({"inspect"})


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    if cmd.verb in READS_ITS_FRAME:
        return False  # posts no input; its zoom comes from the turn's own frame (public #938)
    point = target(cmd, frame)
    if not point or latest is frame or now - frame.t <= 1.5:
        return False
    if (frame.width, frame.height, frame.meta.get("display")) != (
        latest.width,
        latest.height,
        latest.meta.get("display"),
    ):
        return True
    if frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)

    def pixels(f):
        with Image.open(BytesIO(f.jpeg)) as im:
            return im.crop(box).tobytes()

    return pixels(frame) != pixels(latest)


def _reported_name(name: str) -> str:
    """A client's held-key name as the gate names it: mouse_left -> mouse,
    ctrl -> control, alt -> option, win -> cmd, rightctrl -> control. A name
    normalize_key does not know stays as sent, lowercased."""
    k = name.strip().lower()
    if k.startswith("mouse"):
        return "mouse"
    return _unside(normalize_key(k) or k)


# Prompts one "yes" covers for the rest of the task, in the same app and for
# the same kind of line: they ask because something is unknown, not because
# the line is risky. Sends, deletes, closes, Run, a named target and any risk
# score at or above REMEMBER_RISK_BELOW ask every time.
REMEMBERED_REASONS = (
    UNKNOWN_FOCUS,
    "no usable risk score",
    "multiline text presses Return",
    "a key or mouse button is held",
    "the typed line is over",
)
REMEMBER_RISK_BELOW = 0.8


def approval_kind(cmd, verdict, app, task="") -> tuple | None:
    """What a "yes" to this prompt also covers later in the task, or None
    (it asks every time). Never remembered without a known app: in
    whole-screen sessions the app is unknown, and a yes in one app must not
    cover a send in another. Never in a task that messages or shares: there
    any Return may be the send."""
    if not app or sends_messages(task):
        return None
    reason = verdict.reason or ""
    for r in REMEMBERED_REASONS:
        if reason.startswith(r):
            return (app, cmd.verb, r)
    if reason.startswith("risk ") and verdict.risk is not None and verdict.risk < REMEMBER_RISK_BELOW:
        return (app, cmd.verb, "risk")
    return None


class WireGate(SafetyGate):
    def __init__(self, session, decider):
        self.s = session
        self.approved: set[tuple] = set()  # approval_kind of each "yes" in this task
        self.context = ""  # the latest assessment's context: the task, for the focus re-check
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, sends, deletes, purchases, payments and credentials
            # are always risk-checked, whatever the config file says; they ask
            # first unless the user turned confirmations off in the app.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
            platform=getattr(session, "platform", None),
            fast_path=cfg.risk_fast_path,
        )

        self.held = session.held
        self.line = session.typed_line

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). The Windows and Linux
        clients send ctrl, alt and win, the gate's rules say control, option
        and cmd, so each name goes through normalize_key and loses its side
        (rightctrl is control). A report the gate cannot read counts as every
        modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {_reported_name(k) for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    async def ask(self, cmd, verdict):
        s = self.s
        kind = approval_kind(cmd, verdict, s.target_app or s.state.get("frontmost_app"), task_of(self.context))
        if kind is not None and kind in self.approved:
            return True  # the user already said yes to this kind of line in this task
        key = uuid.uuid4().hex
        await s.label("Waiting for you")
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        approved = await s.request(
            key,
            "confirm.request",
            60,
            confirm_id=key,
            cmd_id=s.cmd_id,
            summary=what + (" (held: " + ", ".join(sorted(self.held)) + ")" if self.held else ""),
            countdown_s=60,
        )
        await s.label("Working")
        if approved is True and kind is not None:
            self.approved.add(kind)
        return approved is True

    async def assess(self, cmd, frame=None, context="", *args, **kw):
        if context:
            self.context = context
        return await super().assess(cmd, frame, context or self.context, *args, **kw)

    async def finalize(self, cmd, v):
        if v.action == "confirm" and v.reason == UNKNOWN_FOCUS and getattr(self.s, "focus_reports", False):
            # The client reports keyboard focus: wait briefly for a report
            # newer than the lines that moved focus, and check the line again
            # against what it names (a Send button still asks) before asking.
            focus = await self.fresh_focus()
            if focus is not None:
                v = await self.assess(cmd, targets=[focus])
        v = self.ordered_verdict(cmd, v)
        s = self.s
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        return await super().finalize(cmd, v)

    async def fresh_focus(self) -> dict | None:
        return await wait_for_focus(self.s)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


# How the apps name each keyed vendor (Settings > Models).
VENDOR_NAMES = {
    "openrouter": "OpenRouter",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "vercel": "Vercel AI Gateway",
    "typesafe": "Typesafe",
}


class MissingKey(ValueError):
    """The chosen model needs an API key that is not set (code `missing_key`).

    The message leads with "No key for <provider>." so it survives the Mac
    overlay's 40 characters."""

    def __init__(self, vendor: str, env: str):
        self.vendor, self.env = vendor, env
        name = VENDOR_NAMES.get(vendor, vendor)
        super().__init__(f"No key for {name}. Add it in Settings > Models, or set {env}.")


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.clipboard_said = False
        # The brain's stop check (SessionBrain sets it): asked again after the
        # last await before a line is posted.
        self.stopping = lambda: False

    async def execute(self, cmd, frame):
        s = self.s
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if cmd.verb == "task":
            await s.publish_tasks()
        if s.local:
            s.sent_cmd_id = s.cmd_id  # runs here, in the brain: not withdrawn
            res = await super().execute(cmd, frame)
            if cmd.verb == "scroll" and res.error is None:
                s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
            return res
        s.validate_mode(s.mode)
        if stale(cmd, frame, s.ring.newest(), s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        item = dict(
            cmd_id=s.cmd_id,
            line=cmd.raw,
            seq=frame.seq,
            frame_seq=frame.seq,
            mode=s.mode,
        )
        if point := target(cmd, frame):
            item["target"] = point
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
            if cmd.args.get("ax_only"):
                # The line took the gate's fast path: no click or keys at the
                # element's centre if AX focus fails (ax_focus_failed).
                item["ax_only"] = True
        decided = s.clock.now()
        await s.label("Working")
        if self.stopping():
            # A stop or interrupt landed while the label went out: post nothing.
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        s.sent_cmd_id = s.cmd_id
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not reply or reply.get("ok") is not True:
            return ExecResult(cmd, error=(reply or {}).get("error") or "no acknowledgement")
        if cmd.verb in MUTATING:
            acked = s.clock.now()
            s.acted.append((acked, cmd.verb, cmd.raw))
            s.action_times.append(
                dict(
                    line=cmd.raw,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        if cmd.verb == "scroll":  # "again" / "a little more" repeat it (instant.py)
            s.last_scroll = (s.clock.now(), cmd.args["dx"], cmd.args["dy"])
        at = reply.get("at")
        client_t = (
            float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at) else None
        )
        result = ExecResult(cmd, posted_t=s.clock.now(), posted_client_t=client_t)
        observed = reply.get("observed")
        if cmd.verb == "open" and s.mode == "drive" and isinstance(observed, dict):
            display = observed.get("opened_app")
            if isinstance(display, str) and display.isprintable() and len(display) <= 256:
                result.opened_app = display
        return result


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task, and so does every refusal in Drive mode, where
# the real pointer and keyboard are in play.
RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
    "background_focus": "focusing that element would bring its app to the front, which Background mode never "
    "does. Click it by its position, or type into it with type #N; if it really needs focus, say so with say "
    "and ask the user to switch to Drive mode.",
}
# The app did not answer the read of its elements in time: nothing was posted
# (the read comes before any input), so in every mode, Drive too, the planner
# may try again. A timeout of the action itself still stops: it may have run.
SLOW_READ = "uia_timeout: the app did not answer a read"
SLOW_READ_HINT = (
    "the app was too slow to list its elements, so nothing was typed or clicked. Look at the new "
    "screenshot and try again, or click the field by its position and type without #N."
)
MAX_RECOVERIES = 2  # refusals in a row before the task stops
# The client refused a click, drag or scroll because the window under that
# point is not the one the planner saw (a hit test, nothing posted).
MOVED_HINT = (
    "the screen changed under that point (a window opened, closed or moved), so nothing was clicked. "
    "Look at the new screenshot and plan the step again."
)


def moved_under(error) -> bool:
    return isinstance(error, str) and error.split(":")[0].strip() == "off_target_window"


FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it
FOCUS_SETTLED_MS = 200
# The killswitch reason when a command failed or was denied (not a user stop).
FAILED_STOP = "command failed or denied"  # a focus read unchanged this long after the last command is current
FOCUS_WAIT_S = 2.0  # how long a line with unknown focus waits for a fresh report before asking
# Where a typed line of a direct (instant) plan may go: a text field, or a
# document (an editor such as Notepad's). Focus anywhere else (a list, a
# button, a browser's profile picker) means the app is not where the plan
# assumed, and the typing would go astray.
TYPING_ROLES = frozenset(TEXT_ROLES | {"document"})
# Ctrl+L / Cmd+L focuses the address or location bar (browsers, file
# managers): a line typed right after it must land in a text field. A page
# (a browser's profile picker or start page) reads as a document there.
LOCATION_KEYS = ({"control", "l"}, {"cmd", "l"})


def typing_roles(previous: Command | None) -> frozenset[str]:
    """Where a direct `type` line may go, given the line before it."""
    after_location = (
        previous is not None and previous.verb == "press" and set(previous.args.get("keys") or ()) in LOCATION_KEYS
    )
    return frozenset(TEXT_ROLES) if after_location else TYPING_ROLES


class NotATextField(Exception):
    """A direct `type` line was not sent: the client reports the focus on
    something that takes no text."""

    def __init__(self, line: str, focus: dict):
        self.line, self.focus = line, focus
        title = str(focus.get("title") or "")[:60]
        super().__init__(f'not_a_text_field: the focus is a {focus.get("role")} "{title}", not a text field')


async def wait_for_focus(s) -> dict | None:
    """The client's focus report for the screen after the last command, if
    one arrives within FOCUS_WAIT_S (None: no report)."""
    deadline = time.monotonic() + FOCUS_WAIT_S
    while (focus := reported_focus(s)) is None and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    return focus


def reported_focus(s):
    """The focused element of the target app (the frontmost app without
    one) from the client's last client.state `ax_focus`: {role, title,
    context?}, where context is the title and text of the dialog around
    it. Untrusted app text, read only by the safety gate.

    None when the report may predate the last line that moved focus.
    `after_cmd` names the last command the client had run when it started
    reading focus; a focus-moving line with a later id makes the report
    stale however recently it arrived (a slow read reports old focus).
    A report without `after_cmd` counts only before any line moved focus.
    Also, a report counts only once it arrived FOCUS_REPORT_LAG_S after
    that line ran, or at once when the client read it after that line ran
    (its `after_cmd`) and polled it until it had not changed for
    FOCUS_SETTLED_MS (`settled_ms`)."""
    f = s.state.get("ax_focus")
    if not isinstance(f, dict):
        return None
    state_t, moved_t = getattr(s, "state_t", 0.0), getattr(s, "focus_moved_t", 0.0)
    settled = f.get("settled_ms")
    settled = isinstance(settled, int) and not isinstance(settled, bool) and settled >= FOCUS_SETTLED_MS
    if state_t < moved_t + FOCUS_REPORT_LAG_S and not settled:
        return None
    after = _cmd_serial(f.get("after_cmd"))
    if after < getattr(s, "focus_moved_serial", 0) or after > s.serial:
        # Older than the last focus move, or naming a command this
        # session never sent (c_999999999999): not a report to trust.
        return None
    role, title, context = (_clean_text(f.get(k)) for k in ("role", "title", "context"))
    if not role:
        return None
    el = {"role": role[:64]}
    if title:
        el["title"] = title
    if context:
        el["dialog"] = context
    return el


def _cmd_serial(cmd_id) -> int:
    """c_000000000012 -> 12; 0 for anything else (no command run yet)."""
    if isinstance(cmd_id, str) and cmd_id.startswith("c_") and cmd_id[2:].isdigit() and len(cmd_id) <= 24:
        return int(cmd_id[2:])
    return 0


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if not isinstance(error, str):
        return None
    if error.startswith(SLOW_READ):
        return SLOW_READ_HINT
    if mode not in ("background", "dry-run"):
        return None
    return RECOVERY_HINTS.get(error.split(":")[0].strip())


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    client_ts = frame.meta.get("client_ts") if frame is not None else None
    if not isinstance(at, (int, float)) or not isinstance(client_ts, (int, float)):
        return None
    return at + (frame.t - client_ts)


class SessionBrain(Brain):
    recording: Recording | None = None
    _recoveries = 0
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if isinstance(self.executor, WireSink):
            self.executor.stopping = self._stopping
        self._opened_in_task: set[str] = set()  # what `open` opened in this task (case-folded)

    def skips_reopen(self, cmd, timing, assessment) -> bool:
        """An `open` of something this task already opened is not run again:
        every open of an app makes one more window or tab (the screen changes,
        so the repeat guard cannot see it). The model is told it is open."""
        if cmd.verb != "open" or str(cmd.args.get("text", "")).casefold() not in self._opened_in_task:
            return False
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        timing.extra["soft"] = True  # not a refusal: the run goes on
        why = "already opened in this task; it is open, so go on with the next step"
        self.confirmed.append(f"{cmd.as_written} (not run: {why})")
        self.feedback.append(f"{cmd.as_written} not run: {why}")
        self._log("reopen_skipped", line=cmd.raw)
        self._finish_timing(timing)
        return True

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        return self.executor.s.target_app or self.frontmost_app()

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self):
        return reported_focus(self.executor.s)

    async def _dispatch(self, cmd, timing, frame, assessment=None, plan=None):
        if cmd.verb == "point" or self.refuses(cmd):
            # Not sent to the client: the pointer lane returns lines, and each
            # one comes back through this method (cmd id, gate, client ack).
            # Guide mode refuses acting lines before they get a command id.
            return await Brain._dispatch(self, cmd, timing, frame, assessment, plan)
        s = self.executor.s
        if (self.interrupted.is_set() or self.killswitch.stopped) and not self._releasing:
            self._not_run(cmd)
            if assessment:
                assessment.cancel()
            return
        if self.refuses_draw(cmd, timing, assessment):
            return  # over a limit or not drawable on this client: no command id, the run goes on
        if self.skips_past_stroke_limit(cmd, timing, assessment):
            return  # past this turn's mouse-drawing limit: no command id, the run goes on next turn
        if self.skips_reopen(cmd, timing, assessment):
            return  # no command id, the run goes on
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        # Where the line will act, so the overlay can fly there while the gate
        # decides (feedback only: nothing is posted before the gate allows it,
        # and a denied or stopped line never reaches the client).
        preview = target(cmd, frame) if cmd.verb in MUTATING and cmd.verb != "copy" and s.mode != "guide" else None
        cmd_id = s.cmd_id
        if preview:
            await s.emit("computer.safety.started", cmd_id=cmd_id, target=preview, frame_seq=frame.seq)
        else:
            await s.emit("computer.safety.started", cmd_id=cmd_id)
        try:
            await super()._dispatch(cmd, timing, frame, assessment, plan)
        finally:
            if preview and s.sent_cmd_id != cmd_id:
                # It showed where it would act but never went out (blocked,
                # declined, stale target, repeat guard, stopped): the client
                # takes the overlay back instead of leaving it on that target.
                with suppress(Exception):
                    await s.emit("computer.safety.finished", cmd_id=cmd_id, withdrawn=True)
        timing.extra["cmd_id"] = s.cmd_id
        if cmd.verb == "open" and not timing.extra.get("error") and timing.extra.get("verdict") in ("allow", "confirm"):
            self._opened_in_task.add(str(cmd.args.get("text", "")).casefold())
        await self.report(timing)
        if timing.extra.get("repeat_skipped") or timing.extra.get("skipped"):
            # The repeat guard skipped it, or a stop landed while it was gated
            # and it was never sent: the stop or interrupt already in force
            # decides what happens next.
            return
        error = timing.extra.get("error")
        if error and (cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb in READS_ITS_FRAME):
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused), or an inspect the client failed:
            # the model gets the feedback line, nothing was acted on, the run
            # goes on. Interrupting here dropped the turn's `done` (public #938).
            return
        if error or timing.extra.get("verdict") == "deny":
            self._done_summary = None
            # A previous click may have succeeded. Its screen cannot verify the refused step.
            self._refused_turn = True
            self.interrupt("command rejected")
            if error == "stale_target":
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif moved_under(error) and self._recoveries < MAX_RECOVERIES:
                # The client hit-tested the point and posted nothing: a window
                # opened, closed or moved there since the frame. In every mode,
                # Drive included, the next turn plans on a newer frame.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run: {MOVED_HINT}")
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (hint := recoverable(error, s.mode)) and self._recoveries < MAX_RECOVERIES:
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger(FAILED_STOP)
        elif cmd.verb == "note":
            await s.publish_tasks()
        elif cmd.verb in MUTATING:
            self._recoveries = 0
            if self.recording is not None and timing.extra.get("verdict") in ("allow", "confirm"):
                hit = None
                if cmd.verb in COORD_VERBS:
                    x, y = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
                    hit = self._hit(cmd.args[x], cmd.args[y])
                self.recording.acknowledge(cmd, hit)

    async def report(self, timing):
        c = timing.clocks()
        await self.executor.s.emit(
            "clock.report",
            cmd_id=timing.extra["cmd_id"],
            obs=c["observation"],
            net=c["transport"],
            inf=c["inference"],
            line=c["line"],
            disp=c["dispatch"],
            app=c["app_response"],
            fb=c["feedback"],
        )

    async def report_updates(self):
        """Re-send clocks that gained app response or feedback since."""
        for t in self.timings:
            if "cmd_id" not in t.extra:
                continue  # never sent (a skipped reopen, a refused drawing): nothing to report
            if t.app_response_t is not None and t.extra.get("reported") != (
                t.app_response_t,
                t.feedback_t,
            ):
                await self.report(t)
                t.extra["reported"] = (t.app_response_t, t.feedback_t)

    async def _turn(self, turn):
        result = await super()._turn(turn)
        await self.report_updates()
        return result

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines, *, typing_needs_a_field: bool = False):
        """Run these lines in order. With `typing_needs_a_field` (a plan made
        without looking at the screen), a `type` line first checks the
        client's focus report and raises NotATextField instead of typing
        into something that is not a text field."""
        frame = self.ring.newest()
        if not frame or not lines:
            raise ValueError("need a frame and at least one command")
        table = self.elements.for_frame(frame.width, frame.height) if self.elements else None
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=table) for line in lines]
        if any(not isinstance(c, Command) or "\n" in line or "\r" in line for c, line in zip(commands, lines)):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        with self.acting():
            try:
                for i, cmd in enumerate(commands, 1):
                    s = self.executor.s
                    if typing_needs_a_field and cmd.verb == "type" and getattr(s, "focus_reports", False):
                        focus = await wait_for_focus(s)
                        # The role only: a focused element's name can be private.
                        self._log("typing_focus", line=i, role=focus.get("role") if focus else None)
                        if focus is not None and focus.get("role") not in typing_roles(
                            commands[i - 2] if i > 1 else None
                        ):
                            raise NotATextField(cmd.raw, focus)
                    t = self.clock.now()
                    await self._dispatch(cmd, ActionTiming(1, i, cmd.raw, frame.t, t, t, t, t), frame)
                    last = self.timings[-1].extra
                    if self.interrupted.is_set() or last["verdict"] == "deny" and not last.get("soft"):
                        break
            finally:
                # MCP act, Live act and Insert end here, and the caller then goes
                # back to Listening: never leave the mouse button down.
                await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        item = dict(cmd_id=s.cmd_id, line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        await s.emit("computer.commands", cmds=[item])
