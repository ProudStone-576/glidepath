//! `open "..."` on Windows: the shell starts the app or link, as the Run box
//! and the Start menu do. What may be opened is decided in `crate::launch`.

use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use glidepath_client_core::backend::Opened;
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};

use windows::Win32::System::Threading::{AttachThreadInput, GetCurrentThreadId};
use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::{
    GW_OWNER, GWL_EXSTYLE, GetForegroundWindow, GetWindow, GetWindowLongW, GetWindowTextLengthW, GetWindowTextW,
    GetWindowThreadProcessId, SMTO_ABORTIFHUNG, SW_RESTORE, SW_SHOWNORMAL, SendMessageTimeoutW, SetForegroundWindow,
    ShowWindow, WM_NULL, WS_EX_NOACTIVATE,
};
use windows::core::{HSTRING, w};

use crate::launch::{self, Launch};
use crate::winlist::RawWindow;

fn shell_open(target: &Path) -> bool {
    let file = HSTRING::from(target.as_os_str());
    // SAFETY: both strings live until the call returns; no window owns it.
    let code = unsafe { ShellExecuteW(None, w!("open"), &file, None, None, SW_SHOWNORMAL) };
    // ShellExecute returns a value above 32 when it started something.
    code.0 as isize > 32
}

/// The programs Windows lists as web browsers (the list its default-app
/// settings offer), as lower-case executable paths.
fn browsers() -> Vec<String> {
    use windows::Win32::System::Registry::{
        HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_READ, RRF_RT_REG_SZ, RegCloseKey, RegEnumKeyExW, RegGetValueW,
        RegOpenKeyExW,
    };
    use windows::core::PWSTR;
    let mut out = Vec::new();
    for root in [HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE] {
        let mut key = HKEY::default();
        // SAFETY: registry reads into local buffers; the key is closed below.
        unsafe {
            if RegOpenKeyExW(
                root,
                w!("SOFTWARE\\Clients\\StartMenuInternet"),
                Some(0),
                KEY_READ,
                &mut key,
            )
            .is_err()
            {
                continue;
            }
            for i in 0.. {
                let mut name = [0u16; 256];
                let mut len = name.len() as u32;
                if RegEnumKeyExW(key, i, Some(PWSTR(name.as_mut_ptr())), &mut len, None, None, None, None).is_err() {
                    break;
                }
                let sub = format!(
                    "{}\\shell\\open\\command",
                    String::from_utf16_lossy(&name[..len as usize])
                );
                let mut value = [0u16; 1024];
                let mut size = (value.len() * 2) as u32;
                let read = RegGetValueW(
                    key,
                    &HSTRING::from(sub),
                    None,
                    RRF_RT_REG_SZ,
                    None,
                    Some(value.as_mut_ptr().cast()),
                    Some(&mut size),
                );
                if read.is_ok() {
                    let command = String::from_utf16_lossy(&value[..(size as usize / 2).saturating_sub(1)]);
                    if let Some(exe) = launch::command_exe(&command) {
                        out.push(exe.to_lowercase());
                    }
                }
            }
            let _ = RegCloseKey(key);
        }
    }
    out
}

/// The browser in front, when the front window belongs to one: a web link
/// then opens there, in the browser the user is working in, not in the
/// default one.
/// Is this executable (full path, any case) a registered browser? The list
/// is read once per process: focus reads ask often.
pub(crate) fn is_browser(image: &str) -> bool {
    static BROWSERS: std::sync::OnceLock<Vec<String>> = std::sync::OnceLock::new();
    BROWSERS.get_or_init(browsers).contains(&image.to_lowercase())
}

fn front_browser() -> Option<String> {
    let pid = super::probe::pid_of(foreground());
    let image = super::probe::image_path(pid)?;
    browsers().contains(&image.to_lowercase()).then_some(image)
}

/// A folder Windows knows by this name (Downloads, Documents, Pictures, ...,
/// in this PC's own names), from the Known Folder list. The user's own
/// folder wins over a shared one of the same name.
fn known_folder(name: &str) -> Option<PathBuf> {
    use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance, CoTaskMemFree};
    use windows::Win32::UI::Shell::{IKnownFolderManager, KnownFolderManager};
    let profile = std::env::var_os("USERPROFILE").map(PathBuf::from);
    let mut found: Vec<PathBuf> = Vec::new();
    // SAFETY: COM calls on this thread (initialized by win::init); every
    // buffer the manager allocates is freed with CoTaskMemFree.
    unsafe {
        let manager: IKnownFolderManager = CoCreateInstance(&KnownFolderManager, None, CLSCTX_INPROC_SERVER).ok()?;
        let mut ids = std::ptr::null_mut();
        let mut count = 0u32;
        manager.GetFolderIds(&mut ids, &mut count).ok()?;
        for i in 0..count as usize {
            let Ok(folder) = manager.GetFolder(ids.add(i)) else {
                continue;
            };
            let Ok(raw) = folder.GetPath(0) else { continue }; // virtual folders have none
            let path = PathBuf::from(raw.to_string().unwrap_or_default());
            CoTaskMemFree(Some(raw.0 as *const _));
            let named = path
                .file_name()
                .is_some_and(|n| n.to_string_lossy().eq_ignore_ascii_case(name));
            if named && path.is_dir() {
                found.push(path);
            }
        }
        CoTaskMemFree(Some(ids as *const _));
    }
    found.sort_by_key(|p| !profile.as_ref().is_some_and(|home| p.starts_with(home)));
    found.into_iter().next()
}

/// Every app in the Start menu's "All apps" list as (name, AppUserModelID),
/// Microsoft Store apps included (they have no shortcut file): the shell's
/// Apps folder, which `Get-StartApps` also lists.
pub fn start_apps() -> Vec<(String, String)> {
    use windows::Win32::System::Com::{CoTaskMemFree, IBindCtx};
    use windows::Win32::UI::Shell::{
        BHID_EnumItems, FOLDERID_AppsFolder, IEnumShellItems, IShellItem, KF_FLAG_DEFAULT, SHGetKnownFolderItem,
        SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING,
    };
    let mut apps = Vec::new();
    // SAFETY: COM calls on this thread (initialized by win::init); each name
    // the shell allocates is freed with CoTaskMemFree.
    unsafe {
        let Ok(folder) = SHGetKnownFolderItem::<IShellItem>(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None) else {
            return apps;
        };
        let Ok(items) = folder.BindToHandler::<Option<&IBindCtx>, IEnumShellItems>(None, &BHID_EnumItems) else {
            return apps;
        };
        loop {
            let mut item = [None];
            let mut got = 0u32;
            if items.Next(&mut item, Some(&mut got)).is_err() || got == 0 {
                break;
            }
            let Some(item) = item[0].take() else { break };
            let text = |kind| {
                item.GetDisplayName(kind).ok().map(|raw| {
                    let s = raw.to_string().unwrap_or_default();
                    CoTaskMemFree(Some(raw.0 as *const _));
                    s
                })
            };
            if let (Some(name), Some(id)) = (text(SIGDN_NORMALDISPLAY), text(SIGDN_PARENTRELATIVEPARSING)) {
                apps.push((name, id));
            }
        }
    }
    apps
}

/// How long the Store app list is reused: listing it takes 4 to 13 s here
/// (277 entries), and apps are rarely installed mid-session.
const START_APPS_TTL: Duration = Duration::from_secs(600);

/// Store apps as (display name, AppUserModelID).
type StartApps = Vec<(String, String)>;

fn start_apps_cached() -> StartApps {
    use std::sync::Mutex;
    static CACHE: Mutex<Option<(Instant, StartApps)>> = Mutex::new(None);
    let mut cache = CACHE.lock().unwrap_or_else(|e| e.into_inner());
    if let Some((at, apps)) = cache.as_ref()
        && at.elapsed() < START_APPS_TTL
        && !apps.is_empty()
    {
        return apps.clone();
    }
    let apps = start_apps();
    *cache = Some((Instant::now(), apps.clone()));
    apps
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

/// An app that was already running can get the request (a new Notepad tab)
/// without being allowed to come to the front: after this, open brings its
/// top window forward itself.
const FORWARD_AFTER: Duration = Duration::from_millis(1200);

/// How long a window asked to the front gets before it is asked again.
const FORWARD_AGAIN: Duration = Duration::from_millis(300);

/// What was on screen before a launch: the front window and every window.
struct Before {
    front: HWND,
    windows: HashSet<isize>,
}

fn snapshot() -> Before {
    Before {
        front: foreground(),
        windows: super::probe::raw_windows().iter().map(|w| w.hwnd).collect(),
    }
}

/// A window Alt+Tab would list: unowned, activatable and titled (not a
/// flyout, tooltip or popup of the app).
fn app_window(hwnd: HWND) -> bool {
    // SAFETY: read-only queries on a window handle; a stale one reads as empty.
    unsafe {
        let unowned = GetWindow(hwnd, GW_OWNER).map_or(true, |o| o.0.is_null());
        let activatable = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32 & WS_EX_NOACTIVATE.0 == 0;
        unowned && activatable && GetWindowTextLengthW(hwnd) > 0
    }
}

fn shows_app(w: &RawWindow, app: &str) -> bool {
    w.visible
        && !w.cloaked
        && !w.tool
        && app_window(super::probe::hwnd(w.hwnd))
        && super::probe::image_path(w.pid)
            .and_then(|p| Some(Path::new(&p).file_stem()?.to_string_lossy().to_lowercase()))
            .is_some_and(|stem| stem.contains(app))
}

/// A window to the front (restored when minimized). Joins the foreground
/// thread's input state for the switch, as Windows only lets the
/// foreground's own queue hand the front over. Where that is refused too,
/// a mouse record that moves nothing, tagged as ours, makes this the process
/// that sent the last input, which may also set the front.
fn bring_forward(w: &RawWindow) {
    let hwnd = super::probe::hwnd(w.hwnd);
    // SAFETY: window calls on a handle just listed; attach and detach pair up
    // on this thread, and a closed window only makes the calls fail.
    unsafe {
        if w.iconic {
            let _ = ShowWindow(hwnd, SW_RESTORE);
        }
        let ours = GetCurrentThreadId();
        let theirs = GetWindowThreadProcessId(foreground(), None);
        let joined = theirs != 0 && theirs != ours && AttachThreadInput(ours, theirs, true).as_bool();
        let _ = SetForegroundWindow(hwnd);
        if joined {
            let _ = AttachThreadInput(ours, theirs, false);
        }
        if foreground() != hwnd {
            super::input::touch();
            let _ = SetForegroundWindow(hwnd);
        }
    }
}

/// The window in front now, for `give_back`.
pub fn front_window() -> isize {
    foreground().0 as isize
}

/// A box of ours has closed: the front goes back to the window that had it
/// before, where a line the user just approved is to run. Windows does so by
/// itself, a moment later or not at all. False: it did not come back in time.
pub fn give_back(window: isize) -> bool {
    let started = Instant::now();
    let mut asked: Option<Instant> = None;
    while started.elapsed() < GIVE_BACK {
        if foreground() == super::probe::hwnd(window) {
            return true;
        }
        if started.elapsed() >= GIVE_BACK_ITSELF && asked.is_none_or(|t| t.elapsed() >= FORWARD_AGAIN) {
            let windows = super::probe::raw_windows();
            let Some(w) = windows.iter().find(|w| w.hwnd == window) else {
                return false; // closed meanwhile
            };
            bring_forward(w);
            asked = Some(Instant::now());
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    false
}

fn window_title(hwnd: HWND) -> String {
    let mut buf = [0u16; 512];
    // SAFETY: the buffer outlives the call, which writes at most its length.
    let n = unsafe { GetWindowTextW(hwnd, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// No installed app has this name: switch to an open window whose title
/// names it (`launch::window_for`), and wait until it is in front and
/// answering. Titles stay in the client; the brain gets the image name (and,
/// with its elements, the title of the window in front).
fn switch_to(app: &str, ends: Ends) -> Option<Result<Opened, String>> {
    let windows: Vec<RawWindow> = super::probe::raw_windows()
        .into_iter()
        .filter(|w| w.visible && !w.cloaked && !w.tool && app_window(super::probe::hwnd(w.hwnd)))
        .collect();
    let titles: Vec<String> = windows
        .iter()
        .map(|w| window_title(super::probe::hwnd(w.hwnd)))
        .collect();
    let w = &windows[launch::window_for(app, &titles)?];
    Some(activate(w, "window", ends))
}

/// An installed app that already shows a window: its topmost one comes
/// forward (restored when minimized) instead of a second instance starting
/// (`launch::same_app`). Folders and links never come here.
fn existing_window(app: &str, ends: Ends) -> Option<Result<Opened, String>> {
    let w = super::probe::raw_windows().into_iter().find(|w| {
        w.visible
            && !w.cloaked
            && !w.tool
            && app_window(super::probe::hwnd(w.hwnd))
            && super::probe::image_path(w.pid)
                .and_then(|p| Some(Path::new(&p).file_stem()?.to_string_lossy().into_owned()))
                .is_some_and(|stem| launch::same_app(app, &stem))
    })?;
    Some(activate(&w, "existing_window", ends))
}

/// Bring `w` to the front and wait until it is there and answering.
fn activate(w: &RawWindow, via: &'static str, ends: Ends) -> Result<Opened, String> {
    let hwnd = super::probe::hwnd(w.hwnd);
    let started = Instant::now();
    let mut asked = Instant::now() - Duration::from_secs(1);
    let ready = loop {
        if foreground() == hwnd && answers(hwnd) {
            break true;
        }
        if started.elapsed() >= READY_LIMIT {
            break false;
        }
        ends()?;
        if asked.elapsed() >= FORWARD_AGAIN {
            bring_forward(w);
            asked = Instant::now();
        }
        std::thread::sleep(Duration::from_millis(25));
    };
    Ok(Opened {
        via,
        ready,
        app: image_stem(hwnd),
    })
}

/// How long the front may take to come back after a box of ours, and how long
/// Windows gets to do it by itself.
const GIVE_BACK: Duration = Duration::from_millis(800);
const GIVE_BACK_ITSELF: Duration = Duration::from_millis(40);
/// How long an app already in front gets to open the request in its own window.
const SAME_WINDOW_GRACE: Duration = Duration::from_millis(400);

/// Wait for a new foreground window (of `app` when known) that answers
/// messages: the app is ready for keys and clicks. Returns its image name.
/// A new window of the app that Windows keeps behind (its foreground lock)
/// is brought forward as soon as it appears, and again until it is there. An
/// app already running that opens the request in its own window (a new
/// Notepad tab) counts once it is in front: after SAME_WINDOW_GRACE when it
/// already was, else its top window is brought forward after FORWARD_AFTER.
fn wait_ready(before: &Before, app: Option<&str>, ends: Ends) -> Result<Option<String>, String> {
    let started = Instant::now();
    let deadline = started + READY_LIMIT;
    let mut asked: Option<Instant> = None;
    while Instant::now() < deadline {
        let now = foreground();
        let windows = super::probe::raw_windows();
        let fresh = app.and_then(|want| {
            windows
                .iter()
                .find(|w| !before.windows.contains(&w.hwnd) && shows_app(w, want))
        });
        // An old window counts only when the app opened nothing new (it
        // reused its window) and the grace has passed.
        let old = before.windows.contains(&(now.0 as isize));
        let settled = fresh.is_none() && started.elapsed() >= SAME_WINDOW_GRACE;
        let candidate = match app {
            Some(_) => !old || settled,
            None => now != before.front,
        };
        if !now.0.is_null() && candidate {
            let stem = image_stem(now);
            let ours = match (app, &stem) {
                (Some(want), Some(got)) => got.to_lowercase().contains(want),
                _ => true,
            };
            if ours && answers(now) {
                return Ok(stem);
            }
        }
        if let Some(want) = app
            && asked.is_none_or(|t| t.elapsed() >= FORWARD_AGAIN)
        {
            let old = || windows.iter().find(|w| shows_app(w, want));
            let late = started.elapsed() >= FORWARD_AFTER;
            if let Some(w) = fresh.or_else(|| late.then(old).flatten())
                && w.hwnd != now.0 as isize
            {
                bring_forward(w);
                asked = Some(Instant::now());
            }
        }
        ends()?;
        std::thread::sleep(Duration::from_millis(25));
    }
    Ok(None)
}

/// The name File Explorer shows for a folder, in this PC's language.
fn display_name(folder: &Path) -> Option<String> {
    use windows::Win32::System::Com::CoTaskMemFree;
    use windows::Win32::UI::Shell::{IShellItem, SHCreateItemFromParsingName, SIGDN_NORMALDISPLAY};
    // SAFETY: COM calls on this thread (initialized by win::init); the name
    // the shell allocates is copied, then freed.
    unsafe {
        let item: IShellItem = SHCreateItemFromParsingName(&HSTRING::from(folder.as_os_str()), None).ok()?;
        let raw = item.GetDisplayName(SIGDN_NORMALDISPLAY).ok()?;
        let name = raw.to_string().ok();
        CoTaskMemFree(Some(raw.0 as *const _));
        name
    }
}

/// How long File Explorer gets to go to the folder once its window is there.
const FOLDER_LIMIT: Duration = Duration::from_secs(4);

/// File Explorer shows its window, titled with its own name, before it has
/// gone to the folder: keys or clicks sent then would miss. Wait until the
/// title names the folder. Not an error when it never does (the user can
/// have titles switched to something else): the window itself is ready.
fn wait_for_folder(folder: &Path, ends: Ends) -> Result<(), String> {
    let leaf = folder.file_name().map(|n| n.to_string_lossy().into_owned());
    let names: Vec<String> = [display_name(folder), leaf]
        .into_iter()
        .flatten()
        .map(|n| n.to_lowercase())
        .collect();
    let started = Instant::now();
    while started.elapsed() < FOLDER_LIMIT {
        let title = window_title(foreground()).to_lowercase();
        if names.iter().any(|n| title.contains(n)) {
            break;
        }
        ends()?;
        std::thread::sleep(Duration::from_millis(25));
    }
    Ok(())
}

/// The window answers messages (not hung), waiting at most a second.
fn answers(hwnd: HWND) -> bool {
    let mut answer = 0usize;
    // SAFETY: a no-op message with a timeout: a hung window just times out.
    unsafe {
        SendMessageTimeoutW(
            hwnd,
            WM_NULL,
            WPARAM(0),
            LPARAM(0),
            SMTO_ABORTIFHUNG,
            1000,
            Some(&mut answer),
        )
    }
    .0 != 0
}

/// Err once the wait for a window is to end: the user touched the keyboard
/// or a mouse button, the hooks that would show it are lost, or the brain
/// stopped the task. The app itself goes on starting.
type Ends<'a> = &'a dyn Fn() -> Result<(), String>;

/// Opens an app by name or a link, then waits (up to READY_LIMIT) until its
/// window is in front and answering.
pub fn open(name: &str) -> Result<Opened, String> {
    open_unless(name, &|| false)
}

/// `open`, whose wait also ends when `halted` (the brain's stop) or on the
/// user's own input: it never holds up a stop or a takeover.
pub fn open_unless(name: &str, halted: &dyn Fn() -> bool) -> Result<Opened, String> {
    let input = super::monitor::user_input_count();
    let ends: Ends = &|| match super::monitor::user_input_count() {
        u64::MAX if input != u64::MAX => Err("interrupted: the input hooks are lost".into()),
        n if n != input => Err("interrupted: user input while the app was opening".into()),
        _ if halted() => Err("interrupted: the task was stopped".into()),
        _ => Ok(()),
    };
    let before = snapshot();
    match launch::parse(name)? {
        Launch::Link(url) => {
            let web = url.starts_with("http://") || url.starts_with("https://");
            if let Some(browser) = front_browser().filter(|_| web) {
                let exe = HSTRING::from(browser.as_str());
                let link = HSTRING::from(url.as_str());
                // SAFETY: both strings live until the call returns; no window owns it.
                let code = unsafe { ShellExecuteW(None, w!("open"), &exe, &link, None, SW_SHOWNORMAL) };
                if code.0 as isize <= 32 {
                    return Err(format!("could not open {url}"));
                }
                let stem = Path::new(&browser)
                    .file_stem()
                    .map(|s| s.to_string_lossy().to_lowercase());
                let app = wait_ready(&before, stem.as_deref(), ends)?;
                return Ok(Opened {
                    via: "front_browser",
                    ready: app.is_some(),
                    app,
                });
            }
            if !shell_open(Path::new(&url)) {
                return Err(format!("could not open {url}"));
            }
            let app = wait_ready(&before, None, ends)?;
            Ok(Opened {
                via: "shell",
                ready: app.is_some(),
                app,
            })
        }
        Launch::App(app) => {
            if let Some(folder) = known_folder(&app) {
                if !shell_open(&folder) {
                    return Err(format!("could not open the {app} folder"));
                }
                let shown = wait_ready(&before, Some("explorer"), ends)?;
                if shown.is_some() {
                    wait_for_folder(&folder, ends)?;
                }
                return Ok(Opened {
                    via: "known_folder",
                    ready: shown.is_some(),
                    app: shown,
                });
            }
            if let Some(window) = existing_window(&app, ends) {
                return window;
            }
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
                if let Some(best) = launch::best_shortcut(&app, &stems) {
                    let link = &found[stems.iter().position(|s| s == best).unwrap_or(0)];
                    if !shell_open(link) {
                        return Err(format!("could not start {app}"));
                    }
                    "start_menu"
                } else if let Some(window) = switch_to(&app, ends) {
                    // An open window with that name (a web app, a document, a
                    // Store app already running): milliseconds, where the
                    // Store app list below takes seconds.
                    return window;
                } else {
                    // Store apps (ChatGPT, Spotify, Calculator ...) have no
                    // shortcut file: start them by their AppUserModelID.
                    let apps = start_apps_cached();
                    let names: Vec<String> = apps.iter().map(|(n, _)| n.clone()).collect();
                    let best = launch::best_shortcut(&app, &names).ok_or_else(|| format!("{app} is not installed"))?;
                    let id = &apps[names.iter().position(|n| n == best).unwrap_or(0)].1;
                    if !shell_open(Path::new(&format!("shell:AppsFolder\\{id}"))) {
                        return Err(format!("could not start {app}"));
                    }
                    "start_apps"
                }
            };
            // A shortcut can start an exe of any name: any new front window counts.
            let known = (via == "shell").then_some(app.as_str());
            let shown = wait_ready(&before, known, ends)?;
            Ok(Opened {
                via,
                ready: shown.is_some(),
                app: shown,
            })
        }
    }
}

#[cfg(test)]
mod e2e {
    /// Opt-in (reads this PC's registry): GLIDEPATH_WINDOWS_E2E=1.
    #[test]
    fn the_registered_browsers_are_found() {
        if std::env::var("GLIDEPATH_WINDOWS_E2E").as_deref() != Ok("1") {
            return;
        }
        let found = super::browsers();
        println!("{found:?}");
        assert!(found.iter().any(|b| b.ends_with("msedge.exe")), "{found:?}");
        assert!(found.iter().all(|b| b.ends_with(".exe")), "{found:?}");
    }
}
