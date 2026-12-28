"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    scroll down a [full] page | page down | scroll up 2 pages | half a page
                               -> scroll X Y 0 DY   (a page is 85% of the frame height)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-   (ctrl on Windows and Linux)
    find | open the find bar | go back | go forward | reload | new tab | undo
    (and Spanish: buscar en esta página, atrás, adelante, recargar, nueva pestaña, deshacer)
                               -> press cmd+f | cmd+[ | cmd+] | cmd+r | cmd+t | cmd+z
                                  (ctrl+f, alt+left, alt+right, ctrl+r, ctrl+t, ctrl+z off macOS)
                                  all but undo only in a known browser (is_browser)
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)
    another page | one more page -> the same scroll again within 15 s, else one page down

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .act.keys import parse_combo
from .platforms import resolve_platform
from .commands import MAX_TYPE_CHARS, quote
from .commands import MAX_OPEN_CHARS as MAX_LINK_CHARS
from .open_links import instant_link, link_error

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60
PAGE_FRACTION = 0.85  # a page: this much of the frame height, so a little context stays
MAX_PAGES = 10

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(
    r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I
)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+glidepath[,\s]+|glidepath[,\s]+|can you\s+|could you\s+)+", re.I)
# For trailing words (also app, folder and key below), match only the last
# separator and strip the rest. On a miss, \s+ retries at every space in a run.
_PLEASE_SUFFIX = re.compile(r"\splease[.!]*$", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_NUM = {"a": 1, "one": 1, "1": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_PAGE_SCROLL = re.compile(
    r"^(?:scroll|go|move)\s+(up|down)\s+(?:by\s+)?"
    r"(?:(half)\s+(?:a\s+|of\s+a\s+)?|(a|one|two|three|four|five|\d{1,2})\s+(?:full\s+|whole\s+|entire\s+)?)"
    r"(?:page|screen)s?$",
    re.I,
)
_PAGE_KEY = re.compile(r"^page\s+(up|down)$", re.I)
_ANOTHER_PAGE = re.compile(r"^(?:another|one\s+more|next)\s+(?:full\s+)?(?:page|screen)$|^another(?:\s+one)?$", re.I)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(?:(double|right)[\s-]+)?click(?:\s+(?:here|there|it|that))?$", re.I)
# Common app shortcuts, English and Spanish, by exact phrasing only: anything
# longer ("find Jev on this page", "go back to the inbox") goes to the model.
# Each is one key chord, so nothing is typed and no text field is involved.
_SHORTCUT_PHRASES = {
    "find": (
        r"find|find\s+(?:on|in)\s+(?:this\s+|the\s+)?page|(?:open|show)\s+(?:the\s+)?find(?:\s+bar)?"
        r"|search\s+(?:on\s+)?(?:this|the)\s+page"
        r"|abr[ea]\s+(?:la\s+)?barra\s+de\s+b[uú]squeda|buscar\s+en\s+(?:la|esta)\s+p[aá]gina"
    ),
    "back": r"(?:go\s+)?back|go\s+back\s+a\s+page|(?:ir\s+)?atr[aá]s|vuelve\s+atr[aá]s|volver(?:\s+atr[aá]s)?|regresar",
    "forward": r"go\s+forward|(?:ir\s+)?adelante|avanzar",  # a bare "forward" could mean an email
    "reload": (
        r"(?:reload|refresh)(?:\s+(?:the|this)\s+page)?"
        r"|(?:recarga|recargar|actualiza|actualizar)(?:\s+(?:la|esta)\s+p[aá]gina)?"
    ),
    "new_tab": r"(?:open\s+)?(?:a\s+)?new\s+tab|(?:abr[ea]\s+)?(?:una\s+)?nueva\s+pesta[nñ]a",
    "undo": r"undo(?:\s+(?:that|it|this))?|deshac(?:er|e)(?:\s+eso)?",
    "redo": r"redo(?:\s+(?:that|it|this))?|rehac(?:er|e)(?:\s+eso)?",
    "select_all": r"select\s+(?:all|everything)(?:\s+(?:the\s+)?text)?|selecciona(?:r)?\s+todo",
    "copy": r"copy(?:\s+(?:that|it|this|the\s+selection|the\s+selected\s+text|selection))?|copia(?:r)?(?:\s+eso)?",
    "cut": r"cut(?:\s+(?:that|it|this|the\s+selection|the\s+selected\s+text|selection))?|corta(?:r)?(?:\s+eso)?",
    "paste": r"paste(?:\s+(?:that|it|this|here|it\s+here))?|pega(?:r)?(?:\s+eso)?",
    "minimize": r"minimi[sz]e(?:\s+(?:this|the|that)(?:\s+window)?|\s+it)?",
    "maximize": r"maximi[sz]e(?:\s+(?:this|the|that)(?:\s+window)?|\s+it)?",
    "previous_window": r"(?:(?:go|switch)\s+(?:back\s+)?to\s+)?(?:the\s+)?(?:previous|last)\s+window|switch\s+windows",
    "reset_zoom": r"reset\s+(?:the\s+)?zoom|(?:zoom\s+to\s+)?actual\s+size|zoom\s+(?:to\s+)?100\s*%?",
    "zoom_in": r"make\s+(?:the\s+)?(?:text|font|it|everything)\s+(?:bigger|larger)|(?:bigger|larger)\s+text",
    "zoom_out": r"make\s+(?:the\s+)?(?:text|font|it|everything)\s+smaller|smaller\s+text",
    "volume_up": r"turn\s+(?:the\s+)?volume\s+up|turn\s+up\s+the\s+volume|(?:raise\s+the\s+)?volume\s+up|louder"
    r"|raise\s+the\s+volume|sube\s+el\s+volumen",
    "volume_down": r"turn\s+(?:the\s+)?volume\s+down|turn\s+down\s+the\s+volume|volume\s+down|quieter"
    r"|lower\s+the\s+volume|baja\s+el\s+volumen",
}
_SHORTCUT = re.compile("^(?:" + "|".join(f"(?P<{name}>{rx})" for name, rx in _SHORTCUT_PHRASES.items()) + ")$", re.I)
# These keys mean something else outside a browser: cmd+r is Run in Xcode and
# Reply in Mail, cmd+[ outdents in code editors, cmd+t opens the Fonts panel
# in Mail, cmd+f finds in the source, not on a page. They run locally only
# when the app input goes to is a known browser; anywhere else (or when the
# brain does not know the app) the phrase goes to the model. Undo is global.
BROWSER_ONLY = frozenset({"find", "back", "forward", "reload", "new_tab"})
# Browser app names as the clients report them (macOS localizedName, the
# Windows and Linux target's name), lowercased, without ".exe".
_BROWSER_NAMES = frozenset(
    {
        "chrome",
        "msedge",
        "edge",
        "arc",
        "orion",
        "zen",
        "zen browser",
        "duckduckgo",
        "librewolf",
        "waterfox",
        "floorp",
        "vivaldi",
        "sigmaos",
        "dia",
        "comet",
        "thorium",
        "yandex",
        "whale",
        "naver whale",
        "epiphany",
        "gnome web",
        "konqueror",
    }
)
# Families with channels and editions: "Google Chrome Canary", "Firefox
# Developer Edition", "Safari Technology Preview", "Microsoft Edge Beta".
_BROWSER_FAMILY = re.compile(
    r"^(?:google\s+chrome|chromium|microsoft\s+edge|mozilla\s+firefox|firefox|safari|brave(?:\s+browser)?|opera)"
    r"(?:\s.*)?$"
)


# The system file manager by the names people use for it: opening a folder
# opens it there, so "open file explorer and go to Downloads" is one open.
_FILE_MANAGERS = frozenset({"file explorer", "windows explorer", "explorer", "files", "file manager", "finder"})


def is_file_manager(app: str | None) -> bool:
    return isinstance(app, str) and app.strip().lower() in _FILE_MANAGERS


def is_browser(app: str | None) -> bool:
    """True when `app` (a reported or target app name) is a known web browser."""
    if not isinstance(app, str):
        return False
    name = re.sub(r"\.exe$", "", app.strip().lower()).strip()
    return name in _BROWSER_NAMES or bool(_BROWSER_FAMILY.match(name))


# Window keys by platform; a platform without one leaves the phrase to the model.
_WINDOW_KEYS = {
    "minimize": {"windows": ("win", "down"), "macos": ("cmd", "m")},
    "maximize": {"windows": ("win", "up")},
    "previous_window": {"windows": ("alt", "tab"), "macos": ("cmd", "tab"), "linux": ("alt", "tab")},
}
# System volume keys: one press is a small step (2 of 100 on Windows).
VOLUME_PRESSES = 5


def _shortcut_keys(name: str, platform: str | None) -> tuple[str, ...] | None:
    os_name = resolve_platform(platform)
    mac = os_name == "macos"
    if name in _WINDOW_KEYS:
        return _WINDOW_KEYS[name].get(os_name)
    if name in ("volume_up", "volume_down"):
        return ("volumeup",) if name == "volume_up" else ("volumedown",)
    if name == "back":
        return ("cmd", "[") if mac else ("alt", "left")
    if name == "forward":
        return ("cmd", "]") if mac else ("alt", "right")
    if name == "redo":
        return ("cmd", "shift", "z") if mac else ("control", "y")
    key = {
        "find": "f",
        "reload": "r",
        "new_tab": "t",
        "undo": "z",
        "select_all": "a",
        "copy": "c",
        "cut": "x",
        "paste": "v",
        "reset_zoom": "0",
        "zoom_in": "=",
        "zoom_out": "-",
    }[name]
    return ("cmd" if mac else "control", key)


# "the second tab", "tab 3": the browser's tab by position (ctrl+1..8, ctrl+9 the last).
_ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8}
_TAB_N = re.compile(
    r"^(?:(?:go|switch)\s+(?:back\s+)?to\s+)?(?:the\s+)?(?:(first|second|third|fourth|fifth|sixth|seventh|eighth|last)"
    r"|([1-8])(?:st|nd|rd|th))\s+tab$|^(?:(?:go|switch)\s+to\s+)?tab\s+([1-8])$",
    re.I,
)
# An app or window by name: open brings its window forward (or starts it).
_SWITCH = re.compile(r"^(?:switch\s+(?:back\s+)?to|bring\s+up|launch)\s+(.+)$", re.I)
_WINDOW_OF = re.compile(r"^(?:go|switch)\s+(?:back\s+)?to\s+(?:the\s+)?(.+?)\s+window$", re.I)
# Things people switch to that are not apps: these stay with the model.
_NOT_AN_APP = re.compile(
    r"\b(?:tab|tabs|window|windows|mode|view|theme|page|account|profile|settings?|language|channel|user|"
    r"screen|desktop|next|previous|last|first|second|dark|light|full\s*screen)\b",
    re.I,
)


_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | scroll | press | click | type | repeat
    text: str = ""  # open: the name; type: the text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    pages: float = 0.0  # scroll: signed pages (down > 0); plan() turns it into pixels of the frame
    steps: tuple["Intent", ...] = ()  # sequence: the steps, in order


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and s[0] == "“" and s[-1] == "”":
        return s[1:-1]
    return None


# "open notepad and type hello", "open chrome, then go to youtube.com": two or
# three instant commands in a row. Each part must be one on its own.
_STEPS = re.compile(r"\s*(?:,\s*)?\b(?:and\s+then|then|and)\b\s*|\s*;\s*", re.I)
_GO_TO = re.compile(r"^(?:go\s+to|visit|navigate\s+to)\s+(.+)$", re.I)
# "go to the Downloads folder", "go to my Documents folder": the folder, by
# the name the OS knows it by (the client resolves it).
_GO_TO_FOLDER = re.compile(r"^(?:go\s+to|navigate\s+to|show(?:\s+me)?)\s+(.+?\s+folder)$", re.I)
# A web search in the browser just opened: its address bar and its own
# search engine. The query is typed as written.
_WEB_SEARCH = re.compile(r"^(?:search(?:\s+the\s+web|\s+online)?(?:\s+for)?|look\s+up)\s+(.+)$", re.I)
SEQUENCE_KINDS = {"open", "type", "press"}
MAX_SEQUENCE_CHARS = 200  # a spoken or typed command, not pasted text


def match(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
) -> Intent | None:
    """The instant command, or short sequence of them, that `text` asks for,
    or None (send it to the model). See `match_one` for one command; a
    sequence is two or three of them joined by "and", "then" or ";", each a
    match on its own (open, type, press only), else the whole text goes to
    the model. A web address after opening a browser goes to that browser's
    address bar."""
    one = match_one(text, last_scroll=last_scroll, now=now, platform=platform, app=app)
    if one is not None or not isinstance(text, str) or len(text) > MAX_SEQUENCE_CHARS:
        return one  # long or pasted text is a task for the model
    parts = [p for p in _STEPS.split(text.strip().rstrip(" .!")) if p]
    if not 2 <= len(parts) <= 3:
        return None
    steps: list[Intent] = []
    mac = resolve_platform(platform) == "macos"
    for part in parts:
        in_browser = bool(steps) and steps[-1].kind == "open" and is_browser(steps[-1].text)
        query = _WEB_SEARCH.match(part.strip().rstrip(" .!")) if in_browser else None
        if query:
            q = query[1].strip()
            if not q or len(q) > MAX_TYPE_CHARS or not q.isprintable():
                return None
            steps += _address_bar(q, mac)  # the browser's own search engine
            continue
        step = match_one(part, platform=platform, app=app)
        if step is None or step.kind not in SEQUENCE_KINDS:
            return None
        if step.kind == "open" and in_browser and instant_link(step.text) == step.text:
            steps += _address_bar(step.text.removeprefix("https://"), mac)  # in the browser just opened
            continue
        if step.kind == "open" and steps and steps[-1].kind == "open" and is_file_manager(steps[-1].text):
            if instant_link(step.text) is None:
                steps[-1] = step  # a folder opens in the file manager itself
                continue
        steps.append(step)
    if len(steps) == 1:
        return steps[0]
    return Intent("sequence", steps=tuple(steps))


def _address_bar(text: str, mac: bool) -> list[Intent]:
    """Type into the focused browser's address bar and go."""
    return [
        Intent("press", keys=("cmd" if mac else "control", "l")),
        Intent("type", text=text),
        Intent("press", keys=("enter",)),
    ]


def opens_app(text: str) -> bool:
    """`text` is only "open <app or folder>": not a link, nor more than that."""
    intent = match(text)
    return intent is not None and intent.kind == "open" and ":" not in intent.text


def match_one(
    text: str,
    *,
    last_scroll: tuple[float, int, int] | None = None,
    now: float | None = None,
    platform: str | None = None,
    app: str | None = None,
) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    `platform` (session.create; None: the brain's own OS): zoom uses ctrl off macOS.
    `app` is the app input goes to (the target app, else the frontmost app
    the client reports; None: unknown). Find, back, forward, reload and new
    tab match only when it is a known browser (BROWSER_ONLY).
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    # Do this before stripping sentence punctuation: a final dot or ! may
    # belong to the address. Keep multi-part requests on the planner path.
    request = _POLITE.sub("", text.strip())
    if please := _PLEASE_SUFFIX.search(request):
        request = request[: please.start()].rstrip().removesuffix(",")
    if (go := _GO_TO.match(request)) and (link := instant_link(go[1].strip())):
        return Intent("open", text=link)  # "go to youtube.com"
    if folder := _GO_TO_FOLDER.match(request.rstrip(" .!")):
        return match_one(f"open {folder[1]}", platform=platform, app=app)  # "go to the Downloads folder"
    if match_open := re.fullmatch(r"open\s+(.+)", request, re.I):
        rest = match_open[1]
        quoted = _quoted(rest)
        if quoted is not None or not any(c.isspace() for c in rest):
            if link := instant_link(quoted or rest):
                return Intent("open", text=link)
    s = request.replace("’", "'").rstrip(" .!").strip()
    if not s:
        return None
    low = s.lower()
    # Split the verb on any whitespace run, not just a literal space: pasted
    # or dictated text may carry a tab or nonbreaking space after the verb
    # ("press\tcmd+t"), which must not send the command to the model (#422).
    verb_match = re.match(r"^(\S+)(?:\s+(.*))?$", s, re.S)
    if verb_match is None:
        return None
    verb = verb_match.group(1).lower()
    rest = (verb_match.group(2) or "").strip()

    # Quoted words are text to act on, never a shortcut ("search 'undo'").
    if not any(q in s for q in "\"'“”‘«»"):
        m = _SHORTCUT.match(low.lstrip("¡¿").strip())
        if m and m.lastgroup:
            if m.lastgroup in BROWSER_ONLY and not is_browser(app):
                # Not here, and not as anything else either: "open the find
                # bar" must not become `open "find bar"`.
                return None
            keys = _shortcut_keys(m.lastgroup, platform)
            if keys is None:
                return None
            if m.lastgroup in ("volume_up", "volume_down"):
                return Intent("sequence", steps=(Intent("press", keys=keys),) * VOLUME_PRESSES)
            return Intent("press", keys=keys)
        m = _TAB_N.match(low)
        if m:
            if not is_browser(app):
                return None  # ctrl+2 means something else in other apps
            word, digit, bare = m.groups()
            n = 9 if word == "last" else _ORDINAL.get(word or "") or int(digit or bare)
            return Intent("press", keys=("cmd" if resolve_platform(platform) == "macos" else "control", str(n)))
        named = _WINDOW_OF.match(low) or _SWITCH.match(low)
        if named:
            name = re.sub(r"\s+(?:window|app|application)$", "", named[1].strip(), flags=re.I)
            name = re.sub(r"^the\s+", "", name, flags=re.I)
            if name and not _NOT_AN_APP.search(name):
                found = match_one(f"open {name}", platform=platform, app=app)
                if found is not None and found.kind == "open":
                    return found

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s(app|application)$", "", name, flags=re.I).strip()
        name = re.sub(r"\sfolder$", "", name, flags=re.I).strip()
        if re.match(r"(?:file|folder|document)\s+(?!explorer$|manager$)", name, re.I):
            return None  # "open the file heron": one in the window in front, not an app called "file heron"
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _PAGE_SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        if m.group(2):
            return Intent("scroll", pages=sign * 0.5)
        n = _NUM.get(m.group(3)) or int(m.group(3))
        if not 1 <= n <= MAX_PAGES:
            return None
        return Intent("scroll", pages=float(sign * n))

    m = _PAGE_KEY.match(low)
    if m:
        return Intent("scroll", pages=1.0 if m.group(1) == "down" else -1.0)

    if _ANOTHER_PAGE.match(low):
        if last_scroll is not None and now is not None:
            t, dx, dy = last_scroll
            if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
                return Intent("repeat", dx=dx, dy=dy)
        if low.startswith("another") and "page" not in low and "screen" not in low:
            return None  # a bare "another" means nothing without a scroll just before
        return Intent("scroll", pages=1.0)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        shortcut = "cmd" if resolve_platform(platform) == "macos" else "control"  # ctrl on Windows and Linux
        return Intent("press", keys=(shortcut, "=") if m.group(1) == "in" else (shortcut, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        modifier = m.group(1)
        if modifier == "double":
            return Intent("click", count=2)
        if modifier == "right":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)
    return None


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "sequence":
        return [line for step in intent.steps for line in plan(step, width, height, pointer)]
    if k == "scroll":
        dy = intent.dy
        if intent.pages:
            dy = int(math.copysign(max(NOTCH_PX, round(abs(intent.pages) * height * PAGE_FRACTION)), intent.pages))
        return [f"scroll {x} {y} {intent.dx} {dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        if error := link_error(intent.text):
            raise InstantError(error)
        if len(intent.text) > MAX_LINK_CHARS:
            raise InstantError(f"open address exceeds {MAX_LINK_CHARS} characters")
        return ["open " + quote(intent.text)]
    if k == "click":
        if pointer is None:
            raise InstantError(
                "Point at what to click, then hold the talk keys and say “click”: "
                "the pointer is not over the screen Glidepath sees."
            )
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)
