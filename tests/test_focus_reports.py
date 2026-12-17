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
import json
import time

from glidepath.server.dispatch import FOCUS_REPORT_LAG_S, FOCUS_SETTLED_MS
from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send


async def report_focus(ws, after_cmd, role, title, settled_ms=None):
    focus = {"role": role, "title": title, "after_cmd": after_cmd}
    if settled_ms is not None:
        focus["settled_ms"] = settled_ms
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
