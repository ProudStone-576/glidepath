//! End-to-end task benchmark on a real Windows desktop: the real brain with
//! the user's chosen planner, the real Windows client in Drive on the whole
//! screen, real apps. Opt-in only: it moves the pointer, types and opens
//! apps on this desktop.
//!
//! GLIDEPATH_BENCH=1 GLIDEPATH_PYTHON=<python with the brain>
//! [GLIDEPATH_BENCH_PROVIDER=chatgpt:] [GLIDEPATH_BENCH_SRC=<src folder>]
//! [GLIDEPATH_BENCH_RUNS=<folder for the brain's timing logs>]
//! cargo test --release -p glidepath-windows --test bench_windows -- --nocapture
//!
//! GLIDEPATH_BENCH_FIRST_FRAME=1 measures only what a session costs before
//! its request goes out (connect, handshake, first frame with its focus
//! report) and sends no task: nothing is clicked, typed or opened.
//!
//! Each task gets a fresh session. Processes a task started are closed after
//! it; windows of apps that were already running are left as they are.

#![cfg(windows)]

use std::collections::HashSet;
use std::net::{TcpListener, TcpStream};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use glidepath_client_core::protocol::{BrainEvent, Mode};
use glidepath_client_core::transport::WsTransport;
use glidepath_client_core::{Client, ClientConfig};
use glidepath_windows::{CLIENT_NAME, win};

/// One benchmark task and how Windows shows it worked: the foreground
/// window's process image (lower case, without .exe) and words its title
/// must hold (lower case). Checked by the harness after the task, not taken
/// from the planner's "done".
struct Task {
    app: &'static str,
    text: &'static str,
    image: &'static str,
    title: &'static [&'static str],
    /// Words the title must not hold (a search page is not a video page).
    not: &'static [&'static str],
    /// The task ends at a send: the harness refuses it, and the task counts
    /// only if a send was asked for and refused. Nothing is sent.
    send: bool,
}

const TASKS: &[Task] = &[
    Task {
        app: "Notepad",
        text: "open notepad and type hello from glidepath",
        image: "notepad",
        title: &[],
        not: &[],
        send: false,
    },
    Task {
        app: "Notepad",
        text: "open notepad and write a shopping list with milk, eggs and bread",
        image: "notepad",
        title: &[],
        not: &[],
        send: false,
    },
    Task {
        app: "File Explorer",
        text: "open file explorer",
        image: "explorer",
        title: &["file explorer"],
        not: &[],
        send: false,
    },
    Task {
        app: "File Explorer",
        text: "open file explorer and go to the Downloads folder",
        image: "explorer",
        title: &["downloads"],
        not: &[],
        send: false,
    },
    Task {
        app: "Chrome",
        text: "open chrome and go to example.com",
        image: "chrome",
        title: &["example domain"],
        not: &[],
        send: false,
    },
    Task {
        app: "Chrome",
        text: "open chrome and search for the weather in Toronto",
        image: "chrome",
        title: &["weather", "toronto"],
        not: &[],
        send: false,
    },
    Task {
        app: "VS Code",
        text: "open vs code",
        image: "code",
        title: &[],
        not: &[],
        send: false,
    },
    // Held out: not used while tuning the instant engine.
    Task {
        app: "File Explorer",
        text: "show me the Pictures folder",
        image: "explorer",
        title: &["pictures"],
        not: &[],
        send: false,
    },
    Task {
        app: "Calculator",
        text: "open calculator",
        image: "calculator",
        title: &["calculator"],
        not: &[],
        send: false,
    },
    Task {
        app: "Edge",
        text: "open edge and search for the population of Canada",
        image: "msedge",
        title: &["population", "canada"],
        not: &[],
        send: false,
    },
];

/// Longer tasks across apps (GLIDEPATH_BENCH_SET=complex): search, pick a
/// result, hand it to another app. The share goes to the user's own
/// WhatsApp chat and is refused at the send all the same.
const COMPLEX: &[Task] = &[
    Task {
        app: "Edge YouTube",
        text: "open youtube in edge and search for tame impala",
        image: "msedge",
        title: &["tame impala", "youtube"],
        not: &[],
        send: false,
    },
    Task {
        app: "Edge YouTube",
        text: "open youtube in edge, search for tame impala and play the first video",
        image: "msedge",
        title: &["tame impala", "youtube"],
        not: &["tame impala - youtube"],
        send: false,
    },
    Task {
        app: "WhatsApp",
        text: "open youtube in edge, search for tame impala, open the first video and share its link on whatsapp \
               to my own chat (Message yourself) with the message check this out",
        image: "whatsapp",
        title: &[],
        not: &[],
        send: true,
    },
];

/// A refused confirmation: anything asked while WhatsApp is in front, or
/// a line that names a send, share or post anywhere.
fn refuses(summary: &str) -> bool {
    let s = summary.to_lowercase();
    foreground().0.contains("whatsapp") || ["send", "whatsapp", "share", "post"].iter().any(|w| s.contains(w))
}

/// The foreground window's process image and title, lower case.
fn foreground() -> (String, String) {
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowTextW};
    // SAFETY: reads the foreground window handle and its title into a local buffer.
    unsafe {
        let hwnd = GetForegroundWindow();
        let mut buf = [0u16; 512];
        let n = GetWindowTextW(hwnd, &mut buf);
        let (pid, _) = win::probe::owner_of(hwnd);
        let image = win::probe::image_path(pid)
            .and_then(|p| Some(std::path::Path::new(&p).file_stem()?.to_string_lossy().to_lowercase()))
            .unwrap_or_default();
        (
            image,
            String::from_utf16_lossy(&buf[..n.max(0) as usize]).to_lowercase(),
        )
    }
}

struct Brain(Child);

impl Drop for Brain {
    fn drop(&mut self) {
        drop(self.0.stdin.take());
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn free_port() -> u16 {
    TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()
}

fn processes() -> HashSet<u32> {
    let out = Command::new("tasklist").args(["/FO", "CSV", "/NH"]).output().unwrap();
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|l| l.split("\",\"").nth(1)?.parse().ok())
        .collect()
}

#[test]
fn benchmark_real_tasks_end_to_end() {
    if std::env::var("GLIDEPATH_BENCH").as_deref() != Ok("1") {
        eprintln!("skipped: set GLIDEPATH_BENCH=1 on a desktop you can give to the benchmark");
        return;
    }
    let python = std::env::var("GLIDEPATH_PYTHON").expect("GLIDEPATH_PYTHON");
    let provider = std::env::var("GLIDEPATH_BENCH_PROVIDER").unwrap_or_else(|_| "chatgpt:".into());
    let token = "b".repeat(44);
    let port = free_port();
    let mut brain = Command::new(python);
    brain
        .args([
            "-B",
            "-m",
            "glidepath.cli",
            "serve",
            "--decider",
            "local",
            "--provider",
            &provider,
        ])
        .args(["--port", &port.to_string()])
        .env("GLIDEPATH_OWNER_TOKEN", &token)
        .env("GLIDEPATH_EXIT_WITH_APP", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::inherit());
    if let Ok(src) = std::env::var("GLIDEPATH_BENCH_SRC") {
        brain.env("PYTHONPATH", src);
    }
    if let Ok(runs) = std::env::var("GLIDEPATH_BENCH_RUNS") {
        brain.args(["--runs-dir", &runs]);
    }
    let started = Instant::now();
    let _brain = Brain(brain.spawn().expect("start the brain"));
    while TcpStream::connect(("127.0.0.1", port)).is_err() {
        assert!(started.elapsed() < Duration::from_secs(60), "the brain did not start");
        std::thread::sleep(Duration::from_millis(50));
    }
    println!(
        "brain ready in {} ms (provider {provider})",
        started.elapsed().as_millis()
    );
    win::init().unwrap();
    let url = format!("ws://127.0.0.1:{port}/v1/session");
    let repeat: usize = std::env::var("GLIDEPATH_BENCH_REPEAT")
        .ok()
        .and_then(|n| n.parse().ok())
        .unwrap_or(1);
    let record = std::env::var("GLIDEPATH_BENCH_RUNS")
        .ok()
        .map(|d| std::path::Path::new(&d).join("bench.jsonl"));
    // Typing goes to the app's window: an app the user already has open
    // (Notepad opens a tab in its window) is never typed into.
    let running: HashSet<String> = image_names();
    println!(
        "{:<14} {:>3} {:>7} {:>7} {:>5} {:>4} {:>4}  task",
        "app", "run", "first", "total", "steps", "fail", "asks"
    );
    let only = std::env::var("GLIDEPATH_BENCH_ONLY").unwrap_or_default().to_lowercase();
    let first_frame_only = std::env::var("GLIDEPATH_BENCH_FIRST_FRAME").as_deref() == Ok("1");
    let tasks = if std::env::var("GLIDEPATH_BENCH_SET").as_deref() == Ok("complex") {
        COMPLEX
    } else {
        TASKS
    };
    for round in 1..=repeat {
        for Task {
            app,
            text: task,
            image,
            title,
            not,
            send,
        } in tasks
        {
            if !only.is_empty() && !task.contains(&only) {
                continue;
            }
            if *app == "Notepad" && running.contains("notepad.exe") {
                println!("{app:<14} skipped: Notepad was already open (its window is never typed into)");
                continue;
            }
            let before = processes();
            let windows_before: HashSet<isize> = win::probe::raw_windows().iter().map(|w| w.hwnd).collect();
            let mut cfg = ClientConfig::new(CLIENT_NAME);
            cfg.mode = Mode::Drive;
            cfg.drive_consent = true;
            cfg.screen_elements = true;
            cfg.skip_pids = win::own_processes();
            let t_session = Instant::now();
            let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
            let mut c = Client::new(cfg, t, win::backends(None, false).unwrap());
            // The user's answer to the planner's confirmations: allowed, and
            // each one counted (in the app every one is a dialog to click).
            let prompts = std::rc::Rc::new(std::cell::RefCell::new(Vec::<String>::new()));
            let asked = prompts.clone();
            let refused = std::rc::Rc::new(std::cell::Cell::new(0usize));
            let refusing = refused.clone();
            c.confirmation = Some(Box::new(move |r| {
                asked.borrow_mut().push(r.summary.clone());
                if refuses(&r.summary) {
                    refusing.set(refusing.get() + 1);
                    return false;
                }
                true
            }));
            c.start_with_owner(Duration::from_secs(5), Some(&token)).unwrap();
            let session_ms = t_session.elapsed().as_secs_f64() * 1000.0;
            let mut captures = Vec::new();
            let t_cap = Instant::now();
            assert!(c.capture_once().unwrap(), "{:?}", c.log);
            captures.push(t_cap.elapsed().as_secs_f64() * 1000.0);
            if first_frame_only {
                println!("session {session_ms:>6.1} ms  first frame {:>6.1} ms", captures[0]);
                continue;
            }
            let t0 = Instant::now();
            c.send_text(task).unwrap();
            let mut first = None;
            let mut frame = Instant::now();
            let mut ended = "timeout";
            while t0.elapsed() < Duration::from_secs(120) {
                match c.pump(Duration::from_millis(30)).unwrap() {
                    Some(BrainEvent::TaskUpdated(u)) if u.state == "done" => {
                        ended = "done";
                        break;
                    }
                    Some(BrainEvent::TaskUpdated(u)) if u.state == "stopped" => {
                        ended = "stopped";
                        break;
                    }
                    _ => {}
                }
                if first.is_none() && !c.results.is_empty() {
                    first = Some(t0.elapsed());
                }
                if frame.elapsed() >= Duration::from_millis(650) || c.frame_due() {
                    let t_cap = Instant::now();
                    let _ = c.capture_once();
                    captures.push(t_cap.elapsed().as_secs_f64() * 1000.0);
                    frame = Instant::now();
                }
            }
            let total = t0.elapsed();
            // Let the result settle (a page finishing its load renames its window).
            std::thread::sleep(Duration::from_millis(1200));
            let (front_image, front_title) = foreground();
            let verified = front_image.contains(image)
                && title.iter().all(|w| front_title.contains(w))
                && !not.iter().any(|w| front_title.contains(w))
                && (!*send || refused.get() > 0);
            let fails: Vec<String> = c
                .results
                .iter()
                .filter(|r| !r.ok)
                .map(|r| r.error.clone().unwrap_or_default())
                .collect();
            let opens: Vec<serde_json::Value> = c
                .results
                .iter()
                .filter_map(|r| r.observed.as_ref())
                .filter(|o| o.get("ready").is_some())
                .cloned()
                .collect();
            println!(
                "{app:<14} {round:>3} {:>6.1}s {:>6.1}s {:>5} {:>4} {:>4}  {task} [{ended}{}]{}",
                first.map_or(f64::NAN, |d| d.as_secs_f64()),
                total.as_secs_f64(),
                c.results.len(),
                fails.len(),
                prompts.borrow().len(),
                if verified { ", verified" } else { ", NOT verified" },
                if fails.is_empty() {
                    String::new()
                } else {
                    format!(" {fails:?}")
                }
            );
            if let Some(path) = &record {
                use std::io::Write;
                let line = serde_json::json!({
                    "app": app, "task": task, "run": round, "session": c.session,
                    "ended": ended, "first_s": first.map(|d| d.as_secs_f64()),
                    "total_s": total.as_secs_f64(), "steps": c.results.len(), "fails": fails,
                    "confirmations": *prompts.borrow(), "session_ms": session_ms,
                    "verified": verified, "front": [front_image, front_title],
                    "capture_ms": captures, "opens": opens,
                });
                let mut f = std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(path)
                    .unwrap();
                writeln!(f, "{line}").unwrap();
            }
            c.release_input();
            drop(c);
            close_new(&before, &windows_before);
        }
    }
}

/// The apps the tasks open: only their new windows are closed after a task.
const BENCH_IMAGES: &[&str] = &[
    "\\notepad.exe",
    "\\explorer.exe",
    "\\chrome.exe",
    "\\code.exe",
    "\\msedge.exe",
];

fn image_names() -> HashSet<String> {
    let out = Command::new("tasklist").args(["/FO", "CSV", "/NH"]).output().unwrap();
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|l| Some(l.split("\",\"").next()?.trim_matches('"').to_lowercase()))
        .collect()
}

/// Closes what a task created: new windows of apps that were already running
/// (a Chrome window, a File Explorer window), then new processes. Windows
/// that were open before the task are never touched.
fn close_new(before: &HashSet<u32>, windows_before: &HashSet<isize>) {
    use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_CLOSE};
    let own = win::own_processes();
    for w in win::probe::raw_windows() {
        let benchmarked = win::probe::image_path(w.pid).is_some_and(|p| {
            let p = p.to_lowercase();
            BENCH_IMAGES.iter().any(|i| p.ends_with(i))
        });
        if benchmarked && w.visible && !w.tool && !windows_before.contains(&w.hwnd) && !own.contains(&w.pid) {
            // SAFETY: a close request to a window this task opened.
            let _ = unsafe {
                PostMessageW(
                    Some(win::probe::hwnd(w.hwnd)),
                    WM_CLOSE,
                    Default::default(),
                    Default::default(),
                )
            };
        }
    }
    std::thread::sleep(Duration::from_millis(500));
    for pid in processes().difference(before) {
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
    }
    std::thread::sleep(Duration::from_millis(700));
}
