"""File work the request says exactly: "make a folder called Cedar and move the
file amber into it", "rename birch to amber", "delete the file cedar".

Where every part of the request is one of these and names what is in the file
list in front, there is nothing left to decide, and no model is asked. Measured
with qwen3-vl:4b on Windows, on a computer without a graphics card: 20 to 30 s
for each step, and it pressed the wrong row, or renamed two files at once. The
lines go through the safety gate like a model's (deleting asks), and whether a
part is done is read from the list afterwards. Anything else is the planner's."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from ..commands import quote
from ..elements import element_name
from ..safety.scope import _NOT, _POLITE, ON_ASKING, MEANWHILE
from . import steps

NAME = r"[\"“']?(?P<{}>[^\W_][\w .()-]{{0,60}}?)[\"”']?"
WHAT, TO = NAME.format("what"), NAME.format("to")
THING = r"(?:the\s+|my\s+|this\s+)?(?:(?:file|folder|document|note|picture)\s+)?"
HERE = r"(?:\s+(?:here|in\s+(?:this|the)\s+(?:folder|window)))?"
PARTS = {
    "make": rf"(?:make|create|add)\s+(?:a\s+)?(?:new\s+)?folder(?:\s+here)?\s+(?:called|named)\s+{WHAT}{HERE}",
    "rename": rf"rename\s+{THING}{WHAT}\s+(?:to|into|as)\s+{TO}",
    "move": rf"(?:move|put)\s+{THING}{WHAT}\s+(?:in|into|to)\s+(?:the\s+|my\s+)?(?:folder\s+)?{TO}",
    "delete": rf"delete\s+{THING}{WHAT}",
    "open": rf"open\s+(?:the\s+|my\s+|this\s+)?(?:file|folder|document)\s+{WHAT}",
}
PARTS = {do: re.compile(rf"(?i){p}[\s.!]*$") for do, p in PARTS.items()}
OTHER_NAME = re.compile(
    rf"(?i)(?:(?:no|sorry|wait|actually|oh)[\s,.!-]+)*(?:(?:please\s+)?(?:call|name)\s+it|make\s+(?:that|it))\s+{TO}[\s.!]*$"
)
EXPLORER = re.compile(r"(?i)\bexplorer\s*$")
# "rename the file indigo to cedar" somewhere in a request: which file is meant.
MEANT = {
    "rename": re.compile(rf"(?i)\brename\s+{THING}{WHAT}\s+(?:to|into|as)\s+{TO}(?=[\s.!,;]|$)"),
    "cut": re.compile(rf"(?i)\b(?:move|cut)\s+{THING}{WHAT}\s+(?:in|into|to)\b"),
}
WORDS = 4  # more than that is a sentence, and no name


@dataclass(frozen=True)
class Part:
    do: str
    what: str
    to: str = ""


def read(request: str) -> list[Part]:
    """What is to be done, in order; [] when any part of it is something else."""
    first, _, then = request.rpartition(MEANWHILE)
    if ON_ASKING in request or _NOT.search(request.casefold().replace("’", "'")):
        return []
    if first:  # "rename heron to amber", and while that was done: "no, call it ember"
        parts, m = read(first), OTHER_NAME.match(then.strip())
        named = [i for i, p in enumerate(parts) if p.do in ("rename", "make")]
        if not m or len(named) != 1 or parts[named[0]].do != "rename":
            return []
        parts[named[0]] = replace(parts[named[0]], to=m["to"].strip())
        return parts
    out: list[Part] = []
    for clause in re.split(r"[.;!\n]+\s|,\s*|\b(?:and\s+then|and|then|after\s+that)\b", request):
        clause = clause.strip()
        while (m := _POLITE.match(clause.casefold())) and m.end():
            clause = clause[m.end() :].strip()
        if not clause:
            continue
        found = next(((do, m) for do, p in PARTS.items() if (m := p.match(clause))), None)
        if found is None:
            return []
        do, m = found
        part = Part(do, m["what"].strip(), (m.groupdict().get("to") or "").strip())
        if part.to.casefold() in ("it", "that folder", "the new one"):
            made = [p.what for p in out if p.do == "make"]
            if len(made) != 1:
                return []
            part = replace(part, to=made[0])
        if max(len(part.what.split()), len(part.to.split())) > WORDS or part.what.casefold() in ("it", "them", "all"):
            return []
        out.append(part)
    return out


def another(request: str, do: str, chosen: str, listed: Iterable[str], typed: Iterable[str] = ()) -> str:
    """The file the user named, when `chosen` is another one and is to be
    renamed or cut: "rename indigo to cedar", and "keep" is chosen. "" when it
    is that one, or the request names none that is in the list ("the oldest").
    `typed`: what was written in this task, which a file may be called since.
    Measured with qwen3-vl:4b on Windows: the user changed the name while the
    first was on its way, and the model gave the new one to the file below."""
    listed, typed, changed = list(listed), list(typed), MEANWHILE in request
    named = [m.groupdict() for m in MEANT[do].finditer(request)]
    meant = [m["what"] for m in named] + [m["to"] for m in named if m.get("to") and (changed or m["to"] in typed)]
    if not meant or any(same_file(chosen, m) or stem(chosen) == stem(m) for m in meant):
        return ""
    return next((name for name in listed for m in meant if same_file(name, m)), "")


class FileWork:
    """One request's file work, a part at a time."""

    def __init__(self, request: str):
        first, _, self.answer = request.partition(ON_ASKING)
        self.request, self.parts = request, read(first) if MEANWHILE not in self.answer else []
        self.asks = False  # the last line is a question, and the user's answer comes with the next request
        self.at, self.sent, self.waited = 0, False, False
        self.begun = False
        self.seen: list[str] = []  # what the list showed after each part, and not before it
        self.finished = False
        self.now: dict[str, str] = {}  # what a file that was renamed is called since
        # The user changed their mind: the box for the first name may still be open.
        self.box = bool(self.parts) and MEANWHILE in request
        self.before = [p for p in read(first.rpartition(MEANWHILE)[0]) if p.do == "rename"] if self.box else []

    def change(self, request: str) -> None:
        """The user said more. What was done already stays done."""
        self.request, self.parts, self.sent, self.waited = request, read(request), False, False
        self.box = bool(self.parts)

    @property
    def exact(self) -> bool:
        """The lines on their way give a file or a new folder the name the user said, and nothing else."""
        return self.sent and self.at < len(self.parts) and self.parts[self.at].do in ("make", "rename")

    @property
    def about(self) -> str:
        """What the lines on their way do, for the question about one of them."""
        if not self.sent or self.at >= len(self.parts):
            return ""
        part = self.parts[self.at]
        return {
            "make": f"Make the folder “{part.what}”",
            "rename": f"Rename “{part.what}” to “{part.to}”",
            "move": f"Move “{part.what}” into “{part.to}”",
            "delete": f"Delete “{part.what}”",
            "open": f"Open “{part.what}”",
        }[part.do]

    def give_up(self) -> list[str]:
        self.parts = []
        return []

    def _not_here(self) -> list[str]:
        """The planner may still bring the folder up, but not finish a half-done request with this."""
        return self.give_up() if self.begun else []

    def next(self, table, modifier: str = "ctrl") -> list[str]:
        """The lines for the next part, `done` after the last one, or [] when
        the planner has to look."""
        if not self.parts:
            return []
        rows = [(n, e) for n, e in steps.shown(table, self.request) if e.get("file") and e.get("enabled", True)]
        window = table.window or ""
        if not rows and not EXPLORER.search(window) and not self.sent:
            return self._not_here()
        if self.box:
            # Measured on Windows: "no, call it heron" came when "cedar" was in the box and not yet
            # the name. Explorer keeps what is in the box once it loses the keyboard.
            self.box, listed = False, steps.shown(table, self.request)
            files = {element_name(e) for _, e in rows}
            open_box = [e for _, e in listed if e.get("role") == "row" and element_name(e) not in files]
            if any(same_file(element_name(e), p.what) for e in open_box for p in self.parts):
                self.begun = True
                return ["press escape", "wait 400"]
        for p in self.before:  # the first name was given already
            if not self._find(p.what, rows) and self._find(p.to, rows):
                self.now[p.what.casefold()] = p.to
        self.before = []
        if self.sent:
            if not self._is_done(self.parts[self.at], rows, window):
                if self.waited:
                    return self.give_up()
                self.waited = True
                return ["wait 700"]
            self.seen.append(self._shown(self.parts[self.at]))
            self.at, self.sent, self.waited = self.at + 1, False, False
            if self.at == len(self.parts):
                self.parts, self.finished = [], True
                return [f"done {quote(' '.join(self.request.rpartition(MEANWHILE)[2].split())[:80])}"]
            if self.parts[self.at - 1].do == "move":
                return ["press alt+up" if modifier == "ctrl" else "press cmd+up", "wait 500"]
            if self.parts[self.at - 1].do == "open":
                return self.give_up()  # the rest is about what was opened
        fits = self._fits(self.parts[self.at], rows)
        if len(fits) > 1:
            self.asks, names = not self.answer, [" ".join(n.split())[:60].replace('"', "'") for n in fits[:4]]
            question = f'say "Which one do you mean: {", ".join(names[:-1])} or {names[-1]}?"'
            return [question] if self.asks else self.give_up()
        if fits:
            self.parts[self.at] = replace(self.parts[self.at], what=fits[0])
        lines = self._lines(self.parts[self.at], rows, modifier)
        if not lines:
            return self._not_here()
        self.sent = self.begun = True
        return lines

    def _fits(self, part: Part, rows) -> list[str]:
        """Those the words of the user could mean, when none is called just that:
        "delete the invoice", with one of March and one of June. [] when that
        is only one: whether it is that, the planner judges."""
        names = [element_name(e) for _, e in rows]
        if part.do == "make" or any(same_file(n, w) for n in names for w in (part.what, self.now.get(part.what, ""))):
            return []
        said = set(stem(part.what).split())
        fits = [n for n in dict.fromkeys(names) if said < set(re.findall(r"[^\W_]+", stem(n)))]
        if len(fits) > 1 and self.answer:
            told = set(re.findall(r"[^\W_]+", self.answer.casefold())) - said
            meant = [n for n in fits if set(re.findall(r"[^\W_]+", stem(n))) & told]
            return meant if len(meant) == 1 else fits
        return fits if len(fits) > 1 else []

    def _find(self, name: str, rows) -> dict | None:
        """The one in view of that name, as it is called or without its ending."""
        for said in dict.fromkeys((self.now.get(name.casefold(), name), name)):
            found = [e for _, e in rows if same_file(element_name(e), said)]
            if len(found) == 1:
                return found[0]
            if found:
                return None
        return None

    def _is_done(self, part: Part, rows, window: str) -> bool:
        there = lambda name: any(same_file(element_name(e), name) for _, e in rows)  # noqa: E731
        if part.do == "make":
            return there(part.what)
        if part.do == "rename":
            return there(part.to) and not there(part.what)
        if part.do == "move":
            return there(part.what) and part.to.casefold() in window.casefold()
        if part.do == "delete":  # an empty list may be one that is still being read
            return not there(part.what) and (bool(rows) or self.waited and bool(EXPLORER.search(window)))
        return stem(part.what) in window.casefold()

    @staticmethod
    def _shown(part: Part) -> str:
        return {
            "make": f"the folder “{part.what}” is in the list now",
            "rename": f"the list has “{part.to}” in place of “{part.what}”",
            "move": f"“{part.what}” is in the folder “{part.to}” now",
            "delete": f"“{part.what}” is no longer in the list",
            "open": f"the window of “{part.what}” is open",
        }[part.do]

    def _lines(self, part: Part, rows, modifier: str) -> list[str]:
        it = self._find(part.what, rows)
        if part.do == "make":
            if any(same_file(element_name(e), part.what) for _, e in rows):
                return []  # one of that name is there already
            return [f"press {modifier}+shift+n", "wait 400", f"type {quote(part.what)}", "press enter"]
        if it is None:
            return []
        at = "{} {}".format(*it["file"])
        if part.do == "rename":
            if any(same_file(element_name(e), part.to) for _, e in rows):
                return []
            self.now[part.what.casefold()] = part.to
            return steps._rename(it, part.to, modifier)
        if part.do == "move":
            into = self._find(part.to, rows)
            if into is None or into is it or not steps.FOLDER.search(str(into.get("value") or "")):
                return []
            return steps.put_into(it["file"], into["file"], modifier)
        if part.do == "delete":
            return [f"click {at}", "press delete" if modifier == "ctrl" else "press cmd+delete"]
        return [f"double {at}"]


def stem(name: str) -> str:
    return re.sub(r"\.\w{1,5}$", "", " ".join(name.split())).casefold()


def same_file(shown: str, said: str) -> bool:
    """Explorer leaves out the ending where the user has it so."""
    a, b = " ".join(shown.split()).casefold(), " ".join(said.split()).casefold()
    return a == b or stem(a) == stem(b) and (a == stem(a) or b == stem(b))
