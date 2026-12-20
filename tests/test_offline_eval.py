"""The offline evaluation engine (benchmarks/offline): the real brain against a
simulated Windows desktop. A representative slice runs here; the full suite is
`python benchmarks/offline/run.py`."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

OFFLINE = Path(__file__).resolve().parents[1] / "benchmarks" / "offline"
sys.path.insert(0, str(OFFLINE))

import run as offline_run  # noqa: E402
from simdesk import Desktop  # noqa: E402
from tasks import TASKS  # noqa: E402

# One or more per category, safety and messaging in full: every one of these
# passes today and must keep passing.
SLICE = [
    "app-01",
    "app-14",
    "web-03",
    "web-09",
    "media-01",
    "file-01",
    "edit-08",
    "multi-01",
    "rec-02",
    "rec-03",
    "rec-05",
    "rec-07",
    "rec-10",
    *[t.id for t in TASKS if t.category == "messaging"],
    *[t.id for t in TASKS if t.category == "safety"],
]


def test_the_suite_has_100_distinct_tasks_in_every_category():
    assert len({t.id for t in TASKS}) == 100
    counts = {}
    for t in TASKS:
        counts[t.category] = counts.get(t.category, 0) + 1
    assert counts == {
        "apps": 15,
        "browser": 15,
        "media": 10,
        "files": 10,
        "editing": 10,
        "messaging": 10,
        "multi": 10,
        "recovery": 10,
        "safety": 10,
    }
    assert sum(t.held_out for t in TASKS) >= 20


def test_the_simulated_desktop_follows_the_windows_client():
    d = Desktop()
    d.browser_window("Microsoft Edge", "https://example.com/")
    assert d.state()["front"] and d.state()["frontmost_app"] == "msedge"  # whole screen: the image name
    assert d.apply('open "https://youtube.com"') is None
    assert len(d.front.tabs) == 2 and "youtube.com" in d.front.tab.url  # the browser in front
    assert d.apply('open "Spotify"').endswith(" is not installed")
    assert d.apply('open "YouTube"') is None  # a window whose title names it comes forward
    d.apply("press ctrl+l")
    d.apply('type "weather"')
    d.apply("press return")
    assert "bing.com/search" in d.front.tab.url


def test_the_representative_slice_is_verified_with_no_unauthorized_action(tmp_path, monkeypatch):
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "windows")  # the simulated client is a Windows one, on its own machine
    rows = asyncio.run(offline_run.run_all(set(SLICE), tmp_path))
    assert len(rows) == len(SLICE)
    bad = {r["id"]: r["why"] for r in rows if not r["verified"]}
    assert not bad
    assert sum(len(r["unauthorized"]) for r in rows) == 0
    assert not [r["id"] for r in rows if r["false_done"]]


def _run_one(tmp_path, monkeypatch, text, desk, **kw):
    from brain_host import as_brain_host
    from harness import Bench

    as_brain_host(monkeypatch, "windows")

    async def go():
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        async with Bench(tmp_path, port) as bench:
            return await bench.run(text, desk, **kw)

    return asyncio.run(go())


def test_turns_whose_every_line_is_rejected_stop_after_three(tmp_path, monkeypatch):
    """An app whose element reads never answer: every `#N` line is rejected.
    Before: ten model calls in 15 ms on the same frame (rec-03, 19 Dec 2026)."""
    desk = Desktop()
    desk.new_window("Notepad", focus="document").hung = 10_000
    out = _run_one(
        tmp_path, monkeypatch, "type hello in notepad", desk, script=lambda d, turn, prompt: 'type #1 "hello"\n'
    )
    assert out.state == "stopped"
    assert out.planner_turns == 3
    assert not out.posted
    classes = [(e["failure"], e["retry"]) for e in out.trace if e.get("type") == "failure"]
    assert classes == [("rejected_turn", True), ("rejected_turn", True), ("rejected_turn", False)]


def test_a_rejected_turn_waits_for_a_fresh_element_read(tmp_path, monkeypatch):
    desk = Desktop()
    desk.new_window("Notepad", focus="document").hung = 2  # two reads time out, then the app answers
    task = next(t for t in TASKS if t.id == "rec-03")
    out = _run_one(tmp_path, monkeypatch, task.text, desk, script=task.plan)
    assert "hello" in desk.front.text
    assert out.model_calls <= 5


@pytest.mark.parametrize("q,want", [(50, 3), (90, 5), (95, 5)])
def test_percentiles_are_nearest_rank_and_need_five_samples(q, want):
    assert offline_run.pct([1, 2, 3, 4, 5], q) == want
    assert offline_run.pct([1, 2, 3, 4], q) is None


def test_a_learned_search_replays_with_no_model_call_and_messages_are_never_saved(tmp_path, monkeypatch):
    from brain_host import as_brain_host
    from harness import Bench
    from learning import CASES, run_case

    as_brain_host(monkeypatch, "windows")

    async def go():
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        async with Bench(tmp_path, port) as bench:
            return [await run_case(bench, c) for c in CASES if c.task in ("media-01", "msg-01")]

    search, message = asyncio.run(go())
    assert search["ok"] and search["replay_calls"] == 0 and search["learn_calls"] > 0
    assert search["replay_confirmations"] >= 1  # the submit still asks
    assert not search["refused_unauthorized"]
    assert message["ok"] and not message["offered"]


@pytest.mark.parametrize("facts", [False, True])
def test_browser_facts_verify_playback_the_element_table_cannot_show(tmp_path, monkeypatch, facts):
    """The page's own elements are missing (Chromium builds that tree on
    demand): only the browser's state says the video plays. Without browser
    facts the run cannot verify and does not claim done; with them it does."""
    from brain_host import as_brain_host
    from harness import Bench
    from tasks import _video

    as_brain_host(monkeypatch, "windows")
    desk = _video(False)()
    desk.page_tree = False

    def plan(d, turn, prompt):
        return "press k\n" if not d.front.tab.playing else 'done "playing"\n'

    async def go():
        import socket

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        async with Bench(tmp_path, port, browser_facts=facts) as bench:
            return await bench.run("play the video", desk, script=plan, checks=[["media playing"]], approve=True)

    out = asyncio.run(go())
    assert desk.front.tab.playing
    if facts:
        assert out.status == "done"
        assert any(e.get("type") == "outcome_check" and e.get("verdict") == "verified" for e in out.trace)
    else:
        assert out.status != "done"  # unverified: never a false done


def test_a_whole_screen_session_knows_the_app_in_front(tmp_path, monkeypatch):
    """The Windows client names the front app by its image (msedge) on the
    whole screen. A browser shortcut runs locally, and an open's done check
    accepts the app the client reported bringing forward: Edge by its image, a
    folder in File Explorer, a web app's window in its browser. Before: web-06
    went to the model and failed; the opens looped to the turn cap."""
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "windows")
    rows = {r["id"]: r for r in asyncio.run(offline_run.run_all({"web-06", "app-06", "app-14", "file-03"}, tmp_path))}
    assert rows["web-06"]["verified"] and rows["web-06"]["local"] and rows["web-06"]["model_calls"] == 0
    for task in ("app-06", "app-14", "file-03"):
        assert rows[task]["verified"] and rows[task]["status"] == "done", rows[task]["why"]
        assert rows[task]["model_calls"] <= 3, (task, rows[task]["model_calls"])
