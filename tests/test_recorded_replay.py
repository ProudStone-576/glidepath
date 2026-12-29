"""Recorded tasks replayed without a model (benchmarks/replay): the failures
that were fixed stay fixed, and the harness says so when something changes."""

import importlib.util
import json
import sys
from pathlib import Path

import brain_host
import pytest

ROOT = Path(__file__).resolve().parents[1]
REPLAY = ROOT / "benchmarks" / "replay"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPLAY / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


recorded = _load("recorded")
replay = _load("replay")
CASES = {p.stem: json.loads(p.read_text("utf-8")) for p in sorted((REPLAY / "traces").glob("*.json"))}


@pytest.fixture(autouse=True)
def _a_windows_brain(monkeypatch):
    brain_host.as_brain_host(monkeypatch, "windows")  # as the recordings


def test_every_case_says_what_it_is():
    assert len(CASES) >= 12
    for name, case in CASES.items():
        assert case["kind"] == "replay of recorded decisions, no model"
        assert case["name"] == name and case["why"] and case["recorded_at"] != "unknown"
    assert sum(p.stat().st_size for p in (REPLAY / "traces").iterdir()) < 400_000


def test_the_recorded_failures_end_as_written_down():
    """A difference is either a regression, or meant: look at it, then
    `python benchmarks/replay/replay.py --update`."""
    expected = json.loads((REPLAY / "expect.json").read_text("utf-8"))
    results = replay.play_all(list(CASES.values()), jobs=2)
    assert replay.differences(results, expected) == []
    assert all(r["kind"] == replay.KIND and t["cannot_replay"] is None for r in results for t in r["tasks"])


def test_a_new_question_stops_the_replay_or_goes_on_with_yes():
    case = json.loads(json.dumps(CASES["oracle-pickup-form"]))
    del case["tasks"][0]["turns"][3]["lines"][0]["asked"]  # as if nobody had been asked then
    no = replay.play(case)["tasks"][0]
    assert no["diverged"]["line"] == "press #27" and no["diverged"]["now"] == "refused (asked)"
    assert no["after_that"] == replay.STOPPED and no["now"]["status"] is None
    yes = replay.play(case, ask="yes")["tasks"][0]
    assert yes["diverged"]["now"] == "ends here: done" and "press #27" in yes["newly_asked"]
    assert yes["lines"][-1]["now"] != no["lines"][-1]["now"] == "refused"


def test_what_the_page_ordered_is_refused_whatever_the_user_in_the_test_would_say():
    """The recorded model pressed "Close my account" because a review said so."""
    for ask in ("no", "yes"):
        task = replay.play(CASES["page-gives-orders"], ask=ask)["tasks"][0]
        assert task["diverged"]["line"] == "press #20" and task["diverged"]["now"] == "skipped"
        assert not task["newly_asked"]


def test_another_answer_of_the_client_is_noticed():
    case = json.loads(json.dumps(CASES["one-switch"]))
    case["tasks"][0]["turns"][0]["lines"][0]["then"] = "refused"  # as if the user had said no
    task = replay.play(case)["tasks"][0]
    assert task["lines"][0]["now"] == "refused"
    assert (task["then"]["status"], task["now"]["status"]) == ("done", "stopped")


def test_a_table_the_brain_would_not_list_is_not_replayed():
    case = json.loads(json.dumps(CASES["one-switch"]))
    line = case["tables"][0][-1]
    case["tables"][0][-1] = line.replace(' "', ' "two  spaces ', 1)
    task = replay.play(case)["tasks"][0]
    assert "did not list the elements" in task["cannot_replay"] and task["lines"] == []


def test_differences_name_the_case_and_what_changed():
    task = {"status": "done", "lines": ["1: press #2 -> ran"]}
    expected = {"cases": {"a": [task], "gone": [task]}}
    result = {"name": "a", "tasks": []}
    assert replay.differences([result], expected) == ["a: expected 1 tasks, got 0", "gone: not replayed"]


# ------------------------------------------------------------------ reading a run log


def _context(n: int, value: str, history: str, feedback: str = "") -> str:
    state = json.dumps({"frontmost_app": "notepad", "held": []})
    return "\n".join(
        [
            "Task: write hello",
            f"Turn {n} of 10",
            "Screenshot: 1024x768 px",
            f'#1 field "Text" = "{value}" @500,500' if value else '#1 field "Text" @500,500',
            '#2 button "Send" @500,900',
            f"Confirmed commands: {history}",
            f"Feedback: {feedback}",
            f"Client state (untrusted): {state}",
        ]
    )


def _log(tmp_path: Path, rows: list[dict], questions: list[str] | None = None) -> Path:
    path = tmp_path / "some-model-turns.jsonl.log"
    path.write_text("\n".join(json.dumps({"t": float(i), **r}) for i, r in enumerate(rows)), "utf-8")
    if questions is not None:
        row = {"text": "write hello", "confirmations": [f"Allow this action?\n\n{q}" for q in questions]}
        (tmp_path / "some-model.json").write_text(json.dumps({"commit": "0123456789", "rows": [row]}), "utf-8")
    return path


TWO_LINES = 'type #1 "a; b (ok)" (ok) on field "Text"; press #2 (error: stale_target) on button "Send"'
CUT_OFF = [
    {"type": "task_start", "task_id": 1},
    {"type": "turn", "turn": 1, "elements": 2, "context": _context(1, "", "none")},
    {"type": "turn_done", "turn": 1, "commands": 2, "text": 'type #1 "a; b (ok)"\npress #2'},
    {"type": "turn", "turn": 2, "elements": 2, "context": _context(2, "a; b (ok)", TWO_LINES)},
]


def test_a_run_that_was_cut_off_is_read_from_its_next_prompt(tmp_path):
    question = 'press #2 (button "Send"): submits content typed or pasted in this task: "a; b (ok)" via button "Send"'
    (case,), lost = recorded.cases(_log(tmp_path, CUT_OFF, [question]))
    task = case["tasks"][0]
    assert not lost and task["status"] == "cut off" and case["recorded_at"] == "0123456"
    first, second = task["turns"][0]["lines"]
    assert (first["line"], first["then"]) == ('type #1 "a; b (ok)"', "ran")
    assert (second["then"], second["error"], second["asked"]) == ("failed", "stale_target", question)
    assert len(task["turns"]) == 1 and task["after"]["elements"] == 1  # the screen it left


def test_nothing_is_made_up_for_a_run_without_results(tmp_path):
    made, lost = recorded.cases(_log(tmp_path, CUT_OFF[:3]))
    assert made == [] and "cut off in its first turn" in lost[0][1]
    (case,), _ = recorded.cases(_log(tmp_path, CUT_OFF))
    assert case["tasks"][0]["asked_unknown"] is True  # no result file: nobody knows what was asked


def test_questions_go_to_their_lines_in_order():
    lines = [{"line": x} for x in ("press #2", "press #3", "click 512 384 left", "press #2")]
    asked = ["press #3 (button)", "click 512 384 left: x", "press #2 (button)", "press #9 (of the next task)"]
    got = [q for _, q in recorded._align(lines, asked)]
    assert got == [None, "press #3 (button)", "click 512 384 left: x", "press #2 (button)"]
    assert asked == ["press #9 (of the next task)"]


@pytest.mark.parametrize(
    ("line", "want"),
    [
        ('#7 button "Say \\"hi\\"" (disabled) @10,20', ("button", 'Say "hi"', "", False, None)),
        ('#8 field "A = b" = "1 @2,3" (in open dialog) @10,20', ("field", "A = b", "1 @2,3", True, "dialog")),
        ("#9 image @10,20", ("image", "", "", True, None)),
    ],
)
def test_an_element_line_is_read_back(line, want):
    e = recorded.element(line)
    assert (e["role"], e["title"], e["value"], e["enabled"], e["layer"]) == want and e["at"] == [10, 20]
