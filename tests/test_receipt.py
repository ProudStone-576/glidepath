"""Proof of done: the receipt a finished task carries to the app."""

import json
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator

from glidepath import receipt
from glidepath.brain.outcomes import Check, Outcomes, Subgoal

SPEC = json.loads((Path(__file__).resolve().parents[1] / "protocol" / "glidepath-protocol.v1.json").read_text("utf-8"))
RECEIPT = Draft202012Validator({"$defs": SPEC["$defs"], "$ref": "#/$defs/Receipt"})


def brain(last=None, decider="local", met=(None, None)):
    o = Outcomes(
        [
            Subgoal("search YouTube for tame impala", [Check("search_query")], met_turn=met[0]),
            Subgoal("play the first video", [Check("youtube.com/watch")], met_turn=met[1]),
            Subgoal("say what played", []),  # nothing to check: left out
        ]
    )
    return SimpleNamespace(
        outcomes=o, last_check=last, decider=SimpleNamespace(name=decider), cfg=SimpleNamespace(done_threshold=0.5)
    )


def result(status, p=None):
    return SimpleNamespace(status=status, verified_p=p, turns=3, commands=5)


def test_a_done_the_screen_showed_is_verified_with_every_check_seen():
    r = receipt.build(result("done", 1.0), brain(last=("verified", "all checks hold"), met=(2, None)))
    RECEIPT.validate(r)
    assert r["verdict"] == "verified" and r["evidence"] == "all checks hold"
    assert [c["seen"] for c in r["checks"]] == [True, True]
    assert [c["goal"] for c in r["checks"]] == ["search YouTube for tame impala", "play the first video"]
    assert (r["turns"], r["steps"]) == (3, 5)


def test_a_blind_deciders_yes_is_not_proof():
    # The app's offline decider says 0.5 to everything without looking.
    assert receipt.build(result("done", 0.5), brain())["verdict"] == "unchecked"
    assert receipt.build(result("done", 0.9), brain(decider="gemini"))["verdict"] == "verified"


def test_unverified_and_unfinished_runs_say_so_and_name_what_was_not_seen():
    r = receipt.build(
        result("unverified"),
        brain(last=("failed", 'play the first video: the screen does not show "youtube.com/watch"'), met=(2, None)),
    )
    RECEIPT.validate(r)
    assert r["verdict"] == "unconfirmed"
    assert [c["seen"] for c in r["checks"]] == [True, False]
    assert "does not show" in r["evidence"]
    for status in ("stopped", "stuck", "max_turns", "timeout", "error"):
        assert receipt.build(result(status), brain())["verdict"] == "not_done"


def test_only_an_unconfirmed_result_quotes_the_screen():
    b = brain()
    b.came_after = lambda: ["Filed 7968", "x" * 200]
    r = receipt.build(result("unverified"), b)
    RECEIPT.validate(r)
    assert r["verdict"] == "unconfirmed" and r["after"][0] == "Filed 7968"
    for status in ("done", "stopped", "stuck"):
        assert "after" not in receipt.build(result(status), b)


def test_an_answer_that_changed_nothing_says_that():
    r = result("unverified")
    r.answered = True
    r = receipt.build(r, brain())
    RECEIPT.validate(r)
    assert r["verdict"] == "answered"


def test_a_local_command_has_no_checks_and_is_unchecked():
    r = receipt.build(result("done"), SimpleNamespace())
    RECEIPT.validate(r)
    assert r == {"verdict": "unchecked", "checks": [], "turns": 3, "steps": 5}


def test_an_instant_command_is_local_and_validates():
    r = receipt.instant(2)
    RECEIPT.validate(r)
    assert r["local"] and r["turns"] == 0 and r["verdict"] == "unchecked"


def test_long_texts_are_clipped():
    b = brain(last=("failed", "x" * 500))
    b.outcomes.subgoals[0].goal = "g" * 500
    r = receipt.build(result("unverified"), b)
    RECEIPT.validate(r)
    assert len(r["evidence"]) == receipt.TEXT_CHARS and len(r["checks"][0]["goal"]) == receipt.TEXT_CHARS
