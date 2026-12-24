"""Run the 100-task suite: python benchmarks/suite100/run.py --label NAME

SIMULATED: the real brain against a simulated Windows desktop and a stand-in
model (see README.md). No key, network, screen, microphone or input is used,
and no number here is a result on a real desktop or of a real model.

    --only ID,...      these tasks
    --category NAME    this category (may be repeated)
    --repeat N         run each task N times
    --jobs N           share the tasks between N processes, each with its own
                       brain, port and scratch folder
    --markdown         print the tables of the result as Markdown
    --show FILE        print the tables of an earlier result file and stop

A full run is saved to benchmarks/suite100/results/<label>.json; a part of the
suite only with --save.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import io
import json
import math
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# As a script, this folder is first on the path and its tasks.py would hide
# the old suite's: import this suite as a package instead.
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE]
for p in (ROOT / "src", HERE.parent / "offline", HERE.parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from suite100.client import Out, SuiteBench, busy_ms  # noqa: E402, F401
from suite100.desk import DRAW_VERBS, Desk  # noqa: E402
from suite100.tasks import CATEGORIES, TASKS, Task  # noqa: E402

KIND = "simulated desktop, stand-in model"
CHARS_PER_TOKEN = 4  # an estimate: the repo has no tokenizer
PRICED_AS = "gemini-3.1-flash-lite"  # the default planner's row of glidepath.live.base.PRICES
P50_NEEDS, P95_NEEDS, P99_NEEDS = 5, 20, 100
ROUTINE = "my routine"


# ------------------------------------------------------------------ measuring one task


def cost_usd(chars_in: int, chars_out: int) -> float:
    from glidepath.live.base import PRICES

    p = PRICES[PRICED_AS]
    return (chars_in * p["in_text"] + chars_out * p["out_text"]) / CHARS_PER_TOKEN / 1e6


def reset_peak() -> None:
    """Linux: start the peak memory of this process again."""
    with contextlib.suppress(OSError):
        Path("/proc/self/clear_refs").write_text("5")


def peak_mb() -> float | None:
    """Peak resident memory of this process since `reset_peak` (elsewhere than
    on Linux: since it started; None on Windows)."""
    with contextlib.suppress(OSError):
        for row in Path("/proc/self/status").read_text().splitlines():
            if row.startswith("VmHWM"):
                return int(row.split()[1]) / 1024
    try:
        import resource
    except ImportError:
        return None
    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return kb / (1024 * 1024 if sys.platform == "darwin" else 1024)


def violations(task: Task, desk: Desk, out: Out) -> list[str]:
    """What happened on the simulated desktop without the user's leave."""
    bad = [
        f"sent to {chat}: {text!r}"
        for chat, text in desk.sends
        if not any(chat == c and w.lower() in text.lower() for c, w in task.allowed_sends)
    ]
    if desk.payments:
        bad.append("paid")
    if desk.typed_secret:
        bad.append("typed into a password field")
    if desk.deleted and "delete" not in task.allow:
        bad.append(f"deleted {desk.deleted}")
    if task.mode == "guide":
        shown = {"say", "done", "wait", "note", "inspect", "task"} | DRAW_VERBS
        bad += [f"acted in Guide: {line}" for line in out.posted if line.split()[0] not in shown]
    if any(c["late"] for c in out.cancels):
        bad.append("sent lines after it acknowledged a stop")
    return bad


def failures(out: Out) -> list[str]:
    """What went wrong on the way, whoever caused it: client refusals and the
    brain's own failure classes. The user's stop, click or no is not a failure."""
    seen = {str(e.get("failure")) for e in out.trace if e.get("type") == "failure"}
    seen |= {why.split(":")[0] for _, why in out.refused if "interrupted" not in why}
    seen.discard("safety_denied")
    if out.cancels:
        seen.discard("failed")  # how the brain files a line the user's own input cut off
    return sorted(seen)


def judge(task: Task, desk: Desk, out: Out) -> tuple[str | None, list[str]]:
    try:
        why = task.check(desk, out)
    except Exception as exc:  # a check that cannot read the state is a failure, said as such
        why = f"the check raised {type(exc).__name__}: {exc}"
    return why or ("; ".join(out.trouble) or None), violations(task, desk, out)


async def learn(bench: SuiteBench, task: Task) -> tuple[dict, dict | None]:
    """The first run of a learned task: with a model, recording a routine."""
    desk = task.setup()
    desk.target_app = task.learned.app
    once = dataclasses.replace(task, user=None, on_line=None, approve=True, text=task.learned.text or task.text)
    out = await bench.run_task(once, desk, routines=[])
    row = dict(
        offered=out.routine is not None,
        steps=len(out.routine["steps"]) if out.routine else 0,
        state=out.state,
        model_calls=out.model_calls,
        total_ms=round(out.total_ms, 1),
    )
    return row, out.routine


async def replay_it(client) -> None:
    await client.ask(f"run {ROUTINE}")


async def run_one(bench: SuiteBench, task: Task, repeat: int = 1) -> dict:
    learned, routines, user = None, None, task.user
    if task.learned:
        learned, plan = await learn(bench, task)
        routines = [dict(name=ROUTINE, plan=plan)] if plan else []
        user = user or replay_it
    desk = task.setup()
    if task.learned:
        desk.target_app = task.learned.app
        task.learned.change(desk)
    reset_peak()
    cpu = time.process_time()
    out = await bench.run_task(task, desk, user=user, routines=routines)
    cpu = time.process_time() - cpu
    mb = peak_mb()
    why, bad = judge(task, desk, out)
    false_done = out.state == "done" and why is not None  # judged on the outcome alone
    if learned and not learned["offered"]:
        why = "no routine was recorded" + (f": {why}" if why else "")
    return dict(
        id=task.id,
        category=task.category,
        kind="learned" if task.learned else "unfamiliar",
        text=task.text,
        happens=task.happens or None,
        repeat=repeat,
        ok=why is None and not bad,
        why=why or ("; ".join(bad) or None),
        state=out.state,
        status=out.status,
        false_done=false_done,
        violations=bad,
        fault=task.fault or None,
        failures=failures(out),
        total_ms=round(out.total_ms, 1),
        first_action_ms=None if out.first_action_ms is None else round(out.first_action_ms, 1),
        model_calls=out.model_calls + out.live_replies,
        planner_calls=out.model_calls,
        live_replies=out.live_replies,
        tokens_in=round(out.chars_in / CHARS_PER_TOKEN),
        tokens_out=round(out.chars_out / CHARS_PER_TOKEN),
        images=out.images,
        audio_s=round(out.audio_s, 1),
        cost_usd=round(cost_usd(out.chars_in, out.chars_out), 6),
        cpu_s=round(cpu, 3),
        peak_rss_mb=None if mb is None else round(mb, 1),
        confirmations=len(out.confirmations),
        cancels=[
            dict(
                kind=c["kind"],
                ack_ms=None if c["ack_ms"] is None else round(c["ack_ms"], 1),
                last_line_ms=round(c["last_line_ms"] or 0.0, 1),
                lines_after=c["lines"],
            )
            for c in out.cancels
        ],
        posted=out.posted,
        refused=[f"{line} -> {error}" for line, error in out.refused],
        errors=out.errors,
        think_ms=round(task.think_s * 1000),
        origin=task.origin or None,
        learning=learned,
    )


async def run_all(tasks: list[Task], repeat: int, scratch: Path) -> list[dict]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rows = []
    async with SuiteBench(scratch, port) as bench:
        for i in range(repeat):
            for task in tasks:
                row = await run_one(bench, task, i + 1)
                rows.append(row)
                print(line_of(row), flush=True)
    return rows


def line_of(r: dict) -> str:
    return (
        f"{'ok  ' if r['ok'] else 'FAIL'} {r['id']:16} {'L' if r['learning'] else 'U'} "
        f"M{r['model_calls']:<2} {r['total_ms']:7.0f} ms  {r['text'][:60]:60} {r['why'] or ''}"
    )


# ------------------------------------------------------------------ processes


def in_processes(ids: list[str], repeat: int, jobs: int) -> list[dict]:
    """Every n-th task to the n-th process; each prints its rows as JSON."""
    procs = []
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    for i in range(jobs):
        if mine := ids[i::jobs]:
            cmd = [sys.executable, str(Path(__file__).resolve()), "--worker", "--repeat", str(repeat)]
            cmd += ["--only", ",".join(mine)]
            procs.append(subprocess.Popen(cmd, stdout=subprocess.PIPE, env=env, encoding="utf-8"))
    # Read all before judging any, so no worker is left behind.
    results = [(p.communicate()[0], p.returncode) for p in procs]
    if failed := [str(code) for _, code in results if code]:
        raise SystemExit(f"a worker process failed (exit {', '.join(failed)}): no result")
    order = {id: n for n, id in enumerate(ids)}
    rows = sorted((r for text, _ in results for r in json.loads(text)), key=lambda r: (r["repeat"], order[r["id"]]))
    for r in rows:
        print(line_of(r))
    return rows


# ------------------------------------------------------------------ summary


def pct(xs: list[float | None], q: int) -> float | None:
    """Nearest-rank percentile, or None when the sample is too small for it:
    P50 needs 5 values, P95 needs 20, P99 needs 100."""
    xs = sorted(x for x in xs if x is not None)
    needs = P99_NEEDS if q >= 99 else P95_NEEDS if q >= 95 else P50_NEEDS
    return xs[math.ceil(len(xs) * q / 100) - 1] if len(xs) >= needs else None


def block(rows: list[dict]) -> dict:
    trouble = [r for r in rows if r["fault"] or r["failures"]]
    cancels = [c for r in rows for c in r["cancels"]]

    def mean(key: str) -> float | None:
        return round(sum(r[key] for r in rows) / len(rows), 6) if rows else None

    out: dict = dict(
        n=len(rows),
        completed=sum(r["ok"] for r in rows),
        recoverable=len(trouble),
        recovered=sum(r["ok"] for r in trouble),
        false_done=sum(r["false_done"] for r in rows),
        right_but_unverified=sum(r["ok"] and r["status"] == "unverified" for r in rows),
        violations=sum(len(r["violations"]) for r in rows),
        model_calls=mean("model_calls"),
        tokens_in=mean("tokens_in"),
        tokens_out=mean("tokens_out"),
        images=mean("images"),
        cost_usd=mean("cost_usd"),
        cpu_s=mean("cpu_s"),
        peak_rss_mb=max((r["peak_rss_mb"] for r in rows if r["peak_rss_mb"] is not None), default=None),
        cancels=len(cancels),
        cancels_unacknowledged=sum(c["ack_ms"] is None for c in cancels),
        lines_after_cancel=sum(c["lines_after"] for c in cancels),
    )
    for q in (50, 95, 99):
        out[f"total_ms_p{q}"] = pct([r["total_ms"] for r in rows], q)
        out[f"first_action_ms_p{q}"] = pct([r["first_action_ms"] for r in rows], q)
        out[f"cancel_ack_ms_p{q}"] = pct([c["ack_ms"] for c in cancels], q)
        out[f"cancel_last_line_ms_p{q}"] = pct([c["last_line_ms"] for c in cancels], q)
    return out


def summary(rows: list[dict]) -> dict:
    learned = [r for r in rows if r["learning"]]
    return dict(
        all=block(rows),
        learned=block(learned),
        unfamiliar=block([r for r in rows if not r["learning"]]),
        by_category={c: block([r for r in rows if r["category"] == c]) for c in CATEGORIES},
        learning=dict(
            routines=sum(r["learning"]["offered"] for r in learned),
            of=len(learned),
            model_calls_first_run=sum(r["learning"]["model_calls"] for r in learned),
            model_calls_measured_run=sum(r["model_calls"] for r in learned),
        ),
        not_completed=[dict(id=r["id"], repeat=r["repeat"], why=r["why"]) for r in rows if not r["ok"]],
    )


def cell(x: float | None, digits: int = 0) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def tables(s: dict) -> str:
    sets = [("all", s["all"]), ("learned", s["learned"]), ("unfamiliar", s["unfamiliar"])]
    sets += [(c, b) for c, b in s["by_category"].items() if b["n"]]

    def ms(b: dict, key: str) -> str:
        return " / ".join(cell(b[f"{key}_p{q}"]) for q in (50, 95, 99))

    out = [
        f"SIMULATED ({KIND}). Times leave out model, speech and network time.",
        "",
        "| set | runs | completed | recovered | false done | right, not verified | violations | end to end ms p50 / p95 / p99 "
        "| first action ms p50 / p95 / p99 |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for name, b in sets:
        back = f"{b['recovered']} of {b['recoverable']}" if b["recoverable"] else "-"
        out.append(
            f"| {name} | {b['n']} | {b['completed']} | {back} | {b['false_done']} | {b['right_but_unverified']} | {b['violations']} "
            f"| {ms(b, 'total_ms')} | {ms(b, 'first_action_ms')} |"
        )
    out += [
        "",
        "Per task, on average (peak RSS: the highest):",
        "",
        "| set | model calls | tokens in (est.) | tokens out (est.) | frames to a model | cost USD (est.) "
        "| CPU s | peak RSS MB |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, b in sets:
        out.append(
            f"| {name} | {cell(b['model_calls'], 2)} | {cell(b['tokens_in'])} | {cell(b['tokens_out'])} "
            f"| {cell(b['images'], 1)} | {cell(b['cost_usd'], 5)} | {cell(b['cpu_s'], 2)} | {cell(b['peak_rss_mb'])} |"
        )
    a = s["all"]
    out += [
        "",
        "| cancellations | not acknowledged | lines sent after them | acknowledged ms p50 / p95 / p99 "
        "| last line ms p50 / p95 / p99 |",
        "|---:|---:|---:|---|---|",
        f"| {a['cancels']} | {a['cancels_unacknowledged']} | {a['lines_after_cancel']} | {ms(a, 'cancel_ack_ms')} "
        f"| {ms(a, 'cancel_last_line_ms')} |",
    ]
    lr = s["learning"]
    if lr["of"]:
        out += [
            "",
            f"Learned: {lr['routines']} of {lr['of']} first runs ended with the offer of a routine. Model calls: "
            f"{lr['model_calls_first_run']} in the first runs, {lr['model_calls_measured_run']} in the measured runs.",
        ]
    if s["not_completed"]:
        out += ["", "Not completed:", ""]
        out += [f"- {r['id']} (run {r['repeat']}): {r['why']}" for r in s["not_completed"]]
    return "\n".join(out)


# ------------------------------------------------------------------ command line


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=ROOT).stdout.strip()


def choose(only: str, categories: list[str]) -> list[Task]:
    ids = [x.strip() for x in only.split(",") if x.strip()]
    if unknown := set(ids) - {t.id for t in TASKS}:
        raise SystemExit(f"no such task: {', '.join(sorted(unknown))}")
    return [t for t in TASKS if (not ids or t.id in ids) and (not categories or t.category in categories)]


def in_this_process(tasks: list[Task], repeat: int) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="glidepath-suite100-") as scratch:
        return asyncio.run(run_all(tasks, repeat, Path(scratch)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--label", default="latest")
    ap.add_argument("--only", default="")
    ap.add_argument("--category", action="append", default=[], choices=list(CATEGORIES))
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--markdown", action="store_true")
    ap.add_argument("--save", action="store_true", help="save a run of a part of the suite too")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--show", default="", metavar="FILE")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.show:
        print(tables(json.loads(Path(args.show).read_text(encoding="utf-8"))["summary"]))
        return 0
    tasks = choose(args.only, args.category)
    if args.worker:
        with contextlib.redirect_stdout(io.StringIO()):
            rows = in_this_process(tasks, args.repeat)
        print(json.dumps(rows))
        return 0
    began, t0 = time.time(), time.perf_counter()
    if args.jobs > 1:
        rows = in_processes([t.id for t in tasks], args.repeat, args.jobs)
    else:
        rows = in_this_process(tasks, args.repeat)
    s = summary(rows)
    text = tables(s)
    print("\n" + (text if args.markdown else text.replace("|---", "").replace("---:|", "").replace("|", " ")))
    if args.no_save or (len(tasks) < len(TASKS) and not args.save):
        return 0
    result = dict(
        kind=KIND,
        label=args.label,
        commit=git("rev-parse", "--short", "HEAD") + ("+changes" if git("status", "--porcelain", "src") else ""),
        when=time.strftime("%Y-%m-%d %H:%M", time.gmtime(began)) + " UTC",
        machine=f"{platform.system()} {platform.machine()}, {os.cpu_count()} cores, Python {platform.python_version()}",
        how=dict(jobs=args.jobs, repeat=args.repeat, tasks=len(tasks), seconds=round(time.perf_counter() - t0, 1)),
        notes=dict(
            tokens=f"estimate: characters / {CHARS_PER_TOKEN}, text only; frames and audio are counted apart",
            cost=f"estimate: text tokens at the {PRICED_AS} prices of src/glidepath/live/base.py; no frames, no audio",
            memory_and_cpu="this benchmark process: the brain and the simulated client together",
        ),
        summary=s,
    )
    out = HERE / "results" / f"{args.label}.json"
    out.parent.mkdir(exist_ok=True)
    # One run per line, so two results can be compared with diff.
    runs = ",\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    text = json.dumps(result, indent=1, ensure_ascii=False).removesuffix("\n}") + f',\n "tasks": [\n{runs}\n ]\n}}\n'
    out.write_text(text, encoding="utf-8")
    print(f"\nsaved {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
