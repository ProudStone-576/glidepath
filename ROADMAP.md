# Glidepath roadmap

Where Glidepath stands against Freefall (the MIT-licensed macOS project it is
forked from) and OpenAI Skydive (the public demos), what was measured, and
what comes next. Every "Verified" entry names how and when it was checked.
"Implemented" means the code and its tests exist but the feature was not
exercised on a real Windows desktop. Nothing here is a claim about Skydive's
internals; Skydive is compared only by what its demos show.

Measured numbers live in [WINDOWS-BENCHMARKS.md](WINDOWS-BENCHMARKS.md)
(real Windows desktop) and [BENCHMARKS.md](BENCHMARKS.md) (the brain's
simulated pipeline). Last updated 18 December 2026.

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
- **Safety gate** (`src/glidepath/safety/gate.py`): deny rules, floors for
  sends, deletes, closes, credentials and unknown focus, a risk scorer, and
  the mode gate on the client. Every path (instant, planner, Live, MCP) goes
  through it.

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
| Per-task approval memory for low-stakes prompts | Implemented with tests | `tests/test_approval_memory.py` |
| Independent outcome check | Benchmark only | `bench_windows.rs` checks the foreground app and title; the agent itself still trusts the planner's `done` plus the step_done decider |
| Element grounding (numbered UI Automation elements) | Verified | Element tables in every frame; `#N` commands |
| Visual grounding model | Implemented (Dexter pointer lane), not verified on Windows | `src/glidepath/point/` |
| Native real-time voice (Gemini Live, OpenAI Realtime) | Implemented, not verified on Windows | Needs a Live session from the app; the Windows app has no Live control yet |
| Continuous listening, a task per phrase | Verified (README "Live voice") | Windows Speech and local Whisper |
| Interruption (Esc twice, user input) | Implemented, client NACKs queued lines | `clients/core/src/session.rs` takeover handling |
| Companion overlay, pointer flight, highlights | Partial: companion window in the redesign (not merged); ink and highlights exist on macOS only | `clients/windows/desktop/Companion.cs` (uncommitted redesign) |
| Multi-monitor, DPI | Implemented (per-display capture, DPI-aware mapping), not benchmarked | `clients/windows/src/win/capture.rs`, `monitor.rs` |
| Continuous world state from Windows events | Missing: the client polls windows and focus; no WinEvent hooks | — |
| Application skills (Excel, Word, Outlook APIs) | Missing | — |
| MCP execution layer | Verified: tools list over stdio, Claude Desktop connected | 17 Dec |
| Prompt-injection hardening | Implemented: screen text, element names and app state go to models marked untrusted | `src/glidepath/brain/loop.py`, `src/glidepath/server/session.py` |
| 100-task Windows evaluation suite | Missing: 10 tasks today (3 held out) | `clients/windows/tests/bench_windows.rs` |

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
   **Next: outcome checks.** The model claims "played the first video"
   while the YouTube home page is in front (3 of 3 runs); a `done` should be
   checked against the window title and element table before it counts.
3. **Fewer planner turns.** Model time dominates every task the instant
   engine cannot run. Plan whole sequences per turn and verify by element
   state instead of a new screenshot when the element table can prove it.
4. **Outcome verification in the agent.** What the benchmark checks
   (foreground app, window title, focused element) becomes the agent's own
   check before it reports done.
5. **WinEvent hooks** for foreground, focus and window changes instead of
   polling, feeding a revisioned desktop state.
6. **Live on Windows**: a Live control in the app and a measured Gemini Live
   session.
7. **Evaluation suite to 100 tasks**, each with a Windows-side outcome check.
8. **Re-run the end-to-end benchmark** on 344b450, then the model path
   with a working model quota.
