//! Input. Background mode: window messages posted to the bound target only
//! (the window under the point, or the target's focused window), checked
//! against the target's pid and start time; the pointer never moves.
//! Drive mode: SendInput records tagged with EVENT_TAG in dwExtraInfo,
//! refused while the user holds a modifier (keys the agent holds aside), kept
//! on the target's window in Private mode; what the agent holds is tracked
//! and released (`keys::drive`, `Input::release_all`).

use std::time::Duration;

use glidepath_client_core::backend::Input;
use glidepath_client_core::plan::{Held, PlannedEvent};
use glidepath_client_core::privacy::TargetBinding;
use glidepath_client_core::protocol::Mode;
use glidepath_client_core::session::CONTEXT_CHANGED;
use glidepath_client_core::transport::Halts;
use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::ScreenToClient;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, GetDoubleClickTime, GetKeyboardLayout, HKL, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE,
    KEYBD_EVENT_FLAGS, KEYBDINPUT, MAPVK_VK_TO_VSC, MOUSE_EVENT_FLAGS, MOUSEINPUT, MapVirtualKeyW, SendInput,
    VIRTUAL_KEY, VkKeyScanExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GUITHREADINFO, GetCursorPos, GetForegroundWindow, GetGUIThreadInfo, GetSystemMetrics, GetWindowThreadProcessId,
    PostMessageW, SM_CXDOUBLECLK, SM_CXVIRTUALSCREEN, SM_CYDOUBLECLK, SM_CYVIRTUALSCREEN, SM_XVIRTUALSCREEN,
    SM_YVIRTUALSCREEN, WindowFromPoint,
};

use super::{monitor, probe};
use crate::background::{self, Msg};
use crate::keys::{self, EXTRA_INFO, Record};
use crate::winlist;

/// Holds what the agent holds down in drive mode, so the modifier guard
/// skips it and `release_all` lets go of it.
#[derive(Default)]
pub struct WinInput {
    held: Held,
    /// Pixels per second; None: the pointer goes where it acts at once.
    pointer_speed: Option<f64>,
    /// The brain's stops: one ends an action under way.
    halts: Halts,
    /// Where and when a mouse button last went down (`keys::until_apart`).
    pressed: Option<((f64, f64), std::time::Instant)>,
    /// The window the next keys were approved for (`Input::only_into`).
    only_into: Option<u64>,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("input: {what}: {e}")
}

/// The window is the bound instance's (same pid, same start time).
fn owned_by(h: HWND, target: TargetBinding) -> bool {
    !h.0.is_null() && probe::pid_of(h) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
}

/// The target's control that takes keys: the thread's focus window; when
/// that is null (the app is in the background, so Windows reports no
/// focus), the caret's window, then the thread's active window, then the
/// topmost window. Each candidate must belong to the target.
fn focus_window(target: TargetBinding) -> Result<HWND, String> {
    let windows = probe::windows();
    let top = winlist::paint_order(&windows, target)
        .last()
        .map(|(h, _)| probe::hwnd(*h))
        .ok_or("off_target_window")?;
    // A Store app's input thread is its CoreWindow's, not the frame host's.
    let top = probe::hwnd(probe::owner_of(top).1);
    // SAFETY: plain queries on a window of the target.
    unsafe {
        let thread = GetWindowThreadProcessId(top, None);
        let mut gui = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        let candidates = if GetGUIThreadInfo(thread, &mut gui).is_ok() {
            [gui.hwndFocus, gui.hwndCaret, gui.hwndActive].map(|h| h.0 as isize)
        } else {
            [0; 3]
        };
        let h = probe::hwnd(winlist::first_window(&candidates, top.0 as isize));
        if !owned_by(h, target) {
            return Err("off_target_window".into());
        }
        Ok(h)
    }
}

fn post(h: HWND, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    // SAFETY: PostMessageW copies the values; the window was checked to be the target's.
    unsafe { PostMessageW(Some(h), msg, WPARAM(wparam), LPARAM(lparam)) }.map_err(err("post"))
}

fn background(events: &[PlannedEvent], target: TargetBinding) -> Result<&'static str, String> {
    let msgs = background::messages(events)?;
    let mut focus: Option<HWND> = None;
    for m in msgs {
        match m {
            Msg::Mouse { msg, x, y, wparam } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: plain queries; the result is checked before use.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) {
                    return Err("off_target_window".into());
                }
                let mut client = screen;
                // SAFETY: valid window and out pointer.
                unsafe {
                    let _ = ScreenToClient(h, &mut client);
                }
                post(h, msg, wparam, background::point_lparam(client.x, client.y))?;
            }
            Msg::Wheel { msg, x, y, delta } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: as above.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) {
                    return Err("off_target_window".into());
                }
                post(
                    h,
                    msg,
                    ((delta as u16) as usize) << 16,
                    background::point_lparam(screen.x, screen.y),
                )?;
            }
            Msg::Key { msg, vk } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                // SAFETY: a pure mapping call.
                let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) };
                let extended = keys::EXTENDED_VKS.contains(&vk);
                post(h, msg, vk as usize, background::key_lparam(msg, scan, extended))?;
            }
            Msg::Char { unit } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                post(h, background::WM_CHAR, unit as usize, 1)?;
            }
            Msg::Sleep { ms } => std::thread::sleep(Duration::from_millis(ms)),
        }
    }
    Ok("pid-events")
}

fn input(r: &Record) -> Option<INPUT> {
    Some(match *r {
        Record::Mouse { dx, dy, data, flags } => INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data as u32,
                    dwFlags: MOUSE_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Key { vk, scan, flags } => INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: scan,
                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Sleep { .. } => return None,
    })
}

/// One SendInput call; returns how many records Windows accepted.
fn send(records: &[Record]) -> usize {
    let inputs: Vec<INPUT> = records.iter().filter_map(input).collect();
    if inputs.is_empty() {
        return records.len();
    }
    // SAFETY: a slice of fully initialized INPUT records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) as usize }
}

/// A mouse record that moves and presses nothing: this process then sent the
/// last input, which is what lets it set the front window.
pub(super) fn touch() {
    send(&[Record::Mouse {
        dx: 0,
        dy: 0,
        data: 0,
        flags: 0,
    }]);
}

/// The virtual screen and the foreground thread's keyboard layout.
fn screen_and_layout() -> (keys::VirtualScreen, HKL) {
    // SAFETY: system metrics and the foreground thread's layout are plain reads.
    unsafe {
        let screen = [
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        ];
        let thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        (screen, GetKeyboardLayout(thread))
    }
}

fn layout_fn(layout: HKL) -> impl Fn(char) -> Option<i16> {
    move |c| {
        let mut units = [0u16; 2];
        // SAFETY: VkKeyScanExW is a pure lookup in the layout.
        (c.encode_utf16(&mut units).len() == 1).then(|| unsafe { VkKeyScanExW(units[0], layout) })
    }
}

impl WinInput {
    fn drive(&mut self, events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<&'static str, String> {
        // SAFETY: GetAsyncKeyState only reads key state.
        keys::modifier_guard(
            &|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0,
            &keys::held_vks(&self.held),
        )?;
        if let Some(target) = target {
            // Private mode: the pointer and the keys stay on the bound app,
            // as in background mode. Checked before anything is sent.
            let mut cursor = POINT::default();
            // SAFETY: plain reads; results are checked before use.
            let (cursor, front) = unsafe {
                let _ = GetCursorPos(&mut cursor);
                (cursor, GetForegroundWindow())
            };
            let on_target = |x: f64, y: f64| {
                // SAFETY: a plain query; the window is checked against the target.
                owned_by(
                    unsafe {
                        WindowFromPoint(POINT {
                            x: x.floor() as i32,
                            y: y.floor() as i32,
                        })
                    },
                    target,
                )
            };
            keys::require_on_target(
                events,
                (cursor.x as f64, cursor.y as f64),
                &on_target,
                owned_by(front, target),
            )?;
        }
        let (screen, layout) = screen_and_layout();
        // Checked again before each typed character after the first (#939
        // review): Esc, a takeover, a held modifier or another window in
        // front stops the line within one pause.
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // SAFETY: a plain read.
        let front = || unsafe { GetForegroundWindow() }.0 as isize;
        let on_target = |w: isize| target.is_none_or(|t| owned_by(HWND(w as *mut _), t));
        let halted = || self.halts.pending();
        // Keys alone bring up no window: they stay in the one they were
        // approved for, or in the one in front now, from the first one on.
        let meant = self.only_into.take().map(|w| w as isize);
        let window = keys::keys_alone(events).then(|| meant.unwrap_or_else(front));
        let mut watch = keys::TypingWatch::new(&user_input, &halted, &modifiers, &front, &on_target).only_in(window);
        if window.is_some_and(|w| w != front()) {
            return Err(format!("{CONTEXT_CHANGED}: another window is in front"));
        }
        keys::drive(
            events,
            screen,
            &layout_fn(layout),
            &mut self.held,
            &mut send,
            &mut |ms| std::thread::sleep(Duration::from_millis(ms)),
            &mut |ms, held| {
                std::thread::sleep(Duration::from_millis(ms));
                watch.check(held)
            },
        )?;
        Ok("hid-events")
    }
}

impl Input for WinInput {
    fn name(&self) -> &'static str {
        "win32"
    }

    fn open(&mut self, name: &str) -> Result<glidepath_client_core::backend::Opened, String> {
        super::launch::open_unless(name, &|| self.halts.pending())
    }

    fn only_into(&mut self, window: Option<u64>) {
        self.only_into = window;
    }

    fn watch_halts(&mut self, halts: Halts) {
        self.halts = halts;
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background => background(events, target.ok_or("no_target_app")?),
            Mode::Drive => {
                let mut p = POINT::default();
                // SAFETY: a plain read into a local.
                let _ = unsafe { GetCursorPos(&mut p) };
                let pressed = keys::last_press(events, (p.x as f64, p.y as f64));
                let sent = self.drive(events, target);
                if let Some(at) = pressed {
                    self.pressed = Some((at, std::time::Instant::now()));
                }
                sent
            }
            Mode::DryRun | Mode::Guide => Err("bad_command: nothing is posted in this mode".into()),
        }
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn set_pointer_speed(&mut self, points_per_s: Option<f64>) {
        self.pointer_speed = points_per_s;
    }

    fn approach(&mut self, x: f64, y: f64, target: Option<TargetBinding>) -> Result<(), String> {
        let place = || {
            let mut p = POINT::default();
            // SAFETY: a plain read into a local.
            unsafe { GetCursorPos(&mut p) }.ok().map(|_| (p.x as f64, p.y as f64))
        };
        let Some(from) = place() else { return Ok(()) };
        let Some(seconds) = keys::glide_seconds(from, (x, y), self.pointer_speed) else {
            return Ok(());
        };
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // Which window is in front does not matter yet: nothing is pressed on
        // the way, and what the click lands on is checked after it.
        let halted = || self.halts.pending();
        let mut watch = keys::TypingWatch::new(&user_input, &halted, &modifiers, &|| 0, &|_| true);
        let (screen, layout) = screen_and_layout();
        let start = std::time::Instant::now();
        let held = &mut self.held;
        keys::glide(
            from,
            (x, y),
            seconds,
            &mut || start.elapsed().as_secs_f64(),
            &mut |(x, y)| {
                let on_target = |t| {
                    let at = POINT {
                        x: x.floor() as i32,
                        y: y.floor() as i32,
                    };
                    // SAFETY: a plain query; the window is checked against the target.
                    owned_by(unsafe { WindowFromPoint(at) }, t)
                };
                if !target.is_none_or(on_target) {
                    return Ok(()); // private mode: the pointer stays on the bound app
                }
                let to = PlannedEvent::MouseMove { x, y };
                let records = keys::records_with(std::slice::from_ref(&to), screen, &layout_fn(layout))?;
                if send(&records) < records.len() {
                    return Err("input: SendInput was blocked (UIPI or a secure desktop)".into());
                }
                held.apply(&to);
                std::thread::sleep(Duration::from_millis(keys::GLIDE_STEP_MS));
                watch
                    .check(held)
                    .map_err(|e| e.replace("while typing", "while the pointer moved"))?;
                match place() {
                    Some((px, py)) if (px - x).hypot(py - y) > keys::HAND_ON_MOUSE_PX => {
                        Err("interrupted: the user moved the mouse".into())
                    }
                    _ => Ok(()),
                }
            },
        )
    }

    fn apart(&mut self, x: f64, y: f64) -> Result<(), String> {
        let Some((at, when)) = self.pressed else { return Ok(()) };
        // SAFETY: plain reads of the user's mouse settings.
        let (time, size) = unsafe {
            (
                Duration::from_millis(GetDoubleClickTime().into()),
                (
                    GetSystemMetrics(SM_CXDOUBLECLK).into(),
                    GetSystemMetrics(SM_CYDOUBLECLK).into(),
                ),
            )
        };
        let left = |now: std::time::Duration| keys::until_apart((at, now), (x, y), time, size);
        if left(when.elapsed()).is_none() {
            return Ok(());
        }
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        let halted = || self.halts.pending();
        let mut watch = keys::TypingWatch::new(&user_input, &halted, &modifiers, &|| 0, &|_| true);
        while let Some(more) = left(when.elapsed()) {
            std::thread::sleep(more.min(Duration::from_millis(keys::GLIDE_STEP_MS)));
            watch
                .check(&self.held)
                .map_err(|e| e.replace("while typing", "before a click"))?;
        }
        Ok(())
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::release_records)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::let_go_records)
    }
}

type Records = fn(&Held, keys::VirtualScreen, &dyn Fn(char) -> Option<i16>) -> Vec<keys::Record>;

impl WinInput {
    fn release_with(&mut self, records_for: Records) -> Result<Vec<String>, String> {
        if self.held.is_empty() {
            return Ok(Vec::new());
        }
        let names = self.held.names();
        let (screen, layout) = screen_and_layout();
        let records = records_for(&self.held, screen, &layout_fn(layout));
        // Forget them either way: retrying a blocked release would only repeat.
        self.held.clear();
        if send(&records) < records.len() {
            return Err(format!("input: Windows blocked releasing {}", names.join(", ")));
        }
        Ok(names)
    }
}
