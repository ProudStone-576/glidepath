# Security

Glidepath can see your screen and, in Background and Drive modes, click and type for you. Treat it like any tool with those powers.

## Reporting a vulnerability

Report privately through a [GitHub security advisory](https://github.com/ProudStone-576/glidepath/security/advisories/new). Do not open a public issue for a vulnerability. Expect a reply within 7 days.

## What Glidepath guarantees

- **Nothing leaves before you run a request.** Choosing a model starts the local planner, which sends nothing to any provider until a request opens a session. Each real request names the model and the capture scope (the primary screen or one app) and asks before it starts.
- **Kill switch.** Esc twice within 1 s stops the run and releases held keys. Stop in the panel or the tray menu ends the request. Real mouse or keyboard input pauses the agent in Drive.
- **Confirmation for irreversible actions.** Sending a message or email, deleting, purchases and payments, and entering credentials ask first, in a separate dialog.
- **Passwords stay out.** Password and secure text field values are never read or sent.
- **No telemetry.** Nothing is sent anywhere except to the model and decision providers you configure. Timing logs are local JSONL files.
- **API keys are encrypted at rest.** The desktop app saves keys in `%APPDATA%\Glidepath\settings.json` encrypted with Windows DPAPI for your account: the file alone does not reveal them, and another Windows account cannot decrypt them. Forget deletes a key. The command line reads keys from environment variables only and never writes them.
- **Pinned dependencies.** Exact versions in `pyproject.toml`; the Windows brain installs from a SHA-256 hash lock, and every Rust crate is fixed with its checksum in `Cargo.lock`.
- **Signed updates.** `glidepath update` accepts a release only if its manifest is signed with Glidepath's Ed25519 update key, which is kept offline and never stored on GitHub, and the installer's SHA-256 matches the manifest.

## What you should know

- Screenshots of the chosen scope go to the model provider you pick. Use a local server (`ollama:`, `lmstudio:`, `vllm:`) if that is not acceptable.
- Live voice with OpenAI transcription sends your audio to OpenAI. Windows Speech and local Whisper stay on your PC.
- Run logs contain prompts, typed text and model output. Keep them private.
- Windows releases are not code-signed yet, so SmartScreen warns on first launch. Check the download against the release's `SHA256SUMS`.
