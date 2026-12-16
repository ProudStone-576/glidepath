//! `open "..."` on Windows: the shell starts the app or link, as the Run box
//! and the Start menu do. What may be opened is decided in `crate::launch`.

use std::path::{Path, PathBuf};

use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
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

/// Opens an app by name or a link; returns `observed.via`.
pub fn open(name: &str) -> Result<&'static str, String> {
    match launch::parse(name)? {
        Launch::Link(url) => shell_open(Path::new(&url))
            .then_some("shell")
            .ok_or_else(|| format!("could not open {url}")),
        Launch::App(app) => {
            if shell_open(Path::new(&app)) {
                return Ok("shell");
            }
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
            shell_open(link)
                .then_some("start_menu")
                .ok_or_else(|| format!("could not start {app}"))
        }
    }
}
