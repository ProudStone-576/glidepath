# Glidepath for Windows x64

Glidepath.exe is the Windows desktop app. It runs on Windows 10 or 11 x64 with .NET Framework 4.8 (built into Windows). Keep `bin` and `brain` beside the executable: `bin\desktop.exe` hosts the Rust capture and input backends, and `brain` holds the private Python planner.

## Files

| File | Role |
|---|---|
| `Desktop.cs` | Panel, tray, shortcuts, history, self-tests |
| `Brain.cs` | The planner process, kept warm between requests |
| `Session.cs` | One request: a desktop host connected to the brain |
| `Settings.cs` | `%APPDATA%\Glidepath\settings.json`, DPAPI-encrypted keys, history |
| `Theme.cs` | Light and dark palettes that follow the Windows app theme |
| `Companion.cs` | The click-through on-screen companion |
| `Voice.cs`, `SpeechInput.cs` | Microphone capture, speech gate, Windows dictation grammar |
| `Panel.xaml` | Panel layout |
| `make-icon.ps1` | Draws `glidepath.ico` |

## First run

Type a request and press Enter. Demo runs a fixed offline script with simulated devices. Ctrl + Space shows or hides the panel from anywhere. Esc hides it to the tray. Closing exits.

Open Settings with the gear or Ctrl + comma. Pick a preset or type any vendor:model the engine supports, then paste a key. The key is saved encrypted with Windows DPAPI for your account and is restored when you pick the same vendor again. Forget deletes it. Model, mode, voice source and history are saved in `%APPDATA%\Glidepath\settings.json`. Turning off history clears it.

The planner starts in the background when you pick a model and stays running while the model, key and voice source stay the same, so later requests skip Python start-up. It sends nothing to any provider until you run a request. It exits with Glidepath.

Real requests share text and screen content with the chosen model, including in Dry-run. Choose an open app for private capture or use the primary screen. Background requires an app and may change its contents. Guide and Dry-run never click or type. Each real request asks for confirmation first. Stop (in the panel or the tray menu) ends the request and keeps the planner warm. Esc twice also stops while the real client is connected, unless an elevated window intercepts input. Requests time out after 180 seconds.

## Drive and voice

Choose a real provider and Drive. For a private task, select a visible app and leave its window unobstructed. Drive asks each session for permission to move the pointer and type. A separate native dialog asks before actions the planner flags as risky. Drive hides the panel. A notification appears when the request ends.

The companion follows target coordinates, changes state, reacts to the microphone and shows replies. The overlay is click-through and excluded from capture on supported systems.

The microphone button fills one draft. Live voice (Ctrl + L) keeps listening and submitting requests until stopped. Speech in the room can trigger actions, so start with Dry-run. Windows Speech recognizes locally. Whisper uses a configured local whisper.cpp server, and OpenAI sends utterances to OpenAI using OPENAI_API_KEY. Both stream 24 kHz audio in 50 ms packets to the local planner, which transcribes each utterance after a pause. Demo uses Windows Speech only.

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

- `--smoke` renders preview.png and runs two demo requests on one warm planner. smoke.txt reports both timings, the steps, companion flights and that history was saved.
- `--settings-test` checks the DPAPI key round trip, that keys are never stored in plain text, the history limit and de-duplication, and recovery from a damaged file. Report: settings-test.txt.
- `--voice-test` sends two synthesized spoken turns through the voice pipeline. Report: voice-test.txt.
- `--recognition-test` feeds synthesized speech to Windows dictation. Report: recognition.txt.

None of them open the microphone.

For the optional real-input tests, use a dedicated interactive desktop. Set GLIDEPATH_WINDOWS_E2E to 1 and GLIDEPATH_PYTHON to the absolute path of brain/python/python.exe. Run `cargo test --locked --manifest-path clients/Cargo.toml -p glidepath-windows --test e2e_windows -- --test-threads=1 --skip full_screen --skip the_hooks`. These tests move the pointer, type into a fixture, press and release Shift and capture the fixture window.
