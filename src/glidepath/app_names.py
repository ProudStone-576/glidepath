"""Windows app names: what `open "X"` starts, as the Windows client names the
app in front (its process image name, without .exe)."""

from __future__ import annotations

# Display names to the image Windows registers them under. Mirrors ALIASES in
# clients/windows/src/launch.rs, which `open` uses on the client.
ALIASES = {
    "google chrome": "chrome",
    "chrome browser": "chrome",
    "microsoft edge": "msedge",
    "edge": "msedge",
    "mozilla firefox": "firefox",
    "firefox browser": "firefox",
    "file explorer": "explorer",
    "windows explorer": "explorer",
    "files": "explorer",
    "calculator": "calc",
    "paint": "mspaint",
    "microsoft paint": "mspaint",
    "word": "winword",
    "microsoft word": "winword",
    "microsoft excel": "excel",
    "powerpoint": "powerpnt",
    "microsoft powerpoint": "powerpnt",
    "visual studio code": "code",
    "vs code": "code",
    "vscode": "code",
}
# Apps whose launcher hands off to another image: calc.exe starts
# CalculatorApp.exe on Windows 10 and 11.
RUNS_AS = {"calc": ("calculatorapp",)}
# Folders `open` shows in File Explorer (the client resolves them through the
# Known Folder list).
KNOWN_FOLDERS = frozenset({"desktop", "documents", "downloads", "pictures", "music", "videos", "home"})


def image_for(app: str) -> str:
    """The image name `open "app"` starts on Windows, lower case."""
    name = " ".join(app.lower().split()).removesuffix(".exe").strip()
    return ALIASES.get(name, name)


def opened_is_front(opened: str, front_image: str) -> bool:
    """Is `front_image` (the image name of the app in front) what
    `open "opened"` brings up on Windows?"""
    front = front_image.strip().lower().removesuffix(".exe")
    if not opened.strip() or not front:
        return False
    if " ".join(opened.lower().split()) in KNOWN_FOLDERS:
        return front == "explorer"
    want = image_for(opened)
    return front == want or front in RUNS_AS.get(want, ())
