"""Commits are judged by what the action does to content the agent put in,
not by the words in the line, the target or the task (safety/consequence.py)."""

import pytest

from glidepath.commands import Command
from glidepath.safety.consequence import (
    PASTED,
    PENDING_CAP,
    PendingContent,
    commit_reason,
    content_added,
)


def cmd(verb, **args):
    return Command(verb, args, raw=f"{verb} {args}")


FIELD = {"role": "field", "title": "Type here"}
BUTTON = {"role": "button", "title": ""}
SEARCH = {"role": "AXSearchField", "title": "Search"}
PAGE = {"role": "document", "title": "Chat"}


def typed(text="check this out", window="w1"):
    p = PendingContent()
    p.add(window, text, "field")
    return p


@pytest.mark.parametrize(
    "line, targets",
    [
        (cmd("press", keys=["return"]), [FIELD]),
        (cmd("press", keys=["return"]), []),  # focus unknown
        (cmd("hold", key="return"), [FIELD]),
        (cmd("press", keys=["control", "m"]), [FIELD]),
        (cmd("press", keys=["space"]), [BUTTON]),
        (cmd("press", keys=["space"]), []),
        (cmd("click", x=1, y=1), [BUTTON]),
        (cmd("click", x=1, y=1), [PAGE]),  # an unlabeled icon hit-tests to the page
        (cmd("click", x=1, y=1), []),
        (cmd("double", x=1, y=1), []),
        (cmd("drag", x1=1, y1=1, x2=2, y2=2), []),
        (cmd("el_press", el=7, element=BUTTON), []),
        (cmd("release", key="mouse"), []),
    ],
)
def test_actions_that_can_submit_pending_content_are_commits(line, targets):
    assert commit_reason(line, typed(), targets).startswith("submits content")


def test_release_all_is_a_commit_only_with_the_mouse_down():
    line = cmd("release", key="all")
    assert commit_reason(line, typed(), [], mouse_held=True)
    assert commit_reason(line, typed(), [], mouse_held=False) is None


@pytest.mark.parametrize(
    "line, targets",
    [
        (cmd("press", keys=["space"]), [FIELD]),  # a space typed in the box
        (cmd("click", x=1, y=1), [FIELD]),  # moving into another field
        (cmd("el_press", el=6, element=FIELD), []),
        (cmd("press", keys=["left"]), [FIELD]),
        (cmd("scroll", x=1, y=1, dx=0, dy=3), []),
        (cmd("type", text="more words"), [FIELD]),
        (cmd("press", keys=["return"]), [SEARCH]),  # a platform-reported search field
    ],
)
def test_actions_that_cannot_submit_are_not(line, targets):
    assert commit_reason(line, typed(), targets) is None


def test_nothing_pending_nothing_to_commit():
    assert commit_reason(cmd("press", keys=["return"]), PendingContent(), []) is None
    assert commit_reason(cmd("click", x=1, y=1), PendingContent(), [BUTTON]) is None


def test_text_with_a_line_break_commits_its_own_content():
    reason = commit_reason(cmd("type", text="check this out\n"), PendingContent(), [FIELD])
    assert reason and '"check this out"' in reason
    assert commit_reason(cmd("type", text="\n"), PendingContent(), [FIELD]) is None


def test_the_prompt_shows_what_would_be_submitted():
    reason = commit_reason(cmd("press", keys=["return"]), typed("see you at 6"), [FIELD])
    assert '"see you at 6"' in reason and 'field "Type here"' in reason


@pytest.mark.parametrize("keys", [["control", "v"], ["cmd", "v"], ["shift", "insert"]])
def test_a_paste_is_content(keys):
    assert content_added(cmd("press", keys=keys)) == PASTED


def test_typed_content_is_what_follows_the_last_line_break():
    assert content_added(cmd("type", text="hi\nthere")) == "there"
    assert content_added(cmd("type", text="hi\n")) is None
    assert content_added(cmd("type", text="v"), held={"control"}) == PASTED


def test_a_commit_clears_its_window_only_and_can_be_undone():
    p = PendingContent()
    p.add("chat", "check this out")
    p.add("browser", "tame impala")
    p.committed("chat")
    assert [e.window for e in p.entries] == ["browser"]
    p.not_run()  # the client refused it: the text is still in the chat box
    assert {e.window for e in p.entries} == {"chat", "browser"}
    p.committed("chat")
    p.settled()  # another line ran: no undo any more
    p.not_run()
    assert [e.window for e in p.entries] == ["browser"]


def test_content_recorded_under_a_stale_window_stays_pending():
    p = PendingContent()
    p.add("browser", "check this out")  # recorded before the chat's window report arrived
    p.committed("chat")
    assert p.pending()  # more prompts, never fewer


def test_too_much_content_to_list_still_counts():
    p = PendingContent()
    for i in range(PENDING_CAP + 1):
        p.add(f"w{i}", "x")
    p.committed("w1")
    assert p.overflow and commit_reason(cmd("press", keys=["return"]), p, [FIELD])


def test_the_question_does_not_say_this_task_wrote_what_an_earlier_one_did():
    p = typed("ember")
    p.new_task()
    why = commit_reason(cmd("click", x=1, y=1), p, [BUTTON])
    assert why.startswith('may submit content typed or pasted earlier: "ember"')  # asked all the same
    # Its own text counts as before, also beside older text.
    p.add("w1", "amber", "field")
    assert commit_reason(cmd("click", x=1, y=1), p, [BUTTON]).startswith("submits content typed or pasted in this task")
    older = typed("ember")
    older.new_task()
    own = commit_reason(cmd("type", text="hi\n"), older, [FIELD])
    assert own.startswith("submits content typed or pasted in this task")


def left_behind(text="Wanda", window="w1", app="msedge", agreed=False, now=False):
    p = PendingContent()
    p.add(window, text, "field", app)
    if agreed:
        p.agreed(window)
        p.settled()
    if not now:
        p.new_task()
    return p


@pytest.mark.parametrize(
    "left, window, app, shown, counts",
    [
        # "Sort" in Explorer, and "Wanda" was typed into a web form by an earlier task.
        (left_behind(), "w2", "explorer", ["Sort", "cedar"], False),
        # The same browser window, and the user agreed to the button that sent it: the page is another now.
        (left_behind(agreed=True), "w1", "msedge", ["Bridge", "Market"], False),
        # Everything else counts as before.
        (left_behind(agreed=True), "w1", "msedge", ["Bridge", "Name", " Wanda "], True),  # it is still in a field
        (left_behind(), "w1", "msedge", ["Bridge"], True),  # nobody agreed to anything
        (left_behind(), "w3", "MSEdge", ["Send it?", "OK"], True),  # a box of the same program
        (left_behind(agreed=True), "w3", "msedge", ["Send it?", "OK"], True),
        (left_behind(now=True), "w2", "explorer", ["Sort"], True),  # this task's own
        (left_behind(agreed=True, now=True), "w1", "msedge", ["Bridge"], True),
        (left_behind(PASTED), "w2", "explorer", ["Sort"], True),  # what it was is not known
        (left_behind(app=None), "w2", "explorer", ["Sort"], True),
        (left_behind(window=None), "w2", "explorer", ["Sort"], True),
        (left_behind(), "w2", None, ["Sort"], True),
        (left_behind(), None, "explorer", ["Sort"], True),
        (left_behind(), "w2", "explorer", None, True),  # not all of the window was read
    ],
)
def test_what_an_earlier_task_left_counts_only_where_a_line_can_submit_it(left, window, app, shown, counts):
    why = commit_reason(cmd("click", x=1, y=1), left.counted(window, app, shown), [BUTTON])
    assert bool(why) is counts
    assert commit_reason(cmd("click", x=1, y=1), left, [BUTTON])  # nothing is forgotten by looking


def test_a_yes_to_a_click_that_did_not_run_is_no_yes():
    p = left_behind(now=True)
    p.agreed("w1")
    p.not_run()
    p.new_task()
    assert p.counted("w1", "msedge", ["Bridge"]).pending()


def test_more_text_than_is_kept_track_of_always_counts():
    p = PendingContent()
    for i in range(PENDING_CAP + 1):
        p.add("w1", f"x{i}", "field", "msedge")
    p.new_task()
    assert p.counted("w2", "explorer", ["Sort"]).pending()


NOTE = {"role": "field", "title": "Text Editor", "h": 500}
SAVE = {"role": "menuitem", "title": "Save Ctrl+S"}
ENTER = cmd("press", keys=["return"])


def presses(el):
    return cmd("el_press", el=7, element=el)


@pytest.mark.parametrize(
    "line, el, app, asks",
    [
        (ENTER, NOTE, "notepad", False),  # a new line
        (cmd("type", text="milk\neggs\n"), NOTE, "Notepad.exe", False),
        (presses(SAVE), SAVE, "notepad", False),  # as ctrl+s, which never asked
        # The same in any other program, or in one the client does not name.
        (ENTER, NOTE, "msedge", True),
        (ENTER, NOTE, "slack", True),
        (ENTER, NOTE, None, True),
        (presses(SAVE), SAVE, "msedge", True),
        # In the editor, but not in the note: its file name box, a dialog, something nobody can name.
        (ENTER, dict(NOTE, h=24), "notepad", True),
        (ENTER, dict(NOTE, dialog="Save as"), "notepad", True),
        (ENTER, None, "notepad", True),
        (ENTER, {"role": "field", "title": "Text Editor"}, "notepad", True),
        (presses(dict(SAVE, title="Save as Ctrl+Shift+S")), None, "notepad", True),
        (presses(dict(SAVE, title="Print Ctrl+P")), None, "notepad", True),
        (presses(dict(SAVE, role="button")), None, "notepad", True),
        (presses(dict(SAVE, dialog="Overwrite?")), None, "notepad", True),
    ],
)
def test_a_new_line_in_a_note_and_its_save_send_nothing(line, el, app, asks):
    assert bool(commit_reason(line, typed(), [el] if el else [], app=app)) is asks


@pytest.mark.parametrize("app, counts", [("msedge", False), ("notepad", True), (None, True)])
def test_what_stands_in_a_note_is_not_sent_by_another_program(app, counts):
    left = PendingContent()
    left.add("w1", "milk", "field", app="notepad")
    assert left.counted("w2", app, ["Send", "milk"]).pending() is counts
    left.add("w1", PASTED, "field", app="notepad")
    assert left.counted("w2", app, ["Send"]).pending()  # what was on the clipboard may be anywhere
