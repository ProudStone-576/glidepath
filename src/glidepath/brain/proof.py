"""What the screen itself says of the result, read by code and never by the
model that did the work.

Measured with qwen3-vl:4b on Windows (benchmarks/eval): 25 of 26 right results
ended as "not confirmed", while the page said "Reserved 9", "Signed. Thank
you." or "Noor is on the list.", or the note was there and saved.

Both rules were tried on every Windows run recorded until then before they
were used, at every step and not only the last one. Only what came after the
last press or was not in the note before counts. What they cannot tell stays
"not confirmed".

A task ends at the proof, whether or not the planner says so. Measured on
Windows: two lines were in the note and saved after 60 s, and the model went on
for 5 minutes, saved it nine times and wrote both lines again.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from ..safety.scope import _CLAUSE, _LEAVE, _NOT, _same_word, DEED_WORDS, MEANWHILE, ON_ASKING, PAST_FORMS, Scope
from ..safety.scope import content_words, named, says_done

WENT_WRONG = re.compile(
    r"\b(?:error|fail\w*|could\s?n[o']?t|can\s?not|can't|unable|denied|wrong|problem|try\s+again)\b", re.I
)
# A page that wants something is not done: "Please choose a branch", "Are you sure?".
ASKS = re.compile(
    r"\?|\b(?:please|must|needs?|needed|required?|missing|empty|invalid|first|still|yet|choose|enter|select|sure|"
    r"will\s+be|no|none|nothing)\b",
    re.I,
)
FINISHED = re.compile(r"\b(?:done|completed?|success\w*)\b", re.I)  # "Thank you." alone says nothing of it
SAYS_CHARS = 90
SAYS_MORE = re.compile(r"(?:it|that|this|they|these|those)(?:'s|\s+(?:is|are|was|were))\b", re.I)
SAVES = re.compile(r"\b(?:sav(?:e|es|ing)|keep)\b", re.I)
OPENS_ONE = re.compile(r"\s*(?:please\s+)?(?:open|go\s+to|show(?:\s+me)?|öffne|zeig(?:e)?(?:\s+mir)?)\b", re.I)
PLACES = re.compile(
    r"\b(?:above|below|before|between|top|start|beginning|second|third|fourth|middle|\d+(?:st|nd|rd|th))\b", re.I
)
UNSAVED = re.compile(r"^[*•●]\s*|\s*[*•●]$")  # how editors mark a title: "*birch.txt - Notepad"
ABOUT_NOTES = frozenset(
    "add append another bottom change correct edit end enter file first fix insert keep last line lines more move moved "
    "name new note notes one open put replace save say saying says text then three two type under update write".split()
)
KINDS = (
    frozenset("monday tuesday wednesday thursday friday saturday sunday".split()),
    frozenset(
        "january february march april may june july august september october november december".split(),
    ),
)


def _parts(request: str) -> list[str]:
    """The clauses of a request; one that only says more of the one before it
    ("record the meter reading, it is 2791") belongs to that."""
    out: list[str] = []
    for clause in _CLAUSE.split(request.replace(MEANWHILE, ". ").replace(ON_ASKING, ". ")):
        if out and SAYS_MORE.match(clause.strip()):
            out[-1] += f" {clause}"
        else:
            out.append(clause)
    return out


def _unsaid(text: str, known: set[str]) -> bool:
    return any(not any(_same_word(a, b) for b in known) for a in content_words(text))


def _cut_short(typed: str, request: str) -> bool:
    """What was dictated without the "the" it began with."""
    words, said = _plain(typed), _plain(request)
    at = [i for i in range(len(said)) if said[i : i + len(words)] == words]
    return len(words) > 2 and bool(at) and all(i and said[i - 1] in ("the", "a", "an", "my") for i in at)


def page_says(
    scope: Scope,
    pressed: Sequence[str],
    typed: Iterable[str],
    chosen: Iterable[str],
    news: Iterable[str],
    window: str,
    around: Iterable[str] = (),
    fields: Sequence[str] = (),
) -> str:
    """The new text that says the request was carried out, once the last of
    `pressed`, a button, was pressed: it names the deed as done or repeats who
    or what it was about, and all that the user named was entered, chosen or
    pressed. `news`: the plain texts that came since;
    `around`: the others, which only say what the page is about; `fields`: what
    the fields of the form held when it was sent. "" when none does."""
    request, typed, news = scope.text, list(typed), list(news)
    if not scope.known or not scope.permitted or scope.again or scope.reads_only or _NOT.search(request.casefold()):
        return ""
    if not pressed or pressed.count(pressed[-1]) > 1:
        return ""  # what was sent twice is not what was asked for
    said = content_words(request)
    if any(_unsaid(t, said) or _cut_short(t, request) for t in typed) or any(
        WENT_WRONG.search(t) or _NOT.search(t.casefold()) for t in news
    ):
        return ""
    had = [*typed, *pressed, *chosen, *fields, window]
    first, _, then = request.rpartition(MEANWHILE)
    names = [*named(then), *(n for n in named(first) if not n.isdigit())]  # "4 for Wanda", then "make that 9"
    have = {w for t in [*had, *news] for w in re.findall(r"[^\W_]+", t.casefold())}
    if any(n.casefold() not in have for n in names):
        return ""
    # "Reserve 5 for Emeka and log out", "the language to Danish and the theme to
    # dark": nothing of the second half was done or said. That the page has a
    # label "Theme" is no answer to it.
    answered = content_words(" ".join([*typed, *pressed, *chosen, *fields, *news]))
    for clause in _parts(request):
        words = set() if _LEAVE.match(clause.strip()) else content_words(clause)
        words = words - DEED_WORDS or words
        if words and not any(_same_word(a, b) for a in words for b in answered):
            return ""
    known = content_words(" ".join([*had, *news, *around]))
    if any(not f.strip() or _unsaid(f, said) for f in fields) and _unsaid(request, known | DEED_WORDS):
        return ""  # "6 lanterns for Oskar", and what it is about was left empty, or says something else
    numbers = {n for t in [request, *had] for n in re.findall(r"\d+", t)}
    about = {n.casefold() for n in named(request)}
    for text in news:
        words = set(re.findall(r"[^\W_]+", text.casefold()))
        own = any(text.strip().casefold() in t.casefold() for t in typed)
        if own or len(text) > SAYS_CHARS or ASKS.search(text) or {w for w in words if w.isdigit()} - numbers:
            continue
        if says_done(pressed[-1], text, finished=True) or words & (PAST_FORMS | about) or FINISHED.search(text):
            return text
    return ""


def opened(scope: Scope, best: Sequence[str], pressed: str, before: str, now: str) -> bool:
    """The user wanted the one opened that has the most of something and nothing
    else, code worked out which that is (`best`, steps.first_of), its link was
    pressed, and the window is called after it now. Measured with qwen3-vl:4b:
    the right page was open, and two answers later it told the user that the
    page does not show who has the most."""
    parts = [p for p in _parts(scope.text) if p.strip()]
    if len(best) != 1 or len(parts) != 1 or not OPENS_ONE.match(parts[0]) or _NOT.search(parts[0].casefold()):
        return False
    called = re.compile(rf"\b{re.escape(best[0].strip())}\b", re.I)
    return pressed.strip() == best[0].strip() and bool(called.search(now)) and not called.search(before)


def _lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def _plain(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def _dictated(lines: Sequence[str], request: str) -> bool:
    """Each of these lines stands in the request word for word, in this order,
    without any of the words around it ("add a last line that says ...")."""
    said, at = _plain(request), 0
    for line in lines:
        words = _plain(line)
        if not words or ABOUT_NOTES & set(words):
            return False
        found = next((i for i in range(at, len(said)) if said[i : i + len(words)] == words), None)
        if found is None:
            return False
        at = found + len(words)
    return True


def _corrected(was: str, now: str, request: str) -> bool:
    """One day, month or number of this line became the one the request says,
    and there was only one of that kind which could be meant."""
    old, new = _plain(was), _plain(now)
    changed = [(a, b) for a, b in zip(old, new) if a != b]
    if len(old) != len(new) or len(changed) != 1 or changed[0][1] not in _plain(request):
        return False
    for kind in (*KINDS, {w for w in old + new if w.isdigit()}):
        if changed[0][0] in kind:
            return changed[0][1] in kind and sum(w in kind for w in old) == 1
    return False


def note_saved(scope: Scope, before: str, now: str, title: str) -> str:
    """What the user dictated for a note is at its end, or the one day or
    number they corrected is right, all else is as it was, and the editor's
    title does not mark it as unsaved. `before`: what it said when the task
    came to it. "" when that is not all so, or cannot be told: a line that
    belongs above another one, a number that was read somewhere else."""
    request = scope.text
    if not SAVES.search(request) or not scope.known or not scope.permitted or UNSAVED.search(title):
        return ""
    if _NOT.search(request.casefold()) or MEANWHILE in request or PLACES.search(request):
        return ""
    was, there = _lines(before), _lines(now)
    if len(there) != len(set(there)):
        return ""  # a line that stands there twice
    if len(there) > len(was) and there[: len(was)] == was:
        new = there[len(was) :]
        right = _dictated(new, request)
    else:
        new = [b for a, b in zip(was, there) if a != b]
        right = len(was) == len(there) and len(new) == 1 and _corrected(was[there.index(new[0])], new[0], request)
    have = content_words(f"{now} {title}") | content_words(" ".join(ABOUT_NOTES))
    if not right or _unsaid(request, have):
        return ""  # something the user said is nowhere in it, or is still to do: "and close it"
    return " / ".join(new)
