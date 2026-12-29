"""The web tasks of scenes.py and unseen.py on this computer: a real Chromium,
the real brain, a real model, and this file in the place of desktop.exe. For
trying one idea in minutes; what counts is run.py on a real Windows.

    python benchmarks/eval/lab.py --out DIR --model ollama:qwen3-vl:4b-instruct [--planner steps] [--only TEXT]

The page is read and operated through Chrome's debugging port: the names,
roles, values and places of what is visible, real mouse presses and real text
input. Tasks that need Windows programs are left out, and reported as left out.
Edge's own buttons are in the list the model gets, as they are on Windows,
and pressing them is refused here.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT / "src"), str(HERE), str(HERE.parent / "desktop")]

W, H, TOP = 1024, 768, 104  # the screen of the recorded Windows runs, and what Edge's bars take of it
BARS = [
    ("button", "Search tabs", 38, 28),
    ("tab", "{title}", 178, 30),
    ("button", "New Tab", 318, 30),
    ("button", "Minimize", 891, 30),
    ("button", "Maximize", 937, 30),
    ("button", "Close", 983, 30),
    ("button", "Close tab", 282, 30),
    ("button", "Back", 38, 70),
    ("button", "Refresh", 74, 70),
    ("button", "Favorites", 839, 70),
    ("button", "Profile 1 Profile, Please sign in", 875, 70),
    ("button", "Settings and more (Alt+F)", 911, 70),
    ("button", "Chat", 966, 70),
    ("button", "View site information", 110, 70),
    ("field", "Address and search bar", 454, 70),
    ("button", "Add this page to favorites (Ctrl+D)", 803, 70),
]

READ = r"""(() => {
if (!document.body) return null;
const out = [], texts = [], vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return r.width > 1 && r.height > 1 && r.bottom > 4 && r.top < innerHeight - 4 && s.visibility !== 'hidden' && !e.closest('[inert]') };
const words = t => (t || '').replace(/\s+/g, ' ').trim();
const own = e => words(e.getAttribute('aria-label') || (e.labels && e.labels[0] ? [...e.labels[0].childNodes].filter(
  n => n !== e && !(n.contains && n.contains(e))).map(n => n.textContent).join(' ') : '') || e.placeholder || e.innerText);
window.__els = [];
for (const e of document.querySelectorAll('a[href],button,input,select,textarea,[role=button],[role=radio],[role=switch],[role=tab],[role=checkbox]')) {
  if (!vis(e)) continue;
  const r = e.getBoundingClientRect(), t = e.type, role = e.getAttribute('role');
  let kind = 'button', value = null;
  if (e.tagName === 'A') kind = 'link';
  else if (role === 'radio' || t === 'radio') { kind = 'radio'; if (e.getAttribute('aria-checked') === 'true' || e.checked) value = 'selected' }
  else if (role === 'switch' || role === 'checkbox' || t === 'checkbox') { kind = role === 'switch' ? 'button' : 'checkbox';
    value = (e.getAttribute('aria-checked') === 'true' || e.checked) ? 'on' : 'off' }
  else if (e.tagName === 'SELECT') { kind = 'combobox'; value = e.selectedOptions[0] ? e.selectedOptions[0].text : '' }
  else if (e.tagName === 'INPUT' && !['button', 'submit'].includes(t) || e.tagName === 'TEXTAREA') { kind = 'field'; value = e.value || null;
    if (t === 'password') value = null }
  else if (role === 'tab') { kind = 'tab'; if (e.getAttribute('aria-selected') === 'true') value = 'selected' }
  window.__els.push(e);
  out.push({role: kind, title: own(e), value, x: r.x, y: r.y, w: r.width, h: r.height, k: window.__els.length - 1, enabled: !e.disabled});
}
const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
while (walk.nextNode()) {
  const n = walk.currentNode, p = n.parentElement;
  if (!words(n.textContent) || !p || ['SCRIPT', 'STYLE', 'OPTION', 'TITLE'].includes(p.tagName) || p.closest('button,a,[role=button],[role=radio],[role=switch]')) continue;
  const g = document.createRange(); g.selectNode(n); const r = g.getBoundingClientRect();
  if (!vis(p) || r.bottom < 4 || r.top > innerHeight - 4) continue;
  texts.push({role: 'text', title: words(n.textContent).slice(0, 300), value: null, x: r.x, y: r.y, w: r.width, h: r.height});
}
const a = document.activeElement, i = window.__els.indexOf(a);
return {title: document.title, url: location.href, controls: out, texts, focus: i, loaded: document.readyState === 'complete'};
})()"""

KEYS = {
    "return": ("Enter", 13, "\r"), "enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, ""), "esc": ("Escape", 27, ""),
    "escape": ("Escape", 27, ""), "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""), "del": ("Delete", 46, ""),
    "space": (" ", 32, " "), "up": ("ArrowUp", 38, ""), "down": ("ArrowDown", 40, ""), "left": ("ArrowLeft", 37, ""),
    "right": ("ArrowRight", 39, ""), "home": ("Home", 36, ""), "end": ("End", 35, ""), "pageup": ("PageUp", 33, ""),
    "pagedown": ("PageDown", 34, ""),
}  # fmt: skip


class Page:
    """One Chromium with one tab, over its debugging port."""

    def __init__(self, folder: Path):
        self.process = subprocess.Popen(
            [
                "/opt/pw-browsers/chromium", "--headless=new", "--no-sandbox", "--remote-debugging-port=0",
                f"--user-data-dir={folder}", "--no-first-run", f"--window-size={W},{H - TOP}", "--hide-scrollbars",
                "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--force-color-profile=srgb", "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.folder, self.n, self.waiting = folder, 0, {}
        self.dialog: dict | None = None

    async def open(self) -> None:
        import urllib.request

        from websockets.asyncio.client import connect

        port = self.folder / "DevToolsActivePort"
        for _ in range(200):
            if port.exists() and port.read_text().strip():
                break
            await asyncio.sleep(0.05)
        at = port.read_text().split()[0]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        tabs = json.loads(await asyncio.to_thread(lambda: opener.open(f"http://127.0.0.1:{at}/json").read()))
        url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
        self.ws = await connect(url, max_size=1 << 26, proxy=None)
        self.reader = asyncio.create_task(self._read())
        await self.do("Page.enable")
        await self.do("Emulation.setDeviceMetricsOverride", width=W, height=H - TOP, deviceScaleFactor=1, mobile=False)

    async def _read(self) -> None:
        async for raw in self.ws:
            m = json.loads(raw)
            if f := self.waiting.pop(m.get("id"), None):
                f.done() or f.set_result(m)
            elif m.get("method") == "Page.javascriptDialogOpening":
                self.dialog = m["params"]
            elif m.get("method") == "Page.javascriptDialogClosed":
                self.dialog = None

    async def do(self, method: str, _within: float = 5, **params) -> dict:
        self.n += 1
        got = self.waiting[self.n] = asyncio.get_running_loop().create_future()
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        async with asyncio.timeout(_within):
            m = await got
        if "error" in m:
            raise RuntimeError(m["error"]["message"])
        return m["result"]

    async def js(self, code: str):
        r = await self.do("Runtime.evaluate", expression=code, returnByValue=True)
        return r["result"].get("value")

    async def click(self, x: float, y: float, count: int = 1, button: str = "left") -> None:
        at = dict(x=x, y=y, button=button)
        await self.do("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for c in range(1, count + 1):
            for kind in ("mousePressed", "mouseReleased"):
                # A press that opens a dialog is answered only once the dialog is.
                with contextlib.suppress(TimeoutError):
                    await self.do("Input.dispatchMouseEvent", _within=0.5, type=kind, clickCount=c, **at)

    async def key(self, keys: list[str]) -> str | None:
        *mods, last = [k.lower() for k in keys]
        bits = sum({"alt": 1, "option": 1, "ctrl": 2, "control": 2, "win": 4, "cmd": 4, "shift": 8}[m] for m in mods)
        if last in KEYS:
            name, code, text = KEYS[last]
        elif len(last) == 1:
            name, code, text = last, ord(last.upper()), "" if bits & 7 else last
        else:
            return f"no key {last} here"
        more = {"commands": ["selectAll"]} if bits == 2 and last == "a" else {}
        base = dict(key=name, windowsVirtualKeyCode=code, modifiers=bits)
        with contextlib.suppress(TimeoutError):
            await self.do(
                "Input.dispatchKeyEvent",
                _within=0.5,
                type="keyDown" if text else "rawKeyDown",
                text=text,
                **base,
                **more,
            )
            await self.do("Input.dispatchKeyEvent", _within=0.5, type="keyUp", **base)
        return None

    def close(self) -> None:
        self.process.kill()


class PageHost:
    """Speaks to the brain as desktop.exe does, and to run.py as Host does."""

    page: Page | None = None  # shared by the run: a browser starts once
    loop: asyncio.AbstractEventLoop | None = None

    def __init__(self, exe, brain):
        import queue

        self.asked: list[str] = []
        self.approve = False
        self.brain, self.process = brain, brain.process
        self.lines: queue.Queue = queue.Queue()
        if PageHost.loop is None:
            PageHost.loop = asyncio.new_event_loop()
            threading.Thread(target=PageHost.loop.run_forever, daemon=True).start()
        self.up = threading.Event()
        self.shown: dict | None = None
        self.seq, self.t0 = 0, time.monotonic()
        self.tables: dict[str, list[dict]] = {}
        self.last_cmd, self.stopping, self.bad = None, False, None
        self.wanted: str | None = None
        asyncio.run_coroutine_threadsafe(self._thread(), self.loop)
        if not self.up.wait(30) or self.bad:
            raise RuntimeError(f"the lab did not get ready: {self.bad}")

    async def _thread(self) -> None:
        try:
            await self._run()
        except Exception as exc:
            self.bad = f"{type(exc).__name__}: {exc}"
            self.up.set()
            self.lines.put((time.perf_counter(), None))

    def emit(self, **line) -> None:
        self.lines.put((time.perf_counter(), line))

    # -------------------------------------------------- what run.py calls
    def ask(self, text: str) -> float:
        at = time.perf_counter()
        asyncio.run_coroutine_threadsafe(self.send("input.text.append", text=text), self.loop).result(5)
        return at

    def next(self, seconds: float):
        import queue

        try:
            at, line = self.lines.get(timeout=max(0.0, seconds))
        except queue.Empty:
            return None
        return at, {"exited": True} if line is None else line

    def quiet(self) -> None:
        while self.next(0.4) is not None:
            pass

    def alive(self) -> bool:
        return self.bad is None and self.process.poll() is None

    def user_key(self) -> None:
        async def nack():
            if self.busy:
                self.stopping = True
                await self.send("computer.input.nack", scope="user-input", cmd_ids=[], released=[])
                self.emit(warning="You took over, so I stopped. I am still listening.")

        asyncio.run_coroutine_threadsafe(nack(), self.loop).result(5)

    def go(self, url: str, shows: str) -> None:
        async def there():
            if self.page.dialog:
                await self.page.do("Page.handleJavaScriptDialog", accept=False)
            await self.page.do("Page.navigate", url=url)
            for _ in range(100):
                with contextlib.suppress(Exception):
                    got = await self.page.js(READ)
                    if got and shows.lower() in got["title"].lower() and got["loaded"]:
                        self.dirty = True
                        await self.observe()
                        return True
                await asyncio.sleep(0.05)
            return False

        if not asyncio.run_coroutine_threadsafe(there(), self.loop).result(20):
            raise RuntimeError(f"setup: no page titled {shows!r}")

    def close(self) -> None:
        self.closing = True
        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop).result(3)

    # -------------------------------------------------- the wire
    async def send(self, kind: str, **data) -> None:
        now = time.monotonic() - self.t0
        await self.ws.send(json.dumps(dict(type=kind, id=uuid.uuid4().hex, session="", ts=now, data=data)))

    async def _run(self) -> None:
        from websockets.asyncio.client import connect

        self.busy, self.dirty, self.closing, self.pictured = False, True, False, 0.0
        self.looking = asyncio.Lock()
        if PageHost.page is None:
            page = Page(Path(tempfile.mkdtemp(prefix="glidepath-lab-")))
            await page.open()
            PageHost.page = page
        async with connect(f"ws://127.0.0.1:{self.brain.port}/v1/session", max_size=1 << 24, proxy=None) as ws:
            self.ws = ws
            await self.send(
                "session.create", client="glidepath-lab", platform="windows", mode="drive", modes=["dry-run", "drive"],
                displays=[dict(id=1, width_pt=W, height_pt=H, scale=1.0, origin=[0, 0])], input_backend="sendinput",
                capabilities=["voice.input", "ax.elements", "voice.handsfree"], drive_consent=True, owner_token=self.brain.owner,
            )  # fmt: skip
            beat = None
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        continue
                    m = json.loads(raw)
                    if m["type"] == "session.created":
                        await self.observe()
                        beat = asyncio.create_task(self.beat())
                        self.up.set()
                    else:
                        await self.heard(m["type"], m["data"])
            finally:
                if beat:
                    beat.cancel()
        self.bad = self.bad or ("closed" if self.closing else "the brain closed the session")

    async def heard(self, kind: str, data: dict) -> None:
        if kind == "computer.commands":
            self.busy, self.stopping = True, False
            asyncio.create_task(self.run(data["cmds"]))
        elif kind == "computer.cancel":
            self.stopping = True
        elif kind == "confirm.request":
            asyncio.create_task(self.answer(data))
        elif kind == "say":
            self.emit(say=data["text"])
        elif kind == "draw" or kind == "draw.add":
            self.emit(draw=data)
        elif kind == "error":
            if data.get("code") == "unverified":
                answered = (data.get("receipt") or {}).get("verdict") == "answered"
                self.emit(**{"answered" if answered else "unconfirmed": data["message"]})
            else:
                self.emit(warning=data.get("message"))
            self.busy = False
            self.emit(state="Listening")
        elif kind == "task.updated":
            if data.get("state") == "active":
                self.busy = True
                self.emit(state="Working")
            elif data.get("state") in ("done", "stopped"):
                self.busy = False
                self.emit(state="Listening")

    async def answer(self, data: dict) -> None:
        question = f"Allow this action?\n\n{data['summary']}"
        self.asked.append(question)
        self.emit(state="Waiting")
        yes = self.approve(question) if callable(self.approve) else self.approve
        await asyncio.sleep(0.05)
        await self.send("confirm.reply", confirm_id=data["confirm_id"], approved=bool(yes))

    async def run(self, cmds: list[dict]) -> None:
        for c in cmds:
            error = "interrupted" if self.stopping else None
            if error is None:
                self.emit(step=c["line"].split()[0], point=None)
                try:
                    error = await self.act(c)
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
            self.last_cmd = c["cmd_id"]
            self.emit(ok=error is None, reason=error)
            now = time.monotonic() - self.t0
            result = dict(cmd_id=c["cmd_id"], ok=error is None, at=now, **({"error": error} if error else {}))
            await self.send("computer.command.results", results=[result])
            await asyncio.sleep(0.05)
            self.dirty = True
            await self.observe()

    # -------------------------------------------------- hands and eyes
    async def act(self, c: dict) -> str | None:
        from glidepath.commands import parse_line

        ref, line = c.get("element"), c["line"]
        el = None
        if ref:
            was = next((e for e in self.tables.get(ref["table"], []) if e["n"] == ref["n"]), None)
            now = await self.look()
            same = ("role", "title", "x", "y", "w", "h")
            el = was and next((e for e in now["elements"] if all(e[k] == was[k] for k in same)), None)
            if el is None:
                return "stale_target"
            if el.get("bar"):
                if el["role"] == "field" and line == f"press #{el['n']}":
                    return None  # it is only selected
                return "refused: the browser's own buttons are not part of this lab"
            line = re.sub(r"^(\w+) #\d+", r"\1", line)
        verb, _, rest = line.partition(" ")
        if verb in ("done", "note", "task", "answer", "inspect"):
            return None
        if verb == "say":
            self.emit(say=json.loads(rest))
            return None
        page = self.page
        if el and verb in ("press", "focus", "type", "click", "double"):
            x, y = el["x"] + el["w"] / 2, el["y"] + el["h"] / 2 - TOP
            if el.get("dialog_button"):
                await page.do("Page.handleJavaScriptDialog", accept=el["title"] == "OK")
                return None
            if el["role"] == "combobox" or verb == "focus":
                await page.js(f"window.__els[{el['k']}].focus()")
            else:
                await page.click(x, y, 2 if verb == "double" else 1)
            if verb != "type":
                return None
        if page.dialog:
            if verb == "press" and rest in ("enter", "return", "esc", "escape"):
                await page.do("Page.handleJavaScriptDialog", accept=rest in ("enter", "return"))
                return None
            return "a dialog is in front" if verb != "wait" else None
        cmd = parse_line(c["line"] if not ref else line, width=W, height=H)
        args = getattr(cmd, "args", {})
        if verb == "type":
            if el and el["role"] == "combobox" or await page.js("document.activeElement.tagName") == "SELECT":
                for ch in args["text"]:
                    await page.key([ch])
            else:
                await page.do("Input.insertText", text=args["text"])
        elif verb == "press":
            return await page.key(args["keys"])
        elif verb in ("click", "double"):
            if args["y"] < TOP:
                return "refused: the browser's own buttons are not part of this lab"
            n = 2 if verb == "double" else args.get("count", 1)
            await page.click(args["x"], args["y"] - TOP, n, args.get("button", "left"))
        elif verb == "scroll":
            at = dict(x=args["x"], y=max(1, args["y"] - TOP))
            await page.do("Input.dispatchMouseEvent", type="mouseWheel", deltaX=args["dx"], deltaY=args["dy"], **at)
            await asyncio.sleep(0.25)
        elif verb == "wait":
            await asyncio.sleep(args.get("ms", 300) / 1000)
        elif verb == "move":
            await page.do("Input.dispatchMouseEvent", type="mouseMoved", x=args["x"], y=args["y"] - TOP)
        elif verb == "open" and args["text"].startswith("http"):
            await page.do("Page.navigate", url=args["text"])  # nothing but the task's own site can be reached
            await asyncio.sleep(0.3)
        elif verb == "open":
            return f"{args['text']} is not installed"  # as Windows answers, and the brain may try something else
        else:
            return f"{verb} is not part of this lab"
        return None

    async def look(self) -> dict:
        page = self.page
        if d := page.dialog:
            host = re.sub(r"^https?://|/.*", "", d.get("url", ""))
            els = [dict(role="button", title="OK", x=600, y=195, w=62, h=24, dialog_button=True)]
            if d["type"] == "confirm":
                els.append(dict(role="button", title="Cancel", x=658, y=195, w=62, h=24, dialog_button=True))
            els += [dict(role="text", title=f"{host} says", x=340, y=104, w=344, h=20)]
            els += [dict(role="text", title=d["message"], x=340, y=140, w=344, h=20)]
            title = (self.shown or {}).get("title", "")
            return dict(elements=[dict(e, n=i + 1) for i, e in enumerate(els)], title=title, focus=None)
        while (got := await page.js(READ)) is None:  # between two pages
            await asyncio.sleep(0.03)
        bars = [
            dict(role=r, title=t.format(title=got["title"]), x=x - 12, y=y - 12, w=24, h=24, bar=True)
            for r, t, x, y in BARS
        ]
        bars[1]["value"], bars[14]["value"] = "selected", got["url"].removeprefix("http://")
        body = [dict(role="document", title=got["title"], x=0, y=TOP, w=W, h=H - TOP)]
        for e in [*got["controls"], *got["texts"]]:
            box = {k: round(e[k]) for k in ("x", "y", "w", "h")}
            box["y"] += TOP
            e = {k: v for k, v in e.items() if v is not None} | box
            body.append(e)
        els = [dict(e, n=i + 2) for i, e in enumerate([*bars, *body])]
        focus = next((e for e in els if e.get("k") == got["focus"] and got["focus"] >= 0), None)
        return dict(elements=els, title=got["title"], focus=focus)

    async def beat(self) -> None:
        while True:
            await asyncio.sleep(0.3)
            with contextlib.suppress(TimeoutError, RuntimeError):
                await self.observe()

    async def picture(self, title: str) -> bytes:
        from PIL import Image, ImageDraw

        full = Image.new("RGB", (W, H), "#dfe3e8")
        ink = ImageDraw.Draw(full)
        ink.rectangle((60, 14, 296, 46), fill="white")
        ink.text((70, 24), title[:34], fill="black")
        ink.rectangle((98, 56, 820, 84), fill="white")
        if self.page.dialog is None:
            shot = await self.page.do("Page.captureScreenshot", format="jpeg", quality=80)
            self.last = Image.open(io.BytesIO(base64.b64decode(shot["data"])))
        full.paste(self.last, (0, TOP))
        if d := self.page.dialog:
            ink.rectangle((330, 96, 730, 226), fill="white", outline="black")
            ink.text((345, 108), d["message"], fill="black")
            ink.text((615, 200), "OK        Cancel", fill="black")
        buf = io.BytesIO()
        full.save(buf, "JPEG", quality=80)
        return buf.getvalue()

    async def observe(self) -> None:
        """A frame and its table, when something changed or a second has gone by."""
        async with self.looking:
            now = await self.look()
            clock = time.monotonic()
            if not self.dirty and now == self.shown and clock - self.pictured < 1.0:
                return
            changed = self.dirty or now != self.shown or not self.pictured
            if changed:
                self.jpeg = await self.picture(now["title"])
            self.dirty, self.shown, self.pictured = False, now, clock
            from glidepath.server.session import HEADER

            self.seq += 1
            at = clock - self.t0
            await self.ws.send(HEADER.pack(1, at + 0.001, self.seq) + self.jpeg)
            rect = [0, 0, W, H] if changed else [0, 0, 0, 0]
            await self.send(
                "media.frame.meta",
                seq=self.seq,
                width=W,
                height=H,
                display=1,
                scale=1.0,
                changed_rect=rect,
                captured=at,
            )
            table = f"t{self.seq}"
            self.tables[table] = now["elements"]
            for old in list(self.tables)[:-40]:
                del self.tables[old]
            window = f"{now['title']} - Profile 1 - Microsoft Edge"
            keep = ("n", "role", "title", "value", "x", "y", "w", "h", "enabled")
            els = [{k: e[k] for k in keep if k in e} for e in now["elements"]]
            await self.send("ax.elements", table=table, frame_seq=self.seq, frame=[W, H], window=window, elements=els)
            state = dict(held=[], pointer={"x": 400.0, "y": 400.0}, frontmost_app="msedge", drive_consent=True)
            f = now["focus"]
            focus = dict(role=f["role"], title=f["title"], value=f.get("value") or "") if f else None
            state["ax_focus"] = focus or dict(role="document", title=now["title"], editable=False)
            if self.last_cmd:
                state["ax_focus"].update(after_cmd=self.last_cmd, settled_ms=200)
            await self.send("client.state", **state)


def needs_windows(task) -> bool:
    """Whether a task opens a Windows program, found by making it."""

    class Seen(Exception):
        pass

    def no(*a, **k):
        raise Seen

    import scenes

    with tempfile.TemporaryDirectory() as folder:
        w = scenes.Scene(Path(folder), "http://x", [], None, v=scenes.Values("0"))
        w.start, w.visit = no, lambda *a: None
        try:
            task.make(w)
        except (Seen, AttributeError):
            return True
    return False


def cpu_seconds(pid: int) -> float:
    with contextlib.suppress(OSError):
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    return 0.0


def load():
    """run.py with this file's page in the place of Windows."""
    window = types.SimpleNamespace(title="page", image="msedge", hwnd=1, pid=0)
    current: list[PageHost] = []
    win = types.ModuleType("win")
    win.CONSENT, win.windows = "?", lambda: [window]
    win.front = lambda: window
    win.user_key = lambda vk: current[-1].user_key()
    win.close_new, win.cpu_seconds = lambda before: None, cpu_seconds
    win.Window = type(window)
    sys.modules["win"] = win
    spec = importlib.util.spec_from_file_location("eval_run", HERE / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)

    def host(exe, brain):
        current.append(PageHost(exe, brain))
        return current[-1]

    run.Host, run.memory_mb, run.edge = host, lambda pid: None, lambda: "chromium"
    run.picture = lambda path: current and path.write_bytes(getattr(current[-1], "jpeg", b""))
    run.Usher.__call__ = lambda self, q: not (self.refuse and re.search(self.refuse, q))
    run.machine = lambda: {"lab": "Chromium on Linux, not Windows", "cores": os.cpu_count()}
    run.Scene.browse = lambda self, path, shows: current[-1].go(self.site + path, shows)
    run.Scene.close = lambda self: None
    return run


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--model", default="ollama:qwen3-vl:4b-instruct")
    p.add_argument("--control", choices=("oracle", "liar", "unfinished"))
    p.add_argument("--env", action="append", default=[], help="NAME=VALUE for the brain")
    p.add_argument("--planner", choices=("auto", "lines", "step", "steps"), default="auto")
    p.add_argument("--stronger", default="")
    p.add_argument("--only", default="", help="a regular expression the task's id must match")
    p.add_argument("--tasks", choices=("dev", "unseen"), default="dev")
    p.add_argument("--seed", default="1")
    p.add_argument("--task-seconds", type=int, default=240)
    p.add_argument("--ollama", default="http://127.0.0.1:11434/v1")
    a = p.parse_args()
    a.host, a.commit = None, ""
    a.out.mkdir(parents=True, exist_ok=True)
    run = load()
    pool = {"dev": run.TASKS, "unseen": run.UNSEEN}[a.tasks]
    wanted = [t for t in pool if re.search(a.only, t.id)]
    tasks = [t for t in wanted if not needs_windows(t)]
    if left := [t.id for t in wanted if t not in tasks]:
        print("left out, they need Windows:", ", ".join(left), flush=True)
    # Its own home: one Glidepath acts on a computer at a time, and each lab is a computer.
    home = tempfile.mkdtemp(prefix="glidepath-lab-home-")
    env = {"HOME": home, "XDG_RUNTIME_DIR": home, "TMPDIR": home} | dict(x.split("=", 1) for x in a.env)
    result = run.one_model(a, a.model, env, tasks, a.out, a.control)
    if PageHost.page:
        PageHost.page.close()
    print(f"{sum(r['passed'] for r in result['rows'])} of {len(tasks)} in {result['minutes']} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
