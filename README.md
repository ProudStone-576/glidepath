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
| **Any model** | One `vendor:model` string. Keys are saved encrypted with Windows DPAPI for your account. Local models need no key and send nothing off your PC. They are asked small questions, a few steps at a time among the controls on the screen, because they cannot carry a whole task. |
| **Warm planner** | The planner starts as soon as you pick a model and stays warm, so a request on a warm planner runs in about 0.4 s from Run to the last step of the offline demo. |
| **Live voice** | Two ways, chosen in Settings. **Phrase by phrase** starts a task for each sentence; Windows Speech or local Whisper keep audio on your PC. **A real conversation** with Gemini Live or OpenAI Realtime (your own key) hears you while you speak, watches the screen, can start on a step before you finish, and answers aloud. |
| **Type or talk** | While Glidepath listens you can also type: it is the same conversation. |
| **Draws on your screen** | Circles, arrows, numbered steps, ink, labels and written answer cards appear on a click-through layer over your apps, on the thing they are about. They fade by themselves; `Esc` clears them. |
| **Looks how you like** | Say or type “make your text yellow”, “bigger text for your answers” or “slow down your cursor”. It changes at once, without the AI. Also in Settings. |
| **On-screen companion** | A click-through marker flies to where Glidepath is about to act and shows its replies. |
| **Safety** | What you asked for sets the limits, not what the model or a page says: a step you did not ask for, such as closing an account because a page says so, is refused. Asks before sending, deleting, paying or entering credentials. Esc twice stops everything. A key, click or scroll of yours while it acts, or up to 1.5 seconds after, stops it; hands-free it goes on listening. |
| **History** | The last 50 requests with result and duration. Turn it off and it is cleared. |
| **Easy for everyone** | A welcome guide on first launch, one-click example requests, plain-language settings with a "Where do I get a key?" link, and a microphone test that tells you exactly what is wrong (muted, too quiet, or not understood). |
| **Fits Windows** | Light and dark theme that follows Windows, a tray menu with Stop, a notification when a hidden request finishes, one instance. |

## What's different

Three things most screen agents don't do:

**Proof of done.** Agents say "done" when the model thinks it's done. Glidepath plans what the screen should show when each step is finished (a page address, a dialog title, a word in a field), reads the screen to check, and ends every task with a receipt:

```
✓  Confirmed on screen
    ✓ open YouTube search  (“search_query” seen)
    ✓ play the first video  (“youtube.com/watch” seen)
    all checks hold
    3 steps, 2 model turns
```

If the model says done and the screen doesn't show it, the status is **Not confirmed** (amber) with the check that failed, not a green tick. A done sent before any screen read could show the result is sent back to the model once. The receipt holds only the planned check texts, never what you typed or what the screen showed, and stays on your PC.

**Teach once, replay free.** In **One app** mode, a task confirmed on screen can be saved with **Save as routine**. Type or say `run <its name>` later and Glidepath replays the steps from the app's controls with no model call: no AI cost, and no waiting for a model. `run <its name> with red lamps` types red lamps where the request had other search words. A routine stores named buttons and the search words from your request, never typed text, passwords or message contents. Every replayed step still goes through the safety gate and still asks before anything consequential, so a routine is never standing permission. If the app has changed, the replay hands off to the model to finish the request.

You can also do it once yourself. With an app picked, type the request and press **Show it how**: Glidepath asks first, every time, then notes the names of the controls you click in that app and which words of your request you type in a search field. It never records other typing, what fields contain, passwords, dialogs, other apps or pictures of the screen. You see every step before you save it. A saved routine keeps its previous version, checks that its start and end look as they did, and switches itself off after two misfits in a row. Showing a task needs the Windows app. It is tested with simulated windows, not yet on a real desktop.

**Instant local commands.** Simple requests run right away with no model: `open notepad`, `open chrome`, `dark mode on` (in Take over mode), and `scroll down 2 pages`, `next tab`, `go back`, `zoom in`, `press ctrl+s`, `type hello` in any acting mode. The log says **⚡ Ran locally: no AI call**. They go through the same safety gate as the model's steps. Anything more complex goes to the model as usual.

Status: all three are implemented and covered by unit, protocol and app self-tests. They have not yet been benchmarked against other agents on a real desktop, so no comparison is claimed. The same goes for drawing, typing while talking and look changes. Conversations with Gemini Live and OpenAI Realtime are tested with a simulated provider; they have not yet been measured on Windows with the real services.

## Keyboard

| Keys | Action |
|---|---|
| `Ctrl + Space` | Show or hide Glidepath from anywhere; while it is acting, stop it |
| `Enter` | Run the request |
| `Up` (empty box) | Recall the last request |
| `Ctrl + 1` … `Ctrl + 4` | Preview, One app, Take over, Teach me |
| `Ctrl + L` | Start live voice |
| `Ctrl + ,` | Settings |
| `Esc` | Hide to the tray (when idle) |
| `Esc` | Clear Glidepath's drawings |
| `Esc` twice | Stop everything while Glidepath is acting |

## What leaves your PC

Nothing until you run a request. Then your request text and screenshots of the scope you chose (the primary screen or one app's windows) go to the model you picked. Glidepath asks first and names both. In a real conversation (Gemini Live or OpenAI Realtime) your voice and pictures of that scope also go to Google or OpenAI until you stop; it is off until you choose it. The offline **Demo** sends nothing anywhere, and neither does a local model. See [SECURITY.md](SECURITY.md).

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

How fast it reacts on a real Windows desktop, before and after: [docs/SPEED.md](docs/SPEED.md).
Whole tasks on a real desktop, with a stand-in model: [benchmarks/desktop](benchmarks/desktop/README.md).
100 simulated tasks: [benchmarks/suite100](benchmarks/suite100/README.md).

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

A small local model can hand over to a stronger one when it gets nowhere:
`GLIDEPATH_STRONGER_PROVIDER=anthropic:...` (or `stronger_provider` in
`~/.config/glidepath/config.toml`). It is off until you name one, because it sends your
screen to that provider and uses your key. `planner` chooses how a model is asked
(`auto`, `lines`, `step`, `steps`); [benchmarks/eval](benchmarks/eval/README.md) has the
measurements.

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
