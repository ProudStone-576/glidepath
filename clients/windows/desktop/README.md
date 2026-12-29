# Glidepath for Windows x64

Extract the full portable ZIP and start `Glidepath.exe` on Windows 10 or 11 x64 with .NET Framework 4.8. Keep `bin`, `brain` and `speech` beside the executable. These hold the desktop host, private Python planner and offline English recognizer.

## Files

| File | Role |
|---|---|
| `Desktop.cs`, `DesktopRun.cs`, `DesktopMicrophone.cs`, `DesktopTests.cs` | Panel, tray, shortcuts, history, input and self-tests |
| `AppLaunch.cs`, `LocalVoice.cs` | Fixed app launch list and offline Whisper |
| `Brain.cs` | The planner process, kept warm between requests |
| `Session.cs` | One request: a desktop host connected to the brain |
| `Settings.cs` | `%APPDATA%\Glidepath\settings.json`, DPAPI-encrypted keys, history, saved routines with their versions and counts |
| `Teach.cs` | “Show it how”: the question, the visible state, the review, and the list of routines |
| `Theme.cs` | Light and dark palettes that follow the Windows app theme |
| `Companion.cs` | The click-through layer over the screen: cursor, messages, drawings |
| `Drawings.cs` | Draws the shapes, ink, labels and answer cards the host sends |
| `Look.cs` | Glidepath's own colours, text size and cursor speed, and the words that change them |
| `DesktopLive.cs` | Conversations with a realtime model, typing while it listens |
| `LookTest.cs`, `DrawingTest.cs`, `TeachTest.cs` | Self-tests of the look, the drawings, and routines |
| `Voice.cs`, `SpeechInput.cs` | Microphone capture, speech gate, Windows dictation grammar |
| `Panel.xaml` | Panel layout |
| `make-icon.ps1` | Draws `glidepath.ico` |

## First run

Type a request and press Enter. Demo runs a fixed offline script with simulated devices. Ctrl + Space shows or hides the panel from anywhere, and stops a running request. Esc hides it to the tray. Closing exits.

Open Settings with the gear or Ctrl + comma. Pick a preset or type any vendor:model the engine supports, then paste a key. The key is saved encrypted with Windows DPAPI for your account and is restored when you pick the same vendor again. Forget deletes it. Model, mode, voice source and history are saved in `%APPDATA%\Glidepath\settings.json`. Turning off history clears it.

The planner starts in the background when you pick a model and stays running while the model, key and voice source stay the same, so later requests skip Python start-up. It sends nothing to any provider until you run a request. It exits with Glidepath.

Preview and Teach me never click or type. One app requires an open target and can change its contents without moving the pointer. Take over can move the pointer and type. Model requests can share your text and screen content with the selected provider, even in Preview. Choose a single app to limit capture. Use Stop in the panel or tray, or Esc twice during an active session. Elevated windows can intercept input.

## Drive and voice

Select a real provider. For local planning, press “Use local Qwen3 VL 4B” (2B on a PC with less than 10 GB of memory). When Ollama is not running or does not have the model, the same button opens Ollama's download page or downloads the model, 3.3 GB. The model is separate from the ZIP. In Take over with Whole screen, try `open chrome`. Simple launches of Chrome, Edge, Firefox, Calculator, Notepad, Paint and Explorer go straight to Windows without asking the planner. This path accepts no arguments.

In Take over with Whole screen, “Turn on dark mode in Windows” and “Switch Windows to light mode” check both Windows and app preferences locally. If needed Glidepath updates both preferences for the current Windows user and reads them back. Applications with their own theme settings may look different.

For a private task, pick a visible app and leave its window unobstructed. Take over asks permission before a desktop control session. A compact panel keeps Stop visible. A request that says word for word what the controls are called, such as “archive report 48” or “turn on dark mode and save”, is done directly, without a model, through the regular safety checks. When a part of it matches no control, or more than one, the model decides. One app uses accessibility. Take over clicks its center. Check the action log and green ring for feedback.

The companion follows target coordinates, changes state, reacts to the microphone and shows replies. The overlay is click-through and excluded from capture on supported systems.

**A real conversation.** Under Settings › Hands-free voice choose Gemini Live or OpenAI Realtime and add that provider's key. Ctrl + L then opens one conversation: the model hears you while you speak, gets pictures of the screen, can act before you finish, and answers aloud. The AI chosen above still plans the long jobs it hands over. Voice and pictures go to that provider until you stop. Phrase by phrase stays the default. With a saved Gemini or OpenAI key, the first Ctrl + L asks once which way you want.

**Typing while it listens.** The prompt stays usable during hands-free voice, also in the small Take over panel. Enter adds what you typed to the same conversation. “stop” stops.

**Drawings.** Glidepath can draw on the screen in every mode, Preview and Teach me included. A drawing sits on its control or window and moves with it, never covers a password field, and fades by itself. Esc clears all of them. After a request they stay at most 90 seconds. Clicks go through the layer, so a drawing cannot be closed with the mouse. Settings › On your screen turns drawing off.

**Its look.** “Make your text yellow”, “make your background black”, “bigger text for your answers”, “slow down your cursor”, “stop drawing on my screen”, “reset your colors”. These run in the app, without the AI, and are also in Settings. The sentence has to be about Glidepath (“your”, “Glidepath's”): “make the text bigger” is about your document and goes to the AI. If two colours would be hard to read together, the other one changes too, and Glidepath says so.

**Routines.** After a task in one picked app is confirmed on screen, Save as routine keeps its steps. `run <its name>` replays them without the AI. Saving under the same name makes the next version and keeps the one before. The Routines button at the bottom lists each routine with its version and how its replays went. There you can go back to the version before, or switch a routine off or on. Two replays in a row that do not fit the app any more switch it off by themselves. Then `run <its name>` uses the AI, and a confirmed run offers a new version. Stopping a replay is not a failure.

**Show it how.** Pick an app, type the request, press Show it how, read what is recorded, and press Start showing. Do the steps with single left clicks. In a search field, type words exactly as they are in your request, then press Enter. The status says “Watching you” and counts the steps. Done showing lists every step, and you choose whether to save them. Cancel, Esc twice or five minutes throw everything away. A password field, a dialog, a control without a name, a shortcut, a double click, a right click or other typing ends the recording at that point: the AI does the rest when you replay it, and Glidepath says which rule it was. After a task that failed or that you stopped, the same button is next to the log, for the same request.

The microphone button fills a draft. Review it and press Enter. Hands-free voice (Ctrl + L) submits each phrase after a pause until stopped. Speech in the room can trigger actions, so try Preview first. The portable build uses offline English Whisper by default. Windows Speech is the fallback without the speech folder. Optional server modes send 24 kHz audio in 50 ms packets to the planner for transcription through a separately configured Whisper server or OpenAI.

To reproduce the portable speech folder, use whisper.cpp b5907 from `https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip` (SHA-256 `ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b`). Copy whisper-cli.exe, whisper.dll and ggml*.dll into speech. Save `https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en-q5_1.bin` as speech/base.en.bin (SHA-256 `4baf70dd0d7c4247ba2b81fafd9c01005ac77c2f9ef064e00dcf195d0e2fdd2f`). Include the whisper.cpp and Whisper MIT licenses. The MSI build does not bundle these optional files.

## Build from the repository root

    powershell -ExecutionPolicy Bypass -File build.ps1

This runs `clients/windows/packaging/build-msi.ps1`: the Rust client and desktop host, the PSF-signed embeddable Python 3.13 with the planner and its hash-locked dependencies, `Glidepath.exe` (compiled by `build.ps1` in this folder with the .NET Framework compiler), the self-tests below, and the MSI. The runnable folder is `clients/windows/packaging/out/stage`. To rebuild only the app into that folder:

    powershell -ExecutionPolicy Bypass -File clients/windows/desktop/build.ps1 -Runtime clients/windows/packaging/out/stage

To run every self-test:

    Push-Location clients/windows/packaging/out/stage
    try {
        foreach ($test in '--smoke', '--settings-test', '--voice-test', '--recognition-test') {
            $run = Start-Process .\Glidepath.exe -ArgumentList $test -Wait -PassThru
            if ($run.ExitCode) { throw "$test failed" }
        }
        Get-Content smoke.txt
    } finally { Pop-Location }

Build with Python 3.13, a Windows Rust toolchain supporting edition 2024, the .NET SDK (for WiX) and .NET Framework 4.8. Tests run in a writable directory and use a throwaway settings file, never your own.

- `--smoke` renders preview.png, preview-settings.png and preview-teach.png and runs two demo requests on one warm planner. Then it plays a conversation and a “Show it how” with the lines a host would send, and lets a scripted planner draw on the screen (overlay.png). smoke.txt reports both timings, the steps, companion flights, that history was saved, and each check.
- `--settings-test` checks the DPAPI key round trip, that keys are never stored in plain text, the history limit and de-duplication, recovery from a damaged file, routines (files from before versions, counts, switching off, going back), which words change the look, which keys the planner gets, and the pixels of every kind of drawing (drawings.png, drawings-large.png). Report: settings-test.txt.
- `--voice-test` sends two synthesized spoken turns through the voice pipeline. Report: voice-test.txt.
- `--recognition-test` checks synthesized speech with the bundled recognizer or Windows dictation. Report in recognition.txt.

None of them open the microphone.

The separate hardware harness uses a temporary button window. From this source folder run `./build-hardware-test.ps1 -Runtime <runtime-folder>`, then from that runtime run `.\MicrophoneTest.exe .\GlidepathButton.exe text` for One app or replace `text` with `drive` for a real mouse click after native consent. Only `mic` opens the microphone and asks you to say “Press the button”. The harness verifies both the host command and the input event. A successful result stays visible for 20 seconds. The optional app test `Glidepath.exe --chrome-test` opens Chrome.

For the optional real-input tests, use a dedicated interactive desktop. Set GLIDEPATH_WINDOWS_E2E to 1 and GLIDEPATH_PYTHON to the absolute path of brain/python/python.exe. Run `cargo test --locked --manifest-path clients/Cargo.toml -p glidepath-windows --test e2e_windows -- --test-threads=1 --skip full_screen --skip the_hooks`. These tests move the pointer, type into a fixture, press and release Shift and capture the fixture window.
