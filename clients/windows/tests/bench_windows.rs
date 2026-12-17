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

const TASKS: &[(&str, &str)] = &[
    ("Notepad", "open notepad and type hello from glidepath"),
    (
        "Notepad",
        "open notepad and write a shopping list with milk, eggs and bread",
    ),
    ("File Explorer", "open file explorer"),
    ("File Explorer", "open file explorer and go to the Downloads folder"),
    ("Chrome", "open chrome and go to example.com"),
    ("Chrome", "open chrome and search for the weather in Toronto"),
    ("VS Code", "open vs code"),
];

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
    println!(
        "{:<14} {:>8} {:>8} {:>6} {:>6}  task",
        "app", "first", "total", "steps", "fail"
    );
    for (app, task) in TASKS {
        let before = processes();
        let mut cfg = ClientConfig::new(CLIENT_NAME);
        cfg.mode = Mode::Drive;
        cfg.drive_consent = true;
        cfg.screen_elements = true;
        cfg.skip_pids = win::own_processes();
        let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
        let mut c = Client::new(cfg, t, win::backends(None, false).unwrap());
        // The user's answer to the planner's confirmations: allowed, and each
        // one counted and shown (in the app every one is a dialog to click).
        let prompts = std::rc::Rc::new(std::cell::RefCell::new(Vec::<String>::new()));
        let asked = prompts.clone();
        c.confirmation = Some(Box::new(move |r| {
            asked.borrow_mut().push(r.summary.clone());
            true
        }));
        c.start_with_owner(Duration::from_secs(5), Some(&token)).unwrap();
        assert!(c.capture_once().unwrap(), "{:?}", c.log);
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
                let _ = c.capture_once();
                frame = Instant::now();
            }
        }
        let total = t0.elapsed();
        let fails: Vec<String> = c
            .results
            .iter()
            .filter(|r| !r.ok)
            .map(|r| r.error.clone().unwrap_or_default())
            .collect();
        println!(
            "{app:<14} {:>7.1}s {:>7.1}s {:>6} {:>6}  {task} [{ended}]{}",
            first.map_or(f64::NAN, |d| d.as_secs_f64()),
            total.as_secs_f64(),
            c.results.len(),
            fails.len(),
            if fails.is_empty() {
                String::new()
            } else {
                format!(" {fails:?}")
            }
        );
        for p in prompts.borrow().iter() {
            println!("{:<14} confirmation asked: {p}", "");
        }
        c.release_input();
        drop(c);
        // Close what this task started (a new Notepad, a new Explorer
        // process); apps that were already running keep their windows.
        for pid in processes().difference(&before) {
            let _ = Command::new("taskkill")
                .args(["/PID", &pid.to_string(), "/T", "/F"])
                .output();
        }
        std::thread::sleep(Duration::from_millis(700));
    }
}
