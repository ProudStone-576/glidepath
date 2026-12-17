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

from glidepath.server.dispatch import FOCUS_REPORT_LAG_S
from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send


async def report_focus(ws, after_cmd, role, title):
    await send(
        ws,
        "client.state",
        held=[],
        pointer={"x": 1, "y": 1},
        ax_focus={"role": role, "title": title, "after_cmd": after_cmd},
    )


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


def scenario(monkeypatch, role, title, report=True):
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [["press tab", "press enter", 'done "pressed"']], [])

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await report_focus(ws, None, "document", "Text editor")  # this client reports focus

            async def on_line(c):
                if report and c["line"] == "press tab":
                    # The client's report after the Tab: sent once it can count.
                    await asyncio.sleep(FOCUS_REPORT_LAG_S + 0.1)
                    await report_focus(ws, c["cmd_id"], role, title)

            await send(ws, "input.text.append", text="press tab then enter")
            return await run_until_done_or_asked(ws, on_line)

    return asyncio.run(run())


def test_a_fresh_focus_report_lets_return_run_without_asking(monkeypatch):
    lines, asked = scenario(monkeypatch, "field", "Search")
    assert asked == []
    assert lines[:2] == ["press tab", "press enter"]


def test_a_report_naming_a_delete_button_still_asks(monkeypatch):
    lines, asked = scenario(monkeypatch, "button", "Delete selected")
    assert len(asked) == 1 and "Delete selected" in asked[0], asked
    assert "press enter" not in lines


def test_no_fresh_report_still_asks(monkeypatch):
    lines, asked = scenario(monkeypatch, "field", "Search", report=False)
    assert len(asked) == 1 and "the focused element is unknown" in asked[0], asked
    assert "press enter" not in lines
