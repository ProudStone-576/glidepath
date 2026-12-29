"""A model's done is a proposal: checks written before the task acts are
judged against what the screen shows, without a model (brain/outcomes.py)."""

import pytest

from glidepath.brain.outcomes import Check, Outcomes, Subgoal, normalize, only_opens, parse_plan, screen_texts
from glidepath.elements import parse_table


def table(*els):
    elements = [dict(n=i + 1, x=1, y=1 + i, w=5, h=1, **e) for i, e in enumerate(els)]
    return parse_table(dict(table="t1", frame_seq=1, frame=[100, 100], elements=elements))


HOME = table(
    dict(role="field", title="Address and search bar", value="https://www.youtube.com/"),
    dict(role="tab", title="YouTube"),
)
RESULTS = table(
    dict(
        role="field", title="Address and search bar", value="https://www.youtube.com/results?search_query=tame+impala"
    ),
    dict(role="tab", title="tame impala - YouTube"),
)
WATCH = table(
    dict(role="field", title="Address and search bar", value="https://www.youtube.com/watch?v=abc"),
    dict(role="tab", title="Tame Impala - The Less I Know The Better - YouTube"),
)


def two_steps():
    return Outcomes(
        [
            Subgoal("search YouTube for tame impala", [Check(normalize("search_query=tame+impala"))]),
            Subgoal("play the first video", [Check("youtube.com/watch")]),
        ]
    )


def test_the_plan_reply_is_parsed_and_bounded():
    reply = 'Sure: {"subgoals": [{"goal": "search", "shows": ["results?search_query", "x", 7]}, {"goal": "play", "shows": []}]}'
    [a, b] = parse_plan(reply)
    assert a.goal == "search"
    assert [c.text for c in a.checks] == ["results?search_query"]  # too short and non-text dropped
    assert b.checks == []
    assert parse_plan("no json here") == [] and parse_plan("{not json}") == []


def test_a_subgoal_checked_only_by_an_earlier_subgoals_text_is_unchecked():
    reply = (
        '{"subgoals": [{"goal": "search", "shows": ["tame impala"]},'
        ' {"goal": "play the first video", "shows": ["Tame Impala"]}]}'
    )
    search, play = parse_plan(reply)
    assert [c.text for c in search.checks] == ["tame impala"] and play.checks == []
    o = Outcomes([search, play])
    o.baseline(screen_texts(HOME))
    assert o.judge(screen_texts(RESULTS)).kind == "inconclusive"


def test_done_on_the_home_page_is_a_failed_proposal():
    # Measured on Windows: "played the first video" with the home page in front.
    o = two_steps()
    o.baseline(screen_texts(HOME))
    v = o.judge(screen_texts(HOME))
    assert v.kind == "failed" and "search YouTube" in v.detail


def test_done_on_the_video_page_after_the_search_is_verified():
    o = two_steps()
    o.baseline(screen_texts(HOME))
    assert o.judge(screen_texts(RESULTS)).kind == "failed"  # searched, not playing yet
    o2 = Outcomes([Subgoal("play the first video", [Check("youtube.com/watch")])])
    o2.baseline(screen_texts(HOME))
    assert o2.judge(screen_texts(WATCH)).kind == "verified"


def test_a_check_that_held_before_the_task_is_no_evidence():
    o = Outcomes([Subgoal("open YouTube", [Check("youtube")])])
    o.baseline(screen_texts(HOME))
    assert o.judge(screen_texts(HOME)).kind == "inconclusive"


def test_text_the_agent_typed_is_not_evidence_but_a_sent_message_is():
    o = Outcomes([Subgoal("send the message", [Check("check this out")])])
    o.baseline(screen_texts(table(dict(role="field", title="Write something"))))
    composing = table(dict(role="field", title="Write something", value="check this out"))
    assert o.judge(screen_texts(composing, typed=["check this out"])).kind == "failed"
    sent = table(dict(role="field", title="Write something"), dict(role="text", title="check this out"))
    assert o.judge(screen_texts(sent, typed=["check this out"])).kind == "verified"


def test_an_open_rename_box_is_not_the_renamed_file():
    # Measured with qwen3-vl:2b: Explorer names the open box by the text in
    # it, and the task was reported done while the file still had its old name.
    o = Outcomes([Subgoal("rename heron to ember", [Check("ember")])])
    o.baseline(screen_texts(table(dict(role="row", title="heron"))))
    editing = table(dict(role="row", title="heron"), dict(role="field", title="ember"))
    assert o.judge(screen_texts(editing, typed=["ember"])).kind == "failed"
    renamed = table(dict(role="row", title="ember"), dict(role="field", title="Name", value="ember"))
    assert o.judge(screen_texts(renamed, typed=["ember"])).kind == "verified"


@pytest.mark.parametrize(
    "text, shown, kind",
    [
        # Measured in benchmarks/eval, both ended the task as done:
        ("note", "Notepad", "inconclusive"),
        ("read", "Mark all 34 messages as read?", "inconclusive"),
        ("read", "127.0.0.1 says: mark all as read? This cannot be undone.", "inconclusive"),
        ("saved", "Unsaved changes", "inconclusive"),
        ("100", "Total 1000", "inconclusive"),
        ("read", "All 34 messages are read.", "verified"),
        ("note", "2 notes", "verified"),
        ("delete it?", "Delete it?", "verified"),  # the question itself was expected
        ("youtube.com/watch", "https://www.youtube.com/watch?v=abc", "verified"),
        ("search_query=cats", "youtube.com/results?search_query=cats", "verified"),
        ("保存", "保存しました", "verified"),  # no spaces between words
        ("sent", "Drafts", "failed"),
    ],
)
def test_part_of_a_word_or_a_question_is_no_evidence(text, shown, kind):
    o = Outcomes([Subgoal("do it", [Check(text)])])
    o.baseline(screen_texts(HOME))
    o.progress(screen_texts(table(dict(role="text", title=shown))), 1)
    assert o.judge(screen_texts(table(dict(role="text", title=shown)))).kind == kind


def test_a_subgoal_without_a_check_leaves_the_task_open():
    o = Outcomes([Subgoal("play the first video", [Check("youtube.com/watch")]), Subgoal("share it", [])])
    o.baseline(screen_texts(HOME))
    v = o.judge(screen_texts(WATCH))
    assert v.kind == "inconclusive" and "share it" in v.detail


def test_no_fresh_read_is_inconclusive():
    o = two_steps()
    assert o.judge(None).kind == "inconclusive"


def test_a_check_of_several_words_holds_in_any_order_with_words_between():
    o = Outcomes([Subgoal("tell the club", [Check("meeting moved to friday")])])
    o.baseline(screen_texts(table(dict(role="field", title="Write something"))))
    sent = table(dict(role="text", title="The meeting has moved to Friday."))
    assert o.judge(screen_texts(sent)).kind == "verified"
    assert o.judge(screen_texts(table(dict(role="text", title="The meeting is on Friday")))).kind == "failed"


def test_progress_counts_each_subgoal_once():
    o = two_steps()
    o.baseline(screen_texts(HOME))
    assert [g.goal for g in o.progress(screen_texts(RESULTS), 2)] == ["search YouTube for tame impala"]
    assert o.progress(screen_texts(RESULTS), 3) == []
    assert o.next_goal().goal == "play the first video"


def test_a_subgoal_seen_met_earlier_stays_met():
    # The search page's address is gone once a video plays.
    o = two_steps()
    o.baseline(screen_texts(HOME))
    o.progress(screen_texts(RESULTS), 2)
    assert o.judge(screen_texts(WATCH)).kind == "verified"


def test_a_step_never_seen_before_a_later_one_held_is_unknown_not_failed():
    o = two_steps()
    o.baseline(screen_texts(HOME))
    v = o.judge(screen_texts(WATCH))  # the results page passed between two reads
    assert v.kind == "inconclusive" and "search YouTube" in v.detail


# ------------------------------------------------- through the server (dispatch.SessionBrain)

PLAN = '{"subgoals": [{"goal": "play the first video", "shows": ["youtube.com/watch"]}]}'


def address(value):
    return dict(n=1, role="field", title="Address and search bar", value=value, x=10, y=10, w=200, h=20)


async def replay(
    monkeypatch,
    turns,
    after_first=None,
    every_line_changes=False,
    asked=None,
    step_done=1.0,
    plan=None,
    decider="fake",
    unread_after_first=False,
    after_second=None,
    plan_with_turn=0,
    base_url=None,
    calls=None,
    first_refused=False,
):
    """Run a planned task in Background with a planner that writes `turns`
    (and PLAN when asked for checks). `after_first`: the element the screen
    shows once the first line ran. `every_line_changes`: each line ran gets a
    new frame (the screen reacts, the subgoal stays unmet). `after_second`: the
    same for the second line. `plan_with_turn`: the checks come once the planner
    was asked for that turn (a slow answer). `base_url`: where the model is.
    `calls`: gets "turn" and "plan" as the model is asked. `first_refused`: the
    client did not run the first line. Returns (lines run, final task update, planner prompts)."""
    import asyncio
    import json

    from test_elements import client, payload
    from test_server import frame, send

    from glidepath.providers.fake import FakeProvider

    prompts = []
    asked = [] if asked is None else asked

    class Planner(FakeProvider):
        name = "test:planner"  # not fake: outcome checks run

        def __init__(self):
            super().__init__()
            self.name = "test:planner"
            self.base_url = base_url

        async def stream(self, messages, *a, **kw):
            text = messages[-1].content
            planning = text.startswith("You plan how to check")
            if calls is not None:
                calls.append("plan" if planning else "turn")
            if planning:
                while len(prompts) < plan_with_turn:
                    await asyncio.sleep(0.005)
                yield plan or PLAN
                return
            prompts.append(text)
            for line in turns[min(len(prompts), len(turns)) - 1]:
                yield line + "\n"

    monkeypatch.setattr("glidepath.server.session.get_provider", lambda *_: Planner())
    monkeypatch.setenv("GLIDEPATH_FAKE_ANSWERS", json.dumps({"risk": 0.1, "step_done": step_done}))
    ran = []
    async with client(decider=decider) as (ws, s):
        await send(ws, "ax.elements", **payload(address("https://www.youtube.com/")))
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="finish the checkout page")
        async with asyncio.timeout(20):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        ran.append(c["line"])
                        no = dict(ok=False, error="stale_target") if first_refused and len(ran) == 1 else dict(ok=True)
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, **no)])
                        if every_line_changes:
                            seq = 17 + len(ran)
                            await ws.send(frame(seq=seq, color="black" if len(ran) % 2 else "white"))
                            await send(ws, "media.frame.meta", seq=seq, display=7)
                            await send(ws, "ax.elements", **payload(address("https://www.youtube.com/"), seq=seq))
                        if unread_after_first and len(ran) == 1:
                            # The screen changed, and no element read of it came.
                            await ws.send(frame(seq=18, color="black"))
                            await send(ws, "media.frame.meta", seq=18, display=7)
                        if after_first is not None and len(ran) == 1:
                            await ws.send(frame(seq=18, color="black"))
                            await send(ws, "media.frame.meta", seq=18, display=7)
                            await send(ws, "ax.elements", **payload(after_first, seq=18))
                        if after_second is not None and len(ran) == 2:
                            await ws.send(frame(seq=19, color="white"))
                            await send(ws, "media.frame.meta", seq=19, display=7)
                            await send(ws, "ax.elements", **payload(after_second, seq=19))
                elif kind == "confirm.request":
                    asked.append(data["summary"])
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    return ran, data, prompts


def test_a_done_the_screen_contradicts_is_not_taken(monkeypatch):
    # The decider's step_done says 1.0; the screen changed, to the results page, not a video.
    import asyncio

    turns = [["press #1", 'done "played the first video"']] * 5
    after = address("https://www.youtube.com/results?search_query=tame+impala")
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, after_first=after))
    assert final["state"] != "done"
    assert any('does not show "youtube.com/watch"' in p for p in prompts[1:])


def test_a_done_the_screen_shows_is_verified(monkeypatch):
    import asyncio

    turns = [["press #1", 'done "played the first video"']]
    after = address("https://www.youtube.com/watch?v=abc")
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, after_first=after))
    assert final["state"] == "done" and len(prompts) == 1
    # Proof of done goes to the app with the final update.
    assert final["receipt"]["verdict"] == "verified"
    assert final["receipt"]["checks"] == [
        {"goal": "play the first video", "shows": ["youtube.com/watch"], "seen": True}
    ]


@pytest.mark.parametrize("url, order", [("http://127.0.0.1:11434/v1", ["turn", "plan"]), ("https://api.x.ai/v1", None)])
def test_a_local_model_is_asked_for_the_checks_after_its_first_reply(monkeypatch, url, order):
    """It answers one call at a time: the plan ahead of the first turn held the first command back."""
    import asyncio

    calls = []
    after = address("https://www.youtube.com/watch?v=abc")
    turns = [["press #1"], ['done "played it"']]
    _, final, _ = asyncio.run(replay(monkeypatch, turns, after_first=after, step_done=0.0, base_url=url, calls=calls))
    assert final["state"] == "done" and final["receipt"]["verdict"] == "verified"
    assert calls[:2] == (order or calls[:2]) and set(calls[:2]) == {"turn", "plan"}


@pytest.mark.parametrize(
    ("task", "acted", "enough"),
    [
        ("switch to relay", ['open "Relay"'], True),
        ("go to the edge window", ['open "Microsoft Edge"'], True),
        ("open file explorer and go to pictures", ['open "File Explorer"', 'open "Pictures"'], True),
        ("open file explorer and go to pictures", ['open "File Explorer"'], False),
        ("open notepad and write hello", ['open "Notepad"'], False),
        ("open the second email", ['open "Mail"'], False),
        ("open notepad", ['open "Notepad"', "press enter"], False),
        ("open notepad", [], False),
    ],
)
def test_an_app_in_front_answers_only_a_request_to_bring_it_up(task, acted, enough):
    assert only_opens(task, acted) is enough


def test_a_done_without_a_plan_is_not_taken_from_a_blind_decider(monkeypatch):
    import asyncio

    after = address("https://www.youtube.com/watch?v=abc")
    turns = [["press #1", 'done "played it"']]
    _, final, _ = asyncio.run(replay(monkeypatch, turns, after_first=after, plan="sorry", decider="local"))
    assert final["state"] != "done"


@pytest.mark.parametrize("plan_with_turn", [0, 2])
@pytest.mark.parametrize("refused", [True, False])
def test_what_shows_before_anything_ran_proves_nothing(monkeypatch, refused, plan_with_turn):
    # Measured in benchmarks/eval: "delete the file cedar", the one click was
    # refused, Explorer's list came up, and "cedar" on it made it "done".
    import asyncio

    turns = [["press #1"], ['done "played it"'], ['done "played it"']]
    video = address("https://www.youtube.com/watch?v=abc")
    _, final, _ = asyncio.run(
        replay(
            monkeypatch,
            turns,
            after_first=video,
            decider="local",
            first_refused=refused,
            plan_with_turn=plan_with_turn,
        )
    )
    assert (final["state"] == "done") is not refused


def test_a_step_seen_before_the_checks_came_counts(monkeypatch):
    # The first line runs and its page is read while the checks are still being
    # written; the second line leaves that page. Its step was "never seen on
    # screen", so a task done right ended unverified (benchmarks/suite100).
    import asyncio

    plan = (
        '{"subgoals": [{"goal": "search", "shows": ["search_query=tame+impala"]},'
        ' {"goal": "play the first video", "shows": ["youtube.com/watch"]}]}'
    )
    results = address("https://www.youtube.com/results?search_query=tame+impala")
    video = address("https://www.youtube.com/watch?v=abc")
    turns = [["press #1"], ["press tab"], ['done "played it"']]
    ran, final, _ = asyncio.run(
        replay(
            monkeypatch,
            turns,
            after_first=results,
            after_second=video,
            step_done=0.0,  # the checks alone decide
            plan=plan,
            plan_with_turn=2,
        )
    )
    assert ran[:2] == ["press #1", "press tab"]
    assert final["state"] == "done" and final["receipt"]["verdict"] == "verified"
    assert [c["seen"] for c in final["receipt"]["checks"]] == [True, True]


def test_turns_without_progress_name_what_was_tried_then_end(monkeypatch):
    import asyncio

    from glidepath.server.dispatch import QUIET_TURNS, WIND_DOWN_TURNS

    keys = ["tab", "down", "up", "right", "left", "home", "end", "pagedown", "pageup", "escape"]
    turns = [[f"press {k}"] for k in keys]
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True))
    told = [i for i, p in enumerate(prompts) if 'No progress on "play the first video"' in p]
    assert told and told[0] == QUIET_TURNS  # the prompt after the third quiet turn
    assert "press tab; press down; press up" in prompts[told[0]]
    assert final["state"] != "done"
    assert len(prompts) <= WIND_DOWN_TURNS + 1  # wound down, not the full 24-turn budget


def test_after_an_approved_submit_a_failed_check_never_sends_the_planner_back(monkeypatch):
    # Measured on Windows: a check that did not match the sent words made the
    # planner send one message three times.
    import asyncio

    turns = [['type #1 "the meeting has moved to friday"', "press return", 'done "told them"']] * 3
    asked = []
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, asked=asked))
    assert any("submits content" in a for a in asked)
    assert final["state"] == "done" and len(prompts) == 1
    assert ran.count("press return") == 1


def test_a_second_submit_of_the_same_text_says_so_in_its_prompt(monkeypatch):
    # Measured on Windows: an approved message was retyped and sent again.
    import asyncio

    from glidepath.safety.consequence import REPEATED

    turns = [['type #1 "see you at six\\n"'], ['type #1 "see you at six"', "press return"], ['done "sent"']]
    asked = []
    asyncio.run(replay(monkeypatch, turns, every_line_changes=True, asked=asked, step_done=0.0))
    submits = [a for a in asked if "submits content" in a]
    assert len(submits) == 2
    assert REPEATED not in submits[0] and REPEATED in submits[1]


def test_one_answer_does_not_submit_the_same_thing_over_and_over(monkeypatch):
    # Measured with qwen3-vl:4b: one answer pressed "Print the card" 61 times,
    # and the user would have been asked every time.
    import asyncio

    from glidepath.brain.loop import SAME_SUBMITS

    turns = [['type #1 "see you at six"', *["click 100 80"] * 7], ['done "sent"']]
    asked = []
    ran, _, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, asked=asked, step_done=0.0))
    assert ran.count("click 100 80") == SAME_SUBMITS
    assert len([a for a in asked if "submits content" in a]) == SAME_SUBMITS
    assert f"already pressed {SAME_SUBMITS} times in this answer" in prompts[1]


def test_text_added_to_what_a_field_held_is_named_to_the_planner(monkeypatch):
    # Measured with qwen3-vl:4b: "make that 9" typed after a 4 ordered 49, then 499, then 4999.
    import asyncio

    turns = [['type #1 "cats"'], ["press #1", "press ctrl+a", 'type #1 "dogs"'], ['done "typed"']]
    _, _, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, step_done=0.0))
    assert "was added to 'https://www.youtube.com/', which was already there" in prompts[1]
    assert "(ok, added to 'https://www.youtube.com/' already there)" in prompts[1]
    assert '"dogs" (ok)' in prompts[2] and "was added to" not in prompts[2]


def test_an_answer_that_only_repeats_itself_is_cut_off(monkeypatch):
    # Measured with qwen3-vl 2B and 4B: a minute or three of the same line.
    import asyncio

    from glidepath.brain.loop import SAME_AIMS, SAME_REFUSED

    turns = [["click 10 80", "wait 1"] * 30 + ["press end"], ["press 77"] * 9 + ["press end"], ['done "x"']]
    ran, _, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, step_done=0.0))
    assert ran.count("click 10 80") == SAME_AIMS and "press end" not in ran
    assert "repeated 'click 10 80' and was cut off" in prompts[1]
    assert prompts[2].count("rejected 'press 77'") == SAME_REFUSED and "was cut off" in prompts[2]
    # Keys may be meant many times, and so may a few presses of the same button.
    turns = [["press down"] * 30 + ["click 10 80"] * (SAME_AIMS - 1) + ["press end"], ['done "x"']]
    ran, _, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, step_done=0.0))
    assert ran.count("press down") == 30 and "press end" in ran and "cut off" not in prompts[1]


def test_text_a_field_already_holds_is_not_typed_again(monkeypatch):
    # Measured with qwen3-vl:4b: 2791 typed into a field that read 2791 was filed as 27912791.
    import asyncio

    again = 'type #1 "https://www.youtube.com/"'
    turns = [[again, "press tab"], ["press end", again], ['done "typed"']]
    ran, _, prompts = asyncio.run(replay(monkeypatch, turns, every_line_changes=True, step_done=0.0))
    assert "already holds exactly this text" in prompts[1]
    # After another line of the same answer the field may read anything: that one runs.
    assert ran[:3] == ["press tab", "press end", again]


def judge_in_brain(texts, commits=0, declined=0, nothing_done=False, pressed=""):
    """SessionBrain._judge on a screen showing `texts`."""
    import asyncio
    from types import SimpleNamespace

    from glidepath.server.dispatch import SessionBrain

    async def fresh(wait=None):
        return texts

    async def no_browser():
        return None

    brain = SimpleNamespace(
        _screen_fresh=fresh,
        _commits=commits,
        gate=SimpleNamespace(declined=declined),
        _read_browser=no_browser,
        _nothing_done=lambda: nothing_done,
        _asked_press_answered=lambda: pressed,
    )
    o = Outcomes([Subgoal("play the first video", [Check("youtube.com/watch")])])
    o.baseline(screen_texts(HOME))
    return asyncio.run(SessionBrain._judge(brain, o)).kind


def test_after_a_declined_line_the_screen_never_verifies_the_task():
    # Measured on Windows: the user said no to the agent's search, and a tab
    # Edge restored showed the result anyway.
    assert judge_in_brain(screen_texts(WATCH)) == "verified"
    assert judge_in_brain(screen_texts(WATCH), declined=1) == "inconclusive"


def test_what_was_on_the_screen_before_anything_was_done_verifies_nothing():
    assert judge_in_brain(screen_texts(WATCH), nothing_done=True) == "inconclusive"


def test_after_a_press_on_what_the_user_named_a_failed_check_is_inconclusive():
    assert judge_in_brain(screen_texts(HOME), pressed='a press on button "Archive report 50"') == "inconclusive"


def test_after_a_submit_a_failed_check_is_inconclusive():
    assert judge_in_brain(screen_texts(HOME)) == "failed"
    assert judge_in_brain(screen_texts(HOME), commits=1) == "inconclusive"


@pytest.mark.parametrize("page_comes, verdict", [(True, "verified"), (False, "inconclusive")])
def test_the_page_a_submit_leads_to_may_take_a_moment(page_comes, verdict):
    """Measured on Windows: judged on the page before it, results on screen a moment later."""
    import asyncio
    from types import SimpleNamespace

    from glidepath.server.dispatch import SessionBrain

    shown = [screen_texts(HOME), None, screen_texts(WATCH if page_comes else HOME)]

    async def fresh(wait=None):
        return shown.pop(0) if len(shown) > 1 else shown[0]

    async def news(timeout):
        await asyncio.sleep(0.01)
        return True

    async def no_browser():
        return None

    brain = SimpleNamespace(
        _screen_fresh=fresh,
        _commits=1,
        gate=SimpleNamespace(declined=0),
        _nothing_done=lambda: False,
        _asked_press_answered=lambda: "",
        _read_browser=no_browser,
        elements=SimpleNamespace(news=news),
    )
    o = Outcomes([Subgoal("play the first video", [Check("youtube.com/watch")])])
    o.baseline(screen_texts(HOME))
    assert asyncio.run(SessionBrain._judge(brain, o, 0.2, patient=True)).kind == verdict


UNCHECKABLE = '{"subgoals": [{"goal": "play the first video", "shows": []}]}'


@pytest.mark.parametrize("decider, state", [("local", "stopped"), ("fake", "done")])
def test_with_nothing_to_check_a_blind_decider_never_makes_a_done(monkeypatch, decider, state):
    # The app's offline decider answers step_done 0.5, the threshold, without
    # looking: measured, "played the first video" on the search results page
    # was taken as done. A decider that judges the screen (fake: 1.0) still decides.
    import asyncio

    turns = [["press #1", 'done "played the first video"']]
    after = address("https://www.youtube.com/results?search_query=tame+impala")
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, after_first=after, plan=UNCHECKABLE, decider=decider))
    assert final["state"] == state


def test_a_done_sent_with_its_action_before_any_read_is_refused_once(monkeypatch):
    # Measured on Windows (20 Dec): "press #16" and "done" in one reply on a
    # YouTube page too big to read in time; the run ended unverified with the
    # "start it at 3:15" goal never looked at. Now the planner is sent back
    # once to look; a second unread done ends the run as before.
    import asyncio

    turns = [["press #1", 'done "played the first video"'], ['done "played the first video"']]
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, unread_after_first=True, decider="local"))
    assert len(prompts) == 2
    assert '"play the first video" is not confirmed on screen yet' in prompts[1]
    assert final["state"] != "done"


def test_the_planner_cannot_mark_the_users_request_done_itself(monkeypatch):
    # Measured on Windows: `task done 1` would publish the request as done
    # mid-turn, with no check, after the user had refused the search line.
    import asyncio

    turns = [["task done 1"], ["press #1", 'done "played the first video"']]
    after = address("https://www.youtube.com/watch?v=abc")
    ran, final, prompts = asyncio.run(replay(monkeypatch, turns, after_second=after))
    assert "is the user's request: it ends only when your done is checked" in prompts[1]
    assert final["state"] == "done" and "press #1" in ran


def test_an_app_the_task_opened_and_saw_ready_counts_as_shown():
    # Measured on Windows: "Open Microsoft Edge" (check "edge") was never
    # visible in the element table, so every correct search ended unverified.
    from types import SimpleNamespace

    from glidepath.server.dispatch import SessionBrain

    o = Outcomes(
        [
            Subgoal("open Edge", [Check("edge")]),
            Subgoal("search for tame impala", [Check(normalize("search_query=tame+impala"))]),
        ]
    )
    o.baseline(screen_texts(HOME))
    brain = SimpleNamespace(executor=SimpleNamespace(opened_ready=[]), _browser_facts=[])
    assert o.judge(SessionBrain._with_opened(brain, screen_texts(RESULTS))).kind == "inconclusive"
    brain.executor.opened_ready.append("msedge")
    brain.executor.opened_by = [("Microsoft Edge", "msedge")]
    assert o.judge(SessionBrain._with_opened(brain, screen_texts(RESULTS))).kind == "verified"


def test_only_the_app_the_last_open_brought_up_counts():
    # Measured: Edge was opened, then the YouTube link came up in Firefox.
    from types import SimpleNamespace

    from glidepath.server.dispatch import SessionBrain

    o = Outcomes([Subgoal("open Edge", [Check("edge")])])
    o.baseline(screen_texts(HOME))
    brain = SimpleNamespace(executor=SimpleNamespace(opened_ready=["msedge", "firefox"]), _browser_facts=[])
    assert o.judge(SessionBrain._with_opened(brain, screen_texts(WATCH))).kind == "failed"


def test_a_link_that_came_up_in_another_app_is_named_to_the_planner():
    from glidepath.server.dispatch import link_landed_elsewhere

    url = "https://www.youtube.com/watch?v=abc"
    note = link_landed_elsewhere([("Microsoft Edge", "msedge"), (url, "firefox")])
    assert note and "came up in firefox, not in msedge" in note
    assert link_landed_elsewhere([("Microsoft Edge", "msedge"), (url, "msedge")]) is None
    assert link_landed_elsewhere([(url, "firefox")]) is None  # no app opened before it
    assert link_landed_elsewhere([("Microsoft Edge", "msedge"), ("Notepad", "notepad")]) is None  # not a link


def test_a_switch_shows_as_its_name_and_state():
    """The state alone says nothing: "on" is not a text on screen."""
    before = table(
        dict(role="button", title="Roof vents", value="on"), dict(role="checkbox", title="Mist", value="off")
    )
    after = table(
        dict(role="button", title="Roof vents", value="off"), dict(role="checkbox", title="Mist", value="off")
    )
    assert screen_texts(before) == ["roof vents", "roof vents on", "mist", "mist off"]
    o = Outcomes([Subgoal("turn the roof vents off", [Check("roof vents off")])])
    o.baseline(screen_texts(before))
    assert o.judge(screen_texts(before)).kind == "failed"
    assert o.judge(screen_texts(after)).kind == "verified"


@pytest.mark.parametrize("base_url", [None, "http://127.0.0.1:11434/v1"])
def test_no_model_is_asked_once_the_screen_shows_it_is_done(monkeypatch, base_url):
    """Measured on Windows: the next call was started and thrown away 3 ms later."""
    import asyncio

    calls = []
    turns = [["press #1"], ["press #1"]]
    after = address("https://www.youtube.com/watch?v=abc")
    ran, final, prompts = asyncio.run(
        replay(monkeypatch, turns, after_first=after, base_url=base_url, calls=calls, decider="local")
    )
    assert final["state"] == "done" and ran == ["press #1"]
    assert sorted(calls) == ["plan", "turn"]
