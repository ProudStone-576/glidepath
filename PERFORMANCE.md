# Performance

Rendered by `scripts/perf_report.py` from the raw files in `benchmarks/perf/`; do not edit by hand.
Nothing here used a model, the network or the real desktop. Model and real-desktop
latency on Windows are in WINDOWS-BENCHMARKS.md; macOS speed runs are in BENCHMARKS.md.

## windows: Windows 11 AMD64, Python 3.11.9, 2026-12-20, commit 7de1f72

### Local steps (ms)

The middle of three rounds by p50; the last column is p50 in each round, lowest to highest.

| step | p50 | p95 | p99 | runs | how | p50 per round |
|---|---:|---:|---:|---:|---|---|
| Instant match of a request | 0.013 | 0.034 | 0.040 | 2000 | `instant.match`, 12 phrases | 0.012 / 0.013 / 0.013 |
| Parse a command line | 0.010 | 0.015 | 0.016 | 2000 | `parse_line` | 0.010 / 0.010 / 0.011 |
| Safety gate, local decider | 0.023 | 0.195 | 0.271 | 2000 | `SafetyGate.check`, no model | 0.021 / 0.023 / 0.024 |
| Outcome judge, 150 screen texts | 0.244 | 0.396 | 0.598 | 2000 | `Outcomes.baseline` + `judge` | 0.230 / 0.244 / 0.246 |
| Sanitize one trace event | 0.011 | 0.012 | 0.016 | 2000 | `trace_export.value` | 0.010 / 0.011 / 0.011 |

### Brain and client over a local WebSocket (ms per command)

From the timing events of the 100 offline tasks; the simulated client applies each line
at once, so this is Glidepath's own overhead, not an app's.

These clocks come from the brain's session clock, `time.monotonic()`, which ticks every 15.625 ms
on this machine: each value is a whole number of ticks, and a p50 of one tick means at most one.

| clock | p50 | p95 | p99 | commands |
|---|---:|---:|---:|---:|
| line parsed to sent (gate included) | 15.0 | 31.0 | 46.0 | 201 |
| sent to acknowledged | 16.0 | 31.0 | 31.0 | 17 |

### End of speech to what the user sees (ms, simulated latencies)

`scripts/bench_speed.py`, 10 runs per scenario, seed 1: speech to text 300 ms, model first token 1200 ms, decision 400 ms, jitter ±15%. These are stand-ins: the numbers show the pipeline around them.

| scenario | endpoint p50 / p95 | feedback p50 / p95 | action p50 / p95 | done p50 / p95 | success |
|---|---:|---:|---:|---:|---:|
| search | 529 / 538 | 848 / 875 | 2111 / 2315 | 3108 / 3285 | 10/10 |
| answer | 525 / 534 | 834 / 889 | - / - | 2636 / 2785 | 10/10 |
| scroll | 547 / 556 | 839 / 900 | 868 / 928 | 870 / 935 | 10/10 |
| find | 506 / 517 | 848 / 867 | 2555 / 2693 | 4477 / 4591 | 10/10 |
| click | 508 / 514 | 818 / 869 | 2534 / 2661 | 3031 / 4501 | 10/10 |

### Offline suite (simulated desktop, stand-in planner)

From `local-commands.json` (commit 7de1f72): 100/100 verified, 0 false done, 0 unauthorized, 48 tasks with no model call, 1.73 model calls per verified task. The stand-in planner answers at once,
so compare calls, not task time.

| failure class | tasks | retried | stopped |
|---|---:|---:|---:|
| client_refused | 1 | 1 | 0 |
| not_installed | 3 | 4 | 0 |
| rejected_turn | 1 | 2 | 0 |
| safety_denied | 10 | 0 | 10 |
| slow_read | 1 | 1 | 0 |
| stale_target | 2 | 3 | 0 |
