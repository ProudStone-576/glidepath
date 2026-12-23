# Glidepath roadmap

Where Glidepath stands against Freefall (the MIT-licensed macOS project it is
forked from) and OpenAI Skydive (the public demos), what was measured, and
what comes next. Every "Verified" entry names how and when it was checked.
"Implemented" means the code and its tests exist but the feature was not
exercised on a real Windows desktop. Nothing here is a claim about Skydive's
internals; Skydive is compared only by what its demos show.

Measured numbers live in [WINDOWS-BENCHMARKS.md](WINDOWS-BENCHMARKS.md)
(real Windows desktop), [docs/SPEED.md](docs/SPEED.md) (this client against
an earlier one, on one Windows machine) and [BENCHMARKS.md](BENCHMARKS.md)
(the brain's simulated pipeline). Last updated 23 December 2026.

## Architecture as it is

```
Glidepath.exe (C# WPF)  ──spawns──▶  brain (Python: planner, instant engine, safety gate, MCP)
        │                                   ▲ WebSocket (JSON + binary frames)
        └──spawns──▶  glidepath-windows.exe ┘ (Rust: capture, input, UI Automation, launch)
```

- **Instant engine** (`src/glidepath/instant.py`): requests that need no
  judgement (open, folders, scroll, keys, typing, address-bar navigation and
  searches, sequences of these) run without a model, through the same safety
  gate and client acknowledgements as model lines.
- **Planner loop** (`src/glidepath/brain/loop.py`): one model turn per screen,
  command lines streamed and dispatched as they arrive.
- **Live** (`src/glidepath/live/`): native audio sessions with Gemini Live and
  OpenAI Realtime; other models get speech-to-text, the planner and spoken
  replies.
- **Stop and takeover** (`clients/core/src/transport.rs`, `session.rs`): a
  thread of its own reads the brain's messages, so a stop ends typing and a
  wait for an app that starts, instead of waiting behind them. Esc twice and
  the user's own keys and clicks are seen by the input hooks and end the task
  without a round trip.
- **Screen perception** (`clients/core/src/session.rs`): frames only when the
  picture, a window or the focus changed, plus a heartbeat. The controls of
  the app in front are read in the background, one read at a time: with the
  first frame after input, when the picture changes, and on a still picture
  after 300 ms, then less and less often (a browser builds a page's controls
  only once someone reads them). An unchanged table goes out as a short
  *unchanged* message. Before `press #N` only that one control is read again;
  anything doubtful reads the whole app.
- **Hands-free** (`src/glidepath/audio/`, `live/`): with local speech to text,
  "stop" and opening an app act before the sentence is over; nothing else
  does. A cloud service does the same once the user turns on **React sooner**,
  since a phrase may then be billed twice ([docs/SPEECH.md](docs/SPEECH.md)). A task that fails or is declined ends the task, not the conversation.
  A saved routine starts by its whole name once the sentence is over; a
  realtime model starts one with its tool `run_routine` and is told how the
  replay really ended.
- **Failures** (`src/glidepath/failures.py`): one table says for each way a
  step can fail whether another try is safe. Nothing is typed until an opened
  app is in front (`not_in_front`), an approved line runs only in the window
  it was approved in (`context_changed`; the Windows app hands the front back
  after its question), and "done" right after a step that never ran is
  questioned once.
- **Learning by demonstration** (`clients/core/src/demo.rs`,
  `src/glidepath/tasks/demonstrations.py`, `routines.py`, `conditions.py`):
  with the user's consent for one app and one task, their clicks become named
  steps with conditions before and after. It ends at a password field and
  never keeps typed text except words of the request. A replay that no longer
  fits falls back to the planner; two misfits in a row switch the routine off.
- **Safety gate** (`src/glidepath/safety/gate.py`): deny rules, floors for
  sends, deletes, closes, credentials and unknown focus, a risk scorer, and
  the mode gate on the client. Every path (instant, planner, Live, MCP) goes
  through it. Behind it, `safety/consequence.py` asks before any action that
  could submit text the agent typed or pasted (structure, not words), and
  `safety/authority.py` binds a yes to the window, and the client re-checks
  that window and focus before the line runs.
- **Outcome checks** (`src/glidepath/brain/outcomes.py`): one text-only model
  call at task start writes each subgoal's observable check (address,
  title, label); `done` is judged against the element table without a model:
  verified, failed (the planner is told what is missing) or inconclusive
  (the step_done decider answers, as before). The turn budget grows as
  subgoals are met (cap 24) and winds down after turns without progress.

## Gap matrix

| Capability | Status on Windows | Evidence |
|---|---|---|
| Any model (Anthropic, OpenAI, Gemini, OpenRouter, Ollama, LM Studio, vLLM, ChatGPT plan via Codex) | Verified: ChatGPT plan, Gemini, Ollama | Real tasks run from the app, 16–18 Dec 2026 |
| Instant commands without a model | Verified | Benchmark: Explorer, known folders, VS Code, Edge search, 10/10 verified by window title |
| Open any app, Store apps included | Verified | e2e `store_apps_open_by_their_start_menu_name`, ChatGPT opened by name, 17 Dec |
| Open known folders by name | Verified | e2e `open_finds_known_folders_by_name` |
| Keyboard focus reports to the gate | Verified | Bench logs: focus role after Ctrl+L, 17 Dec |
| Never type into a non-text target from an instant plan | Verified | Chrome profile picker detected, task handed to the planner |
| Recovery: failed instant step → planner, slow element read retried, reopen guarded | Implemented with tests | `tests/test_instant.py`, `tests/test_reopen.py`, `tests/test_background_recovery.py` |
| Per-task approval memory for low-stakes prompts | Implemented with tests; bound to one window | `tests/test_approval_memory.py` |
| Consequence-based send confirmation (no keyword needed) | Implemented with tests, Windows benchmark pending | `tests/test_consequence.py`, `tests/test_gate_focus_holds.py`, Relay set in `bench_windows.rs` |
| Approved line refused if its window or focus changed | Implemented with tests | `clients/core/tests/session_fake.rs` |
| Independent outcome check | Implemented with tests, Windows benchmark pending | `tests/test_outcomes.py`; the Windows app's decider answers step_done 0.5, so before this every `done` passed |
| Bounded adaptive turn budget, no-progress detection | Implemented with tests, not benchmarked | `server/dispatch.py`, `tests/test_outcomes.py` |
| Element grounding (numbered UI Automation elements) | Verified | Element tables in every frame; `#N` commands |
| Visual grounding model | Implemented (Dexter pointer lane), not verified on Windows | `src/glidepath/point/` |
| Native real-time voice (Gemini Live, OpenAI Realtime) | Implemented in the app with tests, not verified with a real provider on Windows | Settings › Hands-free voice; `clients/windows/src/bin/desktop.rs`, `clients/core/tests/brain_e2e.rs` (fake live provider), app self-test `--smoke` |
| Typing into a running voice conversation | Implemented with tests | `input.text.append` `live: true`, `tests/test_live.py`, app self-test `--smoke` |
| Changing Glidepath's text, colours and cursor speed by asking | Implemented with tests | `clients/windows/desktop/Look.cs`, app self-test `--settings-test` |
| Continuous listening, a task per phrase | Verified (README "Live voice") | Windows Speech and local Whisper |
| No action from speech that ends mid-thought | Implemented with tests (push to talk, continuous partials and finals); 0 of 114 complete requests flagged, 29% of all truncations of the 100 task texts caught (the rest end on a content word). Speech-to-text confidence is not used: the STT interface returns text only | `audio/utterance.py: cut_off`, `tests/test_speech_cut_off.py` |
| Interruption (Esc twice, user input) | Implemented, client NACKs queued lines | `clients/core/src/session.rs` takeover handling |
| Companion overlay, pointer flight, drawings (shapes, ink, steps, labels, answer cards) | Implemented with tests. Not on Windows: icons, and a click on a drawing to close it (the layer is click-through) | `clients/core/src/draw.rs`, `clients/windows/desktop/Drawings.cs`; `--settings-test` checks the pixels, `--smoke` draws from the planner to the screen |
| Multi-monitor, DPI | Implemented (per-display capture, DPI-aware mapping), not benchmarked | `clients/windows/src/win/capture.rs`, `monitor.rs` |
| Continuous world state from Windows events | Partial: focus WinEvents gate the focus read after commands; window WinEvents (shown, hidden, closed, moved, minimized, cloaked, brought forward) make a frame due at once. The window list is still read for every frame (events arrive after the change), and the brain keeps no revisioned model | `win/monitor.rs`, `session.rs: FocusEvents, WindowEvents` |
| Application skills (Excel, Word, Outlook APIs) | Missing | — |
| MCP execution layer | Verified: tools list over stdio, Claude Desktop connected | 17 Dec |
| Prompt-injection hardening | Implemented: screen text, element names and app state go to models marked untrusted | `src/glidepath/brain/loop.py`, `src/glidepath/server/session.py` |
| 100-task evaluation suites (simulated) | Implemented: `benchmarks/offline` (21 held out) and `benchmarks/suite100` (voice, interruptions, changes, takeover, drawing) | OFFLINE-BENCHMARKS.md, `benchmarks/suite100/README.md` |
| Whole tasks on a real Windows desktop | 19 tasks in CI with a stand-in model (they judge Glidepath, not a planner); 10 with a real model, run by hand | `benchmarks/desktop/`, `clients/windows/tests/bench_windows.rs` |
| Saved routines on Windows | Implemented and tested offline (lowercase roles, multi-word search, focus-bound submit, conditions, versions, switching off); the Windows app saves and replays them | `benchmarks/offline/learning.py`, `tests/test_routine_steps.py`, `tests/test_routine_learning.py` |
| Learning from the user's own clicks | Implemented for the Windows app; tested on fake windows and type-checked for Windows, not yet used on a real desktop | `clients/core/tests/demo.rs`, `clients/windows/tests/e2e_windows.rs` |

## Where the time goes (measured)

Local work is not the bottleneck:

| Step | p50 | p99 | How |
|---|---|---|---|
| Instant match of a request | 0.02–0.15 ms | 0.2–4.6 ms | `instant.match`, 2,000 runs |
| Parse a command line | 0.02–0.03 ms | 0.1–0.7 ms | `parse_line` |
| Safety gate, rules and local risk scorer | 0.01–0.54 ms | < 5 ms | `SafetyGate.assess` with the `local` decider |

The cost is in the model (6–9 s per planner turn on the ChatGPT plan,
time to first command line 3–4 s), app launch and readiness (0.8–1.5 s,
mostly the app itself), the first frame of each client session (601 ms p50)
and, until 344b450, focus reads that waited up to 500 ms behind element reads
of an app that had just opened. A full-screen capture itself is 24 ms p50.

Windows numbers for the brain's own steps, the local WebSocket round trip
and end of speech to feedback (simulated model latency) are in
PERFORMANCE.md (`scripts/perf_report.py`). Found while measuring: the
brain's session clock is `time.monotonic()`, which ticks every 15.625 ms on
Windows, so every timing the brain logs or reports there is a whole number
of ticks. Moving it to `perf_counter` touches every timestamp producer,
`brain/loop.py` included, so it waits for the uncommitted loop.py work.

## Next, in order of measured impact

1. **Done (344b450): focus reads off the element-read queue.** 505 ms
   (timed out) → 14 ms while an element read runs.
   The same fix took session start to first frame (which the app waits
   for before it sends the request) from 387 to 159 ms p50, 756 to 199 ms
   p95.
2. **Done (18 Dec): longer web tasks.** Links open in the browser in
   front, sites are searched by address, waits after a ready open are
   skipped: "open youtube in edge and search for tame impala" went from
   0/3 verified to 3/3 (11–22 s, Gemini 3.5 Flash-Lite).
   The model claimed "played the first video" while the YouTube home page
   was in front (3 of 3 runs). **Implemented 19 Dec, benchmark pending:**
   outcome checks (`brain/outcomes.py`).
3. **Fewer planner turns.** Model time dominates every task the instant
   engine cannot run. Plan whole sequences per turn and verify by element
   state instead of a new screenshot when the element table can prove it.
   **Local commands (20 Dec, offline):** one-chord editing, window, tab,
   zoom and volume phrases and `switch to` / `bring up` / `launch` an app
   run without a model; closing, saving, play/pause and mute stay with the
   model (destructive, or a toggle whose state the brain cannot see).
   Offline 30 → 48 local runs, 2.27 → 1.73 model calls per verified task,
   median task 2.1 s → 63 ms. Not measured on the real desktop.

4. **Outcome verification in the agent.** Implemented (above); open:
   measure verified success and false completion on the Windows set, and
   save routines only after a verified outcome.
5. **Desktop state manager** (next, by measured impact). Every remaining
   failure in the 19 Dec Relay and YouTube runs is window context, none is
   safety: the agent cannot switch to a window that is already open (a web
   app is not an installed app), a window it opened covers the one it needs,
   and a link opens in another browser. A revisioned model of running apps,
   their windows, what is visible and what has focus, fed by WinEvent hooks
   instead of polling, with a `switch` to a known window and a check that the
   target is visible before acting. See WINDOWS-BENCHMARKS.md.
   **First part done (aba2591):** `open "Name"` with no installed app of
   that name brings forward the open window whose title names it (0.4 s,
   e2e-tested with fixture windows); the Store app list it used to wait for
   (12.5 s on every miss) is checked after it and cached. Not re-measured
   on the Relay set yet (Gemini quota). **Second part done (1572c38):**
   `open` of an installed app that already shows a window brings that window
   forward instead of starting another instance (offline suite 89 → 96/100).
   **App identity done (20 Dec, user-approved):** whole-screen sessions name
   the front app by its image (`privacy::frontmost_for_wire`), never the
   client's own; Private sessions still never name another app. Offline
   99 → 100/100, 2.40 → 2.27 model calls per verified task. **Focus
   WinEvents (20 Dec):** out-of-context hooks on the input monitor's thread
   count events that may move focus; while the count stands still the
   session skips the UI Automation focus read it made every 40 ms after
   commands, and the read that concludes "settled" is still a real one.
   Fake session: 6 → 2 focus reads per settled batch (5 of 5 runs). Hooks
   missing or lost: polling as before. Not run on the real desktop yet (the
   gated e2e test spawns a window that takes focus); the cost of one real
   UIA focus read is not measured. **Window WinEvents (20 Dec):** a
   top-level window of another app shown, hidden, closed, moved, minimized
   or cloaked makes a frame due at once, at most every 150 ms; before, the
   desktop host waited for its next frame (650 ms pace). Caching the window
   list on events was measured and dropped: one read is 4.5 ms p50 / 9 ms
   p99 here (393 raw windows, 3 rounds of 300), but WinEvents arrive after
   the change, and in Private mode that list decides which pixels are
   captured, so every frame still reads it. Open: a revisioned desktop
   model in the brain.
6. **Model routing (investigated 19 Dec, not built).** From the session
   traces of the 19 Dec runs (Gemini 3.5 Flash-Lite): a planner turn's time
   to first command is 1.8 s p50 / 2.2 s p90 (109 turns), 2.7 turns per run;
   the outcome-check call is 1.0 s p50 / 1.3 s p90 (43 calls), runs beside
   the first planner turn and adds no wait unless the model says done in its
   first turn (then at most 1.5 s). It is text only, about 400 output tokens
   at most, already on the cheapest model in use; routing it elsewhere would
   save little. The step_done question already runs locally (the offline
   decider), which is why outcome checks were needed. What would save the
   most is fewer planner turns, not a cheaper model per turn: 4.0 to 4.6
   model calls per verified run on the 19 Dec sets. Not measured: a smaller
   planner model on the same tasks. **Done (20 Dec): bounded provider
   retries** for passing server errors; a quota 429 fails at once
   (`providers/_http.py`). See docs/NOCA-AUDIT.md for the NOCA comparison.
7. **Fewer confirmations without weaker checks.** 16 confirmations in 12
   approved messaging runs; some come from the older keyword layer (any
   click in a task that says "send"), not from a submit.
8. **Live on Windows**: the control is in the app (23 Dec). Still to do: a
   measured Gemini Live and OpenAI Realtime session on a real desktop.
9. **Evaluation suite to 100 tasks**, each with a Windows-side outcome check.
10. **Re-run the end-to-end benchmark** on 344b450, then the model path
   with a working model quota.
