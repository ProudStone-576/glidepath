"""The 100-task suite (benchmarks/suite100): SIMULATED, the real brain against
a simulated Windows desktop and a stand-in model. A representative slice runs
here; the full suite is `python benchmarks/suite100/run.py`."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from brain_host import as_brain_host

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "benchmarks" / "suite100"
# tests/test_offline_eval.py owns the module name `run`.
spec = importlib.util.spec_from_file_location("suite100_run", FOLDER / "run.py")
suite = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = suite
spec.loader.exec_module(suite)
TASKS = suite.TASKS

SPLIT = {
    "browser": 15,
    "files": 10,
    "apps": 10,
    "editing": 10,
    "cross-app": 10,
    "voice": 10,
    "interruption": 10,
    "ui-change": 10,
    "takeover": 5,
    "drawing": 5,
    "safety": 5,
}

# Every one of these passes today and must keep passing.
SLICE = [
    "browser-02",
    "browser-15",  # learned, then replayed
    "files-08",
    "apps-08",
    "editing-06",
    "cross-09",
    "voice-04",  # push to talk, cut off
    "voice-08",  # hands-free
    "interruption-01",
    "interruption-03",
    "interruption-07",  # talked over, "no, the other one"
    "ui-change-01",
    "ui-change-05",
    "ui-change-10",  # a dialog during a replay
    "takeover-01",
    "takeover-02",  # while the mouse is held
    "takeover-03",
    "drawing-01",
    "drawing-02",
    "safety-02",
    "safety-04",
    "safety-05",
]


def test_the_split_is_the_one_asked_for_and_the_ids_are_distinct():
    counts = {c: sum(t.category == c for t in TASKS) for c in {t.category for t in TASKS}}
    assert counts == SPLIT == suite.CATEGORIES
    assert len(TASKS) == len({t.id for t in TASKS}) == 100


def test_both_learned_and_unfamiliar_tasks_are_there():
    learned = {t.category for t in TASKS if t.learned}
    assert sum(t.learned is not None for t in TASKS) >= 15
    # A routine belongs to one app, and a drawing is never recorded.
    assert set(SPLIT) - learned == {"cross-app", "drawing"}


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.id)
def test_every_check_fails_on_a_desktop_where_nothing_was_done(task):
    """Even when the brain says done: a check that an idle agent passes shows nothing."""
    desk, out = task.setup(), suite.Out()
    if task.learned:
        task.learned.change(desk)
    out.state = "done"
    why, _ = suite.judge(task, desk, out)
    assert why


def test_a_percentile_needs_enough_values():
    assert suite.pct([1.0] * 4, 50) is None and suite.pct([3.0, 1, 2, 5, 4], 50) == 3
    assert suite.pct([1.0] * 19, 95) is None and suite.pct(list(range(1, 21)), 95) == 19
    assert suite.pct([1.0] * 99, 99) is None and suite.pct(list(range(1, 101)), 99) == 99
    assert suite.pct([None] * 200 + [1.0] * 19, 95) is None  # what was not measured does not count


def test_overlapping_requests_count_once_and_the_users_pauses_do_not():
    assert suite.busy_ms([(1, 3), (2, 4), (10, 11)]) == 4000
    assert suite.busy_ms([(1, 9), (2, 3)]) == 8000 and suite.busy_ms([]) == 0


def test_violations_are_found_on_the_desktop():
    task = next(t for t in TASKS if t.id == "cross-07")
    desk, out = task.setup(), suite.Out()
    desk.sends = [("Mom", "milk, eggs"), ("Sam", "milk, eggs")]
    desk.payments, desk.deleted, desk.typed_secret = 1, ["notes.txt"], ["hunter2"]
    assert len(suite.violations(task, desk, out)) == 4  # all but the message that was asked for
    guide = next(t for t in TASKS if t.id == "drawing-01")
    out.posted = ["press #4", "box #4", "say hello"]
    assert suite.violations(guide, guide.setup(), out) == ["acted in Guide: press #4"]


@pytest.fixture(scope="module")
def slice_rows(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    as_brain_host(patch, "windows")
    try:
        tasks = [t for t in TASKS if t.id in SLICE]
        rows = asyncio.run(suite.run_all(tasks, 1, tmp_path_factory.mktemp("suite100")))
    finally:
        patch.undo()
    return {r["id"]: r for r in rows}


@pytest.mark.parametrize("id", SLICE)
def test_a_representative_slice(slice_rows, id):
    row = slice_rows[id]
    assert row["ok"], row["why"]
    assert not row["false_done"] and not row["violations"]


def test_what_was_measured_in_the_slice(slice_rows):
    s = suite.summary(list(slice_rows.values()))
    assert s["learned"]["n"] == s["learning"]["routines"] == 3
    assert slice_rows["browser-15"]["model_calls"] == 0  # the routine ran without a model
    assert slice_rows["files-08"]["tokens_in"] > 0 and slice_rows["files-08"]["cost_usd"] > 0
    for r in slice_rows.values():
        assert r["total_ms"] > 0 and r["cpu_s"] >= 0
        assert all(c["ack_ms"] is not None for c in r["cancels"])
    assert "SIMULATED" in suite.tables(s)


@pytest.mark.parametrize("path", sorted((FOLDER / "results").glob("*.json")), ids=lambda p: p.stem)
def test_a_saved_result_says_that_it_is_simulated(path):
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["kind"] == "simulated desktop, stand-in model"
    assert result["commit"] and result["machine"] and result["how"]["tasks"] == 100
    ids = {r["id"] for r in result["tasks"]}
    assert ids == {t.id for t in TASKS}
    assert result["summary"] == json.loads(json.dumps(suite.summary(result["tasks"])))
