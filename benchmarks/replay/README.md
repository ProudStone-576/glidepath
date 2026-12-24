# Recorded failures, replayed without a model

A task that went wrong with a real model took minutes, on a real Windows desktop. Its
log holds what the model saw and what it answered. This runs those answers through
the brain as it is now, and says where it ends differently. Seconds, no model, no
Windows.

```
python benchmarks/replay/replay.py                       # the cases in traces/, checked against expect.json
python benchmarks/replay/replay.py x-turns.jsonl.log     # every task of a run log of benchmarks/eval
python benchmarks/replay/replay.py --ask yes             # say yes to questions the recording did not have (default: no)
python benchmarks/replay/replay.py --update              # a change was meant: write expect.json anew
python benchmarks/replay/replay.py --import x-turns.jsonl.log --task 3 --name guest-book --why "..."
```

**These are not model results.** No model answers here. A case that ends well says that
the brain now deals with decisions made back then; it says nothing of what a model
would decide today. Every file and every output carries `"kind": "replay of recorded
decisions, no model"`. Model results come from `benchmarks/eval` only.

## What is real and what is read from the log

Real: the hub, the session and its WebSocket protocol, reading the reply, the safety
gate and its questions, the refusals, the outcome checks, the end state, the receipt.
The brain reads key names as on Windows, where the recordings were made. Nothing is
pressed or typed anywhere.

From the recording: each reply, the plan of what to check, the elements, the window
and the client's state per turn, and how each line ended at the client. The next
screen is served once the last acting line of a turn was answered. The element
numbers the brain lists must be the ones the model saw, or the case counts as "cannot
be replayed".

**A replay stops at the first difference**: a line is refused, asked about and turned
down, read differently, or the task ends or goes on where it did not. No later screen
in the recording is what would have followed, so nothing after that is reported.

A question the recording had is answered as it was then. One it did not have gets
`--ask`. With `yes` the case goes on, and the line is listed as "newly asked".

## What the log does not hold

These are filled in, and a case that hangs on one of them proves little:

- **Size of a control.** Only its centre is logged. Boxes are small; a click by
  coordinates widens the control its question named, else the nearest one.
- **What had the keyboard.** Taken from the question, else the last field written to
  or pressed, else the window.
- **Whether a line was asked about, and why it was refused.** Not in the run log. The
  questions come from the eval's result file and are matched to lines in order.
- **The screen after the last turn.** Mostly unknown. It counts as changed, with the
  elements of the last turn, so the last verdict is weaker evidence than the lines.
- **Runs that were cut off** have no results per line. They are read back from the
  next turn's "Confirmed commands", and the replay ends where those do.
- What tasks before this one left typed: one text and a number, from the question.
- What a page says of itself (browser checks) is off.
- **Logs of the step planner** hold the page as the model read it, without places and
  sizes, and without the controls that were not offered. Places are made up, one below
  the other; the app is taken from the window's title. Runs that were cut off, and
  answers of more than 2,000 characters, cannot be rebuilt. A case also stops where
  another model than the recorded one would now be asked.

`replay.py LOG` lists the tasks it could not rebuild, each with the reason.

## Is a case faithful?

Each case must replay without any difference on the code that recorded it
(`recorded_at`). Check that before adding one:

```
git worktree add --detach /tmp/then <recorded_at>
PYTHONPATH=/tmp/then/src python benchmarks/replay/replay.py benchmarks/replay/traces/<name>.json
```

All 19 did when they were added. Of the 50 tasks in four whole run logs, 49 did; in the
other a click beside a small "Close tab" button was taken for that button.

## What a line does

The kind of effect of each line in the output is the one authorization goes by
(`effect_of` in `src/glidepath/safety/scope.py`).

## Time

The first 17 cases took 4347 s when they were recorded and replay in 4 to 19 s with two
workers (Linux, 4 cores, 24 December 2026; the longer times with a loaded machine). A whole
log of 17 tasks with the step planner took 851 s to record and 35 s to replay. That is the time to test a change to the brain. It
is not the speed of the product.
