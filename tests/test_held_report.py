"""What a client reports as held (`client.state` `held`) names the mouse
button `mouse_left` and, on Windows and Linux, keys such as `ctrl`. The
brain's executor lets go of all of it when a run ends, so it must know them
(found by benchmarks/suite100 takeover-02)."""

import asyncio
import json

from brain_host import as_brain_host
from glidepath.act.events import release_all
from glidepath.server.dispatch import reported_held_state
from test_background_recovery import planner
from test_server import ack, client, send


def test_the_mouse_button_is_a_button_and_keys_get_their_own_names():
    held = reported_held_state(["ctrl", "mouse_left", "shift", "no such key"])
    assert held.keys == ["control", "shift"] and held.button == "left"
    assert [e.kind for e in release_all(held)] == ["mouse_up", "key_up", "key_up"]
    assert reported_held_state(None).describe() == reported_held_state("ctrl").describe() == "none"


def test_the_users_own_click_while_the_agent_holds_the_mouse_stops_the_task_cleanly(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [["move 10 10", "hold mouse", "move 20 20"]], [])

    async def run():
        errors, after = [], []
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="draw a line")
            clicked = None
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            if clicked:
                                after.append(c["line"])
                            if c["line"] == "move 20 20":  # not run: the user clicked, the client let go
                                clicked = asyncio.get_running_loop().time()
                                nack = dict(scope="user-input", cmd_ids=[c["cmd_id"]], released=["mouse_left"])
                                await send(ws, "computer.input.nack", **nack)
                                continue
                            if c["line"] == "hold mouse":
                                await send(ws, "client.state", held=["mouse_left"])
                            await ack(ws, c)
                    elif kind == "error":
                        errors.append(data["message"])
                    elif kind == "computer.label.updated" and data["label"] == "Paused":
                        return errors, after, asyncio.get_running_loop().time() - clicked

    errors, after, seconds = asyncio.run(run())
    assert errors == []
    # The pointer is the user's now: no move back, and no 3 s wait for one.
    assert after == [] and seconds < 1.5
