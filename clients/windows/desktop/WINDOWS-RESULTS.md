# Glidepath on Windows x64

Local measurements on 16 December 2026. Each row names the timed interval. These are individual observations on a shared desktop. The results do not establish a general 100× model speedup.

| Request or check | Observed result | What was timed |
|---|---|---|
| Turn on dark mode in Windows | 10 ms | Selected the built-in example and submitted it in the running panel with Take over and Whole screen. Both Windows and app preferences were already dark. The time covers the local check. No switch to light mode was made. |
| Earlier dark mode attempt | Stopped at 25.1 s | The visible log showed a planner navigating through repeated presses, typing and a wait before a user interrupt stopped it. This was an unsuccessful attempt. |
| Open Chrome | 23 ms dispatch, Chrome window detected at 1.542 s | Desktop Run function using a fixed application path. A visible Chrome process may have existed beforehand. Four compound or unsupported strings were rejected. |
| One app | 224 ms | Text submission to matching host press and accessibility event in the button window. Connection took another 2.878 s. The pointer stays with the user. |
| Take over | 132 ms | Text submission to host click and matching mouse event in the button window. Connection including human approval took 10.731 s. The test also pauses 0.9 s before submission. |
| Initial real speech and model test | 54.711 s after transcript submission | Physical microphone, peak 85/100, offline English Whisper recognized “Press the button”, local Qwen3 VL 2B issued press and the original target received it. The target gave no lasting visual feedback. |
| Earlier free-form Take over test | Timed out | A longer mouse instruction to Qwen reached Thinking but no click was verified within the test deadline. |
| Preview with simulated devices | 2.995–13.179 s first run, 0.858–2.302 s second run | Two builds with different system load. The final build recorded 24 moving companion frames and two targets per run. |

The two fast button measurements use a unique accessible control in a selected app. The normal command parser and safety checks still run. These tests used text after session setup. The live microphone test was separate. Complex tasks can still require multiple model calls. The visible ChatGPT selection was preserved. The packaged provider found its CLI, but a complete live ChatGPT task was not verified.

## Regression checks

- Rust unit tests passed 106 cases. The app was compiled for x64 with compiler warnings treated as errors.
- Python ran 106 passing tests and skipped 31 across the selected planner, element, ownership, ChatGPT, release and voice cancellation suites. Skips covered platform-specific paths, Unix sockets and provider stubs.
- Windows Preview, settings, speech recognition, two simulated spoken turns and Stop passed. The offline recognition test transcribed “Search the document”.
- Aislop reported zero errors or fixable warnings. The desktop scan scored 78/100 with eight warnings about speech event Result properties. Those properties return recognition data, not asynchronous tasks. The six-file core scan scored 88/100 with four size warnings for the planner loop and its dispatch, turn and run methods. Rust lint and format tools were unavailable to that scan. Ruff checks passed.
- See [the Windows instructions](README.md) for reproduction and the optional interactive tests. The portable build includes offline speech. Older MSI files were not refreshed.
