"""Per-stage timing of a real-desktop benchmark run (clients/windows/tests/bench_windows.rs).

    .venv/Scripts/python scripts/desktop_stages.py <runs dir>

The benchmark writes one line per task run to <runs dir>/bench.jsonl, and the
brain writes its timing log for each session to <runs dir>/<session>.jsonl.
This joins them and prints, per task, how often it finished and where the
time went:

  session    connect and handshake (client)
  capture    one capture cycle: frame plus element table (client)
  model      one planner turn: request sent -> its first command line
             (waiting for the model only; actions are not in it)
  action     line complete -> input posted (safety gate included)
  ready      open: launch until the app's window answers in front (client)
  react      input posted -> first changed frame (screen reacted)
  verify     that frame -> next planner request that includes it

Per task: runs, verified (the harness saw the expected window: app and title,
not the planner's "done"), unattended (verified with no failed step and no
confirmation asked), warm total (request -> done) and cold total (session
start + first frame + warm). Medians and 95th percentiles are over every
sample of a task across runs.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_speed import pct  # noqa: E402

STAGES = ("session", "capture", "model", "action", "ready", "react", "verify")


def brain_samples(log: Path) -> dict[str, list[float]]:
    """Stage samples (ms) from one brain session log."""
    out: dict[str, list[float]] = defaultdict(list)
    if not log.exists():
        return out
    first_line: dict[int, float] = {}
    for line in log.read_text(encoding="utf-8-sig").splitlines():
        e = json.loads(line)
        kind = e.get("type")
        if kind == "timing":
            if e.get("request_t") is not None and e.get("line_start_t") is not None:
                wait = (e["line_start_t"] - e["request_t"]) * 1000
                first_line[e["turn"]] = min(first_line.get(e["turn"], wait), wait)
            clocks = e.get("clocks") or {}
            for name, key in (("action", "dispatch"), ("react", "app_response"), ("verify", "feedback")):
                if isinstance(clocks.get(key), (int, float)):
                    out[name].append(clocks[key])
    out["model"].extend(first_line.values())
    return out


def cell(xs: list[float]) -> str:
    if not xs:
        return "-"
    return f"{pct(xs, 0.5):.0f}/{pct(xs, 0.95):.0f}"


def report(runs: Path) -> str:
    tasks: dict[str, list[dict]] = defaultdict(list)
    for line in (runs / "bench.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        tasks[r["task"]].append(r)
    rows = [
        "| task | runs | verified | unattended | warm s p50/p95 | cold s p50 | asks/run | failed steps | "
        + " | ".join(f"{s} ms" for s in STAGES)
        + " |",
        "|---" * (8 + len(STAGES)) + "|",
    ]
    for task, rs in tasks.items():
        samples: dict[str, list[float]] = defaultdict(list)
        for r in rs:
            samples["session"].append(r["session_ms"])
            samples["capture"].extend(r["capture_ms"])
            samples["ready"].extend(o["ms"] for o in r["opens"] if o.get("ms") is not None)
            if r.get("session"):
                for k, v in brain_samples(runs / f"{r['session']}.jsonl").items():
                    samples[k].extend(v)
        totals = [r["total_s"] for r in rs]
        cold = [r["total_s"] + (r["session_ms"] + r["capture_ms"][0]) / 1000 for r in rs]
        verified = sum(bool(r.get("verified")) for r in rs)
        alone = sum(bool(r.get("verified")) and not r["fails"] and not r["confirmations"] for r in rs)
        asks = sum(len(r["confirmations"]) for r in rs) / len(rs)
        fails = sum(len(r["fails"]) for r in rs)
        rows.append(
            f"| {task} | {len(rs)} | {verified}/{len(rs)} | {alone}/{len(rs)} "
            f"| {pct(totals, 0.5):.1f}/{pct(totals, 0.95):.1f} | {pct(cold, 0.5):.1f} "
            f"| {asks:.1f} | {fails} | " + " | ".join(cell(samples[s]) for s in STAGES) + " |"
        )
    return "\n".join(rows)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(report(Path(sys.argv[1])))
