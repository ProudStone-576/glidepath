"""What has to be on screen before a routine and what has to change by its end.

Facts are {role, title} of controls, as the element tables name them: never a
value, a link, a row or a line of text. They come from the element tables read
before the first step and after the last one, of a recorded run or of a
person's own demonstration, and both go through the same `stable` rule here.

A fact that changes from day to day would fail a good replay, and one that
quotes content would store it. So a title with a digit (a count, a time, a
price), a weekday, a month or a relative day, a title that reads like a
credential, and a long title are never facts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..commands import element_dialog, element_name
from ..decide.local import readings
from ..elements import ElementTable
from ..redact import redact
from ..safety.gate import SENSITIVE_FIELD

Fact = tuple[str, str]  # (role, title)

MAX_FACTS = 4  # of each kind: more of them only makes a good replay fail
MAX_TITLE = 60
MAX_TITLE_WORDS = 6
# Controls an app shows by design. Links, rows, cells and tabs are named by
# their content (a message, a file, a page) and text is content.
CONTROL_ROLES = frozenset(
    {
        *("button", "field", "menuitem", "checkbox", "radio", "combobox", "slider"),
        *("AXButton", "AXMenuButton", "AXPopUpButton", "AXDisclosureTriangle", "AXMenuItem", "AXCheckBox"),
        *("AXRadioButton", "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider"),
    }
)
_DAYS = re.compile(
    r"\b(mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(mon|tue|wed|thu|fri|sat|sun)\b"
    r"|\b(january|february|march|april|may|june|july|august|september|october|november|december)\b"
    r"|\b(jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\b"
    r"|\b(today|tonight|yesterday|tomorrow|now|ago|am|pm|noon|midnight)\b"
    r"|\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|hundred|thousand)\b"
)


def public_line(value: Any, limit: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and bool(value.strip())
        and value.isprintable()
        and redact(value) == value
    )


def private_name(text: str) -> bool:
    """A name that reads like a credential, an account or a payment field."""
    return any(SENSITIVE_FIELD.search(r) for r in readings(text))


def stable(role: Any, title: Any) -> bool:
    """A control's name that says the same thing on every run."""
    return (
        isinstance(role, str)
        and role in CONTROL_ROLES
        and public_line(title, MAX_TITLE)
        and title == title.strip()
        and len(title.split()) <= MAX_TITLE_WORDS
        and any(ch.isalpha() for ch in title)
        and not any(ch.isnumeric() for ch in title)
        and not _DAYS.search(title.casefold())
        and not private_name(title)
    )


def facts(table: ElementTable | None) -> list[Fact]:
    """The stable controls of one table, in its order, each once."""
    if table is None:
        return []
    found = ((el["role"], element_name(el)) for el in table.elements.values() if not element_dialog(el))
    return list(dict.fromkeys(f for f in found if stable(*f)))


@dataclass(frozen=True)
class Conditions:
    before: tuple[Fact, ...] = ()  # present before the first step
    appeared: tuple[Fact, ...] = ()  # present after the last one
    gone: tuple[Fact, ...] = ()  # and no longer there

    def payload(self) -> dict:
        """The optional `before` and `after` of a saved plan, empty when there is nothing to check."""
        rows = {
            k: [dict(role=r, title=t) for r, t in getattr(self, k)]
            for k in ("before", "appeared", "gone")
            if getattr(self, k)
        }
        before = {"before": rows.pop("before")} if "before" in rows else {}
        return {**before, **({"after": rows} if rows else {})}

    @classmethod
    def read(cls, data: dict) -> Conditions:
        """The conditions of a saved plan. Raises ValueError on anything the brain would not have written."""
        after = data.get("after", {})
        if not isinstance(after, dict) or not set(after) <= {"appeared", "gone"} or ("after" in data and not after):
            raise ValueError("invalid routine conditions")
        given = {"before": data.get("before"), **{k: after.get(k) for k in ("appeared", "gone")}}
        lists = {k: _facts_of(v) for k, v in given.items() if v is not None}
        found = cls(**lists)
        if set(found.appeared) & set(found.gone):
            raise ValueError("a control cannot both appear and go away")
        return found

    def missing(self, table: ElementTable) -> list[Fact]:
        """What the table does not show of `before`."""
        return [f for f in self.before if f not in _named(table)]

    def unmet(self, table: ElementTable) -> list[Fact]:
        """What the table does not prove of `after`. A table cut short cannot prove that a control is gone."""
        there = _named(table)
        return [f for f in self.appeared if f not in there] + [f for f in self.gone if table.truncated or f in there]


def _named(table: ElementTable) -> set[Fact]:
    return {(el["role"], element_name(el)) for el in table.elements.values()}


def _facts_of(rows: Any) -> tuple[Fact, ...]:
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_FACTS:
        raise ValueError("invalid routine conditions")
    out = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"role", "title"} or not stable(row["role"], row["title"]):
            raise ValueError("invalid routine condition")
        out.append((row["role"], row["title"]))
    if len(set(out)) != len(out):
        raise ValueError("duplicate routine condition")
    return tuple(out)


def observe(before: ElementTable | None, after: ElementTable | None, later: Iterable[Fact], typed: str) -> Conditions:
    """The conditions of a run that worked, from its first and its last table.

    `later`: the controls that the steps after the first act on. Those already
    there at the start must be there on a replay too, or it would stop half
    way. `typed`: the search term, which names results and not controls.
    A table cut short proves no change, so it gives none.
    """
    start, end = facts(before), facts(after)
    whole = before is not None and after is not None and not (before.truncated or after.truncated)
    return select(
        later,
        start,
        [f for f in end if f not in _named(before)] if whole else (),
        [f for f in start if f not in _named(after)] if whole else (),
        typed,
    )


def select(later: Iterable[Fact], before: Iterable[Fact], appeared: Iterable[Fact], gone: Iterable[Fact], typed: str):
    """At most MAX_FACTS of each kind, by the one rule for what a condition may be."""

    def keep(rows: Iterable[Fact]) -> tuple[Fact, ...]:
        good = (f for f in dict.fromkeys(rows) if stable(*f) and not (typed and typed.casefold() in f[1].casefold()))
        return tuple(good)[:MAX_FACTS]

    needed = set(later)
    came = keep(appeared)
    return Conditions(keep(f for f in before if f in needed), came, keep(f for f in gone if f not in came))
