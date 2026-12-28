"""File work the request says exactly runs without a model, a part at a time,
and each part is read back from the list before the next (brain/filework.py)."""

import asyncio

import pytest
from test_scope import session

from glidepath.brain.filework import FileWork, Part, read, same_file
from glidepath.elements import parse_table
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
    assert work.next(files("amber", window="Cedar - File Explorer")) == []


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
        session(monkeypatch, "delete the file cedar", [["wait 1"]], [before, before, after], direct=True)
    )
    assert [line.split()[0] for line in ran[:2]] == ["click", "press"] and "delete" in ran[1]
    assert len(asked) == 1 and not prompts and final["state"] == "done", (asked, prompts, final)
    ran, asked, *_ = asyncio.run(
        session(
            monkeypatch, "delete the file cedar", [["wait 1"]], [before], direct=True, answer=lambda question: False
        )
    )
    assert len(asked) == 1 and not any("delete" in line for line in ran)
