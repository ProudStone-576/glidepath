# Speed, before and after

Rendered by `scripts/speedup_report.py` from `benchmarks/realtime/`; do not edit by hand.

Genuine desktop runs: the shipped `desktop.exe` on the desktop of a GitHub Windows runner, with real
input, screen capture and UI Automation. A test program stands in for the brain and no model takes part,
so no number here holds any model, speech or network time. The earlier commit ran before and after the
later one on the same machine; a difference no larger than theirs, or under 10 %, reads *no change*,
and fewer than three samples are *not judged*. Values are medians.

## d6b58ff against 86ed340 (2026-12-23)

Evidence: CI run [51359919995](https://github.com/ProudStone-576/glidepath/actions/runs/51359919995), raw samples in `benchmarks/realtime/2026-12-23-client/`.

| Component | Before | After | Speedup | What changed |
|---|---:|---:|---:|---|
| Screen perception: a press, until the element table shows its result | 1692 ms (max 1723, n=40) | 179 ms (max 202, n=20) | 9.5x | elements are read again when the picture changes or input was posted, not on a 1.5 s timer |
| Interruption: a stop from the brain (spoken stop, corrected instruction), until typing ends | 7876 ms (max 7890, n=10) | 8.4 ms (max 10.8, n=5) | 938x | the stop is seen when it arrives, not after the line; before, this is the time the rest of the text took |
| Interruption: Esc twice while an app starts, until the brain knows | 179 ms (max 360, n=6) | 25.8 ms (max 26.6, n=3) | no change | waiting for the app's window ends on the user's input |
| Local action: one press, sent until acknowledged | 39.4 ms (max 54.0, n=40) | 36.5 ms (max 54.6, n=20) | no change | - |
| Human takeover: the user's key, until the agent's typing ends | 0.0 ms (max 0.0, n=20) | 0.0 ms (max 0.0, n=10) | no change | - |
| Human takeover: the user's key, until the brain knows | 3.2 ms (max 14.8, n=20) | 8.4 ms (max 11.8, n=10) | no change | - |
| Emergency stop: Esc twice, until typing ends | 1.5 ms (max 3.0, n=2) | 0.0 ms (n=1) | not judged | - |
| Emergency stop: Esc twice, until the app says Stopped | 27.8 ms (max 29.6, n=2) | 6.7 ms (n=1) | not judged | - |
| Idle: element messages in 12 s | 6.0 (max 6.0, n=2) | 16.0 (n=1) | not judged | a still picture is now answered with a short *unchanged* message, so the brain need not wait 300 ms for a table |
| Idle: frames sent in 12 s | 18.0 (max 18.0, n=2) | 18.0 (n=1) | not judged | - |
| Idle: data sent in 12 s | 1041 KB (max 1041, n=2) | 1041 KB (n=1) | not judged | - |
| Idle: CPU of the host, share of one core | 1.4 % (max 1.8, n=2) | 0.8 % (n=1) | not judged | - |
| Start: consent until the brain has the first frame | 172 ms (max 196, n=2) | 147 ms (n=1) | not judged | - |

| Target | Before: median / worst | After: median / worst | Worst meets it |
|---|---:|---:|---|
| Emergency cancellation < 150 ms | 1.5 / 3.0 ms | 0.0 / 0.0 ms | yes |
| Emergency cancellation < 150 ms, while an app starts | 179 / 360 ms | 25.8 / 26.6 ms | yes |
| Human input takeover < 100 ms | 0.0 / 0.0 ms | 0.0 / 0.0 ms | yes |
| Mid-task redirection < 500 ms (the host's part) | 7876 / 7890 ms | 8.4 / 10.8 ms | yes |
| Local routine dispatch < 50 ms (one step, acknowledged) | 39.4 / 54.0 ms | 36.5 / 54.6 ms | **no** |
| Idle CPU < 2 % (the host, share of one core) | 1.4 / 1.8 % | 0.8 / 0.8 % | yes |
