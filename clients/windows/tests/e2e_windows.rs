//! End to end on a real Windows desktop (the windows-latest runner): the real
//! backends against the Win32 fixture app and the real brain with a scripted
//! fake model. Private mode, background mode: the client reads the fixture's
//! UI Automation tree, the scripted planner types into the Name field and
//! presses the button by element number, and the fixture reports the press.
//! Also: a full-screen frame, and the hooks seeing Esc twice.
//!
//! These inject input and capture the screen, so they only run when
//! GLIDEPATH_WINDOWS_E2E=1 (CI sets it) and GLIDEPATH_PYTHON points at a Python
//! with the brain installed. Elsewhere they return at once.
#![cfg(windows)]

use std::cell::RefCell;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::rc::Rc;
use std::sync::mpsc::{Receiver, channel};
use std::time::{Duration, Instant};

use glidepath_client_core::backend::{Accessibility, AxAction, Capture, Frame};
use glidepath_client_core::privacy::{self, AxNode, CapturePlan, CaptureScope, TargetBinding, WindowInfo};
use glidepath_client_core::protocol::{AxElement, BrainEvent, DisplayInfo, Mode};
use glidepath_client_core::safety::{Decision, InputArbiter};
use glidepath_client_core::transport::WsTransport;
use glidepath_client_core::{Client, ClientConfig};
use glidepath_windows::{CLIENT_NAME, win};

const SECRET: &str = "fixture-secret-7f3a";

fn enabled() -> bool {
    if std::env::var("GLIDEPATH_WINDOWS_E2E").as_deref() != Ok("1") {
        eprintln!("skipped: set GLIDEPATH_WINDOWS_E2E=1 on a Windows desktop you can give to the test");
        return false;
    }
    true
}

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

struct Proc(Child);

impl Drop for Proc {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn lines(child: &mut Child) -> Receiver<String> {
    let (tx, rx) = channel();
    let out = child.stdout.take().unwrap();
    std::thread::spawn(move || {
        for line in BufReader::new(out).lines().map_while(Result::ok) {
            if tx.send(line).is_err() {
                break;
            }
        }
    });
    rx
}

/// The real brain with the scripted fake model, reading its replies from `script`.
fn brain(script: &PathBuf) -> Option<(Proc, String)> {
    let Ok(python) = std::env::var("GLIDEPATH_PYTHON") else {
        eprintln!("skipped: set GLIDEPATH_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = repo();
    let data = root.join(".scratch").join("fake-brain-windows");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients").join("scripts").join("fake_brain.py"))
        .args(["--provider", "fake:scripted", "--data-dir"])
        .arg(&data)
        .current_dir(&root)
        .env("GLIDEPATH_FAKE_SCRIPT_FILE", script)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let rx = lines(&mut child);
    let line = rx
        .recv_timeout(Duration::from_secs(30))
        .expect("fake brain printed no port");
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"))
        .to_string();
    Some((Proc(child), format!("ws://127.0.0.1:{port}/v1/session")))
}

struct Fixture {
    _proc: Proc,
    pid: u32,
    out: Receiver<String>,
}

fn fixture() -> Fixture {
    fixture_titled("Glidepath Fixture")
}

fn fixture_titled(title: &str) -> Fixture {
    let mut child = Command::new(env!("CARGO_BIN_EXE_glidepath-fixture"))
        .env("GLIDEPATH_FIXTURE_TITLE", title)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("start the fixture");
    let out = lines(&mut child);
    let ready = out.recv_timeout(Duration::from_secs(10)).expect("fixture not ready");
    let pid = ready
        .strip_prefix("ready pid=")
        .and_then(|p| p.parse().ok())
        .unwrap_or_else(|| panic!("{ready:?}"));
    Fixture {
        _proc: Proc(child),
        pid,
        out,
    }
}

/// Records every tree the real backend returns.
struct RecordingAx {
    inner: Box<dyn Accessibility>,
    trees: Rc<RefCell<Vec<Vec<AxNode>>>>,
    reads: Rc<RefCell<Vec<TargetBinding>>>,
}

impl Accessibility for RecordingAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        let t = self.inner.tree(target, region, frame)?;
        self.trees.borrow_mut().push(t.clone());
        Ok(t)
    }
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        self.inner.act(target, element, action)
    }
}

/// Owner, width and height of one captured frame.
type FrameRecord = (Option<TargetBinding>, u32, u32);

/// Records the owner and size of every frame.
struct RecordingCapture {
    inner: Box<dyn Capture>,
    frames: Rc<RefCell<Vec<FrameRecord>>>,
}

impl Capture for RecordingCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        self.inner.displays()
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        self.inner.display_bounds(display)
    }
    fn windows(&self) -> Vec<WindowInfo> {
        self.inner.windows()
    }
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let f = self.inner.grab(display, plan)?;
        assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8], "a JPEG");
        self.frames.borrow_mut().push((f.owner, f.width, f.height));
        Ok(f)
    }
}

fn values(nodes: &[AxNode], out: &mut Vec<String>) {
    for n in nodes {
        out.extend(n.value.clone());
        out.extend(n.title.clone());
        out.extend(n.label.clone());
        values(&n.children, out);
    }
}

#[test]
fn private_background_session_types_and_presses_through_ui_automation() {
    if !enabled() {
        return;
    }
    let script = repo().join(".scratch").join("windows-e2e-script.txt");
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(&script, "done \"nothing yet\"\n").unwrap();
    let Some((_brain, url)) = brain(&script) else { return };
    win::init().unwrap();
    let fx = fixture();

    let deadline = Instant::now() + Duration::from_secs(10);
    let target = loop {
        match win::find_target("glidepath-fixture") {
            Ok(t) => break t,
            Err(e) if Instant::now() > deadline => panic!("{e}"),
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    assert_eq!(target.pid, fx.pid);

    // A Background session: focus-stealing UIA actions are refused (#747);
    // typing (SetValue) and pressing (Invoke) still run.
    let mut b = win::backends(Some(target), true).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let reads = Rc::new(RefCell::new(Vec::new()));
    let frames = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx {
        inner: b.ax,
        trees: trees.clone(),
        reads: reads.clone(),
    });
    b.capture = Box::new(RecordingCapture {
        inner: b.capture,
        frames: frames.clone(),
    });

    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: target,
        name: "glidepath-fixture".into(),
    };
    assert_eq!(cfg.platform.as_deref(), Some("windows"));
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, b);
    c.start(Duration::from_secs(10)).unwrap();
    assert!(c.capture_once().unwrap(), "first Private-mode frame: {:?}", c.log);

    // Number the elements exactly as the client did, then script the planner.
    let (owner, w, h) = *frames.borrow().last().unwrap();
    assert_eq!(owner, Some(target), "Private-mode frames come from the target only");
    let tree = trees.borrow().last().unwrap().clone();
    let (table, _) = privacy::element_table(&tree, target, [w, h]);
    let field = table
        .iter()
        .find(|e| e.role == "field")
        .unwrap_or_else(|| panic!("no field in {table:?}"));
    let button = table
        .iter()
        .find(|e| e.title.as_deref() == Some("Press me"))
        .unwrap_or_else(|| panic!("no button in {table:?}"));
    assert_eq!(
        table.iter().filter(|e| e.role == "field").count(),
        1,
        "the password field is never listed: {table:?}"
    );
    std::fs::write(
        &script,
        format!(
            "type #{} \"hello from glidepath\"\npress #{}\ndone \"typed and pressed\"\n",
            field.n.unwrap(),
            button.n.unwrap()
        ),
    )
    .unwrap();

    // Pressing the button submits what this task typed: the brain asks
    // first. Approve that exact press only, and nothing else.
    let asked = Rc::new(RefCell::new(Vec::<String>::new()));
    let seen = asked.clone();
    c.confirmation = Some(Box::new(move |r| {
        seen.borrow_mut().push(r.summary.clone());
        r.summary.contains("(button \"Press me\")") && r.summary.contains("\"hello from glidepath\"")
    }));
    c.send_text("fill in the name and press the button").unwrap();
    let deadline = Instant::now() + Duration::from_secs(40);
    let mut last = Instant::now();
    loop {
        assert!(
            Instant::now() < deadline,
            "task did not finish: {:?} {:?}",
            c.results,
            c.log
        );
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            break;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    let via: Vec<String> = c
        .results
        .iter()
        .map(|r| r.observed.as_ref().map(|o| o["via"].to_string()).unwrap_or_default())
        .collect();
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    assert!(via.iter().any(|v| v.contains("ax-value")), "{via:?}");
    assert!(via.iter().any(|v| v.contains("ax-press")), "{via:?}");
    let pressed = fx
        .out
        .recv_timeout(Duration::from_secs(5))
        .expect("the fixture saw no press");
    assert_eq!(pressed, "pressed name=hello from glidepath");
    assert_eq!(
        asked.borrow().len(),
        1,
        "the submit was confirmed once: {:?}",
        asked.borrow()
    );

    // Privacy: the secret never left the client, nothing else was read.
    let mut seen = Vec::new();
    for t in trees.borrow().iter() {
        values(t, &mut seen);
    }
    assert!(
        !seen.iter().any(|v| v.contains(SECRET)),
        "the password field was read: {seen:?}"
    );
    assert!(reads.borrow().iter().all(|r| *r == target));
    assert!(frames.borrow().iter().all(|(o, _, _)| *o == Some(target)));
}

#[test]
fn full_screen_capture_sends_the_primary_display() {
    if !enabled() {
        return;
    }
    // Each step is logged first, so a crash in native code names its call.
    eprintln!("capture e2e: backends");
    win::init().unwrap();
    let mut b = win::backends(None, false).unwrap();
    let bounds = b.capture.display_bounds(1).unwrap();
    eprintln!("capture e2e: display 1 is {bounds:?}, grabbing");
    let plan = privacy::plan_capture(&CaptureScope::FullScreen { display: 1 }, bounds, &[]).unwrap();
    let f = b.capture.grab(1, &plan).unwrap();
    eprintln!("capture e2e: frame {}x{}", f.width, f.height);
    assert_eq!(&f.jpeg[..2], &[0xFF, 0xD8]);
    assert_eq!(f.owner, None);
    assert!(f.width as f64 <= bounds[2] && f.width <= 1920 && f.height > 0);
}

#[test]
fn a_new_window_taking_focus_moves_the_focus_event_count() {
    if !enabled() {
        return;
    }
    let _monitor = win::monitor::Monitor::start().unwrap();
    let before = win::monitor::focus_event_count().expect("the focus WinEvent hooks are installed");
    let _fx = fixture();
    let until = Instant::now() + Duration::from_secs(3);
    while win::monitor::focus_event_count().unwrap() == before {
        assert!(Instant::now() < until, "no focus WinEvent when the fixture took focus");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn a_window_that_appears_and_closes_moves_the_window_event_count() {
    if !enabled() {
        return;
    }
    let _monitor = win::monitor::Monitor::start().unwrap();
    win::monitor::ignore_windows_of(&[std::process::id()]);
    let count = || win::monitor::window_event_count().expect("the window WinEvent hooks are installed");
    let changed_after = |before: u64, t: Instant, what: &str| {
        while count() == before {
            assert!(t.elapsed() < Duration::from_secs(3), "no window WinEvent when {what}");
            std::thread::sleep(Duration::from_millis(5));
        }
        t.elapsed().as_millis()
    };
    let (before, t) = (count(), Instant::now());
    let fx = fixture();
    println!(
        "window event {} ms after the fixture started",
        changed_after(before, t, "it opened")
    );
    let (before, t) = (count(), Instant::now());
    drop(fx);
    println!(
        "window event {} ms after the fixture was closed",
        changed_after(before, t, "it closed")
    );
}

#[test]
fn the_hooks_see_the_users_escape_twice_and_ignore_the_agents() {
    if !enabled() {
        return;
    }
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VK_ESCAPE,
    };
    let monitor = win::monitor::Monitor::start().unwrap();
    let esc = |extra: usize| {
        let key = |flags| INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VK_ESCAPE,
                    wScan: 0,
                    dwFlags: flags,
                    time: 0,
                    dwExtraInfo: extra,
                },
            },
        };
        let inputs = [key(KEYBD_EVENT_FLAGS(0)), key(KEYEVENTF_KEYUP)];
        // SAFETY: two initialized keyboard records.
        unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) };
        std::thread::sleep(Duration::from_millis(50));
    };
    // The agent's own Esc (tagged) twice: ignored.
    esc(glidepath_windows::keys::EXTRA_INFO);
    esc(glidepath_windows::keys::EXTRA_INFO);
    std::thread::sleep(Duration::from_millis(200));
    let mut a = InputArbiter::new();
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(!decisions.is_empty(), "the hooks saw nothing");
    assert!(decisions.iter().all(|d| *d == Decision::Ignore), "{decisions:?}");
    // The same keys untagged (as if the user pressed them): Esc twice stops everything.
    esc(0);
    esc(0);
    std::thread::sleep(Duration::from_millis(200));
    let decisions: Vec<Decision> = monitor.drain().into_iter().map(|e| a.observe(e, true)).collect();
    assert!(decisions.contains(&Decision::KillAll), "{decisions:?}");
}

/// Exercise the input backend independently of the interactive consent UI.
#[test]
fn drive_holds_are_tracked_released_and_kept_on_the_target() {
    if !enabled() {
        return;
    }
    use glidepath_client_core::plan::PlannedEvent;
    use windows::Win32::UI::Input::KeyboardAndMouse::GetAsyncKeyState;
    win::init().unwrap();
    let fx = fixture();
    let deadline = Instant::now() + Duration::from_secs(10);
    let target = loop {
        match win::find_target("glidepath-fixture") {
            Ok(t) => break t,
            Err(e) if Instant::now() > deadline => panic!("{e}"),
            Err(_) => std::thread::sleep(Duration::from_millis(100)),
        }
    };
    assert_eq!(target.pid, fx.pid);
    use glidepath_client_core::backend::Input;
    let mut input = win::input::WinInput::default();
    // SAFETY: reads key state only.
    let lshift_down = || unsafe { GetAsyncKeyState(0xA0) } < 0;

    // Full screen drive: hold shift, then a second post is not blocked by
    // the agent's own shift (the modifier guard leaves it out).
    let hold = [PlannedEvent::KeyDown { key: "shift".into() }];
    assert_eq!(input.post(&hold, Mode::Drive, None).unwrap(), "hid-events");
    assert!(lshift_down());
    assert_eq!(input.held(), ["shift"]);
    assert!(
        input.post(&[PlannedEvent::Sleep { ms: 1 }], Mode::Drive, None).is_ok(),
        "own hold is not the user's"
    );
    // Esc twice, takeover and exit all go through release_all.
    assert_eq!(input.release_all().unwrap(), ["shift"]);
    assert!(!lshift_down(), "shift is up again");
    assert!(input.held().is_empty());

    // Private mode drive: a point far outside the fixture's window is refused
    // before anything is sent (the fixture sits at 120,120, 440x200).
    let away = [
        PlannedEvent::MouseMove { x: 5.0, y: 5.0 },
        PlannedEvent::MouseDown {
            button: glidepath_client_core::lines::Button::Left,
        },
    ];
    assert!(
        input
            .post(&away, Mode::Drive, Some(target))
            .unwrap_err()
            .contains("off_target_window")
    );
    assert!(input.held().is_empty(), "nothing went down");
}

#[test]
fn drive_fixture_click_type_click() {
    if !enabled() {
        return;
    }
    use glidepath_client_core::{lines, plan};
    win::init().unwrap();
    let fx = fixture();
    let target = win::find_target("glidepath-fixture").unwrap();
    assert_eq!(target.pid, fx.pid);
    use glidepath_client_core::backend::Input;
    let mut input = win::input::WinInput::default();
    let (_, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == target && w.on_screen)
        .expect("fixture window");
    let map = plan::Mapping {
        region: window.rect,
        frame: [440, 200],
    };
    let _monitor = win::monitor::Monitor::start().unwrap();
    for line in ["click 164 24", "type \"Windows Drive 42\"", "click 160 128"] {
        let events = plan::plan(&lines::parse(line).unwrap(), &map).unwrap();
        assert_eq!(input.post(&events, Mode::Drive, Some(target)).unwrap(), "hid-events");
        std::thread::sleep(Duration::from_millis(150));
    }
    assert_eq!(
        fx.out.recv_timeout(Duration::from_secs(3)).unwrap(),
        "pressed name=Windows Drive 42"
    );
    assert!(input.held().is_empty());
}

/// Two tasks that click one place in a row (a correction does that) make two
/// clicks. Without `apart` Windows pairs them: the same two clicks select the
/// word, and what is typed next replaces it. On a file they open it.
#[test]
fn two_clicks_on_one_spot_are_no_double_click() {
    if !enabled() {
        return;
    }
    use glidepath_client_core::backend::Input;
    use glidepath_client_core::{lines, plan};
    win::init().unwrap();
    let fx = fixture();
    let target = win::find_target("glidepath-fixture").unwrap();
    assert_eq!(target.pid, fx.pid);
    let (_, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == target && w.on_screen)
        .expect("fixture window");
    let map = plan::Mapping {
        region: window.rect,
        frame: [440, 200],
    };
    let _monitor = win::monitor::Monitor::start().unwrap();
    let mut input = win::input::WinInput::default();
    let mut run = |line: &str, apart: bool| {
        if apart {
            let (x, y) = map.to_global(164, 24).unwrap();
            input.apart(x, y).unwrap();
        }
        let events = plan::plan(&lines::parse(line).unwrap(), &map).unwrap();
        input.post(&events, Mode::Drive, Some(target)).unwrap();
    };
    const WORD: &str = "abcdefghijklmnopqrstuvwxyz0123456789";
    let mut typed_after_two_clicks = |apart: bool| {
        run("click 164 24", false);
        run(&format!("type \"{WORD}\""), false);
        std::thread::sleep(Duration::from_millis(900));
        run("click 164 24", false);
        run("click 164 24", apart);
        std::thread::sleep(Duration::from_millis(150));
        run("type \"+\"", false);
        std::thread::sleep(Duration::from_millis(150));
        run("click 160 128", false);
        let said = fx.out.recv_timeout(Duration::from_secs(3)).unwrap();
        std::thread::sleep(Duration::from_millis(900));
        said
    };
    assert_eq!(typed_after_two_clicks(false), "pressed name=+", "Windows pairs them");
    let said = typed_after_two_clicks(true);
    assert_eq!(
        said.len(),
        "pressed name=".len() + 1 + WORD.len() + 1,
        "nothing was replaced: {said:?}"
    );
}

/// `open "Notepad"` in Take over starts Notepad through the Windows shell, by
/// name only, or brings an open Notepad forward; a path or command line is
/// refused before anything starts.
#[test]
fn open_starts_an_app_by_name_and_refuses_command_lines() {
    if !enabled() {
        return;
    }
    let count = || {
        let out = std::process::Command::new("tasklist")
            .args(["/FI", "IMAGENAME eq notepad.exe", "/NH"])
            .output()
            .expect("tasklist");
        String::from_utf8_lossy(&out.stdout)
            .to_lowercase()
            .matches("notepad.exe")
            .count()
    };
    let before = count();
    assert!(glidepath_windows::win::launch::open(r"C:\Windows\System32\cmd.exe").is_err());
    assert!(glidepath_windows::win::launch::open("cmd /c echo hi").is_err());
    assert_eq!(count(), before, "nothing started for refused names");
    let opened = glidepath_windows::win::launch::open("Notepad").unwrap();
    assert!(opened.ready, "Notepad came to the front and answers: {opened:?}");
    if before == 0 {
        assert_eq!(opened.via, "shell");
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        while count() <= before && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(200));
        }
        assert!(count() > before, "Notepad started");
    }
    // A second open brings that window forward instead of starting another Notepad.
    let started = count();
    let again = glidepath_windows::win::launch::open("Notepad").unwrap();
    assert_eq!(again.via, "existing_window", "{again:?}");
    assert!(again.ready);
    std::thread::sleep(std::time::Duration::from_millis(500));
    assert_eq!(count(), started, "no second Notepad");
    let _ = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-Command",
            "Get-Process notepad | Sort-Object StartTime | Select-Object -Last 1 | Stop-Process",
        ])
        .status();
}

/// Gives the fixture keyboard focus, as the user's last click would. Windows
/// lets a background process take focus only sometimes, so when asking is not
/// enough this clicks the window's title bar for real.
/// On a busy desktop (a CI runner's console, an app a test before this one
/// started) another window can take the front right after: this asks again
/// until the fixture has kept it for a moment.
fn bring_to_front(target: TargetBinding) {
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut kept = 0;
    while kept < 3 && Instant::now() < deadline {
        if focused() == Some(target) {
            kept += 1;
            std::thread::sleep(Duration::from_millis(150));
        } else {
            kept = 0;
            ask_for_front(target);
        }
    }
}

fn ask_for_front(target: TargetBinding) {
    use glidepath_client_core::backend::Input;
    use glidepath_client_core::{lines, plan};
    use windows::Win32::UI::WindowsAndMessaging::{SW_RESTORE, SetForegroundWindow, ShowWindow};
    let (raw, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == target && w.on_screen)
        .expect("fixture window");
    // SAFETY: plain window calls on a window of a process this test started.
    unsafe {
        let _ = ShowWindow(win::probe::hwnd(raw), SW_RESTORE);
        let _ = SetForegroundWindow(win::probe::hwnd(raw));
    }
    std::thread::sleep(Duration::from_millis(300));
    if focused() != Some(target) {
        let map = plan::Mapping {
            region: window.rect,
            frame: [window.rect[2] as u32, window.rect[3] as u32],
        };
        let title_bar = format!("click {} 12", (window.rect[2] / 2.0) as i64);
        let events = plan::plan(&lines::parse(&title_bar).unwrap(), &map).unwrap();
        // Windows can refuse synthetic input (a key the user holds, a UAC
        // prompt); the frontmost check that follows then says what is wrong.
        if let Err(e) = win::input::WinInput::default().post(&events, Mode::Drive, Some(target)) {
            eprintln!("could not click the fixture's title bar: {e}");
        }
        std::thread::sleep(Duration::from_millis(400));
    }
}

fn focused() -> Option<TargetBinding> {
    // SAFETY: reads the current foreground window handle; no ownership taken.
    let hwnd = unsafe { windows::Win32::UI::WindowsAndMessaging::GetForegroundWindow() };
    if hwnd.0.is_null() {
        return None;
    }
    let (pid, _) = win::probe::owner_of(hwnd);
    Some(TargetBinding {
        pid,
        start_time: win::probe::start_time(pid)?,
    })
}

/// What is on screen, topmost first, for a failure message.
fn on_screen() -> String {
    win::probe::windows()
        .into_iter()
        .filter(|(_, w)| w.on_screen)
        .map(|(_, w)| {
            let image = win::probe::image_path(w.owner.pid).unwrap_or_default();
            format!(
                "{} {} {:?}",
                w.owner.pid,
                image.rsplit('\\').next().unwrap_or(""),
                w.rect
            )
        })
        .collect::<Vec<_>>()
        .join("; ")
}

fn frontmost_now(skip: &[u32]) -> Option<TargetBinding> {
    let screen = win::backends(None, false).unwrap();
    let bounds = screen.capture.display_bounds(1).unwrap();
    privacy::frontmost(&screen.capture.windows(), bounds, skip, screen.capture.foreground())
}

/// Whole screen, the real brain, Preview: each frame carries the frontmost
/// app's table (the fixture, never this test's own windows), the brain takes
/// it, and its element line comes back numbered against that table.
#[test]
fn whole_screen_preview_sends_the_frontmost_apps_table_to_the_brain() {
    if !enabled() {
        return;
    }
    let script = repo().join(".scratch").join("windows-e2e-screen-script.txt");
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(&script, "done \"nothing yet\"\n").unwrap();
    let Some((_brain, url)) = brain(&script) else { return };
    win::init().unwrap();
    // Before the fixture starts: it lives in this test's build folder, so
    // afterwards it would count as one of the client's own windows.
    let skip = win::own_processes();
    let _fx = fixture();
    let target = win::find_target("glidepath-fixture").unwrap();
    bring_to_front(target);
    assert_eq!(
        frontmost_now(&skip),
        Some(target),
        "the fixture must be the frontmost window for this test; in front {:?}, on screen: {}",
        focused(),
        on_screen()
    );

    let mut b = win::backends(None, false).unwrap();
    let trees = Rc::new(RefCell::new(Vec::new()));
    let reads = Rc::new(RefCell::new(Vec::new()));
    b.ax = Box::new(RecordingAx {
        inner: b.ax,
        trees: trees.clone(),
        reads: reads.clone(),
    });
    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.screen_elements = true;
    cfg.skip_pids = skip;
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, b);
    c.start(Duration::from_secs(10)).unwrap();
    assert!(c.capture_once().unwrap(), "{:?}", c.log);
    assert_eq!(*reads.borrow(), vec![target], "only the frontmost app was read");

    // Number as the client did. The fixture is on screen, so every control's
    // centre is inside the frame and the frame size does not change the order.
    let tree = trees.borrow().last().unwrap().clone();
    let frames = privacy::element_table(&tree, target, [u32::MAX, u32::MAX]).0;
    let button = frames
        .iter()
        .find(|e| e.title.as_deref() == Some("Press me"))
        .unwrap_or_else(|| panic!("no button in {frames:?}"));
    assert!(!frames.iter().any(|e| e.title.as_deref() == Some(SECRET)));
    std::fs::write(&script, format!("press #{}\ndone \"pressed\"\n", button.n.unwrap())).unwrap();
    c.send_text("press the button").unwrap();
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        assert!(Instant::now() < deadline, "no result: {:?} {:?}", c.results, c.log);
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            break;
        }
    }
    let r = c
        .results
        .iter()
        .find(|r| {
            r.observed
                .as_ref()
                .is_some_and(|o| o["planned"].to_string().contains("ax press"))
        })
        .unwrap_or_else(|| panic!("no element press: {:?}", c.results));
    assert!(r.ok, "{r:?}");
    assert_eq!(r.observed.as_ref().unwrap()["element"]["title"], "Press me");
}

/// Whole screen, Take over: the fixture's controls are typed into and pressed
/// by number through UI Automation, on the app that was frontmost, with no
/// target bound. A stand-in brain speaks the protocol (the real brain never
/// lets a scripted model act outside Preview).
#[test]
fn whole_screen_take_over_types_and_presses_by_number() {
    if !enabled() {
        return;
    }
    use glidepath_client_core::transport::{Incoming, Transport, mem_pair};
    win::init().unwrap();
    let skip = win::own_processes(); // before the fixture: see the test above
    let fx = fixture();
    let target = win::find_target("glidepath-fixture").unwrap();
    bring_to_front(target);
    assert_eq!(
        frontmost_now(&skip),
        Some(target),
        "the fixture must be the frontmost window for this test; in front {:?}, on screen: {}",
        focused(),
        on_screen()
    );

    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    cfg.screen_elements = true;
    cfg.skip_pids = skip;
    let (client_end, mut brain) = mem_pair();
    let say = |brain: &mut glidepath_client_core::transport::MemTransport, kind: &str, data: serde_json::Value| {
        let env = serde_json::json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        brain.send_text(env.to_string()).unwrap();
    };
    say(
        &mut brain,
        "session.created",
        serde_json::json!({"session": "s_1", "brain": "glidepath/0.2"}),
    );
    let mut c = Client::new(cfg, client_end, win::backends(None, false).unwrap());
    c.start(Duration::from_secs(5)).unwrap();

    // Speed: a whole-screen frame with the frontmost app's table.
    let mut cycles = Vec::new();
    let mut table = None;
    for _ in 0..5 {
        let t = Instant::now();
        assert!(c.capture_once().unwrap(), "{:?}", c.log);
        cycles.push(t.elapsed().as_millis());
        while let Ok(Some(m)) = brain.recv(Duration::from_millis(50)) {
            if let Incoming::Text(text) = m {
                let v: serde_json::Value = serde_json::from_str(&text).unwrap();
                if v["type"] == "ax.elements" && v["data"]["elements"].is_array() {
                    table = Some(v["data"].clone());
                }
            }
        }
    }
    println!("whole-screen frame + table, ms: {cycles:?}");
    let table = table.expect("an element table with the frames");
    let elements = table["elements"].as_array().unwrap();
    let find = |pred: &dyn Fn(&serde_json::Value) -> bool| elements.iter().find(|e| pred(e)).cloned();
    let field = find(&|e| e["role"] == "field").unwrap_or_else(|| panic!("no field: {elements:?}"));
    let button = find(&|e| e["title"] == "Press me").unwrap_or_else(|| panic!("no button: {elements:?}"));
    assert_eq!(
        elements.iter().filter(|e| e["role"] == "field").count(),
        1,
        "the password field is never listed"
    );
    let id = |e: &serde_json::Value| e["n"].as_u64().unwrap();
    let el = |e: &serde_json::Value| serde_json::json!({"table": table["table"], "n": id(e)});
    let seq = table["frame_seq"].clone();
    say(
        &mut brain,
        "computer.commands",
        serde_json::json!({"cmds": [
            {"cmd_id": "c1", "line": format!("type #{} \"whole screen 7\"", id(&field)), "frame_seq": seq, "mode": "drive", "element": el(&field)},
            {"cmd_id": "c2", "line": format!("press #{}", id(&button)), "frame_seq": seq, "mode": "drive", "element": el(&button)},
        ]}),
    );
    let t = Instant::now();
    c.pump(Duration::from_secs(2)).unwrap();
    println!("type + press by number, ms: {}", t.elapsed().as_millis());
    let results = loop {
        match brain.recv(Duration::from_secs(2)).unwrap() {
            Some(Incoming::Text(text)) => {
                let v: serde_json::Value = serde_json::from_str(&text).unwrap();
                if v["type"] == "computer.command.results" {
                    break v["data"]["results"].clone();
                }
            }
            Some(_) => {}
            None => panic!("no results"),
        }
    };
    assert!(results.as_array().unwrap().iter().all(|r| r["ok"] == true), "{results}");
    assert_eq!(
        fx.out.recv_timeout(Duration::from_secs(5)).unwrap(),
        "pressed name=whole screen 7"
    );
}

/// Live mode's audio on this machine's default devices: one second of the
/// microphone arrives as 50 ms frames, and a short tone plays to the end. On a
/// machine without one of the two, opening it says so in words.
#[test]
fn live_audio_records_the_microphone_and_plays_speech() {
    if !enabled() {
        return;
    }
    use win::audio::{NO_MICROPHONE, NO_SPEAKERS, Player, Recorder};
    match win::audio::microphones() {
        0 => assert_eq!(Recorder::start().err().as_deref(), Some(NO_MICROPHONE)),
        _ => records(Recorder::start().expect("a microphone")),
    }
    match win::audio::speakers() {
        0 => assert_eq!(Player::open().err().as_deref(), Some(NO_SPEAKERS)),
        _ => plays(Player::open().expect("speakers")),
    }
}

fn records(mut mic: win::audio::Recorder) {
    use win::audio::FRAME_BYTES;
    let t = Instant::now();
    let mut frames = Vec::new();
    while t.elapsed() < Duration::from_millis(1000) {
        frames.extend(mic.drain().unwrap());
        std::thread::sleep(Duration::from_millis(20));
    }
    drop(mic);
    let bytes: usize = frames.iter().map(Vec::len).sum();
    println!(
        "microphone: {} frames, {} ms of audio",
        frames.len(),
        bytes * 1000 / 48_000
    );
    assert!(
        frames.len() >= 15 && frames.iter().all(|f| f.len() <= FRAME_BYTES),
        "{} frames",
        frames.len()
    );
}

fn plays(mut speaker: win::audio::Player) {
    let tone: Vec<u8> = (0..7200)
        .flat_map(|i| ((((i as f32) * 440.0 * std::f32::consts::TAU / 24_000.0).sin() * 1500.0) as i16).to_le_bytes())
        .collect();
    speaker.play(&tone).unwrap();
    assert!(speaker.pending_ms() > 0);
    let t = Instant::now();
    while speaker.pending_ms() > 0 {
        assert!(t.elapsed() < Duration::from_secs(3), "the tone never finished playing");
        std::thread::sleep(Duration::from_millis(20));
    }
    println!("speaker: 300 ms tone played in {} ms", t.elapsed().as_millis());
    // Stop drops what is queued at once (the user spoke over the agent).
    speaker.play(&tone).unwrap();
    speaker.stop();
    assert_eq!(speaker.pending_ms(), 0);
}

/// Hit testing on this desktop: what a click would land on agrees with the
/// window list's stacking, and UI Automation names the fixture's button
/// under its centre. With a second fixture on top, the first one's point
/// belongs to the second.
#[test]
fn hit_tests_name_the_window_and_control_a_click_would_land_on() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let first = fixture();
    let a = loop {
        if let Ok(t) = win::find_target("glidepath-fixture")
            && t.pid == first.pid
        {
            break t;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    bring_to_front(a);
    let mut b = win::backends(None, false).unwrap();
    assert!(b.capture.hit_tests());
    let (_, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == a && w.on_screen)
        .expect("fixture window");
    // The button sits at frame (160, 128) of the 440 x 200 fixture (drive_fixture_click_type_click).
    let (gx, gy) = (
        window.rect[0] + 160.0 * window.rect[2] / 440.0,
        window.rect[1] + 128.0 * window.rect[3] / 200.0,
    );
    let listed = privacy::owner_at(&b.capture.windows(), gx, gy, &[]);
    assert_eq!(b.capture.window_at(gx, gy), listed, "hit test and stacking agree");
    assert_eq!(listed, Some(a.pid), "the fixture is on top there");
    let (pid, rect) = b.ax.element_at(gx, gy).expect("UIA names something under the button");
    assert_eq!(pid, a.pid);
    assert!(
        rect[2] > 0.0 && rect[2] < window.rect[2],
        "a control, not the whole window: {rect:?}"
    );

    // Its button read again by itself: what the whole read says of it.
    let frame = [440, 200];
    let tree = b.ax.tree(a, window.rect, frame).unwrap();
    let (table, _) = privacy::element_table(&tree, a, frame);
    let button = table
        .iter()
        .find(|e| e.role == "button" && e.x < 160 && e.x + e.w > 160)
        .unwrap();
    let alone =
        b.ax.reread(a, button, window.rect, frame)
            .expect("the button is in view");
    assert_eq!((&alone.role, &alone.title), (&button.role, &button.title));
    assert_eq!(alone.rect, [button.x, button.y, button.w, button.h]);

    // A second fixture on top: the same point now belongs to it wherever it covers.
    let second = fixture();
    let b2 = loop {
        if let Some((_, w)) = win::probe::windows()
            .into_iter()
            .find(|(_, w)| w.owner.pid == second.pid && w.on_screen)
        {
            break w.owner;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    bring_to_front(b2);
    let now = b.capture.window_at(gx, gy);
    assert_eq!(
        now,
        privacy::owner_at(&b.capture.windows(), gx, gy, &[]),
        "still agree with a window on top"
    );
    println!("point owned by {:?} (first {}, second {})", now, a.pid, second.pid);
    let covered = now != Some(a.pid);
    assert_eq!(
        b.ax.reread(a, button, window.rect, frame).is_none(),
        covered,
        "a covered control is left to the whole read"
    );
    drop(first);
}

/// The user shows a task: real clicks and keys through the hooks, resolved by
/// UI Automation. The button becomes a step with its name, the password field
/// ends the recording, and nothing of what was typed or held comes out.
#[test]
fn a_shown_task_names_the_button_and_never_the_password_field() {
    if !enabled() {
        return;
    }
    use glidepath_client_core::demo::{Demonstration, Rule};
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT, KEYEVENTF_KEYUP, MOUSEEVENTF_LEFTDOWN,
        MOUSEEVENTF_LEFTUP, MOUSEINPUT, SendInput, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::SetCursorPos;
    win::init().unwrap();
    let fx = fixture();
    let app = loop {
        if let Ok(t) = win::find_target("glidepath-fixture")
            && t.pid == fx.pid
        {
            break t;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    bring_to_front(app);
    let mut b = win::backends(Some(app), false).unwrap();
    let (_, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == app && w.on_screen)
        .expect("fixture window");
    let place = |x: f64, y: f64| {
        (
            window.rect[0] + x * window.rect[2] / 440.0,
            window.rect[1] + y * window.rect[3] / 200.0,
        )
    };
    let _monitor = win::monitor::Monitor::start().unwrap();
    let mut d = Demonstration::start(&mut b, app, vec![], "press the button").unwrap();
    let showing = win::monitor::Showing::start().unwrap();
    // Untagged, as a person's input is.
    let send = |inputs: &[INPUT]| {
        // SAFETY: initialized input records.
        unsafe { SendInput(inputs, size_of::<INPUT>() as i32) };
    };
    let mut watch = |d: &mut Demonstration| {
        let until = Instant::now() + Duration::from_millis(600);
        while Instant::now() < until {
            for seen in showing.drain() {
                d.see(&mut b, seen, win::monitor::now());
            }
            d.idle(&mut b);
            std::thread::sleep(Duration::from_millis(5));
        }
    };
    let click = |(x, y): (f64, f64)| {
        // SAFETY: moves the pointer of the desktop given to this test.
        let _ = unsafe { SetCursorPos(x as i32, y as i32) };
        let button = |flags| INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dwFlags: flags,
                    ..Default::default()
                },
            },
        };
        send(&[button(MOUSEEVENTF_LEFTDOWN)]);
        std::thread::sleep(Duration::from_millis(60));
        send(&[button(MOUSEEVENTF_LEFTUP)]);
    };
    click(place(160.0, 128.0));
    watch(&mut d);
    assert_eq!((d.count(), &d.kept_out[..]), (1, &[][..]), "on screen: {}", on_screen());
    click(place(164.0, 60.0));
    watch(&mut d);
    let key = |up: bool| INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: VIRTUAL_KEY(0x51),
                dwFlags: if up { KEYEVENTF_KEYUP } else { Default::default() },
                ..Default::default()
            },
        },
    };
    send(&[key(false), key(true)]);
    watch(&mut d);
    assert_eq!(d.kept_out, [Rule::Password]);
    drop(showing);
    let mut b = b;
    let shown = d.finish(&mut b);
    let steps = serde_json::to_value(&shown.steps).unwrap();
    assert_eq!(
        steps,
        serde_json::json!([{"action": "press", "role": "button", "label": "Press me"}, {"action": "plan"}])
    );
    assert!(!format!("{shown:?}").contains(SECRET));
}

/// Launch benchmark on this desktop: each app is opened by name and timed
/// until its window is in front and answering; the window it opened is
/// closed again. Apps that are not installed are reported, not failed.
#[test]
fn launch_benchmark_opens_apps_until_ready() {
    if !enabled() {
        return;
    }
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, PostMessageW, WM_CLOSE};
    win::init().unwrap();
    for name in ["Notepad", "File Explorer", "Chrome", "VS Code"] {
        let existing: Vec<isize> = win::probe::raw_windows().iter().map(|w| w.hwnd).collect();
        let t = Instant::now();
        match win::launch::open(name) {
            Ok(o) => {
                let ms = t.elapsed().as_millis();
                println!(
                    "open {name:<14} {ms:>5} ms  ready={} app={:?} via={}",
                    o.ready, o.app, o.via
                );
                assert!(o.ready, "{name} did not become ready: {o:?}");
                // Close only a window this open created; an app that was already
                // open (the editor running this test) is just brought forward.
                // SAFETY: reads the foreground window and posts it a close request.
                unsafe {
                    let front = GetForegroundWindow();
                    if existing.contains(&(front.0 as isize)) {
                        println!("  ({name} was already open: left as it is)");
                    } else {
                        let _ = PostMessageW(Some(front), WM_CLOSE, Default::default(), Default::default());
                    }
                }
                std::thread::sleep(Duration::from_millis(800));
            }
            Err(e) => println!("open {name:<14} not available: {e}"),
        }
    }
}

/// Open an app and wait until it is in front, past a browser's very first
/// start on a fresh machine (it can take longer than one `open` waits; how
/// fast apps open is `launch_benchmark_opens_apps_until_ready`'s question).
/// None: not installed.
fn open_past_a_cold_start(name: &str) -> Option<glidepath_client_core::backend::Opened> {
    let started = Instant::now();
    loop {
        let opened = win::launch::open(name).ok()?;
        if opened.ready || started.elapsed() > Duration::from_secs(45) {
            return Some(opened);
        }
        println!("{name}: still starting after {} ms", started.elapsed().as_millis());
    }
}

#[test]
fn focus_reads_name_the_editor_and_the_address_bar() {
    // What the brain's safety gate gets as `ax_focus`: the focused element of
    // the app in front, by role and name, never its text.
    if !enabled() {
        return;
    }
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, PostMessageW, WM_CLOSE};
    win::init().unwrap();
    let mut ax = win::ax::WinAx::new(false).unwrap();
    for (name, keys) in [("Notepad", None), ("Chrome", Some("ctrl+l"))] {
        let existing: Vec<isize> = win::probe::raw_windows().iter().map(|w| w.hwnd).collect();
        let Some(opened) = open_past_a_cold_start(name) else {
            println!("{name}: not installed");
            continue;
        };
        assert!(opened.ready, "{name}: {opened:?}");
        if let Some(keys) = keys {
            let mut input = win::input::WinInput::default();
            let line = glidepath_client_core::lines::parse(&format!("press {keys}")).unwrap();
            let any = glidepath_client_core::plan::Mapping {
                region: [0.0, 0.0, 100.0, 100.0],
                frame: [100, 100],
            };
            let events = glidepath_client_core::plan::plan(&line, &any).unwrap();
            glidepath_client_core::backend::Input::post(&mut input, &events, Mode::Drive, None).unwrap();
            std::thread::sleep(Duration::from_millis(250));
        }
        let mut focus = None;
        for _ in 0..6 {
            let t = Instant::now();
            focus = ax.focused();
            println!("{name:<8} focus {:?} in {} ms", focus, t.elapsed().as_millis());
            // Chrome builds its accessibility tree on the first UIA client's
            // request: the first read can name only the window.
            if focus.as_ref().is_some_and(|f| f.role != "window") {
                break;
            }
            std::thread::sleep(Duration::from_millis(150));
        }
        let focus = focus.unwrap_or_else(|| panic!("{name}: no focus read"));
        // Notepad's editor is a document; Chrome's address bar a field (or,
        // on a PC with several profiles, the profile picker in front).
        assert!(focus.role != "window", "{name}: {focus:?}");
        assert!(!focus.title.is_empty(), "{name}: unnamed focus {focus:?}");
        let t = Instant::now();
        assert_eq!(ax.focused().as_ref(), Some(&focus));
        println!("{name:<8} warm read {} ms", t.elapsed().as_millis());
        // SAFETY: reads the foreground window and posts it a close request.
        unsafe {
            let front = GetForegroundWindow();
            if !existing.contains(&(front.0 as isize)) {
                let _ = PostMessageW(Some(front), WM_CLOSE, Default::default(), Default::default());
            }
        }
        std::thread::sleep(Duration::from_millis(800));
    }
}

#[test]
fn open_finds_known_folders_by_name() {
    // `open "Downloads"`: the folder Windows lists under that name, shown in
    // File Explorer, ready when its window answers in front.
    if !enabled() {
        return;
    }
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW, PostMessageW, WM_CLOSE};
    win::init().unwrap();
    for name in ["Downloads", "documents"] {
        let t = Instant::now();
        let opened = win::launch::open(name).unwrap();
        let ms = t.elapsed().as_millis();
        // SAFETY: reads the foreground window's title into a local buffer.
        let (front, title) = unsafe {
            let front = GetForegroundWindow();
            let mut buf = [0u16; 256];
            let n = GetWindowTextW(front, &mut buf);
            (front, String::from_utf16_lossy(&buf[..n.max(0) as usize]))
        };
        println!("open {name:<10} {ms:>5} ms {opened:?} title={title:?}");
        assert_eq!(opened.via, "known_folder");
        assert!(opened.ready, "{opened:?}");
        assert!(title.to_lowercase().contains(&name.to_lowercase()), "{title}");
        // SAFETY: a close request to the Explorer window this open showed.
        let _ = unsafe { PostMessageW(Some(front), WM_CLOSE, Default::default(), Default::default()) };
        std::thread::sleep(Duration::from_millis(600));
    }
    assert!(win::launch::open("no such folder or app 42").is_err());
}

#[test]
fn open_switches_to_an_open_window_when_no_app_has_that_name() {
    // A web app in its own window is not an installed app: `open "Relay"`
    // failed with Relay in front (Relay benchmark, 19 Dec 2026). A probe
    // window goes behind a second fixture, then `open` by its name brings it
    // back. Only windows this test started are used.
    if !enabled() {
        return;
    }
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowThreadProcessId};
    win::init().unwrap();
    let probe = fixture_titled("Glidepath Switch Probe");
    let _cover = fixture_titled("Glidepath Cover");
    std::thread::sleep(Duration::from_millis(300));
    let t = Instant::now();
    let opened = win::launch::open("glidepath switch probe").unwrap();
    let ms = t.elapsed().as_millis();
    let mut pid = 0u32;
    // SAFETY: reads the owner of the current foreground window.
    unsafe { GetWindowThreadProcessId(GetForegroundWindow(), Some(&mut pid)) };
    println!("switch {ms} ms {opened:?}");
    assert_eq!(opened.via, "window");
    assert!(opened.ready, "{opened:?}");
    assert_eq!(pid, probe.pid);
    assert!(win::launch::open("glidepath switch probe that is not open").is_err());
}

#[test]
fn store_apps_open_by_their_start_menu_name() {
    // Microsoft Store apps have no shortcut file: they are found in the
    // Start menu's app list (the shell's Apps folder) and started by ID.
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let apps = win::launch::start_apps();
    assert!(
        apps.iter().any(|(_, id)| id.contains('!')),
        "no Store app listed: {apps:?}"
    );
    let Some((name, _)) = apps.iter().find(|(n, id)| n == "ChatGPT" && id.contains('!')) else {
        println!("ChatGPT (Store app) not installed: skipped");
        return;
    };
    let opened = win::launch::open(name).unwrap();
    println!("{name}: {opened:?}");
    // Already running: its open window is brought forward instead of a launch.
    assert!(
        matches!(opened.via, "start_apps" | "window" | "existing_window"),
        "{opened:?}"
    );
    assert!(opened.ready, "{opened:?}");
}

#[test]
fn a_link_opens_in_the_browser_in_front() {
    // "open youtube in edge": after open "Edge", a link opens in Edge, not in
    // the default browser (Firefox on the PC this was found on).
    if !enabled() {
        return;
    }
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, PostMessageW, WM_CLOSE};
    win::init().unwrap();
    let existing: Vec<isize> = win::probe::raw_windows().iter().map(|w| w.hwnd).collect();
    let edge = win::launch::open("Microsoft Edge").unwrap();
    assert!(edge.ready, "{edge:?}");
    let t = Instant::now();
    let link = win::launch::open("https://example.com/").unwrap();
    println!("link: {link:?} in {} ms", t.elapsed().as_millis());
    assert_eq!(link.via, "front_browser");
    assert!(link.app.as_deref().is_some_and(|a| a.contains("msedge")), "{link:?}");
    // SAFETY: reads the foreground window and posts it a close request,
    // only when this test created it.
    unsafe {
        let front = GetForegroundWindow();
        if !existing.contains(&(front.0 as isize)) {
            let _ = PostMessageW(Some(front), WM_CLOSE, Default::default(), Default::default());
        }
    }
}

/// Notepad on Windows 11, WordPad and Word report their editor as a
/// "document". The brain saw neither it nor its text, so it could not read a
/// note, and could not tell writing one more line from writing over it.
#[test]
fn a_rich_text_editor_is_a_field_with_its_text() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    // WPF's: a document with text and no value of its own, as in Notepad. (The
    // one of Windows Forms is an edit control: its text can be set.)
    let script = "Add-Type -AssemblyName PresentationFramework; \
        $w = New-Object Windows.Window; $w.Title = 'Glidepath rich text'; $w.Width = 700; $w.Height = 500; \
        $t = New-Object Windows.Controls.RichTextBox; $t.Document.Blocks.Clear(); \
        foreach ($line in 'the hammock goes to Emeka', 'the lamp goes to Noor') { \
        $t.Document.Blocks.Add((New-Object Windows.Documents.Paragraph (New-Object Windows.Documents.Run $line))) }; \
        $w.Content = $t; $w.Topmost = $true; [void]$w.ShowDialog()";
    let child = Command::new("powershell.exe")
        .args(["-NoProfile", "-STA", "-Command", script])
        .stdin(Stdio::null())
        .spawn()
        .expect("start PowerShell");
    let pid = child.id();
    let _window = Proc(child);
    let mut ax = win::ax::WinAx::new(false).unwrap();
    let (region, frame) = ([0.0, 0.0, 1920.0, 1080.0], [1920, 1080]);
    let end = Instant::now() + Duration::from_secs(40);
    let mut listed = Vec::new();
    let (target, editor) = loop {
        assert!(Instant::now() < end, "no editor with text was listed: {listed:?}");
        std::thread::sleep(Duration::from_millis(300));
        let Some(start_time) = win::probe::start_time(pid) else {
            continue;
        };
        let target = TargetBinding { pid, start_time };
        let Ok(tree) = ax.tree(target, region, frame) else {
            continue;
        };
        let (table, _) = privacy::element_table(&tree, target, frame);
        let shows = |e: &&AxElement| e.value.as_deref().is_some_and(|v| v.contains("Emeka"));
        if let Some(e) = table.iter().find(shows) {
            break (target, e.clone());
        }
        listed = table;
    };
    println!("{editor:?}");
    assert_eq!(editor.role, "field");
    let lines: Vec<&str> = editor.value.as_deref().unwrap().lines().collect();
    assert_eq!(lines, ["the hammock goes to Emeka", "the lamp goes to Noor"]);
    let set = ax.act(target, &editor, &AxAction::Insert("x".into()));
    assert_eq!(set, Err(glidepath_client_core::session::TYPED_INTO.into()));
    assert_eq!(ax.act(target, &editor, &AxAction::Press), Ok("ax-focus"));
}

/// Measured in benchmarks/eval: a message box took the keyboard, and with it
/// the name box of a file closed and kept what was typed, before the user had
/// answered. The question leaves the keyboard where it is.
#[test]
fn a_question_leaves_the_keyboard_where_it_is() {
    if !enabled() {
        return;
    }
    use std::sync::Arc;
    use std::sync::atomic::{AtomicBool, Ordering};
    use windows::Win32::Foundation::{HWND, RECT};
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBDINPUT, KEYEVENTF_KEYUP, MOUSEEVENTF_LEFTDOWN,
        MOUSEEVENTF_LEFTUP, MOUSEINPUT, SendInput, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GUITHREADINFO, GetDlgItem, GetGUIThreadInfo, GetWindowRect, IsWindowVisible, SetCursorPos,
    };
    win::init().unwrap();
    let fx = fixture();
    let app = loop {
        if let Ok(t) = win::find_target("glidepath-fixture")
            && t.pid == fx.pid
        {
            break t;
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    bring_to_front(app);
    // What the window in front has the keyboard in.
    let keyboard = || {
        let mut info = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        // SAFETY: reads the state of the thread that has the front.
        unsafe { GetGUIThreadInfo(0, &mut info) }.unwrap();
        (info.hwndActive.0 as isize, info.hwndFocus.0 as isize)
    };
    // Untagged, as a person's input is.
    let send = |input: INPUT| {
        // SAFETY: an initialized input record.
        unsafe { SendInput(&[input], size_of::<INPUT>() as i32) };
        std::thread::sleep(Duration::from_millis(40));
    };
    let click = |hwnd: HWND| {
        let mut r = RECT::default();
        // SAFETY: reads a window of this test, and moves the pointer of the desktop given to it.
        unsafe {
            GetWindowRect(hwnd, &mut r).unwrap();
            SetCursorPos((r.left + r.right) / 2, (r.top + r.bottom) / 2).unwrap();
        }
        for flags in [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP] {
            send(INPUT {
                r#type: INPUT_MOUSE,
                Anonymous: INPUT_0 {
                    mi: MOUSEINPUT {
                        dwFlags: flags,
                        ..Default::default()
                    },
                },
            });
        }
    };
    let (_, window) = win::probe::windows()
        .into_iter()
        .find(|(_, w)| w.owner == app && w.on_screen)
        .expect("fixture window");
    // SAFETY: the pointer of the desktop given to this test; the field Name.
    unsafe { SetCursorPos(window.rect[0] as i32 + 160, window.rect[1] as i32 + 24) }.unwrap();
    for flags in [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP] {
        send(INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dwFlags: flags,
                    ..Default::default()
                },
            },
        });
    }
    std::thread::sleep(Duration::from_millis(300));
    let before = keyboard();
    assert_ne!(before.1, 0, "the field has no keyboard: {}", on_screen());

    let stop = Arc::new(AtomicBool::new(false));
    let ask = || {
        let stop = stop.clone();
        let asked = std::thread::spawn(move || {
            win::ask::ask(
                "Allow this action?\n\npress enter: submits content typed in this task: \"oak\"",
                &stop,
            )
        });
        let end = Instant::now() + Duration::from_secs(5);
        let hwnd = loop {
            assert!(Instant::now() < end, "no question: {}", on_screen());
            // SAFETY: looks a window up and asks whether it is shown.
            if let Ok(h) = unsafe { FindWindowW(None, win::ask::TITLE) }
                && unsafe { IsWindowVisible(h) }.as_bool()
            {
                break h;
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!(keyboard(), before, "asking took the keyboard");
        (asked, hwnd)
    };

    let (asked, hwnd) = ask();
    // SAFETY: the button of a window that is open.
    click(unsafe { GetDlgItem(Some(hwnd), 6) }.unwrap()); // Yes
    assert_eq!(asked.join().unwrap(), Some(true));
    assert_eq!(keyboard(), before, "the answer took the keyboard");

    let (asked, _) = ask();
    for (key, up) in [
        (0x11, false),
        (0x10, false),
        (0x4E, false),
        (0x4E, true),
        (0x10, true),
        (0x11, true),
    ] {
        send(INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(key),
                    dwFlags: if up { KEYEVENTF_KEYUP } else { Default::default() },
                    ..Default::default()
                },
            },
        });
    }
    assert_eq!(asked.join().unwrap(), Some(false), "Ctrl+Shift+N");
    assert_eq!(keyboard(), before);

    let (asked, _) = ask();
    stop.store(true, Ordering::Release);
    assert_eq!(asked.join().unwrap(), Some(false), "stopped");
}
