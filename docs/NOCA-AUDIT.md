# Comparative audit: Glidepath, Freefall, NVIDIA NOCA, Skydive

Written 20 Dec 2026, a source-level read of:

- **Glidepath**: this repository at 0f47dbf (plus the routine work in the
  same milestone).
- **Freefall**: upstream 67d3757 (18 Dec), as audited in [PARITY.md](PARITY.md).
- **NVIDIA NOCA**: github.com/NVIDIA/NOCA at ccf20b8 (19 Dec 2026), Apache
  2.0. NOCA was read only. No NOCA code was copied, and none is a dependency.
- **OpenAI Skydive**: only its public product description, as summarized in
  PARITY.md. There is no source, and no benchmark of it was run.

NOCA paths are relative to its repository root. A row's status uses the same
words as PARITY.md: *benchmarked* (measured on a defined set), *tested*
(automated tests), *implemented* (code without either), *partial*, *missing*.

## What NOCA is

It is a research toolkit for running computer-use agents against a
**separate target machine**:

- A Go CLI (`cmd/`) provisions targets (`cmd/vm.go`: Multipass VMs it
  creates and deletes, or an existing machine registered over SSH or
  locally).
- It starts three HTTPS services on each target (`controllers/`): computer,
  browser and terminal.
- It runs a Python agent (`agent/src/noca_agent/`, Pydantic AI) inside an
  OpenShell sandbox. The agent has three parts:
  - a planner that writes a typed step DAG (`planner.py`);
  - executors that each run one step with one profile's tools (`executor.py`,
    `profiles.py`);
  - an assessor that judges the evidence the steps recorded
    (`planner.py: assess_task`).
- The orchestrator (`orchestrator.py`) alone decides a task's state, and
  persists it in SQLite (`store.py`).

Glidepath is a different shape. It is a personal desktop agent on the
user's own machine:

- a Rust client captures, reads UI Automation and posts input;
- a Python brain streams one planner and runs each command line as it
  arrives;
- a safety gate stands between them.

NOCA is built for unattended, auditable experiments on disposable machines.
Glidepath is built for low-latency help on a live desktop the user is also
using. Most of NOCA's machinery (VM lifecycle, sandbox, TLS services,
credential router, MCP relay) solves problems Glidepath does not have.
**Only the ideas that fit Glidepath are worth taking, not the code.**

## Capability comparison

| Capability | Glidepath | Freefall upstream | NOCA | Skydive (public) |
|---|---|---|---|---|
| Planner / executor / assessor separation | **Partial.** One streamed planner (`src/glidepath/brain/loop.py`). The assessor is a separate text-only outcome plan, judged locally against element tables (`brain/outcomes.py`, `server/dispatch.py: _verify_done`). No executor role. | One planner, no outcome checks | **Implemented, tested.** Planner, executors and assessor are separate (`agent/src/noca_agent/planner.py`, `executor.py`, `orchestrator.py`). The assessor has no tools and only judges cited evidence. The orchestrator checks citations (`MAX_ASSESSMENT_CORRECTIONS = 2`). | Not documented |
| Task decomposition | **Partial.** Subgoals with screen checks (`brain/outcomes.py: plan`). The turn budget grows per subgoal met (`server/dispatch.py: _grow`). | No | **Implemented.** Typed step DAG with dependencies and a profile per step. The orchestrator rejects cycles and unknown references. Sequential or parallel scheduling (`orchestrator.py`). | Not documented |
| Execution feedback | **Tested.** Per-line refusals, stale targets, no-change after click or Return (`loop.py: _settle`), repeat detection (`_after_repeat`), no-progress naming (`dispatch.py: _after_turn`), rejected-turn wait and cap (`dispatch.py: _after_rejected`) | Repeat detection; three refused turns stop (#1226) | **Tested.** Typed action outcomes (admission, grounding, dispatch, readback, successor), `controllers/computer_controller/contracts/outcomes.py`. A compact step ledger (`agent/src/noca_agent/ledger.py`). | Not documented |
| Stale-action protection | **Tested.** Element refs bound to a table and frame. The client refuses a line whose window or focus changed (`clients/core/src/session.rs`, `expect`). Focus freshness via `after_cmd` (`dispatch.py: reported_focus`). | Same, minus focus binding | **Tested.** Actions are tied to an owned observation. The reconciler checks root generation, epochs and native-look ownership (`controllers/computer_controller/core/reconciler.py`, `services/coordinator.py`). Live preflight checks occlusion. There is no fuzzy re-resolution by title or position. | "Watches the screen" |
| Browser automation / CDP | **Missing.** The browser is driven like any app (UIA, keys). URLs are known only from window titles or the address field. | Missing | **Implemented.** browser-use plus direct CDP (`controllers/browser_controller/services/browser_controller.py`). It uses its own profile under `NOCA_BROWSER_ROOT/profile/default` (`launcher.py`). | Not documented |
| Desktop controllers | **Tested.** Rust client: UIA element tables, SendInput, per-display DPI capture (`clients/windows/src/uia.rs`, `win/capture.rs`). Window reuse on `open` (`win/launch.rs`, 1572c38). | Same base | **Tested.** Computer service with semantic (UIA/AT-SPI/AX) and visual lanes (`controllers/computer_controller/platforms/windows/semantic.py`, `native.py`). A physical-input ledger with ordered release (`core/physical_input.py`). | Desktop control, Windows-native |
| Windows target support | **Primary platform.** WPF app, Rust client, MSI. | macOS first | **Supported as a target.** A packaged Windows controller zip, started by a scheduled task (`docs/cli/README.md`, "VM usage"). Windows targets are registered existing machines, not created VMs. | Windows |
| Tool selection | **Partial.** Instant grammar first, no model (`instant.py`). Then the planner chooses element `#N` or coordinates. Saved routines by `run <name>`. | Instant, routines | **Implemented.** A profile per plan step (computer, browser, terminal), chosen by the planner. MCP tools found by search (`profiles.py`, `mcp.py`). | Not documented |
| Execution traces | **Tested.** Local JSONL per session (`telemetry.py`), `glidepath replay` (`cli.py: cmd_replay`), typed text redacted where sent (`redact.py`). Traces keep typed text and stay local. | Same | **Tested.** SQLite events, usage and artifacts (`store.py`). Audit events with secrets redacted (`audit.py: redact`). Public OSWorld trajectories (`traj.jsonl`, `summary.json`). | Not documented |
| Task assessment | **Tested, benchmarked offline.** Independent outcome checks on element text. A blind decider never confirms done (`dispatch.py: _blind_judge`). After a submit, "failed" becomes inconclusive. Offline: false done 9 → 1 in 100 (OFFLINE-BENCHMARKS.md). | None (decider only) | **Tested.** Success only when every requirement cites eligible evidence. An unresolved action outcome blocks success. A model ending its turn is not success (`agent/docs/architecture.md`, "How the agent decides a task is done"). | Not documented |
| Failure recovery | **Tested.** Failed instant step → planner. Stale target → new frame. A missing ack is never a reason to repeat. Rejected turns wait for a fresh read. Routine step unresolved → planner with progress (`server/routines.py: handoff`). | Partial | **Tested.** Uncertain actions are reconciled, not replayed. A crashed run resumes as `interrupted` and asks what took effect (`orchestrator.py`, `MAX_UNATTENDED_RECOVERIES = 3`). Replanning reuses verified work. | Not documented |
| Sandboxed execution | **N/A by design.** It acts on the user's own desktop. The acting lock (`safety/acting.py`) and kill switch (`safety/killswitch.py`) apply. | Same | **Implemented.** The agent runs in OpenShell. Agent-side writes are limited by Landlock (`agent/src/noca_agent/_write_guard.py`), Linux only, and refused elsewhere. | Not documented |
| Isolated benchmark environments | **Partial.** Simulated desktop, 100 tasks (`benchmarks/offline/`). Real desktop bench with fixture windows (`clients/windows/tests/bench_windows.rs`). No VM. | Stub bench | **Implemented.** Multipass VMs created and deleted per experiment (`cmd/vm.go`), demos with set-up and expected results (`examples/demos/`). No reset of a registered Windows machine. | Not documented |
| Model configuration | **Implemented.** Provider per role (planner, decider, outcome checker, STT) in `config.py`. No 429/Retry-After handling: `providers/_http.py` raises on every status ≥ 400. | Similar | **Tested.** OpenAI-compatible endpoint per role. Bounded retries for transient statuses (408, 409, 425, 429, 5xx, 529) with jitter and `Retry-After` (`agent/src/noca_agent/audit.py: ModelRetryPolicy`). Every retry is charged to the request budget. | Not documented |
| Agent skills | **Different kind.** Saved routines are learned from verified runs, replayed without a model, and gated (`tasks/routines.py`). No hand-written instruction skills. | Routines | **Implemented.** Hand-written `SKILL.md` folders with an optional Verification section that the assessor receives (`agent/src/noca_agent/skill_library.py`). Not learned from runs. | "Learns from what you do" (public claim, unmeasured) |
| Long-running task management | **Partial.** One task at a time, a task list, Esc and user-input takeover, time and turn limits. No persistence across a brain restart. | Same | **Tested.** Pause, stop, resume, respond and replan as persisted controls. A configuration change on resume is refused. Budgets carry over (`orchestrator.py`, `store.py`). | Real-time, interruptible |
| Approvals | **Tested.** Gate + consequence checks (`safety/gate.py`, `consequence.py`). A yes is bound to its window and focus (`safety/authority.py`). A per-task memory covers low-stakes asks only. | Gate | **Tested.** Every non-read action needs approval unless pre-approved for the task. An approval covers the exact action and arguments. A recovered task drops its pre-approval (`agent/docs/architecture.md`, "Approvals"). | Asks before sending |
| Terminal operations | **Missing as a backend.** Typed shell commands go through the gate's shell rules (deny list, obfuscation checks) like any typing. | Same, plus 7b05b12 | **Implemented.** A terminal service with operation tracking and cancellation. Read-only commands are allow-listed; everything else asks (`agent/src/noca_agent/executor.py: _READ_ONLY_COMMANDS`, `read_only_call`). | Not documented |

## What is worth taking, and what is not

Taken, in order of measured or expected impact on Glidepath's own failures:

1. **Bounded provider retries (NOCA `audit.py`)**. This is a real gap:
   Glidepath fails a task on the first 429 or 503. A model request has no
   desktop side effect, so a bounded retry before any line has streamed is
   safe. The user's rule on 429 ("do not keep consuming quota") limits it:
   - at most two retries;
   - only when `Retry-After` is short;
   - fail at once when the wait is long or quota is exhausted.
2. **Uncertain-outcome rule made explicit in failure classes**. Glidepath
   already never repeats an unacknowledged action. A classified failure
   field per refused or failed line makes the bounded replanning rules
   testable and comparable across strategies.
3. **Deterministic browser state** (from NOCA's CDP browser service, only
   as an idea). The URL, selection, form values and media playback state
   would let outcome checks stop guessing from window titles. It has to use
   a browser profile Glidepath launched itself, never the user's own
   profile without explicit consent. It is not built yet: it needs a client
   or brain CDP reader and a dedicated profile.
4. **Disposable Windows benchmark machine**. NOCA's Multipass VMs are Linux.
   It has no Windows VM reset. On Windows the built-in option is Windows
   Sandbox (`.wsb`, disposable by design), but it requires Windows 11 Pro,
   Enterprise or Education. This machine runs Windows 11 Home, so it is
   **blocked here**. The configuration can be written and checked
   statically, not run.

Not taken:

- A separate executor model per step and a step DAG. They add model calls
  per task, and Glidepath's measured cost is already model turns (2.7 per
  run, 4.0–4.6 calls per verified run on the 19 Dec sets). NOCA's own public
  trace uses 27 requests for one task.
- OpenShell, the HTTPS controller services, the credential router, the MCP
  relay. Infrastructure without a measured benefit for a local agent.
- browser-use as a dependency.
- Hand-written skills replacing routines. Routines are learned and verified;
  skills are instructions to a model and cost a model call to use.

## Gaps this audit leaves open

- NOCA was read, not run (it needs Multipass or a registered machine and
  model endpoints). No NOCA number is compared with a Glidepath number.
- Skydive: public description only.
- Freefall: as of 67d3757. Not re-read for this audit.

## Status after this audit (20 Dec 2026)

| Item from the brief | Status | Evidence |
|---|---|---|
| Bounded replanning from classified failures | **Implemented, tested, benchmarked offline.** `failures.py` gives every failure one class (stale target, context changed, screen moved, slow read, not installed, hinted refusal, safety denied, failed; per turn: rejected turn, no progress). One table sets retry, budget and the wait for a fresh frame; only classes that posted nothing retry. Each is a `failure` event in the trace (kept by `trace-export`) and counted by the offline bench. A stale target, unbounded before, now stops after three in a row. Offline: same 100/100 and 2.27 calls; 6 classes seen. | `src/glidepath/failures.py`, `tests/test_failures.py`, `benchmarks/offline/results/failure-classes.json` |
| Bounded provider retries | **Tested.** 408/425/5xx/529 and connection failures retried at most twice with jittered backoff, before anything streams. A 429 is retried only with a `Retry-After` of 5 s or less; otherwise it fails at once. Not benchmarked: the offline planner sits above HTTP. | `src/glidepath/providers/_http.py`, `tests/test_provider_retry.py` |
| Verified procedural learning | **Tested, benchmarked offline** (41c9b33): Windows roles, multi-word parameters, focus-bound submit, version in the client's files as before. | `benchmarks/offline/learning.py` |
| Comparative evaluation of strategies | **Benchmarked offline**: default vs planner-only vs routine replay. | OFFLINE-BENCHMARKS.md |
| Independent outcome assessment | **Tested, benchmarked offline** before this audit (outcome checks). Deterministic application state beyond element text is proposed (below). | `brain/outcomes.py` |
| Browser-level verification (CDP) | **Implemented and tested; benchmarked offline with no difference on the 100 tasks.** `glidepath browser` starts Edge or Chrome on Glidepath's own profile with a 127.0.0.1 port. Outcome checks read the focused page: address with query values, title, media playing or paused, selection, filled, checked or selected fields (never values). One fixed expression, method allowlist, and only the port in that profile's `DevToolsActivePort`. Real headless Edge: 8–16 ms per read. | `src/glidepath/browser.py`, `tests/test_browser_facts.py`, OFFLINE-BENCHMARKS.md |
| Hybrid routing (UIA, browser, visual, routines, terminal) | **Partial.** Instant grammar, then routines, then the planner with element (UIA) or coordinate (visual) lines; all through one gate. No browser or terminal backend. Terminal stays off. | `server/session.py`, `safety/gate.py` |
| Sanitized traces and offline replay | **Implemented and tested.** `glidepath trace-export RUN OUT` writes an allowlist copy: numbers, booleans, enum-like fields, and command shapes (verb, numbers, `#N`, key names); every other string becomes `<text>`. `glidepath replay` reads the copy with the same events, times and timing table. Audited on traces of all 100 offline tasks: 973 events, none of the 15 typed or shown values the originals hold. Not audited on real-desktop traces (none on this machine). | `src/glidepath/trace_export.py`, `tests/test_trace_export.py` |
| Disposable Windows VM benchmarking | **Blocked on this machine**: Windows 11 Home (no Windows Sandbox, no Hyper-V), no Multipass or VirtualBox, firmware virtualization off. Needs Windows Pro/Enterprise with Windows Sandbox, or another host. | `Win32_OperatingSystem`, `Win32_Processor.VirtualizationFirmwareEnabled = False` |

