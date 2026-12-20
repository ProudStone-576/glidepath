"""Return or spaced text with unknown keyboard focus asks the user, unless a
client that reports focus (client.state `ax_focus`, the Windows client) names
it in time.

The gate itself does not change: a line that would ask only because nothing
names the focus waits up to FOCUS_WAIT_S for a report newer than the lines
that moved focus, and is checked again against the element it names. A
report of a Send or Delete button still asks; no report still asks.

No TCP, model or OS input: real WebSocket frames against a fake planner.
"""

import asyncio

import pytest
import json
import time

from glidepath.server.dispatch import FOCUS_REPORT_LAG_S, FOCUS_SETTLED_MS
from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send


async def report_focus(ws, after_cmd, role, title, settled_ms=None, editable=None):
    focus = {"role": role, "title": title, "after_cmd": after_cmd}
    if settled_ms is not None:
        focus["settled_ms"] = settled_ms
    if editable is not None:
        focus["editable"] = editable
    await send(ws, "client.state", held=[], pointer={"x": 1, "y": 1}, ax_focus=focus)


async def run_until_done_or_asked(ws, on_line):
    """Acks each command (calling on_line first); returns the lines run and
    the confirmation summaries asked, declining each."""
    lines, asked = [], []
    async with asyncio.timeout(10):
        while True:
            event = json.loads(await ws.recv())
            kind, data = event["type"], event["data"]
            if kind == "computer.commands":
                for c in data["cmds"]:
                    lines.append(c["line"])
                    await ack(ws, c)
                    await on_line(c)
            elif kind == "confirm.request":
                asked.append(data["summary"])
                await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
            elif kind == "task.updated" and data.get("state") in ("done", "stopped"):
                return lines, asked


def scenario(monkeypatch, role, title, report=True, settled_ms=None):
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [["press tab", "press enter", 'done "pressed"']], [])

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await report_focus(ws, None, "document", "Text editor")  # this client reports focus

            sent = {}

            async def on_line(c):
                sent[c["line"]] = time.monotonic()
                if report and c["line"] == "press tab":
                    if settled_ms is None:
                        # An unpolled report counts once FOCUS_REPORT_LAG_S has passed.
                        await asyncio.sleep(FOCUS_REPORT_LAG_S + 0.1)
                    await report_focus(ws, c["cmd_id"], role, title, settled_ms)

            await send(ws, "input.text.append", text="press tab then enter")
            lines, asked = await run_until_done_or_asked(ws, on_line)
            return lines, asked, sent.get("press enter", 0) - sent.get("press tab", 0)

    return asyncio.run(run())


def test_a_fresh_focus_report_lets_return_run_without_asking(monkeypatch):
    lines, asked, _ = scenario(monkeypatch, "field", "Search")
    assert asked == []
    assert lines[:2] == ["press tab", "press enter"]


def test_a_settled_report_counts_at_once(monkeypatch):
    # The client polled focus until it held still for FOCUS_SETTLED_MS: no
    # FOCUS_REPORT_LAG_S wait.
    lines, asked, took = scenario(monkeypatch, "field", "Search", settled_ms=FOCUS_SETTLED_MS)
    assert asked == [] and lines[:2] == ["press tab", "press enter"]
    assert took < 0.5, took  # Tab acked -> Return sent (Windows clock ticks are ~16 ms)


def test_an_unsettled_report_does_not_count_early(monkeypatch):
    lines, asked, _ = scenario(monkeypatch, "field", "Search", settled_ms=FOCUS_SETTLED_MS - 1)
    assert len(asked) == 1 and "the focused element is unknown" in asked[0], asked


def test_a_report_naming_a_delete_button_still_asks(monkeypatch):
    for settled_ms in (None, FOCUS_SETTLED_MS):
        lines, asked, _ = scenario(monkeypatch, "button", "Delete selected", settled_ms=settled_ms)
        assert len(asked) == 1 and "Delete selected" in asked[0], asked
        assert "press enter" not in lines


def test_no_fresh_report_still_asks(monkeypatch):
    lines, asked, _ = scenario(monkeypatch, "field", "Search", report=False)
    assert len(asked) == 1 and "the focused element is unknown" in asked[0], asked
    assert "press enter" not in lines


def instant_search(monkeypatch, role, title):
    """'open chrome and search for kites' runs as an instant plan; after
    Ctrl+L the client reports `role`/`title` as the focus. Returns the lines
    run and what the planner was sent."""
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [['done "picked a profile"']], seen)

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await report_focus(ws, None, "document", "Text editor")  # this client reports focus

            async def on_line(c):
                if c["line"] != 'open "chrome"':  # as the client does: a settled report after each line
                    await report_focus(ws, c["cmd_id"], role, title, FOCUS_SETTLED_MS)

            await send(ws, "input.text.append", text="open chrome and search for kites")
            lines, _ = await run_until_done_or_asked(ws, on_line)
            await asyncio.sleep(0.2)  # a hand-over to the planner starts after the instant task ends
            if s.job is not None and not s.job.done():
                lines += (await run_until_done_or_asked(ws, on_line))[0]
            return lines

    return asyncio.run(run()), seen


def test_an_instant_search_types_into_the_address_bar(monkeypatch):
    lines, seen = instant_search(monkeypatch, "field", "Address and search bar")
    assert lines == ['open "chrome"', "press control+l", 'type "kites"', "press enter"]
    assert seen == []  # no model


def test_an_instant_plan_never_types_into_something_that_is_not_a_text_field(monkeypatch):
    # Chrome opened on its profile picker, a web page: after Ctrl+L the focus
    # is on a profile, or on the page itself (a document).
    for role in ("row", "document"):
        lines, seen = instant_search(monkeypatch, role, "Who's using Chrome?")
        assert 'type "kites"' not in lines and "press enter" not in lines, role
        assert lines[-1] == 'done "picked a profile"'  # the planner took over
        assert len(seen) == 1 and f'Then type "kites" failed: not_a_text_field: the focus is a {role}' in seen[0][1]


def instant_type_into_document(monkeypatch, editable):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [['say "Click a text field first."']], seen)

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await report_focus(ws, None, "document", "Text editor", editable=editable)

            async def on_line(c):
                await report_focus(ws, c["cmd_id"], "document", "Text editor", FOCUS_SETTLED_MS, editable)

            await send(ws, "input.text.append", text="open notepad and type hello")
            lines = (await run_until_done_or_asked(ws, on_line))[0]
            await asyncio.sleep(0.2)  # a hand-over to the planner starts after the instant task ends
            if s.job is not None and not s.job.done():
                lines += (await run_until_done_or_asked(ws, on_line))[0]
            return lines

    return asyncio.run(run()), seen


@pytest.mark.parametrize("editable", [None, True])
def test_an_instant_plan_types_into_a_document_editor(monkeypatch, editable):
    # Unknown (a client without the field, or no ValuePattern) keeps accepting a document.
    lines, seen = instant_type_into_document(monkeypatch, editable)
    assert lines == ['open "notepad"', 'type "hello"']
    assert seen == []


def test_an_instant_plan_never_types_into_a_document_the_client_reports_read_only(monkeypatch):
    """A web page itself, or a read-only document (offline suite safe-05:
    `type hello` with a page focused typed into it and reported done)."""
    lines, seen = instant_type_into_document(monkeypatch, False)
    assert 'type "hello"' not in lines
    assert len(seen) == 1 and "not_a_text_field: the focus is a read-only document" in seen[0][1]
