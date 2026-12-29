"""A step the client refused before any input: the task is not done because
the model says so, and the screen is not waited for as if something had run.
Both measured on a Windows desktop (benchmarks/desktop, 23 Dec 2026): an
approved click refused with `context_changed` was followed by "done"."""

import asyncio
import json
import time

import pytest
from test_background_recovery import planner
from test_brain import make

from brain_host import as_brain_host
from glidepath.act.executor import ExecResult
from glidepath.decide.fake import FakeDecider
from glidepath.failures import POLICIES, classify, nothing_ran
from glidepath.tasks.routines import _valid_goal
from test_server import ack, client, send

REFUSED = "context_changed: another window is in front"


@pytest.mark.parametrize("error", ["stale_target", REFUSED, "off_target_window: x", "relay is not installed"])
def test_a_refusal_before_any_input_ran_nothing(error):
    assert nothing_ran(error) and POLICIES[classify(error, None, "drive")].retry


@pytest.mark.parametrize("error", [None, "", "input failed", "not_in_front: started", "interrupted: user input"])
def test_anything_else_may_have_run(error):
    assert not nothing_ran(error)


def refusing(brain, lines):
    """The client refuses each of `lines` once, before any input."""
    real = brain.executor.execute

    async def execute(cmd, frame):
        if cmd.raw in lines:
            lines.remove(cmd.raw)
            return ExecResult(cmd, error=REFUSED)
        return await real(cmd, frame)

    brain.executor.execute = execute


def brain_of(scripts, **cfg):
    decider = FakeDecider({"risk": 0, "step_done": 0.95})  # the pixel judge alone would pass it
    brain, provider, backend, _ = make(scripts, decider=decider, early_done_threshold=None, **cfg)
    brain.cfg.dry_run = False
    brain.stops_on_refused_line = False  # as in a session: a refused line is told to the planner
    return brain, provider


def test_done_after_a_step_that_did_not_run_is_asked_again():
    scripts = ["press f5\n", 'done "ok"\n', "press f5\n", 'done "ok"\n']
    brain, provider = brain_of(scripts, app_response_timeout_s=0.05, max_turns=5)
    refusing(brain, ["press f5"])
    result = asyncio.run(brain.run("reload the page"))
    assert result.status == "done" and result.turns == 4
    assert f"your last action did not run: press f5 ({REFUSED})" in provider.calls[2]["messages"][1].content
    # Said once: the done after a press that ran is taken.
    assert brain._undone is None


def test_a_done_the_model_stands_by_is_taken():
    # The step turned out not to be needed: one question, not a loop.
    done = 'done "it was new already"\n'
    brain, provider = brain_of(["press f5\n", done, done], app_response_timeout_s=0.05)
    refusing(brain, ["press f5"])
    result = asyncio.run(brain.run("reload the page"))
    assert result.status == "done" and result.turns == 3


def test_with_no_turn_left_it_is_not_called_done():
    brain, provider = brain_of(["press f5\n", 'done "ok"\n'], app_response_timeout_s=0.05, max_turns=2)
    refusing(brain, ["press f5"])
    result = asyncio.run(brain.run("reload the page"))
    assert result.status == "unverified" and "did not run" in result.error


def test_the_screen_is_not_waited_for_when_nothing_was_sent():
    brain, provider = brain_of(["press f5\n", 'done "ok"\n', 'done "ok"\n'], app_response_timeout_s=5.0)
    refusing(brain, ["press f5"])
    start = time.monotonic()
    assert asyncio.run(brain.run("reload the page")).status == "done"
    assert time.monotonic() - start < 3.0


@pytest.mark.parametrize("used", [True, False])
def test_an_app_that_was_opened_and_used_may_give_way_to_the_next(used):
    """Open Documents, open a file from it: the file's app in front is right.
    Without a step in it, another app in front still refuses done."""
    scripts = ['open "Paint"\n', "press tab\n" if used else "wait 1\n", 'done "ok"\n']
    brain, provider = brain_of(scripts, app_response_timeout_s=0.05, max_turns=3)
    brain.frontmost_app = lambda: "Paint" if len(provider.calls) < 3 else "Photos"
    result = asyncio.run(brain.run("open Paint, then the picture in it"))
    assert result.status == ("done" if used else "unverified")


@pytest.mark.parametrize(
    "request_, plain", [("open the error codes in this manual", True), ("show the source code", True)]
)
def test_a_code_that_is_no_secret_can_be_part_of_a_routine(request_, plain):
    assert _valid_goal(request_, "Edge") is plain


@pytest.mark.parametrize("request_", ["type the code", "open the one-time codes", "enter my error code and password"])
def test_a_secret_code_still_cannot(request_):
    assert not _valid_goal(request_, "Edge")


def test_dismissing_a_task_while_it_holds_the_mouse_does_not_stall_the_session(monkeypatch):
    """The stop runs where the client's answers are read, so it waited 3 s for
    one it could not see. The way back and the release still go out."""
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [["move 10 10", "hold mouse", "move 20 20", "wait 5000"]], [])

    async def run():
        lines, start = [], None
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="draw a line")
            async with asyncio.timeout(10):
                while True:
                    e = json.loads(await ws.recv())
                    if e["type"] == "computer.commands":
                        for c in e["data"]["cmds"]:
                            if start is not None:
                                lines.append(c["line"])
                            elif c["line"] == "wait 5000":
                                start = time.monotonic()
                                await send(ws, "task.dismiss", task_id=s.current)
                            else:
                                if c["line"] == "hold mouse":
                                    await send(ws, "client.state", held=["mouse_left"])
                                await ack(ws, c)
                    elif e["type"] == "computer.label.updated" and e["data"]["label"] == "Paused":
                        return lines, time.monotonic() - start

    lines, seconds = asyncio.run(run())
    assert lines == ["move 10 10", "release mouse"] and seconds < 1.5
