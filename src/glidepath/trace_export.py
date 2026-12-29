"""A sanitized copy of a run log (runs/*.jsonl) that can be shared.

Run logs keep typed text, prompts, page addresses and model output, so they
stay local (telemetry.py). The copy keeps what timing and failure analysis
need and nothing a person wrote or an app showed. It is an allowlist:

- numbers, booleans and null pass through;
- strings pass only under a few enum-like keys (event type, status, mode,
  verdict, ...) and only when they look like an identifier (no spaces);
- a command line keeps its verb, numbers, `#N` element numbers and key
  names: `type #3 "hello"` becomes `type #3 "<text>"`;
- every other string becomes "<text>".

`glidepath replay` reads the copy like the original: the same events in the
same order with the same times.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .act.keys import normalize_key
from .commands import VERB_ALIASES, VERBS

FORMAT = 1
TEXT = "<text>"
# Strings kept under these keys, and only when IDENTIFIER matches.
ENUM_KEYS = frozenset(
    {
        "type",
        "status",
        "mode",
        "verdict",
        "kind",
        "instant",
        "provider",
        "decider",
        "stt",
        "via",
        "role",
        "scope",
        "state",
        "outcome",
        "error",
        "task_id",
        "cmd_id",
        "failure",
        "cause",
        "effect",
        "verb",
    }
)
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")
# Strings under these keys are command lines (one per line).
COMMAND_KEYS = frozenset({"command", "line", "action", "text"})
KEY_VERBS = frozenset({"press", "hold", "release"})
_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"?|\S+')
_NUMBER = re.compile(r"^-?\d+(?:\.\d+)?$")
_ELEMENT = re.compile(r"^#\d+$")


def command(line: str) -> str:
    """A command line with only its shape: verb, numbers, `#N`, key names."""
    tokens = _TOKEN.findall(line.strip())
    if not tokens:
        return ""
    verb = tokens[0].lower()
    if VERB_ALIASES.get(verb, verb) not in VERBS:
        return TEXT
    out = [verb]
    for tok in tokens[1:]:
        if _NUMBER.match(tok) or _ELEMENT.match(tok):
            out.append(tok)
        elif tok.startswith('"'):
            out.append(f'"{TEXT}"')
        elif verb in KEY_VERBS and all(normalize_key(k) for k in tok.split("+")):
            out.append(tok.lower())
        else:
            out.append(TEXT)
    return " ".join(out)


def _commands(text: str) -> str:
    return "\n".join(command(line) for line in text.splitlines() if line.strip())


def value(key: str | None, v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        if key in ENUM_KEYS and IDENTIFIER.match(v):
            return v
        if key in COMMAND_KEYS:
            return _commands(v)
        return TEXT
    if isinstance(v, dict):
        return {str(k): value(str(k), x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [value(key, x) for x in v]
    return TEXT


def sanitize(events: Iterable[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    yield {"t": 0, "type": "export", "format": FORMAT, "sanitized": True}
    for ev in events:
        yield value(None, ev)


def export(src: str | Path, dst: str | Path) -> int:
    """Write the sanitized copy of `src` to `dst` (owner-only, replaced if
    present). Returns the number of events written."""
    from .telemetry import iter_run

    dst = Path(dst)
    fd = os.open(dst, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    n = 0
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for rec in sanitize(iter_run(src)):
            fh.write(json.dumps(rec, default=str) + "\n")
            n += 1
    return n - 1
