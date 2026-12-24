//! The client against the real Python brain with the scripted fake model
//! (`fake:demo`), over a loopback WebSocket. Fake OS backends: nothing on
//! this machine is captured or touched.
//!
//! Runs when GLIDEPATH_PYTHON points at a Python with the brain installed
//! (`make test-clients` sets it); skipped otherwise.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use glidepath_client_core::fakes;
use glidepath_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use glidepath_client_core::protocol::{BrainEvent, Mode};
use glidepath_client_core::safety::ConfirmPolicy;
use glidepath_client_core::transport::WsTransport;
use glidepath_client_core::{Client, ClientConfig};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

struct FakeBrain {
    child: Child,
    url: String,
}

impl Drop for FakeBrain {
    fn drop(&mut self) {
        drop(self.child.stdin.take()); // the script exits when stdin closes
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn repo() -> PathBuf {
    // No canonicalize: on Windows it yields a \\?\ path some tools reject.
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn brain() -> Option<FakeBrain> {
    brain_with_owner(None)
}

/// The brain as the desktop app starts it: with the app's owner token.
fn brain_with_owner(owner: Option<&str>) -> Option<FakeBrain> {
    brain_with(owner, None)
}

/// `script`: what the scripted planner answers, instead of the demo.
fn brain_with(owner: Option<&str>, script: Option<&std::path::Path>) -> Option<FakeBrain> {
    let Ok(python) = std::env::var("GLIDEPATH_PYTHON") else {
        eprintln!("skipped: set GLIDEPATH_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = repo();
    let data = root.join(".scratch/fake-brain");
    std::fs::create_dir_all(&data).unwrap();
    let mut command = Command::new(python);
    if let Some(token) = owner {
        command.env("GLIDEPATH_OWNER_TOKEN", token);
    }
    if let Some(path) = script {
        command.env("GLIDEPATH_FAKE_SCRIPT_FILE", path);
    }
    let mut child = command
        .arg(root.join("clients/scripts/fake_brain.py"))
        .arg("--data-dir")
        .arg(&data)
        .args(script.map(|_| "--provider=fake:script"))
        .current_dir(&root)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"));
    Some(FakeBrain {
        child,
        url: format!("ws://127.0.0.1:{port}/v1/session"),
    })
}

fn run_demo(c: &mut Client<WsTransport>) {
    c.capture_once().unwrap();
    c.send_text("show me a dry run").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut last = Instant::now();
    while Instant::now() < deadline {
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            return;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    panic!("task did not finish: results {:?} log {:?}", c.results, c.log);
}

#[test]
fn dry_run_demo_with_the_real_brain_posts_nothing() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(ClientConfig::new("glidepath-test/0.1"), t, backends);
    let created = c.start(Duration::from_secs(5)).unwrap();
    assert_eq!(created.brain, "glidepath/0.2");
    run_demo(&mut c);
    let lines: Vec<&str> = c.results.iter().map(|r| r.cmd_id.as_str()).collect();
    assert!(c.results.len() >= 4, "{lines:?}");
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let click = c.results.iter().find(|r| {
        r.observed
            .as_ref()
            .is_some_and(|o| o["planned"].to_string().contains("mouse_down"))
    });
    assert!(click.is_some(), "the demo click was planned: {:?}", c.results);
    assert!(c.said.iter().any(|s| s.contains("dry run")), "{:?}", c.said);
    assert!(h.posted.borrow().is_empty(), "dry-run posts nothing");
}

#[test]
fn runner_distinguishes_a_connection_check_from_an_unfinished_request() {
    use glidepath_client_core::runner::{Args, parse_args, run};

    let Some(b) = brain() else { return };
    let mut args = parse_args(&["--fake".into(), "--brain".into(), b.url.clone()]).unwrap();
    let request = |args: &Args| run("glidepath-test/0.1", args, fakes::backends(None).0);
    args.seconds = 0;
    assert!(request(&args).is_ok());
    args.text = Some("show me a dry run".into());
    assert_eq!(request(&args).unwrap_err(), "timed out before the task ended");

    // A typed click has no pointer. The brain stops this instant task before it can act.
    args.text = Some("click".into());
    args.seconds = 5;
    assert_eq!(request(&args).unwrap_err(), "task stopped");
}

#[test]
fn runner_takes_the_largest_seconds_without_overflowing() {
    // --seconds is a budget, not a deadline added to Instant::now().
    let Some(b) = brain() else { return };
    let args: Vec<String> = ["--fake", "--brain", &b.url, "--text", "show me a dry run"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let mut a = glidepath_client_core::runner::parse_args(&args).unwrap();
    a.seconds = u64::MAX;
    let out = glidepath_client_core::runner::run("glidepath-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
}

#[test]
fn the_binaries_runner_finishes_the_demo() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = glidepath_client_core::runner::parse_args(&args).unwrap();
    let out = glidepath_client_core::runner::run("glidepath-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out[0].starts_with("session s_"), "{out:?}");
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
    assert!(
        !out.iter().any(|l| l.contains("ok=false") || l.contains("timed out")),
        "{out:?}"
    );
}

#[test]
fn the_runner_stops_on_escape_twice_from_the_monitor() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = glidepath_client_core::runner::parse_args(&args).unwrap();
    // The user presses Esc twice on the monitor's second poll.
    let mut polls = 0;
    let esc = |t| glidepath_client_core::safety::UserEvent {
        kind: glidepath_client_core::safety::UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    let hooks = glidepath_client_core::runner::RunHooks {
        target: glidepath_client_core::runner::FAKE_TARGET,
        user_events: Box::new(move || {
            polls += 1;
            if polls == 2 { vec![esc(1.0), esc(1.3)] } else { vec![] }
        }),
        focus_events: None,
        window_events: None,
    };
    let out =
        glidepath_client_core::runner::run_with("glidepath-test/0.1", &a, fakes::backends(None).0, hooks).unwrap();
    assert!(out.iter().any(|l| l == "stopped: Esc pressed twice"), "{out:?}");
    assert!(!out.iter().any(|l| l.contains("timed out")), "{out:?}");
}

#[test]
fn private_background_demo_with_the_real_brain_stays_on_the_target() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(Some(APP));
    h.tree.borrow_mut().push(AxNode {
        role: "button".into(),
        title: Some("Search".into()),
        enabled: true,
        owner: Some(APP),
        rect: [600, 300, 80, 30],
        ..Default::default()
    });
    // The text field the demo clicks before it types.
    h.tree.borrow_mut().push(AxNode {
        role: "field".into(),
        title: Some("Message".into()),
        enabled: true,
        owner: Some(APP),
        rect: [540, 340, 200, 40],
        ..Default::default()
    });
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: APP,
        name: "FixtureApp".into(),
    };
    // This client reports no keyboard focus and cannot approve (Deny). The
    // demo clicks the text field under (640, 360) and types a phrase with
    // spaces: the click names the focus (a "field"), so nothing asks.
    assert_eq!(cfg.confirm, ConfirmPolicy::Deny);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    c.start(Duration::from_secs(5)).unwrap();
    run_demo(&mut c);
    assert!(!c.log.iter().any(|l| l.starts_with("confirm ")), "{:?}", c.log);
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let posted = h.posted.borrow();
    assert!(!posted.is_empty(), "background input went to the fake target");
    assert!(posted.iter().all(|(m, _)| *m == Mode::Background));
    assert!(h.ax_reads.borrow().iter().all(|r| *r == APP));
    assert!(!c.log.iter().any(|l| l.starts_with("brain error")), "{:?}", c.log);
}

/// Take over (Drive) is granted only to the app that started the brain: a
/// session that presents its owner token gets Drive, any other is refused.
#[test]
fn drive_is_granted_only_with_the_owner_token_of_the_app_that_started_the_brain() {
    let token = "o".repeat(44);
    let Some(b) = brain_with_owner(Some(&token)) else {
        return;
    };
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;

    let (backends, h) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut stranger = Client::new(cfg.clone(), t, backends);
    assert!(
        stranger.start(Duration::from_secs(5)).is_err(),
        "Drive without the owner token is refused"
    );

    let (backends, _) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut wrong = Client::new(cfg.clone(), t, backends);
    assert!(
        wrong
            .start_with_owner(Duration::from_secs(5), Some(&"x".repeat(44)))
            .is_err(),
        "a wrong token is refused"
    );

    let (backends, _) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut app = Client::new(cfg, t, backends);
    let created = app.start_with_owner(Duration::from_secs(5), Some(&token)).unwrap();
    assert_eq!(created.brain, "glidepath/0.2");
    // The session is in Drive: a request reaches the planner, and the scripted
    // demo planner then declines to act outside dry-run, by design.
    app.capture_once().unwrap();
    app.send_text("write a shopping list for the week").unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    let mut refusal = None;
    while Instant::now() < deadline && refusal.is_none() {
        if let Some(BrainEvent::Error(e)) = app.pump(Duration::from_millis(100)).unwrap() {
            refusal = Some(e);
        }
    }
    let refusal = refusal.expect("the planner answered the Drive request");
    assert_eq!(refusal.code, "dry_run_only", "{refusal:?}");
    assert!(h.posted.borrow().is_empty(), "nothing was clicked or typed");
}

/// Live mode against the real brain with its scripted live model
/// (`fake:fixture`): speech then silence ends an utterance, the model's act
/// lines are grounded on the focused app's controls through `ax.query` and
/// come back as commands, all on the whole screen with no app bound.
#[test]
fn live_mode_hears_an_utterance_and_acts_on_the_focused_app() {
    use glidepath_client_core::privacy::{AxNode, WindowInfo};
    let token = "l".repeat(44);
    let Some(b) = brain_with_owner(Some(&token)) else {
        return;
    };
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![WindowInfo {
        owner: APP,
        rect: [0.0, 0.0, 1280.0, 800.0],
        on_screen: true,
    }];
    backends.capture = Box::new(capture);
    let node = |role: &str, title: &str, rect| AxNode {
        role: role.into(),
        title: Some(title.into()),
        enabled: true,
        owner: Some(APP),
        rect,
        ..Default::default()
    };
    h.tree.borrow_mut().extend([
        node("field", "Search field", [100, 40, 400, 30]),
        node("button", "First result", [100, 120, 400, 30]),
        node("button", "Second result", [100, 160, 400, 30]),
    ]);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.screen_elements = true;
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    c.start_with_owner(Duration::from_secs(5), Some(&token)).unwrap();
    c.capture_once().unwrap();
    c.start_live(Some("fake:fixture"), false).unwrap();

    let deadline = Instant::now() + Duration::from_secs(10);
    let on = loop {
        assert!(Instant::now() < deadline, "no live.state: {:?}", c.log);
        if let Some(BrainEvent::LiveState(s)) = c.pump(Duration::from_millis(100)).unwrap() {
            break s;
        }
    };
    assert!(on.on, "{on:?}");

    // 300 ms of "speech" (a loud square wave), then 600 ms of silence, in 50 ms frames.
    let loud: Vec<u8> = (0..1200)
        .flat_map(|i| if i % 40 < 20 { 12000i16 } else { -12000i16 }.to_le_bytes())
        .collect();
    let quiet = vec![0u8; 2400];
    let mut seq = 0;
    for frame in std::iter::repeat_n(&loud, 6).chain(std::iter::repeat_n(&quiet, 12)) {
        seq += 1;
        c.send_audio(seq, frame).unwrap();
        c.pump(Duration::from_millis(50)).unwrap();
    }
    let deadline = Instant::now() + Duration::from_secs(15);
    let mut last = Instant::now();
    while c.results.len() < 3 {
        assert!(
            Instant::now() < deadline,
            "the live model did not act: {:?} {:?}",
            c.results,
            c.log
        );
        c.pump(Duration::from_millis(100)).unwrap();
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    let planned: Vec<String> = c
        .results
        .iter()
        .map(|r| {
            r.observed
                .as_ref()
                .map(|o| o["planned"].to_string())
                .unwrap_or_default()
        })
        .collect();
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    assert!(
        planned[0].contains("mouse_down"),
        "click on the search field: {planned:?}"
    );
    assert!(planned[1].contains("unicode 3 chars"), "type \"Jev\": {planned:?}");
    assert!(h.posted.borrow().is_empty(), "dry-run posts nothing");
    assert!(
        h.ax_reads.borrow().iter().all(|b| *b == APP),
        "only the focused app was read"
    );
    // Typed into the same conversation: the live model answers, no task starts.
    c.send_live_text("the second one, please").unwrap();
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        assert!(Instant::now() < deadline, "no answer to typed text: {:?}", c.log);
        match c.pump(Duration::from_millis(100)).unwrap() {
            Some(BrainEvent::LiveTranscript(t)) if t.role == "agent" && t.is_final => break,
            Some(BrainEvent::Error(e)) => panic!("{e:?}"),
            Some(BrainEvent::TaskUpdated(t)) => panic!("a task started: {t:?}"),
            _ => {}
        }
    }
    c.stop_live().unwrap();
}

/// Teach me with the real brain: the planner's drawings go through the
/// brain's own checks, come back as commands and land on the overlay, on the
/// element they name; the brain hears that the user cleared them.
#[test]
fn the_real_brain_draws_on_the_overlay_in_guide_mode() {
    use glidepath_client_core::draw::{Change, Mark};
    use glidepath_client_core::privacy::{AxNode, WindowInfo};
    use glidepath_client_core::safety::{UserEvent, UserEventKind};
    use std::{cell::RefCell, rc::Rc};

    let script = repo().join(".scratch/draw-script.txt");
    std::fs::create_dir_all(script.parent().unwrap()).unwrap();
    std::fs::write(
        &script,
        "circle #1 \"Press Save\" color=green @save keep\nstep 1 40 60 \"Start here\"\nanswer \"## Saving\\nPress **Save** to keep it.\"\nsay \"Press Save.\"\ndone\n",
    )
    .unwrap();
    let Some(b) = brain_with(None, Some(&script)) else {
        return;
    };
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![WindowInfo {
        owner: APP,
        rect: [0.0, 0.0, 1280.0, 800.0],
        on_screen: true,
    }];
    backends.capture = Box::new(capture);
    h.tree.borrow_mut().push(AxNode {
        role: "button".into(),
        title: Some("Save".into()),
        enabled: true,
        owner: Some(APP),
        rect: [600, 400, 80, 30],
        ..Default::default()
    });
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.mode = Mode::Guide;
    cfg.screen_elements = true;
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    let marks: Rc<RefCell<Vec<Mark>>> = Rc::default();
    let sink = marks.clone();
    c.drawer = Some(Box::new(move |change| {
        if let Change::Add(m) = change {
            sink.borrow_mut().push(m.clone());
        }
    }));
    c.start(Duration::from_secs(5)).unwrap();
    c.capture_once().unwrap();
    c.send_text("where do I save this?").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut last = Instant::now();
    while marks.borrow().len() < 3 {
        assert!(
            Instant::now() < deadline,
            "{:?} {:?} {:?}",
            marks.borrow(),
            c.results,
            c.log
        );
        c.pump(Duration::from_millis(100)).unwrap();
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    let marks = marks.borrow();
    let circle = marks.iter().find(|m| m.shape == "circle").expect("a circle");
    let [a, z] = [circle.points[0], circle.points[1]];
    assert!(
        a[0] < 600.0 && a[1] < 400.0 && z[0] > 680.0 && z[1] > 430.0,
        "{circle:?}"
    );
    assert_eq!((circle.text.as_deref(), circle.life_ms), (Some("Press Save"), None));
    let answer = marks.iter().find(|m| m.shape == "answer").expect("an answer");
    assert_eq!(answer.text.as_deref(), Some("## Saving\nPress **Save** to keep it."));
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    c.on_user_event(UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t: 1.0,
    })
    .unwrap();
    // The brain takes the report: no protocol error comes back.
    for _ in 0..5 {
        if let Some(BrainEvent::Error(e)) = c.pump(Duration::from_millis(100)).unwrap() {
            panic!("{e:?}");
        }
    }
    assert!(h.posted.borrow().is_empty(), "nothing was clicked or typed");
}

#[test]
fn a_demonstration_comes_back_as_a_routine_or_in_words_why_not() {
    use glidepath_client_core::demo::{Input, Seen};
    let Some(b) = brain() else { return };
    let node = |role: &str, title: &str, x: i64| AxNode {
        role: role.into(),
        title: Some(title.into()),
        enabled: true,
        owner: Some(APP),
        rect: [x, 100, 80, 30],
        ..Default::default()
    };
    let show = |clicks: &[f64]| {
        let (backends, h) = fakes::backends(Some(APP));
        *h.tree.borrow_mut() = vec![node("button", "Library", 0), node("field", "Search songs", 100)];
        let mut cfg = ClientConfig::new("glidepath-test/0.1");
        (cfg.routines, cfg.learn) = (Some(vec![]), true);
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "Player".into(),
        };
        let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
        let mut c = Client::new(cfg, t, backends);
        assert!(c.start(Duration::from_secs(5)).unwrap().routines_learn);
        let mut d = c.demonstrate("find tame impala").unwrap();
        for (i, x) in clicks.iter().enumerate() {
            let t = i as f64;
            let input = Input::Click { x: *x, y: 110.0 };
            c.watch(&mut d, [Seen { input, t }], t);
        }
        h.tree.borrow_mut()[1].value = Some("tame impala".into());
        c.watch(
            &mut d,
            [Seen {
                input: Input::Typed,
                t: 9.0,
            }],
            9.0,
        );
        h.tree.borrow_mut().push(node("button", "Shuffle", 200));
        c.end_demonstration(&mut d).unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline {
            match c.pump(Duration::from_millis(100)).unwrap() {
                Some(BrainEvent::RoutineReview(r)) => return r,
                Some(BrainEvent::Error(e)) => panic!("{e:?}"),
                _ => {}
            }
        }
        panic!("no answer: {:?}", c.log);
    };
    let review = show(&[10.0, 110.0]);
    assert_eq!(review.reason, None);
    assert_eq!(
        review.routine.unwrap(),
        serde_json::json!({
            "request": "find tame impala",
            "target": "Player",
            "steps": [
                {"action": "press", "role": "button", "label": "Library"},
                {"action": "type", "role": "field", "label": "Search songs", "word": 2, "words": 2},
            ],
            "before": [{"role": "field", "title": "Search songs"}],
            "after": {"appeared": [{"role": "button", "title": "Shuffle"}]},
        })
    );
    let review = show(&[]);
    assert!(review.routine.is_none());
    assert!(review.reason.unwrap().contains("only the AI can do"));
}
