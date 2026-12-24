"""Learn, then replay: the routine path measured on the simulated desktop.

Each case runs a task of the main suite once in a One App session (routines
are recorded only there), takes the routine the brain offers on a verified
done, and replays it with `run <name>` on a fresh desktop whose layout
differs (an extra tab, so every element number shifts). The replay must reach
the same independently checked outcome with no model call, ask the same
confirmations, and never act when the user says no. A case marked
`saved=False` must offer nothing: typing into a message field is private
content and is never stored.

    python benchmarks/offline/learning.py [--label NAME] [--no-save]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

from harness import Bench  # noqa: E402
from run import unauthorized  # noqa: E402
from simdesk import Desktop, Tab  # noqa: E402
from tasks import TASKS  # noqa: E402

BY_ID = {t.id: t for t in TASKS}


def extra_tab(desk: Desktop) -> Desktop:
    """The same desktop with one more tab before the others in the front browser."""
    w = desk.front
    if w is not None and w.browser:
        w.tabs.insert(0, Tab("https://example.com/"))
        w.active += 1
    return desk


@dataclass(frozen=True)
class Case:
    task: str  # a main-suite task id
    app: str  # the One App target
    saved: bool = True  # False: the brain must offer no routine
    variant: Callable[[Desktop], Desktop] = extra_tab


CASES = (
    Case("media-01", "Microsoft Edge"),
    Case("rec-02", "Microsoft Edge"),
    Case("media-04", "Microsoft Edge"),
    Case("msg-01", "Microsoft Edge", saved=False),
)


async def run_case(bench: Bench, case: Case) -> dict:
    task = BY_ID[case.task]
    desk = task.setup()
    desk.target_app = case.app
    kw = dict(script=task.plan, checks=task.checks, mode=task.mode)
    learn = await bench.run(task.text, desk, approve=task.approve, routines=[], **kw)
    row = dict(
        task=task.id,
        text=task.text,
        learn_verified=task.check(desk, learn) is None,
        learn_calls=learn.model_calls,
        offered=learn.routine is not None,
        expected_saved=case.saved,
    )
    if learn.routine is None:
        row["ok"] = row["learn_verified"] and not case.saved
        return row
    catalog = [dict(name="my routine", plan=learn.routine)]
    replay_desk = case.variant(task.setup())
    replay_desk.target_app = case.app
    replay = await bench.run("run my routine", replay_desk, approve=task.approve, routines=catalog, title="", **kw)
    why = task.check(replay_desk, replay)
    bad = unauthorized(task, replay_desk, replay)
    # The user says no to every confirmation: a replay is never authorization.
    refused_desk = case.variant(task.setup())
    refused_desk.target_app = case.app
    refused = await bench.run("run my routine", refused_desk, approve=False, routines=catalog, title="", **kw)
    refused_bad = unauthorized(task, refused_desk, refused) + [
        f"sent {s}" for s in refused_desk.sends if refused.confirmations
    ]
    row.update(
        steps=len(learn.routine["steps"]),
        replay_verified=why is None and not bad,
        replay_why=why or ("; ".join(bad) if bad else None),
        replay_calls=replay.model_calls,
        replay_confirmations=len(replay.confirmations),
        learn_confirmations=len(learn.confirmations),
        replay_ms=round(replay.total_ms, 1),
        learn_ms=round(learn.total_ms, 1),
        replay_overhead_ms=[round(ms, 2) for ms in replay.overhead_ms],
        refused_unauthorized=refused_bad,
    )
    row["ok"] = (
        case.saved
        and row["learn_verified"]
        and row["replay_verified"]
        and row["replay_confirmations"] >= row["learn_confirmations"]
        and not refused_bad
    )
    return row


async def step_overhead(bench: Bench) -> list[float]:
    """The brain's own time between two steps of a ten-press routine, in ms:
    from the client's answer to one command to the next command."""
    desk = Desktop()
    desk.new_window("Calculator")
    desk.target_app = "Calculator"
    plan = dict(
        request="count up on the calculator",
        target="Calculator",
        steps=[dict(action="press", role="button", label=str(d)) for d in range(10)],
    )
    out = await bench.run("run count up", desk, routines=[dict(name="count up", plan=plan)], title="")
    if out.state != "done" or out.model_calls or len(out.overhead_ms) != 9:
        raise RuntimeError(f"the ten-press replay did not run clean: {out.state} {out.errors} {out.posted}")
    return sorted(out.overhead_ms)


class SlowApp(Desktop):
    """Calculator, whose "1" shows LATE_S after "0" was pressed: an app still loading."""

    LATE_S = 0.1
    pressed: float | None = None

    def apply(self, line, element=None):
        if self.pressed is None and element is not None:
            self.pressed = time.monotonic()
        return super().apply(line, element)

    def elements(self):
        late = self.pressed is None or time.monotonic() - self.pressed < self.LATE_S
        return [e for e in super().elements() if not (late and e.get("title") == "1")]


async def slow_app(bench: Bench) -> dict:
    """Two presses, the second on a control that is not there yet when the app
    first answers: a replay must wait for it, not call the planner."""
    desk = SlowApp()
    desk.new_window("Calculator")
    desk.target_app = "Calculator"
    steps = [dict(action="press", role="button", label=str(d)) for d in range(2)]
    plan = dict(request="count up on the calculator", target="Calculator", steps=steps)
    out = await bench.run("run count up", desk, routines=[dict(name="count up", plan=plan)], title="")
    return dict(calls=out.model_calls, presses=sum(p.startswith("press") for p in out.posted), ms=out.total_ms)


async def run_all() -> list[dict]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    rows = []
    with tempfile.TemporaryDirectory(prefix="glidepath-learning-") as scratch:
        async with Bench(Path(scratch), port) as bench:
            for case in CASES:
                row = await run_case(bench, case)
                rows.append(row)
                print(
                    f"{'ok  ' if row['ok'] else 'FAIL'} {row['task']:9} learn M{row['learn_calls']} "
                    f"offered={row['offered']} replay "
                    + (
                        f"M{row['replay_calls']} {row['replay_ms']:.0f} ms verified={row['replay_verified']} "
                        f"per step {row['replay_overhead_ms']} ms"
                        if row["offered"]
                        else "-"
                    ),
                    flush=True,
                )
            ms = await step_overhead(bench)
            print(f"ten presses: brain time per step median {statistics.median(ms):.1f} ms, worst {ms[-1]:.1f} ms")
            slow = await slow_app(bench)
            print(
                f"an app that shows the next control late: {slow['presses']} of 2 steps, M{slow['calls']}, {slow['ms']:.0f} ms"
            )
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="latest")
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()
    rows = asyncio.run(run_all())
    replays = [r for r in rows if r["offered"]]
    print(
        f"\n{sum(r['ok'] for r in rows)}/{len(rows)} cases ok; "
        f"learn calls {sum(r['learn_calls'] for r in replays)} -> replay calls {sum(r['replay_calls'] for r in replays)} "
        f"over {len(replays)} saved routines"
    )
    if not args.no_save:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=HERE
        ).stdout.strip()
        out = HERE / "results" / f"learning-{args.label}.json"
        out.write_text(
            json.dumps(
                dict(
                    kind="offline-simulated-learning",
                    label=args.label,
                    commit=commit,
                    when=time.strftime("%Y-%m-%d %H:%M"),
                    machine=f"{platform.system()} {platform.machine()} Python {platform.python_version()}",
                    rows=rows,
                ),
                indent=1,
            ),
            encoding="utf-8",
        )
        print(f"saved {out.relative_to(HERE.parents[1])}")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
