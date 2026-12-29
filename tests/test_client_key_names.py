"""The Rust clients press the key the brain read, whatever name the model used.

The brain sends a line on as the model wrote it, so a client that lacks a name
refuses a line the gate allowed, and one that reads a name another way presses
a key nobody approved: `press delete` was Backspace on Windows.
"""

import re
from pathlib import Path

import pytest

from glidepath.act import keys
from glidepath.act.keys import ALIASES, KEY_CODES

CLIENTS = Path(__file__).parents[1] / "clients"


def pairs(path: str, table: str, value: str) -> dict[str, str]:
    text = (CLIENTS / path).read_text(encoding="utf-8")
    body = text.split(f"const {table}: ", 1)[1].split("= &[", 1)[1].split("];", 1)[0]
    found = dict(re.findall(rf'\("((?:[^"\\]|\\.)+)", {value}\)', body))
    assert len(found) == len(re.findall(r"(?m)^\s*\(", body)), f"{table}: an entry this test cannot read"
    return {k.replace("\\\\", "\\"): v.replace("\\\\", "\\") for k, v in found.items()}


KEY_ALIASES = pairs("core/src/lines.rs", "KEY_ALIASES", r'"((?:[^"\\]|\\.)+)"')
TABLES = {
    "win32": pairs("windows/src/keys.rs", "NAMED", "(0x[0-9A-Fa-f]+)"),
    "linux": pairs("linux/src/keysyms.rs", "NAMED", "(0x[0-9A-Fa-f_]+)"),
}


def pressed(platform: str, name: str) -> str | None:
    """The code the client sends; letters, digits, signs and F1-F12 stand for themselves."""
    name = KEY_ALIASES.get(name, name)
    if code := TABLES[platform].get(name):
        return code
    return name if len(name) == 1 or re.fullmatch(r"f([1-9]|1[0-2])", name) else None


@pytest.mark.parametrize("platform", sorted(TABLES))
@pytest.mark.parametrize("name", sorted((set(KEY_CODES) | set(ALIASES)) - {"fn"}))  # fn: no such key on a PC
def test_a_client_presses_the_key_the_brain_read(platform, name, monkeypatch):
    monkeypatch.setattr(keys.sys, "platform", platform)
    want = keys.normalize_key(name)
    # The brain's name for Backspace is the macOS one, which on Windows means Del when written.
    want = "backspace" if want == "delete" else want
    assert pressed(platform, name) is not None, f"{platform} client: unknown key {name!r}"
    assert pressed(platform, name) == pressed(platform, want)


def test_delete_is_the_del_key_on_windows():
    assert pressed("win32", "delete") == pressed("win32", "del") == "0x2E"
    assert pressed("win32", "backspace") == pressed("win32", "bksp") == "0x08"
