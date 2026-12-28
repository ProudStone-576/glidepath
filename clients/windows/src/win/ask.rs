//! "Allow this action?", asked without taking the keyboard from the app.
//!
//! A message box takes it. Measured in benchmarks/eval on Windows: the name
//! box of a file closes when the keyboard goes elsewhere, and keeps what was
//! typed. The file had its new name while the user was still being asked, and
//! the Return they then allowed opened it. Menus and drop-down lists close the
//! same way. This window is never activated: it takes a click, or two shortcuts.

use std::cell::Cell;
use std::sync::atomic::{AtomicBool, Ordering};

use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, RECT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    COLOR_3DFACE, CreateFontIndirectW, DT_CALCRECT, DT_EDITCONTROL, DT_NOPREFIX, DT_WORDBREAK, DeleteObject, DrawTextW,
    GetDC, GetMonitorInfoW, HBRUSH, HFONT, MONITOR_DEFAULTTOPRIMARY, MONITORINFO, MonitorFromWindow, ReleaseDC,
    SelectObject,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Accessibility::NotifyWinEvent;
use windows::Win32::UI::HiDpi::{
    AdjustWindowRectExForDpi, GetDpiForMonitor, MDT_EFFECTIVE_DPI, SystemParametersInfoForDpi,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RegisterHotKey, UnregisterHotKey,
};
use windows::Win32::UI::WindowsAndMessaging::{
    CHILDID_SELF, CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, EVENT_SYSTEM_ALERT,
    GetForegroundWindow, GetMessageW, HMENU, HWND_TOPMOST, IDC_ARROW, IDNO, IDYES, LoadCursorW, MA_NOACTIVATE, MSG,
    NONCLIENTMETRICSW, OBJID_ALERT, RegisterClassW, SPI_GETNONCLIENTMETRICS, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE,
    SWP_SHOWWINDOW, SendMessageW, SetTimer, SetWindowPos, TranslateMessage, WINDOW_EX_STYLE, WINDOW_STYLE, WM_CLOSE,
    WM_COMMAND, WM_HOTKEY, WM_MOUSEACTIVATE, WM_SETFONT, WNDCLASSW, WS_CAPTION, WS_CHILD, WS_EX_NOACTIVATE,
    WS_EX_TOPMOST, WS_POPUP, WS_SYSMENU, WS_VISIBLE,
};
use windows::core::{HSTRING, PCWSTR, w};

use crate::hooks::{Pumped, pumped};

pub const TITLE: PCWSTR = w!("Glidepath · Confirm action");
/// What a message box gives its text, too.
pub const TEXT_ID: i32 = 0xFFFF;
/// Sizes at 96 dots per inch.
const TEXT_WIDTH: i32 = 400;
const MARGIN: i32 = 20;
const BUTTON: (i32, i32) = (150, 30);
/// Under the text's own line breaks: as a box of text wraps, long words too.
const STATIC_STYLE: u32 = 0x80 | 0x2000; // SS_NOPREFIX | SS_EDITCONTROL
/// How soon a stop closes the question.
const LOOK_MS: u32 = 50;

thread_local! {
    static ANSWER: Cell<Option<bool>> = const { Cell::new(None) };
}

extern "system" fn wndproc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    let id = match msg {
        // The high word is 0 for a button that was pressed.
        WM_COMMAND | WM_HOTKEY => wparam.0 as i32,
        WM_CLOSE => IDNO.0,
        WM_MOUSEACTIVATE => return LRESULT(MA_NOACTIVATE as isize),
        // SAFETY: the default handling of a message of our own window.
        _ => return unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    };
    if (id == IDYES.0 || id == IDNO.0) && ANSWER.get().is_none() {
        ANSWER.set(Some(id == IDYES.0));
    }
    LRESULT(0)
}

struct Font(HFONT);

impl Drop for Font {
    fn drop(&mut self) {
        // SAFETY: made here, and the window that used it is gone.
        let _ = unsafe { DeleteObject(self.0.into()) };
    }
}

/// The user's answer; no when `stop` is set meanwhile. None: the question
/// could not be shown.
pub fn ask(message: &str, stop: &AtomicBool) -> Option<bool> {
    ANSWER.set(None);
    // SAFETY: a window of this thread with its message loop, gone at the end;
    // every string and structure outlives the call it is passed to.
    unsafe {
        let instance = GetModuleHandleW(None).ok()?;
        let class = w!("GlidepathQuestion");
        // Fails when it is registered already: the same class then.
        RegisterClassW(&WNDCLASSW {
            lpfnWndProc: Some(wndproc),
            hInstance: instance.into(),
            lpszClassName: class,
            hCursor: LoadCursorW(None, IDC_ARROW).ok()?,
            hbrBackground: HBRUSH((COLOR_3DFACE.0 + 1) as isize as *mut _),
            ..Default::default()
        });
        let monitor = MonitorFromWindow(GetForegroundWindow(), MONITOR_DEFAULTTOPRIMARY);
        let mut info = MONITORINFO {
            cbSize: size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if !GetMonitorInfoW(monitor, &mut info).as_bool() {
            return None;
        }
        let (mut dpi, mut dpi_y) = (96, 96);
        let _ = GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dpi, &mut dpi_y);
        let px = |n: i32| n * dpi as i32 / 96;
        let mut metrics = NONCLIENTMETRICSW {
            cbSize: size_of::<NONCLIENTMETRICSW>() as u32,
            ..Default::default()
        };
        SystemParametersInfoForDpi(
            SPI_GETNONCLIENTMETRICS.0,
            metrics.cbSize,
            Some(&mut metrics as *mut _ as *mut _),
            0,
            dpi,
        )
        .ok()?;
        let font = Font(CreateFontIndirectW(&metrics.lfMessageFont));

        let mut lines: Vec<u16> = message.encode_utf16().collect();
        let mut text = RECT {
            right: px(TEXT_WIDTH),
            ..Default::default()
        };
        let dc = GetDC(None);
        let before = SelectObject(dc, font.0.into());
        DrawTextW(
            dc,
            &mut lines,
            &mut text,
            DT_CALCRECT | DT_WORDBREAK | DT_EDITCONTROL | DT_NOPREFIX,
        );
        SelectObject(dc, before);
        ReleaseDC(None, dc);
        let work = info.rcWork;
        let (room_w, room_h) = (work.right - work.left, work.bottom - work.top);
        let height = (text.bottom + px(4)).min(room_h - px(160));

        let (style, ex) = (WS_POPUP | WS_CAPTION | WS_SYSMENU, WS_EX_TOPMOST | WS_EX_NOACTIVATE);
        let mut outer = RECT {
            right: px(TEXT_WIDTH + 2 * MARGIN),
            bottom: height + px(3 * MARGIN + BUTTON.1),
            ..Default::default()
        };
        AdjustWindowRectExForDpi(&mut outer, style, false, ex, dpi).ok()?;
        let (w, h) = (outer.right - outer.left, outer.bottom - outer.top);
        let hwnd = CreateWindowExW(
            ex,
            class,
            TITLE,
            style,
            work.left + (room_w - w) / 2,
            work.top + (room_h - h) / 3,
            w,
            h,
            None,
            None,
            Some(instance.into()),
            None,
        )
        .ok()?;
        let keys = MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT;
        let say = |word: &str, id: i32, letter: u8| {
            let key = RegisterHotKey(Some(hwnd), id, keys, letter as u32).is_ok();
            HSTRING::from(if key {
                format!("{word} (Ctrl+Shift+{})", letter as char)
            } else {
                word.to_string() // another program has that shortcut
            })
        };
        let row = height + px(2 * MARGIN);
        let edge = px(TEXT_WIDTH + MARGIN);
        let at = |n: i32| edge - n * px(BUTTON.0) - (n - 1) * px(10);
        let parts = [
            (
                w!("STATIC"),
                HSTRING::from(message),
                STATIC_STYLE,
                TEXT_ID,
                [px(MARGIN), px(MARGIN), px(TEXT_WIDTH), height],
            ),
            (
                w!("BUTTON"),
                say("Yes", IDYES.0, b'Y'),
                0,
                IDYES.0,
                [at(2), row, px(BUTTON.0), px(BUTTON.1)],
            ),
            (
                w!("BUTTON"),
                say("No", IDNO.0, b'N'),
                0,
                IDNO.0,
                [at(1), row, px(BUTTON.0), px(BUTTON.1)],
            ),
        ];
        let mut whole = true;
        for (class, label, style, id, [x, y, w, h]) in &parts {
            let child = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                *class,
                label,
                WS_CHILD | WS_VISIBLE | WINDOW_STYLE(*style),
                *x,
                *y,
                *w,
                *h,
                Some(hwnd),
                Some(HMENU(*id as isize as *mut _)),
                Some(instance.into()),
                None,
            );
            match child {
                Ok(c) => {
                    SendMessageW(c, WM_SETFONT, Some(WPARAM(font.0.0 as usize)), Some(LPARAM(1)));
                }
                Err(_) => whole = false,
            }
        }
        if whole {
            let _ = SetWindowPos(
                hwnd,
                Some(HWND_TOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            );
            // Nothing gets the keyboard, so a screen reader is told.
            NotifyWinEvent(EVENT_SYSTEM_ALERT, hwnd, OBJID_ALERT.0, CHILDID_SELF as i32);
            SetTimer(Some(hwnd), 1, LOOK_MS, None);
            let mut msg = MSG::default();
            while ANSWER.get().is_none() && !stop.load(Ordering::Acquire) {
                if pumped(GetMessageW(&mut msg, None, 0, 0).0) != Pumped::Message {
                    break;
                }
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
        for id in [IDYES.0, IDNO.0] {
            let _ = UnregisterHotKey(Some(hwnd), id);
        }
        let _ = DestroyWindow(hwnd);
        whole.then(|| ANSWER.get().unwrap_or(false))
    }
}
