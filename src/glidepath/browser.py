"""Read-only browser facts for outcome checks, from a browser profile
Glidepath starts itself.

The browser Glidepath acts in is still driven like any app, through the
client and the safety gate. This module only reads, over the Chrome DevTools
Protocol on 127.0.0.1, what the page in front shows: its address and title,
whether its media plays, the selected text, and which form fields are filled
(never their values). Outcome checks then judge "the search ran" or "the
video plays" from the browser's own state instead of a window title.

Isolation: the only port this reads is the one Chromium wrote to
`DevToolsActivePort` in Glidepath's own profile folder (`profile_dir`), which
`start` creates. A browser the user started (their own profile, cookies,
sign-ins) has no file there and is never read. `start` runs only when the
user asks for it (`glidepath browser`).

No CDP method here navigates, types, clicks or runs model-written script:
one fixed expression (PAGE_STATE) is evaluated, and the method allowlist is
checked before anything is sent.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import httpx

PROFILE = "browser-profile"
# The only CDP methods this module ever sends.
ALLOWED_METHODS = frozenset({"Runtime.evaluate"})
READ_TIMEOUT_S = 1.0
MAX_TEXT = 200

# Evaluated in the page, returned by value. Reads only: no assignment to page
# state, no event dispatch, no network. Field values are never returned: a
# field reports its name, kind and whether it holds anything.
PAGE_STATE = r"""(() => {
  const cut = (s) => String(s || "").replace(/\s+/g, " ").trim().slice(0, 200);
  const named = (el) => cut(el.getAttribute("aria-label") || el.name || el.id || el.placeholder
    || (el.labels && el.labels[0] && el.labels[0].innerText) || "");
  const media = [...document.querySelectorAll("video, audio")].slice(0, 8).map((m) => ({
    kind: m.tagName.toLowerCase(), paused: m.paused, ended: m.ended, time: Math.round(m.currentTime || 0),
  }));
  const fields = [...document.querySelectorAll("input, textarea, select")].slice(0, 40).map((el) => {
    const type = (el.type || el.tagName).toLowerCase();
    const f = {name: named(el), type};
    if (type === "checkbox" || type === "radio") f.checked = !!el.checked;
    else if (el.tagName === "SELECT") f.selected = cut(el.selectedOptions[0] && el.selectedOptions[0].text);
    else f.filled = type !== "password" && !!el.value;
    return f;
  });
  return {
    url: location.href, title: cut(document.title), visible: document.visibilityState === "visible",
    focused: document.hasFocus(), selection: cut(String(getSelection() || "")), media, fields,
  };
})()"""


def profile_dir(data_dir: str) -> Path:
    return Path(data_dir) / PROFILE


def debug_port(data_dir: str) -> int | None:
    """The port Chromium wrote for Glidepath's own profile, else None."""
    try:
        first = (profile_dir(data_dir) / "DevToolsActivePort").read_text(encoding="utf-8").splitlines()[0]
        port = int(first)
    except (OSError, ValueError, IndexError):
        return None
    return port if 0 < port < 65536 else None


def find_browser() -> str | None:
    """Edge, then Chrome, then Chromium, from PATH or their usual folders."""
    names = ["msedge", "chrome", "chromium", "google-chrome", "microsoft-edge"]
    for name in names:
        if found := shutil.which(name):
            return found
    roots = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    tails = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"]
    for root in filter(None, roots):
        for tail in tails:
            p = Path(root) / tail
            if p.is_file():
                return str(p)
    return None


def start(data_dir: str, exe: str | None = None, *, headless: bool = False, url: str = "about:blank"):
    """Start a browser on Glidepath's own profile with a local debugging port
    (Chromium picks a free one and writes it to DevToolsActivePort). Returns
    the process. Never touches the user's own profile."""
    exe = exe or find_browser()
    if exe is None:
        raise RuntimeError("no Edge, Chrome or Chromium found")
    profile = profile_dir(data_dir)
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "DevToolsActivePort").unlink(missing_ok=True)
    args = [
        exe,
        f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
    ]
    if headless:
        args.append("--headless=new")
    return subprocess.Popen([*args, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@dataclass
class PageState:
    url: str = ""
    title: str = ""
    visible: bool = False
    focused: bool = False
    selection: str = ""
    media: list[dict] = field(default_factory=list)
    fields: list[dict] = field(default_factory=list)

    @property
    def playing(self) -> bool:
        return any(not m.get("paused", True) and not m.get("ended") for m in self.media)

    def facts(self) -> list[str]:
        """Plain-text facts an outcome check can hold against (lower case)."""
        out = [self.url, self.title]
        try:
            # "search_query=tame+impala" also reads as "tame impala".
            q = httpx.URL(self.url).params
            out += [f"{k} {v}" for k, v in q.multi_items() if v][:10]
        except Exception:  # an unparsable address adds nothing
            pass
        if self.media:
            out.append("media playing" if self.playing else "media paused")
        if self.selection:
            out.append(f"selected {self.selection}")
        for f in self.fields:
            name = f.get("name") or f.get("type", "")
            if f.get("checked") is not None:
                out.append(f"{name} {'checked' if f['checked'] else 'unchecked'}")
            elif f.get("selected"):
                out.append(f"{name} {f['selected']}")
            elif f.get("filled") is not None:
                out.append(f"{name} {'filled' if f['filled'] else 'empty'}")
        return [t.strip().lower() for t in out if t and t.strip()]


def _clean(state: dict) -> PageState:
    text = lambda v: str(v or "")[:MAX_TEXT]  # noqa: E731
    return PageState(
        url=str(state.get("url") or "")[:2048],
        title=text(state.get("title")),
        visible=state.get("visible") is True,
        focused=state.get("focused") is True,
        selection=text(state.get("selection")),
        media=[m for m in state.get("media") or [] if isinstance(m, dict)][:8],
        fields=[f for f in state.get("fields") or [] if isinstance(f, dict)][:40],
    )


async def _get_json(port: int, path: str):
    """GET a JSON document from the local DevTools HTTP endpoint. A plain
    socket: an HTTP client builds a TLS context per call, which cost 400 to
    700 ms per read on Windows (measured against Edge, 20 Dec 2026)."""
    async with asyncio.timeout(READ_TIMEOUT_S):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
            await writer.drain()
            head = await reader.readuntil(b"\r\n\r\n")
            if not head.startswith(b"HTTP/1.1 200"):
                return []
            length = next(
                (
                    int(line.split(b":", 1)[1])
                    for line in head.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                ),
                None,
            )
            # Chromium sends a length and may keep the connection open; read just that much.
            body = await reader.readexactly(length) if length is not None else await reader.read(1 << 20)
        finally:
            writer.close()
    return json.loads(body.decode("utf-8"))


class Reader:
    """Reads the page in front of Glidepath's own browser. Every failure
    (no browser, closed tab, slow page) reads as None, never an exception:
    an outcome check without browser facts falls back to the screen."""

    def __init__(self, data_dir: str, *, port: int | None = None, connect=None):
        self.data_dir = data_dir
        self.port = port
        self._connect = connect  # tests: an async context manager factory for the page socket

    def _port(self) -> int | None:
        return self.port or debug_port(self.data_dir)

    async def pages(self) -> list[dict]:
        port = self._port()
        if port is None:
            return []
        try:
            listed = await _get_json(port, "/json/list")
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            return []
        local = f"ws://127.0.0.1:{port}/"
        return [
            p
            for p in listed
            if isinstance(p, dict)
            and p.get("type") == "page"
            and str(p.get("webSocketDebuggerUrl", "")).startswith(local)
        ]

    async def _call(self, ws_url: str, method: str, params: dict) -> dict | None:
        if method not in ALLOWED_METHODS:
            raise PermissionError(f"CDP method {method} is not allowed")
        from websockets.asyncio.client import connect as ws_connect
        from websockets.exceptions import WebSocketException

        connect = self._connect or (lambda url: ws_connect(url, max_size=1 << 20, proxy=None))
        try:
            async with asyncio.timeout(READ_TIMEOUT_S):
                async with connect(ws_url) as ws:
                    await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
                    while True:
                        reply = json.loads(await ws.recv())
                        if reply.get("id") == 1:
                            return reply
        except (OSError, TimeoutError, ValueError, WebSocketException):
            return None  # a closed tab or a slow page reads as nothing

    async def page_state(self, ws_url: str) -> PageState | None:
        reply = await self._call(
            ws_url, "Runtime.evaluate", {"expression": PAGE_STATE, "returnByValue": True, "awaitPromise": False}
        )
        value = ((reply or {}).get("result") or {}).get("result", {}).get("value")
        return _clean(value) if isinstance(value, dict) else None

    async def front(self, *, focused_only: bool = True) -> PageState | None:
        """The page of Glidepath's browser the user is looking at: visible and
        holding focus (its window in front). A browser left behind another
        app says nothing about a task in that app."""
        states = [s for p in await self.pages() if (s := await self.page_state(p["webSocketDebuggerUrl"]))]
        visible = [s for s in states if s.visible]
        if focused_only:
            return next((s for s in visible if s.focused), None)
        return visible[0] if visible else None
