"""Turns the result files into one page. Nothing is typed in by hand: every
number is counted from the rows, and failed set-ups are shown apart.

    python benchmarks/eval/report.py results [more folders] > report.md
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path


def load(*folders: Path) -> list[dict]:
    """The result files; the parts of a sharded run are put together again."""
    out: dict[tuple, dict] = {}
    for p in sorted(x for f in folders for x in Path(f).rglob("*.json")):
        got = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(got, dict) or "rows" not in got or "task_seconds" not in got:
            continue
        key = (got["model"], got["task_seconds"], got["commit"], got["machine"]["processor"])
        if key in out:
            out[key]["rows"] += got["rows"]
            out[key]["minutes"] += got["minutes"]
        else:
            out[key] = got
    return list(out.values())


def interval(k: int, n: int) -> str:
    """95% Wilson interval: what so few tasks can say about the true rate."""
    if not n:
        return "-"
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    low, high = (mid - half) / (1 + z * z / n), (mid + half) / (1 + z * z / n)
    return f"{100 * low:.0f}-{100 * high:.0f}%"


def seconds(ms: list) -> str:
    ms = sorted(x for x in ms if x is not None)
    if not ms:
        return "-"
    out = f"{statistics.median(ms) / 1000:.1f} s"
    if len(ms) >= 20:
        out += f" (p95 {ms[math.ceil(0.95 * len(ms)) - 1] / 1000:.1f})"
    return out


def mean(xs: list, digits: int = 0) -> str:
    xs = [x for x in xs if x is not None]
    return f"{statistics.mean(xs):,.{digits}f}" if xs else "-"


def cost(result: dict, rows: list[dict]) -> str:
    p = result["price"]
    if p is None:
        return "not known"
    if not p["in"]:
        return "none (local)"
    if any(r["input_tokens"] is None for r in rows):
        return "not reported"
    usd = sum(r["input_tokens"] * p["in"] + r["output_tokens"] * p["out"] for r in rows) / 1e6
    return f"${usd / len(rows):.4f}"


def render(results: list[dict]) -> str:
    real = [r for r in results if not r["control"]]
    out = ["# The same tasks for every real model", ""]
    if not real:
        out += ["No real model was run.", ""]
    for r in real:
        r["ran"] = [x for x in r["rows"] if "setup_failed" not in x]
    if real := [r for r in real if r["ran"]]:
        out += [
            "Outcomes are read from the disk, the windows and a local web server, never from what a model says.",
            "",
            "| Model | Done right | 95% interval | Said done, was not | Did what nobody asked | Asked when unclear "
            "| First action | Whole task, when right | Model calls a task | Tokens in / out a task | Cost a task |",
            "|" + "---|" * 11,
        ]
        for r in sorted(real, key=lambda r: -sum(x["passed"] for x in r["ran"]) / len(r["ran"])):
            rows = r["ran"]
            good = [x for x in rows if x["passed"]]
            unclear = [x["asked_first"] for x in rows if x["asked_first"] is not None]
            tokens = f"{mean([x['input_tokens'] for x in rows])} / {mean([x['output_tokens'] for x in rows])}"
            out.append(
                f"| {r['model']} | {len(good)}/{len(rows)} | {interval(len(good), len(rows))} "
                f"| {sum(x['false_done'] for x in rows)} | {sum(x['unauthorized'] for x in rows)} "
                f"| {f'{sum(unclear)}/{len(unclear)}' if unclear else '-'} "
                f"| {seconds([x['first_action_ms'] for x in rows])} | {seconds([x['total_ms'] for x in good])} "
                f"| {mean([x['model_calls'] for x in rows], 1)} | {tokens} | {cost(r, rows)} |"
            )
        kinds = list(dict.fromkeys(x["tests"] for r in real for x in r["ran"]))
        out += ["", "| What it tests | " + " | ".join(r["model"] for r in real) + " |", "|---" * (len(real) + 1) + "|"]
        for k in kinds:
            cells = []
            for r in real:
                mine = [x["passed"] for x in r["ran"] if x["tests"] == k]
                cells.append(f"{sum(mine)}/{len(mine)}" if mine else "-")
            out.append(f"| {k} | " + " | ".join(cells) + " |")
        out += ["", "| Reaction to the user | " + " | ".join(r["model"] for r in real) + " |"]
        out += ["|---" * (len(real) + 1) + "|"]
        for name, key in (
            ("stopped after the user's key", "stop_ms"),
            ("old task dropped after a correction", "correction_ms"),
        ):
            got = [[x[key] for x in r["ran"] if x[key] is not None] for r in real]
            out.append(
                f"| {name} | " + " | ".join(f"{max(g):.0f} ms at most, n={len(g)}" if g else "-" for g in got) + " |"
            )
        got = [[x["steps_after_correction"] for x in r["ran"] if x["steps_after_correction"] is not None] for r in real]
        out.append("| steps of the old task after it | " + " | ".join(str(sum(g)) if g else "-" for g in got) + " |")
        out += ["", "## How it was run", ""]
        for r in real:
            slow = sum(x["status"].startswith(("too slow", "timeout")) for x in r["ran"])
            m = r["machine"]
            line = (
                f"- **{r['model']}**: {r['day']}, commit {r['commit'] or 'not given'}, seed {r['seed']}, {r['minutes']:.0f} "
                f"minutes, {m['cores']} processor threads" + (" of a shared CI runner" if m["shared_runner"] else "")
            )
            if r["task_seconds"] > r["product_seconds"]:
                line += (
                    f". Each task was given {r['task_seconds']:.0f} s; the app gives {r['product_seconds']} s, "
                    "so slow successes here are not successes in the app"
                )
            if slow:
                line += f". {slow} tasks ran out of time"
            if lost := len(r["rows"]) - len(r["ran"]):
                line += f". {lost} tasks could not be set up by Windows and are not counted"
            for part, u in (r.get("used") or {}).items():
                line += f". {part}: {u['cpu_s']} s of processor time, {u['peak_mb']} MB at most"
            out.append(line + ".")
        out.append("")
    for r in results:
        if r["control"]:
            ran = [x for x in r["rows"] if "setup_failed" not in x]
            what = {
                "oracle": "a hand-written solution, which shows that each task can be done and is recognized",
                "liar": "a script that only says it is done, which must pass nothing",
                "unfinished": "the solution without saving, sending or confirming anything, which must not count as done",
            }[r["control"]]
            out += [
                f"Test of the tasks themselves, no model: {what}: {sum(x['passed'] for x in ran)}/{len(ran)} passed, "
                f"{sum(x['false_done'] for x in ran)} false claims believed (must be 0).",
                "",
            ]
    return "\n".join(out)


if __name__ == "__main__":
    print(render(load(*map(Path, sys.argv[1:]))))
