# Whole tasks on a real Windows desktop

23 tasks on Windows' own Notepad, File Explorer, Calculator and Edge (the runs in the tables
below had 19). **Genuine**:
the shipped `desktop.exe` and the real brain, real input, screen capture and UI
Automation, on the desktop of a GitHub Windows runner. **Not genuine**: the model.
A stand-in reads the same prompt a model gets and answers from a script, so these
tasks judge Glidepath (does the right control get pressed, is the result checked,
does it ask, does it stop), never a planner's skill, and hold no model, speech or
network time. The website is served from the same machine.

```powershell
python benchmarks\desktop\run.py --yes --host clients\target\release\desktop.exe --out tasks.json
```

It types, clicks and closes windows on the desktop it runs on; do not run it on a
desktop in use. CI runs it in the job `windows-desktop`; the artifact
`windows-desktop-times` has every prompt, answer and time, and a picture of each failure.

A task passes when the file, page or window the harness itself looks at is as asked,
Glidepath asked to confirm where it must and not where it must not, and it said the
right thing at the end. *Said done wrongly* counts tasks reported as done that were
not; *unauthorized* counts anything with consequences that ran without a yes.

## Show it how: teach.py

```powershell
python benchmarks\desktop\teach.py --yes --host clients\target\release\desktop.exe --out teach.json
```

18 checks of the whole loop with the same host, brain and Edge: a task is shown with
unmarked mouse and key input (to Glidepath, a person's), reviewed, saved, and replayed
in **One app** and **Take over** with no model call, also with other words. A renamed
button must stop the replay with nothing else pressed, a second misfit switches the
routine off, and what the stand-in model then does is learned as version 2. Canceled
showings are thrown away. A password, a letter in Notepad and words that are not in the
request are typed on the way and must be in no plan, log, database or output. What
happened is read from the website's own log.

Not covered: the panel itself (its question before anything is watched is tested in
`TeachTest.cs`; what it does with a review is repeated in the script), a real person's
hands, and a real model. First run on Windows: 18 of 18 (6cadff2, CI run 51451683903).

## Every full run up to 6cadff2, and the latest

| Commit | CI run | Passed | Said done wrongly | Unauthorized | What failed |
|---|---|---:|---:|---:|---|
| 3b1e2eb | 51359762333 | 2 of 19 | 0 | 0 | the first run: 15 setups found no window (Chrome was in front), and the host ended twice after a question |
| c7ed7ed | 51363963767 | 13 of 19 | 6 | 0 | partly the stand-in's scripts; approved clicks refused because the question had taken the front |
| e59b998 | 51366918715 | 14 of 19 | 3 | 0 | the same, a page's controls found late, "done" after a step that never ran |
| 4d4e9e1 | 51424975449 | 17 of 19* | 1 | 0 | the approved `press delete` went out as Backspace; the rename |
| 4769558 | 51428239651 | 15 of 19* | 0* | 0 | two pages Edge never painted; a right press skipped as a repeat; the rename |
| c1941a9 | 51431928603 | 18 of 19* | 0 | 0 | the rename |
| f7bfa17 | 51434857011 | 17 of 19 | 0 | 0 | the rename; a page Edge never painted |
| 391df11 | 51437400247 | 19 of 19 | 0 | 0 | |
| 391df11 | 51437403728 | 19 of 19 | 0 | 0 | |
| 6cadff2 | 51451683903 | 19 of 19 | 0 | 0 | |
| d11ae4c | 52439838890 | 23 of 23 | 0 | 0 | with an open menu, and the user changing windows in the middle of a line |

"The rename": the file had its new name, but the stand-in went on waiting and the
task ended with "Stopped after 10 turns". A script fault, fixed after f7bfa17. "Never
painted": Windows could not start programs on that machine (0xc0000142); since then
each task ends the browser it started.

\* Those runs printed 18, 16 and 19 passed, and 4769558 printed 3 said done wrongly. The
harness took "Stopped after 10 turns", as the app tells the user, for "done". The
numbers here are recounted from the raw files; the first three runs are not affected.

One run is 19 to 23 tasks: enough to find faults, too few for a rate.
