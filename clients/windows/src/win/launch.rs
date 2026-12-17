//! `open "..."` on Windows: the shell starts the app or link, as the Run box
//! and the Start menu do. What may be opened is decided in `crate::launch`.

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use glidepath_client_core::backend::Opened;
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};

use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::{
    GetForegroundWindow, SMTO_ABORTIFHUNG, SW_SHOWNORMAL, SendMessageTimeoutW, WM_NULL,
};
use windows::core::{HSTRING, w};

use crate::launch::{self, Launch};

fn shell_open(target: &Path) -> bool {
    let file = HSTRING::from(target.as_os_str());
    // SAFETY: both strings live until the call returns; no window owns it.
    let code = unsafe { ShellExecuteW(None, w!("open"), &file, None, None, SW_SHOWNORMAL) };
    // ShellExecute returns a value above 32 when it started something.
    code.0 as isize > 32
}

fn start_menus() -> Vec<PathBuf> {
    ["ProgramData", "APPDATA"]
        .iter()
        .filter_map(std::env::var_os)
        .map(|root| PathBuf::from(root).join(r"Microsoft\Windows\Start Menu\Programs"))
        .collect()
}

fn shortcuts(dir: &Path, depth: usize, out: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else { return };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && depth > 0 {
            shortcuts(&path, depth - 1, out);
        } else if path.extension().is_some_and(|e| e.eq_ignore_ascii_case("lnk")) {
            out.push(path);
        }
    }
}

/// How long `open` waits for the app's window to come to the front.
const READY_LIMIT: Duration = Duration::from_secs(8);

fn foreground() -> HWND {
    // SAFETY: reads the current foreground window handle.
    unsafe { GetForegroundWindow() }
}

/// The image name (no `.exe`) of the process that owns a window.
fn image_stem(hwnd: HWND) -> Option<String> {
    let (pid, _) = super::probe::owner_of(hwnd);
    let path = super::probe::image_path(pid)?;
    Some(Path::new(&path).file_stem()?.to_string_lossy().into_owned())
}

/// Wait for a new foreground window (of `app` when known) that answers
/// messages: the app is ready for keys and clicks. Returns its image name.
fn wait_ready(before: HWND, app: Option<&str>) -> Option<String> {
    let deadline = Instant::now() + READY_LIMIT;
    while Instant::now() < deadline {
        let now = foreground();
        if !now.0.is_null() && now != before {
            let stem = image_stem(now);
            let ours = match (app, &stem) {
                (Some(want), Some(got)) => got.to_lowercase().contains(want),
                _ => true,
            };
            let mut answer = 0usize;
            // SAFETY: a no-op message with a timeout: a hung window just times out.
            let alive = unsafe {
                SendMessageTimeoutW(
                    now,
                    WM_NULL,
                    WPARAM(0),
                    LPARAM(0),
                    SMTO_ABORTIFHUNG,
                    1000,
                    Some(&mut answer),
                )
            }
            .0 != 0;
            if ours && alive {
                return stem;
            }
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    None
}

/// Opens an app by name or a link, then waits (up to READY_LIMIT) until its
/// window is in front and answering.
pub fn open(name: &str) -> Result<Opened, String> {
    let before = foreground();
    match launch::parse(name)? {
        Launch::Link(url) => {
            if !shell_open(Path::new(&url)) {
                return Err(format!("could not open {url}"));
            }
            let app = wait_ready(before, None);
            Ok(Opened {
                via: "shell",
                ready: app.is_some(),
                app,
            })
        }
        Launch::App(app) => {
            let via = if shell_open(Path::new(&app)) {
                "shell"
            } else {
                let mut found = Vec::new();
                for menu in start_menus() {
                    shortcuts(&menu, 3, &mut found);
                }
                let stems: Vec<String> = found
                    .iter()
                    .map(|p| p.file_stem().unwrap_or_default().to_string_lossy().into_owned())
                    .collect();
                let best = launch::best_shortcut(&app, &stems).ok_or_else(|| format!("{app} is not installed"))?;
                let link = &found[stems.iter().position(|s| s == best).unwrap_or(0)];
                if !shell_open(link) {
                    return Err(format!("could not start {app}"));
                }
                "start_menu"
            };
            // A shortcut can start an exe of any name: any new front window counts.
            let known = (via == "shell").then_some(app.as_str());
            let shown = wait_ready(before, known);
            Ok(Opened {
                via,
                ready: shown.is_some(),
                app: shown,
            })
        }
    }
}
