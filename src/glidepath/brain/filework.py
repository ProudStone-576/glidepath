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


class FileWork:
    """One request's file work, a part at a time."""

    def __init__(self, request: str):
        self.request, self.parts = request, read(request)
        self.at, self.sent, self.waited = 0, False, False
        self.begun = False
        self.now: dict[str, str] = {}  # what a file that was renamed is called since

    def change(self, request: str) -> None:
        """The user said more. What was done already stays done."""
        self.request, self.parts, self.sent, self.waited = request, read(request), False, False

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
        if self.sent:
            if not self._is_done(self.parts[self.at], rows, window):
                if self.waited:
                    return self.give_up()
                self.waited = True
                return ["wait 700"]
            self.at, self.sent, self.waited = self.at + 1, False, False
            if self.at == len(self.parts):
                self.parts = []
                return [f"done {quote(' '.join(self.request.rpartition(MEANWHILE)[2].split())[:80])}"]
            if self.parts[self.at - 1].do == "move":
                return ["press alt+up" if modifier == "ctrl" else "press cmd+up", "wait 500"]
            if self.parts[self.at - 1].do == "open":
                return self.give_up()  # the rest is about what was opened
        lines = self._lines(self.parts[self.at], rows, modifier)
        if not lines:
            return self._not_here()
        self.sent = self.begun = True
        return lines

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
        if part.do == "delete":
            return bool(rows) and not there(part.what) or not rows and bool(EXPLORER.search(window))
        return stem(part.what) in window.casefold()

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
