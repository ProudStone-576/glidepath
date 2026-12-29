# Parity audit: Glidepath, Freefall and Skydive

Audited 19 December 2026 against this repository at 4691d48 (plus the
uncommitted working tree), the public Freefall repository
(github.com/walidboulanouar/freefall, `main` at 67d3757, pushed 18 Dec 2026)
and what is publicly shown of OpenAI Skydive. Every row names its evidence.
"Verified" means exercised on a real Windows desktop with the date and
source; "tested" means unit or end-to-end tests exist; "implemented" means
code exists without either. Nothing here claims knowledge of Skydive's
internals: it is compared only by public descriptions, and anything not
publicly documented is listed under [Unknown](#unknown-or-undisclosed).

Status words: **Exists** (works, tested or verified), **Partial** (some of
it, with the gap named), **Missing**.

## Existing capabilities

| Capability | Glidepath evidence | Freefall upstream | Skydive (public) |
|---|---|---|---|
| Any model (Anthropic, OpenAI, Gemini, OpenRouter, Ollama, LM Studio, vLLM, ChatGPT plan) | `src/glidepath/providers/`; verified ChatGPT plan, Gemini, Ollama 16–18 Dec (ROADMAP gap matrix) | Same adapters (`src/freefall/providers/`) | OpenAI models only (upstream README comparison table) |
| Streaming command lines, each run when complete | `commands.LineParser`, `brain/loop.py`, `brain/stream_guard.py` | Same | Unknown |
| Instant commands without a model | `instant.py`; real desktop 10/10 verified for Explorer, folders, VS Code (WINDOWS-BENCHMARKS.md, 17 Dec) | Same grammar (`src/freefall/instant.py`) | Unknown |
| Safety gate on every path (instant, planner, Live, MCP, routines) | `safety/gate.py`, Rust port `clients/brain/gate`, `tests/test_gate_*.py` | Same; upstream finished the Rust gate port (6557f21) | Asks before sends (public demos); mechanism unknown |
| Consequence-based send confirmation | `safety/consequence.py`, `tests/test_consequence.py`; Relay set 0 unauthorized sends in 12 refuse-mode runs (WINDOWS-BENCHMARKS.md, 19 Dec) | **Not upstream**: keyword and focused-field rules (9f629e4) | Unknown |
| Approval bound to window and focus | `safety/authority.py`, `clients/core/src/session.rs` `check_expect` | **Not upstream** | Unknown |
| Independent outcome checks, `done` judged against the element table | `brain/outcomes.py`, `tests/test_outcomes.py`; YouTube set false `done` 3 → 1 (19 Dec) | **Not upstream** | Unknown |
| Kill switch (Esc twice), user input takes over | `clients/windows/src/hooks.rs`, `win/monitor.rs`; session NACKs queued lines | Same | User can take over (public demos) |
| UI Automation element tables (`#N` commands) | `clients/windows/src/uia.rs`, `win/ax.rs` | Same | Unknown |
| Window and process identity (pid + creation time, Store app frames) | `clients/windows/src/winlist.rs` | Same file | n/a (macOS only) |
| Open an app, Store app, folder or link in the browser in front | `win/launch.rs`, e2e `store_apps_open_by_their_start_menu_name`; 05d3607 | Upstream opens links in the default browser | Unknown |
| `open` brings forward an open window when no app has that name | aba2591, e2e with fixture windows | **Not upstream** | Unknown |
| Recorded routines replayed without a model | `tasks/routines.py`, `server/routines.py`; offered only after a verified `done` (84ba6a9), or after the user showed the steps and saw them (`tasks/demonstrations.py`, `clients/core/src/demo.rs`) | Routines without the verified-only rule | Unknown |
| Native realtime voice (Gemini Live, OpenAI Realtime) | `live/`, chosen in the Windows app since 23 Dec; tested with a fake provider, **not verified with a real one on Windows** | Same plus a full-duplex Gemini option and `live/interactions.py` | Realtime voice (public demos) |
| Local speech (Windows Speech, local Whisper) | `audio/local_speech.py`, desktop `LocalVoice.cs` (uncommitted) | Whisper local; Parakeet and Canary on Mac | Unknown |
| MCP server | `mcp/`; verified with Claude Desktop 17 Dec | Same | n/a |
| Six-clock timing logs, offline speed benchmark | `clock.py`, `telemetry.py`, `scripts/bench_speed.py`, BENCHMARKS.md | Same | Unknown |
| Real-desktop Windows benchmark with Relay messaging fixture | `clients/windows/tests/bench_windows.rs`, `benchmarks/sim/relay.py` | **Not upstream** (upstream has a stubbed "everyday requests" bench on a fake Mac, `tests/bench/everyday_requests/`) | n/a |
| Signed updates, DPAPI keys, pinned dependencies | SECURITY.md, `update.py`, `providers/_win_acl.py` | Same lineage | n/a |

## Partially implemented

| Capability | What exists | What is missing | Evidence |
|---|---|---|---|
| Desktop state | Rust enumerates top-level windows with z-order, visibility, cloaking, minimized state and process identity (`winlist.rs`); `client.state` reports held keys, pointer, focus role and title, and a salted token of the front process | The brain never sees the window list. In a whole-screen session `frontmost_app` was always `None` until the user approved naming the front app (20 Dec 2026): it is now the front app's image name (`privacy::frontmost_for_wire`); there is no revision number on what the brain believes; windows are polled, not followed with WinEvent hooks | Code read; the 19 Dec Relay failures were all window context (WINDOWS-BENCHMARKS.md) |
| Deterministic command engine | open, folders, scroll (lines, pages, repeat), next and previous tab, zoom, find, back, forward, reload, new tab, undo, press, click, type, short sequences | Copy, paste, cut, select all, close tab, switch to tab N, media play and pause, volume, mute, minimize and maximize, switch to a named open window, a general "do that again" for safe actions. Browser-only shortcuts never match in a Windows whole-screen session because the front app is unknown (above) | `instant.py` grammar; `tests/test_instant*.py` |
| Recovery | Failed instant step → planner; slow element read retried; `open_not_found` and other unposted refusals send the planner back up to twice; reopen guarded; stale element tables refused on the client | No named recovery for a covered window, a wrong browser, an unexpected dialog or a changed layout; recovery is whatever the planner does next | `server/dispatch.py` `RECOVERY_HINTS`, `tests/test_background_recovery.py`, `tests/test_reopen.py` |
| Procedural memory | Element-semantic steps (role + label), one kind of parameter (one to six words from the request typed into a search field), replay through the gate, handoff to the planner on a mismatch. Named controls as conditions before the first and after the last step. Learned from a verified run or from the user's own clicks. The Windows app stores versions and counts, and switches a routine off after two misfits in a row. Tested offline only: fake windows, the real brain over a loopback socket, a type check for Windows | Typed parameters beyond search words, matching beyond `run <name>` and `run <name> with <words>` (typed, spoken, or by a realtime model), conditions between steps, a replay or a demonstration measured on a real Windows desktop | `tasks/routines.py`, `tasks/conditions.py`, `server/routines.py`, `clients/core/src/demo.rs`, `clients/windows/desktop/Settings.cs`, `tests/test_routine_learning.py`, `clients/core/tests/demo.rs` |
| Performance reporting | Per-action six clocks in JSONL, per-run summaries for the Windows bench (`benchmarks/sim/summarize_runs.py`), p50/p95 for the offline speed bench | One report over all local traces with p50/p90/p95 per stage, tokens, cost, model calls per verified task, local share, routine reuse, recovery and intervention rates | `telemetry.py`, `scripts/bench_report.py` |
| Visual overlay | Since 23 Dec: pointer flight, shapes, ink, numbered steps, labels and answer cards (`clients/core/src/draw.rs`, `Drawings.cs`) | Icons; closing a drawing with a click (the layer is click-through, Esc clears it) | App self-tests `--settings-test` and `--smoke` |
| Live voice on Windows | Providers, agent and, since 23 Dec, the control in the Windows app | Never measured on Windows with a real provider | ROADMAP gap matrix |

## Missing

| Capability | Notes |
|---|---|
| Model routing by cost level (local → routine → small → standard → advanced) | One planner model per session; the decider is separate. No router, no provider health, no budget |
| HTTP 429 and quota handling | `providers/_http.py` turns every status ≥ 400 into one `ProviderError`; no `Retry-After`, no backoff, no health record. A quota error ends the run (seen in the 17 Dec Notepad tasks) |
| Token and cost accounting | `StreamTiming` has `input_tokens` and `output_tokens`; nothing sums them per task or prices them |
| WinEvent hooks (foreground, create, destroy, name change, focus) | Foreground, focus, and name/state changes in the front app are hooked (`win/monitor.rs`); they gate the focus read after commands. Window shown, hidden, destroyed, moved, minimized and cloaked are hooked too and make a frame due at once; the list itself is still read for every frame |
| Offline task suite with independent verifiers | 10 real-desktop tasks plus 4 messaging and 3 YouTube; 5 offline speed scenarios. Upstream added 10 stubbed everyday requests. No 100-task suite, no failure injection, no interruption cases |
| Application skills (Excel, Word, Outlook object models) | Neither project has them |
| A run whose every line is refused stops early | Upstream 2a563a4 (#1226) stops after three such turns; Glidepath still spends its turn budget |
| Consent screen before the first frame in the headless clients | Upstream `clients/core/src/consent.rs`; Glidepath's desktop app asks in C#, the headless Rust client prints a disclosure |
| Shell obfuscation in the Windows deny check | Upstream 7b05b12 (#607, #460); not ported |

## OpenAI's Skydive announcement, feature by feature

Added 23 December 2026 from https://openai.com/index/meet-skydive/ (14 Dec
2026, updated 18 Dec). It compares what each product says it does, not how
well: Glidepath has not been measured against Skydive, and no number of
OpenAI's is claimed or matched here.

| Skydive, as announced | Glidepath on Windows | Status |
|---|---|---|
| Turns speech or text into actions on the computer | Voice or typing, in Take over, One app, Teach me and Preview | Exists |
| Watches the screen live | Frames when something changes; the realtime model gets them while you talk | Exists |
| Starts the first step while you are still talking | The realtime model may act before you finish. Phrase by phrase, opening an app and “stop” begin in the pause; everything else waits for the whole phrase, so that half a sentence never sends or deletes ([SPEECH.md](SPEECH.md)) | Partial: not measured with a real provider on Windows |
| Switch between voice and text in one session | Type while it listens | Exists |
| Drawings, annotations and text over the apps | Shapes, ink, steps, labels, answer cards | Exists |
| Text and background colours change by asking | Also text size, and also without the AI | Exists |
| Adjustable cursor speed | Instant, fast, normal, slow; by asking or in Settings | Exists |
| Stop with a button, Esc twice or the start shortcut | Button, tray, Esc twice, the shortcut (Ctrl + Space), saying or typing “stop” | Exists |
| Moving the mouse gives control back | Mouse or keyboard stops what it is doing; hands-free it goes on listening | Exists |
| Pauses before sending messages and deleting for good | By consequence, bound to the window and focus it was asked for | Exists |

## Architectural differences

- **Process model.** Glidepath on Windows is three processes: the C# WPF app
  (`clients/windows/desktop`), the Python brain and the Rust client
  (`glidepath-windows.exe`) over a local WebSocket. Upstream's primary
  client is a Swift macOS app; its Windows and Linux clients are previews of
  the same Rust client.
- **Safety model.** Upstream asks by keyword and focused field. Glidepath
  asks by consequence (anything that could submit text the agent typed),
  binds each yes to the window and focus it was given for, and checks the
  outcome independently of the model's `done`. These three are the main
  divergence and the reason the Relay set has 0 unauthorized sends.
- **What the brain knows about the desktop.** Both projects give the brain
  frames, an element table for one app and the focused element. Neither
  gives it a window list. Glidepath's client additionally hashes the front
  process into a token for approvals.
- **Routines.** Same data model in both; Glidepath only offers one after a
  verified outcome, or after the user showed the steps on purpose.

## Performance bottlenecks (measured)

| Where | Measured | Source |
|---|---|---|
| Planner turn | Time to first command 1.8 s p50 / 2.2 s p90 (Gemini 3.5 Flash-Lite, 109 turns); 3.9–4.7 s p50 on 18 Dec; 6–9 s per turn on the ChatGPT plan | ROADMAP "Model routing", WINDOWS-BENCHMARKS.md |
| Turns per task | 2.7 planner turns per run, 4.0–4.6 model calls per verified run (19 Dec sets) | ROADMAP |
| App launch and readiness | 0.8–1.5 s, mostly the app | ROADMAP |
| Session start to first frame | 159 ms p50 after 344b450 (was 387 ms) | ROADMAP |
| Store app list on an `open` miss | 12.5 s on every miss before aba2591, now cached | ROADMAP |
| Local work | Instant match 0.02–0.15 ms p50, parse 0.02 ms, gate 0.01–0.54 ms, full-screen capture 24 ms p50 | ROADMAP |
| Screenshot size | Gemini bills ~2,316 tokens per screenshot at 1920, 1280 or 960 px; latency did not follow size | WINDOWS-BENCHMARKS.md |

Conclusion from the numbers: local code is not the bottleneck. Model turns
are, then app readiness. The cheapest wins are tasks that never reach the
model (more deterministic commands, routines) and fewer turns per task
(knowing which window is where, so the model does not spend turns finding
it).

## Recommended implementation order

1. **Offline evaluation engine** (Phase 7). Nothing below can be measured
   without it while model quota is short. Real brain, real gate, simulated
   Windows desktop, scripted planner, 100+ tasks, independent verifiers.
2. **Deterministic commands** (Phase 3): the missing everyday commands,
   through the same gate. Measured by local share and model calls on (1).
3. **Desktop state in the brain** (Phase 1): a revisioned model from
   `client.state`, frames and element tables; the front app's identity
   from the client in whole-screen sessions; window reuse before launch;
   stale-observation rejection.
4. **Routine reliability** (Phase 4): counts, switching off, preconditions,
   postconditions and the previous version are built and tested offline.
   Typed parameters are open.
5. **Provider resilience** (Phase 5): 429 and `Retry-After`, backoff,
   health, budgets, token and cost accounting; routing only after a
   smaller model is measured on the same tasks.
6. **Performance report** (Phase 8) over local traces and offline runs.
7. **Real-time interaction on Windows** (Phase 6): Live control in the
   app, measured; overlay highlights.

## Evidence for comparisons

- Glidepath: file paths above; ROADMAP.md, WINDOWS-BENCHMARKS.md and
  BENCHMARKS.md for measurements; `git log` for commits named.
- Freefall: `gh api repos/walidboulanouar/freefall` (tree at 67d3757, README,
  commit messages 3072660–67d3757), read 19 Dec 2026. Upstream source was not
  copied.
- Skydive: only the public product description as summarized in the
  upstream README comparison (macOS, OpenAI models, ChatGPT Pro) and public
  demos showing voice control, on-screen pointer and confirmation before
  sending. No benchmark of Skydive was run and none is claimed.

## Unknown or undisclosed

- Skydive: model routing, whether it uses accessibility trees or pixels
  only, local caching or learning of procedures, latency per action,
  confirmation rules, how it verifies completion, how it recovers, what
  leaves the machine, Windows plans.
- Freefall: real-desktop success rates on Windows (its Windows client is a
  preview and publishes no Windows task benchmark), and how its everyday
  bench's ten cases map to the public comparison it cites (its own file
  says that list is not published).
