"""Portable steps from an acknowledged task. Never serialize a raw command or AX value."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..commands import MUTATING, Command, command_element, element_dialog, element_name, parse_line, quote
from ..decide.local import readings
from ..elements import ACTIONABLE, ElementTable
from ..redact import redact
from ..safety.gate import SENSITIVE_FIELD, SafetyGate, fast_name_ok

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


def _public_line(value: Any, limit: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and bool(value.strip())
        and value.isprintable()
        and redact(value) == value
    )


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


def _valid_goal(request: str, target: str) -> bool:
    return (
        _public_line(request, 512)
        and _public_line(target, 256)
        and not any(SENSITIVE_FIELD.search(r) for r in readings(request))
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

    def resolve(self, table: ElementTable, request: str) -> Command | None:
        """Rebuild an element command for exactly one enabled target in this
        frame. A submit is Return in that field: the replay presses it only
        while the client reports the field focused (`submit_focus`)."""
        if self.action == "plan" or table.truncated:
            return None
        matches = [
            (n, el) for n, el in table.elements.items() if el["role"] == self.role and element_name(el) == self.label
        ]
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

    def payload(self) -> dict:
        return dict(request=self.request, target=self.target, steps=[step.payload() for step in self.steps])

    @classmethod
    def read(cls, data: dict) -> Routine:
        if not isinstance(data, dict) or set(data) != {"request", "target", "steps"}:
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
        return cls(request, target, parsed)


@dataclass
class Recording:
    request: str
    target: str
    steps: list[Step] = field(default_factory=list)
    eligible: bool = True

    def acknowledge(self, cmd: Command, hit: dict | None = None) -> None:
        if not self.eligible or cmd.verb not in MUTATING:
            return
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

    def candidate(self, status: str) -> Routine | None:
        if status != "done" or not self.eligible or not self.steps or not _valid_goal(self.request, self.target):
            return None
        if not all(_public_line(s.label, 200) for s in self.steps if s.role):
            return None
        return Routine(self.request, self.target, tuple(self.steps))
