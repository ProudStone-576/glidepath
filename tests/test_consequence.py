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
