"""The menus of a program: opening one sends nothing, and a question about an
item in one closes it. Measured on Windows (benchmarks/desktop): "Save" in
Notepad's File menu was approved every time and could never be pressed."""

import asyncio
import json

import pytest
from test_elements import client, payload
from test_scope import page
from test_server import frame, send

from glidepath.commands import Command
from glidepath.providers.fake import FakeProvider
from glidepath.safety.consequence import PendingContent, commit_reason, opens_menu

CLOSED, OPEN = "opens a menu", "its menu is open"


def notepad(*items, open_=False, other=False):
    els = [("menuitem", "File", OPEN if open_ else CLOSED), ("field", "Text Editor", "")]
    if other:
        els.append(("text", "Untitled", None))
    if open_:
        els += [("menuitem", name, None) for name in items]
    return page(*els)


async def notepad_session(monkeypatch, turns, *items, moves=False, yes=True):
    """Notepad as Windows shows it: the menu is open until a question takes the
    focus, and an item of a closed menu cannot be pressed."""
    prompts, ran, asked, seq, is_open = [], [], [], 17, False

    class Planner(FakeProvider):
        async def stream(self, messages, *a, **kw):
            prompts.append(messages[-1].content)
            for line in turns[min(len(prompts), len(turns)) - 1]:
                yield line + "\n"

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("GLIDEPATH_FAKE_ANSWERS", json.dumps({"risk": 0.1, "step_done": 0.0}))
    async with client(decider="fake") as (ws, s):
        s.cfg.planner = "lines"

        async def show():
            nonlocal seq
            seq += 1
            await ws.send(frame(seq=seq, color="black" if seq % 2 else "white"))
            await send(ws, "media.frame.meta", seq=seq, display=7)
            shown = list(items)
            if moves and asked:
                shown = ["Close without saving", *shown[1:]]  # another item stands in its place now
            await send(ws, "ax.elements", **payload(*notepad(*shown, open_=is_open), seq=seq))

        await show()
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="add the line second line and save it")
        async with asyncio.timeout(20):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        gone = c["line"] == "press #3" and not is_open
                        ran.append(c["line"] + (" stale" if gone else ""))
                        if c["line"].startswith("press #"):
                            is_open = c["line"] == "press #1"
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=not gone) | (
                            {"error": "stale_target"} if gone else {}
                        )
                        await send(ws, "computer.command.results", results=[result])
                        await show()
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    is_open = False
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=yes)
                    await show()
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, asked, data, prompts


TURNS = [['type #2 "second line"', "press #1"], ["press #3"], ['done "saved"']]


def test_an_approved_item_is_pressed_through_its_menu(monkeypatch):
    ran, asked, *_ = asyncio.run(notepad_session(monkeypatch, TURNS, "Save Ctrl+S", "Exit"))
    assert len(asked) == 1 and 'menuitem "Save Ctrl+S"' in asked[0]  # and not about "File"
    acted = [line for line in ran if not line.startswith("done")]
    assert acted == ['type #2 "second line"', "press #1", "press #3 stale", "press #1", "press #3"]


def test_another_item_in_its_place_is_never_pressed(monkeypatch):
    ran, asked, *_ = asyncio.run(notepad_session(monkeypatch, TURNS, "Save Ctrl+S", "Exit", moves=True))
    after = ran[ran.index("press #3 stale") + 1 :]
    assert "press #3" not in after


def test_after_a_no_no_menu_is_opened_again(monkeypatch):
    ran, asked, *_ = asyncio.run(notepad_session(monkeypatch, TURNS, "Save Ctrl+S", "Exit", yes=False))
    assert ran[:2] == ['type #2 "second line"', "press #1"] and not any("press #3" in line for line in ran)
    assert len(asked) == 1


@pytest.mark.parametrize(
    "el, opens",
    [
        (dict(role="menuitem", title="File", value=CLOSED), True),
        (dict(role="menuitem", title="File", value=OPEN), True),
        (dict(role="menuitem", title="Send"), False),  # an item that does something, or one of a web page
        (dict(role="button", title="File", value=CLOSED), False),
    ],
)
def test_only_a_menu_that_opens_submits_nothing(el, opens):
    pending = PendingContent()
    pending.add("w", "second line", "field")
    cmd = Command("el_press", dict(el=1, element=el, table="t1"), "press #1")
    assert opens_menu(el) is opens
    assert (commit_reason(cmd, pending) is None) is opens


async def gliding_session(monkeypatch, request, names, after, before=None):
    """A page that is still moving: the first press on a control is refused,
    and the list that comes then shows `after` somewhere else."""
    prompts, ran, seq = [], [], 17

    class Planner(FakeProvider):
        async def stream(self, messages, *a, **kw):
            prompts.append(messages[-1].content)
            yield "press #2\n" if len(prompts) == 1 else 'done "archived"\n'

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("GLIDEPATH_FAKE_ANSWERS", json.dumps({"risk": 0.1, "step_done": 0.0}))
    async with client(decider="fake") as (ws, s):
        s.cfg.planner, s.cfg.direct_steps = "lines", False  # the planner writes the press

        async def show(els, dy):
            nonlocal seq
            seq += 1
            await ws.send(frame(seq=seq, color="black" if seq % 2 else "white"))
            await send(ws, "media.frame.meta", seq=seq, display=7)
            els = [dict(e, y=e["y"] + dy) for e in page(*(("button", name, None) for name in els))]
            await send(ws, "ax.elements", **{**payload(*els, seq=seq), "table": f"t{seq}"})

        await show(names, 0)
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text=request)
        async with asyncio.timeout(20):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        moved = c["line"].startswith("press #") and not any(line.startswith("press #") for line in ran)
                        ran.append(c["line"])
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=not moved) | (
                            {"error": "stale_target"} if moved else {}
                        )
                        await send(ws, "computer.command.results", results=[result])
                        await show(after, 7)
                elif kind == "confirm.request":
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                elif kind == "error" or kind == "task.updated" and data.get("state") in ("done", "failed", "stopped"):
                    return [line for line in ran if line.startswith("press")], prompts


@pytest.mark.parametrize(
    "request_, names, after, pressed",
    [
        # The very same control, two places further up: pressed where it is now.
        (
            "archive report 48",
            ["Close", "Archive report 48", "Next"],
            ["Archive report 48", "Next"],
            ["press #2", "press #1"],
        ),
        ("archive report 48", ["Close", "Archive report 48"], ["Archive report 49", "Next"], ["press #2"]),  # gone
        ("show the details", ["Close", "Details"], ["Details", "Details"], ["press #2"]),  # which of the two?
        (
            "delete the draft",
            ["Close", "Delete the draft"],
            ["Delete the draft", "Close"],
            ["press #2"],
        ),  # weighed again
    ],
)
def test_a_control_that_moved_is_pressed_where_it_is_now(monkeypatch, request_, names, after, pressed):
    ran, prompts = asyncio.run(gliding_session(monkeypatch, request_, names, after))
    assert ran == pressed
