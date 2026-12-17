"""One "yes" to a low-stakes prompt (the focus is unknown, no risk score)
covers the same kind of line in the same app for the rest of the task.
Sends, deletes, closes and Run ask every time, and a new task asks again."""

import asyncio
import json

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send


def run(monkeypatch, tasks):
    """Runs each (text, turns) task in one session, approving every prompt.
    Returns the prompts asked per task."""
    as_brain_host(monkeypatch, "windows")
    turns = [t for _, ts in tasks for t in ts]
    planner(monkeypatch, turns, [])

    async def go():
        asked_per_task = []
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            for text, _ in tasks:
                asked = []
                await send(ws, "input.text.append", text=text)
                async with asyncio.timeout(15):
                    while True:
                        event = json.loads(await ws.recv())
                        kind, data = event["type"], event["data"]
                        if kind == "computer.commands":
                            for c in data["cmds"]:
                                await ack(ws, c)
                        elif kind == "confirm.request":
                            asked.append(data["summary"])
                            await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                        elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                            break
                asked_per_task.append(asked)
        return asked_per_task

    return asyncio.run(go())


def test_one_yes_to_an_unknown_focus_covers_the_rest_of_the_task(monkeypatch):
    # No focus reports: each Return asks "the focused element is unknown".
    [asked] = run(monkeypatch, [("fill the form", [["press enter"], ["press enter"], ["press enter", 'done "ok"']])])
    assert len(asked) == 1, asked


def test_a_new_task_asks_again(monkeypatch):
    asked = run(
        monkeypatch,
        [("first", [["press enter", 'done "ok"']]), ("second", [["press enter", 'done "ok"']])],
    )
    assert [len(a) for a in asked] == [1, 1], asked


def test_a_send_asks_every_time(monkeypatch):
    [asked] = run(monkeypatch, [("send both", [["press control+enter"], ["press control+enter", 'done "ok"']])])
    assert len(asked) == 2, asked
