"""`open "X"` with no installed app named X launched nothing: the planner is
told and tries another way (a web app's address, the window already on
screen), in every mode, within MAX_RECOVERIES. Measured on Windows (Relay
benchmark, 19 Dec 2026): `open "Relay"` for a web app in front ended the run."""

import asyncio

import pytest
from test_background_recovery import planner, refuse

from test_server import ack, client, frame, send, until

from brain_host import as_brain_host
from glidepath.server.dispatch import NOT_INSTALLED_HINT, recoverable


@pytest.mark.parametrize("mode", ["background", "drive", "dry-run"])
def test_an_app_that_is_not_installed_is_recoverable_in_every_mode(mode):
    assert recoverable("relay is not installed", mode) == NOT_INSTALLED_HINT
    assert recoverable("uia: act: Unspecified error (0x80004005)", "drive") is None


def test_the_planner_hears_it_and_goes_on(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [['open "Relay"'], ["press tab", 'done "moved on"']], seen)

    async def run():
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="say hi to the team in Relay")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            assert first["line"] == 'open "Relay"'
            await refuse(ws, first, "relay is not installed")
            second = (await until(ws, "computer.commands"))["cmds"][0]
            assert second["line"] == "press tab"
            await ack(ws, second)

    asyncio.run(run())
    assert 'open "Relay" did not run (relay is not installed): no installed app' in seen[1][1]


async def opened(ws, c, ready):
    observed = dict(via="shell", opened_app="notepad", ready=ready, ms=8000)
    await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True, observed=observed)])


def test_nothing_is_typed_when_the_opened_app_is_not_in_front(monkeypatch):
    """Measured on a Windows desktop: Notepad started behind Paint, and the
    text and Ctrl+S that followed `open` went to Paint."""
    as_brain_host(monkeypatch, "windows")
    seen = []
    script = [['open "notepad"', 'type "milk"', "press ctrl+s"], ['open "notepad"', 'type "milk"', 'done "typed"']]
    planner(monkeypatch, script, seen)

    async def run():
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="write milk in notepad and save it as a file")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            assert first["line"] == 'open "notepad"'
            await opened(ws, first, ready=False)
            await ws.send(frame(18, "gray"))
            again = (await until(ws, "computer.commands"))["cmds"][0]
            assert again["line"] == 'open "notepad"', "not the text: it would go to the app in front"
            await opened(ws, again, ready=True)
            assert (await until(ws, "computer.commands"))["cmds"][0]["line"] == 'type "milk"'

    asyncio.run(run())
    assert "its window did not come to the front in time" in seen[1][1]


def test_an_instant_open_that_did_not_come_forward_is_not_done(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    seen = []
    planner(monkeypatch, [["wait 100"]], seen)

    async def run():
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="open notepad")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            assert first["line"] == 'open "notepad"'
            await opened(ws, first, ready=False)
            await ws.send(frame(18, "gray"))
            await until(ws, "computer.commands")  # the model looks and goes on

    asyncio.run(run())
    assert len(seen) == 1 and "not_in_front" in seen[0][1]
