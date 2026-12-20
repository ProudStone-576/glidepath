"""Recording and resolving routine steps does not need a screen or a model."""

import json

import pytest

from glidepath.commands import Command, parse_line
from glidepath.elements import parse_table
from glidepath.tasks.routines import MAX_STEPS, Recording, Routine

FIELD = dict(n=1, role="AXTextField", placeholder="Search", x=4, y=10, w=80, h=16)
BUTTON = dict(n=2, role="AXButton", title="Search", x=90, y=10, w=30, h=16)
SEND = dict(BUTTON, n=3, title="Send", y=60)


def table(*elements, seq=1, truncated=False):
    return parse_table(
        dict(table=f"table{seq}", frame_seq=seq, frame=[128, 96], elements=list(elements), truncated=truncated)
    )


def command(line, *elements):
    cmd = parse_line(line, width=128, height=96, elements=table(*elements))
    assert isinstance(cmd, Command)
    return cmd


def search():
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command('type #1 "Jev"', dict(FIELD, value="earlier query")))
    recording.acknowledge(command("press #2", BUTTON))
    return recording


def test_record_only_the_request_and_portable_references():
    plan = search().candidate("done")
    doc = plan.payload()
    assert doc["steps"] == [
        dict(action="type", role="AXTextField", label="Search", word=3),
        dict(action="press", role="AXButton", label="Search"),
    ]
    encoded = json.dumps(doc)
    assert encoded.count("Jev") == 1 and "earlier query" not in encoded and "#" not in encoded
    restored = Routine.read(json.loads(encoded))
    live = table(dict(FIELD, n=8), dict(BUTTON, n=7, x=30), seq=2)
    commands = [step.resolve(live, restored.request) for step in restored.steps]
    assert [cmd.raw for cmd in commands] == ['type #8 "Jev"', "press #7"]
    assert all(cmd.args["table"] == "table2" for cmd in commands)


def test_windows_roles_record_and_resolve_like_their_ax_roles():
    """The Windows client names roles in lower case (uia.rs). Before: every
    step was "plan" and no Windows task could be saved."""
    field = dict(FIELD, role="field")
    button = dict(BUTTON, role="button")
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command('type #1 "Jev"', field))
    recording.acknowledge(command("press #2", button))
    plan = recording.candidate("done")
    assert plan is not None
    doc = plan.payload()
    assert doc["steps"] == [
        dict(action="type", role="field", label="Search", word=3),
        dict(action="press", role="button", label="Search"),
    ]
    restored = Routine.read(json.loads(json.dumps(doc)))
    live = table(dict(field, n=5), dict(button, n=6), seq=2)
    assert [s.resolve(live, restored.request).raw for s in restored.steps] == ['type #5 "Jev"', "press #6"]


@pytest.mark.parametrize("role", ["document", "text", "group", "window", "image"])
def test_windows_roles_that_name_no_control_stay_plan(role):
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command("press #2", dict(BUTTON, role=role)))
    assert recording.steps[-1].action == "plan"


def test_a_windows_field_named_like_a_credential_is_never_recorded():
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command('type #1 "Jev"', dict(FIELD, role="field", placeholder="Search password")))
    assert recording.candidate("done") is None


@pytest.mark.parametrize("status", ["asked", "stopped", "error", "timeout", "unverified", "max_turns"])
def test_only_successful_nonempty_tasks_are_candidates(status):
    assert search().candidate(status) is None
    assert Recording("work", "FixtureApp").candidate("done") is None


@pytest.mark.parametrize(
    "live",
    [
        table(),
        table(dict(BUTTON, title="Find")),
        table(dict(BUTTON, role="AXTextField")),
        table(dict(BUTTON, enabled=False)),
        table(dict(BUTTON, dialog="Changed")),
        table(BUTTON, dict(BUTTON, n=7)),
        table(BUTTON, truncated=True),
    ],
)
def test_require_one_live_enabled_match(live):
    plan = search().candidate("done")
    assert plan.steps[1].resolve(live, plan.request) is None


def test_coordinate_click_uses_the_element_at_the_point_or_hands_off():
    rec = Recording("weekly report", "FixtureApp")
    rec.acknowledge(command("click 92 11"), hit=BUTTON)
    rec.acknowledge(command("click 5 80"))
    rec.acknowledge(command("press ctrl+a"))
    plan = rec.candidate("done")
    live = table(dict(BUTTON, n=9, x=3))
    assert plan.steps[0].resolve(live, plan.request).raw == "press #9"
    assert [step.payload() for step in plan.steps[1:]] == [{"action": "plan"}] * 2
    assert all(step.resolve(live, plan.request) is None for step in plan.steps[1:])


@pytest.mark.parametrize(
    "field",
    [dict(role="AXSecureTextField"), dict(placeholder="Password"), dict(help="Account PIN"), dict(dialog="Reset")],
)
def test_sensitive_typing_disqualifies_the_whole_task_and_cannot_replay(field):
    rec = search()
    rec.acknowledge(command('type #1 "Jev"', {**FIELD, **field}))
    assert rec.candidate("done") is None
    plan = search().candidate("done")
    assert plan.steps[0].resolve(table({**FIELD, **field}), plan.request) is None


def test_no_free_typing_unrequested_values_or_partial_overflow():
    for line in ('type "Jev"', 'type #1 "unrequested"'):
        rec = search()
        rec.acknowledge(command(line, FIELD))
        assert rec.candidate("done") is None
    rec = search()
    for _ in range(MAX_STEPS):
        rec.acknowledge(command("press #2", BUTTON))
    assert rec.candidate("done") is None


def test_no_credentials_in_the_original_request(monkeypatch):
    monkeypatch.setenv("GLIDEPATH_TEST_TOKEN", "synthetic-value")
    for text in ("reset the password", "search for synthetic-value"):
        rec = Recording(text, "FixtureApp")
        rec.acknowledge(command("press #2", BUTTON))
        assert rec.candidate("done") is None


@pytest.mark.parametrize(
    "change",
    [dict(action="open"), dict(word=True), dict(word=0), dict(word=9), dict(text="other"), dict(label="Password")],
)
def test_a_modified_file_cannot_supply_arbitrary_commands_or_typed_values(change):
    doc = search().candidate("done").payload()
    doc["steps"][0].update(change)
    with pytest.raises(ValueError):
        Routine.read(doc)


@pytest.mark.parametrize("line", ["rightclick 94 14", "double 94 14", "scroll 94 14 0 -1", "drag 94 14 110 90"])
def test_complex_gestures_keep_the_target_only_as_a_hint(line):
    rec = Recording("weekly report", "FixtureApp")
    rec.acknowledge(command(line), hit=BUTTON)
    plan = Routine.read(rec.candidate("done").payload())
    assert plan.steps[0].payload() == dict(action="plan", role="AXButton", label="Search")
    assert plan.steps[0].resolve(table(BUTTON), plan.request) is None


def test_even_an_element_type_tagged_as_dictation_cannot_enter_history():
    rec = search()
    cmd = command('type #1 "Jev"', FIELD)
    cmd.args["dictation_id"] = "fixture"
    rec.acknowledge(cmd)
    assert rec.candidate("done") is None


def test_a_multi_word_search_and_its_return_replay_as_the_users_words_into_the_same_field():
    field = dict(FIELD, role="field")
    recording = Recording("search youtube for tame impala", "Microsoft Edge")
    recording.acknowledge(command('type #1 "tame impala"', field))
    recording.acknowledge(command("press return", field))
    doc = recording.candidate("done").payload()
    assert doc["steps"] == [
        dict(action="type", role="field", label="Search", word=4, words=2),
        dict(action="submit", role="field", label="Search"),
    ]
    restored = Routine.read(json.loads(json.dumps(doc)))
    live = table(dict(field, n=3), seq=2)
    assert [s.resolve(live, restored.request).raw for s in restored.steps] == ['type #3 "tame impala"', "press return"]


@pytest.mark.parametrize("typed", ["tame  impala", "impala tame", "tame impala band", "Tame impala"])
def test_typed_text_that_is_not_the_users_consecutive_words_is_never_saved(typed):
    recording = Recording("search youtube for tame impala", "Microsoft Edge")
    recording.acknowledge(command(f'type #1 "{typed}"', dict(FIELD, role="field")))
    assert recording.candidate("done") is None


def test_return_without_typing_first_stays_plan():
    recording = Recording("search for Jev", "FixtureApp")
    recording.acknowledge(command("press #2", BUTTON))
    recording.acknowledge(command("press return", BUTTON))
    assert recording.steps[-1].action == "plan"


@pytest.mark.parametrize(
    "steps",
    [
        [dict(action="submit", role="field", label="Search")],
        [dict(action="press", role="button", label="Search"), dict(action="submit", role="field", label="Search")],
        [
            dict(action="type", role="field", label="Search", word=3),
            dict(action="submit", role="field", label="Find"),
        ],
        [dict(action="type", role="field", label="Search", word=3, words=7)],
        [dict(action="type", role="field", label="Search", word=3, words=2)],
        [dict(action="press", role="button", label="Search", words=2)],
    ],
)
def test_a_submit_must_follow_typing_into_its_field_and_spans_stay_in_the_request(steps):
    with pytest.raises(ValueError):
        Routine.read(dict(request="search for Jev", target="FixtureApp", steps=steps))


def test_a_recorded_submit_presses_return_only_into_its_focused_field():
    from types import SimpleNamespace

    from glidepath.server.routines import submit_focus
    from glidepath.tasks.routines import Step

    step = Step("submit", "field", "Search")
    fresh = dict(after_cmd="c_000000000001", settled_ms=500)

    def session(focus):
        return SimpleNamespace(state=dict(ax_focus=focus), serial=1, state_t=10.0, focus_moved_t=0.0)

    assert submit_focus(session(dict(role="field", title="Search", **fresh)), step)
    assert not submit_focus(session(dict(role="field", title="Message", **fresh)), step)
    assert not submit_focus(session(dict(role="document", title="Search", **fresh)), step)
    assert not submit_focus(session(None), step)
