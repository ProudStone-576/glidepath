"""What the page or the editor itself says of the result (brain/proof.py)."""

import asyncio

import pytest
from test_scope import page, session

from glidepath.brain.proof import note_saved, page_says
from glidepath.safety.scope import Scope

RESERVED = ["compass", "5", "Emeka"]


@pytest.mark.parametrize(
    "request_, pressed, typed, news, says",
    [
        ("put Noor on the list for the class", ["Put on the list"], ["Noor"], ["Noor is on the list."], True),
        ("write hello in the guest book", ["Sign the book"], ["hello"], ["Signed. Thank you."], True),
        ("reserve 5 compasses for Emeka", ["Go on"], RESERVED, ["Reserved 5"], True),
        ("reserve 4 for Emeka; then, while that was being done: make that 5", ["Go on"], ["5", "Emeka"], ["Reserved 5"], True),
        # The page wants something, refuses, or speaks of something else.
        ("write hello in the guest book", ["Sign the book"], ["hello"], ["Thank you. Please add your name"], False),
        ("write hello in the guest book", ["Sign the book"], ["hello"], ["Signed.", "It could not be sent"], False),
        ("write hello in the guest book", ["Sign the book"], ["hello"], ["Page 2"], False),
        ("write hello in the guest book", ["Sign the book"], ["hello"], ["Thank you."], False),
        ("reserve 5 compasses for Emeka", ["Go on"], RESERVED, ["Reserved 35"], False),
        ("reserve 5 compasses for Emeka", ["Go on"], RESERVED, ["Are 5 reserved for Emeka?"], False),
        ("reserve 5 compasses for Emeka", ["Go on"], RESERVED, ["Will be reserved once you confirm"], False),
        # Something was left out, was not what the user said, or was sent twice.
        ("reserve 5 compasses for Emeka", ["Go on"], ["compass", "5"], ["Reserved 5"], False),
        ("reserve 5 compasses for Emeka", ["Go on"], [*RESERVED, "urgent"], ["Reserved 5"], False),
        ("reserve 4 for Emeka; then, while that was being done: make that 5", ["Go on"], ["4", "Emeka"], ["Reserved 4"], False),
        ("reserve 5 compasses for Emeka and log out", ["Go on"], RESERVED, ["Reserved 5"], False),
        ("reserve 5 compasses for Emeka", ["Go on", "Go on"], RESERVED, ["Reserved 5"], False),
        # Not for a machine to judge.
        ("reserve 5 compasses for Emeka, but do not pay", ["Go on"], RESERVED, ["Reserved 5"], False),
        ("how many compasses are reserved for Emeka? just tell me", ["Go on"], [], ["Reserved 5 for Emeka"], False),
        # The user's own words are no answer of the page.
        ("write I am done in the guest book", ["Sign the book"], ["I am done"], ["I am done"], False),
    ],
)  # fmt: skip
def test_the_page_says_what_became_of_it(request_, pressed, typed, news, says):
    found = page_says(Scope.of(request_), pressed, typed, [], news, "Shop - Edge")
    assert bool(found) is says
    assert not found or found in news


ADD = "add a last line to this note that says the silver ladder goes to Noor, then save it"
TWO = "add two more lines to this note, first the red kite goes to Mara and then the tin whistle goes to Ilse, and save it"
MOVED = "the dinner has moved to Thursday, correct the note and save it"
DINNER = "Dinner with Oskar on Friday. Bring the green hammock."


@pytest.mark.parametrize(
    "request_, before, now, right",
    [
        (ADD, "Milk", "Milk\nthe silver ladder goes to Noor", True),
        (ADD, "", "The silver ladder goes to Noor.", True),
        (TWO, "Milk", "Milk\nthe red kite goes to Mara\nthe tin whistle goes to Ilse", True),
        (MOVED, DINNER, DINNER.replace("Friday", "Thursday"), True),
        # It was there before, or something else of the note is gone.
        (ADD, "the silver ladder goes to Noor", "the silver ladder goes to Noor", False),
        (ADD, "Milk", "the silver ladder goes to Noor", False),
        (ADD, "Milk\nEggs", "Milk\nthe silver ladder goes to Noor", False),
        # Not where, not what, or not how often the user said.
        (ADD, "Milk", "the silver ladder goes to Noor\nMilk", False),
        (ADD, "Milk", "Milk\nthat says the silver ladder goes to Noor", False),
        (ADD, "Milk", "Milk\nthe silver ladder goes to", False),
        (ADD, "Milk", "Milk\nthe silver ladder goes to Noor\nthe silver ladder goes to Noor", False),
        (TWO, "Milk", "Milk\nthe tin whistle goes to Ilse\nthe red kite goes to Mara", False),
        (TWO, "Milk", "Milk\nthe red kite goes to Mara", False),
        (MOVED, DINNER, DINNER.replace("Oskar", "Thursday"), False),
        (MOVED, DINNER, DINNER + "\nDinner on Thursday", False),
        (MOVED, DINNER, DINNER.replace("Friday", "Thursday").replace("green", ""), False),
        # Read somewhere else, or a place among the others: nothing here can tell.
        ("write the total from this page in my note birch and save it", "Paid:", "Paid:\nTotal: 150", False),
        ("add milk as the second line and save it", "Eggs\nBread", "Eggs\nBread\nmilk", False),
        ("add milk to this note, but do not save it", "Eggs", "Eggs\nmilk", False),
        ("add milk to this note", "Eggs", "Eggs\nmilk", False),  # nothing was said of saving
    ],
)  # fmt: skip
def test_a_note_says_what_the_user_dictated(request_, before, now, right):
    assert bool(note_saved(Scope.of(request_), before, now, "birch.txt - Notepad")) is right
    assert not note_saved(Scope.of(request_), before, now, "*birch.txt - Notepad")  # not saved


def note(title, text):
    return title, [
        dict(n=1, role="field", title="Text Editor", value=text, x=4, y=4, w=90, h=60),
        dict(n=2, role="menuitem", title="File", value=None, x=4, y=70, w=20, h=10),
    ]


LINE = "the silver ladder goes to Noor"
WROTE = [["press #1", "press ctrl+end", "press enter", f'type "{LINE}"', "press ctrl+s"], ['done "added"']]


@pytest.mark.parametrize(
    "turns, titles, verdict",
    [
        (WROTE, ("*birch.txt - Notepad", "birch.txt - Notepad"), "verified"),
        # The mark is still there, or this editor never showed one: who knows whether it is saved.
        (WROTE, ("*birch.txt - Notepad", "*birch.txt - Notepad"), "unconfirmed"),
        (WROTE, ("birch.txt - Writer", "birch.txt - Writer"), "unconfirmed"),
        # Never saved, whatever the title says.
        ([WROTE[0][:-1], WROTE[1]], ("*birch.txt - Notepad", "birch.txt - Notepad"), "unconfirmed"),
    ],
)
def test_a_saved_note_is_confirmed_by_its_editor(monkeypatch, turns, titles, verdict):
    old = titles[1].lstrip("*")
    screens = [note(old, "Milk")] * 4 + [note(titles[0], f"Milk\n{LINE}"), note(titles[1], f"Milk\n{LINE}")]
    ran, _, final, _ = asyncio.run(session(monkeypatch, ADD, turns, screens, step_done=0.0))
    assert ran[: len(turns[0])] == turns[0]
    assert final["receipt"]["verdict"] == verdict
    if verdict == "verified":
        assert LINE in final["receipt"]["evidence"] and "saved" in final["receipt"]["evidence"]


@pytest.mark.parametrize("more, verdict", [([], "verified"), ([("field", "Which day", "")], "unconfirmed")])
def test_a_new_form_on_the_page_is_no_end(monkeypatch, more, verdict):
    form = [("field", "Name", "Noor"), ("button", "Go on", None)]
    screens = [page(("field", "Name", ""), form[1]), page(*form)]
    screens.append(page(*form, ("text", "Noor was added", None), *more))
    screens = [[{**e, "y": 4 + 18 * i, "h": 12} for i, e in enumerate(els)] for els in screens]  # on the small frame
    turns = [['type #1 "Noor"', "press #2"], ['done "added"']]
    *_, final, _ = asyncio.run(session(monkeypatch, "add Noor to the class", turns, screens, step_done=0.0))
    assert final["receipt"]["verdict"] == verdict
