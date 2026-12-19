"""What a user's "yes" authorizes, and when it stops counting.

A yes is bound to the execution context it was given in:

- the window input goes to: the target app's name in Private mode, else the
  client's opaque `front` token (a per-session hash of the foreground
  process; never its name). No known window: the yes covers that one line.
- the action: the line's verb and the reason it asked;
- the target: the element the line lands on (role and name), when known;
- the content: a commit (safety/consequence.py) covers only the content it
  showed, once.

Two things hold the binding. Here, a remembered yes covers later lines
only in the same window and on the same target, and any change of window
drops every remembered yes. At the client, every line the user approved
carries `expect` (the window and, for keys, the focused element at the
time of the yes): the client refuses it with `context_changed` instead of
acting if either differs when it would run.

Remembered (one yes covers the same kind of line again in this window):
prompts that ask because something is unknown, and risk scores below
REMEMBER_RISK_BELOW. Never remembered: commits, deletes, closes, Run,
sends, a named target floor, and any higher score.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..commands import Command, command_element
from .gate import UNKNOWN_FOCUS

REMEMBERED_REASONS = (
    UNKNOWN_FOCUS,
    "no usable risk score",
    "multiline text presses Return",
    "a key or mouse button is held",
    "the typed line is over",
)
REMEMBER_RISK_BELOW = 0.8
KEY_VERBS = frozenset({"press", "hold", "release", "type"})


@dataclass(frozen=True)
class Binding:
    window: str
    verb: str
    reason: str
    target: str


def target_identity(cmd: Command, targets) -> str:
    el = command_element(cmd) or (targets[0] if targets else None)
    if not isinstance(el, dict):
        return ""
    return f"{el.get('role') or ''}|{el.get('title') or el.get('label') or el.get('ancestor') or ''}"


def binding(cmd: Command, verdict, window: str | None) -> Binding | None:
    """What a yes to this prompt also covers later, or None (it asks every time)."""
    if not window or getattr(verdict, "commit", False):
        return None
    reason = verdict.reason or ""
    kind = next((r for r in REMEMBERED_REASONS if reason.startswith(r)), None)
    if kind is None and reason.startswith("risk ") and verdict.risk is not None and verdict.risk < REMEMBER_RISK_BELOW:
        kind = "risk"
    if kind is None:
        return None
    return Binding(window, cmd.verb, kind, target_identity(cmd, getattr(verdict, "targets", ())))


class Grants:
    """The remembered yeses of one task."""

    def __init__(self) -> None:
        self.window: str | None = None
        self.granted: set[Binding] = set()

    def observe(self, window: str | None) -> None:
        """The window input goes to now. Another window drops every yes."""
        if window != self.window:
            self.granted.clear()
            self.window = window

    def covers(self, b: Binding | None) -> bool:
        return b is not None and b.window == self.window and b in self.granted

    def add(self, b: Binding | None) -> None:
        if b is not None and b.window == self.window:
            self.granted.add(b)


def expectation(cmd: Command, front: str | None, focus: dict | None) -> dict | None:
    """`expect` for an approved line: the client acts only if the window in
    front (and, for keys and typing, the focused element) is still the one
    the user approved under. None when nothing is known to check."""
    out: dict = {}
    if front:
        out["front"] = front
    if cmd.verb in KEY_VERBS and cmd.args.get("key") != "mouse" and isinstance(focus, dict):
        role, title = focus.get("role"), focus.get("title")
        if isinstance(role, str) and role and isinstance(title, str):
            out["focus"] = {"role": role, "title": title}
    return out or None
