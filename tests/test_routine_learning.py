"""Conditions, replay outcomes and demonstrations: what a routine may learn
from a run or from a person, and what it never may. No screen, no model."""

import asyncio
import json
import time

import pytest

from glidepath.providers.fake import FakeProvider
from glidepath.tasks import demonstrations
from glidepath.tasks.conditions import MAX_FACTS, Conditions, facts, observe, stable
from glidepath.tasks.routines import MAX_STEPS, Routine
from test_routine_steps import BUTTON, FIELD, SEND, search, table
from test_routines import app, send_plan

CLEAR = dict(BUTTON, n=4, title="Clear", x=4, y=40)
FILTERS = dict(BUTTON, n=5, title="Filters", x=40, y=40)
PRESS = dict(action="press", role="AXButton", label="Search")


def fact(title, role="AXButton"):
    return dict(role=role, title=title)


def plan(**conditions):
    return {**search().candidate("done").payload(), **conditions}


def replays(client):
    return client.data("routine.replayed")


def use(monkeypatch, *script):
    planner = FakeProvider(script=list(script))
    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: planner)
    return planner


# ------------------------------------------------------------------ what a condition may be
@pytest.mark.parametrize(
    "title",
    [
        *("Inbox 12", "3 new", "Notifications (3)", "Page ２", "9:41", "$4.99", "Chapter Ⅳ"),  # counts, times, prices
        *("Monday", "Due today", "March report", "Two new messages", "Updated yesterday"),
        *(
            "Password",
            "Card details",
            "One-time code",
            "Account settings",
            "Pаsswоrd",
        ),  # the last with Cyrillic а and о
        *("Reply to the long note that somebody wrote", "x" * 61, "", "  ", " Export", "…", "Tab\tkey"),
    ],
)
def test_a_changing_private_or_quoting_title_is_never_a_condition(title):
    assert not stable("button", title)
    with pytest.raises(ValueError):
        Routine.read(plan(before=[fact(title)]))


@pytest.mark.parametrize(
    "role", ["link", "row", "cell", "tab", "text", "document", "AXLink", "AXRow", None, ["button"]]
)
def test_only_controls_are_conditions_never_content(role):
    if isinstance(role, list):
        assert not stable(role, "Export")
    else:
        assert not stable(role, "Export") and stable("button", "Export")


def test_conditions_come_from_the_tables_before_and_after():
    start = table(FIELD, BUTTON, dict(SEND, title="Browse"), dict(CLEAR, n=8, title="Inbox 4"))
    end = table(dict(FIELD, n=7), dict(BUTTON, n=2), CLEAR, FILTERS, dict(CLEAR, n=9, title="Remove Jev"), seq=2)
    later = [("AXButton", "Search"), ("AXButton", "Clear")]
    got = observe(start, end, later, "Jev")
    # "Clear" was not there at the start, a count and the search term are never facts, a moved control is no change.
    assert got == Conditions(
        before=(("AXButton", "Search"),),
        appeared=(("AXButton", "Clear"), ("AXButton", "Filters")),
        gone=(("AXButton", "Browse"),),
    )
    assert Conditions.read(got.payload()) == got
    assert "value" not in json.dumps(got.payload())


def test_a_table_cut_short_proves_no_change_and_no_absence():
    whole, cut = table(BUTTON), table(BUTTON, CLEAR, truncated=True)
    assert observe(whole, cut, [], "") == observe(cut, whole, [], "") == Conditions()
    rule = Conditions(appeared=(("AXButton", "Clear"),), gone=(("AXButton", "Send"),))
    assert rule.unmet(table(CLEAR)) == []
    assert rule.unmet(cut) == [("AXButton", "Send")]


def test_only_a_few_facts_are_kept_and_dialog_controls_are_not():
    many = [dict(BUTTON, n=i + 1, title="Tool " + "abcdefgh"[i]) for i in range(8)]
    assert len(observe(table(), table(*many), [], "").appeared) == MAX_FACTS
    assert facts(table(dict(BUTTON, dialog="Save changes?"))) == []


@pytest.mark.parametrize(
    "bad",
    [
        dict(before=[]),
        dict(before=[fact("Search"), fact("Search")]),
        dict(before=[{**fact("Search"), "value": "x"}]),
        dict(before=[fact(n) for n in ("Aa", "Bb", "Cc", "Dd", "Ee")]),
        dict(after={}),
        dict(after={"appeared": [fact("Clear")], "gone": [fact("Clear")]}),
        dict(after={"changed": [fact("Clear")]}),
        dict(after=None),
        dict(version=2),
    ],
)
def test_a_saved_plan_with_other_conditions_is_refused(bad):
    with pytest.raises(ValueError):
        Routine.read(plan(**bad))


def test_a_plan_saved_before_conditions_loads_and_is_unchanged():
    old = plan()
    assert set(old) == {"request", "target", "steps"}
    routine = Routine.read(old)
    assert routine.payload() == old and routine.conditions == Conditions() and not routine.off


# ------------------------------------------------------------------ recorded runs
@pytest.mark.parametrize("learn", [True, False])
def test_a_verified_run_offers_its_conditions_only_to_a_client_that_takes_them(tmp_path, monkeypatch, learn):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=learn) as client:
            assert client.data("session.created")[0].get("routines_learn", False) is learn
            use(monkeypatch, 'type #1 "Jev"\npress #2\n', 'done "searched"\n')
            client.after = lambda c: c.frame(FIELD, BUTTON, SEND) or (lambda c: c.frame(FIELD, BUTTON, CLEAR))
            done = await client.ask("search for Jev")
            want = plan(before=[fact("Search")], after=dict(appeared=[fact("Clear")])) if learn else plan()
            if learn:
                want["after"]["gone"] = [fact("Send")]
            assert done["routine"] == want
            assert not replays(client)

    asyncio.run(run())


# ------------------------------------------------------------------ replay
def test_a_checked_replay_is_a_verified_success_and_asks_no_model(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            rule = plan(before=[fact("Search")], after=dict(appeared=[fact("Clear")], gone=[fact("Send")]))
            await client.register(rule)
            # Moved and renumbered controls are still the same ones.
            client.frame(dict(BUTTON, n=9, y=50), dict(FIELD, n=7, y=70), SEND)
            client.after = lambda c: (
                c.frame(dict(BUTTON, n=6), dict(FIELD, n=1), SEND) or (lambda c: c.frame(FIELD, CLEAR))
            )
            done = await client.ask()
            assert done["state"] == "done" and client.lines == ['type #7 "Jev"', "press #6"]
            assert replays(client) == [dict(name="weekly report", ok=True, checked=True)]
            kinds = [e["type"] for e in client.events]
            # Before the task's own end: a one-off client leaves on that.
            assert kinds.index("routine.replayed") < len(kinds) - 1 - kinds[::-1].index("task.updated")

    asyncio.run(run())


def test_a_replay_without_conditions_finishes_but_is_not_called_checked(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            await client.register(dict(send_plan(), steps=[PRESS]), name="Weekly Report")
            assert (await client.ask())["state"] == "done"
            assert replays(client) == [dict(name="Weekly Report", ok=True)]

    asyncio.run(run())


def test_a_failed_precondition_hands_over_before_anything_is_done(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            planner = use(monkeypatch, 'done "looked"')
            await client.register(plan(before=[fact("Filters")]))
            await client.ask()
            assert client.lines == ['done "looked"'] and len(planner.calls) == 1
            assert replays(client) == [dict(name="weekly report", ok=False, step=1, reason="precondition")]
            assert "0 of 2 actions already completed" in planner.calls[0]["messages"][1].content

    asyncio.run(run())


@pytest.mark.parametrize("finished", [True, False])
def test_a_failed_postcondition_is_never_done_by_itself(tmp_path, monkeypatch, finished):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            planner = use(monkeypatch, 'done "found"' if finished else "note cannot\n")
            client.session.cfg.max_turns = 1
            await client.register(plan(after=dict(appeared=[fact("Clear")])))
            client.after = lambda c: c.frame(FIELD, BUTTON) or (lambda c: c.frame(FIELD, BUTTON))
            done = await client.ask()
            assert client.lines[:2] == ['type #1 "Jev"', "press #2"]
            assert replays(client) == [dict(name="weekly report", ok=False, step=2, reason="postcondition")]
            # The planner looks at the screen, told that every step already ran; only its own end counts.
            assert len(planner.calls) >= 1
            assert "2 of 2 actions already completed" in planner.calls[0]["messages"][1].content
            assert done["state"] == ("done" if finished else "stopped") and "routine" not in done

    asyncio.run(run())


@pytest.mark.parametrize(
    "after",
    [
        [dict(BUTTON, title="Find")],  # renamed: never guessed
        [FIELD],  # missing
        [BUTTON, dict(BUTTON, n=6, y=70)],  # two of them
    ],
)
def test_a_renamed_missing_or_doubled_control_is_an_interface_change(tmp_path, monkeypatch, after):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            planner = use(monkeypatch, 'done "looked"')
            await client.register()
            client.after = lambda c: c.frame(*after)
            await client.ask()
            assert client.lines == ['type #1 "Jev"', 'done "looked"'] and len(planner.calls) == 1
            assert replays(client) == [dict(name="weekly report", ok=False, step=2, reason="interface_changed")]

    asyncio.run(run())


def test_a_control_that_is_disabled_is_a_precondition_not_a_change(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            use(monkeypatch, 'done "looked"')
            await client.register()
            client.after = lambda c: c.frame(FIELD, dict(BUTTON, enabled=False))
            await client.ask()
            assert replays(client)[0]["reason"] == "precondition"

    asyncio.run(run())


def test_a_step_waits_for_the_app_and_goes_on_the_moment_it_shows(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            client.session.cfg.app_response_timeout_s = 5.0
            await client.register()
            client.frame(FIELD)
            shown = []

            def late():
                client.frame(FIELD, dict(BUTTON, n=8))
                shown.append(time.perf_counter())

            def loading(c):
                c.frame(FIELD)  # the app answered, and is still loading
                asyncio.get_running_loop().call_later(0.08, late)
                return lambda c: shown.append(time.perf_counter())

            client.after = loading
            done = await client.ask()
            assert done["state"] == "done" and client.lines == ['type #1 "Jev"', "press #8"]
            assert shown[1] - shown[0] < 1.0, "it went on at the table, not after a time"

    asyncio.run(run())


def test_a_submit_waits_for_the_focus_report_instead_of_asking_the_planner(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            client.session.cfg.app_response_timeout_s = 5.0
            field = dict(role="AXTextField", label="Search")
            steps = [dict(action="type", word=3, **field), dict(action="submit", **field)]
            await client.register(dict(plan(), steps=steps))

            async def report():
                focus = dict(role="AXTextField", title="Search", after_cmd=client.commands[0]["cmd_id"], settled_ms=200)
                await client.receive("client.state", held=[], pointer=dict(x=1, y=1), ax_focus=focus)

            def typed(c):
                c.frame(FIELD, BUTTON)
                asyncio.get_running_loop().call_later(0.05, lambda: asyncio.ensure_future(report()))

            client.after = typed
            assert (await client.ask())["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press return"]
            assert replays(client) == [dict(name="weekly report", ok=True)]

    asyncio.run(run())


def test_a_refusal_an_app_error_and_a_planned_step_are_told_apart(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            await client.register(send_plan())
            client.approve = False
            assert (await client.ask())["state"] == "stopped"
            client.approve = True
            client.reply = {"ok": False, "error": "no acknowledgement"}
            assert (await client.ask())["state"] == "stopped"
            use(monkeypatch, 'done "looked"')
            await client.register(dict(send_plan(), steps=[PRESS, dict(action="plan")]))
            client.after = lambda c: c.frame(BUTTON)
            await client.ask()
            assert [(r["reason"], r["step"]) for r in replays(client)] == [
                ("refused", 1),
                ("failed", 1),
                ("planned", 2),
            ]

    asyncio.run(run())


def test_the_user_stopping_it_is_reported_as_that(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            client.reply = None
            await client.register(send_plan())
            await client.receive("input.text.append", text="run weekly report")
            await asyncio.wait_for(client.blocked.wait(), 2)
            await client.receive("computer.input.nack", scope="escape", cmd_ids=[], released=[])
            assert replays(client) == [dict(name="weekly report", ok=False, reason="stopped")]
            assert client.data("task.updated")[-1]["state"] == "stopped"

    asyncio.run(run())


def test_a_task_that_ran_out_of_time_was_not_stopped_by_the_user(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            client.session.cfg.max_seconds = 0.3
            client.reply = None
            await client.register(send_plan())
            await client.ask()
            assert replays(client) == [dict(name="weekly report", ok=False, reason="failed")]

    asyncio.run(run())


def test_a_dry_run_and_an_older_client_hear_nothing_new(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, learn=True) as client:
            await client.register(plan(after=dict(appeared=[fact("Clear")])))
            assert (await client.ask())["state"] == "done"  # nothing happened on the screen, so nothing is checked
            assert not replays(client)
        async with app(tmp_path, monkeypatch, mode="background") as old:
            await old.register(send_plan())
            assert (await old.ask())["state"] == "done"
            assert not replays(old) and "routines_learn" not in old.data("session.created")[0]
            await old.session.receive(json.dumps(dict(type="routines.set", data=dict(routines=[]))))
            with pytest.raises(ValueError):
                await old.receive("routine.demonstrated", request="search for Jev", steps=[PRESS])

    asyncio.run(run())


def test_a_routine_switched_off_goes_to_the_planner_and_offers_what_worked(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            row = dict(name="weekly report", plan=plan(), off=True)
            await client.receive("routines.set", routines=[row])
            client.frame(FIELD, dict(BUTTON, title="Find"))
            planner = use(monkeypatch, 'type #1 "Jev"\npress #2\n', 'done "searched"\n')
            client.after = lambda c: (
                c.frame(FIELD, dict(BUTTON, title="Find"))
                or (lambda c: c.frame(FIELD, dict(BUTTON, title="Find"), CLEAR))
            )
            done = await client.ask()
            assert replays(client) == [dict(name="weekly report", ok=False, reason="off")]
            assert "search for Jev" in planner.calls[0]["messages"][1].content
            offered = done["routine"]
            assert offered["request"] == "search for Jev", "the saved request, not the name it was called by"
            assert [s["label"] for s in offered["steps"]] == ["Search", "Find"]
            assert offered["after"] == dict(appeared=[fact("Clear")])

    asyncio.run(run())


def test_a_replay_never_carries_an_approval_from_the_plan_or_the_demonstration(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            step = dict(action="press", role="AXButton", label="Send")
            await client.receive("routine.demonstrated", request="Send this", steps=[step])
            offered = client.data("routine.review")[0]["routine"]
            assert not client.commands and not client.data("confirm.request"), "a demonstration runs nothing"
            await client.register(offered)
            client.approve = False
            assert (await client.ask())["state"] == "stopped"
            assert len(client.data("confirm.request")) == 1 and not client.commands
            assert "approved" not in json.dumps(offered)
            # A step that says it is approved is not a step.
            assert demonstrations.review(
                dict(request="Send this", steps=[dict(step, approved=True)]), "FixtureApp"
            ) == {"reason": demonstrations.ONLY_AI}

    asyncio.run(run())


# ------------------------------------------------------------------ demonstrations
def shown(*steps, request="search for Jev", **facts):
    return demonstrations.review(dict(request=request, steps=list(steps), **facts), "FixtureApp")


FIELD_REF = dict(role="field", label="Search")


def test_a_demonstration_is_the_same_plan_a_recorded_run_gives():
    steps = [
        dict(action="type", word=3, **FIELD_REF),
        dict(action="submit", **FIELD_REF),
        dict(action="press", role="button", label="Filters"),
    ]
    got = shown(
        *steps,
        before=[fact("Filters", "button"), fact("Somewhere else", "button")],
        after=dict(appeared=[fact("Clear", "button"), fact("Inbox 4", "button"), fact("Jev", "button")]),
    )["routine"]
    # Only controls that later steps use, and no count and no search term.
    assert got == dict(
        request="search for Jev",
        target="FixtureApp",
        steps=steps,
        before=[fact("Filters", "button")],
        after=dict(appeared=[fact("Clear", "button")]),
    )
    assert Routine.read(json.loads(json.dumps(got))).payload() == got


@pytest.mark.parametrize(
    "step",
    [
        dict(action="type", role="field", label="Message", word=3),  # not a search field
        dict(action="type", role="field", label="Search", word=9),  # not a word of the request
        dict(action="type", role="field", label="Search", text="my secret"),
        dict(action="press", role="button", label="Password"),
        dict(action="focus", role="field", label="Card number"),
        dict(action="press", role="button", label="Search", value="my secret"),
        dict(action="press", role="window", label="Main"),
        dict(action="press", role="button", label=""),
        dict(action="submit", **FIELD_REF),  # Return without typing there
        dict(action="open", role="button", label="Search"),
        "press #3",
    ],
)
def test_what_a_step_may_not_say_becomes_the_planners_step(step):
    first = dict(action="press", role="button", label="Browse")
    got = shown(first, step, step, after=dict(appeared=[fact("Clear", "button")]))["routine"]
    # One plan step, and no end condition: the planner's own checks judge the end.
    assert got == dict(request="search for Jev", target="FixtureApp", steps=[first, dict(action="plan")])
    assert "secret" not in json.dumps(got)
    assert shown(step) == {"reason": demonstrations.ONLY_AI}


def test_a_demonstration_that_cannot_be_saved_says_why_in_words():
    press = dict(action="press", role="button", label="Browse")
    assert shown() == {"reason": demonstrations.NO_STEPS}
    assert shown(*[press] * (MAX_STEPS + 1)) == {"reason": demonstrations.TOO_MANY}
    for private in ("reset my password", "pay with card 4111 1111 1111 1111"):
        got = shown(press, request=private)
        assert got == {"reason": demonstrations.PRIVATE_REQUEST} and "4111" not in str(got)
    for broken in (dict(request=None), dict(before="x"), dict(before=[1])):
        with pytest.raises(ValueError):
            demonstrations.review({**dict(request="search", steps=[press]), **broken}, "FixtureApp")


# ------------------------------------------------------------------ what a real app does
def drives(client):
    """The same session in Take over, with the user's consent."""
    client.session.modes.add("drive")
    client.session.mode, client.session.consent = "drive", True
    client.session.scripted_ok = lambda mode: True  # the app of these tests is not a real one


SEARCH_BOX = dict(role="AXTextField", label="Search")
TYPE_AND_RETURN = [dict(action="type", word=3, **SEARCH_BOX), dict(action="submit", **SEARCH_BOX)]


def test_return_goes_to_the_field_it_typed_into_also_when_typing_left_the_focus_elsewhere(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            drives(client)
            monkeypatch.setattr("glidepath.server.routines.FOCUS_S", 0.05)
            client.session.cfg.app_response_timeout_s = 2.0
            await client.register(dict(plan(), steps=TYPE_AND_RETURN))

            async def report():
                focus = dict(role="AXTextField", title="Search", after_cmd=client.commands[-1]["cmd_id"])
                await client.receive(
                    "client.state", held=[], pointer=dict(x=1, y=1), ax_focus=dict(focus, settled_ms=200)
                )

            def pressed(c):
                c.frame(FIELD, BUTTON)
                asyncio.get_running_loop().call_later(0.02, lambda: asyncio.ensure_future(report()))

            # Typed through accessibility: the field has the text, and nothing says it has the focus.
            client.after = lambda c: c.frame(FIELD, BUTTON) or pressed
            assert (await client.ask())["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press #1", "press return"]
            assert replays(client) == [dict(name="weekly report", ok=True)]

    asyncio.run(run())


def test_a_field_that_does_not_take_the_focus_gets_no_return_and_no_step_is_counted_twice(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            drives(client)
            monkeypatch.setattr("glidepath.server.routines.FOCUS_S", 0.02)
            planner = use(monkeypatch, 'done "looked"')
            await client.register(dict(plan(), steps=TYPE_AND_RETURN))
            client.after = lambda c: c.frame(FIELD, BUTTON) or (lambda c: c.frame(FIELD, BUTTON))
            await client.ask()
            assert "press return" not in client.lines
            assert replays(client) == [dict(name="weekly report", ok=False, step=2, reason="precondition")]
            assert "1 of 2 actions already completed" in planner.calls[0]["messages"][1].content

    asyncio.run(run())


def test_nothing_is_focused_in_the_background(tmp_path, monkeypatch):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            use(monkeypatch, 'done "looked"')
            await client.register(dict(plan(), steps=TYPE_AND_RETURN))
            client.after = lambda c: c.frame(FIELD, BUTTON)
            await client.ask()
            assert client.lines == ['type #1 "Jev"', 'done "looked"']

    asyncio.run(run())


@pytest.mark.parametrize("rule", [{}, dict(before=[fact("Search")])])
def test_a_browser_that_lists_its_page_a_moment_later_has_not_changed(tmp_path, monkeypatch, rule):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            client.session.cfg.app_response_timeout_s = 5.0
            await client.register(plan(**rule))
            client.frame(SEND)  # the browser's own buttons, before it was asked for the page's
            asyncio.get_running_loop().call_later(0.05, lambda: client.frame(FIELD, BUTTON, SEND))
            client.after = lambda c: c.frame(FIELD, BUTTON)
            assert (await client.ask())["state"] == "done"
            assert client.lines == ['type #1 "Jev"', "press #2"]
            assert replays(client) == [dict(name="weekly report", ok=True)]

    asyncio.run(run())


# ------------------------------------------------------------------ the same steps with other words
@pytest.mark.parametrize(
    "said, typed",
    [
        ("run weekly report with tame impala", "tame impala"),
        ("Run Weekly Report with Bach.", "Bach"),  # as speech is written down
        ("run weekly report", "Jev"),
    ],
)
def test_a_routine_types_the_words_it_is_run_with(tmp_path, monkeypatch, said, typed):
    async def run():
        async with app(tmp_path, monkeypatch, mode="background", learn=True) as client:
            await client.register()
            client.after = lambda c: c.frame(FIELD, BUTTON)
            assert (await client.ask(said))["state"] == "done"
            assert client.lines == [f'type #1 "{typed}"', "press #2"]
            assert replays(client) == [dict(name="weekly report", ok=True)]

    asyncio.run(run())


def test_only_plain_words_replace_the_words_a_routine_types():
    from glidepath.server import routines

    saved = routines.catalog(dict(routines=[dict(name="find it", plan=plan(), off=True)]))
    other = routines.match(saved, "run find it with tame impala")
    assert other.request == "search for tame impala" and other.off and other.name == "find it"
    assert other.steps[1:] == saved["find it"].steps[1:] and saved["find it"].request == "search for Jev"
    for words in ("", "4821", "my password", "a" * 41, "one two three four five six seven", 'x" press', "a; b"):
        assert routines.match(saved, f"run find it with {words}") is None, words
    assert routines.match(saved, "run find it with Bach", exact=True) is None  # the Run button names one routine
    assert routines.match(saved, "run lost it with Bach") is None
    # A name that holds the word itself, and a routine that types nothing.
    named = [
        dict(name="search with care", plan=plan()),
        dict(name="press it", plan=dict(plan(), steps=[PRESS])),
    ]
    saved = routines.catalog(dict(routines=named))
    assert routines.match(saved, "run search with care").request == "search for Jev"
    assert routines.match(saved, "run search with care with Bach").request == "search for Bach"
    assert routines.match(saved, "run press it with Bach") is None
