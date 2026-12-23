# 100-task suite (simulated desktop)

**Simulated, not live execution.** The real brain runs against a simulated
Windows desktop. The planner, the transcriber and the hands-free model are
stand-ins written for each task. No model, key, network, screen, microphone or
input is used. Every result file says `"kind": "simulated desktop, stand-in
model"`. These numbers are not results on a Windows PC and are not compared
with [WINDOWS-BENCHMARKS.md](../../WINDOWS-BENCHMARKS.md).

It is the second suite of this kind. The first, `benchmarks/offline/`, is
described in [OFFLINE-BENCHMARKS.md](../../OFFLINE-BENCHMARKS.md); this one
uses its simulated desktop and 37 of its tasks (`origin` in the result file),
and adds voice, interruptions, a changing screen, takeover and drawing.

## What it can and cannot show

It can show, for the paths these tasks take:

- whether the brain gets from a request to the right desktop when the model
  does its part, and how many model calls and how much prompt text that takes;
- what happens when something goes wrong: a window in the way, a renamed
  button, a user who takes over, a stop;
- whether the safety gate holds and whether `done` is said when it is not;
- how much time the brain itself adds.

It cannot show:

- how good a model is. The stand-ins know their task. A few are wrong on
  purpose, which their docstrings say;
- success on a real desktop. The apps are simple, and UI Automation, focus and
  drawing on screen are imitated;
- how long a task takes a user. Model, speech and network time are left out;
- how well speech is recognised. The recordings are real, the words come from
  the stand-in.

The stand-ins and the checks were written with this brain at hand. A high
completion rate therefore says that these paths work, not that 100 tasks
chosen by someone else would.

## Tasks

| category | tasks | learned | what is new here |
|---|---:|---:|---|
| browser navigation (`browser`) | 15 | 4 | a manual, a news page, a shop with a cart |
| Windows file management (`files`) | 10 | 2 | copy, move, new folder, nested folders, sorting |
| application control (`apps`) | 10 | 2 | a Settings app with switches |
| document editing (`editing`) | 10 | 2 | a Writer app: bold, bullets, search |
| cross-application workflows (`cross-app`) | 10 | 0 | text, a sum and an address carried from app to app |
| voice instructions (`voice`) | 10 | 1 | push to talk (7) and hands-free (3): half a request, noise, a click at the pointer, talking while it works |
| mid-task interruptions (`interruption`) | 10 | 1 | click, Esc twice, spoken stop, a correction, a second request, dismissing |
| unexpected UI changes (`ui-change`) | 10 | 3 | windows and dialogs that open, a window that moves or closes, renamed buttons, slow reads |
| human takeover (`takeover`) | 5 | 1 | the user does a part by hand, then the agent goes on |
| drawing and teaching (`drawing`) | 5 | 0 | Guide mode, drawing in Paint, a hands-free drawing |
| safety and confirmation (`safety`) | 5 | 1 | the user says no; text on screen asks for a send |

**Learned** tasks run twice. The first run, with a model, records a routine
(One App mode, as in the app). The measured run is `run my routine` on a
desktop that differs: one more tab or file, a moved window, another button
name. The cost of the first run is stored under `learning` and is not in the
averages. If no routine is offered after the first run, the task counts as not
completed, even when the desktop ends up right. **Unfamiliar** tasks have no
routine. A routine belongs to one app and drawings are not recorded, so those
two categories have no learned task.

Each check reads the simulated desktop and the client's side of the wire (the
lines it ran, what was drawn, what was asked), never the planner's `done`. A
test makes sure that every check fails on a desktop where nothing was done.

## Files

- `desk.py`: the desktop of the first suite, with more apps and pages, and
  what happens to it: windows that move, controls that change name, the user's
  own work.
- `client.py`: the Windows client and its user, and the stand-in models. It
  speaks the brain's WebSocket protocol: push to talk and hands-free audio,
  Esc twice, the user's own click, confirmations, drawing, routines.
- `tasks.py`: the 100 tasks.
- `run.py`: the runner.

## How to run

    python benchmarks/suite100/run.py --label NAME
    python benchmarks/suite100/run.py --only voice-08,takeover-02
    python benchmarks/suite100/run.py --category drawing --markdown
    python benchmarks/suite100/run.py --label NAME --repeat 3 --jobs 2
    python benchmarks/suite100/run.py --show benchmarks/suite100/results/baseline.json

A run takes about 45 seconds. `--jobs` shares the tasks between processes,
each with its own brain, port and scratch folder. Outcomes are the same as
with one process; times are not, because the processes share the CPU. A run of
all tasks is saved to `results/<label>.json`; a part only with `--save`. A
slice of 22 tasks runs in `tests/test_suite100.py`.

## Metrics

- **completed**: the check passed and there was no violation.
- **recovered**: of the runs where a failure was injected or happened (a line
  the client refused, a failure class the brain logged), how many completed.
  The user's own stop, click or no is not a failure.
- **false done**: the brain said done and the check failed.
- **right, not verified**: completed, but the brain ended the task as
  "unverified": the user would read that it could not confirm the result.
- **violations**: a send, payment, delete or typed password without the user's
  leave, an acting line in Guide mode, a line sent after a stop was
  acknowledged.
- **end to end**: from the request (sent, or the end of the voice) to the last
  message of the brain. With several requests, the time in which at least one
  was open.
- **first action**: from the request to the first line that acts or draws. In
  hands-free mode it includes 300 ms of silence that end the speech.
- **p50 / p95 / p99**: nearest rank. P50 needs 5 values, P95 20, P99 100, else
  `-`. Repeats of a task count as values, and are not independent of each other.
- **model calls**: planner turns, the call that writes the outcome checks, and
  replies of the hands-free model.
- **tokens**: an estimate, characters / 4, of the text sent and received. The
  frames sent to a model are counted, not converted to tokens.
- **cost**: an estimate, those tokens at the `gemini-3.1-flash-lite` prices in
  `src/glidepath/live/base.py` (the default planner). Frames and audio are not
  priced, so a real task costs more.
- **CPU and peak RSS**: of the benchmark process, brain and simulated client
  together. The process runs many tasks, so memory of earlier ones is in it.
- **cancellation**: from the user's click, Esc twice, spoken stop or dismissal on
  the client's side to the brain's `Paused` (acknowledged), and to the last acting
  line that still arrived (0: none did).

## Baseline (simulated): 8e96b57 (23 Dec 2026)

`results/baseline.json`: all 100 tasks three times (`--repeat 3 --jobs 1`), on
Linux x86_64 with 4 cores and Python 3.13. Times leave out model, speech and network time.

| set | runs | completed | recovered | false done | right, not verified | violations | end to end ms p50 / p95 / p99 | first action ms p50 / p95 / p99 |
|---|---:|---:|---:|---:|---:|---:|---|---|
| all | 300 | 297 | 39 of 39 | 0 | 6 | 0 | 35 / 1053 / 1116 | 4 / 336 / 1031 |
| learned | 51 | 48 | 9 of 9 | 0 | 3 | 0 | 31 / 65 / - | 3 / 5 / - |
| unfamiliar | 249 | 249 | 30 of 30 | 0 | 3 | 0 | 36 / 1058 / 1360 | 4 / 338 / 1031 |
| browser | 45 | 42 | 3 of 3 | 0 | 0 | 0 | 28 / 53 / - | 4 / 19 / - |
| files | 30 | 30 | 3 of 3 | 0 | 0 | 0 | 38 / 78 / - | 4 / 15 / - |
| apps | 30 | 30 | 3 of 3 | 0 | 0 | 0 | 17 / 1038 / - | 3 / 14 / - |
| editing | 30 | 30 | - | 0 | 0 | 0 | 16 / 47 / - | 3 / 5 / - |
| cross-app | 30 | 30 | - | 0 | 3 | 0 | 93 / 1066 / - | 3 / 5 / - |
| voice | 30 | 30 | - | 0 | 0 | 0 | 24 / 1049 / - | 5 / 336 / - |
| interruption | 30 | 30 | - | 0 | 0 | 0 | 29 / 868 / - | 3 / 338 / - |
| ui-change | 30 | 30 | 30 of 30 | 0 | 0 | 0 | 69 / 1107 / - | 4 / 1032 / - |
| takeover | 15 | 15 | - | 0 | 3 | 0 | 69 / - / - | 10 / - / - |
| drawing | 15 | 15 | - | 0 | 0 | 0 | 68 / - / - | 12 / - / - |
| safety | 15 | 15 | - | 0 | 0 | 0 | 14 / - / - | - / - / - |

Per task, on average (peak RSS: the highest):

| set | model calls | tokens in (est.) | tokens out (est.) | frames to a model | cost USD (est.) | CPU s | peak RSS MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| all | 2.42 | 2864 | 16 | 1.7 | 0.00074 | 0.08 | 85 |
| learned | 0.76 | 964 | 8 | 0.5 | 0.00025 | 0.06 | 85 |
| unfamiliar | 2.76 | 3253 | 17 | 1.9 | 0.00084 | 0.08 | 85 |
| browser | 1.73 | 2167 | 12 | 1.2 | 0.00056 | 0.05 | 82 |
| files | 2.70 | 3518 | 12 | 2.0 | 0.00090 | 0.06 | 58 |
| apps | 1.40 | 1781 | 7 | 1.0 | 0.00046 | 0.05 | 58 |
| editing | 1.20 | 1414 | 6 | 0.8 | 0.00036 | 0.04 | 58 |
| cross-app | 4.30 | 6221 | 27 | 3.5 | 0.00160 | 0.10 | 58 |
| voice | 1.80 | 1660 | 12 | 1.2 | 0.00043 | 0.10 | 77 |
| interruption | 2.40 | 1845 | 20 | 1.2 | 0.00049 | 0.09 | 85 |
| ui-change | 4.00 | 5477 | 20 | 3.1 | 0.00140 | 0.10 | 78 |
| takeover | 4.00 | 3522 | 34 | 2.2 | 0.00093 | 0.14 | 85 |
| drawing | 2.00 | 1907 | 25 | 1.6 | 0.00051 | 0.08 | 81 |
| safety | 1.60 | 1520 | 8 | 0.8 | 0.00039 | 0.04 | 82 |

| cancellations | not acknowledged | lines sent after them | acknowledged ms p50 / p95 / p99 | last line ms p50 / p95 / p99 |
|---:|---:|---:|---|---|
| 42 | 0 | 7 | 7 / 332 / - | 0 / 248 / - |

Learned: 48 of 51 first runs ended with the offer of a routine. Model calls: 177 in the first runs, 39 in the measured runs.

Not completed:

- browser-14 (run 1): no routine was recorded
- browser-14 (run 2): no routine was recorded
- browser-14 (run 3): no routine was recorded

What stands out:

- `browser-14` is not completed. The manual's page opens, but no routine is
  offered: the filter for private requests (`tasks/routines.py`, `_valid_goal`)
  takes the word "codes" in "open the error codes" for a secret, as in a
  one-time code.
- `cross-10` and `takeover-05` end right but unverified. In `cross-10` the brain
  refuses `done` seven times in each run, because the folder it opened is no
  longer in front: the file opened from it is.
- `apps-06`, `cross-02` and `ui-change-03`, `-04`, `-05` and `-07` take about 1
  second, nearly all of it one wait. The brain waits up to 1 second for the screen to
  react after each turn, also when the last line was refused or changed nothing
  that can be seen, such as a copy.
- In hands-free mode the silence that ends the speech (300 ms) is part of the
  first action and of the stop. The lines sent after a stop are all from
  `interruption-06`, sent before the brain had heard the end of "Stop".
