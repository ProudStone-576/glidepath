"""What an action does, judged by its effect, not by the words around it.

The WhatsApp incident (18 December 2026): the model typed "check this out"
into a chat and pressed Return. Nothing in the line, the target or the task
said "send", so no keyword rule asked. What made it consequential is
structural: content the agent put into the app was about to be submitted.

Content enters an app by typing (`type`, `type #N`) or pasting (Ctrl+V,
Cmd+V, Shift+Insert). Until something submits it, it is pending. These can
submit it, whatever the app, target or task:

- Return or an Enter chord (Ctrl+Enter, Ctrl+M, Ctrl+J), pressed, held or
  typed as a line break;
- Space pressed on something that is not a text field;
- a click, double click, drag, mouse button release or accessibility press
  on something that is not a text field (a Send button with no name, an
  icon, a pixel with nothing known under it).

Each of those, with content pending, is a commit and always asks. The
approval covers that one action (safety/authority.py). Unknown fails closed:
a target or focus the brain cannot name counts as not a text field. The one
exception is a field the platform itself reports as a search field
(AXSearchField): Return there runs a search, not a send. Windows and Linux
report every text box as "field", so there Return after typed text asks.
Return submits what the focused element holds, so with focus on a search
field it is a search even when text is pending elsewhere; a click or Space
on a button is not limited that way.

Pending content is kept per window (the client's opaque `front` token),
for the whole session, and is cleared only after a commit in that window
ran. Content recorded under a window that turns out to be stale stays
pending: more prompts, never fewer.

What an *earlier* task left behind is the one case that is looked at more
closely (`PendingContent.counted`): it no longer counts for a line that cannot
submit it. Measured on Windows (benchmarks/eval): a name typed into a web form
that was sent long ago made every button of every program ask, "Sort" in
Explorer too, and who is asked all day says yes without reading.

A plain text editor (`NOTE_EDITORS`) has nowhere to send anything: Return in its
text is a new line, and its menu item for Ctrl+S does what Ctrl+S does, which
never asked. Measured there: up to four questions for two lines and "save it".
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..commands import Command, command_element, element_describe, element_dialog, element_name

# Roles that take text: a press or click there moves the caret, it submits
# nothing. Not "document": Windows reports a whole web page as one, and an
# unlabeled Send icon in it hit-tests to the page.
TEXT_TARGET_ROLES = frozenset({"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "field", "combobox"})
# Controls whose activation only selects or toggles, by platform contract: a
# click there changes a setting or a selection and submits nothing. Buttons,
# links, menu items and anything unknown can submit and are not here.
SELECTING_ROLES = frozenset(
    {"checkbox", "radio", "tab", "slider", "row", "cell"}
    | {"AXCheckBox", "AXRadioButton", "AXTab", "AXSlider", "AXRow", "AXCell", "AXIncrementor", "AXDisclosureTriangle"}
)
KEY_VERBS = frozenset({"press", "hold", "type", "el_type"})
SEARCH_ROLES = frozenset({"AXSearchField"})
PASTE_CHORDS = ({"control", "v"}, {"cmd", "v"}, {"shift", "insert"})
ENTER_CHORDS = ({"control", "m"}, {"control", "j"})
POINTER_VERBS = frozenset({"click", "double", "drag", "el_press"})
TEXT_VERBS = frozenset({"type", "el_type"})
LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85  ")
PASTED = "[pasted from the clipboard]"
# By the program's own name, as the client reads it from Windows: nothing a page
# or a document says can put a window among them. Not chat programs, mail or
# code editors: there Return in a field of many lines may send.
NOTE_EDITORS = frozenset({"notepad", "notepad.exe"})
NOTE_H = 60  # its text is at least this high (frame pixels); a box for a file name or a search is not
SAVES = re.compile(r"\bctrl\s?\+\s?s$", re.I)  # "Save Ctrl+S", not "Save as Ctrl+Shift+S"
PENDING_CAP = 32
PREVIEW_CHARS = 60

COMMIT = "submits content typed or pasted in this task"
# Asked all the same: what an earlier task left in an app is still there. The
# question must not say this task wrote it (seen in benchmarks/eval: nothing
# was typed, and "Remove the report" asked about "ember" from three tasks ago).
EARLIER = "may submit content typed or pasted earlier"


@dataclass
class Entry:
    window: str | None
    role: str
    preview: str
    digest: str
    chars: int
    earlier: bool = False  # from before this task
    app: str | None = None  # the program it was typed into, as the client names it
    agreed: bool = False  # the user said yes to a click that could submit it, and the click ran


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


class PendingContent:
    """Content put into apps and not submitted yet, by window. One record
    per session, like the typed line: a task can type and the next submit."""

    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self.overflow = False
        self._removed: list[Entry] = []
        self._agreed: list[Entry] = []
        self._overflowed = False

    def add(self, window: str | None, text: str, role: str = "", app: str | None = None) -> None:
        if not text:
            return
        self.entries.append(Entry(window, role, text[:PREVIEW_CHARS], digest(text), len(text), app=app))
        if len(self.entries) > PENDING_CAP:
            self.entries = self.entries[-PENDING_CAP:]
            self.overflow = True  # some content is no longer listed: every commit check counts it

    def new_task(self) -> None:
        for e in self.entries:
            e.earlier = True

    def pending(self) -> bool:
        return bool(self.entries) or self.overflow

    def all_earlier(self) -> bool:
        return bool(self.entries) and not self.overflow and all(e.earlier for e in self.entries)

    def counted(self, window: str | None, app: str | None, shown: Iterable[str] | None) -> PendingContent:
        """What a line in this window could submit. `shown`: every name and
        value in the window's complete list of controls, None when there is no
        such list. Left out is only what an earlier task typed, is in none of
        them, and was typed into another program, or in this window and the
        user agreed to a click that sent it; and what stands in a note, for
        every other program. Anything unknown counts."""
        if shown is None or not window or not app or self.overflow:
            return self
        texts = [" ".join(t.split()) for t in shown]

        def gone(e: Entry) -> bool:
            if _editor(e.app) and not _editor(app) and e.preview != PASTED:
                return True
            if not e.earlier or not e.window or not e.app or e.preview == PASTED:
                return False
            if e.app.casefold() == app.casefold() and not (e.window == window and e.agreed):
                return False
            text = " ".join(e.preview.split())
            return bool(text) and not any(text in t for t in texts)

        view = PendingContent()
        view.entries = [e for e in self.entries if not gone(e)]
        return view

    def agreed(self, window: str | None) -> None:
        """A click that could submit what is in `window` was allowed by the user."""
        self._agreed = [e for e in self.entries if e.window == window and not e.agreed]
        for e in self._agreed:
            e.agreed = True

    def committed(self, window: str | None) -> None:
        """A Return or Enter in `window` was allowed: what was typed there is
        gone. A click is not known to have submitted anything (it may have
        hit another button), so it clears nothing and the next one asks too.
        Unknown windows clear nothing but their own unknown-window entries."""
        self._removed = [e for e in self.entries if e.window == window]
        self._overflowed = self.overflow
        self.entries = [e for e in self.entries if e.window != window]
        if not self.entries:
            self.overflow = False

    def settled(self) -> None:
        """A line that is not a commit ran: an earlier commit can no longer be undone."""
        self._removed, self._overflowed, self._agreed = [], False, []

    def not_run(self) -> None:
        """The commit allowed last did not run (refused or failed at the
        client): the content is still there."""
        self.entries = self._removed + self.entries
        self.overflow = self.overflow or self._overflowed
        for e in self._agreed:
            e.agreed = False
        self._removed, self._overflowed, self._agreed = [], False, []

    def describe(self) -> str:
        if self.overflow:
            return "more typed text than the brain keeps track of"
        newest = self.entries[-1]
        more = f" and {len(self.entries) - 1} more" if len(self.entries) > 1 else ""
        text = newest.preview + ("..." if newest.chars > len(newest.preview) else "")
        return f'"{text}"{more}'

    def fingerprint(self) -> str:
        return digest("|".join(e.digest for e in self.entries) + ("+" if self.overflow else ""))


def _printable(text: str) -> str:
    """Typed text without control keys (Tab, Escape, Backspace move or erase;
    they put nothing in)."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cc")


def _keys(cmd: Command, held: Iterable[str]) -> set[str]:
    if cmd.verb == "press":
        return set(cmd.args["keys"]) | set(held)
    if cmd.verb == "hold" and cmd.args.get("key") != "mouse":
        return {cmd.args["key"]} | set(held)
    return set()


def content_added(cmd: Command, held: Iterable[str] = ()) -> str | None:
    """The content this line puts into the focused app, or None."""
    held = set(held)
    if cmd.verb in TEXT_VERBS:
        if held & {"cmd", "control", "option"}:
            # Under a held modifier each character is a chord: v under control pastes.
            return PASTED if any(ch.lower() == "v" for ch in cmd.args["text"]) and held & {"control", "cmd"} else None
        # What a line break submits is checked by commit_reason; what follows
        # the last one stays in the field.
        text = cmd.args["text"]
        last = max((i for i, ch in enumerate(text) if ch in LINE_BREAKS), default=-1)
        return _printable(text[last + 1 :]) or None
    keys = _keys(cmd, held)
    if any(c <= keys for c in PASTE_CHORDS):
        return PASTED
    return None


# What the Windows client says of a program's own menu item that opens a menu
# (clients/windows/src/uia.rs). It never says so of an item in a web page.
def _editor(app: str | None) -> bool:
    return bool(app) and app.casefold() in NOTE_EDITORS


def stays_here(cmd: Command, el: object, app: str | None) -> bool:
    """A new line in a note, or its Save: nothing leaves this computer."""
    if not _editor(app) or not isinstance(el, dict) or element_dialog(el):
        return False
    role = str(el.get("role") or "")
    if cmd.verb in POINTER_VERBS:
        return role == "menuitem" and bool(SAVES.search(element_name(el).strip()))
    return role in ("field", "document") and float(el.get("h") or 0) >= NOTE_H


MENU_OPEN = "its menu is open"
MENU_STATES = frozenset({"opens a menu", MENU_OPEN})


def opens_menu(el: object) -> bool:
    return isinstance(el, dict) and el.get("role") == "menuitem" and el.get("value") in MENU_STATES


def menu_is_open(el: object) -> bool:
    return opens_menu(el) and el["value"] == MENU_OPEN


def _cannot_submit(el: object) -> bool:
    if opens_menu(el):
        return True  # "File" shows a list: measured, the question about it closed the menu it had opened
    return isinstance(el, dict) and str(el.get("role") or "") in TEXT_TARGET_ROLES | SELECTING_ROLES


# A submit of text already submitted in this task says so in its prompt
# (measured: an approved message sent twice when the planner retyped it).
REPEATED = "the same text was already submitted in this task"


def commit_digests(cmd: Command, pending: PendingContent, held: Iterable[str] = ()) -> set[str]:
    """Digests of the content a submit by this line sends: what is pending
    and the text before the line's own line break."""
    out = {e.digest for e in pending.entries}
    if cmd.verb in TEXT_VERBS and not set(held) & {"cmd", "control", "option"}:
        text = cmd.args["text"]
        cut = next((i for i, ch in enumerate(text) if ch in LINE_BREAKS), -1)
        own = _printable(text[:cut]) if cut > 0 else ""
        if own:
            out.add(digest(own))
    return out


def commit_reason(
    cmd: Command,
    pending: PendingContent,
    targets: Sequence[dict] = (),
    held: Iterable[str] = (),
    mouse_held: bool = False,
    app: str | None = None,
) -> str | None:
    """Why this line commits content, or None. `targets`: what the line
    lands on as the brain sees it (the focused element for keys, the hit
    element for a pointer line); element lines carry their own."""
    held = set(held)
    own = ""
    if cmd.verb in TEXT_VERBS and not held & {"cmd", "control", "option"}:
        text = cmd.args["text"]
        cut = next((i for i, ch in enumerate(text) if ch in LINE_BREAKS), -1)
        if cut < 0:
            return None
        own = _printable(text[:cut])
        submits = True
    elif cmd.verb in ("press", "hold"):
        keys = _keys(cmd, held)
        submits = "return" in keys or "enter" in keys or any(c <= keys for c in ENTER_CHORDS)
        if not submits and "space" in keys:
            el = command_element(cmd) or (targets[0] if targets else None)
            submits = not _cannot_submit(el)
    elif cmd.verb in POINTER_VERBS or (
        cmd.verb == "release" and (cmd.args.get("key") == "mouse" or (cmd.args.get("key") == "all" and mouse_held))
    ):
        el = command_element(cmd) or (targets[0] if targets else None)
        submits = not _cannot_submit(el)
    else:
        return None
    if not submits or not (pending.pending() or own):
        return None
    receiver = command_element(cmd) or (targets[0] if targets else None)
    if not held and all(stays_here(cmd, t, app) for t in ([receiver] if command_element(cmd) else targets or [None])):
        return None
    if cmd.verb not in POINTER_VERBS and isinstance(receiver, dict) and receiver.get("role") in SEARCH_ROLES:
        return None  # Return in a search field runs the search
    what = pending.describe() if pending.pending() else f'"{own[:PREVIEW_CHARS]}"'
    el = command_element(cmd) or (targets[0] if targets else None)
    where = f" via {element_describe(el)}" if isinstance(el, dict) else ""
    return f"{EARLIER if pending.all_earlier() and not own else COMMIT}: {what}{where}"
