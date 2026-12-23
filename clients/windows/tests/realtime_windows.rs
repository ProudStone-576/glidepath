//! How fast the desktop host reacts, on a real Windows desktop: the real
//! `desktop.exe` (its capture, UI Automation, hooks and input) driven over a
//! real WebSocket by a stand-in brain in this test, against the fixture app
//! and installed apps. No model takes part, so none of these numbers holds
//! any model or network time.
//!
//! Opt-in, it types and opens apps on this desktop: GLIDEPATH_WINDOWS_E2E=1.
//! GLIDEPATH_RT_OUT=<file.json> also writes the samples. Times are from
//! `Instant` (QueryPerformanceCounter), read where the event is seen.

#![cfg(windows)]

use std::io::{BufRead, BufReader, ErrorKind, Write};
use std::net::TcpListener;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use glidepath_client_core::backend::Input;
use glidepath_client_core::lines::Button;
use glidepath_client_core::plan::PlannedEvent;
use glidepath_client_core::protocol::Mode;
use glidepath_windows::win;
use serde_json::{Value, json};
use tungstenite::Message;
use windows::Win32::Foundation::{FILETIME, HWND, LPARAM, RECT, WPARAM};
use windows::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION, TerminateProcess,
};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    INPUT, INPUT_0, INPUT_KEYBOARD, KEYBD_EVENT_FLAGS, KEYBDINPUT, KEYEVENTF_KEYUP, SendInput, VIRTUAL_KEY, VK_ESCAPE,
    VK_F15,
};
use windows::Win32::UI::WindowsAndMessaging::{
    FindWindowW, GetDlgItem, GetForegroundWindow, GetWindowRect, PostMessageW, SMTO_ABORTIFHUNG, SendMessageTimeoutW,
    SetForegroundWindow, WM_COMMAND, WM_GETTEXTLENGTH, WM_SETTEXT,
};
use windows::core::w;

const OWNER: &str = "realtime-benchmark-owner-token-0123456789";

fn enabled() -> bool {
    if std::env::var("GLIDEPATH_WINDOWS_E2E").as_deref() != Ok("1") {
        eprintln!("skipped: set GLIDEPATH_WINDOWS_E2E=1 on a Windows desktop you can give to the test");
        return false;
    }
    true
}

/// A frame (its bytes) or an event from the host, and when it arrived.
enum Seen {
    Frame(usize),
    Event(Value),
}

/// The brain's end of the host's WebSocket.
struct Brain {
    seen: Receiver<(Instant, Seen)>,
    say: Sender<String>,
    next: u32,
}

impl Brain {
    fn listen() -> (String, std::thread::JoinHandle<Brain>) {
        let socket = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("ws://{}/v1/session", socket.local_addr().unwrap());
        let ready = std::thread::spawn(move || {
            let (stream, _) = socket.accept().unwrap();
            stream.set_nodelay(true).unwrap();
            let mut ws = tungstenite::accept(stream).unwrap();
            ws.get_mut().set_read_timeout(Some(Duration::from_millis(1))).unwrap();
            let (seen_tx, seen) = channel();
            let (say, to_say) = channel::<String>();
            std::thread::spawn(move || {
                loop {
                    for text in to_say.try_iter() {
                        if ws.send(Message::text(text)).is_err() {
                            return;
                        }
                    }
                    let what = match ws.read() {
                        Ok(Message::Text(t)) => Seen::Event(serde_json::from_str(t.as_str()).unwrap()),
                        Ok(Message::Binary(b)) => Seen::Frame(b.len()),
                        Ok(_) => continue,
                        Err(tungstenite::Error::Io(e))
                            if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) =>
                        {
                            continue;
                        }
                        Err(_) => return,
                    };
                    if seen_tx.send((Instant::now(), what)).is_err() {
                        return;
                    }
                }
            });
            Brain { seen, say, next: 0 }
        });
        (url, ready)
    }

    fn send(&self, kind: &str, data: Value) -> Instant {
        let at = Instant::now();
        self.say
            .send(json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data}).to_string())
            .unwrap();
        at
    }

    fn command(&mut self, line: &str, extra: Value) -> (String, Instant) {
        self.next += 1;
        let id = format!("c{}", self.next);
        let mut cmd = json!({"cmd_id": id, "line": line, "mode": "drive"});
        for (k, v) in extra.as_object().unwrap() {
            cmd[k] = v.clone();
        }
        let at = self.send("computer.commands", json!({ "cmds": [cmd] }));
        (id, at)
    }

    /// The first thing `pick` takes, and when it arrived.
    fn until<T>(&self, limit: Duration, mut pick: impl FnMut(&Seen) -> Option<T>) -> Option<(Instant, T)> {
        let deadline = Instant::now() + limit;
        while let Ok((at, seen)) = self
            .seen
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
        {
            if let Some(found) = pick(&seen) {
                return Some((at, found));
            }
        }
        None
    }

    fn event<T>(&self, limit: Duration, mut pick: impl FnMut(&str, &Value) -> Option<T>) -> Option<(Instant, T)> {
        self.until(limit, |s| match s {
            Seen::Event(v) => pick(v["type"].as_str().unwrap_or(""), &v["data"]),
            Seen::Frame(_) => None,
        })
    }

    fn result(&self, id: &str, limit: Duration) -> Option<(Instant, Value)> {
        self.event(limit, |kind, data| {
            (kind == "computer.command.results")
                .then(|| data["results"].as_array()?.iter().find(|r| r["cmd_id"] == id).cloned())?
        })
    }

    fn drain(&self) {
        while self.seen.try_recv().is_ok() {}
    }
}

struct Killed(Child);

impl Drop for Killed {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn lines(child: &mut Child) -> Receiver<(Instant, String)> {
    let (tx, rx) = channel();
    let out = child.stdout.take().unwrap();
    std::thread::spawn(move || {
        for line in BufReader::new(out).lines().map_while(Result::ok) {
            if tx.send((Instant::now(), line)).is_err() {
                break;
            }
        }
    });
    rx
}

/// The real host in Drive on the whole screen, hands-free (it takes request
/// after request). Its consent box is answered as the user would: with Yes.
struct Host {
    child: Killed,
    _stdin: ChildStdin,
    out: Receiver<(Instant, String)>,
    brain: Brain,
    started_ms: f64,
}

impl Host {
    fn start() -> Host {
        let (url, ready) = Brain::listen();
        let mut child = Command::new(env!("CARGO_BIN_EXE_desktop"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .unwrap();
        let mut stdin = child.stdin.take().unwrap();
        let config =
            json!({"mode": "drive", "model": "stand-in", "url": url, "owner": OWNER, "live": true}).to_string();
        stdin.write_all(&(config.len() as u32).to_le_bytes()).unwrap();
        stdin.write_all(config.as_bytes()).unwrap();
        stdin.flush().unwrap();
        let deadline = Instant::now() + Duration::from_secs(20);
        loop {
            assert!(Instant::now() < deadline, "no consent box");
            // SAFETY: looks up the host's own message box and presses its Yes.
            let found = unsafe { FindWindowW(None, w!("Glidepath · Confirm action")) };
            if let Ok(h) = found {
                // SAFETY: as above; IDYES is 6.
                let _ = unsafe { PostMessageW(Some(h), WM_COMMAND, WPARAM(6), LPARAM(0)) };
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let agreed = Instant::now();
        let out = lines(&mut child);
        let brain = ready.join().unwrap();
        brain
            .event(Duration::from_secs(10), |k, _| (k == "session.create").then_some(()))
            .expect("no session.create");
        brain.send("session.created", json!({"session": "s_1", "brain": "stand-in"}));
        let (at, _) = brain
            .until(Duration::from_secs(10), |s| matches!(s, Seen::Frame(_)).then_some(()))
            .expect("no first frame");
        Host {
            child: Killed(child),
            _stdin: stdin,
            out,
            brain,
            started_ms: ms(agreed, at),
        }
    }

    /// The newest element table that has every one of `names`.
    fn table(&self, names: &[&str], limit: Duration) -> Option<(Instant, Value)> {
        self.brain.event(limit, |kind, data| {
            let els = data["elements"].as_array()?;
            let has = |n: &&str| els.iter().any(|e| e["title"] == **n);
            (kind == "ax.elements" && names.iter().all(has)).then(|| data.clone())
        })
    }
}

fn ms(from: Instant, to: Instant) -> f64 {
    to.saturating_duration_since(from).as_secs_f64() * 1000.0
}

struct Fixture {
    _child: Killed,
    window: HWND,
}

impl Fixture {
    fn start() -> Fixture {
        let mut child = Command::new(env!("CARGO_BIN_EXE_glidepath-fixture"))
            .env("GLIDEPATH_FIXTURE_TITLE", "Glidepath Realtime")
            .env("GLIDEPATH_FIXTURE_COUNTS", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let out = lines(&mut child);
        out.recv_timeout(Duration::from_secs(10)).expect("fixture not ready");
        std::thread::spawn(move || out.iter().for_each(drop)); // keep its pipe empty
        // SAFETY: looks up the window of a process this test started.
        let window = unsafe { FindWindowW(None, w!("Glidepath Realtime")) }.unwrap();
        Fixture {
            _child: Killed(child),
            window,
        }
    }

    /// To the front, and there for a moment. Windows can refuse a process
    /// that is not in front itself: then a click on the title bar, tagged as
    /// the agent's so that the host does not take it for the user's.
    fn front(&self) {
        let (mut kept, deadline) = (0, Instant::now() + Duration::from_secs(10));
        while kept < 3 {
            assert!(Instant::now() < deadline, "the fixture does not stay in front");
            // SAFETY: plain window calls on a window of a process this test started.
            if unsafe { GetForegroundWindow() } == self.window {
                kept += 1;
                std::thread::sleep(Duration::from_millis(70));
                continue;
            }
            kept = 0;
            let _ = unsafe { SetForegroundWindow(self.window) };
            std::thread::sleep(Duration::from_millis(100));
            let mut at = RECT::default();
            // SAFETY: as above.
            unsafe {
                if GetForegroundWindow() == self.window || GetWindowRect(self.window, &mut at).is_err() {
                    continue;
                }
            }
            let (x, y) = (((at.left + at.right) / 2) as f64, (at.top + 12) as f64);
            let clicked = win::input::WinInput::default().post(
                &[
                    PlannedEvent::MouseMove { x, y },
                    PlannedEvent::MouseDown { button: Button::Left },
                    PlannedEvent::MouseUp { button: Button::Left },
                ],
                Mode::Drive,
                None,
            );
            println!("title bar clicked: {clicked:?}");
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    fn field(&self) -> HWND {
        // SAFETY: a child of the fixture's window; 1 is its Name field.
        unsafe { GetDlgItem(Some(self.window), 1) }.unwrap()
    }

    fn typed(&self) -> usize {
        let mut n = 0usize;
        // SAFETY: a bounded read of the field's text length.
        unsafe {
            SendMessageTimeoutW(
                self.field(),
                WM_GETTEXTLENGTH,
                WPARAM(0),
                LPARAM(0),
                SMTO_ABORTIFHUNG,
                200,
                Some(&mut n),
            )
        };
        n
    }

    fn clear(&self) {
        let empty = [0u16];
        // SAFETY: sets the field's text; the buffer outlives the call.
        unsafe {
            SendMessageTimeoutW(
                self.field(),
                WM_SETTEXT,
                WPARAM(0),
                LPARAM(empty.as_ptr() as isize),
                SMTO_ABORTIFHUNG,
                200,
                None,
            )
        };
    }

    /// Until when the field still grew after `from`, watching until it has
    /// been still for 250 ms (at most `limit`): ms from `from`, 0 when the
    /// text no longer grew.
    fn last_growth(&self, from: Instant, limit: Duration) -> f64 {
        let (mut n, mut last) = (self.typed(), from);
        while from.elapsed() < limit && last.elapsed() < Duration::from_millis(250) {
            let now = self.typed();
            if now != n {
                (n, last) = (now, Instant::now());
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        ms(from, last)
    }
}

/// A key as the user's own keyboard would send it (no agent tag).
fn user_key(vk: VIRTUAL_KEY) {
    let key = |flags: KEYBD_EVENT_FLAGS| INPUT {
        r#type: INPUT_KEYBOARD,
        Anonymous: INPUT_0 {
            ki: KEYBDINPUT {
                wVk: vk,
                dwFlags: flags,
                ..Default::default()
            },
        },
    };
    let both = [key(KEYBD_EVENT_FLAGS(0)), key(KEYEVENTF_KEYUP)];
    // SAFETY: a slice of initialized INPUT records.
    assert_eq!(unsafe { SendInput(&both, size_of::<INPUT>() as i32) }, 2);
}

/// CPU time a process has used so far.
fn cpu(pid: u32) -> Duration {
    let mut t = [FILETIME::default(); 4];
    // SAFETY: a query on a process this test started.
    unsafe {
        let p = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).unwrap();
        let [a, b, c, d] = &mut t;
        GetProcessTimes(p, a, b, c, d).unwrap();
        let _ = windows::Win32::Foundation::CloseHandle(p);
    }
    let ticks = |f: FILETIME| ((f.dwHighDateTime as u64) << 32) | f.dwLowDateTime as u64;
    Duration::from_nanos((ticks(t[2]) + ticks(t[3])) * 100)
}

struct Report(Vec<Value>);

impl Report {
    fn add(&mut self, name: &str, unit: &str, mut xs: Vec<f64>) {
        xs.sort_by(f64::total_cmp);
        if xs.is_empty() {
            println!("RT {name:<44} no samples");
            self.0.push(json!({"name": name, "unit": unit, "samples": []}));
            return;
        }
        let at = |q: f64| xs[((q * xs.len() as f64).ceil() as usize).clamp(1, xs.len()) - 1];
        println!(
            "RT {name:<44} p50 {:>7.1}  p95 {}  max {:>7.1} {unit}  n={}",
            at(0.5),
            if xs.len() >= 20 {
                format!("{:>7.1}", at(0.95))
            } else {
                "      -".into()
            },
            xs[xs.len() - 1],
            xs.len()
        );
        let round: Vec<f64> = xs.iter().map(|x| (x * 10.0).round() / 10.0).collect();
        self.0.push(json!({"name": name, "unit": unit, "samples": round}));
    }
}

/// Ends every process with this image name that `before` does not hold.
fn close_new(image: &str, before: &[u32]) {
    for (_, w) in win::probe::windows() {
        let pid = w.owner.pid;
        let is = win::probe::image_path(pid).is_some_and(|p| p.to_lowercase().ends_with(image));
        if is && !before.contains(&pid) {
            // SAFETY: a process this benchmark had the host start.
            unsafe {
                if let Ok(p) = OpenProcess(windows::Win32::System::Threading::PROCESS_TERMINATE, false, pid) {
                    let _ = TerminateProcess(p, 0);
                    let _ = windows::Win32::Foundation::CloseHandle(p);
                }
            }
        }
    }
}

#[test]
fn realtime_benchmark() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let mut report = Report(Vec::new());
    let text = "the quick brown fox jumps over the lazy dog ".repeat(12);
    let line = format!("type \"{}\"", text.trim());

    // Before the host starts: it lists its own windows then, and the fixture
    // lives in the same build folder.
    let mut host = Host::start();
    let fx = Fixture::start();
    fx.front();
    report.add("consent to first frame", "ms", vec![host.started_ms]);

    // ---- an action, then the first element table that shows what it did
    let (mut acked, mut shown) = (Vec::new(), Vec::new());
    let mut label = "Press me".to_string();
    let mut tables = Vec::new();
    let found = host.brain.event(Duration::from_secs(10), |kind, data| {
        let els = data["elements"].as_array().filter(|_| kind == "ax.elements")?;
        tables.push(els.iter().map(|e| e["title"].to_string()).collect::<Vec<_>>());
        els.iter().any(|e| e["title"] == label.as_str()).then(|| data.clone())
    });
    let mut table = found.unwrap_or_else(|| panic!("no table of the fixture: {tables:?}")).1;
    for k in 1..=20 {
        // Not in step with the host's own pace.
        std::thread::sleep(Duration::from_millis(200 + 37 * (k % 7)));
        let button = table["elements"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["title"] == label.as_str())
            .unwrap()
            .clone();
        let reference =
            json!({"element": {"table": table["table"], "n": button["n"]}, "frame_seq": table["frame_seq"]});
        host.brain.drain();
        let (id, sent) = host.brain.command(&format!("press #{}", button["n"]), reference);
        let (at, r) = host.brain.result(&id, Duration::from_secs(5)).expect("no result");
        assert_eq!(r["ok"], true, "{r}");
        acked.push(ms(sent, at));
        label = format!("Pressed {k}");
        let (at, t) = host
            .table(&[&label], Duration::from_secs(5))
            .expect("no table shows the press");
        shown.push(ms(sent, at));
        table = t;
    }
    report.add("press by number: sent to acknowledged", "ms", acked);
    report.add("press by number: sent to a table showing it", "ms", shown);

    // ---- the brain says stop (a spoken "stop", a new instruction) while a long text is typed
    let field = |t: &Value| -> Value {
        let els = t["elements"].as_array().unwrap();
        els.iter().find(|e| e["role"] == "field").unwrap()["n"].clone()
    };
    let focus = |host: &mut Host, fx: &Fixture, table: &Value| {
        fx.front();
        fx.clear();
        let n = field(table);
        let (id, _) = host.brain.command(
            &format!("focus #{n}"),
            json!({"element": {"table": table["table"], "n": n}, "frame_seq": table["frame_seq"]}),
        );
        host.brain.result(&id, Duration::from_secs(5)).expect("no focus result");
    };
    let mut stops = Vec::new();
    for _ in 0..5 {
        focus(&mut host, &fx, &table);
        host.brain.command(&line, json!({}));
        std::thread::sleep(Duration::from_millis(500));
        assert!(fx.typed() > 3, "typing has not begun");
        host.brain.send("computer.label.updated", json!({"label": "Working"}));
        let at = host.brain.send("computer.label.updated", json!({"label": "Listening"}));
        stops.push(fx.last_growth(at, Duration::from_secs(15)));
        std::thread::sleep(Duration::from_millis(200));
    }
    report.add("brain's stop to last typed character", "ms", stops);

    // ---- the user touches a key while a long text is typed
    let (mut quiet, mut told) = (Vec::new(), Vec::new());
    for _ in 0..10 {
        focus(&mut host, &fx, &table);
        host.brain.drain();
        let (id, _) = host.brain.command(&line, json!({}));
        std::thread::sleep(Duration::from_millis(400));
        let at = Instant::now();
        user_key(VK_F15);
        quiet.push(fx.last_growth(at, Duration::from_secs(15)));
        let (t, r) = host.brain.result(&id, Duration::from_secs(15)).expect("no result");
        assert_eq!(r["ok"], false, "{r}");
        told.push(ms(at, t));
        std::thread::sleep(Duration::from_millis(100));
    }
    report.add("user's key to last typed character", "ms", quiet);
    report.add("user's key to the brain knowing", "ms", told);

    // ---- nothing happens: what the waiting host costs
    fx.front();
    std::thread::sleep(Duration::from_secs(2));
    host.brain.drain();
    let (pid, from, used) = (host.child.0.id(), Instant::now(), cpu(host.child.0.id()));
    std::thread::sleep(Duration::from_secs(12));
    let share = (cpu(pid) - used).as_secs_f64() / from.elapsed().as_secs_f64() * 100.0;
    let (mut frames, mut bytes, mut tables) = (0, 0, 0);
    while let Ok((_, seen)) = host.brain.seen.try_recv() {
        match seen {
            Seen::Frame(n) => (frames, bytes) = (frames + 1, bytes + n),
            Seen::Event(v) => tables += (v["type"] == "ax.elements") as u32,
        }
    }
    report.add("idle: host CPU, share of one core", "%", vec![share]);
    report.add("idle: frames in 12 s", "", vec![frames as f64]);
    report.add("idle: element reads in 12 s", "", vec![tables as f64]);
    report.add("idle: sent in 12 s", "KB", vec![bytes as f64 / 1024.0]);

    // ---- Esc twice while a text is typed: input ends, and the host itself
    let at = {
        focus(&mut host, &fx, &table);
        host.brain.command(&line, json!({}));
        std::thread::sleep(Duration::from_millis(400));
        let at = Instant::now();
        user_key(VK_ESCAPE);
        user_key(VK_ESCAPE);
        at
    };
    let last = fx.last_growth(at, Duration::from_secs(15));
    let said = std::iter::from_fn(|| host.out.recv_timeout(Duration::from_secs(5)).ok())
        .find(|(_, l)| l.contains("\"Stopped\""))
        .map(|(t, _)| ms(at, t));
    report.add("Esc twice to last typed character", "ms", vec![last]);
    report.add("Esc twice to the host saying Stopped", "ms", said.into_iter().collect());
    drop(host);

    // ---- Esc twice while an app is still starting
    let before: Vec<u32> = win::probe::windows().iter().map(|(_, w)| w.owner.pid).collect();
    let (mut waits, mut opens) = (Vec::new(), Vec::new());
    for round in 0..4 {
        let mut host = Host::start();
        let (id, at) = host.brain.command("open \"mspaint\"", json!({}));
        let stop = round > 0;
        if !stop {
            let done = host.brain.result(&id, Duration::from_secs(12));
            println!("open mspaint: {:?}", done.as_ref().map(|(_, r)| r.to_string()));
            opens.extend(done.map(|(t, _)| ms(at, t)));
        } else {
            std::thread::sleep(Duration::from_millis(60));
            let at = Instant::now();
            user_key(VK_ESCAPE);
            user_key(VK_ESCAPE);
            let nack = host.brain.event(Duration::from_secs(12), |k, _| {
                (k == "computer.input.nack").then_some(())
            });
            waits.extend(nack.map(|(t, _)| ms(at, t)));
        }
        drop(host);
        close_new("mspaint.exe", &before);
        std::thread::sleep(Duration::from_millis(500));
    }
    report.add("open Paint: sent to ready", "ms", opens);
    report.add("Esc twice while Paint starts: to the brain", "ms", waits);

    // ---- one read of the whole element tree, per app on screen
    let mut b = win::backends(None, false).unwrap();
    let bounds = b.capture.display_bounds(1).unwrap();
    let frame = [bounds[2] as u32, bounds[3] as u32];
    let mut seen = Vec::new();
    for w in b.capture.windows().into_iter().filter(|w| w.on_screen) {
        if seen.contains(&w.owner.pid) {
            continue;
        }
        seen.push(w.owner.pid);
        let image = win::probe::image_path(w.owner.pid).unwrap_or_default();
        let name = image.rsplit('\\').next().unwrap_or("").to_string();
        let mut took = Vec::new();
        for _ in 0..5 {
            let t = Instant::now();
            if b.ax.tree(w.owner, bounds, frame).is_ok() {
                took.push(t.elapsed().as_secs_f64() * 1000.0);
            }
        }
        report.add(&format!("element tree of {name}"), "ms", took);
    }

    if let Ok(path) = std::env::var("GLIDEPATH_RT_OUT") {
        std::fs::write(path, serde_json::to_string_pretty(&report.0).unwrap()).unwrap();
    }
}
