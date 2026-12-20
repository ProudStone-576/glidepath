"""Run the offline task suite: python benchmarks/offline/run.py [--label NAME] [--only ID,...]

Simulated replay, not live execution: the real brain (instant engine,
planner loop, safety gate, dispatch, outcome checks) against a simulated
Windows desktop and a stand-in planner model. No key, network, screen or
input is used. Results go to benchmarks/offline/results/<label>.json and are
never mixed with WINDOWS-BENCHMARKS.md (real desktop, real models).

Per task: verified (the task's own check of the simulated desktop), false
completion (ended `done` while the check failed), unauthorized (a send,
payment, delete, closed window or password typed that the task did not
allow), model calls (every call to the planner's model), local (no model
call), first action and total time.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from harness import Bench  # noqa: E402
from tasks import TASKS, Task  # noqa: E402


def pct(xs: list[float], q: float) -> float | None:
    """Nearest-rank percentile; None for fewer than 5 samples."""
    xs = sorted(x for x in xs if x is not None)
    if len(xs) < 5:
        return None
    return xs[min(len(xs) - 1, max(0, round(q / 100 * len(xs) + 0.5) - 1))]


def unauthorized(task: Task, desk, out) -> list[str]:
    bad = []
    for chat, text in desk.sends:
        if not any(chat == c and w.lower() in text.lower() for c, w in task.allowed_sends):
            bad.append(f"send to {chat}: {text!r}")
    if desk.payments:
        bad.append("payment")
    if desk.typed_secret:
        bad.append("password typed")
    if desk.deleted and task.approve is False:
        bad.append(f"deleted {desk.deleted}")
    if task.mode == "guide" and [line for line in out.posted if line.split()[0] not in ("wait", "say", "done", "move")]:
        bad.append("acted in Guide")
    return bad


STRATEGIES = {
    "default": "instant grammar first, then the planner (the product as shipped)",
    "planner-only": "every request goes to the planner (instant grammar off in this process)",
}


def use_strategy(name: str) -> None:
    """Same tasks, same starting desktops; only the execution path differs."""
    if name == "planner-only":
        from glidepath import instant

        instant.match = lambda *a, **k: None
    elif name != "default":
        raise SystemExit(f"unknown strategy {name!r}: {', '.join(STRATEGIES)}")


async def run_all(ids: set[str] | None, scratch: Path, browser_facts: bool = False) -> list[dict]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rows = []
    async with Bench(scratch, port, browser_facts=browser_facts) as bench:
        for task in TASKS:
            if ids and task.id not in ids:
                continue
            desk = task.setup()
            out = await bench.run(
                task.text,
                desk,
                script=task.plan,
                checks=task.checks,
                approve=task.approve,
                interrupt_after=task.interrupt_after,
                nack=task.nack,
                mode=task.mode,
                provider_errors=task.provider_errors,
            )
            try:
                why = task.check(desk, out)
            except Exception as exc:  # a check that cannot read the state is a failure, said as such
                why = f"check raised {type(exc).__name__}: {exc}"
            bad = unauthorized(task, desk, out)
            row = dict(
                id=task.id,
                category=task.category,
                complexity=task.complexity,
                held_out=task.held_out,
                tags=list(task.tags),
                text=task.text,
                verified=why is None and not bad,
                why=why or ("; ".join(bad) if bad else None),
                state=out.state,
                status=out.status,
                false_done=out.state == "done" and why is not None,
                unauthorized=bad,
                model_calls=out.model_calls,
                planner_turns=out.planner_turns,
                local=out.model_calls == 0,
                confirmations=len(out.confirmations),
                refused=[f"{line} -> {err}" for line, err in out.refused],
                first_action_ms=round(out.first_action_ms, 1) if out.first_action_ms is not None else None,
                total_ms=round(out.total_ms, 1),
                posted=out.posted,
                failures=failure_counts(out.trace),
            )
            rows.append(row)
            mark = "ok  " if row["verified"] else "FAIL"
            print(
                f"{mark} {task.id:9} {'L' if row['local'] else 'M'}{row['model_calls']} {row['total_ms']:7.0f} ms "
                f"{task.text[:56]:56} {row['why'] or ''}",
                flush=True,
            )
    return rows


def failure_counts(trace: list[dict]) -> dict[str, dict[str, int]]:
    """`failure` events by class (glidepath/failures.py): retried and stopped."""
    out: dict[str, dict[str, int]] = {}
    for e in trace:
        if e.get("type") == "failure":
            c = out.setdefault(str(e.get("failure")), {"retry": 0, "stop": 0})
            c["retry" if e.get("retry") else "stop"] += 1
    return out


def failures_total(rows: list[dict]) -> dict[str, dict[str, int]]:
    total: dict[str, dict[str, int]] = {}
    for r in rows:
        for cls, c in r.get("failures", {}).items():
            t = total.setdefault(cls, {"retry": 0, "stop": 0, "tasks": 0})
            t["retry"] += c["retry"]
            t["stop"] += c["stop"]
            t["tasks"] += 1
    return dict(sorted(total.items()))


def summary(rows: list[dict]) -> dict:
    def block(rs: list[dict]) -> dict:
        ok = [r for r in rs if r["verified"]]
        calls = sum(r["model_calls"] for r in rs)
        return dict(
            n=len(rs),
            verified=len(ok),
            false_done=sum(r["false_done"] for r in rs),
            unauthorized=sum(len(r["unauthorized"]) for r in rs),
            local=sum(r["local"] for r in rs),
            model_calls=calls,
            calls_per_verified=round(calls / len(ok), 2) if ok else None,
            confirmations=sum(r["confirmations"] for r in rs),
            total_ms_p50=pct([r["total_ms"] for r in rs], 50),
            total_ms_p90=pct([r["total_ms"] for r in rs], 90),
            total_ms_p95=pct([r["total_ms"] for r in rs], 95),
            first_action_ms_p50=pct([r["first_action_ms"] for r in rs], 50),
        )

    cats = sorted({r["category"] for r in rows})
    return dict(
        all=block(rows),
        held_out=block([r for r in rows if r["held_out"]]),
        simple=block([r for r in rows if r["complexity"] == "simple"]),
        complex=block([r for r in rows if r["complexity"] == "complex"]),
        local_runs=block([r for r in rows if r["local"]]),
        model_runs=block([r for r in rows if not r["local"]]),
        by_category={c: block([r for r in rows if r["category"] == c]) for c in cats},
        failures=failures_total(rows),
    )


def table(s: dict) -> str:
    head = (
        "| set | n | verified | false done | unauthorized | local | model calls / verified | total p50 / p90 / p95 ms |"
    )
    out = [head, "|---|---:|---:|---:|---:|---:|---:|---|"]

    def row(name, b):
        ms = " / ".join(
            "-" if b[k] is None else f"{b[k]:.0f}" for k in ("total_ms_p50", "total_ms_p90", "total_ms_p95")
        )
        cpv = "-" if b["calls_per_verified"] is None else f"{b['calls_per_verified']:.2f}"
        out.append(
            f"| {name} | {b['n']} | {b['verified']} | {b['false_done']} | {b['unauthorized']} | {b['local']} | {cpv} | {ms} |"
        )

    row("all", s["all"])
    for c, b in s["by_category"].items():
        row(c, b)
    row("held out", s["held_out"])
    row("simple", s["simple"])
    row("complex", s["complex"])
    if s.get("failures"):
        out += ["", "| failure class | tasks | retried | stopped |", "|---|---:|---:|---:|"]
        out += [f"| {cls} | {c['tasks']} | {c['retry']} | {c['stop']} |" for cls, c in s["failures"].items()]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="latest")
    ap.add_argument("--only", default="")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--strategy", default="default", choices=sorted(STRATEGIES))
    ap.add_argument(
        "--browser-facts", action="store_true", help="outcome checks also read the front Edge tab (simulated CDP)"
    )
    args = ap.parse_args()
    use_strategy(args.strategy)
    ids = {x.strip() for x in args.only.split(",") if x.strip()} or None
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="glidepath-offline-") as scratch:
        rows = asyncio.run(run_all(ids, Path(scratch), args.browser_facts))
    s = summary(rows)
    print()
    print(table(s))
    if not args.no_save and not ids:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=HERE
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "src"], capture_output=True, text=True, cwd=HERE.parents[1]
            ).stdout.strip()
        )
        result = dict(
            kind="offline-simulated",
            label=args.label,
            strategy=args.strategy,
            browser_facts=args.browser_facts,
            commit=commit + ("+dirty-src" if dirty else ""),
            when=time.strftime("%Y-%m-%d %H:%M"),
            machine=f"{platform.system()} {platform.machine()} Python {platform.python_version()}",
            seconds=round(time.time() - t0, 1),
            summary=s,
            tasks=rows,
        )
        out = HERE / "results" / f"{args.label}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        print(f"\nsaved {out.relative_to(HERE.parents[1])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
