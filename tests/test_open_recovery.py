"""`open "X"` with no installed app named X launched nothing: the planner is
told and tries another way (a web app's address, the window already on
screen), in every mode, within MAX_RECOVERIES. Measured on Windows (Relay
benchmark, 19 Dec 2026): `open "Relay"` for a web app in front ended the run."""

import asyncio

import pytest
from test_background_recovery import planner, refuse

from test_server import ack, client, send, until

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
