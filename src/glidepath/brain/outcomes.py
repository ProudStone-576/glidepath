"""Independent outcome checks: a model's `done` is a proposal, not a result.

Measured on Windows (WINDOWS-BENCHMARKS.md, 18 December 2026): the model
wrote "played the first video" with the YouTube home page in front, 3 runs
out of 3, and the app took it, because the app's decider is the offline one
and its step_done answer is a constant 0.5, exactly the threshold.

At task start the planner's model is asked once, with the task text only and
in parallel with the first turn, for the task's subgoals and, for each, short
text the screen will show when it is done: part of a web address, a window
or tab title, a label. Nothing app-specific is built in here.

Each check is evaluated without a model against what the client reads from
the screen (element names and values). A check counts as evidence only if it
was false when the task started, so "YouTube" cannot verify a task that began
on YouTube. A field value holding text the agent typed in this task is not
evidence: a message in the compose box is not a sent message (a sent one
shows as a label). A subgoal with no check leaves the task inconclusive.

Verdicts: verified (every check is there as whole words, outside a question,
and at least one changed since the start), failed (a fresh read shows a check that does not hold: the planner
is told which), inconclusive (no plan, no fresh read, or nothing changed:
the old step_done question decides).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass, field

from ..commands import element_name
from ..providers.base import Message
from .loop import TEXT_ROLES

MAX_SUBGOALS = 6
MAX_CHECKS = 4
MIN_CHARS, MAX_CHARS = 3, 80
PLAN_TIMEOUT_S = 12.0
PLAN_TOKENS = 400

# A request, or a part of one, that only asks to bring something to the front.
BRINGS_UP = re.compile(
    r"(?:(?:please|now|just|can you|could you)\s+)*(?:open|launch|start|show me|go (?:back )?to|switch (?:back )?to|bring up)\b",
    re.I,
)
PARTS = re.compile(r"\s*(?:[,;.]|\band\b|\bthen\b)\s*", re.I)


def only_opens(task: str, acted: list[str]) -> bool:
    """The whole task is to bring things up ("open File Explorer and go to
    Pictures"), only `open` lines ran, and the last one named what the
    task's last part asks for. Then the app in front answers the task."""
    parts = [p for p in PARTS.split(task) if p]
    opened = [m[1] for line in acted if (m := re.fullmatch(r'open\s+"(.*)"', line.strip()))]
    if not parts or not opened or len(opened) != len(acted) or not all(BRINGS_UP.match(p) for p in parts):
        return False
    wanted = set(re.findall(r"\w{3,}", BRINGS_UP.sub("", parts[-1], count=1).casefold())) - {"the", "window", "app"}
    return bool(wanted) and wanted <= set(re.findall(r"\w{3,}", opened[-1].casefold()))


PROMPT = """You plan how to check a computer task, before it starts. Task:
{task}

Split it into its subgoals, in order (one or more, at most {n}). For each, give
short text that will be visible inside the app once that subgoal is done and
is not there before: part of the web address in the browser's address bar, a
tab's title, a label or button, or a message shown as sent. The checker reads
the app's own controls only: never a window's title bar or an app's name.
Prefer text you are certain of (a site's address pattern, words from the task).
A switch or checkbox shows as its name and its state: "<name> on", "<name> off".
Each subgoal needs its own text; leave "shows" empty when you cannot know it
in advance.

Reply with JSON only:
{{"subgoals": [{{"goal": "...", "shows": ["..."]}}]}}"""

# Added when Glidepath's own browser is in front (glidepath/browser.py): the
# checker also reads these facts from the browser itself.
BROWSER_FACTS = """
The checker also reads the browser page itself, and these exact phrases hold
when true: "media playing" or "media paused" (a video or audio on the page),
"<field name> filled" or "<field name> empty", "<checkbox name> checked",
"selected <text>" (text selected on the page), and the full web address with
each query value as "<name> <value>" (for example "search_query cats")."""


@dataclass
class Check:
    text: str
    baseline: bool | None = None  # held when the task started; None: not known


@dataclass
class Subgoal:
    goal: str
    checks: list[Check]
    met_turn: int | None = None


@dataclass
class Verdict:
    kind: str  # verified | failed | inconclusive
    detail: str = ""


def normalize(text: str) -> str:
    """Lower case, URL escapes and + decoded, whitespace collapsed."""
    if "%" in text or "+" in text:
        text = urllib.parse.unquote_plus(text)
    return " ".join(text.lower().split())


def parse_plan(reply: str) -> list[Subgoal]:
    """Subgoals from the model's reply; [] when it is not usable."""
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for g in (data.get("subgoals") if isinstance(data, dict) else None) or []:
        if not isinstance(g, dict):
            continue
        goal = str(g.get("goal") or "").strip()[:120]
        shows = g.get("shows") if isinstance(g.get("shows"), list) else []
        checks = [
            Check(normalize(s.strip()))
            for s in shows
            if isinstance(s, str) and MIN_CHARS <= len(s.strip()) <= MAX_CHARS and s.isprintable()
        ][:MAX_CHECKS]
        if goal:
            # Checks an earlier subgoal already has prove nothing new about
            # this one (measured: "play the first video" checked by the
            # search words): it counts as unchecked.
            earlier = {c.text for g in out for c in g.checks}
            if checks and {c.text for c in checks} <= earlier:
                checks = []
            out.append(Subgoal(goal, checks))
    return out[:MAX_SUBGOALS]


async def plan(provider, task: str, *, browser: bool = False) -> tuple[list[Subgoal], float]:
    """Ask the planner's model for the subgoals (text only, one call).
    Returns ([], ms) when it fails or is slow: checks are an addition.
    `browser`: browser facts are readable, so checks may name them."""
    t0 = time.perf_counter()
    prompt = PROMPT.format(task=task.strip()[:1000], n=MAX_SUBGOALS) + (BROWSER_FACTS if browser else "")
    parts: list[str] = []
    try:
        async with asyncio.timeout(PLAN_TIMEOUT_S):
            async for delta in provider.stream([Message("user", prompt)], max_tokens=PLAN_TOKENS):
                parts.append(delta)
    except Exception:
        return [], (time.perf_counter() - t0) * 1000
    return parse_plan("".join(parts)), (time.perf_counter() - t0) * 1000


def screen_texts(table, typed: Iterable[str] = ()) -> list[str] | None:
    """What the screen shows as text: element names, and values except a
    field or window title holding text the agent typed and has not
    submitted (Notepad names a new note by its first line). A switch or
    checkbox shows as its name and state ("wi-fi on"). None without a
    table."""
    if table is None:
        return None
    typed = [normalize(t) for t in typed if t and len(t.strip()) >= MIN_CHARS]
    out = []
    title = normalize(getattr(table, "window", None) or "")
    if title and not any(t in title for t in typed):
        out.append(title)
    for el in table.elements.values():
        name = element_name(el)
        # An edit box can carry its text as its name: Explorer's open rename
        # box read as the renamed file (measured in benchmarks/eval, the one
        # "done" there that was not).
        if name and not (el.get("role") in TEXT_ROLES and any(t in normalize(name) for t in typed)):
            out.append(normalize(name))
        value = el.get("value")
        if isinstance(value, str) and value:
            v = normalize(value)
            if v in STATES:  # means nothing without its name
                out.append(f"{normalize(name)} {v}")
                continue
            if not any(t in v for t in typed):
                out.append(v)
    return out


STATES = ("on", "off", "partly on", "selected")  # clients/windows/src/uia.rs state_value
NO_FRESH_READ = "no fresh screen read"


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


def holds(check: Check, texts: list[str]) -> bool:
    """The check's text in one screen text, or, for a check of several words,
    all of its words in one text in any order ("meeting moved to friday"
    holds for "The meeting has moved to Friday")."""
    if any(check.text in t for t in texts):
        return True
    need = words(check.text)
    if len(need) < 2:
        return False
    return any(set(need) <= set(words(t)) for t in texts)


# Letters of scripts that put spaces between words, and digits.
LETTER = r"[0-9a-z\u00df-\u052f]"
# A question of two words or more; "results?q=cats" in an address is none.
QUESTION = re.compile(r"[^.!?\n]*\s[^.!?\n]*\?(?=\W*(?:\s|$))")


def proves(check: Check, texts: list[str]) -> bool:
    """Whether the text is there as whole words and not only in a question.
    Weaker matches contradict nothing (`holds`), but they are no evidence.
    Measured in benchmarks/eval: "note" was seen in "Notepad", and "read" in
    the browser's "Mark all 34 messages as read?" before anyone answered."""
    text = check.text
    if not text.endswith("?"):
        texts = [QUESTION.sub(" ", t) for t in texts]
    start = f"(?<!{LETTER})" if re.match(LETTER, text) else ""
    end = f"(?:e?s)?(?!{LETTER})" if re.match(LETTER, text[-1:]) else ""
    whole = re.compile(start + re.escape(text) + end)
    if any(whole.search(t) for t in texts):
        return True
    need = set(words(text))
    return len(need) > 1 and any(need <= set(words(t)) for t in texts)


@dataclass
class Outcomes:
    subgoals: list[Subgoal]
    failures: int = 0  # `done` proposals a fresh read contradicted
    met: list[str] = field(default_factory=list)

    @property
    def checkable(self) -> bool:
        return any(g.checks for g in self.subgoals)

    def baseline(self, texts: list[str] | None) -> None:
        """What held before the task acted (None: nothing known)."""
        for g in self.subgoals:
            for c in g.checks:
                c.baseline = None if texts is None else proves(c, texts)

    def progress(self, texts: list[str] | None, turn: int) -> list[Subgoal]:
        """Subgoals met for the first time on this read."""
        new = []
        if texts is None:
            return new
        for g in self.subgoals:
            if g.met_turn is None and g.checks and all(proves(c, texts) for c in g.checks):
                if any(c.baseline is not True for c in g.checks):
                    g.met_turn = turn
                    self.met.append(g.goal)
                    new.append(g)
        return new

    def next_goal(self) -> Subgoal | None:
        return next((g for g in self.subgoals if g.met_turn is None), None)

    def judge(self, texts: list[str] | None) -> Verdict:
        if not self.checkable or texts is None:
            return Verdict("inconclusive", "no checks" if not self.checkable else NO_FRESH_READ)
        # A subgoal seen met after an earlier turn stays met: its evidence
        # (a search page's address) is gone once the next step runs.
        # One never seen, with a later one holding now, may have passed between
        # two reads: unknown, not failed.
        unseen = []
        for i, g in enumerate(self.subgoals):
            if g.met_turn is not None:
                continue
            missing = next((c for c in g.checks if not holds(c, texts)), None)
            if missing is None:
                continue
            if any(h.checks and all(holds(c, texts) for c in h.checks) for h in self.subgoals[i + 1 :]):
                unseen.append(g.goal)
                continue
            return Verdict("failed", f'{g.goal}: the screen does not show "{missing.text}"')
        if unseen:
            return Verdict("inconclusive", f"never seen on screen: {unseen[0]}")
        unchecked = [g.goal for g in self.subgoals if not g.checks]
        if unchecked:
            return Verdict("inconclusive", f"no check for: {unchecked[0]}")
        weak = next((c for g in self.subgoals if g.met_turn is None for c in g.checks if not proves(c, texts)), None)
        if weak:
            return Verdict("inconclusive", f'"{weak.text}" is only part of a word or of a question')
        changed = any(g.met_turn is not None for g in self.subgoals) or any(
            c.baseline is not True for g in self.subgoals for c in g.checks
        )
        if not changed:
            return Verdict("inconclusive", "every check already held before the task acted")
        return Verdict("verified", "; ".join(f'"{c.text}"' for g in self.subgoals for c in g.checks))
