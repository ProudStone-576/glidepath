"""Repeat detection also applies to failed completion checks and app sessions (#95)."""

import asyncio

import pytest
from PIL import Image

from glidepath.brain.loop import RunResult
from glidepath.capture.gate import encode_jpeg
from glidepath.commands import parse_line
from glidepath.config import Config
from glidepath.elements import ElementStore, parse_table
from glidepath.providers.fake import FakeProvider
from glidepath.server.session import Session
from glidepath.types import Frame
from test_brain import _clicks, _live, _screen_moves_after_each_action


@pytest.mark.parametrize("limit", [3, 6])
def test_a_failed_done_check_does_not_reset_repeated_clicks(limit):
    brain, provider, backend, _ = _live('click 746 519\ndone "opened"\n', max_turns=limit)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3
    assert _clicks(backend) == 2 and len(provider.calls) == 3
    assert "click 746 519" in result.error
    feedback = provider.calls[2]["messages"][1].content
    # The click changed nothing, so done was refused before the verifier (public #624).
    assert "changed nothing on screen" in feedback and "exactly the same actions" in feedback


def test_a_failed_verifier_check_does_not_reset_repeated_actions():
    """Typing is outside the no-change check: the verifier refuses the done."""
    brain, provider, backend, _ = _live('type "video"\ndone "opened"\n', max_turns=6)
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "stuck" and result.turns == 3 and len(provider.calls) == 3
    feedback = provider.calls[2]["messages"][1].content
    assert "Verifier thinks" in feedback and "exactly the same actions" in feedback


def test_shorter_third_attempt_reports_only_the_skipped_prefix():
    pair = "click 1 1\nclick 20 20\n"
    brain, _, backend, _ = _live([pair, pair, "click 1 1\n"])
    result = asyncio.run(brain.run("select"))
    assert result.status == "stuck" and _clicks(backend) == 4
    assert "third attempt" in result.error and "click 1 1" in result.error and "click 20 20" not in result.error


def test_retries_with_a_changed_screen_can_make_progress():
    brain, _, backend, _ = _live('click 746 519\ndone "finished"\n', max_turns=4)
    _screen_moves_after_each_action(brain)
    result = asyncio.run(brain.run("finish the setup wizard"))
    assert result.status == "unverified" and _clicks(backend) == 4


def test_a_failed_done_check_does_not_settle_twice():
    brain, _, _, _ = _live('click 746 519\ndone "opened"\n', max_turns=2)
    calls = []

    async def settle():
        calls.append(True)

    brain._settle = settle
    result = asyncio.run(brain.run("open the video"))
    assert result.status == "unverified" and len(calls) == 2


@pytest.mark.parametrize("verb", ["type", "write"])
def test_stuck_error_omits_typed_text(verb):
    # Regression suggested by @5aranx in #274. Keep comparison on the original lines.
    brain, _, _, _ = _live(f'click 1 1\n{verb} "sample message"\n')
    result = asyncio.run(brain.run("fill the box"))
    assert result.status == "stuck" and "click 1 1" in result.error
    assert "type [redacted]" in result.error and "sample message" not in result.error


def test_different_text_after_two_attempts_is_still_a_new_action():
    brain, _, backend, _ = _live(['type "one"\n', 'type "one"\n', 'type "two"\n'], max_turns=3)
    asyncio.run(brain.run("fill the box"))
    assert [e.text for e in backend.posted if e.kind == "unicode"] == ["one", "one", "two"]


@pytest.mark.parametrize("rest", ["", 'click 30 10\ndone "selected"\n'])
def test_app_skips_just_the_repeated_line_and_finishes_the_check(rest):
    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        s.local = False
        s.ring.push(Frame(b"test", 80, 60, 0))
        sent, started, finished = [], [], []

        async def emit(kind, **data):
            if kind == "computer.safety.started":
                started.append(data["cmd_id"])
            if kind == "computer.safety.finished":
                finished.append((data["cmd_id"], data["outcome"]))

        async def request(key, kind, timeout, *, cmds):
            sent.append(cmds[0]["line"])
            return {"ok": True}

        s.emit, s.request = emit, request
        try:
            click = "click 1 1\n"
            brain = s.brain(model=FakeProvider(script=[click, click, click + rest]))
            result = await brain.run("select the button")
            assert result.status == ("done" if rest else "stuck")
            assert sent == ["click 1 1", "click 1 1", *rest.splitlines()]
            assert [cmd_id for cmd_id, _ in finished] == started
            assert finished[2][1] == "block"
            assert not brain.killswitch.stopped
        finally:
            await s.close()

    asyncio.run(run())


def _shown(brain, pictures, tables):
    """The app shows pictures[i] and tables[i] on turn i, while something else on the screen always moves."""
    _screen_moves_after_each_action(brain)
    turn = brain._turn

    async def shown(n):
        i = min(n, len(pictures)) - 1
        frame = brain.ring.newest()
        brain.ring.push(Frame(pictures[i], frame.width, frame.height, brain.clock.now(), changed=True))
        t = parse_table(
            dict(
                table=f"t{i}", frame_seq=brain.ring.newest().seq, frame=[frame.width, frame.height], elements=tables[i]
            )
        )
        brain.elements = ElementStore()
        brain.elements.put(t)
        return await turn(n)

    brain._turn = shown


def _picture(size, box=None, colour="black"):
    img = Image.new("RGB", size, "white")
    if box:
        img.paste(colour, box)
    return encode_jpeg(img, 95)


TABLE = parse_table(
    dict(table="t", frame_seq=1, frame=[100, 100], elements=[dict(n=1, role="field", x=1, y=1, w=9, h=9)])
)
INVITE = dict(n=1, role="button", title="Invite Sam", x=100, y=100, w=200, h=100)
SAID = dict(n=2, role="text", title="Invited Sam", x=100, y=300, w=200, h=100)


def _app(brain):
    f = brain.ring.newest()
    return f.width, f.height


def test_a_change_outside_the_app_does_not_make_a_repeat_progress():
    """Measured on Windows: a console behind the browser kept writing, and the
    same Invite button was pressed on every turn until the last."""
    brain, provider, backend, _ = _live("click 200 150\n", max_turns=6)
    size = _app(brain)
    still, elsewhere = _picture(size), _picture(size, (0, 0, 60, 60))
    _shown(brain, [still, elsewhere, still, elsewhere], [[INVITE], [INVITE, SAID], [INVITE, SAID], [INVITE, SAID]])
    result = asyncio.run(brain.run("invite Sam"))
    assert result.status == "stuck" and _clicks(backend) == 3 and len(provider.calls) == 4


@pytest.mark.parametrize("what", ["the picture in the app", "a value"])
def test_a_change_in_the_app_is_progress(what):
    """The next picture of a viewer has no text of its own; a stepper's value does."""
    brain, _, backend, _ = _live("click 200 150\n", max_turns=5)
    size = _app(brain)
    pictures = [_picture(size, (150, 320, 200 + 9 * i, 380) if what != "a value" else None) for i in range(5)]
    values = [[INVITE, dict(SAID, value=str(i) if what == "a value" else "1")] for i in range(5)]
    _shown(brain, pictures, values)
    result = asyncio.run(brain.run("look through the pictures"))
    assert result.status == "max_turns" and _clicks(backend) == 5


@pytest.mark.parametrize("line, stuck", [('type #1 "2791"', True), ("press #1", False)])
def test_the_same_text_into_the_same_field_is_never_progress(line, stuck):
    """Each copy lands behind the one before and moves the screen: 2791, 27912791 ..."""
    brain, _, _, _ = _live("wait 1\n")
    result, changes = RunResult("max_turns"), brain.ring.changes
    for n in range(3):
        frame = brain.ring.newest()
        brain.ring.push(Frame(b"moved %d" % n, frame.width, frame.height, frame.t, changed=True))
        brain._turn_actions, brain._repeat_blocked = [], []
        if brain._repeats(parse_line(line, width=100, height=100, elements=TABLE)):
            brain._repeat_blocked = [line]
        assert brain._after_repeat(changes, result) is (stuck and n == 2)
    assert result.status == ("stuck" if stuck else "max_turns")


# ------------------------------------------------------------------ a line that was refused, and the keys after it
def _typed(backend):
    return [e.text for e in backend.posted if e.kind == "unicode"]


@pytest.mark.parametrize("refused", ["click 746 9999", "click 1 1 [now]", "press #20", "type #3"])
def test_text_after_a_refused_click_goes_nowhere(refused):
    """Measured with qwen3-vl:4b: the click on New folder was refused, and
    the folder's name and Return went to whatever had the focus."""
    brain, provider, backend, _ = _live([f'{refused}\ntype "Cedar"\npress enter\n', 'done "x"\n'], max_turns=2)
    asyncio.run(brain.run("make a folder"))
    assert backend.posted == []
    feedback = provider.calls[1]["messages"][1].content
    assert f'type "Cedar" did not run: it relied on {refused!r}' in feedback


def test_text_after_the_next_click_that_is_understood_runs():
    lines = 'click 746 9999\ntype "lost"\nclick 20 20\ntype "Cedar"\n'
    brain, _, backend, _ = _live([lines, 'done "x"\n'], max_turns=2)
    asyncio.run(brain.run("make a folder"))
    assert _clicks(backend) == 1 and _typed(backend) == ["Cedar"]


def test_a_refused_line_that_aims_at_nothing_holds_no_text_back():
    brain, _, backend, _ = _live(['wait forever\ntype "Cedar"\n', 'done "x"\n'], max_turns=2)
    asyncio.run(brain.run("write it"))
    assert _typed(backend) == ["Cedar"]


def test_a_turn_that_only_repeats_itself_is_handed_to_the_stronger_model():
    # Measured with qwen3-vl:2b: the same press three times, "stuck", and the stronger model was never asked.
    brain, provider, _, _ = _live('type "video"\n', max_turns=6)
    strong = FakeProvider('say "I cannot find it."\ndone "looked"\n')
    brain.stronger = lambda: strong
    asyncio.run(brain.run("open the video"))
    assert len(provider.calls) == 2 and strong.calls
    assert "exactly the same actions" in strong.calls[0]["messages"][1].content
