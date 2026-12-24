import asyncio
import json
import socket
import sys
from pathlib import Path

import pytest

from glidepath import trace_export
from glidepath.clock import ActionTiming
from glidepath.telemetry import read_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "offline"))


@pytest.mark.parametrize(
    "line, shape",
    [
        ('type #3 "my password is hunter2"', 'type #3 "<text>"'),
        ("click 512 300", "click 512 300"),
        ("press ctrl+shift+t", "press ctrl+shift+t"),
        ("press alt+left", "press alt+left"),
        ('open "https://bank.example/account?id=42"', 'open "<text>"'),
        ('done "sent the invoice to Dana"', 'done "<text>"'),
        ("scroll 0 -3", "scroll 0 -3"),
        ("press #7", "press #7"),
        ("Sure, I will type the message now", "<text>"),
        ("type unquoted secret words", "type <text> <text> <text>"),
        ("press mysecretword", "press <text>"),
    ],
)
def test_a_command_keeps_its_shape_and_never_its_text(line, shape):
    assert trace_export.command(line) == shape


def _write(path: Path, events: list[dict]) -> None:
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def test_strings_pass_only_under_enum_keys_and_only_as_identifiers(tmp_path):
    src, dst = tmp_path / "run.jsonl", tmp_path / "out.jsonl"
    secret = "Dana's salary spreadsheet"
    _write(
        src,
        [
            {"t": 0.0, "type": "session", "provider": "gemini:gemini-3.5-flash", "live": False},
            {"t": 0.1, "type": "task_start", "task_id": "1", "mode": "drive", "text": f"open {secret}"},
            {"t": 0.2, "type": "turn", "turn": 1, "frame_seq": 1, "context": f"Task: {secret}", "elements": 4},
            {"t": 0.3, "type": "turn_done", "text": f'type #2 "{secret}"\npress return\n'},
            {"t": 0.4, "type": "done_check", "ok": False, "reason": f'"{secret}" is not in front'},
            {"t": 0.5, "type": "outcome_check", "verdict": "verified", "detail": secret, "state": "has spaces here"},
            {"t": 0.6, "type": "browser", "host": "bank.example", "media": [{"paused": True, "title": secret}]},
            {"t": 0.7, "type": "run_done", "status": "done", "summary": secret, "error": "model said done but"},
        ],
    )
    assert trace_export.export(src, dst) == 8
    out = read_run(dst)
    text = dst.read_text(encoding="utf-8")
    for leaked in ("Dana", "salary", "spreadsheet", "bank.example", "model said"):
        assert leaked not in text
    assert out[0] == {"t": 0, "type": "export", "format": 1, "sanitized": True}
    session, start, turn, done, check, outcome, browser, end = out[1:]
    assert session["provider"] == "gemini:gemini-3.5-flash" and session["live"] is False
    assert (start["task_id"], start["mode"], start["text"]) == ("1", "drive", "open <text> <text> <text>")
    assert (turn["turn"], turn["frame_seq"], turn["elements"], turn["context"]) == (1, 1, 4, "<text>")
    assert done["text"] == 'type #2 "<text>"\npress return'
    assert check == {"t": 0.4, "type": "done_check", "ok": False, "reason": "<text>"}
    assert (outcome["verdict"], outcome["detail"], outcome["state"]) == ("verified", "<text>", "<text>")
    assert browser["media"] == [{"paused": True, "title": "<text>"}]
    assert (end["status"], end["summary"], end["error"]) == ("done", "<text>", "<text>")


def test_a_real_run_exports_without_what_was_typed_and_replays_the_same_timings(tmp_path, monkeypatch):
    from brain_host import as_brain_host
    from harness import Bench
    from tasks import TASKS

    as_brain_host(monkeypatch, "windows")
    task = next(t for t in TASKS if t.id == "rec-02")  # search youtube for jazz: types "jazz"

    async def go():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        async with Bench(tmp_path, port) as bench:
            return await bench.run(task.text, task.setup(), script=task.plan, checks=task.checks, approve=True)

    out = asyncio.run(go())
    assert out.status == "done"
    runs = sorted((tmp_path / "runs").glob("*.jsonl"))
    assert runs
    src = runs[-1]
    assert "jazz" in src.read_text(encoding="utf-8")  # the local log keeps it
    dst = tmp_path / "shared.jsonl"
    n = trace_export.export(src, dst)
    original, copy = read_run(src), read_run(dst)[1:]
    assert n == len(original) == len(copy)
    assert "jazz" not in dst.read_text(encoding="utf-8").lower()
    assert [e["type"] for e in copy] == [e["type"] for e in original]
    assert [e["t"] for e in copy] == [e["t"] for e in original]
    numeric = [f for f in ActionTiming.__dataclass_fields__ if f.endswith("_t")]
    timings = [e for e in original if e["type"] == "timing"]
    assert timings
    assert [[e.get(f) for f in numeric] for e in timings] == [
        [e.get(f) for f in numeric] for e in copy if e["type"] == "timing"
    ]


def test_what_went_wrong_and_by_whose_doing_is_kept():
    row = dict(type="failure", failure="wrong_one", cause="incorrect_reasoning", effect="send", verb="el_press")
    assert trace_export.value(None, row) == row
