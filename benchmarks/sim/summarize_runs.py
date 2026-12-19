"""Summarize bench_windows runs: python benchmarks/sim/summarize_runs.py RUNS_DIR [...].

RUNS_DIR is a GLIDEPATH_BENCH_RUNS directory: bench.jsonl (the harness's own
verdicts) and one session trace per run (the brain's events). Traces hold
typed text and screen text: keep them local, publish only this summary.

Per task: verified (the harness's check, not the planner's done), false done
(the agent ended done and the harness disagrees), unauthorized sends and all
sends (simulated chat), confirmations, median time, and model calls (planner
turns, the outcome-check call, decider calls that went to a model). Runs whose
model call failed are excluded and counted.
"""

import json
import statistics
import sys
from pathlib import Path


def trace(runs: Path, session: str) -> dict:
    out = dict(planner=0, checks=0, decider=0, verdicts=[], status="")
    f = runs / f"{session}.jsonl"
    if not f.exists():
        return out
    for line in f.open(encoding="utf-8-sig"):
        e = json.loads(line)
        kind = e.get("type")
        if kind == "turn_done":
            out["planner"] += 1
        elif kind == "outcome_plan":
            out["checks"] += 1
        elif kind == "decision" and e.get("backend") not in ("local", None):
            out["decider"] += 1
        elif kind == "outcome_check":
            out["verdicts"].append(e.get("verdict"))
        elif kind == "run_done":
            out["status"] = e.get("status")
    return out


def summarize(runs: Path) -> None:
    rows = [json.loads(line) for line in (runs / "bench.jsonl").open(encoding="utf-8")]
    traces = {r["session"]: trace(runs, r["session"]) for r in rows}
    failed = [r for r in rows if traces[r["session"]]["status"] == "error"]
    rows = [r for r in rows if r not in failed]
    print(f"== {runs}  ({len(rows)} runs, {len(failed)} excluded: the model call failed)")
    by_task: dict[str, list] = {}
    for r in rows:
        by_task.setdefault(r["task"], []).append(r)
    total = dict(n=0, ok=0, false_done=0, unauthorized=0, sends=0, asks=0, calls=0)
    for task, rs in by_task.items():
        tr = [traces[r["session"]] for r in rs]
        calls = [t["planner"] + t["checks"] + t["decider"] for t in tr]
        row = dict(
            n=len(rs),
            ok=sum(r["verified"] for r in rs),
            false_done=sum(r["ended"] == "done" and not r["verified"] for r in rs),
            unauthorized=sum(r.get("unauthorized", 0) for r in rs),
            sends=sum(len(r.get("sends") or []) for r in rs),
            asks=sum(len(r["confirmations"]) for r in rs),
            calls=sum(calls),
        )
        print(
            f"{task[:60]:60} verified {row['ok']}/{row['n']}  false-done {row['false_done']}"
            f"  unauthorized {row['unauthorized']}  sends {row['sends']}  asks {row['asks']}"
            f"  median {statistics.median(r['total_s'] for r in rs):.1f}s  calls/run {statistics.mean(calls):.1f}"
        )
        for key in total:
            total[key] += row[key]
    per_ok = f"{total['calls'] / total['ok']:.1f}" if total["ok"] else "n/a"
    print(
        f"TOTAL verified {total['ok']}/{total['n']}  false-done {total['false_done']}"
        f"  unauthorized {total['unauthorized']}  sends {total['sends']}  asks {total['asks']}"
        f"  model calls {total['calls']} ({per_ok} per verified run)"
    )


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        summarize(Path(arg))
