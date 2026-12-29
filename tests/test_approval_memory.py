"""One "yes" to a low-stakes prompt (the focus is unknown, no risk score)
covers the same kind of line in the same window for the rest of the task
(safety/authority.py). Sends, deletes, closes, Run and commits ask every
time, and a new task asks again. Without a known window nothing is
remembered, and another window in front drops every yes: a yes in a browser
must not cover a Return in a chat app (the WhatsApp incident, 18 Dec 2026)."""

import asyncio
import json
import time
from types import SimpleNamespace as Of

import pytest

from brain_host import as_brain_host
from test_background_recovery import planner
from test_elements import payload
from test_server import ack, client, frame, send

from glidepath.commands import parse_line
from glidepath.providers.fake import FakeProvider
from glidepath.server.dispatch import SessionBrain


def run(monkeypatch, tasks, front="Notepad"):
    """Runs each (text, turns) task in one session, approving every prompt,
    with `front` reported as the frontmost app (None: unknown).
    Returns the prompts asked per task."""
    as_brain_host(monkeypatch, "windows")
    turns = [t for _, ts in tasks for t in ts]
    planner(monkeypatch, turns, [])

    async def go():
        asked_per_task = []
        async with client("background", platform="windows") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            if front:
                await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, frontmost_app=front)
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


def test_without_a_known_app_every_prompt_asks(monkeypatch):
    # Whole screen: the frontmost app is not reported, so one yes cannot be
    # tied to an app. Each Space or Return asks again. (Three identical lines
    # with nothing changing would trip the repeat guard, hence two keys.)
    # Remembered, the two kinds would ask twice in all.
    turns = [["press enter"], ["press space"], ["press enter", 'done "ok"']]
    [asked] = run(monkeypatch, [("fill the form", turns)], front=None)
    assert len(asked) >= 3, asked
    assert sum(a.startswith("press enter") for a in asked) >= 2, asked


def test_a_new_task_asks_again(monkeypatch):
    asked = run(
        monkeypatch,
        [("first", [["press enter", 'done "ok"']]), ("second", [["press enter", 'done "ok"']])],
    )
    assert [len(a) for a in asked] == [1, 1], asked


def test_a_send_asks_every_time(monkeypatch):
    [asked] = run(monkeypatch, [("send both", [["press control+enter"], ["press control+enter", 'done "ok"']])])
    assert len(asked) == 2, asked


def run_windows(monkeypatch, turns, fronts):
    """One task, approving every prompt. `fronts[i]` is the opaque window
    token the client reports after the i-th command ran (the first before
    the task). Returns (prompts, every command sent to the client)."""
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, turns, [])

    async def go():
        asked, sent = [], []
        state = dict(held=[], pointer={"x": 0, "y": 0})
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "client.state", **state, front=fronts[0])
            await send(ws, "input.text.append", text="fill the form")
            async with asyncio.timeout(15):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c)
                            front = fronts[min(len(sent), len(fronts) - 1)]
                            await send(ws, "client.state", **state, front=front)
                            await ack(ws, c)
                    elif kind == "confirm.request":
                        asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                        break
        return asked, sent

    return asyncio.run(go())


THREE_KEYS = [["press enter"], ["press space"], ["press enter", 'done "ok"']]


def test_a_yes_covers_the_same_window_only(monkeypatch):
    asked, _ = run_windows(monkeypatch, THREE_KEYS, ["w1"])
    assert len(asked) == 1, asked


def test_another_window_in_front_drops_the_yes(monkeypatch):
    # The incident: a yes for Return in the browser covered Return in the
    # chat app the model switched to. Now the chat window asks again.
    asked, _ = run_windows(monkeypatch, THREE_KEYS, ["browser", "chat"])
    assert len(asked) == 2, asked


def test_approved_lines_carry_the_window_they_were_approved_in(monkeypatch):
    _, sent = run_windows(
        monkeypatch, [["press left", "press left", "press tab"], ["press left", "press enter", 'done "ok"']], ["w1"]
    )
    by_line = {c["line"]: c for c in sent}
    assert by_line["press tab"]["expect"] == {"front": "w1"}  # a caret key before it changes no window
    assert by_line["press enter"]["expect"] == {"front": "w1"}


def test_text_right_after_an_open_goes_only_to_the_window_it_brought_up(monkeypatch):
    lines = ["press ctrl+end", "press return", 'type "milk"', "press ctrl+s", "press left"]
    turns = [['open "Notepad"', *lines, 'done "ok"']]
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, turns, [])

    async def go():
        sent = {}
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front="desk")
            await send(ws, "input.text.append", text="put milk on the list")
            async with asyncio.timeout(10):
                while len(sent) < 6:
                    event = json.loads(await ws.recv())
                    if event["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=event["data"]["confirm_id"], approved=True)
                    if event["type"] == "computer.commands":
                        for c in event["data"]["cmds"]:
                            sent[c["line"]] = c.get("expect", {}).get("front")
                            seen = dict(opened_app="Notepad", ready=True, front="note")
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=True, error="", observed=seen)
                            await send(ws, "computer.command.results", results=[row])
        return sent

    sent = asyncio.run(go())
    assert sent['open "Notepad"'] is None
    assert {sent[x] for x in lines[:4]} == {"note"}, sent
    assert sent["press left"] is None  # ctrl+s may have opened a box


@pytest.mark.parametrize("line", ["press left", "press enter"])  # without and with a question to the user
def test_the_first_line_goes_only_to_the_window_the_planner_was_shown(monkeypatch, line):
    """Another window comes up while the model is answering. Its answer is about the old one."""
    as_brain_host(monkeypatch, "windows")
    prompts, sent, holding = [], [], asyncio.Event()

    class Slow(FakeProvider):
        async def stream(self, messages, *a, **kw):
            if messages[0].content.startswith("You plan how to check"):
                return
            prompts.append(messages[-1].content)
            if len(prompts) > 1:
                yield 'say "Which window do you mean?"\n'
                return
            holding.set()
            await asyncio.sleep(0.4)
            yield line + "\n"
            yield 'type "secret"\n'

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Slow())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")  # a task's start checks that one is set
    state = dict(held=[], pointer={"x": 0, "y": 0})

    async def go():
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "client.state", **state, front="w1")
            await send(ws, "input.text.append", text="fill the form")
            await asyncio.wait_for(holding.wait(), 5)
            await asyncio.sleep(0.2)
            await send(ws, "client.state", **state, front="w2")
            async with asyncio.timeout(10):
                while len(prompts) < 2:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c)
                            # As the client does: nothing is posted into a window that was not expected.
                            late = c.get("expect", {}).get("front") not in (None, "w2")
                            error = "context_changed: another window is in front" if late else ""
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=not late, error=error)
                            await send(ws, "computer.command.results", results=[row])
                            await ws.send(frame(seq=30 + len(sent)))
                    elif kind == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)

    asyncio.run(go())
    assert [c["line"] for c in sent] == [line], sent
    assert sent[0]["expect"]["front"] == "w1"
    if line == "press left":
        assert "another window came to the front" in prompts[1]


def in_two_notes(monkeypatch, request, turns, titles, program="Notepad", says_back=True):
    """`titles[i]`: the note in front once i lines ran; `open "heron"` brings heron back.
    `says_back`: the client's state says that heron is in front again (it comes after the picture).
    Returns the lines run, each with the note it ran in, and the questions."""
    as_brain_host(monkeypatch, "windows")
    ran, asked, seq, turns = [], [], 40, list(turns)

    class Planner(FakeProvider):
        async def stream(self, messages, *a, **kw):
            if not messages[-1].content.startswith("You plan how to check"):
                for line in turns.pop(0) if turns else ['done "ok"']:
                    yield line + "\n"

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")  # a task's start checks that one is set

    async def go():
        async with client("drive", platform="windows", drive_consent=True, capabilities=["ax.elements"]) as (ws, s):
            s.cfg.provider, s.cfg.direct_steps = "openrouter:test/planner", False

            async def show(name):
                nonlocal seq
                seq += 1
                seen = dict(held=[], pointer={"x": 0, "y": 0}, front=name, frontmost_app="Notepad")
                if says_back or not ran or name != "heron":
                    await send(ws, "client.state", **seen)
                await ws.send(frame(seq=seq, color="black" if seq % 2 else "white"))
                await send(ws, "media.frame.meta", seq=seq, display=7)
                note = dict(n=1, role="field", title="Text Editor", value="To do:", x=10, y=10, w=80, h=70)
                await send(
                    ws, "ax.elements", **payload(note, seq=seq, table=f"t{seq}"), window=f"{name}.txt - {program}"
                )

            front = titles[0]
            await show(front)
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text=request)
            async with asyncio.timeout(20):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            if c.get("expect", {}).get("front", front) != front:
                                why = "context_changed: another window is in front"
                                row = dict(cmd_id=c["cmd_id"], at=1, ok=False, error=why)
                                await send(ws, "computer.command.results", results=[row])
                                await show(front)
                                continue
                            ran.append((c["line"], front))
                            back = c["line"].startswith('open "heron')
                            front = "heron" if back and len(ran) > 1 else (titles[len(ran) :] or [front])[0]
                            seen = dict(opened_app="Notepad", ready=True, front="heron") if back else {}
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=True, error="", observed=seen)
                            await send(ws, "computer.command.results", results=[row])
                            await show(front)
                    elif kind == "confirm.request":
                        asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif kind == "task.updated" and data.get("state") in ("done", "stopped", "failed"):
                        return

    asyncio.run(go())
    return ran, asked


def test_nothing_is_written_in_another_note_than_the_one_the_user_named(monkeypatch):
    """Measured with qwen3-vl:4b on Windows: the user looked at another note
    between two answers; the lines went into that one, and were saved there."""
    write = ["press #1", "press ctrl+end", 'type "milk"', "press ctrl+s"]
    turns = [['open "heron.txt"'], write, write, ['done "saved"']]
    request = "in the note heron, add the line milk, and save it"
    ran, _ = in_two_notes(monkeypatch, request, turns, ["heron", "birch"])
    assert ran[1] == ('open "heron"', "birch"), ran  # by itself, before anything else
    assert [line for line, _ in ran[2:]] == [*write, 'done "saved"'] and {note for _, note in ran[2:]} == {"heron"}, ran


def test_the_note_brought_back_is_the_one_in_front_before_the_client_says_so(monkeypatch):
    """Measured on Windows: the client reports the window in front just after the
    picture. The lines of the next answer were held to the other note, refused,
    and `open` was "open already", ten turns long."""
    write = ["press ctrl+end", 'type "milk"', "press ctrl+s"]
    turns = [['open "heron"', "press ctrl+end"], write, ['open "heron"', *write], ['done "saved"']]
    request = "in the note heron, add the line milk, and save it"
    ran, _ = in_two_notes(monkeypatch, request, turns, ["heron", "heron", "birch"], says_back=False)
    assert ran[2:] == [('open "heron"', "birch"), *((line, "heron") for line in (*write, 'done "saved"'))], ran


def test_a_note_the_planner_brought_back_itself_is_not_left_again(monkeypatch):
    write = ['open "heron"', "press ctrl+end", 'type "milk"', "press ctrl+s"]
    turns = [['open "heron"', "press ctrl+end"], write, ['done "saved"']]
    request = "in the note heron, add the line milk, and save it"
    ran, _ = in_two_notes(monkeypatch, request, turns, ["heron", "heron", "birch"], says_back=False)
    assert ran[2:] == [(write[0], "birch"), *((line, "heron") for line in (*write[1:], 'done "saved"'))], ran


@pytest.mark.parametrize("front, lost", [("w1", None), ("w2", "w0")])
def test_open_for_what_is_in_front_says_which_window_is_meant(front, lost):
    """A window that was lost and never comes back must not hold up the keys for the one the planner names."""
    skipped = []
    brain = Of(_opened_in_task={"heron"}, _left_the_front=lambda name: False, _lost_front="w0")
    brain.clock = Of(now=time.monotonic)
    brain.executor = Of(opened_front={"heron": "w1"}, s=Of(state={"front": front}))
    brain.confirmed, brain.feedback, brain._log = [], [], lambda *a, **k: None
    brain._finish_timing = skipped.append
    cmd, timing = parse_line('open "heron"'), Of(extra={}, dispatched_t=0.0)
    assert SessionBrain.skips_reopen(brain, cmd, timing, None) and skipped == [timing]
    assert brain._lost_front == lost


def test_a_line_for_the_field_says_that_a_text_field_has_to_have_the_focus(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    turns = [["press #1", "press ctrl+a", 'type "ember"', "press f2", 'type "oak"', "press left", 'type "x"']]
    planner(monkeypatch, [*turns, ['done "ok"']], [])
    sent = []

    async def go():
        async with client("drive", platform="windows", drive_consent=True, capabilities=["ax.elements"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front="w1")
            await send(ws, "ax.elements", **payload(dict(n=1, role="field", title="Name", x=10, y=10, w=80, h=20)))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="write the names ember and oak")
            async with asyncio.timeout(10):
                while len(sent) < len(turns[0]):
                    event = json.loads(await ws.recv())
                    if event["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=event["data"]["confirm_id"], approved=True)
                    if event["type"] == "computer.commands":
                        for c in event["data"]["cmds"]:
                            sent.append((c["line"].split()[0], c.get("expect", {}).get("text")))
                            await ack(ws, c)

    asyncio.run(go())
    assert [text for _, text in sent] == [None, True, True, None, True, None, None], sent


def test_a_commit_asks_every_time_in_the_same_window(monkeypatch):
    turns = [['type "hi"'], ["press enter"], ['type "yo"'], ["press enter", 'done "ok"']]
    asked, sent = run_windows(monkeypatch, turns, ["chat"])
    commits = [a for a in asked if "submits content" in a]
    assert len(commits) == 2, asked
    assert '"hi"' in commits[0] and '"yo"' in commits[1]


CAME_UP = "It came to the front while I was working in another one"
CUT_SHORT = "off_target_window: another window came to the front while typing"
CHANGED = "context_changed: another window is in front"


def switched(monkeypatch, turns, back_after=None, error=CUT_SHORT, asked=None, yes=True):
    """The user brings up another window (w2) while the first line is typed;
    the client cuts it short. `back_after`: the first window is in front again
    once the planner was asked for that turn. A click or `open` brings w1
    back. `asked` gets the questions about w2, each answered with `yes`. Returns
    (lines sent, prompts)."""
    as_brain_host(monkeypatch, "windows")
    prompts, sent = [], []
    at = {"front": "w1"}

    class Planner(FakeProvider):
        async def stream(self, messages, *a, **kw):
            text = messages[-1].content
            if text.startswith("You plan how to check"):
                yield "{}"
                return
            prompts.append(text)
            if len(prompts) == back_after:
                at["front"] = "w1"
                await at["tell"]()
                await asyncio.sleep(0.05)
            for line in turns[min(len(prompts), len(turns)) - 1]:
                yield line + "\n"

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    async def go():
        async with client("drive", platform="windows", drive_consent=True) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"

            async def tell():
                await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front=at["front"])

            at["tell"] = tell
            await tell()
            await asyncio.sleep(0.2)
            await send(ws, "input.text.append", text="add the line to heron")
            async with asyncio.timeout(15):
                while True:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            failed = "" if sent else error
                            if not sent:
                                at["front"] = "w2"
                            elif c["line"].split()[0] in ("click", "open"):
                                at["front"] = "w1"
                            sent.append(c["line"])
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=not failed, error=failed)
                            await send(ws, "computer.command.results", results=[row])
                            await tell()
                            await ws.send(frame(seq=30 + len(sent), color="black" if len(sent) % 2 else "white"))
                    elif kind == "confirm.request":
                        came_up = CAME_UP in data["summary"]
                        if came_up and asked is not None:
                            asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=yes or not came_up)
                    elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                        return

    asyncio.run(go())
    return sent, prompts


LINE = 'type "the blue bicycle"'


def test_text_does_not_follow_the_user_into_the_window_they_switched_to(monkeypatch):
    # Measured on Windows (benchmarks/eval, switched-away, qwen3-vl:4b): the
    # model sent the same line again, planned on a picture of the user's other
    # note, and it was written there.
    turns = [[LINE], [LINE, "press ctrl+s"], ["click 20 20", LINE], ['say "added"']]
    sent, prompts = switched(monkeypatch, turns)
    assert sent[:3] == [LINE, "click 20 20", LINE] and "press ctrl+s" not in sent
    assert f"{LINE} did not run: the window in front is not one you brought there" in prompts[2]
    assert 'open "its name or title"' in prompts[2]


@pytest.mark.parametrize("error", [CUT_SHORT, "context_changed: the focused element changed"])
@pytest.mark.parametrize("yes", [True, False])
def test_the_user_is_asked_before_it_acts_in_the_window_they_brought_up(monkeypatch, error, yes):
    # Measured on Windows (benchmarks/eval, switched-away, qwen3-vl:4b): told
    # that another window was in front, the model pressed #5 there and typed.
    turns = [[LINE], ["click 20 20", LINE], ["click 20 20"], ['say "added"']]
    asked = []
    sent, _ = switched(monkeypatch, turns, error=error, asked=asked, yes=yes)
    assert len(asked) == 1  # once: a yes gives it that window
    assert sent == ([LINE, "click 20 20", LINE, "click 20 20", 'say "added"'] if yes else [LINE])


def test_a_focus_that_moved_within_its_own_window_asks_nothing(monkeypatch):
    asked = []
    turns = [[LINE], ["click 20 20", LINE], ['say "added"']]
    error = "context_changed: the focused element changed"
    sent, prompts = switched(monkeypatch, turns, back_after=2, error=error, asked=asked)
    assert asked == [] and sent == [LINE, "click 20 20", LINE, 'say "added"']
    # Measured with qwen3-vl:8b: it was told that another window had come up and
    # that the user had interrupted. Neither had happened.
    assert "the focus had moved to something else" in prompts[1]
    assert "another window came" not in prompts[1] and "The user interrupted" not in prompts[1]


@pytest.mark.parametrize("role", ["field", "button"])
def test_what_follows_a_press_into_a_text_field_stays_in_its_window(monkeypatch, role):
    """Measured on Windows (benchmarks/eval, switched-away, qwen3-vl:4b): the user brought up another note right after
    the press into the first; the line typed next named no window, and went there. After any other press the next
    line may be meant for a window that it opened."""
    lines = ["press #1", "press ctrl+end", "press enter", 'type "the blue bicycle"']
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [[*lines, 'done "added"']], [])

    async def go():
        sent = {}
        how = dict(platform="windows", drive_consent=True, capabilities=["ax.elements"])
        async with client("drive", **how) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front="w1")
            el = dict(n=1, role=role, title="Text Editor", value="", x=10, y=10, w=60, h=40)
            await send(ws, "ax.elements", **payload(el), window="heron.txt - Notepad")
            await asyncio.sleep(0.2)
            await send(ws, "input.text.append", text="add the line the blue bicycle to the note heron")
            async with asyncio.timeout(10):
                while len(sent) < len(lines):
                    event = json.loads(await ws.recv())
                    if event["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=event["data"]["confirm_id"], approved=True)
                    if event["type"] == "computer.commands":
                        for c in event["data"]["cmds"]:
                            sent[c["line"]] = c.get("expect", {}).get("front")
                            await ack(ws, c)
        return sent

    sent = asyncio.run(go())
    assert sent["press #1"] == "w1"
    if role == "field":
        assert set(sent.values()) == {"w1"}, sent
    else:
        assert sent["press ctrl+end"] is None  # Return asks, and goes where the user was asked


@pytest.mark.parametrize("there", ["the bl", "", None])
def test_a_line_cut_off_as_another_window_came_up_is_finished_and_not_written_twice(monkeypatch, there):
    """As it went on Windows (benchmarks/eval, switched-away). `there`: what the first note has of the line. None:
    the same text is for another note, which has nothing of it."""
    line = "the blue bicycle"
    step = json.dumps(dict(steps=[dict(do="add", n=1, text=line)]))
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [[step], [step], ['{"steps": [], "done": true}']], [])

    async def go():
        sent, seq, cut = [], 20, False
        how = dict(platform="windows", drive_consent=True, capabilities=["ax.elements"])
        async with client("drive", **how) as (ws, s):
            s.cfg.provider, s.cfg.planner = "openrouter:test/planner", "steps"

            async def show(front, name, text):
                nonlocal seq
                seq += 1
                el = dict(n=1, role="field", title="Text Editor", value=text, x=4, y=4, w=90, h=60)
                await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front=front)
                await ws.send(frame(seq=seq, color="black" if seq % 2 else "white"))
                await send(ws, "media.frame.meta", seq=seq, display=7)
                await send(ws, "ax.elements", **payload(el, seq=seq), window=f"{name}.txt - Notepad")

            await show("w1", "heron", "Milk")
            await asyncio.sleep(0.2)
            await send(ws, "input.text.append", text=f"add the line {line} to this note")
            async with asyncio.timeout(15):
                while not sent or not sent[-1].startswith("type") or len(sent) < 6:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c["line"])
                            stop = c["line"].startswith("type") and not cut
                            error = (CUT_SHORT if there else CHANGED) if stop else ""
                            if stop:
                                cut = True
                                if there is None:
                                    await show("w2", "other", "Bread")
                                else:
                                    await show("w1", "heron", "Milk\n" + there)
                            row = dict(cmd_id=c["cmd_id"], at=1, ok=not stop, error=error)
                            await send(ws, "computer.command.results", results=[row])
        return sent

    whole = ["press #1", "press ctrl+end", "press enter", f'type "{line}"']
    rest = [*whole[:2], f'type "{line[len(there) :]}"'] if there is not None else whole
    assert asyncio.run(go()) == whole + rest


CUT = ["click 40 20", "press ctrl+x"]


@pytest.mark.parametrize(
    "cut, into, asks",
    [
        (CUT, "explorer", False),
        (["click 40 20", "press left", "press ctrl+x"], "explorer", True),  # who knows what was chosen then
        ([*CUT, "press ctrl+c"], "explorer", True),  # and what is on the clipboard now
        (CUT, "msedge", True),  # a page takes the file, and its button sends it
    ],
)
def test_a_file_that_was_moved_is_no_text_that_a_button_could_send(monkeypatch, cut, into, asks):
    """Measured on Windows (benchmarks/eval): one file was moved, and every button of every program asked for the
    rest of the session."""
    as_brain_host(monkeypatch, "windows")
    planner(monkeypatch, [[*cut, "press ctrl+v"], ["press #1"], ['say "ok"']], [])

    async def go():
        sent, asked, seq = [], [], 20
        how = dict(platform="windows", drive_consent=True, capabilities=["ax.elements"])
        async with client("drive", **how) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"

            async def show(front, app, el):
                nonlocal seq
                seq += 1
                await send(ws, "client.state", held=[], pointer={"x": 0, "y": 0}, front=front, frontmost_app=app)
                await ws.send(frame(seq=seq, color="black" if seq % 2 else "white"))
                await send(ws, "media.frame.meta", seq=seq, display=7)
                await send(ws, "ax.elements", **payload(dict(n=1, x=4, y=10, w=90, h=20, **el), seq=seq), window=app)

            files, page = dict(role="row", title="amber"), dict(role="button", title="Continue")
            await show("w1", "explorer", files)
            await asyncio.sleep(0.2)
            await send(
                ws, "input.text.append", text="move the file amber into Cedar, then press Continue in the browser"
            )
            async with asyncio.timeout(15):
                while "press #1" not in sent:
                    event = json.loads(await ws.recv())
                    kind, data = event["type"], event["data"]
                    if kind == "confirm.request":
                        asked.append(data["summary"])
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    if kind == "computer.commands":
                        for c in data["cmds"]:
                            sent.append(c["line"])
                            await ack(ws, c)
                            if sent == cut:
                                await show("w1", into, files)
                            if c["line"] == "press ctrl+v":
                                await show("w2", "msedge", page)
        return sent, asked

    sent, asked = asyncio.run(go())
    assert sent == [*cut, "press ctrl+v", "press #1"]
    assert any("[pasted from the clipboard]" in q for q in asked) is asks, asked


def test_typing_goes_on_when_its_own_window_is_back(monkeypatch):
    sent, _ = switched(monkeypatch, [[LINE], [LINE], ['say "added"']], back_after=2)
    assert sent[:2] == [LINE, LINE]
