"""Performance report for one machine: measure, then render PERFORMANCE.md.

    .venv/Scripts/python scripts/perf_report.py --measure     # this PC, writes benchmarks/perf/<label>.json
    .venv/Scripts/python scripts/perf_report.py               # render PERFORMANCE.md from the raw files
    .venv/Scripts/python scripts/perf_report.py --check       # exit 1 if PERFORMANCE.md is stale

--measure runs nothing that leaves the machine: no model, no network, no
real desktop. It records

- local steps: the brain's own work per request or line (instant match,
  command parse, safety gate with the local decider, outcome judge, trace
  sanitizing), each timed over many runs;
- the brain to client round trip per command over a local WebSocket, from
  the timing events of the 100 offline tasks (benchmarks/offline: a
  simulated Windows client that applies each line at once);
- end of speech to feedback with scripts/bench_speed.py, whose speech to
  text, model and decision times are simulated at the stated values;
- the offline suite's outcomes from its latest saved result.

Every number in PERFORMANCE.md comes from a raw file; nothing is typed in by
hand (tests/test_perf_report.py). Real model and real desktop latency are
not measured here: the report points to WINDOWS-BENCHMARKS.md for those.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks" / "perf"
OUT = ROOT / "PERFORMANCE.md"
OFFLINE_RESULT = ROOT / "benchmarks" / "offline" / "results" / "local-commands.json"
RUNS = 2000

PHRASES = [
    "scroll down",
    "next tab",
    "open notepad",
    "go to youtube.com",
    "select all",
    "turn the volume up",
    "switch to notepad",
    'type "hello world"',
    "search youtube for tame impala",
    "send the report to Dana and cc Sam",
    "what is on my screen",
    "close this tab",
]
LINES = [
    "click 512 300",
    'type #3 "hello world"',
    "press ctrl+shift+t",
    "scroll 640 400 0 120",
    'open "Microsoft Edge"',
    'done "searched"',
]
GATE_LINES = ["scroll 640 400 0 120", "press ctrl+c", 'open "Notepad"', "click 512 300", "press ctrl+tab"]


def pct(xs: list[float], q: float) -> float | None:
    """Nearest-rank percentile, or None for no values."""
    xs = sorted(xs)
    if not xs:
        return None
    k = max(0, min(len(xs) - 1, math.ceil(q * len(xs)) - 1))
    return xs[k]


def stats(ms: list[float]) -> dict:
    return dict(n=len(ms), p50=pct(ms, 0.5), p95=pct(ms, 0.95), p99=pct(ms, 0.99))


def _timed(fn, runs: int) -> list[float]:
    out = []
    for i in range(runs):
        t0 = time.perf_counter()
        fn(i)
        out.append((time.perf_counter() - t0) * 1000)
    return out


async def _timed_async(fn, runs: int) -> list[float]:
    out = []
    for i in range(runs):
        t0 = time.perf_counter()
        await fn(i)
        out.append((time.perf_counter() - t0) * 1000)
    return out


ROUNDS = 3


def measure_local_rounds(runs: int = RUNS, rounds: int = ROUNDS) -> dict:
    """measure_local `rounds` times: the middle round by p50 per step, and the
    p50 of every round (a busy or throttled PC moves them)."""
    all_rounds = [measure_local(runs) for _ in range(rounds)]
    out = {}
    for key in all_rounds[0]:
        by_p50 = sorted((r[key] for r in all_rounds), key=lambda s: s["p50"])
        out[key] = by_p50[len(by_p50) // 2] | {"round_p50s": [s["p50"] for s in by_p50]}
    return out


def measure_local(runs: int = RUNS) -> dict:
    from glidepath import instant, trace_export
    from glidepath.brain import outcomes
    from glidepath.commands import parse_line
    from glidepath.decide.local import LocalDecider
    from glidepath.safety.gate import SafetyGate

    out = {}
    out["instant_match"] = stats(
        _timed(lambda i: instant.match(PHRASES[i % len(PHRASES)], platform="windows", app="msedge"), runs)
    )
    out["parse_line"] = stats(_timed(lambda i: parse_line(LINES[i % len(LINES)]), runs))

    gate = SafetyGate(LocalDecider(), platform="windows")
    cmds = [parse_line(line) for line in GATE_LINES]
    out["safety_gate"] = stats(
        asyncio.run(_timed_async(lambda i: gate.check(cmds[i % len(cmds)], None, "Task: x"), runs))
    )

    reply = '{"subgoals": [{"goal": "search", "shows": ["youtube.com/results", "cats"]}]}'
    screen = [f"element {n}" for n in range(150)] + ["https://www.youtube.com/results?search_query=cats"]

    def judge(i):
        o = outcomes.Outcomes(outcomes.parse_plan(reply))
        o.baseline(screen[:150])
        o.judge(screen)

    out["outcome_judge_150"] = stats(_timed(judge, runs))
    event = {
        "t": 1.5,
        "type": "turn_done",
        "turn": 2,
        "text": 'type #3 "hello"\npress return\ndone "x"',
        "context": "Task: x " * 40,
    }
    out["trace_sanitize_event"] = stats(_timed(lambda i: trace_export.value(None, event), runs))
    return out


def measure_loopback() -> dict:
    sys.path.insert(0, str(ROOT / "benchmarks" / "offline"))
    sys.path.insert(0, str(ROOT / "tests"))
    import run as offline_run

    with tempfile.TemporaryDirectory(prefix="glidepath-perf-") as scratch:
        rows = asyncio.run(offline_run.run_all(None, Path(scratch)))
        acked, brain = [], []
        for p in (Path(scratch) / "runs").glob("*.jsonl"):
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                e = json.loads(line) if line.strip() else {}
                if e.get("type") != "timing":
                    continue
                c = e.get("clocks") or {}
                if isinstance(c.get("dispatch"), (int, float)):
                    brain.append(c["dispatch"])
                if isinstance(c.get("app_response"), (int, float)):
                    acked.append(c["app_response"])
    return dict(tasks=len(rows), line_to_sent=stats(brain), sent_to_ack=stats(acked))


def measure_speech(runs: int) -> dict | None:
    with tempfile.TemporaryDirectory(prefix="glidepath-speed-") as scratch:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "bench_speed.py"), "--runs", str(runs), "--label", "perf"]
            + ["--scratch", scratch],
            capture_output=True,
            text=True,
            cwd=ROOT,
            timeout=1800,
        )
        raw = Path(scratch) / "speed-result-perf.json"
        if proc.returncode != 0 or not raw.exists():
            return {"error": (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["no result"]}
        data = json.loads(raw.read_text(encoding="utf-8"))
    cols = ("endpoint_ms", "feedback_ms", "action_ms", "done_ms")
    out = {"args": {k: data["args"].get(k) for k in ("runs", "stt_ms", "ttft_ms", "decide_ms", "jitter", "seed")}}
    out["scenarios"] = {
        name: {c: stats([r[c] for r in rs if r.get(c) is not None]) for c in cols}
        | {"success": sum(bool(r.get("ok")) for r in rs), "runs": len(rs)}
        for name, rs in data["results"].items()
    }
    return out


def offline_summary(path: Path = OFFLINE_RESULT) -> dict:
    r = json.loads(path.read_text(encoding="utf-8"))
    a = r["summary"]["all"]
    keep = ("n", "verified", "false_done", "unauthorized", "local", "calls_per_verified", "total_ms_p50")
    return dict(source=path.name, commit=r["commit"], **{k: a[k] for k in keep}, failures=r["summary"]["failures"])


def machine() -> str:
    system, release = platform.system(), platform.release()
    if system == "Windows" and release == "10" and int(platform.version().split(".")[-1]) >= 22000:
        release = "11"  # Windows 11 still reports release 10; its builds start at 22000
    return f"{system} {release} {platform.machine()}, Python {platform.python_version()}"


def clock_resolution_ms() -> float:
    """The brain's session clock (time.monotonic): 15.625 ms on Windows."""
    return time.get_clock_info("monotonic").resolution * 1000


def measure(label: str, speech_runs: int) -> Path:
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT)
    raw = dict(
        label=label,
        machine=machine(),
        date=time.strftime("%Y-%m-%d"),
        commit=commit.stdout.strip(),
        session_clock_ms=clock_resolution_ms(),
        local=measure_local_rounds(),
        loopback=measure_loopback(),
        speech=measure_speech(speech_runs),
        offline=offline_summary(),
    )
    RAW.mkdir(parents=True, exist_ok=True)
    out = RAW / f"{label}.json"
    out.write_text(json.dumps(raw, indent=1) + "\n", encoding="utf-8")
    return out


# --------------------------------------------------------------------- render
LOCAL_ROWS = (
    ("instant_match", "Instant match of a request", f"`instant.match`, {len(PHRASES)} phrases"),
    ("parse_line", "Parse a command line", "`parse_line`"),
    ("safety_gate", "Safety gate, local decider", "`SafetyGate.check`, no model"),
    ("outcome_judge_150", "Outcome judge, 150 screen texts", "`Outcomes.baseline` + `judge`"),
    ("trace_sanitize_event", "Sanitize one trace event", "`trace_export.value`"),
)


def _ms(v) -> str:
    if v is None:
        return "-"
    return f"{v:.3f}" if v < 1 else f"{v:.1f}" if v < 100 else f"{v:.0f}"


def render(raws: list[dict]) -> str:
    out = [
        "# Performance",
        "",
        "Rendered by `scripts/perf_report.py` from the raw files in `benchmarks/perf/`; do not edit by hand.",
        "Nothing here used a model, the network or the real desktop. Model and real-desktop",
        "latency on Windows are in WINDOWS-BENCHMARKS.md; macOS speed runs are in BENCHMARKS.md.",
    ]
    for r in raws:
        out += ["", f"## {r['label']}: {r['machine']}, {r['date']}, commit {r['commit']}", ""]
        out += [
            "### Local steps (ms)",
            "",
            "The middle of three rounds by p50; the last column is p50 in each round, lowest to highest.",
            "",
            "| step | p50 | p95 | p99 | runs | how | p50 per round |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
        for key, name, how in LOCAL_ROWS:
            s = r["local"][key]
            spread = " / ".join(_ms(v) for v in s.get("round_p50s", [s["p50"]]))
            out.append(
                f"| {name} | {_ms(s['p50'])} | {_ms(s['p95'])} | {_ms(s['p99'])} | {s['n']} | {how} | {spread} |"
            )
        lb = r["loopback"]
        out += [
            "",
            "### Brain and client over a local WebSocket (ms per command)",
            "",
            f"From the timing events of the {lb['tasks']} offline tasks; the simulated client applies each line",
            "at once, so this is Glidepath's own overhead, not an app's.",
            "",
            "| clock | p50 | p95 | p99 | commands |",
            "|---|---:|---:|---:|---:|",
        ]
        res = r["session_clock_ms"]
        if res > 1:
            out[-2:-2] = [
                f"These clocks come from the brain's session clock, `time.monotonic()`, which ticks every {res:.3f} ms",
                "on this machine: each value is a whole number of ticks, and a p50 of one tick means at most one.",
                "",
            ]
        for key, name in (
            ("line_to_sent", "line parsed to sent (gate included)"),
            ("sent_to_ack", "sent to acknowledged"),
        ):
            s = lb[key]
            out.append(f"| {name} | {_ms(s['p50'])} | {_ms(s['p95'])} | {_ms(s['p99'])} | {s['n']} |")
        sp = r.get("speech")
        out += ["", "### End of speech to what the user sees (ms, simulated latencies)", ""]
        if not sp or "error" in sp:
            out.append(f"Not measured on this machine: {' '.join((sp or {}).get('error', ['skipped']))}")
        else:
            a = sp["args"]
            out += [
                f"`scripts/bench_speed.py`, {a['runs']} runs per scenario, seed {a['seed']}: speech to text "
                f"{a['stt_ms']:.0f} ms, model first token {a['ttft_ms']:.0f} ms, decision {a['decide_ms']:.0f} ms, "
                f"jitter ±{a['jitter'] * 100:.0f}%. These are stand-ins: the numbers show the pipeline around them.",
                "",
                "| scenario | endpoint p50 / p95 | feedback p50 / p95 | action p50 / p95 | done p50 / p95 | success |",
                "|---|---:|---:|---:|---:|---:|",
            ]
            for name, s in sp["scenarios"].items():
                cells = [f"{_ms(s[c]['p50'])} / {_ms(s[c]['p95'])}" for c in ("endpoint_ms", "feedback_ms")]
                cells += [f"{_ms(s[c]['p50'])} / {_ms(s[c]['p95'])}" for c in ("action_ms", "done_ms")]
                out.append(f"| {name} | " + " | ".join(cells) + f" | {s['success']}/{s['runs']} |")
        o = r["offline"]
        out += [
            "",
            "### Offline suite (simulated desktop, stand-in planner)",
            "",
            f"From `{o['source']}` (commit {o['commit']}): {o['verified']}/{o['n']} verified, {o['false_done']} false "
            f"done, {o['unauthorized']} unauthorized, {o['local']} tasks with no model call, "
            f"{o['calls_per_verified']} model calls per verified task. The stand-in planner answers at once,",
            "so compare calls, not task time.",
        ]
        if o.get("failures"):
            out += ["", "| failure class | tasks | retried | stopped |", "|---|---:|---:|---:|"]
            out += [f"| {k} | {v['tasks']} | {v['retry']} | {v['stop']} |" for k, v in o["failures"].items()]
    return "\n".join(out) + "\n"


def load_raws() -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RAW.glob("*.json"))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--measure", action="store_true", help="measure this machine first")
    ap.add_argument("--label", default=f"{platform.system().lower()}")
    ap.add_argument("--speech-runs", type=int, default=10)
    ap.add_argument("--check", action="store_true", help="exit 1 if PERFORMANCE.md is stale")
    args = ap.parse_args()
    if args.measure:
        print(f"measured -> {measure(args.label, args.speech_runs).relative_to(ROOT)}")
    text = render(load_raws())
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current.replace("\r\n", "\n") != text:
            print("PERFORMANCE.md is stale: run scripts/perf_report.py", file=sys.stderr)
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
