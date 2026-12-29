"""File work the request says exactly runs without a model, a part at a time,
and each part is read back from the list before the next (brain/filework.py)."""

import asyncio

import pytest
from brain_host import as_brain_host
from test_scope import session

from glidepath.brain.filework import FileWork, Part, another, read, same_file
from glidepath.elements import parse_table
from glidepath.instant import match_one
from glidepath.safety.scope import ON_ASKING, MEANWHILE


@pytest.mark.parametrize(
    "request_, parts",
    [
        ("rename the file birch to amber", [Part("rename", "birch", "amber")]),
        ("Please rename birch.txt to amber.txt.", [Part("rename", "birch.txt", "amber.txt")]),
        ('rename "my notes" to "old notes"', [Part("rename", "my notes", "old notes")]),
        ("delete the file cedar", [Part("delete", "cedar")]),
        ("could you delete the folder Old Stuff", [Part("delete", "Old Stuff")]),
        ("make a new folder called Trip here", [Part("make", "Trip")]),
        ("open the folder Trip", [Part("open", "Trip")]),
        (
            "make a folder called Cedar here and move the file amber into it",
            [Part("make", "Cedar"), Part("move", "amber", "Cedar")],
        ),
        (
            "put plan.txt into the folder Trip, then rename it to old",  # which one, is not said
            [],
        ),
        # Anything else is the planner's.
        ("delete the invoice and tell me what it said", []),
        ("delete all files", [Part("delete", "all files")]),  # and there is none of that name
        ("don't delete the file cedar", []),
        ("rename the file birch to amber but leave the others alone", []),
        ("open the calculator", []),
        ("how do I rename a file?", []),
        ("move everything I no longer need for the trip into the folder Old", []),
        ("", []),
    ],
)
def test_only_plain_file_work_is_read(request_, parts):
    assert read(request_) == parts


def test_a_change_of_the_new_name_counts_and_any_other_change_is_the_planners():
    said = lambda then: read(f"rename the file heron to amber{MEANWHILE}{then}")  # noqa: E731
    assert said("no, call it ember") == [Part("rename", "heron", "ember")]
    assert said("sorry, make that oak") == [Part("rename", "heron", "oak")]
    assert said("no, the other one") == [] and said("stop, don't") == []
    assert read(f"delete the file{ON_ASKING}cedar") == []


@pytest.mark.parametrize(
    "shown, said, same",
    [
        ("birch", "birch.txt", True),  # Explorer hides the endings
        ("birch.txt", "birch", True),
        ("Birch", "birch", True),
        ("birch.txt", "birch.md", False),
        ("birch 2", "birch", False),
    ],
)
def test_a_name_with_and_without_its_ending(shown, said, same):
    assert same_file(shown, said) is same


def files(*names, folders=(), window="work - File Explorer"):
    els = []
    for i, name in enumerate([*folders, *names]):
        y, kind = 200 + 24 * i, "File folder" if name in folders else "Text Document"
        els.append(dict(role="row", title=name, x=200, y=y, w=600, h=22))
        els.append(dict(role="field", title="Name", value=name, x=220, y=y + 2, w=200, h=18))
        els.append(dict(role="field", title="Type", value=kind, x=440, y=y + 2, w=100, h=18))
    els = [dict(e, n=n) for n, e in enumerate(els, 1)]
    return parse_table(dict(table="t1", frame_seq=1, frame=[1024, 768], elements=els, window=window))


def test_a_folder_is_made_and_the_file_goes_into_it():
    work = FileWork("make a folder called Cedar here and move the file amber into it")
    make = work.next(files("amber", "ember"))
    assert make == ["press ctrl+shift+n", "wait 400", 'type "Cedar"', "press enter"]
    assert work.next(files("amber", "ember")) == ["wait 700"]  # not in the list yet: one more look
    move = work.next(files("amber", "ember", folders=["Cedar"]))
    assert move == ["click 320 235", "press ctrl+x", "double 320 211", "wait 500", "press ctrl+v"]
    assert work.next(files("amber", window="Cedar - File Explorer"))[0].startswith('done "make a folder')
    assert work.finished and work.seen == [
        "the folder “Cedar” is in the list now",
        "“amber” is in the folder “Cedar” now",
    ]
    assert work.next(files("amber", window="Cedar - File Explorer")) == []


def test_an_empty_list_is_looked_at_twice_before_a_file_counts_as_deleted():
    work = FileWork("delete the file cedar")
    assert work.next(files("cedar")) == ["click 320 211", "press delete"]
    assert work.next(files()) == ["wait 700"] and not work.finished
    assert work.next(files())[0].startswith("done") and work.finished


def test_what_did_not_come_about_is_for_the_planner():
    work = FileWork("rename the file birch to amber")
    assert work.next(files("birch", "ember"))[1:] == ["press f2", 'type "amber"', "press enter"]
    assert work.next(files("birch", "ember")) == ["wait 700"]
    assert work.next(files("birch", "ember")) == [] and work.next(files("amber", "ember")) == []


@pytest.mark.parametrize(
    "request_, table",
    [
        ("rename the file birch to amber", files("birch", "amber")),  # taken
        ("rename the file birch to amber", files("ember")),  # not here
        ("delete the file birch", files("birch.txt", "birch.md")),  # which one?
        ("move the file birch into oak", files("birch", "oak")),  # oak is no folder
        ("make a folder called oak", files("birch", folders=["oak"])),
        ("make a folder called oak", files(window="Inbox - Mail")),
    ],
)
def test_what_is_not_sure_is_for_the_planner(request_, table):
    work = FileWork(request_)
    assert work.parts and work.next(table) == []


def test_a_file_that_was_renamed_already_gets_the_name_the_user_said_since():
    work = FileWork("rename the file heron to amber")
    assert 'type "amber"' in work.next(files("heron", "keep"))
    work.change(f"rename the file heron to amber{MEANWHILE}no, call it ember")
    lines = work.next(files("amber", "keep"))
    assert lines[0] == "click 320 211" and 'type "ember"' in lines
    assert work.next(files("ember", "keep")) == ['done "no, call it ember"']


def test_the_model_is_not_asked_and_deleting_still_asks_the_user(monkeypatch):
    def screen(*names):
        return [
            dict(e, n=n)
            for n, e in enumerate(
                (
                    e
                    for i, name in enumerate(names)
                    for e in (
                        dict(role="row", title=name, x=4, y=10 + 24 * i, w=110, h=20),
                        dict(role="field", title="Name", value=name, x=6, y=12 + 24 * i, w=50, h=16),
                    )
                ),
                1,
            )
        ]

    before, after = screen("cedar", "keep"), screen("keep")
    ran, asked, final, prompts = asyncio.run(
        session(
            monkeypatch, "delete the file cedar", [["wait 1"]], [before, before, after], direct=True, step_done=None
        )
    )
    assert [line.split()[0] for line in ran[:2]] == ["click", "press"] and "delete" in ran[1]
    assert len(asked) == 1 and not prompts and final["state"] == "done", (asked, prompts, final)
    assert final["receipt"]["verdict"] == "verified" and "no longer in the list" in str(final), final
    ran, asked, *_ = asyncio.run(
        session(
            monkeypatch, "delete the file cedar", [["wait 1"]], [before], direct=True, answer=lambda question: False
        )
    )
    assert len(asked) == 1 and not any("delete" in line for line in ran)


@pytest.mark.parametrize(
    "answer, what",
    [("", None), ("the june one", "invoice june"), ("June", "invoice june"), ("both", None), ("the second", None)],
)
def test_which_one_is_asked_when_two_fit(answer, what):
    work = FileWork("delete the invoice" + (ON_ASKING + answer if answer else ""))
    lines = work.next(files("invoice april", "holiday", "invoice june"))
    if what:
        assert lines == ["click 320 259", "press delete"]
        assert work.next(files("invoice april", "holiday"))[0].startswith("done")
    else:
        asked = ['say "Which one do you mean: invoice april or invoice june?"']
        assert lines == ([] if answer else asked) and work.asks is not bool(answer)


def test_one_that_is_called_nearly_so_is_for_the_planner():
    assert FileWork("delete the invoice").next(files("invoice april", "holiday")) == []


def explorer(*names, chosen=""):
    els = [dict(role="button", title="Delete", x=60, y=2, w=30, h=8)]
    for i, name in enumerate(names):
        state = "selected" if name == chosen else ""
        els.append(dict(role="row", title=name, value=state, x=4, y=20 + 12 * i, w=110, h=10))
    return [dict(e, n=n) for n, e in enumerate(els, 1)]


@pytest.mark.parametrize("line", ["press #1", "press delete"])
def test_a_delete_is_about_the_row_that_was_chosen(monkeypatch, line):
    """The button says only "Delete": which of two invoices, the row says that was pressed before it."""
    names = "invoice april", "invoice june", "holiday"
    before, chosen = explorer(*names), explorer(*names, chosen="invoice april")
    run = lambda *a: asyncio.run(session(monkeypatch, *a, step_done=0.0))  # noqa: E731
    ran, asked, *_ = run("delete the invoice", [["press #2"], [line], ["wait 1"]], [before, chosen])
    assert line not in ran and not asked and any(r.startswith('say "Which one do you mean: ') for r in ran), ran
    request = f"delete the invoice{ON_ASKING}the june one"
    ran, asked, _, prompts = run(request, [["press #2"], [line], ["wait 1"]], [before, chosen])
    assert line not in ran and not asked and 'the user means "invoice june"' in prompts[2], (ran, prompts[2:])


def in_explorer(*names):
    els = []
    for i, name in enumerate(names):
        els.append(dict(role="row", title=name, x=4, y=10 + 24 * i, w=110, h=20))
        els.append(dict(role="field", title="Name", value=name, x=6, y=12 + 24 * i, w=50, h=16))
    return [dict(e, n=n) for n, e in enumerate(els, 1)]


def on_windows(monkeypatch, request, *screens, yes=True):
    as_brain_host(monkeypatch, "windows")
    run = session(monkeypatch, request, [["wait 1"]], screens, direct=True, step_done=None, answer=lambda q: yes)
    ran, asked, *_ = asyncio.run(run)
    return ran, asked


def test_choosing_a_file_does_not_ask_and_deleting_it_asks_once_and_says_what(monkeypatch):
    """Measured on Windows: the user was asked at the click, "click 444 278 (field "Name")", since the task said
    "delete", and where the client did not say what has the keyboard the file went without a question."""
    before = in_explorer("old", "keep")
    ran, asked = on_windows(monkeypatch, "delete old.txt", before, before, in_explorer("keep"))
    assert ran[:2] == ["click 31 20", "press delete"] and len(asked) == 1, (ran, asked)
    assert asked[0].startswith("Delete “old.txt”. press delete"), asked
    ran, asked = on_windows(monkeypatch, "delete old.txt", before, yes=False)
    assert "press delete" not in ran and len(asked) == 1, (ran, asked)


def test_a_no_to_the_new_name_takes_it_out_of_the_box_again(monkeypatch):
    """The box holds what was typed, and Explorer keeps it as the name once the box loses the keyboard."""
    before = in_explorer("old", "keep")
    ran, asked = on_windows(monkeypatch, "rename the file old to oak", before, yes=False)
    assert ran[:4] == ["click 31 20", "press f2", 'type "oak"', "press escape"], ran
    assert len(asked) == 1 and asked[0].startswith("Rename “old” to “oak”. press enter"), asked
    ran, asked = on_windows(
        monkeypatch, "rename the file old to oak", before, before, in_explorer("oak", "keep"), yes=True
    )
    assert "press enter" in ran and "press escape" not in ran and len(asked) == 1, (ran, asked)


@pytest.mark.parametrize("said", ["open the file old", "open the folder Trip", "open the document old"])
def test_a_file_is_not_an_app_of_that_name(said):
    assert match_one(said) is None
    assert match_one("open file explorer").text == "file explorer" and match_one("open notepad").text == "notepad"


def with_open_box(name, box, *others):
    """Explorer while a file gets a new name: its row, and in it a box with what was typed."""
    els = [
        dict(role="row", title=name, x=4, y=10, w=110, h=20),
        dict(role="field", title=box, value=box, x=6, y=12, w=50, h=16),
    ]
    for i, other in enumerate(others, 1):
        els.append(dict(role="row", title=other, x=4, y=10 + 24 * i, w=110, h=20))
        els.append(dict(role="field", title="Name", value=other, x=6, y=12 + 24 * i, w=50, h=16))
    return [dict(e, n=n) for n, e in enumerate(els, 1)]


def test_a_change_of_mind_while_the_box_was_open(monkeypatch):
    """Measured on Windows: the box still held the first name, the model was asked, and it renamed another file."""
    request = f"rename the file indigo to cedar{MEANWHILE}no, call it heron"
    before, box = in_explorer("indigo", "keep"), with_open_box("indigo", "cedar", "keep")
    screens = [box, before, before, before, before, before, in_explorer("heron", "keep")]
    ran, _ = on_windows(monkeypatch, request, *screens)
    assert ran[:6] == ["press escape", "wait 400", "click 31 20", "press f2", 'type "heron"', "press enter"], ran
    # The first name was given already.
    named = in_explorer("cedar", "keep")
    ran, _ = on_windows(monkeypatch, request, named, named, named, named, in_explorer("heron", "keep"))
    assert ran[:4] == ["click 31 20", "press f2", 'type "heron"', "press enter"], ran


@pytest.mark.parametrize(
    "request_, do, chosen, meant",
    [
        ("rename the file indigo to cedar", "rename", "keep", "indigo"),
        ("rename the file indigo to cedar", "rename", "indigo", ""),
        ("open the folder work and rename indigo.txt to cedar.txt, then tell me", "rename", "keep", "indigo"),
        (
            f"rename the file heron to indigo{MEANWHILE}no, call it fjord",
            "rename",
            "keep",
            "indigo",
        ),  # called that since
        (f"rename the file heron to indigo{MEANWHILE}no, call it fjord", "rename", "indigo", ""),
        ("rename the oldest file to cedar", "rename", "keep", ""),  # which one that is, no name says
        ("rename the file fjord to cedar", "rename", "keep", ""),  # it is not in view
        ("move the file indigo into the folder old", "cut", "keep", "indigo"),
        ("move the file indigo into the folder old", "cut", "indigo", ""),
        ("move the newest file into the folder indigo", "cut", "keep", ""),
        ("write hello in the note indigo", "rename", "keep", ""),
    ],
)
def test_the_file_the_user_named_is_known(request_, do, chosen, meant):
    assert another(request_, do, chosen, ["indigo", "keep"]) == meant


@pytest.mark.parametrize("first, lines", [("press f2", ['type "cedar"', "press enter"]), ("press ctrl+x", [])])
def test_another_file_than_the_one_the_user_named_is_left_alone(monkeypatch, first, lines):
    screen = in_explorer("indigo", "keep")
    request = (
        "rename the file indigo to cedar and say hello" if lines else "move the file indigo into old and say hello"
    )
    turns = [["click 31 44", first, *lines], ["wait 1"]]
    ran, asked, _, prompts = asyncio.run(session(monkeypatch, request, turns, [screen], step_done=0.0))
    assert first not in ran and not set(lines) & set(ran) and not asked, ran
    assert 'the user means "indigo"' in prompts[1]
    turns[0][0] = "click 31 20"
    ran, *_ = asyncio.run(session(monkeypatch, request, turns, [screen], step_done=0.0))
    assert first in ran, ran


@pytest.mark.parametrize(
    "app, direct, asks", [("explorer", True, False), ("slack", True, True), ("explorer", False, True)]
)
def test_a_name_the_user_dictated_is_given_without_a_question(monkeypatch, app, direct, asks):
    """Only in Explorer, and only when code wrote the lines: a name that a model gives still asks."""
    as_brain_host(monkeypatch, "windows")
    before, after = in_explorer("old", "keep"), in_explorer("oak", "keep")
    state = dict(frontmost_app=app, front="w1", ax_focus={"role": "field", "title": "oak"})
    turns = [["click 31 20", "press f2", 'type "oak"', "press enter"], ["wait 1"]]
    screens = [before, before, before, before, after]
    run = session(monkeypatch, "rename the file old to oak", turns, screens, direct=direct, step_done=0.0, state=state)
    ran, asked, *_ = asyncio.run(run)
    assert ran[:4] == turns[0] and bool(asked) is asks, (ran, asked)
