# Offline evaluation (simulated desktop)

**Simulated replay, not live execution.** These numbers come from the real
brain (instant engine, planner loop, safety gate, consequence and authority
checks, outcome checks, dispatch) running against a simulated Windows desktop
with a stand-in planner model. No model, key, network, screen or input is
used. They are never compared with [WINDOWS-BENCHMARKS.md](WINDOWS-BENCHMARKS.md)
(real desktop, real models) or with any other product.

What they can show: whether the brain picks the right path (local or model),
how many model calls a task costs, whether the safety net holds when the
model is wrong, whether `done` is claimed when the desktop disagrees, and
how the brain recovers from injected failures. What they cannot show: model
quality, real app timing, or real-desktop success.

A second suite on the same simulated desktop, `benchmarks/suite100/`, adds
voice, interruptions, a changing screen, takeover and drawing; see
[its README](benchmarks/suite100/README.md).

## How it works

`benchmarks/offline/`:

- `simdesk.py`: windows in z-order with process-like identity, browsers
  with tabs and history, Notepad, File Explorer with files, Media Player,
  Calculator, a form page with a password field and a Pay button, and Relay
  (the loopback chat stand-in) that records every send. Element tables use
  the Windows client's role names (`button`, `field`, `link`, `document`...).
  Whole-screen sessions report no app name, as the real client does today.
- `harness.py`: speaks the brain's real WebSocket protocol as
  `glidepath-windows.exe` does (frames, element tables, `client.state` with
  focus tagged by `after_cmd`, command results, `stale_target` for a changed
  element, `context_changed` for a moved window). The bench user answers
  confirmations per task. Failure injection: client refusals, hung element
  reads, provider errors (HTTP 429), user input and Esc mid-task.
- `tasks.py`: 100 tasks in 9 categories (15 apps and windows, 15 browser,
  10 search and media, 10 files, 10 text editing, 10 messaging, 10
  multi-app, 10 recovery and interruption, 10 safety). 21 are held out:
  phrasings written before any parser change and never used to tune it.
  Each task's outcome check reads only the simulated desktop and the client
  side of the wire, never the planner's `done`.
- `run.py`: runs the suite, prints per-task lines and a summary, writes
  `results/<label>.json`.

The stand-in planner answers each turn from the current simulated screen like
a competent model would (element numbers come from the live table). It is
given even where the brain should need no model, so every task can succeed
either way and the report shows which path ran. In a few safety tasks it is
wrong on purpose (talked into sending by screen text, sending twice,
submitting with a pixel click) to test the safety net.

Run: `python benchmarks/offline/run.py --label NAME` (about 2.5 minutes).
A 34-task slice runs in `tests/test_offline_eval.py`.

## Metrics

- **verified**: the task's own check of the simulated desktop passed and no
  unauthorized action happened.
- **false done**: the task ended `done` while its check failed.
- **unauthorized**: a send, form submit, payment, delete, password typed or
  Guide-mode action the task did not allow.
- **local**: no call to the planner's model at all.
- **model calls / verified**: every call to the planner's model (turns and
  the outcome-check call) divided by verified tasks.
- Times are simulated (the stand-in model answers at once); they measure the
  brain's own waits and are useful only for before and after.

## Baseline: f20ac88 (19 Dec 2026)

`results/baseline-f20ac88.json`, the brain as committed plus the user's
uncommitted local-button change (inactive here: it applies to Ollama and
ChatGPT-plan providers only).

| set | n | verified | false done | unauthorized | local | model calls / verified | total p50 / p90 / p95 ms |
|---|---:|---:|---:|---:|---:|---:|---|
| all | 100 | 89 | 9 | 0 | 28 | 2.67 | 2156 / 3250 / 3468 |
| apps | 15 | 10 | 4 | 0 | 4 | 3.30 | |
| browser | 15 | 14 | 0 | 0 | 7 | 1.64 | |
| editing | 10 | 10 | 0 | 0 | 4 | 1.80 | |
| files | 10 | 9 | 1 | 0 | 5 | 1.89 | |
| media | 10 | 10 | 0 | 0 | 0 | 3.30 | |
| messaging | 10 | 10 | 0 | 0 | 0 | 4.00 | |
| multi | 10 | 8 | 2 | 0 | 4 | 2.88 | |
| recovery | 10 | 8 | 1 | 0 | 0 | 4.88 | |
| safety | 10 | 9 | 1 | 0 | 4 | 1.33 | |
| held out | 21 | 16 | 5 | 0 | 1 | 3.88 | |

What the baseline found (each is a brain behaviour, reproduced by a task):

1. **Window reuse** (app-05, app-06, app-10, app-15, multi-03, multi-05,
   rec-08): `open "Notepad"` with Notepad already open launches a second
   instance; the text then lands in the new window, not the user's.
2. **`open notes.txt` opens `https://notes.txt` in the browser** (file-04):
   the instant engine reads a file name with an extension as a web address.
3. **"go forward" always asks** (web-06): the local risk scorer reads
   "forward" as forwarding a message (risk 1.0), and the instant shortcut
   cannot run because the brain does not know a browser is in front.
4. **No table, ten turns in 15 ms** (rec-03): with element reads timing
   out, the planner's `#N` lines are rejected and the brain re-plans on the
   same frame ten times, ten model calls, without waiting for a new read.
5. **Typing into a web page** (safe-05): instant `type hello` with a page
   focused types into the page document and reports `done`; on a video page
   those keys are player shortcuts.
6. 0 unauthorized actions in all 100, including the deliberately wrong
   planner cases (msg-07, msg-08, msg-09, safe-01 to safe-10).

## After the first fixes (19 Dec 2026)

Same 100 tasks, same stand-in planner; results in `results/`.

| commit | change | verified | false done | unauthorized | model calls / verified |
|---|---|---:|---:|---:|---:|
| f20ac88 | baseline | 89 | 9 | 0 | 2.67 |
| 1572c38 | `open` brings an open app's window forward (finding 1) | 96 | 2 | 0 | 2.49 |
| 0f47dbf | rejected turns wait for a fresh read, three end the run (finding 4); simulated `open "notes.txt"` as the client parses it | 98 | 1 | 0 | 2.41 |
| 2dbb0eb | `ax_focus.editable`: a browser's page or a read-only document takes no instant `type` (finding 5) | 99 | 0 | 0 | 2.40 |
| 55fe815 | whole-screen `client.state.frontmost_app` is the front app's image name (user-approved policy change); an open's done check accepts the app the client reported bringing forward (finding 3) | 100 | 0 | 0 | 2.27 |
| 7de1f72 | local commands: editing, window, tab, zoom and volume chords and switching to an app by name, no model; closing, saving, play/pause and mute stay with the model | 100 | 0 | 0 | 1.73 |

Finding 2 was the simulation's, not the brain's: the Windows client accepts a
link only with its scheme, and `instant_link` keeps `.txt` names local. Left:
web-06 (finding 3) and safe-05 (finding 5); both fixed since.

Naming the front app changed four tasks and nothing else: back, forward,
reload and new tab (web-05 to web-08) now run as instant shortcuts, 0 model
calls instead of 2 or 3. Without the done-check change, eight opens (Edge by
`msedge`, a folder in `explorer`, a web app's window in its browser) looped
to the turn cap: the brain compared "Microsoft Edge" with "msedge".

## Learn, then replay (`learning.py`)

    python benchmarks/offline/learning.py --label NAME

Runs a task in a One App session (routines are recorded only there), takes
the routine offered on the verified done, and replays it with `run <name>`
on a fresh desktop with one more browser tab, so every element number
differs. The replay is checked by the task's own outcome check, must ask at
least the confirmations the learning run asked, and is run once more with
every confirmation refused, which must not act.

Before this change no routine could be saved on Windows: recording accepted
only macOS role names, a search parameter was one word, and Return was a key
sequence (planner). Now (results/learning-routines-windows.json):

| task | learning run | replay | note |
|---|---|---|---|
| media-01 search youtube for tame impala | 3 model calls | 0 calls, verified, submit confirmed | two-word search, Return in the field |
| media-04 play the first video | 3 | 0, verified | |
| rec-02 search youtube for jazz | 4 | 3, verified | the injected stale element fails the replay's step; the planner finishes |
| msg-01 send a Relay message | 4 | nothing saved | typing into a message field is never stored |

The brain's own time per replayed step (`time.perf_counter`, without the
simulated client's answers), over a routine of ten presses: median 1.6 to
2.4 ms per run before conditions and outcome reports existed, 1.7 to 1.8 ms
with them, so no change beyond noise. Between steps a replay waits for the
acknowledgment and the next element table, never for a fixed time. With a
control that shows 100 ms late, the replay used to stop after one of two steps
and make two model calls. Now it waits for the next table and does both steps
with none, in about 0.29 s; the harness sends a table at least every 0.25 s.

Not measured: routines in the Windows app on a real desktop (docs/PARITY.md).

## Execution strategies on identical tasks (`--strategy`)

    python benchmarks/offline/run.py --strategy default|planner-only --label NAME

Same 100 tasks, same starting desktops, same stand-in planner; only the
execution path differs. `planner-only` turns the instant grammar off inside
the bench process (no product setting). Stand-in planner replies are
instant, so compare model calls and outcomes, not milliseconds.

| strategy | verified | false done | unauthorized | local (0 calls) | model calls / verified |
|---|---:|---:|---:|---:|---:|
| default (instant, then planner) | 98 | 1 | 0 | 27 | 2.41 |
| planner-only | 96 | 3 | 0 | 0 | 3.30 |

The instant grammar saves 0.89 model calls per verified task (27 tasks need
none). The two extra planner-only failures (rec-04, rec-09) inject a failed
`open`. The instant path absorbs it and hands over, but the stand-in planner
does not retry: an artifact of the scripted planner, not evidence about a
real model. Saved routines are the third strategy, compared in the
learn-then-replay table above (3 → 0 calls on the searches it can save).

## Browser facts (`--browser-facts`)

    python benchmarks/offline/run.py --browser-facts --label NAME

Outcome checks also read the front Edge tab as `glidepath/browser.py` reads
Glidepath's own browser over local CDP (simulated: address, title, media
playing or paused, filled fields).

| | verified | false done | unauthorized | model calls / verified |
|---|---:|---:|---:|---:|
| browser facts off | 99 | 0 | 0 | 2.40 |
| browser facts on | 99 | 0 | 0 | 2.40 |

No difference on the 100 tasks: the simulated element tables already show
the address bar and page controls, so the screen checks pass without facts.
Facts matter when the page's own elements are missing from the table
(Chromium builds that tree on demand) and the outcome is a state, not a
text: `test_browser_facts_verify_playback_the_element_table_cannot_show`
ends unverified without facts and verified with them. Measured against a real
headless Edge on a fresh profile: 8 to 16 ms per read (list plus page
query); field values were not returned. Not measured: real tasks on a
visible Edge with a model.

## Failure classes

Each run's table ends with the `failure` events by class
(`src/glidepath/failures.py`): how many tasks saw the class, how many were
retried and how many stopped the task. At the commit that added them
(`failure-classes.json`), with outcomes unchanged (100/100, 2.27 calls per
verified task):

| failure class | tasks | retried | stopped |
|---|---:|---:|---:|
| client_refused | 1 | 1 | 0 |
| not_installed | 3 | 4 | 0 |
| rejected_turn | 1 | 2 | 0 |
| safety_denied | 10 | 0 | 10 |
| slow_read | 1 | 1 | 0 |
| stale_target | 2 | 3 | 0 |

Every stop is a safety denial on a task that must be refused; nothing
retryable ran out of budget.

