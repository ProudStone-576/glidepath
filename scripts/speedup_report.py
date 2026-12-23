"""Before and after on one real Windows machine: render docs/SPEED.md.

    .venv/bin/python scripts/speedup_report.py            # render docs/SPEED.md from the raw files
    .venv/bin/python scripts/speedup_report.py --check    # exit 1 if it is stale

The raw files come from the CI job `windows-desktop` started with
`compare=<earlier commit>`: clients/windows/tests/realtime_windows.rs drives
the real desktop.exe on the runner's desktop, for the earlier commit, for this
one, and for the earlier one again. How far the two earlier runs lie apart is
the machine's own noise. Its artifact `windows-desktop-times` is copied to
benchmarks/realtime/<name>/ with a meta.json that names the run and commits
(and under "changed", by sample, what only that comparison changed).

Every number in the tables is worked out here from those files.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks" / "realtime"
OUT = ROOT / "docs" / "SPEED.md"

# sample name -> what it is, and what changed (None: nothing was meant to)
ROWS = {
    "press by number: sent to a table showing it": (
        "Screen perception: a press, until the element table shows its result",
        "elements are read again when the picture changes or input was posted, not on a 1.5 s timer",
    ),
    "brain's stop to last typed character": (
        "Interruption: a stop from the brain (spoken stop, corrected instruction), until typing ends",
        "the stop is seen when it arrives, not after the line; before, this is the time the rest of the text took",
    ),
    "Esc twice while Paint starts: to the brain": (
        "Interruption: Esc twice while an app starts, until the brain knows",
        "waiting for the app's window ends on the user's input",
    ),
    "press by number: sent to acknowledged": ("Local action: one press, sent until acknowledged", None),
    "user's key to last typed character": ("Human takeover: the user's key, until the agent's typing ends", None),
    "user's key to the brain knowing": ("Human takeover: the user's key, until the brain knows", None),
    "Esc twice to last typed character": ("Emergency stop: Esc twice, until typing ends", None),
    "Esc twice to the host saying Stopped": ("Emergency stop: Esc twice, until the app says Stopped", None),
    "idle: element reads in 12 s": (
        "Idle: element messages in 12 s",
        "a still picture is now answered with a short *unchanged* message, so the brain need not wait 300 ms for a table",
    ),
    "idle: frames in 12 s": ("Idle: frames sent in 12 s", None),
    "idle: sent in 12 s": ("Idle: data sent in 12 s", None),
    "idle: host CPU, share of one core": ("Idle: CPU of the host, share of one core", None),
    "consent to first frame": ("Start: consent until the brain has the first frame", None),
}

# target -> (sample, limit, statistic, how it reads)
TARGETS = [
    ("Emergency cancellation < 150 ms", "Esc twice to last typed character", 150),
    ("Emergency cancellation < 150 ms, while an app starts", "Esc twice while Paint starts: to the brain", 150),
    ("Human input takeover < 100 ms", "user's key to last typed character", 100),
    ("Mid-task redirection < 500 ms (the host's part)", "brain's stop to last typed character", 500),
    ("Local routine dispatch < 50 ms (one step, acknowledged)", "press by number: sent to acknowledged", 50),
    ("Idle CPU < 2 % (the host, share of one core)", "idle: host CPU, share of one core", 2),
]


def load(folder: Path) -> dict:
    def samples(name):
        rows = json.loads((folder / f"realtime-{name}.json").read_text(encoding="utf-8"))
        return {r["name"]: r for r in rows}

    return {
        "meta": json.loads((folder / "meta.json").read_text(encoding="utf-8")),
        "before": [samples("earlier-1"), samples("earlier-2")],
        "after": samples("this"),
    }


def number(x: float) -> str:
    return f"{x:.0f}" if x >= 100 else f"{x:.1f}"


def cell(xs: list[float], unit: str) -> str:
    if not xs:
        return "no samples"
    text = number(statistics.median(xs)) + (f" {unit}" if unit else "")
    return text + (f" (max {number(max(xs))}, n={len(xs)})" if len(xs) > 1 else " (n=1)")


def speedup(before: list[list[float]], after: list[float]) -> str:
    """How many times less. Within what the two earlier runs differ by: no change."""
    pooled = [x for xs in before for x in xs]
    if not pooled or not after:
        return "-"
    if len(after) < 3:
        return "not judged"
    b, a = statistics.median(pooled), statistics.median(after)
    ends = [statistics.median(xs) for xs in before if xs]
    noise = max(ends) - min(ends)
    if abs(b - a) <= max(noise, 0.1 * b):
        return "no change"
    if a == 0:
        return "to nothing"
    times = max(a, b) / min(a, b) if b else float("inf")
    text = f"{times:.0f}x" if times >= 100 else f"{times:.1f}x"
    return text if b > a else text + " slower"


def render(runs: list[dict]) -> str:
    out = [
        "# Speed, before and after",
        "",
        "Rendered by `scripts/speedup_report.py` from `benchmarks/realtime/`; do not edit by hand.",
        "",
        "Genuine desktop runs: the shipped `desktop.exe` on the desktop of a GitHub Windows runner, with real",
        "input, screen capture and UI Automation. A test program stands in for the brain and no model takes part,",
        "so no number here holds any model, speech or network time. The earlier commit ran before and after the",
        "later one on the same machine; a difference no larger than theirs, or under 10 %, reads *no change*,",
        "and fewer than three samples are *not judged*. Values are medians.",
    ]
    for r in runs:
        m = r["meta"]
        out += [
            "",
            f"## {m['before'][:7]} against {m['after'][:7]} ({m['date']})",
            "",
            f"Evidence: CI run [{m['run']}]({m['url']}), raw samples in `benchmarks/realtime/{m['name']}/`.",
            "",
            "| Component | Before | After | Speedup | What changed |",
            "|---|---:|---:|---:|---|",
        ]
        for key, (what, change) in ROWS.items():
            before = [x.get(key, {}).get("samples", []) for x in r["before"]]
            row = r["after"].get(key) or r["before"][0].get(key) or {"unit": ""}
            after = r["after"].get(key, {}).get("samples", [])
            pooled = [x for xs in before for x in xs]
            out.append(
                f"| {what} | {cell(pooled, row['unit'])} | {cell(after, row['unit'])} | "
                f"{speedup(before, after)} | {m.get('changed', {}).get(key) or change or '-'} |"
            )
        out += [
            "",
            "| Target | Before: median / worst | After: median / worst | Worst meets it |",
            "|---|---:|---:|---|",
        ]
        for name, key, limit in TARGETS:
            before = [x for b in r["before"] for x in b.get(key, {}).get("samples", [])]
            after = r["after"].get(key, {}).get("samples", [])
            unit = (r["after"].get(key) or {"unit": ""})["unit"]
            worst = [
                f"{number(statistics.median(xs))} / {number(max(xs))} {unit}" if xs else "no samples"
                for xs in (before, after)
            ]
            met = "yes" if after and max(after) < limit else "**no**"
            out.append(f"| {name} | {worst[0]} | {worst[1]} | {met} |")
    return "\n".join(out) + "\n"


def runs() -> list[dict]:
    return [load(p.parent) for p in sorted(RAW.glob("*/meta.json"), reverse=True)]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    text = render(runs())
    if a.check:
        stale = not OUT.exists() or OUT.read_text(encoding="utf-8").replace("\r\n", "\n") != text
        print("docs/SPEED.md is " + ("stale" if stale else "current"))
        return int(stale)
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
