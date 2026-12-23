# Security

Glidepath can see your screen and, in Background and Drive modes, click and type for you. Treat it like any tool with those powers.

## Reporting a vulnerability

Report privately through a [GitHub security advisory](https://github.com/ProudStone-576/glidepath/security/advisories/new). Do not open a public issue for a vulnerability. Expect a reply within 7 days.

## What Glidepath guarantees

- **Nothing leaves before you run a request.** Choosing a model starts the local planner, which sends nothing to any provider until a request opens a session. Each real request names the model and the capture scope (the primary screen or one app) and asks before it starts.
- **Kill switch.** Esc twice within 1 s stops the run and releases held keys. Stop in the panel or the tray menu ends the request. Real mouse or keyboard input pauses the agent in Drive.
- **Confirmation for irreversible actions.** Sending a message or email, deleting, purchases and payments, and entering credentials ask first, in a separate dialog.
- **Sending is judged by what an action does, not by words.** Once the agent has typed or pasted text in a task, any action that could submit it asks first, whatever the task or the app says: Return or Enter (also Ctrl+M and Ctrl+J), a line that ends in a newline, a click, a held-and-released mouse button, Space on a button, or an accessibility press on anything that is not a text field or a selection control (checkbox, tab, slider, list row). A search box that says it is one is the only exception. When the agent cannot tell, it asks.
- **A yes is bound to its context.** Approving a line covers that window only, and the approved line carries the window (and, for keys, the focused element) it was approved for. If another window comes to the front or focus moves before it runs, the client refuses it and the agent looks again. A send is never remembered: each one asks.
- **Half a spoken request starts nothing.** A transcript that ends mid-thought (on "and", "to", "the", a comma or an ellipsis: "send the report to") is not acted on, in push to talk or continuous listening; Glidepath asks you to say it again or type it. A request cut off after a complete-sounding word ("send the report") cannot be told apart from text alone, so consequential steps still ask first as above.
- **Passwords stay out.** Password and secure text field values are never read or sent.
- **"Done" is checked, not taken on trust.** A task ends with a receipt: confirmed on screen, not confirmed, or not finished. A done the screen did not show is reported as Not confirmed, never as Finished. The receipt holds only the planned check texts, never typed text or screen content, and goes only to the app on your PC.
- **A saved routine is not permission.** A routine (Save as routine) stores named controls and the search words from your request, never typed text, passwords, payment details or message contents, and only in your settings file. Replaying it with `run <name>` puts every step through the same safety gate and confirmations as a model's step, only in the app it was saved for. If the screen no longer matches, the replay stops or hands off to the model; it never clicks bare coordinates.
- **Showing a task is not recording your screen.** **Show it how** works only after you agree, in one app, for one task, for at most five minutes. The Windows client turns each click into the control's role and name on your PC. It learns that a key was pressed, not which one. It reads the text of the search field you clicked and typed in, compares it with the words of your request, and passes on only their positions. A password field, a control named like a sign-in or a payment, a dialog, or a control without a name ends the recording there. The list of the app's controls, where it looks up names, also holds the text of plain fields; that is dropped at once. Of other apps only the process id is read. Nothing you do goes to the planner on your PC before **Done showing**, and nothing goes to an AI provider while you show. Cancel or Esc twice discards it.
- **No telemetry.** Nothing is sent anywhere except to the model and decision providers you configure. Timing logs are local JSONL files.
- **API keys are encrypted at rest.** The desktop app saves keys in `%APPDATA%\Glidepath\settings.json` encrypted with Windows DPAPI for your account: the file alone does not reveal them, and another Windows account cannot decrypt them. Forget deletes a key. The command line reads keys from environment variables only and never writes them.
- **Pinned dependencies.** Exact versions in `pyproject.toml`; the Windows brain installs from a SHA-256 hash lock, and every Rust crate is fixed with its checksum in `Cargo.lock`.
- **Signed updates.** `glidepath update` accepts a release only if its manifest is signed with Glidepath's Ed25519 update key, which is kept offline and never stored on GitHub, and the installer's SHA-256 matches the manifest.

## What you should know

- Screenshots of the chosen scope go to the model provider you pick. Use a local server (`ollama:`, `lmstudio:`, `vllm:`) if that is not acceptable.
- Live voice with OpenAI transcription sends your audio to OpenAI. Windows Speech and local Whisper stay on your PC.
- Run logs contain prompts, typed text and model output. Keep them private. To share one, `glidepath trace-export RUN OUT` writes a copy with only timings, event kinds and command shapes (`type #3 "<text>"`); read it before you send it.
- `glidepath browser` starts Edge or Chrome on Glidepath's own profile (`~/.glidepath/browser-profile`) with a debugging port on 127.0.0.1, so outcome checks can read the page in front of it: its address, title, whether media plays, the selected text and which fields are filled, never field values. Only that profile's port is read: a browser you started yourself is never touched. Nothing goes over that port except one fixed read-only query. Any program on your PC can reach a local debugging port while that browser runs, so sign in to nothing there that you would not want another local program to see, and close it when you are done.
- Windows releases are not code-signed yet, so SmartScreen warns on first launch. Check the download against the release's `SHA256SUMS`.
