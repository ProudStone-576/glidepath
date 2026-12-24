"""An `open` of something the task already opened is not run again: each
open makes one more window or tab, so the screen changes and the repeat
guard cannot catch it. The model is told the app is open."""

import asyncio
import json

from brain_host import as_brain_host
from test_background_recovery import planner
from test_server import ack, client, send


def run_task(monkeypatch, turns, text="open notepad and write a list"):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, turns, seen)

    async def run():
        sent = []
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text=text)
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c["line"])
                            await ack(ws, c)
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                        return sent

    return asyncio.run(run()), seen


def test_a_second_open_of_the_same_app_is_not_sent(monkeypatch):
    sent, seen = run_task(
        monkeypatch,
        [['open "Notepad"'], ['open "notepad"', 'type "milk"', 'done "wrote it"']],
    )
    assert sent == ['open "Notepad"', 'type "milk"', 'done "wrote it"']
    assert len(seen) == 2


def test_the_model_is_told_the_app_is_already_open(monkeypatch):
    sent, seen = run_task(
        monkeypatch,
        [['open "Notepad"'], ['open "Notepad"'], ['done "ok"']],
    )
    assert sent.count('open "Notepad"') == 1
    assert "already opened in this task" in seen[2][1]


def test_a_different_app_still_opens(monkeypatch):
    sent, _ = run_task(
        monkeypatch,
        [['open "Notepad"'], ['open "Calculator"', 'done "ok"']],
    )
    assert sent[:2] == ['open "Notepad"', 'open "Calculator"']


def test_a_line_that_was_never_sent_is_never_reported():
    # A skipped reopen has no command id; the brain may still stamp it with
    # the screen's response later. Re-sending clocks used to raise KeyError.
    from types import SimpleNamespace

    from glidepath.clock import ActionTiming
    from glidepath.server.dispatch import SessionBrain

    sent = []

    async def report(t):
        sent.append(t.extra["cmd_id"])

    skipped = ActionTiming(1, 1, 'open "Notepad"', 0.0, 0.0, 0.0, 0.0, 0.0)
    skipped.app_response_t = 1.0
    ran = ActionTiming(1, 2, 'type "milk"', 0.0, 0.0, 0.0, 0.0, 0.0)
    ran.app_response_t = 1.0
    ran.extra["cmd_id"] = "c_000000000002"
    brain = SimpleNamespace(timings=[skipped, ran], report=report)
    asyncio.run(SessionBrain.report_updates(brain))
    assert sent == ["c_000000000002"]


def drive(monkeypatch, turns, front_after_open, ready=True):
    """The lines sent in Drive mode, where the client reports the app in front."""
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, turns, [])

    async def run():
        sent = []
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="write milk in notepad")
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c["line"])
                            await send(ws, "client.state", frontmost_app=front_after_open)
                            seen = dict(observed=dict(opened_app="notepad", ready=ready))
                            extra = seen if c["line"].startswith("open") else {}
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=True, error="", **extra)
                            await send(ws, "computer.command.results", results=[row])
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                        return sent

    return asyncio.run(run())


def two_windows(monkeypatch, fronts):
    """`open "list"` twice, with the token of the window in front after each command."""
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [['open "list"'], ['open "list"'], ['say "ok?"']], [])

    async def run():
        sent = []
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="write milk on the list")
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c["line"])
                            seen = dict(opened_app="notepad", ready=True, front="w1")
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=True, error="", observed=seen)
                            await send(ws, "computer.command.results", results=[row])
                            await send(
                                ws,
                                "client.state",
                                frontmost_app="notepad",
                                front=fronts.pop(0) if len(fronts) > 1 else fronts[0],
                            )
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                        return sent

    return asyncio.run(run())


def test_another_window_of_the_same_app_is_not_the_one_that_was_opened(monkeypatch):
    """Two Notepad windows: the skipped `open` left the user's own in front, and the text went there."""
    assert two_windows(monkeypatch, ["w2", "w1"]).count('open "list"') == 2


def test_the_same_window_is_not_opened_twice(monkeypatch):
    assert two_windows(monkeypatch, ["w1", "w1"]).count('open "list"') == 1


REOPENS = [['open "Notepad"'], ['open "Notepad"'], ['say "ok?"']]


def test_an_app_that_was_closed_can_be_opened_again(monkeypatch):
    # Refused with "it is open" until the turns ran out (benchmarks/suite100 ui-change-05).
    assert drive(monkeypatch, REOPENS, "msedge").count('open "Notepad"') == 2


def test_an_app_in_front_or_still_starting_is_not_opened_again(monkeypatch):
    assert drive(monkeypatch, REOPENS, "notepad").count('open "Notepad"') == 1
    assert drive(monkeypatch, REOPENS, "msedge", ready=False).count('open "Notepad"') == 1
