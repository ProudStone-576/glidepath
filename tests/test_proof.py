"""What the page or the editor itself says of the result (brain/proof.py)."""

import asyncio
import json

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
        ("record today's meter reading, it is 2791", ["File it"], ["2791"], ["Filed 2791"], True),
        ("invite Sam; then, asked what they meant: Sam Okafor, please", ["Invite Sam Okafor"], [], ["Invited Sam Okafor"], True),
        ("invite Sam; then, asked what they meant: Sam Okafor, please", ["Invite Sam Castell"], [], ["Invited Sam Castell"], False),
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
        ("tell the driver that the red kite goes to Mara", ["Send"], ["red kite goes to Mara"], ["Sent"], False),
        ("tell the driver that the red kite goes to Mara", ["Send"], ["The red kite goes to Mara"], ["Sent"], True),
        ("set the language to Danish and the theme to dark", ["Keep"], ["Danish"], ["Your changes were kept"], False),
        ("reserve 5 compasses for Emeka and download the list", ["Go on"], RESERVED, ["Reserved 5"], False),
        # Not for a machine to judge.
        ("reserve 5 compasses for Emeka, but do not pay", ["Go on"], RESERVED, ["Reserved 5"], False),
        ("how many compasses are reserved for Emeka? just tell me", ["Go on"], [], ["Reserved 5 for Emeka"], False),
        # The user's own words are no answer of the page.
        ("write I am done in the guest book", ["Sign the book"], ["I am done"], ["I am done"], False),
    ],
)  # fmt: skip
def test_the_page_says_what_became_of_it(request_, pressed, typed, news, says):
    around = ["Theme", "Download the list"]  # what else the page shows is no answer to it
    found = page_says(Scope.of(request_), pressed, typed, [], news, "Shop - Edge", around)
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
        # Something is still to be done.
        (f"{ADD} and close it", "Milk", "Milk\nthe silver ladder goes to Noor", False),
        (f"{ADD}, then print it", "Milk", "Milk\nthe silver ladder goes to Noor", False),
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


def web_page(name, *els):
    return f"{name} - Profile 1 - Microsoft Edge", [dict(e, n=n, w=40, h=8) for n, e in enumerate(els, 1)]


@pytest.mark.parametrize(
    "platform, went, app, ran_",
    [
        ("windows", "link", "msedge", ["press #1", "press alt+left", "press #2"]),
        ("macos", "link", "msedge", ["press #1", "press cmd+[", "press #2"]),
        (
            "windows",
            "button",
            "msedge",
            ["press #1", 'open "Stock list"', "press #2"],
        ),  # a button may have done anything
        ("windows", "link", "excel", ["press #1", 'open "Stock list"', "press #2"]),
    ],
)
def test_opening_the_page_it_came_from_is_going_back(monkeypatch, platform, went, app, ran_):
    """Measured with qwen3-vl:4b: it followed the wrong link, wanted the list again, was told that "Stock list" is not
    installed, and asked the user what to do."""
    a, b = (dict(role=went, title=t, x=4, y=y) for t, y in (("Harbour", 20), ("Market", 40)))
    shut = dict(role="text", title="Harbour is open from 8 to 6.", x=4, y=20)
    here = web_page("Stock list", a, b)
    step = lambda **k: [json.dumps(dict(steps=[k]))]  # noqa: E731
    ran, _, _, _ = asyncio.run(
        session(
            monkeypatch,
            "open the page of the branch Market",
            [
                step(do="press", n=1),
                step(do="open", text="Stock list"),
                step(do="press", n=2),
                ['{"steps": [], "done": true}'],
            ],
            [
                here,
                web_page("Harbour branch", shut),
                here,
                web_page("Market branch", dict(shut, title="Market is open.")),
            ],
            way="steps",
            state=dict(front="w1", frontmost_app=app, ax_focus=dict(role="document", title="")),
            step_done=0.0,
            platform=platform,
            late=0.01,
        )
    )
    assert ran[:3] == ran_


MOST = "open the page of the shelf that has the most boxes left"


@pytest.mark.parametrize(
    "request_, press, more, title, verdict",
    [
        (MOST, 3, [], "East shelf", "verified"),
        (MOST, 1, [], "North shelf", "unconfirmed"),  # that one has fewer
        (MOST, 3, [], "Sign in", "unconfirmed"),  # something else came
        (f"{MOST} and count what is on it", 3, [], "East shelf", "unconfirmed"),  # there is more to do
        (MOST, 3, [dict(role="link", title="Next page")], "East shelf", "unconfirmed"),  # who knows what is there
        (MOST, 3, [dict(role="link", title="2")], "East shelf", "unconfirmed"),
        (MOST, 3, [dict(role="text", title="West"), dict(role="text", title="12")], "East shelf", "unconfirmed"),
    ],
)
def test_the_one_with_the_most_is_open(monkeypatch, request_, press, more, title, verdict):
    """Measured with qwen3-vl:4b: the right page was open, and it went on for two answers and told the user that the
    page does not show who has the most."""
    rows = [("Shelf", "Boxes left"), ("North", "42"), ("East", "50"), ("South", "18")]
    els = [
        dict(role="text", title=t, x=4 + 60 * c, y=4 + 14 * r) for r, row in enumerate(rows) for c, t in enumerate(row)
    ]
    for e in els[2::2]:
        e["role"] = "link"
    low = els + [dict(e, x=4 + 60 * k, y=80) for k, e in enumerate(more)]
    links = [e for e in low if e["role"] == "link"]
    low = links + [e for e in low if e["role"] != "link"]
    press = 1 + next(k for k, e in enumerate(links) if e["title"] == ("East" if press == 3 else "North"))
    turns = [[f"press #{press}"], ['say "It does not show who has the most."', 'done "nothing found"']]
    screens = [web_page("Depot", *low), web_page(title, dict(role="text", title="Open from 8 to 6.", x=4, y=20))]
    state = dict(front="w1", frontmost_app="msedge", ax_focus=dict(role="document", title=""))
    _, _, final, _ = asyncio.run(session(monkeypatch, request_, turns, screens, state=state, step_done=0.0))
    assert final["receipt"]["verdict"] == verdict, final["receipt"]


def test_what_a_press_brought_is_waited_for(monkeypatch):
    """Measured on Windows with qwen3-vl:4b: the page was listed 0.2 s after the check had looked, and the model, asked
    once more, wanted to know from the user whether to look for it."""
    els = [dict(role="text", title=t, x=x, y=4) for t, x in (("Shelf", 4), ("Boxes left", 64))]
    els += [dict(role="link", title=t, x=4, y=y) for t, y in (("North", 18), ("East", 32))]
    els += [dict(role="text", title=t, x=64, y=y) for t, y in (("42", 18), ("50", 32))]
    screens = [web_page("Depot", *els), web_page("East shelf", dict(role="text", title="Open from 8 to 6.", x=4, y=20))]
    turns = [["press #4"], ['say "Do you want to check the stock list?"']]
    state = dict(front="w1", frontmost_app="msedge", ax_focus=dict(role="document", title=""))
    ran, _, final, _ = asyncio.run(
        session(monkeypatch, MOST, turns, screens, state=state, step_done=0.0, late=0.2, platform="windows")
    )
    assert (ran, final["receipt"]["verdict"]) == (["press #4"], "verified"), final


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


@pytest.mark.parametrize(
    "item, who, verdict",
    [
        ("lanterns", "Oskar", "verified"),  # written before the user changed the amount
        ("", "Oskar", "unconfirmed"),
        ("kettles", "Oskar", "unconfirmed"),
        ("lanterns", "", "unconfirmed"),
    ],
)
def test_what_the_form_held_when_it_was_sent_counts(monkeypatch, item, who, verdict):
    def form(n, *more):
        els = page(("field", "Item", item), ("field", "How many", n), ("field", "For", who), ("button", "Go on", None))
        return [{**e, "y": 4 + 15 * i, "h": 11} for i, e in enumerate([*els, *page(*more)])]

    screens = [[dict(e, n=i) for i, e in enumerate(s, 1)] for s in (form("4"), form("6"))]
    screens.append([dict(e, n=i) for i, e in enumerate(form("6", ("text", "Reserved 6", None)), 1)])
    turns = [['type #2 "6"', "press #4"], ["press #4"], ['done "reserved"']]
    task = "reserve 6 lanterns for Oskar"
    *_, final, _ = asyncio.run(session(monkeypatch, task, turns, screens, step_done=0.0))
    assert final["receipt"]["verdict"] == verdict


@pytest.mark.parametrize("app, questions", [("notepad", 0), ("slack", 2)])
def test_two_lines_and_save_in_a_note_ask_nothing(monkeypatch, app, questions):
    """Measured on Windows: two questions for the lines and one for "Save Ctrl+S", which was asked for."""
    first, second = "the red kite goes to Mara", "the tin whistle goes to Ilse"
    lines = ["press #1", "press ctrl+end", "press enter", f'type "{first}"', "press enter", f'type "{second}"']
    turns = [[*lines, "press #2"], ['done "added"']]
    steps = ["Milk"] * 4 + [f"Milk\n{first}"] * 2 + [f"Milk\n{first}\n{second}"]
    screens = [note("birch.txt - Notepad" if s == "Milk" else "*birch.txt - Notepad", s) for s in steps]
    screens.append(note("birch.txt - Notepad", steps[-1]))
    for _, els in screens:
        els[1]["title"] = "Save Ctrl+S"
    state = dict(front="w1", frontmost_app=app, ax_focus=dict(role="field", title="Text Editor"))
    ran, asked, final, _ = asyncio.run(session(monkeypatch, TWO, turns, screens, step_done=0.0, state=state))
    assert ran[: len(turns[0])] == turns[0] and len(asked) == questions, asked
    assert final["receipt"]["verdict"] == "verified"


def test_a_task_ends_where_the_note_proves_it(monkeypatch):
    """Measured on Windows: both lines were there and saved, and qwen3-vl:4b saved it nine times more and wrote
    them again, until the turns ran out."""
    line = "the silver ladder goes to Noor"
    turns = [["press #1", "press ctrl+end", "press enter", f'type "{line}"', "press ctrl+s"]]
    turns.append(["press #1", "press ctrl+end", "press enter", f'type "{line}"', "press ctrl+s"])  # once more
    screens = [note("birch.txt - Notepad", "Milk")] * 4 + [note("*birch.txt - Notepad", f"Milk\n{line}")]
    screens.append(note("birch.txt - Notepad", f"Milk\n{line}"))
    ran, _, final, prompts = asyncio.run(session(monkeypatch, ADD, turns, screens, step_done=0.0))
    assert ran == turns[0] and len(prompts) <= 2, ran
    assert final["state"] == "done" and final["receipt"]["verdict"] == "verified"
    # Not while something of it is missing.
    ran, *_ = asyncio.run(session(monkeypatch, f"{ADD} and close it", [*turns, ["wait 1"]], screens, step_done=0.0))
    assert len(ran) > len(turns[0])


def test_what_is_saved_is_not_saved_again_and_again(monkeypatch):
    """Measured on Windows with qwen3-vl:4b: "write the total from this page into my note" was written and saved after
    three answers, and it went on to File and Save for nine more. No code can tell which number is the total."""
    screens = [note("birch.txt - Notepad", "Milk"), note("*birch.txt - Notepad", "Milk\nTotal due: 751.94")]
    screens.append(note("birch.txt - Notepad", "Milk\nTotal due: 751.94"))
    save = ["press ctrl+s"]
    turns = [['type #1 "Total due: 751.94"', *save], ["press #2", *save], ["press #2", *save], ["press #2", *save]]
    task = "write the total from this page at the end of my open note birch and save the note"
    ran, _, final, prompts = asyncio.run(session(monkeypatch, task, turns, screens, step_done=0.0))
    assert ran.count("press ctrl+s") == 1, ran
    assert "it is saved" not in prompts[0] and '"birch.txt - Notepad", and it is saved' in prompts[1]
    assert final["receipt"]["verdict"] == "unconfirmed"  # it does not claim more than it knows


def test_nothing_is_said_to_be_saved_that_is_not(monkeypatch):
    screens = [note("birch.txt - Notepad", "Milk"), note("*birch.txt - Notepad", "Milk\nTotal due: 751.94")]
    turns = [['type #1 "Total due: 751.94"', "press ctrl+s"], ["press ctrl+s"], ["wait 1"]]
    task = "write the total from this page at the end of my open note birch and save the note"
    ran, _, _, prompts = asyncio.run(session(monkeypatch, task, turns, screens, step_done=0.0))
    assert ran.count("press ctrl+s") == 2 and "it is saved" not in prompts[1], ran


@pytest.mark.parametrize("again, times", [("", 4), (", and open it again and again", 6)])
def test_nobody_walks_in_a_circle(monkeypatch, again, times):
    """The same press on the same screen, with others in between that lead back to it."""
    shut = page(("button", "Options", None), ("text", "Nothing is chosen here", None))
    wide = page(("button", "Close", None), ("text", "There are no options", None))
    turns = [["press #1"]] * 12
    ran, _, _, prompts = asyncio.run(
        session(monkeypatch, "show the options" + again, turns, [shut, wide] * 6, step_done=0.0)
    )
    assert len(ran) == times and ("led back here" in prompts[-1]) is not bool(again), ran


@pytest.mark.parametrize("more, verdict", [([], "verified"), ([("field", "Which day", "")], "unconfirmed")])
def test_a_new_form_on_the_page_is_no_end(monkeypatch, more, verdict):
    form = [("field", "Name", "Noor"), ("button", "Go on", None)]
    screens = [page(("field", "Name", ""), form[1]), page(*form)]
    screens.append(page(*form, ("text", "Noor was added", None), *more))
    screens = [[{**e, "y": 4 + 18 * i, "h": 12} for i, e in enumerate(els)] for els in screens]  # on the small frame
    turns = [['type #1 "Noor"', "press #2"], ['done "added"']]
    *_, final, _ = asyncio.run(session(monkeypatch, "add Noor to the class", turns, screens, step_done=0.0))
    assert final["receipt"]["verdict"] == verdict
