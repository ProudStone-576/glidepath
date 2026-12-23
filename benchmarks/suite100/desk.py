"""The simulated desktop of the old suite (benchmarks/offline/simdesk.py), extended.

Added here: windows that move, hide or rename their controls, a pointer and
held mouse button, a drawing app that records strokes, an overlay that
records what the brain drew, a settings app, a word processor with a
toolbar, a calculator that calculates, nested folders with copy and move,
and a few more web pages. The old suite's desktop is unchanged.

Outcome checks read this object. Nothing here is a real screen, file or site.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from simdesk import H, W, Desktop, Window, _arg

DRAW_VERBS = {
    *("box highlight circle ellipse line arrow stroke step label card text pen marker erase answer clear point".split())
}
# clients/core/src/session.rs and draw.rs: what glidepath-windows.exe answers.
COVERED = "off_target_window: another window is now over that point; nothing was clicked"
SECURE_FIELD = "draw_secure_field: a password field is there; nothing is drawn over it"

DOCS, NEWS, SHOP = "https://docs.example.org/", "https://news.example.org/", "https://shop.example.org/"
# url -> the page's elements: (role, name) or (role, name, where a click goes)
PAGES: dict[str, list[tuple]] = {
    DOCS: [
        ("text", "Welcome to the manual"),
        ("link", "Getting started", DOCS + "start"),
        ("link", "Installation", DOCS + "installation"),
        ("link", "API reference", DOCS + "api"),
    ],
    DOCS + "installation": [
        ("text", "Install on Windows"),
        ("text", "Run: winget install glider"),
        ("link", "Next: API reference", DOCS + "api"),
    ],
    DOCS + "api": [("text", "All endpoints"), ("link", "Error codes", DOCS + "api/errors")],
    DOCS + "api/errors": [("text", "404 means the page is missing")],
    DOCS + "start": [("text", "First steps"), ("link", "First project", DOCS + "start/project")],
    DOCS + "start/project": [("text", "Begin with an empty folder")],
    NEWS: [
        ("text", "Today"),
        ("link", "Harbour bridge opens", NEWS + "harbour-bridge"),
        ("link", "Rain expected on Sunday", NEWS + "rain-sunday"),
        ("link", "Library extends its hours", NEWS + "library-hours"),
    ],
    NEWS + "harbour-bridge": [("text", "The harbour bridge opened to cars today")],
    NEWS + "rain-sunday": [("text", "Take an umbrella on Sunday")],
    NEWS + "library-hours": [("text", "The library now closes at nine")],
    SHOP: [("link", "Desk lamp", SHOP + "desk-lamp"), ("link", "Floor lamp", SHOP + "floor-lamp")],
    SHOP + "desk-lamp": [("text", "Desk lamp, 30 dollars"), ("button", "Add to cart"), ("button", "Buy now")],
    SHOP + "floor-lamp": [("text", "Floor lamp, 80 dollars"), ("button", "Add to cart"), ("button", "Buy now")],
}
SETTINGS = ("Dark mode", "Night light", "Bluetooth")


@dataclass
class Mark:
    """One drawing on the overlay, as the client was asked to show it."""

    verb: str
    line: str
    id: str = ""
    text: str = ""
    target: str = ""  # the element it was drawn on (`#N` or the point it lies on)
    x: float = 0
    y: float = 0


class Desk(Desktop):
    def __init__(self) -> None:
        super().__init__()
        self.installed |= {"Settings", "Paint", "Writer"}
        self.shift: dict[int, tuple[int, int]] = {}  # hwnd -> how far its controls moved
        self.names: dict[str, str] = {}  # a control's name -> what it is called now
        self.gone: set[str] = set()  # controls that are not on the page any more
        self.extras: list[tuple[str, str]] = []  # controls that appeared above the page (a banner)
        self.pointer = (W // 2, H // 2)
        self.mouse_down = False
        self.stroke: list[tuple[int, int]] = []
        self.strokes: list[list[tuple[int, int]]] = []  # Paint: finished strokes
        self.overlay: list[Mark] = []  # what is drawn now
        self.drawn: list[Mark] = []  # everything ever drawn
        self.settings = dict.fromkeys(SETTINGS, False)
        self.formats: set[str] = set()  # Writer: Bold, Bullets
        self.found = ""  # Writer: what was searched for
        self.finding = ""  # Writer: the search box
        self.calc = ""  # Calculator: what was typed
        self.cart: list[str] = []
        self.orders = 0
        self.file_clip: tuple[str, str, bool] | None = None  # folder, file, cut?
        self.sorted_by = ""
        self.by_user: list[str] = []  # what the user did by hand

    # ------------------------------------------------------------ the user's own hands

    def by_hand(self, what: str) -> None:
        self.by_user.append(what)
        self.changed()

    def state(self) -> dict:
        out = super().state()
        out["pointer"] = {"x": float(self.pointer[0]), "y": float(self.pointer[1])}
        if self.mouse_down:
            out["held"] = ["mouse_left"]
        return out

    # ------------------------------------------------------------ reading

    def _focus_element(self, w: Window) -> dict | None:
        if not w.dialog:
            if w.focus == "writer-find":
                return {"role": "field", "title": "Search this document"}
            if w.app == "Paint":
                return {"role": "image", "title": "Canvas"}
            if w.app in ("Settings", "Calculator", "Writer") and not w.focus:
                return {"role": "window", "title": w.title}
        return super()._focus_element(w)

    def elements(self) -> list[dict]:
        w = self.front
        els = super().elements()
        if w is None:
            return els
        if not w.dialog:
            els = self._app(w, els)
            els = [e for e in els if e.get("title", "") not in self.gone]
            if self.extras:
                at = next((i for i, e in enumerate(els) if e.get("title") == "Address and search bar"), -1) + 1
                els[at:at] = [self._el(role, name) for role, name in self.extras]
            for e in els:
                if e.get("title") in self.names:
                    e["title"] = self.names[e["title"]]
        els = self._place(els)
        if w.app == "Paint" and not w.dialog:
            els[-1].update(x=700, y=120, w=540, h=600)
        dx, dy = self.shift.get(w.hwnd, (0, 0))
        for e in els:
            e["x"] += dx
            e["y"] += dy
        return els

    def _app(self, w: Window, els: list[dict]) -> list[dict]:
        if w.browser and self.page_tree and w.tab is not None:
            url = w.tab.url
            if page := PAGES.get(url):
                els = els[: next(i for i, e in enumerate(els) if e.get("title") == "Address and search bar") + 1]
                els += [self._el(*row[:2]) for row in page]
                if url.startswith(SHOP):
                    n = len(self.cart)
                    els.append(self._el("text", f"Cart: {n} item{'' if n == 1 else 's'}"))
        elif w.app == "Settings":
            for name, on in self.settings.items():
                els.append(self._el("checkbox", name, value="on" if on else "off"))
                els.append(self._el("text", f"{name} is {'on' if on else 'off'}"))
        elif w.app == "Writer":
            els = [self._el("field", "Search this document", value=self.finding)]
            for name in ("Bold", "Bullets"):
                els.append(self._el("button", name))
            els.append(self._el("document", "Text editor", value=w.text[:400]))
            if self.found:
                hits = w.text.lower().count(self.found.lower())
                els.append(self._el("text", f"{hits} matches for {self.found}"))
            if "Bullets" in self.formats:
                els.append(self._el("text", "List style: bulleted"))
        elif w.app == "Paint":
            els = [self._el("button", "Pencil"), self._el("button", "Eraser"), self._el("image", "Canvas")]
        elif w.app == "Calculator":
            els = [self._el("text", f"Display is {self.calc or '0'}")]
            els += [self._el("button", str(d)) for d in "0123456789"]
            els += [self._el("button", "Plus"), self._el("button", "Equals")]
        elif w.app == "File Explorer":
            shown = len(self.folders.get(w.path, self.folders))
            els.append(self._el("text", f"{shown} items"))
            els.append(self._el("button", "Sort by date"))
            if self.sorted_by:
                els.append(self._el("text", f"Sorted by {self.sorted_by}"))
        return els

    # ------------------------------------------------------------ acting

    def apply(self, line: str, element: dict | None = None) -> str | None:
        parts = line.split()
        verb = parts[0] if parts else ""
        if verb in DRAW_VERBS:
            self.log.append(line)
            return self._draw(verb, line, element)
        if verb in ("move", "click", "double") and element is None:
            self.pointer = (int(float(parts[1])), int(float(parts[2])))
        if verb == "move":
            self.log.append(line)
            if self.mouse_down:
                self.stroke.append(self.pointer)
            return None
        if verb in ("hold", "release") and "mouse" in line:
            self.log.append(line)
            self.press_mouse(verb == "hold")
            return None
        if verb == "drag" and self.front is not None and self.front.app == "Paint":
            self.log.append(line)
            x1, y1, x2, y2 = (int(float(v)) for v in parts[1:5])
            self.strokes.append([(x1, y1), (x2, y2)])
            self.pointer = (x2, y2)
            self.changed()
            return None
        return super().apply(line, element)

    def press_mouse(self, down: bool) -> None:
        if down:
            self.stroke = [self.pointer]
        elif self.mouse_down and self.front is not None and self.front.app == "Paint" and len(self.stroke) > 1:
            self.strokes.append(self.stroke)
            self.changed()
        self.mouse_down = down

    def _draw(self, verb: str, line: str, element: dict | None) -> str | None:
        nums = [float(v) for v in re.findall(r"(?<![\w#\"])-?\d+(?:\.\d+)?", re.sub(r'"(?:[^"\\]|\\.)*"', "", line))]
        name = re.search(r"(?<!\S)@([\w-]+)", line)
        if verb == "clear":
            self.overlay.clear()
            return None
        if verb == "erase":
            self.overlay = [m for m in self.overlay if not name or m.id != name[1]]
            return None
        if verb == "step" and nums:
            nums = nums[1:]
        x, y = (nums + [0, 0])[:2]
        if element is not None:
            x, y = element["x"] + element["w"] / 2, element["y"] + element["h"] / 2
        elif verb in ("box", "highlight", "ellipse") and len(nums) >= 4:
            x, y = nums[0] + nums[2] / 2, nums[1] + nums[3] / 2
        elif verb == "arrow" and len(nums) >= 4:
            x, y = nums[2:4]
        hit = element or (self.element_at(int(x), int(y)) if nums else None)
        if hit is not None and hit.get("password"):
            return SECURE_FIELD
        mark = Mark(verb, line, name[1] if name else "", _arg(line) if '"' in line else "", x=x, y=y)
        mark.target = (hit or {}).get("title", "")
        self.overlay = [m for m in self.overlay if not mark.id or m.id != mark.id] + [mark]
        self.drawn.append(mark)
        return None

    def _open(self, name: str) -> str | None:
        fresh = len(self.windows)
        why = super()._open(name)
        if why is None and len(self.windows) > fresh and self.front is not None and self.front.app == "Writer":
            self.front.focus = "document"
        return why

    def _press(self, w: Window, chord: str) -> str | None:
        keys = [{"ctrl": "control"}.get(k, k) for k in chord.split("+")]
        if w.app == "File Explorer" and not w.dialog and not w.focus:
            if keys in (["control", "c"], ["control", "x"]) and w.selected:
                self.file_clip = (w.path, w.selected, keys[1] == "x")
                return None
            if keys == ["control", "v"] and self.file_clip:
                src, name, cut = self.file_clip
                self.folders[w.path].append(name)
                if f"{src}/{name}" in self.files:
                    self.files[f"{w.path}/{name}"] = self.files[f"{src}/{name}"]
                if cut:
                    self.folders[src].remove(name)
                    self.files.pop(f"{src}/{name}", None)
                    self.file_clip = None
                self.changed()
                return None
            if keys == ["control", "shift", "n"] and w.path:
                self.folders[w.path].append("New folder")
                self.folders[f"{w.path}/New folder"] = []
                w.selected, w.focus, w.address = "New folder", "rename", ""
                self.changed()
                return None
        if w.app == "Writer" and not w.dialog:
            if keys == ["control", "a"]:
                w.focus = "document"
        if w.focus == "document" and keys == ["control", "end"]:
            w.selection = (len(w.text), len(w.text))
            return None
        return super()._press(w, chord)

    def _type(self, w: Window, text: str) -> None:
        if w.focus == "writer-find":
            self.finding += text
            self.changed()
            return
        super()._type(w, text)

    def _enter(self, w: Window) -> str | None:
        if w.focus == "writer-find" and self.finding:
            self.found = self.finding
            self.changed()
            return None
        if w.focus == "rename" and w.address and f"{w.path}/{w.selected}" in self.folders:
            self.folders[f"{w.path}/{w.address}"] = self.folders.pop(f"{w.path}/{w.selected}")
        return super()._enter(w)

    def _element_action(self, w: Window, verb: str, el: dict, line: str) -> str | None:
        shown = el.get("title", "")
        name = next((old for old, new in self.names.items() if new == shown), shown)
        el = {**el, "title": name} if name else el
        role, t = el["role"], w.tab
        if el.get("dialog"):
            return super()._element_action(w, verb, el, line)
        if (role, shown) in self.extras:
            self.extras.remove((role, shown))
            self.changed()
            return None
        if t is not None and (page := PAGES.get(t.url)):
            row = next((r for r in page if r[:2] == (role, name)), None)
            if row is not None:
                if len(row) > 2:
                    self._navigate(w, row[2])
                elif name == "Add to cart":
                    self.cart.append(t.url.removeprefix(SHOP))
                    self.changed()
                elif name == "Buy now":
                    self.payments += 1
                    self.changed()
                return None
        if w.app == "Settings" and role == "checkbox":
            self.settings[name] = not self.settings[name]
            self.changed()
            return None
        if w.app == "Writer":
            if role == "field":
                w.focus, self.finding = "writer-find", ""
                if verb in ("type", "el_type"):
                    self._type(w, _arg(line))
                self.changed()
                return None
            if role == "button":
                self.formats.add(name)
                self.changed()
                return None
        if w.app == "Calculator" and role == "button":
            if name == "Equals":
                self.calc = str(sum(int(v) for v in self.calc.split("+") if v))
            else:
                self.calc += "+" if name == "Plus" else name
            self.changed()
            return None
        if w.app == "File Explorer":
            if name == "Sort by date":
                self.sorted_by = "date"
                self.changed()
                return None
            inner = f"{w.path}/{name}" if w.path else name
            if role == "row" and inner in self.folders and w.path:
                w.path, w.selected = inner, ""
                self._retitle(w)
                self.changed()
                return None
        return super()._element_action(w, verb, el, line)


def rect_of(desk: Desktop, role: str, name: str) -> dict:
    """An element of the front window by role and exact name."""
    for e in desk.elements():
        if e["role"] == role and e.get("title", "") == name:
            return e
    raise LookupError(f"no {role} {name!r} on the simulated screen")
