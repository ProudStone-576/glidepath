<p align="center"><img src="clients/windows/desktop/glidepath.ico" width="88" alt="Glidepath"></p>

<h1 align="center">Glidepath</h1>

<p align="center"><b>Talk to your Windows PC. It clicks.</b></p>

<p align="center">
  <a href="https://github.com/ProudStone-576/glidepath/actions/workflows/ci.yml"><img src="https://github.com/ProudStone-576/glidepath/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011%20x64-0078D4?logo=windows" alt="Windows 10 or 11 x64">
  <img src="https://img.shields.io/badge/status-preview-orange" alt="Preview">
</p>

Glidepath is an open-source voice and screen agent for Windows. Say or type what you want: it sees your screen, plans the steps and does them, inside one app or across the desktop. It works with any model: Anthropic, OpenAI, Google Gemini, OpenRouter, or a model running on your own PC through Ollama, LM Studio or vLLM.

> **Early release.** The installer is not code-signed yet, so Windows SmartScreen warns once: click **More info → Run anyway**. Start in Preview mode.

## Install

Download `Glidepath-windows-x64.msi` from the [latest release](https://github.com/ProudStone-576/glidepath/releases/latest), check it against the release's `SHA256SUMS`, and run it. Open **Glidepath** from the Start menu, or press `Ctrl + Space` anywhere.

The installer puts in the app, the Windows clients and a private Python runtime for the planner. Nothing else is installed or downloaded later.

## What it does

| | |
|---|---|
| **Four modes** | **Preview** shows the plan on your real screen and clicks nothing. **One app** works inside an app you pick while your mouse stays yours. **Take over** moves your mouse and types. **Teach me** points at each step while you click. |
| **Any model** | One `vendor:model` string. Keys are saved encrypted with Windows DPAPI for your account. Local models need no key and send nothing off your PC. |
| **Warm planner** | The planner starts as soon as you pick a model and stays warm, so a request on a warm planner runs in about 0.4 s from Run to the last step of the offline demo. |
| **Live voice** | Keeps listening and starts a task for each phrase. Windows Speech or local Whisper keep audio on your PC. OpenAI transcription is optional. |
| **On-screen companion** | A click-through marker flies to where Glidepath is about to act and shows its replies. |
| **Safety** | Asks before sending, deleting, paying or entering credentials. Esc twice stops everything. Touching the mouse or keyboard pauses Drive. |
| **History** | The last 50 requests with result and duration. Turn it off and it is cleared. |
| **Easy for everyone** | A welcome guide on first launch, one-click example requests, plain-language settings with a "Where do I get a key?" link, and a microphone test that tells you exactly what is wrong (muted, too quiet, or not understood). |
| **Fits Windows** | Light and dark theme that follows Windows, a tray menu with Stop, a notification when a hidden request finishes, one instance. |

## Keyboard

| Keys | Action |
|---|---|
| `Ctrl + Space` | Show or hide Glidepath from anywhere |
| `Enter` | Run the request |
| `Up` (empty box) | Recall the last request |
| `Ctrl + 1` … `Ctrl + 4` | Preview, One app, Take over, Teach me |
| `Ctrl + L` | Start live voice |
| `Ctrl + ,` | Settings |
| `Esc` | Hide to the tray (when idle) |
| `Esc` twice | Stop everything while Glidepath is acting |

## What leaves your PC

Nothing until you run a request. Then your request text and screenshots of the scope you chose (the primary screen or one app's windows) go to the model you picked. Glidepath asks first and names both. The offline **Demo** sends nothing anywhere, and neither does a local model. See [SECURITY.md](SECURITY.md).

## Build from source

Needs Windows 10 or 11 x64, Python 3.13, a Rust toolchain (edition 2024) and the .NET SDK (for WiX). .NET Framework 4.8 is built into Windows.

```powershell
git clone https://github.com/ProudStone-576/glidepath; cd glidepath
powershell -ExecutionPolicy Bypass -File build.ps1
```

`build.ps1` builds the Rust clients, a hash-locked private Python with the planner, and `Glidepath.exe`; runs the app's self-tests; and packages `clients\windows\packaging\out\Glidepath-<version>-x64.msi`. The ready-to-run folder is `clients\windows\packaging\out\stage`.

## Tests

```powershell
python -m pytest                                                        # planner, gate, providers, protocol
cargo test --manifest-path clients/Cargo.toml --workspace --exclude glidepath-linux
cd clients\windows\packaging\out\stage
.\Glidepath.exe --smoke             # two demo requests on one warm planner -> smoke.txt, preview.png
.\Glidepath.exe --settings-test     # settings, DPAPI keys, history -> settings-test.txt
.\Glidepath.exe --voice-test        # two spoken turns through the voice pipeline -> voice-test.txt
.\Glidepath.exe --recognition-test  # Windows dictation on synthesized speech -> recognition.txt
```

## Use it from Claude Code, Codex, Cursor and other agents

Glidepath is an MCP server, so any agent that speaks MCP can see your Windows screen and act through Glidepath's safety gate (`glidepath_observe`, `glidepath_run_task`, `glidepath_act`, `glidepath_point`, `glidepath_stop` and more). After installing the MSI:

```powershell
# Claude Code
claude mcp add glidepath -- "C:\Program Files\Glidepath\brain\python\python.exe" -I -B -m glidepath.cli mcp
```

```toml
# Codex (~/.codex/config.toml)
[mcp_servers.glidepath]
command = 'C:\Program Files\Glidepath\brain\python\python.exe'
args = ["-I", "-B", "-m", "glidepath.cli", "mcp"]
```

Cursor and other MCP clients take the same command and arguments.

**Use your ChatGPT plan as the planner:** pick `chatgpt:` in Settings. Glidepath runs the Codex CLI you already signed in with, so no API key is needed.

## Command line and MCP

The planner also runs from a terminal, on Windows, Linux and macOS:

```bash
pip install -e ".[dev]"
glidepath doctor                                       # keys, permissions and models, in plain words
glidepath run --provider fake:demo --decider local --text hi
glidepath mcp                                          # let other agents use Glidepath through MCP
glidepath update check                                 # signed updates only
```

## Repository layout

| Path | What |
|---|---|
| `clients/windows/desktop/` | `Glidepath.exe`, the Windows desktop app (C# WPF) |
| `clients/windows/` | Windows capture, input, UI Automation and the desktop host (Rust) |
| `clients/linux/` | Linux client (Rust) |
| `clients/core/`, `clients/protocol/` | Shared client logic and the wire protocol (Rust) |
| `clients/brain/` | Parts of the planner ported to Rust, checked against Python for parity |
| `src/glidepath/` | The planner: model adapters, decision model, safety gate, voice (Python) |
| `protocol/` | The protocol as JSON Schema, checked against every implementation |
| `scripts/` | Benchmarks, the hash lock, release signing |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: [SECURITY.md](SECURITY.md).

## License

MIT. See [LICENSE](LICENSE), which keeps the copyright notices of the code Glidepath is built from.
