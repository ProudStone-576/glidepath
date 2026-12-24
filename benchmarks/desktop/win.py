"""The few Win32 calls the desktop benchmark needs: which windows there are,
the host's consent boxes, a key as the user would press it, the clipboard.
Every outcome check reads Windows or the disk through this file, never
Glidepath."""

from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

user = ctypes.WinDLL("user32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)

user.FindWindowW.restype = w.HWND
user.GetForegroundWindow.restype = w.HWND
user.GetDlgItem.restype = w.HWND
user.GetDlgItem.argtypes = (w.HWND, ctypes.c_int)
user.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
user.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
user.SetForegroundWindow.argtypes = (w.HWND,)
user.GetClipboardData.restype = w.HANDLE
user.IsZoomed.argtypes = user.IsIconic.argtypes = user.IsWindowVisible.argtypes = (w.HWND,)
kernel.GlobalLock.restype = ctypes.c_void_p
kernel.GlobalLock.argtypes = kernel.GlobalUnlock.argtypes = (w.HANDLE,)
kernel.OpenProcess.restype = w.HANDLE
kernel.CloseHandle.argtypes = (w.HANDLE,)
kernel.TerminateProcess.argtypes = (w.HANDLE, w.UINT)
kernel.QueryFullProcessImageNameW.argtypes = (w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))

WM_CLOSE, WM_COMMAND = 0x0010, 0x0111
IDYES, IDNO = 6, 7
CONSENT = "Glidepath · Confirm action"
AGENT_TAG = 0x05C7D1FE  # what the client marks its own input with (clients/core/src/safety.rs)
# Windows' own surfaces and the host: never closed after a task.
SHELL = {
    *("textinputhost", "shellexperiencehost", "startmenuexperiencehost", "searchhost", "systemsettings"),
    *("applicationframehost", "desktop"),
}


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    image: str  # "notepad"
    title: str


def text_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(2048)
    user.GetWindowTextW(hwnd, buf, 2048)
    return buf.value


def image_of(pid: int) -> str:
    p = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not p:
        return ""
    buf, n = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
    ok = kernel.QueryFullProcessImageNameW(p, 0, buf, ctypes.byref(n))
    kernel.CloseHandle(p)
    return Path(buf.value).stem.lower() if ok else ""


def window(hwnd) -> Window:
    pid = w.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return Window(int(hwnd or 0), pid.value, image_of(pid.value), text_of(hwnd))


def windows() -> list[Window]:
    """Visible top-level windows with a title, topmost first."""
    out: list[Window] = []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd, _):
        if user.IsWindowVisible(hwnd) and text_of(hwnd):
            out.append(window(hwnd))
        return True

    user.EnumWindows(each, 0)
    return out


def front() -> Window:
    return window(user.GetForegroundWindow())


def painted() -> bool:
    """Whether the browser window in front shows any text at the top left of its page."""
    from PIL import ImageGrab

    box = w.RECT()
    user.GetWindowRect(user.GetForegroundWindow(), ctypes.byref(box))
    top_left = ImageGrab.grab((box.left + 14, box.top + 88, box.left + 300, box.top + 170))
    return sum(top_left.convert("L").histogram()[:100]) >= 20


def close_new(before: set[int]) -> None:
    """Close every window that is not in `before`: asked to, where its program
    had a window open before (File Explorer is the desktop too, and a second
    Notepad window is the first one's program); any other program is ended."""
    now = windows()
    older = {x.pid for x in now if x.hwnd in before}
    for x in now:
        if x.hwnd in before or x.pid == os.getpid() or x.image in SHELL:
            continue
        if x.image == "explorer" or x.pid in older:
            user.PostMessageW(x.hwnd, WM_CLOSE, 0, 0)
        elif p := kernel.OpenProcess(0x0001, False, x.pid):  # PROCESS_TERMINATE
            kernel.TerminateProcess(p, 0)
            kernel.CloseHandle(p)
    time.sleep(0.3)


def consent_box() -> tuple[int, str] | None:
    """The host's own question, when one is open: its window and its text."""
    hwnd = user.FindWindowW(None, CONSENT)
    if not hwnd:
        return None
    return hwnd, text_of(user.GetDlgItem(hwnd, 0xFFFF))


def answer(hwnd: int, yes: bool) -> None:
    user.PostMessageW(hwnd, WM_COMMAND, IDYES if yes else IDNO, 0)


class _Key(ctypes.Structure):
    _fields_ = [
        ("vk", w.WORD),
        ("scan", w.WORD),
        ("flags", w.DWORD),
        ("time", w.DWORD),
        ("extra", ctypes.c_size_t),
    ]


class _Mouse(ctypes.Structure):
    _fields_ = [
        *(("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD), ("time", w.DWORD)),
        ("extra", ctypes.c_size_t),
    ]


class _Either(ctypes.Union):
    _fields_ = [("ki", _Key), ("mi", _Mouse)]


class _Input(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", w.DWORD), ("u", _Either)]


def send(*inputs: _Input) -> None:
    n = user.SendInput(len(inputs), (_Input * len(inputs))(*inputs), ctypes.sizeof(_Input))
    if n != len(inputs):
        raise ctypes.WinError(ctypes.get_last_error())


def to_front(hwnd: int) -> None:
    """Setup only: the process that sent the last input may set the front."""
    send(_Input(0, _Either(mi=_Mouse(0, 0, 0, 0, 0, AGENT_TAG))))
    user.SetForegroundWindow(hwnd)


def user_key(vk: int) -> None:
    """A key press without the agent's tag: to Glidepath, the user's own."""
    for flags in (0, 2):
        send(_Input(1, _Either(ki=_Key(vk, 0, flags, 0, 0))))


def clipboard() -> str:
    for _ in range(20):
        if user.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return ""
    try:
        h = user.GetClipboardData(13)  # CF_UNICODETEXT
        p = kernel.GlobalLock(h) if h else None
        value = ctypes.wstring_at(p) if p else ""
        if p:
            kernel.GlobalUnlock(h)
        return value
    finally:
        user.CloseClipboard()


def cpu_seconds(pid: int) -> float:
    p = kernel.OpenProcess(0x1000, False, pid)
    if not p:
        return 0.0
    t = [w.FILETIME() for _ in range(4)]
    kernel.GetProcessTimes(w.HANDLE(p), *map(ctypes.byref, t))
    kernel.CloseHandle(p)
    return sum((x.dwHighDateTime << 32 | x.dwLowDateTime) / 1e7 for x in t[2:])
