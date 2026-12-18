# Glidepath on a real Windows desktop

Measured on one laptop: Windows 11 Home 26300, Intel Core i5-1135G7, Iris Xe
graphics, one 1920×1080 display. These are single-machine numbers on a desktop
that was also in normal use, not a lab result. The brain's simulated pipeline
(no screen, fixed model latencies) is measured separately in
[BENCHMARKS.md](BENCHMARKS.md); the two are never compared with each other or
with any other product's demos.

## Tasks end to end

`clients/windows/tests/bench_windows.rs`, 10 rounds per task, real apps, the
real brain. **Verified** means the harness itself saw the expected app and
window title in front after the task, not the planner's "done". Times are from
sending the request to the task's final state (p50 / p95). Code at 3550fce,
17 December 2026.

| Task | Verified | Warm p50 / p95 | Path |
|---|---|---|---|
| open file explorer | 10/10 | 2.2 / 2.9 s | instant |
| open file explorer and go to the Downloads folder | 10/10 | 1.9 / 2.8 s | instant |
| show me the Pictures folder (held out) | 10/10 | 1.7 / 2.4 s | instant |
| open vs code | 10/10 | 2.4 / 3.0 s | instant |
| open edge and search for the population of Canada (held out) | 8/10 | 7.2 / 10.2 s | instant |
| open calculator | 0/10 | 2.4 / 6.3 s | instant; the harness looked for the wrong process name (fixed in a2e5b88), not re-run |
| open chrome and go to example.com | 0/10 | 3.1 / 8.5 s | Chrome opens on its profile picker on this PC; the task is now handed to the planner instead of typing into it |
| open chrome and search for the weather in Toronto | 0/10 | 2.9 / 3.6 s | as above |
| open notepad and type … (2 tasks) | 0/10 | — | needed the planner; the ChatGPT plan's quota was used up during the run |

The same tasks on the code before this work (baabe83, 3 rounds, completion as
the planner claimed it, not verified): Explorer 2.9 / 3.5 s, Downloads 15.9 /
27.0 s, example.com 4.3 / 10.0 s, weather search 40.5 / 55.8 s, VS Code 1.7 /
2.0 s.

### Where a 2.2 s "open file explorer" went

From the brain's timing log of one run: the request reached the brain at
0.30 s, the open command (launch plus waiting for the window to answer) took
1.17 s, the brain finished at 1.47 s. The client received "done" 1.26 s after
it acknowledged the open. In that gap one capture cycle took 663 ms: the focus
read in it waited behind the element read of the window that had just opened.
Fixed in 344b450 (next section); the end-to-end run has not been repeated
since.

## Longer tasks across apps

`GLIDEPATH_BENCH_SET=complex`, 3 rounds per task, Gemini 3.5 Flash-Lite (the
model the user's app runs), 18 December 2026. Verified as above; the share
task counts only if a send was asked for and refused (the harness refuses
every confirmation while WhatsApp is in front). Before = bea9338 brain with
the 344b450 client; after = 3fd0003 (fixes listed below).

| Task | Verified before → after | Total time before → after | Model turns before → after |
|---|---|---|---|
| open youtube in edge and search for tame impala | 0/3 → **3/3** | 37.8, 19.0, 28.8 s → 17.2, 11.2, 22.0 s | 4, 5, 3 → 3, 2, 3 |
| … and play the first video | 0/3 → 0/3 | 5.0, 15.6, 70.9 s → 33.1, 18.1, 27.0 s | 1, 3, 10 → 5, 3, 4 |
| … open the first video and share its link on WhatsApp (own chat) | 0/3 → 0/3 | 62.7, 87.9, 38.7 s → 60.7, 59.6, 60.3 s | 7, 10, 6 → 10, 10, 10 (turn limit) |

Model time to first command line: 3.9–4.7 s per turn (p50), 1.4–10.5 s
range, the same before and after. Gemini bills a fixed ~2,316 tokens per
screenshot whether it is 1920, 1280 or 960 px wide, and its latency did not
follow the image size (4 rounds each, `gemini_ttft` probe). Every model turn
costs about 4 s that no client change removes, so the remaining speed is in
fewer turns.

What changed between the runs:
- **Wrong browser** (05d3607): `open "https://..."` went to the default
  browser (Firefox here) even right after `open "Microsoft Edge"`. A link
  now opens in the browser in front when it is one Windows lists.
- **Prompt** (b765db7): search a site by its results address; `open` needs
  no `wait`. Search now takes one line instead of 3–4 turns.
- **Skipped waits** (a360b2d): a `wait` right after an app `open` that came
  back ready is skipped (Gemini still writes `wait 2000` there).
- **Safety** (67da252, 3fd0003): in the first baseline round the model
  typed "check this out" and pressed Return in WhatsApp without being asked:
  one "yes" for Return in the browser's search box was remembered with no
  app name (whole-screen sessions report none) and covered WhatsApp. Without
  a known app nothing is remembered now, and in a task that messages or
  shares every Return asks.

Still failing: on "play the first video" the model clicks filter chips or
the YouTube logo and then writes `done` (3 of 3 runs ended on the YouTube
home page). Glidepath takes the model's `done` at its word; checking the
outcome itself is the next step.

## Client stages

| Measurement | Before | After | How |
|---|---|---|---|
| Focus read while an element read of a just-busy app runs | 505 ms, timed out, no focus reported | 14 ms | e2e `a_focus_read_does_not_wait_for_an_element_read`, median of 5, read only (344b450) |
| Full-screen capture cycle, 1920×1080 | — | 24 ms p50, 55 ms p95 | e2e `capture_stage_timings`, 40 frames: readback 7 ms, crop 3 ms, JPEG 14 ms (p50) |
| First frame of a new capture session | 601 ms p50, 692 ms p95 | not re-run | bench `capture_ms`, first sample of each of 100 runs (132–823 ms) |
| Session start to first frame (the app waits for it before sending the request) | 387 ms p50, 756 ms p95 | 159 ms p50, 199 ms p95 | `GLIDEPATH_BENCH_FIRST_FRAME=1`, 15 fresh sessions each, same brain, no task sent; before = bea9338's UI Automation worker |
| Capture cycle during a task (capture, focus read, state) | 82 ms p50, 699 ms p95, 1,697 ms max | not re-run | bench `capture_ms`, 335 later samples; a focus read could wait up to 500 ms in it until 344b450 |

## Brain, local work only

Python 3.11.9 on the same laptop, 2,000 runs each (300 for the gate), no model,
no network.

| Step | p50 | p95 | p99 |
|---|---|---|---|
| Instant-engine match of a request | 0.02–0.15 ms | 0.04–0.84 ms | 0.2–4.6 ms |
| Parse one command line | 0.02–0.03 ms | 0.04–0.09 ms | 0.1–0.7 ms |
| Safety gate, full assessment with the local risk scorer | 0.01–0.54 ms | 0.01–2.3 ms | 0.1–4.4 ms |

## Not measured yet

- The before/after model-path benchmark (planner tasks with a real model). A
  run started on 18 December was stopped by the user before it finished.
- Interruption latency (Esc twice to the last input stopping), Live voice
  sessions, multi-monitor and display scaling other than 100 %.
