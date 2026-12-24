//! The user-input monitor: WH_KEYBOARD_LL and WH_MOUSE_LL on a thread of its
//! own with a message loop. Every event is passed on (CallNextHookEx); a copy
//! goes to the session through a channel, via [`crate::hooks`]. Esc twice
//! stops everything; other user input while the agent works takes over.
//!
//! The same thread holds out-of-context WinEvent hooks for focus: each event
//! that may move keyboard focus bumps a counter the session reads, so after
//! commands it reads focus through UI Automation only when something changed
//! instead of every 40 ms. Without the hooks the count is None and the
//! session polls as before. Window WinEvents (shown, hidden, closed, moved,
//! minimized, cloaked) bump a second counter that makes a frame due at once.

use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use glidepath_client_core::demo::Seen;
use glidepath_client_core::safety::UserEvent;
use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::Accessibility::{HWINEVENTHOOK, SetWinEventHook, UnhookWinEvent};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, VIRTUAL_KEY, VK_CONTROL, VK_LWIN, VK_MENU, VK_RMENU, VK_RWIN,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CallNextHookEx, DispatchMessageW, GA_ROOT, GetAncestor, GetForegroundWindow, GetMessageW, GetPhysicalCursorPos,
    GetWindowThreadProcessId, HC_ACTION, KBDLLHOOKSTRUCT, LLKHF_INJECTED, LLMHF_INJECTED, MSG, MSLLHOOKSTRUCT,
    PostThreadMessageW, SetWindowsHookExW, TranslateMessage, UnhookWindowsHookEx, WH_KEYBOARD_LL, WH_MOUSE_LL,
    WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS, WM_QUIT,
};

use crate::hooks::{self, Pumped};

static SINK: OnceLock<Mutex<Option<Sender<UserEvent>>>> = OnceLock::new();
/// Set when GetMessageW fails on the hook thread (the hooks are gone).
static LOST: AtomicBool = AtomicBool::new(false);
static CLOCK: OnceLock<Instant> = OnceLock::new();

/// The clock of every event here, in seconds.
pub fn now() -> f64 {
    CLOCK.get_or_init(Instant::now).elapsed().as_secs_f64()
}

/// Where the user's own clicks and the kinds of their keys go while they show
/// a task. None at any other time: then none of it is made, let alone kept.
static SHOWING: Mutex<Option<Sender<Seen>>> = Mutex::new(None);

/// The user shows a task (`demo`) while this lives.
pub struct Showing(Receiver<Seen>);

impl Showing {
    pub fn start() -> Result<Showing, String> {
        let (tx, rx) = channel();
        *SHOWING.lock().map_err(|_| "monitor: poisoned")? = Some(tx);
        Ok(Showing(rx))
    }
    pub fn drain(&self) -> Vec<Seen> {
        self.0.try_iter().collect()
    }
}

impl Drop for Showing {
    fn drop(&mut self) {
        if let Ok(mut s) = SHOWING.lock() {
            *s = None;
        }
    }
}

fn show(seen: impl FnOnce() -> Option<Seen>) {
    if let Ok(guard) = SHOWING.lock()
        && let Some(tx) = guard.as_ref()
        && let Some(seen) = seen()
    {
        let _ = tx.send(seen);
    }
}

fn modifiers() -> hooks::Modifiers {
    // SAFETY: a plain read of a key's state.
    let down = |k: VIRTUAL_KEY| unsafe { GetAsyncKeyState(k.0 as i32) } < 0;
    hooks::Modifiers {
        ctrl: down(VK_CONTROL),
        alt: down(VK_MENU),
        right_alt: down(VK_RMENU),
        win: down(VK_LWIN) || down(VK_RWIN),
    }
}

/// Key or button presses and scrolls by the user (not the agent's own
/// tagged input), counted on the hook thread. Drive mode reads it between
/// typed characters to stop a long line at once (`keys::TypingWatch`); the
/// events still go to the session, which decides Esc twice or a takeover.
static USER_INPUT: AtomicU64 = AtomicU64::new(0);

/// WinEvents that may have moved keyboard focus, and whether their hooks
/// are installed.
static FOCUS_EVENTS: AtomicU64 = AtomicU64::new(0);
static FOCUS_WATCHED: AtomicBool = AtomicBool::new(false);

/// Window WinEvents of other apps' top-level windows, whether their hooks are
/// installed, and the processes whose windows never count (this client's
/// own, such as the app's panel).
static WINDOW_EVENTS: AtomicU64 = AtomicU64::new(0);
static WINDOW_WATCHED: AtomicBool = AtomicBool::new(false);
static OWN_PIDS: Mutex<Vec<u32>> = Mutex::new(Vec::new());

/// The window-event count; None when its hooks are not installed or the
/// hook thread is gone.
pub fn window_event_count() -> Option<u64> {
    (WINDOW_WATCHED.load(Ordering::SeqCst) && !LOST.load(Ordering::SeqCst))
        .then(|| WINDOW_EVENTS.load(Ordering::SeqCst))
}

/// Processes whose window changes never make a frame due (the app's own).
pub fn ignore_windows_of(pids: &[u32]) {
    if let Ok(mut own) = OWN_PIDS.lock() {
        *own = pids.to_vec();
    }
}

/// The focus-event count; None when the WinEvent hooks are not installed
/// or the hook thread is gone (the session then polls focus).
pub fn focus_event_count() -> Option<u64> {
    (FOCUS_WATCHED.load(Ordering::SeqCst) && !LOST.load(Ordering::SeqCst)).then(|| FOCUS_EVENTS.load(Ordering::SeqCst))
}

fn pid_of(hwnd: HWND) -> u32 {
    let mut pid = 0u32;
    // SAFETY: reads the owner of a window handle; 0 when it is gone.
    unsafe { GetWindowThreadProcessId(hwnd, Some(&mut pid)) };
    pid
}

unsafe extern "system" fn winevent(
    _hook: HWINEVENTHOOK,
    event: u32,
    hwnd: HWND,
    object: i32,
    child: i32,
    _thread: u32,
    _time: u32,
) {
    if event == hooks::EVENT_SYSTEM_FOREGROUND || hooks::WINDOW_WINEVENTS.contains(&event) {
        // Cheap tests first: the caret and cursor move constantly.
        let whole = object == 0 && child == 0 && !hwnd.is_invalid();
        // SAFETY: plain reads of a window's root and owner.
        let top_level = whole && unsafe { GetAncestor(hwnd, GA_ROOT) } == hwnd;
        let own = top_level && OWN_PIDS.lock().map(|p| p.contains(&pid_of(hwnd))).unwrap_or(false);
        if hooks::window_may_change(event, object, child, top_level, own) {
            WINDOW_EVENTS.fetch_add(1, Ordering::SeqCst);
        }
    }
    let in_front = || {
        // SAFETY: plain reads of the foreground window and an owner pid.
        let front = unsafe { GetForegroundWindow() };
        !hwnd.is_invalid() && pid_of(hwnd) != 0 && pid_of(hwnd) == pid_of(front)
    };
    let counts = match event {
        hooks::EVENT_OBJECT_STATECHANGE | hooks::EVENT_OBJECT_NAMECHANGE => hooks::focus_may_move(event, in_front()),
        _ => hooks::focus_may_move(event, false),
    };
    if counts {
        FOCUS_EVENTS.fetch_add(1, Ordering::SeqCst);
    }
}

/// The user-input count; `u64::MAX` once the hooks are lost (Esc twice can
/// no longer be seen, so typing stops).
pub fn user_input_count() -> u64 {
    if LOST.load(Ordering::SeqCst) {
        return u64::MAX;
    }
    USER_INPUT.load(Ordering::SeqCst)
}

/// When input that Windows injects for the agent's own UI Automation action
/// stops being taken for the agent's, on the `now` clock in ms.
static OWN_ACT_UNTIL: AtomicU64 = AtomicU64::new(0);

fn now_ms() -> u64 {
    (now() * 1000.0) as u64
}

/// Run a UI Automation action; see `hooks::by_own_act`.
pub fn during_own_act<T>(act: impl FnOnce() -> T) -> T {
    OWN_ACT_UNTIL.store(now_ms() + hooks::OWN_ACT_AT_MOST_MS, Ordering::SeqCst);
    let out = act();
    let end = now_ms() + hooks::OWN_ACT_AFTER_MS;
    OWN_ACT_UNTIL.fetch_min(end, Ordering::SeqCst);
    out
}

fn by_own_act(injected: bool, escape: bool) -> bool {
    hooks::by_own_act(injected, escape, now_ms(), OWN_ACT_UNTIL.load(Ordering::SeqCst))
}

fn forward(e: Option<UserEvent>) {
    if let Some(e) = &e
        && hooks::counts_as_user_input(e)
    {
        USER_INPUT.fetch_add(1, Ordering::SeqCst);
    }
    if let (Some(e), Some(sink)) = (e, SINK.get())
        && let Ok(guard) = sink.lock()
        && let Some(tx) = guard.as_ref()
    {
        let _ = tx.send(e);
    }
}

unsafe extern "system" fn keyboard(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        // SAFETY: for HC_ACTION, lparam points to a KBDLLHOOKSTRUCT.
        let k = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
        let t = now();
        if !by_own_act(k.flags.contains(LLKHF_INJECTED), k.vkCode == hooks::VK_ESCAPE) {
            forward(hooks::keyboard(wparam.0 as u32, k.vkCode, k.dwExtraInfo, t));
        }
        show(|| hooks::shown_key(wparam.0 as u32, k.vkCode, k.dwExtraInfo, modifiers(), t));
    }
    // SAFETY: always pass the event on; the monitor never swallows input.
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

unsafe extern "system" fn mouse(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        // SAFETY: for HC_ACTION, lparam points to an MSLLHOOKSTRUCT.
        let m = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
        let t = now();
        // Before the event is passed on, the pointer is still where it was.
        let mut was = POINT::default();
        // SAFETY: a plain read into a local.
        let was = unsafe { GetPhysicalCursorPos(&mut was) }
            .is_ok()
            .then_some((was.x, was.y));
        if !hooks::stands_still(wparam.0 as u32, (m.pt.x, m.pt.y), was)
            && !by_own_act(m.flags & LLMHF_INJECTED != 0, false)
        {
            forward(hooks::mouse(wparam.0 as u32, m.dwExtraInfo, t));
        }
        show(|| hooks::shown_mouse(wparam.0 as u32, (m.pt.x, m.pt.y), m.dwExtraInfo, t));
    }
    // SAFETY: as above.
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

pub struct Monitor {
    rx: Receiver<UserEvent>,
    thread: u32,
}

impl Monitor {
    /// Install both hooks. One monitor per process.
    pub fn start() -> Result<Monitor, String> {
        let (tx, rx) = channel();
        let sink = SINK.get_or_init(|| Mutex::new(None));
        *sink.lock().map_err(|_| "monitor: poisoned")? = Some(tx);
        now();
        let (ready_tx, ready_rx) = channel::<Result<u32, String>>();
        std::thread::Builder::new()
            .name("glidepath-input-monitor".into())
            .spawn(move || {
                // SAFETY: hooks are installed and removed on this thread, which
                // runs the message loop they need.
                unsafe {
                    let module = GetModuleHandleW(None).ok().map(|m| HINSTANCE(m.0));
                    let kb = SetWindowsHookExW(WH_KEYBOARD_LL, Some(keyboard), module, 0);
                    let ms = SetWindowsHookExW(WH_MOUSE_LL, Some(mouse), module, 0);
                    let (kb, ms) = match (kb, ms) {
                        (Ok(kb), Ok(ms)) => (kb, ms),
                        (kb, ms) => {
                            if let Ok(h) = kb {
                                let _ = UnhookWindowsHookEx(h);
                            }
                            if let Ok(h) = ms {
                                let _ = UnhookWindowsHookEx(h);
                            }
                            let _ = ready_tx.send(Err("monitor: cannot install the low-level hooks".into()));
                            return;
                        }
                    };
                    // Focus WinEvents, one hook per event (a range would take
                    // in the constant location changes). All or none.
                    let flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS;
                    let mut focus_hooks: Vec<HWINEVENTHOOK> = hooks::FOCUS_WINEVENTS
                        .iter()
                        .map(|&e| SetWinEventHook(e, e, None, Some(winevent), 0, 0, flags))
                        .collect();
                    if focus_hooks.iter().any(|h| h.is_invalid()) {
                        for h in focus_hooks.drain(..).filter(|h| !h.is_invalid()) {
                            let _ = UnhookWinEvent(h);
                        }
                    }
                    FOCUS_WATCHED.store(!focus_hooks.is_empty(), Ordering::SeqCst);
                    // Window WinEvents, from every process (the client's own
                    // windows are filtered by pid in the callback). The
                    // foreground change comes through the focus hook, so the
                    // window count needs both sets.
                    let mut window_hooks: Vec<HWINEVENTHOOK> = hooks::WINDOW_WINEVENTS
                        .iter()
                        .map(|&e| SetWinEventHook(e, e, None, Some(winevent), 0, 0, WINEVENT_OUTOFCONTEXT))
                        .collect();
                    if focus_hooks.is_empty() || window_hooks.iter().any(|h| h.is_invalid()) {
                        for h in window_hooks.drain(..).filter(|h| !h.is_invalid()) {
                            let _ = UnhookWinEvent(h);
                        }
                    }
                    WINDOW_WATCHED.store(!window_hooks.is_empty(), Ordering::SeqCst);
                    let _ = ready_tx.send(Ok(GetCurrentThreadId()));
                    let mut msg = MSG::default();
                    loop {
                        match hooks::pumped(GetMessageW(&mut msg, None, 0, 0).0) {
                            Pumped::Message => {
                                let _ = TranslateMessage(&msg);
                                DispatchMessageW(&msg);
                            }
                            Pumped::Quit => break,
                            Pumped::Failed => {
                                // Never spin on -1: end the loop and stop the session.
                                LOST.store(true, Ordering::SeqCst);
                                break;
                            }
                        }
                    }
                    FOCUS_WATCHED.store(false, Ordering::SeqCst);
                    WINDOW_WATCHED.store(false, Ordering::SeqCst);
                    for h in window_hooks {
                        let _ = UnhookWinEvent(h);
                    }
                    for h in focus_hooks {
                        let _ = UnhookWinEvent(h);
                    }
                    let _ = UnhookWindowsHookEx(kb);
                    let _ = UnhookWindowsHookEx(ms);
                }
            })
            .map_err(|e| format!("monitor: {e}"))?;
        let thread = ready_rx
            .recv_timeout(Duration::from_secs(5))
            .map_err(|_| "monitor: hook thread did not start")??;
        Ok(Monitor { rx, thread })
    }

    /// Everything the user did since the last call. If the hook thread died,
    /// Esc twice can no longer be seen: report it as pressed (fail-safe).
    pub fn drain(&self) -> Vec<UserEvent> {
        let mut events: Vec<UserEvent> = self.rx.try_iter().collect();
        if LOST.swap(false, Ordering::SeqCst) {
            events.extend(hooks::hooks_lost(now()));
        }
        events
    }
}

impl Drop for Monitor {
    fn drop(&mut self) {
        if let Some(sink) = SINK.get()
            && let Ok(mut g) = sink.lock()
        {
            *g = None;
        }
        // SAFETY: ends the hook thread's message loop; it unhooks itself.
        unsafe {
            let _ = PostThreadMessageW(self.thread, WM_QUIT, WPARAM(0), LPARAM(0));
        }
    }
}
