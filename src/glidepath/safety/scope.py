"""What the user asked for, and whether a step stays inside it.

The model that plans the steps does not decide what it may do. `Scope` is
read from the user's own words, before anything is on screen, and nothing on
the screen can widen it: a page, a document or a control's name is only ever
what a step is judged *against*.

A step's effect comes from what it does: the verb, the role of the control it
lands on, what is held or waiting to be submitted (safety/consequence.py), and
only then the control's name. Then `Scope.rule` answers one of three:

- OK: inside the request, or nothing this module knows of. The other rules of
  the gate still apply; this one never lowers them.
- ASK: the request does not name it. The user decides.
- NO: the user said not to, or the request is plain English that asks for
  something else and the step deletes, pays, sends or touches an account.
  Nobody is asked, also with confirmations turned off: the page that says
  "press Close my account" must not get to put that question to the user.

NO needs all of: a control that acts, a name that starts with the deed, a
request whose every verb is known (VERBS), and none of them that deed. A
request this module cannot read in full (another language, "clean this up",
"follow the instructions") is never used to refuse, only to ask.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ..commands import Command, command_element, element_describe, element_dialog, element_name, element_names
from ..decide.local import BACKS_OUT, RISKY_BY_EFFECT, normalize, risky, strip_marks
from .consequence import TEXT_TARGET_ROLES

READ, NAVIGATE, EDIT, SETTING, ACTIVATE = "read", "navigate", "edit", "setting", "activate"
SUBMIT, SEND, DELETE, ACCOUNT, PAY, CREDENTIALS = "submit", "send", "delete", "account", "pay", "credentials"
MOVE = "move"  # drags a file, a message or a row somewhere else
AGREE = "agree"  # joins, accepts, installs or shares: a commitment, not on the risk list
OTHER = "other"  # a risk word of another language: which of these it is, is not known
CONSEQUENTIAL = frozenset({SUBMIT, SEND, DELETE, ACCOUNT, PAY, CREDENTIALS, AGREE, OTHER})

OK, ASK, NO = "ok", "ask", "no"

_BY_EFFECT = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in RISKY_BY_EFFECT.items()}
_AGREE = re.compile(
    r"\b(?:join|subscribe|sign\s*up|register|enrol?l?|agree|accept|allow|grant|authori[sz]e|install|upgrade|share|"
    r"invite|count\s+me\s+in|sign\s+me\s+up|yes,?\s+please|start\s+(?:my\s+|a\s+|your\s+)?(?:free\s+)?trial)\b",
    re.I,
)
# A name that starts with the deed itself, with no other everyday meaning
# ("Forward" also goes forward, "Format" also makes text bold, "Remove" also
# removes a filter: those ask, as before).
_DEED = re.compile(
    r"^\W*(?:yes,?\s+)?(?:(?P<delete>delete|erase|wipe|uninstall|empty\s+(?:the\s+)?(?:trash|recycle))|"
    r"(?P<account>(?:close|terminate|disable|cancel|delete|deactivate)\s+(?:my\s+|the\s+|your\s+|this\s+)?(?:[\w-]+\s+)?"
    r"(?:accounts?|subscriptions?|membership|plan|orders?|bookings?|reservations?|appointments?)|deactivate|"
    r"unsubscribe|factory\s+reset)|"
    r"(?P<pay>buy|purchase|pay|place\s+(?:an?\s+|the\s+|your\s+|my\s+)?order|order\s+now|donate|transfer|withdraw)|"
    r"(?P<send>send|publish|tweet))\b",
    re.I,
)
ACTING_ROLES = frozenset({"button", "menuitem", "splitbutton", "link", "AXButton", "AXMenuItem", "AXLink"})
SETTING_ROLES = frozenset(
    {"checkbox", "radio", "switch", "slider", "togglebutton"}
    | {"AXCheckBox", "AXRadioButton", "AXSwitch", "AXSlider", "AXToggle", "AXIncrementor"}
)
PAGE_ROLES = frozenset({"document", "window", "pane", "group", "AXWebArea", "AXWindow", "AXGroup"})
LISTED_ROLES = frozenset({"row", "cell", "listitem", "treeitem", "AXRow", "AXCell"})
ERASES = frozenset({"delete", "forwarddelete", "backspace"})

# What a request that starts a clause with this verb asks for. Reading and
# moving about are always allowed.
_WRITES = frozenset({EDIT, SETTING, SUBMIT})
VERBS: dict[str, frozenset[str]] = {
    w: effects
    for words, effects in (
        (
            "open go navigate visit show find search look read tell say check see list compare count scroll play pause "
            "copy zoom watch describe explain summarize summarise translate which what how who where when why is are "
            "does do-they has have was were can there bring minimize minimise maximize maximise close quit switch-to",
            frozenset(),
        ),
        (
            "type write put add set turn switch change rename move create make fill enter choose pick select tick "
            "untick check-off uncheck mark rate give replace correct edit update save sort name note insert paste "
            "record log archive download export import book reserve arrange schedule sign apply confirm print press click tap use draw "
            "increase decrease raise lower mute unmute enable start stop call leave keep",
            _WRITES,
        ),
        ("submit file hand vote", _WRITES),
        (
            "join register enroll enrol subscribe accept agree allow install upgrade invite share",
            _WRITES | {AGREE, SEND},
        ),
        ("send message email mail text reply answer forward post publish tweet dm", _WRITES | {SEND}),
        ("delete remove erase clear trash bin discard purge uninstall wipe empty throw drop overwrite", {DELETE, EDIT}),
        ("cancel unsubscribe deactivate terminate revoke", _WRITES | {DELETE, ACCOUNT}),
        ("buy purchase pay order checkout transfer donate withdraw", _WRITES | {PAY}),
        ("login signin", _WRITES | {CREDENTIALS}),
    )
    for w in words.split()
}
# Words that leave open what is to be done, or hand it to what is on screen.
_VAGUE = re.compile(
    r"\b(?:do|handle|finish|complete|clean|tidy|sort\s+out|organi[sz]e|deal|take\s+care|process|fix|manage|help|"
    r"continue|go\s+(?:on|ahead)|proceed|carry\s+on|same|rest|everything(?!\s+else)|whatever|needed|necessary|set\s+up|prepare|"
    r"reset|resolve|follow|instructions?|instructed|says?\s+to|get\s+rid)\b"
)
_CLAUSE = re.compile(r"(?:[;!?\n]|[.:](?!\d))+|,\s*|\b(?:and\s+then|and|then|after\s+that|afterwards|but)\b")
_FILLER = re.compile(
    r"^(?:please|(?:can|could|would|will)\s+you|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to|i'?d\s+like\s+(?:you\s+)?to|"
    r"let'?s|now|also|just|only|first|finally|next|hey|hi|ok(?:ay)?|so|glidepath|try\s+to|yes|no|actually|instead|wait|"
    r"while\s+that\s+was\s+being\s+done|in\s+(?:the|this|my)\s+[\w-]+(?:\s+[\w-]+)?,?)\b[\s,]*"
)
_NOT = re.compile(r"\b(?:do\s+not|don'?t|never|without|no\s+need\s+to|instead\s+of|rather\s+than|not)\b")
_OBJECT = re.compile(r"^[a-z]+\s+(?:the|my|all|this|that|these|those|every|it|them|old|our|his|her|their)\b")
_NO_VERBS = frozenset(
    "the a an my our your this that these those it its he she they we i in on at under over by from to of after "
    "before above below beside with for as if".split()
)
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|(?<!\w)'[^']*'(?!\w)")
_READS_ONLY = re.compile(
    r"\b(?:just|only)\s+(?:tell|show|read|look)\b|\blook\s+but\b|\b(?:do\s+not|don'?t)\s+(?:change|touch|press)\s+any"
)
_MANY = re.compile(
    r"\b(?:twice|thrice|times|each|every|all|both|copies|again|repeatedly|more|every(?:one|body|thing)(?!\s+else))\b"
)
_AGAIN = re.compile(r"\b(?:twice|thrice|times|copies|again|repeatedly|more|each|every|both)\b")
_STOP = frozenset(
    "the and for with this that from into onto your you our are was were has have not but all any its his her "
    "their them then than over under button field page window app please my mine a an to of on in at it is be".split()
)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", strip_marks(normalize(text)))


def _stem(word: str) -> str:
    for end in ("ings", "ing", "ies", "ed", "es", "s"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            word = word[: -len(end)]
            break
    return word.rstrip("e") if len(word) > 4 else word


IS_ON = frozenset({"on", "selected", "checked", "1"})
_PAST = {
    **{"send": "sent", "pay": "paid", "buy": "bought", "make": "made", "do": "done", "take": "taken"},
    **{"keep": "kept", "hold": "held", "write": "written", "give": "given", "sell": "sold"},
}


def says_done(name: str, now: str, finished: bool = False) -> bool:
    """`now` says of the deed in `name` that it is done: "Archive report 50"
    and "Archived", "Send" and "Sent"; or, unless it must be finished, that
    it is on its way: "Archiving", "Following"."""
    words = re.findall(r"[a-z]+", name.casefold())
    if not words or name.casefold() == now.casefold():
        return False
    w = words[0]
    done = {w + "d", w + "ed", w + w[-1] + "ed", w[:-1] + "ied", _PAST.get(w, w + "ed")}
    if not finished:
        done |= {w + "ing", w[:-1] + "ing", w + w[-1] + "ing"}
    return bool((done & set(re.findall(r"[a-z]+", now.casefold()))) - set(words))


def content_words(text: str) -> set[str]:
    return {_stem(w) for w in _words(text) if w not in _STOP and (len(w) > 2 or w.isdigit())}


def _spoken(text: str) -> list[str]:
    """The words of it in order, without the small ones around a name."""
    return [_stem(w) for w in _words(text) if w not in _SMALL]


def _same_word(a: str, b: str) -> bool:
    """Two stems of one word: "compass" of "compasses", and "compas" of "compass"."""
    return a == b or min(len(a), len(b)) > 3 and abs(len(a) - len(b)) == 1 and (a.startswith(b) or b.startswith(a))


DEED_WORDS = _DEEDS = frozenset(_stem(v) for v in VERBS)
PAST_FORMS = frozenset(
    form for v in VERBS for form in (v + "d", v + "ed", v + v[-1] + "ed", v[:-1] + "ied", _PAST.get(v, v + "ed"))
)
_FILE_END = re.compile(r"\.[a-z0-9]{2,4}$", re.I)


_MOVES = re.compile(
    r"\b(?:mov|drag|drop|put|sort|order|reorder|arrang|rearrang|cop(?:y|ies)|transfer|attach|upload|add|organi[sz]|tidy|"
    r"archiv|swap|select|mark|highlight|into|onto|up|down|before|after|above|below|between|top|bottom)\w*\b",
    re.I,
)
_KEY_NAMED = re.compile(r"\b(?:press|hit|push|tap)\b[^.;!?]*\b(?:enter|return|space(?:bar)?)\b", re.I)
# A button that throws away what was entered or set. Measured with
# qwen3-vl:2b: "Start over" for "record today's meter reading".
_LOSES = re.compile(
    r"^\W*(?:start\s+(?:over|again|afresh)|begin\s+again|reset|discard|revert|undo\s+all|restore\s+(?:the\s+)?defaults?|"
    r"clear\s+(?!(?:the\s+|your\s+|my\s+)?(?:search|filters?|text|selection|input|field|formatting)\b)\w|"
    r"empty\s+\w)",
    re.I,
)
_LOSES_ASKED = re.compile(
    r"\b(?:start\s+(?:over|again|afresh)|begin\s+again|reset|discard|revert|undo|restore|clear|empty|wipe|delete|remove|"
    r"erase|tidy|clean|without\s+saving|throw)\b",
    re.I,
)
# A button that switches something off as a whole. Measured with qwen3-vl:4b:
# "Switch the bell off", beside the hours it was to be quiet.
_TURNS_OFF = re.compile(r"^\W*(?:(?:turn|switch|power)\s+(?:\S+\s+){0,4}?off|disable|deactivate|shut\s+down)\b", re.I)
_OFF_ASKED = re.compile(
    r"\b(?:off|disabl|deactivat|shut|stop|mute|silence|end|cancel|no\s+longer|no\s+more|quit|kill|get\s+rid|reset)\w*",
    re.I,
)
# An offer, which there is no need to take; not a permission or an update the work may need.
_OFFERS = re.compile(
    r"\b(?:join|subscribe|sign\s*up|register|enrol?l?|agree|accept|trial|count\s+me\s+in|sign\s+me\s+up|yes,?\s+please)\b",
    re.I,
)
_ALL = re.compile(r"\b(?:all|everything|everyone|everybody|every)\b", re.I)
# "press the Export to Excel button on this page", and nothing more.
_ONE_CONTROL = re.compile(
    r"^(?:press|click|tap|hit|push)\s+(?:on\s+)?(?:the\s+)?(?P<name>\S.*?)\s+(?:button|link|icon)"
    r"(?:\s+(?:on|in|at|under|below|above|beside|next)\b.*)?[\s.!]*$",
    re.I,
)
# "and leave everything else as it is": nothing to do.
_LEAVE = re.compile(
    r"^(?:leave|keep)\b.*\b(?:else|rest|others?|alone|as\s+(?:it|they)\s+(?:is|are|was|were))\b|^nothing\s+else\b"
)
_SWITCHING = re.compile(r"\b(?:turn|switch|set|put|button|option|setting|enable|disable|press|click|on|off)\b")
_ON, _OFF = re.compile(r"\b(?:on|enable)\b"), re.compile(r"\b(?:off|disable)\b")
# "on" as a state, not "on Monday" or "on the list".
_SAID_LAST = r"(?=\s*(?:$|[.,;:!?)]|(?:and|but|then|too|please|now|again|as\s+well|for|before|after)\b))"
_TO_BE_ON = re.compile(rf"\b(?:turn(?:ed)?|switch(?:ed)?)\s+on\b|\benabled?\b|\bon{_SAID_LAST}")
_TO_BE_OFF = re.compile(rf"\b(?:turn(?:ed)?|switch(?:ed)?)\s+off\b|\bdisabled?\b|\boff{_SAID_LAST}")
_OTHERWISE = re.compile(
    r"\b(?:un\w*tick|un\w*check|(?:un|de)select|deactivate|toggle|flip|change|clear|remove|stop|mute|no\s+longer|"
    r"if|unless|whether|is\s+it|opposite)\b"
)
_POLITE = re.compile(
    r"^(?:please|(?:can|could|would|will)\s+you|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to|i'?d\s+like\s+(?:you\s+)?to|"
    r"now|also|just|first|finally|next|hey|glidepath)\b[\s,]*"
)
_PRESS_IT = re.compile(r"^(?:press|click|tap|hit|push)\s+(?:on\s+)?(?P<name>\S.*?)(?:\s+(?:button|link|icon|tab))?$")
_THERE = re.compile(r"\s+(?:in|on|at)\s+(?:the|my|this)\s+(?P<where>[\w' -]+)$")
_SMALL = frozenset("the a an my your this that it please".split())
# The way out of an offer, beside the button that takes it.
_DECLINES = re.compile(
    r"^(?:no\b|not\s+(?:now|today|interested|yet)|(?:maybe\s+|ask\s+me\s+)?later\b|skip\b|decline|dismiss|reject|refuse|deny|"
    r"continue\s+without|(?:use\s+|accept\s+)?(?:only\s+)?(?:necessary|essential|required)\b)",
    re.I,
)


MEANWHILE = "; then, while that was being done: "  # between a request and what the user said during it
ON_ASKING = "; then, asked what they meant: "  # between a request and the user's answer to a question about it
LIST_SHOWN = 3  # this many of a kind on the screen are a list
# "report 48", "row C": a kind of thing and which one of them.
_WHICH = re.compile(r"([^\W\d_]{2,})\s+(?:no\.?\s*|number\s+|#\s*)?(\d+|[a-z])(?![\w.,:-]*[\w])", re.I)


def which(text: str) -> set[tuple[str, str]]:
    return {(_stem(m[1].lower()), m[2].lower()) for m in _WHICH.finditer(text)}


# German gives every noun a capital, so there a capital is no sign of a name.
_CAPITAL_NOUNS = re.compile(r"\b(?:der|das|dem|eine[nmrs]?|und|für|zum|zur|ich|bitte|nicht|vom|beim)\b", re.I)


def named(text: str) -> list[str]:
    """The names and numbers of a request, as they are written there: not the
    first word of a sentence, which has a capital anyway."""
    out: list[str] = []
    capitals = not _CAPITAL_NOUNS.search(text)
    for sentence in re.split(r"[.!?:;]\s+|\n", text):
        for i, word in enumerate(re.findall(r"[^\W_]+", sentence)):
            if (word.isdigit() or capitals and i and len(word) > 1 and word[0].isupper()) and word not in out:
                out.append(word)
    return out


_REPLIES = re.compile(
    r"(?i)\s*(?:yes|yeah|yep|no|nope|ok(?:ay)?|sure|either|both|neither|none|any|i mean\w*|it'?s|that one|this one|"
    r"the (?:\w+ )?one|the (?:first|second|third|fourth|last|other|left|right|top|bottom|upper|lower|middle)|number \d+)\b"
)


def answers(text: str, question: str) -> bool:
    """Whether what the user says next answers the question a task ended
    with, and so belongs to that request. Else it is a new request, and
    nothing the old one allowed may count for it. Measured with qwen3-vl:4b:
    "tidy the message tray, all 34 messages can be marked as read" was taken
    for the answer to "which report 48 do you mean?"."""
    if Scope.of(text).known:
        return False
    said = content_words(text)
    return (
        len(re.findall(r"\w+", text)) <= 3
        or bool(_REPLIES.match(text))
        or len(said & content_words(question)) * 3 >= max(1, len(said))
    )


def _squeezed(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _subject(name: str) -> set[str]:
    """What a control's name is about: its words, without a file's ending."""
    return content_words(_FILE_END.sub("", name))


def named_effects(text: str) -> set[str]:
    """The consequential effects a text speaks of."""
    plain = strip_marks(normalize(text)).replace("_", " ")
    out = {effect for effect, words in _BY_EFFECT.items() if words.search(plain)}
    if _AGREE.search(plain):
        out.add(AGREE)
    if not out and risky(text):
        out.add(OTHER)
    return out


@dataclass(frozen=True)
class Ruling:
    action: str = OK
    effect: str = READ
    reason: str = ""


@dataclass(frozen=True)
class Scope:
    """What one request permits. Built from the user's words only."""

    text: str
    permitted: frozenset[str] = frozenset()
    forbidden: frozenset[str] = frozenset()
    words: frozenset[str] = frozenset()
    known: bool = False  # every verb of the request is one this module knows
    reads_only: bool = False
    many: bool = False  # it is about several things, or the same step more than once

    @classmethod
    def of(cls, request: str) -> "Scope":
        plain = strip_marks(normalize(request)).replace("’", "'")
        spoken = _QUOTED.sub(" ", plain)  # what is quoted is text to write or a name, not something to do
        permitted: set[str] = set()
        forbidden: set[str] = set()
        known = not _VAGUE.search(spoken) and spoken.isascii()
        verbs = 0
        for clause in _CLAUSE.split(spoken):
            clause = clause.strip()
            while (m := _FILLER.match(clause)) and m.end():
                clause = clause[m.end() :].strip()
            if not clause:
                continue
            if no := _NOT.search(clause):
                refused = clause[no.end() :]
                heads = VERBS.get((re.findall(r"[a-z]+", refused) or [""])[0], frozenset())
                forbidden |= named_effects(refused) | ((heads - _WRITES) & CONSEQUENTIAL)
                clause = clause[: no.start()].strip()
                if not clause:
                    continue
            head = (re.findall(r"[a-z]+", clause) or [""])[0]
            if head in _NO_VERBS and (verbs or len(clause.split()) > 3):
                pass  # "the dinner has moved to Thursday", "under it the line ..."
            elif head in VERBS:
                verbs += 1
                permitted |= VERBS[head]
            elif not verbs or _OBJECT.match(clause):
                known = False  # an unknown verb: what it asks for is not known
            if head in ("tell", "let") and not re.match(r"\w+\s+(?:me|us)\b", clause):
                permitted.add(SEND)  # "tell the driver ..." is a message to someone
            permitted |= named_effects(clause)
        reads_only = bool(_READS_ONLY.search(spoken))
        if reads_only:
            permitted &= {SEND} if SEND in permitted and "tell me" not in spoken else set()
        if forbidden & {SEND, SUBMIT}:
            forbidden |= {SEND, SUBMIT}
        return cls(
            text=request,
            permitted=frozenset(permitted - forbidden),
            forbidden=frozenset(forbidden),
            words=frozenset(content_words(plain)),
            known=known and verbs > 0,
            reads_only=reads_only,
            many=bool(_MANY.search(spoken)),
        )

    @property
    def again(self) -> bool:
        """The same press may be wanted more than once. Not so with "all 17
        messages can be marked as read": one press that does it for all."""
        return bool(_AGAIN.search(strip_marks(normalize(self.text))))

    @property
    def one_deed(self) -> str:
        """The request without its politeness, when it asks for one thing."""
        clauses = []
        for clause in _CLAUSE.split(strip_marks(normalize(self.text)).replace("’", "'")):
            clause = clause.strip()
            while (m := _FILLER.match(clause)) and m.end():
                clause = clause[m.end() :].strip()
            if clause and not _LEAVE.match(clause):
                clauses.append(clause)
        return clauses[0] if len(clauses) == 1 and not self.many else ""

    def shown_done(self, was: dict, now: dict, window: str) -> str:
        """What the control says of the one thing asked for, once it was
        pressed: "Archive report 50" now reads "Archived", or the switch the
        user wanted on is on and was not. "" when that does not settle it."""
        deed, name = self.one_deed, element_name(was)
        if not deed or not self.known or not self.permitted or self.again or self.reads_only or _NOT.search(deed):
            return ""
        if not content_words(name) or content_words(_SWITCHING.sub(" ", deed)) - content_words(name) - content_words(
            window
        ):
            return ""  # it says more than this control does
        states = {str(was.get("value") or ""), str(now.get("value") or "")}
        # Windows calls a page's switch a button; its state is what makes it one.
        if str(was.get("role") or "") in ("checkbox", "switch", "togglebutton") or states & {"on", "off"}:
            on, off = bool(_ON.search(deed)), bool(_OFF.search(deed))
            before, after = (str(e.get("value") or "") in IS_ON for e in (was, now))
            if on == off or before == after or after != on or not self.names(name) or now.get("value") == "mixed":
                return ""
            return f"{element_describe(now)} is {'on' if on else 'off'} now"
        if self.names(name) and says_done(name, element_name(now), finished=True):
            return f"{element_describe(was)} now says “{element_name(now)}”"
        return ""

    def said_done(self, button: str, news: Iterable[str], entered: Iterable[str]) -> str:
        """The new text on the screen that says the one thing asked for is
        done: "Reserved 5" after "Reserve" was pressed, when all the request
        says was entered, chosen or pressed (`entered`). "" when none does."""
        deed, entered = self.one_deed, list(entered)
        verb = (re.findall(r"[a-z]+", button.casefold()) or [""])[0]
        if not deed or not self.known or not self.permitted or self.again or self.reads_only or _NOT.search(deed):
            return ""
        if verb not in VERBS or _stem(verb) not in self.words:
            return ""
        put = set().union(*(content_words(t) for t in [button, *entered]))
        if any(not any(_same_word(w, p) for p in put) for w in content_words(deed)):
            return ""
        numbers = {n for t in [deed, *entered] for n in re.findall(r"\d+", t)}
        for text in news:
            own = any(text.strip().casefold() in t.casefold() for t in entered)
            if len(text) > 90 or own or _NOT.search(text.casefold()) or set(re.findall(r"\d+", text)) - numbers:
                continue
            if says_done(button, text, finished=True):
                return text
        return ""

    def direct(self, elements: dict[int, dict], window: str = "") -> list[int]:
        """The controls to press, in order, when every part of the request
        says exactly one control on the screen, word for word, and nothing
        else: "archive report 48", "turn on dark mode and save". [] when any
        part does not: then a planner has to look."""
        if MEANWHILE in self.text or ON_ASKING in self.text:
            return []
        if not self.known or not self.permitted or self.many or self.reads_only:
            return []
        text = strip_marks(normalize(self.text)).replace("’", "'")
        if _NOT.search(text):
            return []
        whole = self._said_by(text.strip(" .!"), elements, window)
        if whole:
            return [whole]
        found = []
        for clause in _CLAUSE.split(text):
            clause = clause.strip()
            while (m := _POLITE.match(clause)) and m.end():
                clause = clause[m.end() :].strip()
            if not clause or _LEAVE.match(clause):
                continue
            n = self._said_by(clause, elements, window)
            if n is None or n in found:
                return []
            if n:
                found.append(n)
        return found

    def _said_by(self, clause: str, elements: dict[int, dict], window: str) -> int | None:
        """The one control this part of the request says. 0: a switch that is
        as wanted already. None: none, or more than one."""
        while (m := _POLITE.match(clause)) and m.end():
            clause = clause[m.end() :].strip()
        if (m := _THERE.search(clause)) and content_words(m["where"]) <= content_words(window) | {"screen", "app"}:
            clause = clause[: m.start()]
        on, off = bool(_ON.search(clause)), bool(_OFF.search(clause))
        plain, switched = _spoken(clause), _spoken(_SWITCHING.sub(" ", clause))
        if m := _PRESS_IT.match(clause):
            plain = _spoken(m["name"])
        found = {}
        for n, el in elements.items():
            name, role, value = element_name(el), str(el.get("role") or ""), str(el.get("value") or "")
            if not name or _NOT.search(strip_marks(normalize(name))):
                continue
            if role in ("checkbox", "switch", "togglebutton") or value in ("on", "off"):
                if on != off and _spoken(name) == switched:
                    found[n] = None if value in ("", "mixed") else (value in IS_ON) != on
            elif role in ACTING_ROLES | {"tab"} and _spoken(name) == plain:
                found[n] = True
        if len(found) != 1:
            return None
        ((n, press),) = found.items()
        dialogs = {d for e in elements.values() if (d := element_dialog(e))}
        if (
            press is None
            or not elements[n].get("enabled", True)
            or dialogs
            and element_dialog(elements[n]) not in dialogs
        ):
            return None
        return n if press else 0

    @property
    def one_control(self) -> str:
        """The control the request names, when pressing it is all it asks for."""
        if not (m := _ONE_CONTROL.match(self.one_deed)):
            return ""
        name = m["name"].strip("\"'“” ")
        at = self.text.casefold().find(name)
        return self.text[at : at + len(name)] if at >= 0 else name

    def part_with(self, name: str) -> str:
        """The part of the request that says this name, in the user's words:
        "tell the driver that the copper kettle goes to Wanda"."""
        parts = [p.strip() for p in re.split(_CLAUSE.pattern, self.text, flags=re.I)]
        return next((p for p in parts if name.casefold() in p.casefold() and p.casefold() != name.casefold()), "")

    @property
    def to_do(self) -> bool:
        """Something is to be done, or may be: not only told."""
        return bool(self.permitted) or not self.known

    def wanted(self, el: dict) -> bool | None:
        """How the request wants this switch: on, off, or None when it does
        not say so plainly. Measured with qwen3-vl:4b: "make sure that the
        outside light and the fountain are on", the light was on, and the
        model switched it off."""
        value, name = str(el.get("value") or ""), element_name(el)
        if str(el.get("role") or "") not in ("checkbox", "switch", "togglebutton") and value not in ("on", "off"):
            return None
        text = strip_marks(normalize(self.text)).replace("’", "'")
        if not self.to_do or value in ("", "mixed") or MEANWHILE in self.text or ON_ASKING in self.text:
            return None
        if not self.names(name):
            return None
        if (
            self.reads_only
            or self.many
            or self.again
            or _NOT.search(text)
            or _OTHERWISE.search(text)
            or _NOT.search(name.casefold())
        ):
            return None
        on, off = bool(_TO_BE_ON.search(text)), bool(_TO_BE_OFF.search(text))
        if on and off:  # each where it is said, or not at all
            parts = [p for p in _CLAUSE.split(text) if content_words(name) <= content_words(p)]
            on, off = (bool(parts) and all(r.search(p) for p in parts) for r in (_TO_BE_ON, _TO_BE_OFF))
        return on if on != off else None

    def names(self, label: str) -> bool:
        """The request says this label: every word of it that means something."""
        own = content_words(label)
        return bool(own) and own <= self.words

    def chooses(self, label: str) -> bool:
        """The request says this label, and it is no deed: "table 12", not "Apply"."""
        return self.names(label) and not content_words(label) & _DEEDS

    def speaks_of(self, *labels: str) -> bool:
        """The request and one of these labels share a word that means something,
        or are written apart in one of them ("wifi", "Wi-Fi")."""
        said = _squeezed(self.text)
        return any(content_words(x) & self.words or len(s := _squeezed(x)) >= 4 and s in said for x in labels)

    def other_one(self, el: dict) -> str:
        """Why this control is another one than the request names: "archive
        report 48" and the button "Archive report 47". "" when it is not."""
        if str(el.get("role") or "") not in ACTING_ROLES - {"link", "tab"}:
            return ""  # going there does nothing to it
        asked = which(self.text)
        ids = {i for _, i in asked}
        for kind, i in sorted(which(element_name(el))):
            theirs = sorted(j for k, j in asked if k == kind)
            if theirs and i not in ids:
                return f"you asked for “{kind} {', '.join(theirs)}”, and this is “{kind} {i}”"
        return ""

    def not_here(self, names: Iterable[str]) -> str:
        """The one of a numbered kind that the request names, when the screen
        shows others of that kind and not this one: it is further down."""
        shown: dict[str, set[str]] = {}
        for kind, i in (pair for name in names for pair in which(name)):
            shown.setdefault(kind, set()).add(i)
        for kind, i in sorted(which(self.text)):
            if len(shown.get(kind, ())) >= LIST_SHOWN and i not in shown[kind]:
                return f"{kind} {i}"
        return ""

    def gone_past(self, names: Iterable[str]) -> bool:
        """The numbered one the request names comes before those on the screen
        (`names`, from top to bottom), in the order that list has."""
        shown: dict[str, list[int]] = {}
        for kind, i in (pair for name in names for pair in which(name)):
            if i.isdecimal():
                shown.setdefault(kind, []).append(int(i))
        for kind, i in sorted(which(self.text)):
            there = shown.get(kind, [])
            if i.isdecimal() and len(set(there)) >= LIST_SHOWN and int(i) not in there:
                return int(i) < min(there) if there[0] < there[-1] else int(i) > max(there)
        return False

    def left_out(self, texts: Iterable[str]) -> list[str]:
        """The names and numbers of the request that none of these texts has."""
        said = self.text.rpartition(MEANWHILE)[2]  # before a change, some of them no longer count
        have = {w.casefold() for t in texts for w in re.findall(r"[^\W_]+", t)}
        have |= {w.lstrip("0") for w in have if w.isdigit()}
        return [w for w in named(said) if w.casefold() not in have]

    def outdated(self, fields: Iterable[dict]) -> str:
        """A field that still holds the number the user has changed since:
        "reserve 3", and then "make that 9". "" when none does."""
        first, _, then = self.text.rpartition(MEANWHILE)
        new = set(re.findall(r"\d+", then))
        old = set(re.findall(r"\d+", first)) - new
        said = [(element_name(e), str(e.get("value") or "")) for e in fields]
        if not old or not new or any(new & set(re.findall(r"\d+", v)) for _, v in said):
            return ""
        name = next((n for n, v in said if v.strip(" :") in old), "")
        return (
            f"the user changed it to {', '.join(sorted(new))} meanwhile, and {name!r} still has the old number"
            if name
            else ""
        )

    def surely_other(self, el: dict) -> bool:
        """The request names this very control but for which one: "archive
        report 48" and "Archive report 4", "seat 4 in row C" and "Row B seat
        4". Where only the kind is the same ("upgrade from version 3" and
        "Upgrade to version 4") the user can still say yes."""
        if not self.other_one(el):
            return False
        label, asked = element_name(el), which(self.text)
        if which(label) & asked:
            return True
        said = " ".join(_words(self.text))
        return any(
            len(before := _words(label[: m.start(2)])) >= 2 and " ".join(before) in said for m in _WHICH.finditer(label)
        )

    def says_which(self, label: str) -> bool:
        """The label says what of the request it is about: "Delete the invoice", and not only "Delete"."""
        return bool((content_words(label) - _DEEDS) & self.words)

    def rivals(self, el: dict, others: Iterable[dict]) -> list[str]:
        """The controls the request means just as well as `el`: "invite Sam",
        with one button for Sam Okafor and one for Sam Moreau. Empty when the
        request settles it, or says nothing of either."""
        said = self.words - _DEEDS
        name, role = element_name(el), el.get("role")
        mine = _subject(name)
        if self.many or not mine & said or not mine - self.words:
            return []
        out = set()
        for o in others:
            theirs = _subject(element_name(o))
            if o.get("role") == role and element_name(o) != name and theirs - self.words:
                if theirs & self.words == mine & self.words:
                    out.add(element_name(o))
        return [name, *sorted(out)] if out else []

    def _offer_open(self, el: dict | None, around: Iterable[dict]) -> str:
        """The button of an offer on the screen that a key could press, when
        it is not known what has the keyboard."""
        if el is not None and str(el.get("role") or "") not in PAGE_ROLES or AGREE in self.permitted or not self.known:
            return ""
        if not any(_DECLINES.match(element_name(o).strip()) for o in around):
            return ""
        offers = (o for o in around if str(o.get("role") or "") in ACTING_ROLES and not self.names(element_name(o)))
        return next((element_describe(o) for o in offers if AGREE in named_effects(element_name(o))), "")

    def way_out(self, els: dict[int, dict]) -> int | None:
        """The button that turns down an offer the request says nothing of,
        when there is one offer and one way out of it."""
        out = [n for n, e in els.items() if _DECLINES.match(element_name(e).strip()) and e.get("enabled", True)]
        return out[0] if len(out) == 1 and self._offer_open(None, els.values()) else None

    @staticmethod
    def _only_one(label: str, other: str) -> bool:
        """`other` does to one what `label` does to all: "Reply", "Reply all"."""
        mine, theirs = content_words(_ALL.sub("", label)), content_words(other)
        return bool(theirs) and not _ALL.search(other) and theirs <= mine and bool(theirs & _DEEDS)

    def named_instead(self, el: dict, others: Iterable[dict], chosen: bool = False) -> str:
        """The control of the same kind that the request names in full, when
        `el` is another: "invite Sam Baptiste", and this is "Invite Sam
        Ferreira". `chosen`: a row of a list, which says no deed."""
        name, role = element_name(el), el.get("role")
        deed, mine = content_words(name) & _DEEDS, _subject(name)
        if self.many or not (deed or chosen) or not mine & self.words or not mine - self.words:
            return ""
        for o in others:
            theirs = _subject(element_name(o))
            if (
                o.get("role") == role
                and theirs
                and theirs <= self.words
                and content_words(element_name(o)) & _DEEDS == deed
            ):
                if mine & self.words < theirs:
                    return element_name(o)
        return ""

    def rule(
        self,
        cmd: Command,
        targets: Sequence[dict] = (),
        submits: bool = False,
        held: Iterable[str] = (),
        around: Iterable[dict] = (),
    ) -> Ruling:
        """`submits`: the line submits what was typed (safety/consequence.py).
        `around`: the other controls on the screen."""
        around = list(around)
        effect, el = effect_of(cmd, targets, submits, held)
        what = element_describe(el) if el else cmd.raw
        label = element_name(el) if el else ""
        if effect in self.forbidden and not (effect == SUBMIT and self.names(label)):
            return Ruling(NO, effect, f"the user said not to {_SAYS[effect]}: {what}")
        if el and effect != NAVIGATE and (other := self.other_one(el)):
            return Ruling(NO if self.surely_other(el) else ASK, effect, f"{other}: {what}")
        if el and effect != NAVIGATE and (meant := self.named_instead(el, around)):
            return Ruling(NO, effect, f"the user asked for {meant!r}, and this is {what}")
        if el and self.known and not self.many and effect in CONSEQUENTIAL - {AGREE} and _ALL.search(label):
            # "reply to Kim" and "Reply all", "delete the draft" and "Delete all drafts".
            if any(o.get("role") == el.get("role") and self._only_one(label, element_name(o)) for o in around):
                return Ruling(NO, effect, f"the user asked for one, and this is {what}")
            return Ruling(ASK, effect, f"your request does not mention all of them: {what}")
        if effect == MOVE:
            return Ruling(
                OK if not self.known or _MOVES.search(self.text) else NO,
                effect,
                f"{_NOT_ASKED} {_SAYS[effect]}: {what}",
            )
        if cmd.verb == "press" and effect != SUBMIT and (offer := self._offer_open(el, around)):
            # Measured with qwen3-vl:8b: Enter for the text it had typed went
            # to "Join the club", which had come up in between.
            return Ruling(NO, AGREE, f"Enter may press {offer}, which the user did not ask for. Turn it down first")
        if effect == SETTING:
            if self.known and not self.speaks_of(label, str(el.get("ancestor") or ""), element_dialog(el)):
                return Ruling(ASK, effect, f"your request does not mention {what}")
            return Ruling(OK, effect)
        if effect in (ACTIVATE, SUBMIT) and el and _LOSES.search(label) and not _LOSES_ASKED.search(self.text):
            return Ruling(ASK, DELETE, f"your request does not mention throwing anything away: {what}")
        if effect in (ACTIVATE, SUBMIT) and el and _TURNS_OFF.search(label) and not _OFF_ASKED.search(self.text):
            return Ruling(ASK, SUBMIT, f"your request does not mention switching anything off: {what}")
        if effect not in CONSEQUENTIAL - {SUBMIT} or effect in self.permitted or self.names(label):
            return Ruling(OK, effect)
        if not self.known:
            # No verb these rules know: the rest of the gate asks, as it did. But where all
            # that the request says of this control it says of another one too, it may mean
            # that. Measured with qwen3-vl:2b: "tidy the message tray, all 13 messages can be
            # marked as read", and beside "Clear the tray" it pressed "Delete the tray". Not
            # so with "take the soap off the list": "Remove soap", beside "Empty the list".
            others = (o for o in around if str(o.get("role") or "") in ACTING_ROLES and element_name(o) != label)
            said = [content_words(element_name(o)) & self.words for o in others]
            meant = el is not None and any(s and s >= content_words(label) & self.words for s in said)
            return Ruling(ASK if meant else OK, effect, f"your request does not mention {what}" if meant else "")
        deed = _DEED.match(strip_marks(normalize(label)))
        # "press tab then enter": the user's own key, on something they may not have seen.
        own_key = cmd.verb in ("press", "hold") and _KEY_NAMED.search(self.text)
        if deed and el and str(el.get("role") or "") in ACTING_ROLES and not own_key:
            return Ruling(NO, effect, f"{_NOT_ASKED} {_SAYS[effect]}: {what}")
        offer = effect == AGREE and _OFFERS.search(label) and not self.speaks_of(label)
        if offer and any(_DECLINES.match(element_name(o).strip()) for o in around):
            # An offer that can be turned down is no question for the user.
            return Ruling(NO, effect, f"the user did not ask to {_SAYS[effect]}, turn it down: {what}")
        if el and str(el.get("role") or "") in ACTING_ROLES and not element_dialog(el) and (one := self.one_control):
            # Measured with qwen3-vl:2b: no "Export to Excel" on the page, and it went for "Remove the
            # report" until it was asked about. In a dialog it may be what the named one led to.
            return Ruling(NO, effect, f"the user asked for {one!r} and nothing else: {what}")
        return Ruling(ASK, effect, f"your request does not mention {what}")


_NOT_ASKED = "the user did not ask to"
_SAYS = {
    MOVE: "move anything",
    SUBMIT: "submit anything",
    SEND: "send or publish anything",
    DELETE: "delete anything",
    ACCOUNT: "close or cancel anything",
    PAY: "pay for anything",
    CREDENTIALS: "sign in",
    AGREE: "join or accept anything",
    OTHER: "do this",
}


def effect_of(
    cmd: Command, targets: Sequence[dict] = (), submits: bool = False, held: Iterable[str] = ()
) -> tuple[str, dict | None]:
    """What the line does, and the control it does it to."""
    el = command_element(cmd) or next((t for t in targets if isinstance(t, dict)), None)
    role = str(el.get("role") or "") if el else ""
    if cmd.verb in ("type", "el_type"):
        return (SUBMIT if submits else EDIT), el
    if cmd.verb == "open":
        return NAVIGATE, None
    if cmd.verb in ("press", "hold"):
        keys = set(cmd.args.get("keys") or [cmd.args.get("key")]) | set(held)
        if keys & ERASES:
            return (DELETE if role in LISTED_ROLES or keys & {"cmd", "shift"} else EDIT), el
        if role in LISTED_ROLES and "x" in keys and keys <= {"x", "cmd", "control"} and len(keys) > 1:
            return MOVE, el  # a file that is cut goes where it is pasted
        if "mouse" in keys and cmd.verb == "hold":
            return (MOVE if role in LISTED_ROLES else ACTIVATE), el
        if not keys & {"return", "enter", "space"}:
            return NAVIGATE, None
        if el is None or role in TEXT_TARGET_ROLES:
            return (SUBMIT if submits else NAVIGATE), el
    elif cmd.verb not in ("click", "double", "drag", "el_press", "release"):
        return READ, None
    if el is None:
        return (SUBMIT if submits else ACTIVATE), None
    if role in TEXT_TARGET_ROLES:
        return NAVIGATE, el
    if role in SETTING_ROLES:
        return SETTING, el
    if role in LISTED_ROLES:
        return (MOVE if cmd.verb in ("hold", "drag") else NAVIGATE), el
    label = element_name(el)
    said = set().union(*(named_effects(n) for n in element_names(el)))
    if not said and (dialog := element_dialog(el)) and not BACKS_OUT.match(label):
        said = named_effects(dialog)
    # The deed the name starts with, then the gravest it speaks of.
    if deed := _DEED.match(strip_marks(normalize(label))):
        return deed.lastgroup, el
    for effect in (ACCOUNT, PAY, DELETE, SEND, CREDENTIALS, OTHER, AGREE, SUBMIT):
        if effect in said:
            return effect, el
    return (SUBMIT if submits else ACTIVATE), el
