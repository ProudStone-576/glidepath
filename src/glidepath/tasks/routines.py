"""Portable steps from an acknowledged task. Never serialize a raw command or AX value."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from itertools import takewhile
from typing import Any

from ..commands import MUTATING, Command, command_element, element_dialog, element_name, parse_line, quote
from ..elements import ACTIONABLE, ElementTable
from ..safety.gate import SafetyGate, fast_name_ok
from .conditions import Conditions, observe, private_name
from .conditions import public_line as _public_line

MAX_STEPS = 40
# A search parameter is up to this many plain words of the user's request
# ("tame impala"); one word only made every multi-word search ineligible.
MAX_WORDS = 6
# The Rust clients (Windows, Linux) name roles in lower case. Each maps to
# the AX role it stands for; a step keeps the client's own name, so it resolves
# against that client's tables. Without these every Windows step was "plan"
# and no routine could be saved there (offline suite, 19 Dec 2026).
CLIENT_ROLES = {
    "button": "AXButton",
    "field": "AXTextField",
    "link": "AXLink",
    "tab": "AXTab",
    "menuitem": "AXMenuItem",
    "cell": "AXCell",
    "row": "AXRow",
    "checkbox": "AXCheckBox",
    "radio": "AXRadioButton",
    "combobox": "AXComboBox",
    "slider": "AXSlider",
}
ROUTINE_ROLES = ACTIONABLE | CLIENT_ROLES.keys()
PLAN_KEYS = {"request", "target", "steps"}


def _search_field(el: dict) -> bool:
    # Unknown focus, a dialog, or a credential-like alias rules out recording
    # the whole task, including its request. Check again against the live field.
    # A client's "field" gets the same checks as AXTextField (the client never
    # lists a password field).
    role = el["role"]
    as_ax = {**el, "role": CLIENT_ROLES[role]} if role == "field" else el
    return SafetyGate.fast_field(as_ax) and (role == "AXSearchField" or "search" in element_name(el).casefold())


def _word(request: str, index: int | None, count: int = 1) -> str:
    """Words index..index+count-1 (1-based) of the request: the search term."""
    words = request.split()
    if (
        type(index) is not int
        or type(count) is not int
        or not 1 <= count <= MAX_WORDS
        or not 1 <= index <= len(words) - count + 1
    ):
        raise ValueError("invalid routine word")
    span = words[index - 1 : index - 1 + count]
    if any(len(w) > 40 or not w.isalpha() or not fast_name_ok(w) for w in span):
        raise ValueError("not a plain search term")
    term = " ".join(span)
    if not fast_name_ok(term):
        raise ValueError("not a plain search term")
    return term


def _span(request: str, text: str) -> int:
    """The 1-based start of `text` as consecutive whole words of the request."""
    want, words = text.split(), request.split()
    if not want or " ".join(want) != text:
        raise ValueError("not the user's words")
    for i in range(len(words) - len(want) + 1):
        if words[i : i + len(want)] == want:
            return i + 1
    raise ValueError("not the user's words")


# Codes that are no secret: "open the error codes in this manual".
PLAIN_CODES = re.compile(r"\b(error|status|exit|source|sample|example)[ -]codes?\b", re.I)


def _valid_goal(request: str, target: str) -> bool:
    return (
        _public_line(request, 512) and _public_line(target, 256) and not private_name(PLAIN_CODES.sub("page", request))
    )


@dataclass(frozen=True)
class Step:
    action: str
    role: str = ""
    label: str = ""
    word: int | None = None
    words: int = 1

    def payload(self) -> dict:
        if self.action == "plan" and not self.role:
            return {"action": "plan"}
        result: dict[str, Any] = dict(action=self.action, role=self.role, label=self.label)
        if self.word is not None:
            result["word"] = self.word
        if self.words != 1:
            result["words"] = self.words
        return result

    @classmethod
    def read(cls, data: dict, request: str) -> Step:
        if data == {"action": "plan"}:
            return cls("plan")
        if not isinstance(data, dict):
            raise ValueError("invalid routine step")
        action, role, label = data.get("action"), data.get("role"), data.get("label")
        if (
            action not in ("press", "focus", "type", "submit", "plan")
            or not isinstance(role, str)
            or role not in ROUTINE_ROLES
        ):
            raise ValueError("invalid routine action or role")
        if not _public_line(label, 200):
            raise ValueError("invalid routine label")
        step = cls(action, role, label, data.get("word"), data.get("words", 1))
        if action in ("type", "submit") and not _search_field({"role": role, "title": label}):
            raise ValueError("not a search field")
        if action == "type":
            _word(request, step.word, step.words)
        elif "word" in data or "words" in data:
            raise ValueError("unexpected routine word")
        if data != step.payload():
            raise ValueError("unexpected routine field")
        return step

    def matches(self, table: ElementTable) -> list[tuple[int, dict]]:
        """Every control of this role and exact name. A control that moved or
        got another number is still the one; a renamed one is not, and nothing
        that acts ever guesses which it became."""
        return [
            (n, el) for n, el in table.elements.items() if el["role"] == self.role and element_name(el) == self.label
        ]

    def resolve(self, table: ElementTable, request: str) -> Command | None:
        """Rebuild an element command for exactly one enabled target in this
        frame. A submit is Return in that field: the replay presses it only
        while the client reports the field focused (`submit_focus`)."""
        if self.action == "plan" or table.truncated:
            return None
        matches = self.matches(table)
        if len(matches) != 1:
            return None
        n, el = matches[0]
        if el.get("enabled") is False or element_dialog(el):
            return None
        line = f"{self.action} #{n}"
        if self.action in ("type", "submit") and not _search_field(el):
            return None
        if self.action == "type":
            line += " " + quote(_word(request, self.word, self.words))
        elif self.action == "submit":
            line = "press return"
        cmd = parse_line(line, width=table.width, height=table.height, elements=table)
        return cmd if isinstance(cmd, Command) else None


@dataclass(frozen=True)
class Routine:
    request: str
    target: str
    steps: tuple[Step, ...]
    conditions: Conditions = Conditions()
    # How the client saved it (`routines.set`), not part of the plan.
    name: str = field(default="", compare=False)
    off: bool = field(default=False, compare=False)

    def payload(self) -> dict:
        return dict(
            request=self.request,
            target=self.target,
            steps=[step.payload() for step in self.steps],
            **self.conditions.payload(),
        )

    @classmethod
    def read(cls, data: dict) -> Routine:
        # A plan saved before conditions existed has none, and runs without.
        if not isinstance(data, dict) or not PLAN_KEYS <= set(data) <= PLAN_KEYS | {"before", "after"}:
            raise ValueError("invalid routine")
        request, target, steps = data["request"], data["target"], data["steps"]
        if not _valid_goal(request, target) or not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
            raise ValueError("invalid routine")
        parsed = tuple(Step.read(step, request) for step in steps)
        for before, step in zip((None,) + parsed, parsed):
            if step.action == "submit" and not (
                before and before.action == "type" and (before.role, before.label) == (step.role, step.label)
            ):
                raise ValueError("a submit follows typing into the same field")
        return cls(request, target, parsed, Conditions.read(data))

    def filled(self, text: str) -> Routine | None:
        """This routine typing `text` instead of its own request's words, or
        None: it types no words, or two different ones, or `text` is not
        plain words by the same rules (`_word`). The request says so too, for
        the planner that may have to finish it."""
        spans = {(s.word, s.words) for s in self.steps if s.action == "type"}
        words = text.split()
        if len(spans) != 1 or not words:
            return None
        (word, count), request = spans.pop(), self.request.split()
        request[word - 1 : word - 1 + count] = words
        steps = tuple(replace(s, words=len(words)) if s.action == "type" else s for s in self.steps)
        try:
            read = Routine.read(replace(self, request=" ".join(request), steps=steps).payload())
        except ValueError:
            return None
        return replace(read, name=self.name, off=self.off)


@dataclass
class Recording:
    request: str
    target: str
    steps: list[Step] = field(default_factory=list)
    eligible: bool = True
    # The table the first step was planned from: what the screen showed before.
    start: ElementTable | None = None

    def acknowledge(self, cmd: Command, hit: dict | None = None, table: ElementTable | None = None) -> None:
        if not self.eligible or cmd.verb not in MUTATING:
            return
        if not self.steps:
            self.start = table
        if len(self.steps) >= MAX_STEPS or cmd.verb == "type" or "dictation_id" in cmd.args:
            self.eligible = False  # do not save a partial task or typing into unknown focus
            return
        last = self.steps[-1] if self.steps else None
        if cmd.verb == "press" and cmd.args.get("keys") == ["return"] and last and last.action == "type":
            # Return right after typing the user's words into a search field:
            # that field's submit, never a bare key sequence.
            self.steps.append(Step("submit", last.role, last.label))
            return
        el = command_element(cmd)
        action = cmd.verb.removeprefix("el_") if el else "plan"
        if hit is not None:
            el = hit
        if cmd.verb == "click" and cmd.args["button"] == "left" and cmd.args["count"] == 1:
            el, action = hit, "press"
        word, count = None, 1
        if cmd.verb == "el_type":
            # Refer to a word the user supplied. Never copy the model's typed text.
            try:
                if not el or not _search_field(el):
                    self.eligible = False
                    return
                text = cmd.args["text"]
                word = _span(self.request, text)
                count = len(text.split())
                _word(self.request, word, count)
            except ValueError:
                self.eligible = False
                return
        if not el or el["role"] not in ROUTINE_ROLES or not element_name(el) or element_dialog(el):
            self.steps.append(Step("plan"))  # never reuse bare coordinates or key sequences
        else:
            self.steps.append(Step(action, el["role"], element_name(el), word, count if word else 1))

    @property
    def typed(self) -> str:
        """The words of the request that the steps type, or ""."""
        spans = [_word(self.request, s.word, s.words) for s in self.steps if s.action == "type"]
        return spans[0] if spans else ""

    def later(self) -> list[tuple[str, str]]:
        """The controls that the steps after the first act on, up to where the planner takes over."""
        known = list(takewhile(lambda s: s.action != "plan", self.steps))
        return [(s.role, s.label) for s in known[1:]]

    def replayable(self) -> bool:
        return all(s.action != "plan" for s in self.steps)

    def candidate(self, status: str, end: ElementTable | None = None) -> Routine | None:
        """The routine a finished task offers. `end`: the table after its last
        step, for a client that takes conditions."""
        if status != "done" or not self.eligible or not self.steps or not _valid_goal(self.request, self.target):
            return None
        if not all(_public_line(s.label, 200) for s in self.steps if s.role):
            return None
        conditions = Conditions()
        if end is not None:
            # A plan step ends the replay, and the planner's own outcome
            # checks judge the end of such a task.
            conditions = observe(self.start, end if self.replayable() else None, self.later(), self.typed)
        return Routine(self.request, self.target, tuple(self.steps), conditions)
