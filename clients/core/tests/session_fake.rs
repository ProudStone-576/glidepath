//! A whole client session against a scripted brain in memory, with the fake
//! OS backends. Nothing on this machine is captured or touched.

use std::cell::RefCell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use glidepath_client_core::backend::{AxAction, Focused};
use glidepath_client_core::draw::Change;
use glidepath_client_core::fakes::{self, FakeHandles};
use glidepath_client_core::media;
use glidepath_client_core::privacy::{AxNode, CaptureScope, TargetBinding, WindowInfo};
use glidepath_client_core::protocol::*;
use glidepath_client_core::safety::{ConfirmPolicy, Decision, UserEvent, UserEventKind};
use glidepath_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use glidepath_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const T: Duration = Duration::from_millis(200);

struct Brain(MemTransport);

impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }
    /// The next text event from the client (binary frames are returned as `media`).
    fn next(&mut self) -> (String, Value) {
        match self.0.recv(T).unwrap().expect("client sent nothing") {
            Incoming::Text(t) => {
                let v: Value = serde_json::from_str(&t).unwrap();
                (v["type"].as_str().unwrap().to_string(), v["data"].clone())
            }
            Incoming::Binary(b) => {
                let (kind, ts, seq, _) = media::decode(&b).unwrap();
                ("media".into(), json!({"kind": kind as u8, "ts": ts, "seq": seq}))
            }
            Incoming::Closed => panic!("closed"),
        }
    }
    /// The next event of `kind`. State reports in between are skipped: they
    /// go out with frames and after commands (see the client_state tests).
    fn expect(&mut self, kind: &str) -> Value {
        loop {
            let (k, d) = self.next();
            if k == "client.state" {
                continue;
            }
            assert_eq!(k, kind, "{d}");
            return d;
        }
    }
    /// Nothing more was sent, state reports aside.
    fn idle(&mut self) -> bool {
        loop {
            match self.0.recv(Duration::from_millis(20)).unwrap() {
                None => return true,
                Some(Incoming::Text(t)) if is_state(&t) => {}
                Some(_) => return false,
            }
        }
    }
    /// The next state report, skipping frames and tables before it.
    fn state(&mut self) -> Value {
        loop {
            if let (k, d) = self.next()
                && k == "client.state"
            {
                return d;
            }
        }
    }
}

/// Pump (and `step` before each time) until the client reports its state, so
/// a busy machine that stalls for a moment changes nothing.
fn next_state(c: &mut Client<MemTransport>, brain: &mut Brain, mut step: impl FnMut()) -> Value {
    let deadline = Instant::now() + Duration::from_secs(10);
    while Instant::now() < deadline {
        step();
        c.pump(Duration::from_millis(10)).unwrap();
        while let Some(m) = brain.0.recv(Duration::from_millis(1)).unwrap() {
            if let Incoming::Text(t) = m
                && let Ok(v) = serde_json::from_str::<Value>(&t)
                && v["type"] == "client.state"
            {
                return v["data"].clone();
            }
        }
    }
    panic!("the client never reported its state");
}

fn session(mode: Mode, private: bool) -> (Client<MemTransport>, Brain, FakeHandles) {
    let (client_end, brain_end) = mem_pair();
    let (backends, handles) = fakes::backends(private.then_some(APP));
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = mode;
    if private {
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "FixtureApp".into(),
        };
    }
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert_eq!(create["mode"], json!(mode.as_str()));
    (c, brain, handles)
}

fn command(brain: &mut Brain, c: &mut Client<MemTransport>, cmds: Value) -> Vec<Value> {
    brain.say("computer.commands", json!({ "cmds": cmds }));
    c.pump(T).unwrap();
    brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone()
}

fn button(title: &str, rect: [i64; 4], enabled: bool) -> AxNode {
    AxNode {
        role: "button".into(),
        title: Some(title.into()),
        enabled,
        owner: Some(APP),
        rect,
        ..Default::default()
    }
}

#[test]
fn frames_say_they_were_captured_after_the_inputs_before_them() {
    // The brain's settle counts a frame captured after a command's `at` as
    // showing that command, even when the frame beats the acknowledgement.
    let (mut c, mut brain, _h) = session(Mode::DryRun, false);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let first = brain.expect("media.frame.meta")["captured"].as_f64().unwrap();
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"}]),
    );
    let at = r[0]["at"].as_f64().unwrap();
    assert!(first <= at);
    std::thread::sleep(Duration::from_millis(2));
    assert!(c.capture_once().unwrap());
    let ts = brain.expect("media")["ts"].as_f64().unwrap();
    let captured = brain.expect("media.frame.meta")["captured"].as_f64().unwrap();
    assert!(at < captured && captured <= ts, "{at} < {captured} <= {ts}");
}

#[test]
fn posted_input_asks_for_two_quick_frames_then_the_usual_pace() {
    // After a click the host captures at about 70 ms and 250 ms, so the
    // planner sees the reaction without waiting a whole capture interval.
    let (mut c, mut brain, _h) = session(Mode::Background, true);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    brain.expect("ax.elements");
    assert!(!c.frame_due(), "nothing posted yet");
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "background"}]),
    );
    assert_eq!(r[0]["ok"], json!(true), "{r:?}");
    assert!(!c.frame_due(), "too soon");
    std::thread::sleep(Duration::from_millis(80));
    assert!(c.frame_due());
    assert!(c.capture_once().unwrap());
    assert!(!c.frame_due(), "the first follow-up was sent");
    std::thread::sleep(Duration::from_millis(180));
    assert!(c.frame_due());
    assert!(c.capture_once().unwrap());
    std::thread::sleep(Duration::from_millis(300));
    assert!(!c.frame_due(), "back to the host's pace");
}

#[test]
fn commands_inherit_the_batch_frame_unless_they_name_their_own() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    assert!(c.capture_once().unwrap());
    assert_eq!(brain.expect("media")["seq"], 1);
    brain.expect(ev::FRAME_META);
    let mut send = |batch| {
        brain.say(ev::COMMANDS, batch);
        c.pump(T).unwrap();
        brain.expect(ev::COMMAND_RESULTS)["results"].take()
    };

    let results = send(json!({"frame_seq": 1, "cmds": [
        {"cmd_id": "batch", "line": "click 10 20"},
        {"cmd_id": "legacy", "line": "click 10 20", "seq": 99},
        {"cmd_id": "own", "line": "click 10 20", "frame_seq": 0, "seq": 1}
    ]}));
    assert_eq!(results[0]["ok"], true, "{results}");
    assert_eq!(results[0]["observed"]["planned"][0], "mouse_move 10.5 20.5");
    assert_eq!(results[1]["ok"], true);
    assert_eq!(results[2]["error"], "no_frame_mapping");

    let results = send(json!({"frame_seq": 99, "cmds": [
        {"cmd_id": "override", "line": "click 10 20", "frame_seq": 1},
        {"cmd_id": "unavailable", "line": "click 10 20", "seq": 1}
    ]}));
    assert_eq!(results[0]["ok"], true);
    assert_eq!(results[1]["error"], "no_frame_mapping");

    let results = send(json!({"cmds": [
        {"cmd_id": "legacy", "line": "click 10 20", "seq": 1},
        {"cmd_id": "missing", "line": "click 10 20"}
    ]}));
    assert_eq!(results[0]["ok"], true);
    assert_eq!(results[1]["error"], "no_frame_mapping");
    assert!(h.posted.borrow().is_empty());
}

#[test]
fn full_screen_dry_run_plans_and_posts_nothing() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    assert!(c.capture_once().unwrap());
    assert_eq!(brain.expect("media")["seq"], json!(1));
    let meta = brain.expect("media.frame.meta");
    assert_eq!((meta["width"].clone(), meta.get("region")), (json!(1280), None));
    assert!(brain.idle(), "no element table without a bound target");
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c2", "line": "type \"hello\"", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c3", "line": "say \"hi\"", "frame_seq": 1, "mode": "dry-run"},
            {"cmd_id": "c4", "line": "click 640 360", "frame_seq": 99, "mode": "dry-run"},
            {"cmd_id": "c5", "line": "click 640 360", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c6", "line": "press #1", "frame_seq": 1, "mode": "dry-run", "element": {"table": "t1", "n": 1}},
        ]),
    );
    assert_eq!(r[0]["observed"]["via"], json!("dry-run"));
    assert_eq!(
        r[0]["observed"]["planned"],
        json!(["mouse_move 640.5 360.5", "mouse_down left", "mouse_up left"])
    );
    assert_eq!(r[1]["observed"]["planned"], json!(["unicode 5 chars"]));
    assert_eq!(r[2]["observed"]["via"], json!("noop"));
    assert_eq!(r[3]["error"], json!("no_frame_mapping"));
    assert!(r[4]["error"].as_str().unwrap().starts_with("bad_command: mode drive"));
    assert_eq!(r[5]["error"], json!("no_target_app"));
    assert!(h.posted.borrow().is_empty(), "dry-run never posts");
    assert!(h.ax_reads.borrow().is_empty(), "no app is read without a target");
}

#[test]
fn confirmations_are_denied_and_queries_never_read_other_apps() {
    let (mut c, mut brain, h) = session(Mode::DryRun, false);
    assert_eq!(c.cfg.confirm, ConfirmPolicy::Deny);
    brain.say(
        "confirm.request",
        json!({"confirm_id": "k1", "cmd_id": "c1", "summary": "press return (send)", "countdown_s": 60}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("confirm.reply"),
        json!({"confirm_id": "k1", "approved": false})
    );
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("ax.result"),
        json!({"query_id": "q1", "app": null, "elements": []})
    );
    assert!(h.ax_reads.borrow().is_empty());
}

#[test]
fn private_background_session_acts_on_the_target_without_the_pointer() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    h.tree.borrow_mut().extend([
        button("Search", [600, 300, 80, 30], true),
        button("Later", [100, 100, 80, 30], false),
    ]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert_eq!(meta["region"], json!([92.0, 92.0, 816.0, 516.0]));
    assert_eq!(meta["windows"], json!(1));
    let table = brain.expect("ax.elements");
    assert_eq!(table["table"], json!("t1"));
    assert_eq!(table["elements"][0]["title"], json!("Search"));
    assert_eq!(table["elements"][1]["enabled"], json!(false));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert_eq!(brain.expect("ax.elements")["unchanged"], json!(true));

    let el = |n| json!({"table": "t1", "n": n});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c2", "line": "type #1 \"Jev\"", "frame_seq": 2, "mode": "background", "element": el(1)},
            {"cmd_id": "c3", "line": "press #2", "frame_seq": 2, "mode": "background", "element": el(2)},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 2, "mode": "background", "element": {"table": "t9", "n": 1}},
            {"cmd_id": "c5", "line": "click 10 10", "frame_seq": 2, "mode": "background"},
        ]),
    );
    assert_eq!(r[0]["observed"]["via"], json!("ax-press"));
    assert_eq!(r[1]["observed"]["via"], json!("ax-insert"));
    assert_eq!(r[2]["error"], json!("element_disabled"));
    assert_eq!(r[3]["error"], json!("stale_target"));
    assert_eq!(r[4]["observed"]["via"], json!("pid-events"));
    assert_eq!(h.acted.borrow().len(), 2);
    assert!(h.posted.borrow().iter().all(|(m, _)| *m == Mode::Background));

    // The element moved: the old table no longer holds.
    h.tree.borrow_mut()[0].rect = [10, 10, 80, 30];
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c6", "line": "press #1", "frame_seq": 2, "mode": "background", "element": el(1)}]),
    );
    assert_eq!(r[0]["error"], json!("stale_target"));
    // Queries answer with the target's elements only.
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    let res = brain.expect("ax.result");
    assert_eq!(res["app"], json!("FixtureApp"));
    assert_eq!(res["elements"].as_array().unwrap().len(), 2);
    assert!(h.ax_reads.borrow().iter().all(|b| *b == APP));
}

#[test]
fn background_refuses_focus_stealing_element_lines_and_says_why() {
    // #747: in Background mode a focus line, or a press on a text field (which
    // focuses it), would pull the target to the front. The client refuses it
    // before the backend is called, and the refusal goes back to the brain as
    // a failed result with a reason, never dropped.
    let (mut c, mut brain, h) = session(Mode::Background, true);
    let field = AxNode {
        role: "field".into(),
        title: Some("Name".into()),
        enabled: true,
        owner: Some(APP),
        rect: [300, 400, 200, 30],
        ..Default::default()
    };
    h.tree
        .borrow_mut()
        .extend([button("Search", [600, 300, 80, 30], true), field]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    let table = brain.expect("ax.elements");
    assert_eq!(table["elements"][0]["title"], json!("Search"));
    assert_eq!(table["elements"][1]["role"], json!("field"));

    let el = |n| json!({"table": "t1", "n": n});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "focus #1", "frame_seq": 1, "mode": "background", "element": el(1)},
            {"cmd_id": "c2", "line": "press #2", "frame_seq": 1, "mode": "background", "element": el(2)},
            {"cmd_id": "c3", "line": "focus #2", "frame_seq": 1, "mode": "background", "element": el(2)},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 1, "mode": "background", "element": el(1)},
            {"cmd_id": "c5", "line": "type #2 \"Ada\"", "frame_seq": 1, "mode": "background", "element": el(2)},
        ]),
    );
    assert_eq!(r.len(), 5, "every line gets a result: {r:?}");
    for (i, id) in ["c1", "c2", "c3"].iter().enumerate() {
        assert_eq!(r[i]["cmd_id"], json!(id));
        assert_eq!(r[i]["ok"], json!(false), "{id} is refused: {}", r[i]);
        let why = r[i]["error"].as_str().expect("a refusal carries its reason");
        assert!(why.starts_with("background_focus: "), "{why}");
        assert!(why.contains("Drive mode"), "the reason says what to do instead: {why}");
    }
    // Pressing a button and typing into a field still run in Background.
    assert_eq!(r[3]["observed"]["via"], json!("ax-press"));
    assert_eq!(r[4]["observed"]["via"], json!("ax-insert"));
    let acted = h.acted.borrow();
    assert_eq!(acted.len(), 2, "the refused lines never reached the backend: {acted:?}");
    assert!(acted.iter().all(|(_, a)| *a != AxAction::Focus));
}

#[test]
fn private_capture_stops_for_good_when_the_pid_is_reused() {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    h.alive.borrow_mut().insert(APP.pid, 999); // same pid, another process
    assert!(!c.capture_once().unwrap());
    h.alive.borrow_mut().insert(APP.pid, APP.start_time);
    assert!(!c.capture_once().unwrap(), "latched");
    assert!(brain.idle(), "nothing sent after the guard tripped");
    assert_eq!(*h.grabs.borrow(), 2);
    assert!(c.log.iter().any(|l| l.contains("pid was reused")));
}

#[test]
fn escape_twice_nacks_and_stops_every_later_command() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    let esc = |t| UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    assert_eq!(c.on_user_event(esc(1.0)).unwrap(), Decision::Ignore);
    assert_eq!(c.on_user_event(esc(1.4)).unwrap(), Decision::KillAll);
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": [], "released": []})
    );
    assert!(c.stopped());
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "background"}]),
    );
    assert_eq!(r[0]["ok"], json!(false));
    assert!(h.posted.borrow().is_empty());
    assert!(!c.capture_once().unwrap());
}

#[test]
fn guide_mode_refuses_every_acting_command_and_posts_nothing() {
    let (mut c, mut brain, h) = session(Mode::Guide, true);
    h.tree.borrow_mut().push(button("Search", [600, 300, 80, 30], true));
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    let el = json!({"table": "t1", "n": 1});
    // A brain (buggy or compromised) sending acting lines in guide: every one refused here.
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "click 10 10", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c2", "line": "press return", "frame_seq": 1},
            {"cmd_id": "c3", "line": "type \"hi\"", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c4", "line": "press #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c5", "line": "focus #1", "frame_seq": 1, "mode": "guide", "element": el},
            {"cmd_id": "c6", "line": "scroll 10 10 0 3", "frame_seq": 1, "mode": "guide"},
            {"cmd_id": "c7", "line": "say \"It is the blue button\"", "frame_seq": 1, "mode": "guide"},
        ]),
    );
    for res in &r[..6] {
        assert_eq!(res["ok"], json!(false), "{res}");
        assert_eq!(res["error"], json!("bad_command: guide mode never acts"), "{res}");
    }
    assert_eq!(r[6]["observed"]["via"], json!("noop"), "say is not input");
    assert!(h.posted.borrow().is_empty(), "nothing posted in guide");
    assert!(h.acted.borrow().is_empty(), "no accessibility action in guide");
}

#[test]
fn windows_private_session_announces_the_selected_display_before_the_first_frame() {
    use glidepath_client_core::backend::{Capture, Frame};
    use glidepath_client_core::privacy::{CapturePlan, WindowInfo};

    struct Screens(fakes::FakeCapture);

    impl Capture for Screens {
        fn displays(&self) -> Vec<DisplayInfo> {
            let screen = |id, origin| DisplayInfo {
                id,
                origin,
                ..self.0.display.clone()
            };
            vec![
                screen(1, [0.0, 0.0]),
                screen(3, [1280.0, 0.0]),
                screen(7, [-1280.0, -200.0]),
            ]
        }
        fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
            let d = self.displays().into_iter().find(|d| d.id == display)?;
            Some([d.origin[0], d.origin[1], d.width_pt, d.height_pt])
        }
        fn windows(&self) -> Vec<WindowInfo> {
            vec![WindowInfo {
                owner: APP,
                rect: [-1280.0, -200.0, 1280.0, 800.0],
                on_screen: true,
            }]
        }
        fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
            self.0.grab(display, plan)
        }
    }

    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "test"}));
    let (mut backends, h) = fakes::backends(Some(APP));
    backends.capture = Box::new(Screens(fakes::FakeCapture {
        owner: Some(APP),
        ..Default::default()
    }));
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.scope = CaptureScope::Private {
        display: 7,
        binding: APP,
        name: "FixtureApp".into(),
    };
    let mut c = Client::new(cfg, client_end, backends);
    c.start(T).unwrap();
    let create: SessionCreate = serde_json::from_value(brain.expect("session.create")).unwrap();
    assert_eq!(create.displays.iter().map(|d| d.id).collect::<Vec<_>>(), [7, 1, 3]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert_eq!(meta["display"], 7);
    assert_eq!(meta["region"], json!([-1280.0, -200.0, 1280.0, 800.0]));
    brain.expect("ax.elements");
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "p", "line": "click 10 10", "frame_seq": 1, "mode": "dry-run"}]),
    );
    assert_eq!(r[0]["observed"]["planned"][0], "mouse_move -1269.5 -189.5");
    assert!(h.posted.borrow().is_empty());
}

#[test]
fn each_capture_cycle_reads_the_live_display_layout() {
    // Public #748: a monitor moved after startup. The session refreshes the
    // layout before it reads bounds, so the frame's region follows the
    // monitor instead of the startup coordinates (Private mode found no
    // target window there before).
    use glidepath_client_core::backend::{Capture, Frame};
    use glidepath_client_core::privacy::{CapturePlan, WindowInfo};
    use std::cell::Cell;
    use std::rc::Rc;

    struct Moving {
        inner: fakes::FakeCapture,
        /// Where the OS has the monitor now; `live` catches up on refresh.
        os: Rc<Cell<[f64; 2]>>,
        live: [f64; 2],
    }

    impl Capture for Moving {
        fn refresh(&mut self) {
            self.live = self.os.get();
        }
        fn displays(&self) -> Vec<DisplayInfo> {
            vec![DisplayInfo {
                origin: self.live,
                ..self.inner.display.clone()
            }]
        }
        fn display_bounds(&self, _display: u32) -> Option<[f64; 4]> {
            let d = &self.inner.display;
            Some([self.live[0], self.live[1], d.width_pt, d.height_pt])
        }
        fn windows(&self) -> Vec<WindowInfo> {
            // Windows are always read live, as on Windows.
            let o = self.os.get();
            vec![WindowInfo {
                owner: APP,
                rect: [o[0] + 10.0, o[1] + 10.0, 400.0, 300.0],
                on_screen: true,
            }]
        }
        fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
            self.inner.grab(display, plan)
        }
    }

    let os = Rc::new(Cell::new([0.0, 0.0]));
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "test"}));
    let (mut backends, _h) = fakes::backends(Some(APP));
    backends.capture = Box::new(Moving {
        inner: fakes::FakeCapture {
            owner: Some(APP),
            ..Default::default()
        },
        os: os.clone(),
        live: [0.0, 0.0],
    });
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: APP,
        name: "FixtureApp".into(),
    };
    let mut c = Client::new(cfg, client_end, backends);
    c.start(T).unwrap();
    brain.expect("session.create");
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(
        brain.expect("media.frame.meta")["region"],
        json!([2.0, 2.0, 416.0, 316.0])
    );
    brain.expect("ax.elements");

    // The user moves the monitor 1280 points right and 200 down. The
    // window keeps its place on it; the region (8 points of padding)
    // follows.
    os.set([1280.0, 200.0]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    assert_eq!(
        brain.expect("media.frame.meta")["region"],
        json!([1282.0, 202.0, 416.0, 316.0])
    );
}

#[test]
fn session_create_carries_the_platform() {
    let (client_end, brain_end) = mem_pair();
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(
        ClientConfig::new("glidepath-windows/0.1"),
        client_end,
        fakes::backends(None).0,
    );
    c.start(Duration::from_secs(1)).unwrap();
    assert_eq!(brain.expect("session.create")["platform"], json!("windows"));
    let (_, mut brain2) = {
        let (client_end, brain_end) = mem_pair();
        let mut b = Brain(brain_end);
        b.say("session.created", json!({"session": "s_2", "brain": "glidepath/0.2"}));
        let mut c = Client::new(
            ClientConfig::new("glidepath-test/0.1"),
            client_end,
            fakes::backends(None).0,
        );
        c.start(Duration::from_secs(1)).unwrap();
        (c, b)
    };
    assert_eq!(
        brain2.expect("session.create").get("platform"),
        None,
        "absent means macos"
    );
}

fn drive_session() -> (Client<MemTransport>, Brain, FakeHandles) {
    let (client_end, brain_end) = mem_pair();
    let (backends, handles) = fakes::backends(None);
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    (c, brain, handles)
}

fn cmd(id: &str, line: &str) -> Value {
    json!({"cmd_id": id, "line": line, "frame_seq": 1, "mode": "drive"})
}

/// A monitor that hands out one batch of user events per poll, in order.
fn monitor(polls: Vec<Vec<UserEvent>>) -> Box<dyn FnMut() -> Vec<UserEvent>> {
    let mut polls = polls.into_iter();
    Box::new(move || polls.next().unwrap_or_default())
}

const CLICK: UserEvent = UserEvent {
    kind: UserEventKind::MouseDown,
    tag: 0,
    t: 1.0,
};

fn esc(t: f64) -> UserEvent {
    UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    }
}

#[test]
fn escape_twice_releases_what_the_agent_holds() {
    let (mut c, mut brain, h) = drive_session();
    let r = command(
        &mut brain,
        &mut c,
        json!([cmd("c1", "hold control"), cmd("c2", "hold mouse")]),
    );
    assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
    assert_eq!(h.held.borrow().names(), ["control", "mouse_left"]);
    c.on_user_event(esc(1.0)).unwrap();
    // The first Esc while the agent holds keys is already a takeover: it lets go.
    let first = brain.expect("computer.input.nack");
    assert_eq!(first["scope"], json!("user-input"));
    assert_eq!(first["released"], json!(["control", "mouse_left"]));
    assert_eq!(c.on_user_event(esc(1.3)).unwrap(), Decision::KillAll);
    assert_eq!(brain.expect("computer.input.nack")["scope"], json!("escape"));
    assert!(h.held.borrow().is_empty());
    let posted = h.posted.borrow();
    let tail: Vec<String> = posted.iter().rev().take(2).map(|(_, e)| e.to_string()).collect();
    assert_eq!(
        tail,
        ["key_up control", "mouse_up left"],
        "button up, then the key, actually posted"
    );
}

#[test]
fn a_stop_mid_drag_lets_go_where_the_button_went_down() {
    // Esc twice, a takeover or exit while the agent drags: letting go over
    // whatever the pointer was dragged onto would fire it.
    let lines = ["move 10 72", "hold mouse", "move 640 360"];
    for stop in ["esc", "exit"] {
        let (mut c, mut brain, h) = drive_session();
        let batch: Vec<Value> = lines
            .iter()
            .enumerate()
            .map(|(i, l)| cmd(&format!("c{i}"), l))
            .collect();
        let r = command(&mut brain, &mut c, json!(batch));
        assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
        let down = h.posted.borrow()[0].1.to_string(); // the move before the button went down
        if stop == "esc" {
            c.on_user_event(esc(1.0)).unwrap();
        } else {
            drop(c);
        }
        let posted = h.posted.borrow();
        let tail: Vec<String> = posted.iter().rev().take(2).rev().map(|(_, e)| e.to_string()).collect();
        assert_eq!(tail, [down.as_str(), "mouse_up left"], "{stop}");
        assert!(h.held.borrow().is_empty());
    }
    // The brain's own `release all` ends the drag where the pointer is.
    let (mut c, mut brain, h) = drive_session();
    let mut batch: Vec<Value> = lines
        .iter()
        .enumerate()
        .map(|(i, l)| cmd(&format!("c{i}"), l))
        .collect();
    batch.push(cmd("c9", "release all"));
    command(&mut brain, &mut c, json!(batch));
    let posted: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(posted.len(), 4, "{posted:?}"); // no move back
    assert_eq!(posted[3], "mouse_up left");
}

#[test]
fn takeover_fires_while_a_batch_runs_and_the_rest_never_runs() {
    let (mut c, mut brain, h) = drive_session();
    // Nothing before c1; the user clicks before c2.
    c.set_user_monitor(monitor(vec![vec![], vec![CLICK]]));
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "hold shift"), cmd("c2", "press a"), cmd("c3", "press b")]}),
    );
    c.pump(T).unwrap();
    let nack = brain.expect("computer.input.nack");
    assert_eq!(
        nack,
        json!({"scope": "user-input", "cmd_ids": ["c2", "c3"], "released": ["shift"]})
    );
    let results = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(results[0]["ok"], json!(true));
    for r in &results[1..] {
        assert_eq!(r["error"], json!("bad_command: interrupted by the user"));
    }
    let keys: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(
        keys,
        ["key_down shift", "key_up shift"],
        "c2 and c3 never posted, shift let go"
    );
}

#[test]
fn escape_twice_mid_batch_stops_before_the_next_command_in_any_mode() {
    // Background: takeover is off, Esc twice still stops the batch at once.
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    c.set_user_monitor(monitor(vec![vec![], vec![esc(1.0), esc(1.2)]]));
    let bg = |id: &str, n: u32| json!({"cmd_id": id, "line": format!("click {n} {n}"), "frame_seq": 1, "mode": "background"});
    brain.say(
        "computer.commands",
        json!({"cmds": [bg("c1", 10), bg("c2", 20), bg("c3", 30)]}),
    );
    c.pump(T).unwrap();
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "escape", "cmd_ids": ["c2", "c3"], "released": []})
    );
    let results = brain.expect("computer.command.results")["results"]
        .as_array()
        .unwrap()
        .clone();
    assert_eq!(
        results.iter().map(|r| r["ok"].as_bool().unwrap()).collect::<Vec<_>>(),
        [true, false, false]
    );
    assert!(c.stopped());
    assert_eq!(h.posted.borrow().len(), 3, "only c1's move, down and up");
    // Every later batch is refused.
    let r = command(&mut brain, &mut c, json!([bg("c4", 40)]));
    assert_eq!(r[0]["error"], json!("bad_command: stopped by the user"));
    assert_eq!(h.posted.borrow().len(), 3);
}

#[test]
fn the_runner_loop_sees_takeover_while_the_agent_holds_a_key() {
    // Between brain messages nothing is in flight; a held key still makes the agent busy.
    let (mut c, mut brain, h) = drive_session();
    command(&mut brain, &mut c, json!([cmd("c1", "hold control")]));
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Interrupt);
    assert_eq!(brain.expect("computer.input.nack")["released"], json!(["control"]));
    assert!(h.held.borrow().is_empty());
    // Nothing held, nothing in flight: a click is the user's own business.
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
}

#[test]
fn a_key_between_two_steps_stops_the_agent() {
    // Measured in benchmarks/eval: a command is in flight for some 15 ms, the
    // next one comes 400 ms later, and no key in between stopped anything.
    let (mut c, mut brain, _) = drive_session();
    command(&mut brain, &mut c, json!([cmd("c1", "press a")]));
    // A nudge of the mouse is no takeover then.
    let nudge = |t| UserEvent {
        kind: UserEventKind::MouseMove,
        ..esc(t)
    };
    c.set_user_monitor(monitor(vec![
        vec![nudge(1.0), nudge(1.1), nudge(1.2)],
        vec![CLICK],
        vec![CLICK],
    ]));
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
    assert!(!c.took_over);
    assert_eq!(c.poll_user().unwrap(), Decision::Interrupt);
    assert!(c.took_over);
    assert_eq!(c.took_over_by, "click");
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "user-input", "cmd_ids": [], "released": []})
    );
    // It has stopped: the next click is the user's own business.
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
}

#[test]
fn a_key_long_after_the_last_step_is_the_users_own() {
    let (mut c, mut brain, _) = drive_session();
    command(&mut brain, &mut c, json!([cmd("c1", "press a")]));
    std::thread::sleep(Duration::from_millis(1600));
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
}

#[test]
fn the_click_that_answers_a_question_is_no_takeover() {
    let (mut c, mut brain, _) = drive_session();
    c.confirmation = Some(Box::new(|_| true));
    command(&mut brain, &mut c, json!([cmd("c1", "press a")]));
    brain.say(
        "confirm.request",
        json!({"confirm_id": "k1", "cmd_id": "c2", "summary": "press enter", "countdown_s": 60}),
    );
    c.pump(T).unwrap();
    assert_eq!(brain.expect("confirm.reply")["approved"], json!(true));
    c.set_user_monitor(monitor(vec![vec![CLICK]]));
    assert_eq!(c.poll_user().unwrap(), Decision::Ignore);
    let r = command(&mut brain, &mut c, json!([cmd("c2", "press enter")]));
    assert_eq!(r[0]["ok"], json!(true));
}

#[test]
fn background_mode_never_takes_over_but_esc_twice_still_stops() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    c.capture_once().unwrap();
    while !brain.idle() {}
    c.set_user_monitor(monitor(vec![vec![], vec![CLICK], vec![CLICK]]));
    let bg = |id: &str, line: &str| json!({"cmd_id": id, "line": line, "frame_seq": 1, "mode": "background"});
    let r = command(
        &mut brain,
        &mut c,
        json!([bg("c1", "click 10 10"), bg("c2", "click 20 20")]),
    );
    assert!(
        r.iter().all(|r| r["ok"] == json!(true)),
        "the user keeps working elsewhere: {r:?}"
    );
    assert_eq!(h.posted.borrow().len(), 6);
    c.set_user_monitor(monitor(vec![vec![esc(2.0), esc(2.2)]]));
    assert_eq!(c.poll_user().unwrap(), Decision::KillAll);
    assert!(c.stopped());
}

#[test]
fn a_failed_post_releases_and_so_do_release_all_and_exit() {
    let (mut c, mut brain, h) = drive_session();
    // Windows cuts the post short after the first event of `press control+c`.
    *h.fail_after.borrow_mut() = Some(1);
    let r = command(&mut brain, &mut c, json!([cmd("c1", "press control+c")]));
    assert_eq!(r[0]["ok"], json!(false));
    assert!(h.held.borrow().is_empty(), "control was let go");
    assert!(
        h.released.borrow().contains(&vec!["control".to_string()]),
        "{:?}",
        h.released.borrow()
    );
    assert_eq!(h.posted.borrow().last().unwrap().1.to_string(), "key_up control");
    // `release all` lets go of everything.
    command(&mut brain, &mut c, json!([cmd("c2", "hold shift")]));
    let r = command(&mut brain, &mut c, json!([cmd("c3", "release all")]));
    assert_eq!(r[0]["observed"]["released"], json!(["shift"]));
    // Exit (or an error unwinding the client) lets go too.
    command(&mut brain, &mut c, json!([cmd("c4", "hold option")]));
    drop(c);
    assert_eq!(h.released.borrow().last().unwrap(), &vec!["option".to_string()]);
    assert!(h.held.borrow().is_empty());
}

#[test]
fn open_is_planned_in_dry_run_and_never_leaves_the_target() {
    let open = |name: &str, mode: &str| json!([{"cmd_id": "c1", "line": format!("open \"{name}\""), "frame_seq": 1, "mode": mode}]);
    let (mut c, mut brain, _) = session(Mode::DryRun, false);
    let r = command(&mut brain, &mut c, open("Notepad", "dry-run"));
    assert_eq!(r[0]["observed"], json!({"via": "dry-run", "planned": ["open"]}));
    let (mut c, mut brain, h) = session(Mode::Background, true);
    let r = command(&mut brain, &mut c, open("Notepad", "background"));
    assert_eq!(r[0]["error"], json!("off_target_app"));
    // The bound app itself may be opened (brought forward); no input is posted.
    let r = command(&mut brain, &mut c, open("fixtureapp.exe", "background"));
    assert_eq!(r[0]["ok"], json!(true), "{r:?}");
    assert_eq!(r[0]["observed"]["via"], json!("fake"));
    assert!(h.posted.borrow().is_empty());
}

fn focus(pid: u32, role: &str, title: &str) -> Option<Focused> {
    Some(Focused {
        pid,
        role: role.into(),
        title: title.into(),
        editable: None,
    })
}

/// Pumps the client (no brain events) for about `ms`.
fn pump_for(c: &mut Client<MemTransport>, ms: u64) {
    let until = Instant::now() + Duration::from_millis(ms);
    while Instant::now() < until {
        c.pump(Duration::from_millis(10)).unwrap();
    }
}

#[test]
fn client_state_never_names_another_app_or_its_focus() {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    *h.foreground.borrow_mut() = Some(TargetBinding { pid: 7, start_time: 7 });
    *h.focus.borrow_mut() = focus(7, "field", "Password");
    assert!(c.capture_once().unwrap());
    pump_for(&mut c, 300);
    let state = brain.state();
    assert_eq!(state["frontmost_app"], Value::Null);
    assert!(state.get("ax_focus").is_none(), "{state}");
}

#[test]
fn client_state_reports_the_focus_once_it_settles_after_commands() {
    // The first report goes out with the first frame (nothing to settle: no
    // command ran), so the brain knows at once that this client reports
    // focus. After commands, focus is polled; the report goes out once it
    // has not changed for 200 ms, naming the last command run (the brain
    // trusts it at once), and only once per batch.
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    *h.foreground.borrow_mut() = Some(APP);
    *h.focus.borrow_mut() = focus(APP.pid, "document", "Untitled - Notepad");
    assert!(c.capture_once().unwrap());
    let t = Instant::now();
    pump_for(&mut c, 50);
    let first = brain.state();
    assert!(t.elapsed() < Duration::from_millis(150));
    assert_eq!(first["frontmost_app"], json!("FixtureApp"));
    assert_eq!(first["ax_focus"]["title"], json!("Untitled - Notepad"));
    assert!(first["ax_focus"].get("settled_ms").is_none(), "{first}");
    assert!(first["ax_focus"].get("after_cmd").is_none(), "{first}");
    assert!(
        first["ax_focus"].get("editable").is_none(),
        "unknown is left out: {first}"
    );
    // The pointer at (300, 200) global, in pixels of the frame of the
    // target's region (92, 92, 816 x 516).
    let px = (300.0 - 92.0) * fakes::FIXTURE_SIZE[0] as f64 / 816.0;
    assert!((first["pointer"]["x"].as_f64().unwrap() - px).abs() < 1e-9, "{first}");
    pump_for(&mut c, 300);
    assert!(!sent_state(&mut brain), "nothing ran: no new report");

    command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c_000000000001", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"}]),
    );
    *h.focus.borrow_mut() = focus(APP.pid, "field", "Search").map(|f| Focused {
        editable: Some(true),
        ..f
    });
    let t = Instant::now();
    pump_for(&mut c, 320);
    let after = brain.state();
    assert_eq!(after["ax_focus"]["editable"], json!(true));
    assert_eq!(after["ax_focus"]["title"], json!("Search"));
    assert_eq!(after["ax_focus"]["after_cmd"], json!("c_000000000001"));
    assert!(after["ax_focus"]["settled_ms"].as_u64().unwrap() >= 200, "{after}");
    assert!(t.elapsed() < Duration::from_millis(400));
    pump_for(&mut c, 1500);
    assert!(!sent_state(&mut brain), "a settled report is not sent again");
}

#[test]
fn a_focus_that_keeps_changing_is_reported_unsettled_then_again_later() {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    *h.foreground.borrow_mut() = Some(APP);
    assert!(c.capture_once().unwrap());
    pump_for(&mut c, 50);
    brain.state(); // the first report, before any command
    command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c_000000000001", "line": "press tab", "frame_seq": 1, "mode": "dry-run"}]),
    );
    let (ran, mut n) = (Instant::now(), 0);
    let unsettled = next_state(&mut c, &mut brain, || {
        n += 1;
        *h.focus.borrow_mut() = focus(APP.pid, "field", &format!("Field {n}"));
        std::thread::sleep(Duration::from_millis(30));
    });
    assert!(
        ran.elapsed() >= Duration::from_millis(900),
        "only once it gave up waiting"
    );
    assert!(
        unsettled["ax_focus"]["settled_ms"].as_u64().unwrap() < 200,
        "{unsettled}"
    );
    let again = next_state(&mut c, &mut brain, || {});
    assert!(again["ax_focus"].get("settled_ms").is_none(), "{again}");
}

/// After a click, focus settles with UI Automation reads counted: polled
/// every 40 ms without focus events; with a WinEvent count that stands still,
/// one read after the command and the one that concludes it settled.
fn focus_reads_while_settling(events: Option<std::rc::Rc<std::cell::Cell<Option<u64>>>>) -> (u32, Value) {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    if let Some(count) = &events {
        let count = count.clone();
        c.set_focus_events(Box::new(move || count.get()));
    }
    *h.foreground.borrow_mut() = Some(APP);
    *h.focus.borrow_mut() = focus(APP.pid, "document", "Untitled - Notepad");
    assert!(c.capture_once().unwrap());
    pump_for(&mut c, 50);
    brain.state();
    command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c_000000000001", "line": "click 640 360", "frame_seq": 1, "mode": "dry-run"}]),
    );
    let before = *h.focus_reads.borrow();
    pump_for(&mut c, 320);
    (*h.focus_reads.borrow() - before, brain.state())
}

#[test]
fn focus_events_skip_reads_while_nothing_changes() {
    let (polled, report) = focus_reads_while_settling(None);
    assert!(polled >= 4, "polled every 40 ms: {polled}");
    assert!(report["ax_focus"]["settled_ms"].as_u64().unwrap() >= 200, "{report}");
    let quiet = std::rc::Rc::new(std::cell::Cell::new(Some(7)));
    let (reads, report) = focus_reads_while_settling(Some(quiet));
    assert_eq!(reads, 2, "the first read and the concluding one");
    assert!(report["ax_focus"]["settled_ms"].as_u64().unwrap() >= 200, "{report}");
    assert_eq!(report["ax_focus"]["title"], json!("Untitled - Notepad"));
}

#[test]
fn a_focus_event_reads_the_new_focus_and_restarts_settling() {
    let (mut c, mut brain, h) = session(Mode::DryRun, true);
    let count = std::rc::Rc::new(std::cell::Cell::new(Some(0u64)));
    let shared = count.clone();
    c.set_focus_events(Box::new(move || shared.get()));
    *h.foreground.borrow_mut() = Some(APP);
    *h.focus.borrow_mut() = focus(APP.pid, "document", "Untitled - Notepad");
    assert!(c.capture_once().unwrap());
    pump_for(&mut c, 50);
    brain.state();
    command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c_000000000001", "line": "press tab", "frame_seq": 1, "mode": "dry-run"}]),
    );
    pump_for(&mut c, 120);
    *h.focus.borrow_mut() = focus(APP.pid, "field", "Search");
    count.set(Some(1)); // the OS said focus moved
    let t = Instant::now();
    pump_for(&mut c, 60);
    assert!(!sent_state(&mut brain), "the new focus has not settled yet");
    pump_for(&mut c, 260);
    let report = brain.state();
    assert_eq!(report["ax_focus"]["title"], json!("Search"));
    assert!(report["ax_focus"]["settled_ms"].as_u64().unwrap() >= 200, "{report}");
    assert!(t.elapsed() >= Duration::from_millis(200));
}

#[test]
fn losing_the_focus_events_falls_back_to_polling() {
    let gone = std::rc::Rc::new(std::cell::Cell::new(None));
    let (reads, report) = focus_reads_while_settling(Some(gone));
    assert!(reads >= 4, "polled: {reads}");
    assert!(report["ax_focus"]["settled_ms"].as_u64().unwrap() >= 200, "{report}");
}

#[test]
fn a_window_event_makes_a_frame_due_at_once_but_not_in_a_flood() {
    let (mut c, _brain, h) = session(Mode::DryRun, true);
    let count = std::rc::Rc::new(std::cell::Cell::new(Some(0u64)));
    let shared = count.clone();
    c.set_window_events(Box::new(move || shared.get()));
    assert!(!c.frame_due(), "no frame yet: the host's first capture comes anyway");
    assert!(c.capture_once().unwrap());
    assert!(!c.frame_due(), "nothing changed");
    count.set(Some(1)); // a dialog appeared
    assert!(!c.frame_due(), "within 150 ms of the last frame");
    std::thread::sleep(Duration::from_millis(160));
    assert!(
        c.frame_due(),
        "a window changed: due now, not at the host's 650 ms pace"
    );
    let grabs = *h.grabs.borrow();
    assert!(c.capture_once().unwrap());
    assert_eq!(*h.grabs.borrow(), grabs + 1, "the frame reads the screen again");
    std::thread::sleep(Duration::from_millis(160));
    assert!(!c.frame_due(), "that change was captured");
    // A drag: events keep coming, frames at most every 150 ms.
    let t = Instant::now();
    let mut frames = 0;
    while t.elapsed() < Duration::from_millis(600) {
        count.set(count.get().map(|n| n + 1));
        if c.frame_due() {
            assert!(c.capture_once().unwrap());
            frames += 1;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert!((2..=4).contains(&frames), "{frames} frames in 600 ms of dragging");
    // The watch lost: the host's own pace only.
    count.set(None);
    std::thread::sleep(Duration::from_millis(160));
    assert!(!c.frame_due());
}

/// A whole-screen Drive session over APP (1280 x 800, frame pixels are
/// global points) with an element table of `nodes` already sent.
fn drive_with_table(nodes: Vec<AxNode>) -> (Client<MemTransport>, Brain, FakeHandles) {
    use glidepath_client_core::privacy::WindowInfo;
    let (client_end, brain_end) = mem_pair();
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.drawn = h.drawn.clone();
    capture.popups = h.popups.clone();
    capture.foreground = h.foreground.clone();
    capture.windows = vec![WindowInfo {
        owner: APP,
        rect: [0.0, 0.0, 1280.0, 800.0],
        on_screen: true,
    }];
    backends.capture = Box::new(capture);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    cfg.screen_elements = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    h.tree.borrow_mut().extend(nodes);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    brain.expect("ax.elements");
    (c, brain, h)
}

const SLOW_READ: &str = "uia_timeout: the app did not answer a read within 1500 ms";

fn press(brain: &mut Brain, c: &mut Client<MemTransport>, n: u32) -> Value {
    let el = json!({"table": "t1", "n": n});
    command(
        brain,
        c,
        json!([{"cmd_id": format!("c_{n:012}"), "line": format!("press #{n}"), "frame_seq": 1, "mode": "drive", "element": el}]),
    )[0]
    .clone()
}

#[test]
fn a_press_on_a_page_too_slow_to_reread_clicks_only_the_control_a_hit_test_confirms() {
    // YouTube in Edge: the whole-tree re-read before `press #N` timed out,
    // so the press failed and the planner went on without the share link.
    let share = AxNode {
        children: vec![AxNode {
            role: "image".into(),
            owner: Some(APP),
            rect: [608, 308, 16, 16],
            ..Default::default()
        }],
        ..button("Share", [600, 300, 80, 30], true)
    };
    let (mut c, mut brain, h) = drive_with_table(vec![share, button("Untitled", [100, 100, 10, 10], true)]);
    *h.tree_error.borrow_mut() = Some(SLOW_READ.into());
    let r = press(&mut brain, &mut c, 2); // #1 is the button higher up
    assert_eq!(r["ok"], json!(true), "{r}");
    assert_eq!(r["observed"]["fallback"], json!("click"));
    assert_eq!(r["observed"]["checked"], json!("hit_test"));
    let posted: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(posted, ["mouse_move 640.5 315.5", "mouse_down left", "mouse_up left"]);
}

#[test]
fn one_control_read_again_by_itself_spares_the_whole_app() {
    let share = button("Share", [600, 300, 80, 30], true);
    let (mut c, mut brain, h) = drive_with_table(vec![share.clone()]);
    let whole = || h.ax_reads.borrow().len();
    let before = whole();
    *h.one.borrow_mut() = Some(share.clone());
    assert_eq!(press(&mut brain, &mut c, 1)["ok"], json!(true));
    assert_eq!(whole(), before, "no whole read for it");

    // Greyed out since the table: seen without a whole read too.
    *h.one.borrow_mut() = Some(button("Share", [600, 300, 80, 30], false));
    assert_eq!(press(&mut brain, &mut c, 1)["error"], json!("element_disabled"));
    assert_eq!(whole(), before);

    // It is called something else, has moved, or is another app's or a
    // password field now: the whole app decides, and it shows the same.
    let other = TargetBinding {
        pid: 777,
        start_time: 7,
    };
    for now in [
        button("Unshare", [600, 300, 80, 30], true),
        button("Share", [610, 300, 80, 30], true),
        AxNode {
            owner: Some(other),
            ..share.clone()
        },
        AxNode {
            secure: true,
            ..share.clone()
        },
    ] {
        let reads = whole();
        *h.one.borrow_mut() = Some(now.clone());
        *h.tree.borrow_mut() = vec![now];
        assert_eq!(press(&mut brain, &mut c, 1)["error"], json!("stale_target"));
        assert_eq!(whole(), reads + 1);
    }
    assert_eq!(h.acted.borrow().len(), 1);
}

#[test]
fn the_slow_page_fallback_never_clicks_something_else() {
    let (mut c, mut brain, h) = drive_with_table(vec![
        button("Share", [600, 300, 80, 30], true),
        AxNode {
            role: "button".into(),
            owner: Some(APP),
            rect: [100, 100, 40, 20],
            ..Default::default()
        },
    ]);
    *h.tree_error.borrow_mut() = Some(SLOW_READ.into());
    // The page scrolled: another button now sits where Share was.
    h.tree.borrow_mut()[0] = button("Like", [600, 300, 80, 30], true);
    assert_eq!(press(&mut brain, &mut c, 1)["error"], json!("stale_target"));
    // Share is back but moved by 10 px: not the place the table named.
    h.tree.borrow_mut()[0] = button("Share", [610, 300, 80, 30], true);
    assert_eq!(press(&mut brain, &mut c, 1)["error"], json!("stale_target"));
    // Another app's window over it.
    h.tree.borrow_mut()[0] = button("Share", [600, 300, 80, 30], true);
    h.tree.borrow_mut().push(AxNode {
        role: "window".into(),
        title: Some("Share".into()),
        owner: Some(TargetBinding {
            pid: 777,
            start_time: 7,
        }),
        rect: [500, 250, 300, 200],
        ..Default::default()
    });
    assert!(
        press(&mut brain, &mut c, 1)["error"]
            .as_str()
            .unwrap()
            .starts_with("off_target_window"),
    );
    // No name to recognize it by: the read's own error.
    assert_eq!(press(&mut brain, &mut c, 2)["error"], json!(SLOW_READ));
    assert!(h.posted.borrow().is_empty(), "nothing was clicked");
}

#[test]
fn saved_routines_go_to_a_brain_that_takes_them_and_never_otherwise() {
    let start = |routines: Option<Vec<Value>>, brain_takes: bool| {
        let (client_end, brain_end) = mem_pair();
        let mut brain = Brain(brain_end);
        brain.say(
            "session.created",
            json!({"session": "s_1", "brain": "glidepath/0.2", "routines": brain_takes}),
        );
        let mut cfg = ClientConfig::new("glidepath-windows/0.1");
        cfg.routines = routines;
        let mut c = Client::new(cfg, client_end, fakes::backends(None).0);
        c.start(Duration::from_secs(1)).unwrap();
        let create = brain.expect("session.create");
        let offered = create["capabilities"].as_array().unwrap().contains(&json!("routines"));
        let mut sent = Vec::new();
        while let Ok(Some(m)) = brain.0.recv(Duration::from_millis(50)) {
            if let glidepath_client_core::transport::Incoming::Text(t) = m {
                sent.push(serde_json::from_str::<Value>(&t).unwrap());
            }
        }
        (offered, sent)
    };
    let row = json!({"name": "open mail", "plan": {"request": "open mail", "target": "Mail", "steps": [{"action": "press", "role": "button", "label": "Inbox"}]}});
    let (offered, sent) = start(Some(vec![row.clone()]), true);
    assert!(offered);
    assert_eq!(sent.len(), 1, "{sent:?}");
    assert_eq!(sent[0]["type"], json!("routines.set"));
    assert_eq!(sent[0]["data"]["routines"], json!([row]));
    // An empty list still offers the capability (a candidate can be saved).
    let (offered, sent) = start(Some(vec![]), true);
    assert!(offered && sent[0]["data"]["routines"] == json!([]));
    // A brain that does not take them gets nothing; no list offers nothing.
    let (offered, sent) = start(Some(vec![row]), false);
    assert!(offered && sent.is_empty());
    let (offered, sent) = start(None, true);
    assert!(!offered && sent.is_empty());
}

fn is_state(text: &str) -> bool {
    serde_json::from_str::<Value>(text).unwrap()["type"] == "client.state"
}

/// Drains what the client sent; true when a state report was among it.
fn sent_state(brain: &mut Brain) -> bool {
    let mut seen = false;
    while let Some(m) = brain.0.recv(Duration::from_millis(20)).unwrap() {
        if let Incoming::Text(t) = m {
            seen |= is_state(&t);
        }
    }
    seen
}

#[test]
fn a_wait_holds_back_later_commands_and_the_session_stays_responsive() {
    let (mut c, mut brain, _) = session(Mode::DryRun, false);
    let ids = |v: Value| -> Vec<Value> {
        let results = v["results"].as_array().unwrap();
        results.iter().map(|r| r["cmd_id"].clone()).collect()
    };
    let start = Instant::now();
    let line = |id: &str, line: &str| json!({"cmd_id": id, "line": line});
    brain.say(
        "computer.commands",
        json!({"cmds": [line("c1", "say \"a\""), line("c2", "wait 150"), line("c3", "say \"b\"")]}),
    );
    c.pump(T).unwrap();
    assert_eq!(ids(brain.expect("computer.command.results")), ["c1"]);
    // Frames, queries and more commands are handled while it waits.
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    brain.expect("ax.result");
    brain.say("computer.commands", json!({"cmds": [line("c4", "say \"c\"")]}));
    c.pump(T).unwrap();
    assert!(brain.idle(), "c4 keeps its place in the queue");
    while c.results.len() < 4 {
        c.pump(Duration::from_secs(5)).unwrap(); // returns when the wait is over, not after 5 s
    }
    let took = start.elapsed();
    assert!(
        took >= Duration::from_millis(150) && took < Duration::from_secs(3),
        "{took:?}"
    );
    assert_eq!(ids(brain.expect("computer.command.results")), ["c2", "c3", "c4"]);
}

#[test]
fn stop_cuts_a_wait_short_and_drops_what_follows() {
    let batch = json!({"cmds": [cmd("c1", "hold shift"), cmd("c2", "wait 60"), cmd("c3", "press a")]});
    let (mut c, mut brain, h) = drive_session();
    brain.say("computer.commands", batch.clone());
    c.pump(T).unwrap();
    brain.expect("computer.command.results");
    assert_eq!(c.on_user_event(CLICK).unwrap(), Decision::Interrupt);
    assert_eq!(
        brain.expect("computer.input.nack"),
        json!({"scope": "user-input", "cmd_ids": ["c2", "c3"], "released": ["shift"]})
    );
    let refused = brain.expect("computer.command.results")["results"].clone();
    assert_eq!(refused[1]["error"], json!("bad_command: interrupted by the user"));

    // The brain ends the task: nothing is sent back, and Shift comes up.
    brain.say("computer.commands", batch);
    c.pump(T).unwrap();
    brain.expect("computer.command.results");
    brain.say("computer.label.updated", json!({"label": "Paused"}));
    std::thread::sleep(Duration::from_millis(80)); // the wait is over too, but the task ended first
    c.pump(T).unwrap();
    c.pump(Duration::ZERO).unwrap();
    assert!(brain.idle());
    let posted: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    let once = ["key_down shift", "key_up shift"];
    assert_eq!(posted, [once, once].concat(), "never `press a`");
}

/// Whole screen: client.state names the frontmost app on the captured display
/// by its image name, never the client's own window on top of it.
#[test]
fn whole_screen_state_names_the_frontmost_app_not_our_own_window() {
    use glidepath_client_core::privacy::WindowInfo;
    let own = TargetBinding { pid: 9, start_time: 1 };
    let (client_end, brain_end) = mem_pair();
    let (mut backends, _h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![
        WindowInfo {
            owner: own,
            rect: [900.0, 0.0, 380.0, 300.0],
            on_screen: true,
        },
        WindowInfo {
            owner: APP,
            rect: [0.0, 0.0, 1280.0, 800.0],
            on_screen: true,
        },
    ];
    capture.names = vec![(own.pid, "glidepath-windows".into()), (APP.pid, "msedge".into())];
    backends.capture = Box::new(capture);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.mode = Mode::DryRun;
    cfg.skip_pids = vec![own.pid];
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    assert!(c.capture_once().unwrap());
    pump_for(&mut c, 300);
    assert_eq!(brain.state()["frontmost_app"], json!("msedge"));
}

/// Whole screen with `screen_elements`: each frame carries the frontmost
/// app's table (never the client's own windows), element lines act on that
/// app, and a control without a press action is clicked in Drive.
#[test]
fn whole_screen_sessions_number_the_frontmost_apps_controls() {
    use glidepath_client_core::privacy::WindowInfo;
    let own = TargetBinding { pid: 9, start_time: 1 };
    let (client_end, brain_end) = mem_pair();
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![
        WindowInfo {
            owner: own,
            rect: [900.0, 0.0, 380.0, 300.0],
            on_screen: true,
        },
        WindowInfo {
            owner: APP,
            rect: [0.0, 0.0, 1280.0, 800.0],
            on_screen: true,
        },
    ];
    backends.capture = Box::new(capture);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    cfg.screen_elements = true;
    cfg.skip_pids = vec![own.pid];
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert!(create["target_app"].is_null(), "still a whole-screen session");
    assert!(
        create["capabilities"]
            .as_array()
            .unwrap()
            .contains(&json!("ax.elements"))
    );

    h.tree.borrow_mut().extend([
        button("Search", [600, 300, 80, 30], true),
        button("Drawn play button", [200, 500, 40, 40], true),
    ]);
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    let meta = brain.expect("media.frame.meta");
    assert!(meta["region"].is_null(), "whole-screen frames carry no private region");
    let table = brain.expect("ax.elements");
    assert_eq!(table["elements"].as_array().unwrap().len(), 2);
    assert!(
        h.ax_reads.borrow().iter().all(|b| *b == APP),
        "only the frontmost app, never our own window"
    );

    let el = |n| json!({"table": "t1", "n": n});
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "press #1", "frame_seq": 1, "mode": "drive", "element": el(1)},
            {"cmd_id": "c2", "line": "press #2", "frame_seq": 1, "mode": "drive", "element": el(2)},
        ]),
    );
    assert_eq!(r[0]["observed"]["via"], json!("ax-press"), "{}", r[0]);
    assert_eq!(r[0]["observed"]["element"]["title"], json!("Search"));
    assert_eq!(r[1]["observed"]["fallback"], json!("click"), "{}", r[1]);
    let posted: Vec<String> = h.posted.borrow().iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(
        posted,
        ["mouse_move 220.5 520.5", "mouse_down left", "mouse_up left"],
        "the centre of the drawn button"
    );

    // The window moved: the old numbers no longer hold.
    h.tree.borrow_mut()[0].rect = [10, 10, 80, 30];
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c3", "line": "press #1", "frame_seq": 1, "mode": "drive", "element": el(1)}]),
    );
    assert_eq!(r[0]["error"], json!("stale_target"));
}

/// Live mode from the client's side: `live.start` names the model and asks
/// for speech, the agent's voice reaches the voice sink, and on the whole
/// screen the brain's element query is answered for the focused app.
#[test]
fn live_mode_starts_plays_the_agents_voice_and_answers_queries_on_the_whole_screen() {
    use glidepath_client_core::privacy::WindowInfo;
    use std::cell::RefCell;
    use std::rc::Rc;
    let (client_end, brain_end) = mem_pair();
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![WindowInfo {
        owner: APP,
        rect: [0.0, 0.0, 1280.0, 800.0],
        on_screen: true,
    }];
    backends.capture = Box::new(capture);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.screen_elements = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    let heard = Rc::new(RefCell::new(Vec::new()));
    let sink = heard.clone();
    c.voice = Some(Box::new(move |pcm: &[u8]| sink.borrow_mut().extend_from_slice(pcm)));
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");

    c.start_live(Some("gemini-live:test"), true).unwrap();
    let start = brain.expect("live.start");
    assert_eq!(start, json!({"provider": "gemini-live:test", "speak": true}));

    // The agent speaks: PCM16 24 kHz mono frames go to the sink as they come.
    brain
        .0
        .send_binary(media::encode(media::MediaKind::VoiceOut, 1.0, 1, &[1, 0, 2, 0]))
        .unwrap();
    brain
        .0
        .send_binary(media::encode(media::MediaKind::VoiceOut, 1.1, 2, &[3, 0]))
        .unwrap();
    assert!(c.pump(T).unwrap().is_none());
    assert!(c.pump(T).unwrap().is_none());
    assert_eq!(*heard.borrow(), vec![1, 0, 2, 0, 3, 0]);

    brain.say(
        "live.state",
        json!({"on": true, "provider": "gemini-live:test", "fps": 1.0, "audio_rate": 24000}),
    );
    match c.pump(T).unwrap() {
        Some(BrainEvent::LiveState(s)) => assert!(s.on && s.fps == Some(1.0)),
        other => panic!("{other:?}"),
    }
    brain.say(
        "live.activity",
        json!({"who": "user", "active": true, "interrupted": true}),
    );
    assert!(matches!(c.pump(T).unwrap(), Some(BrainEvent::LiveActivity(a)) if a.interrupted));

    // "Where is the search button?" on the whole screen: the focused app's controls.
    h.tree.borrow_mut().push(button("Search", [600, 300, 80, 30], true));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    brain.expect("ax.elements");
    brain.say("ax.query", json!({"query_id": "q1"}));
    c.pump(T).unwrap();
    let res = brain.expect("ax.result");
    assert_eq!(res["elements"][0]["title"], json!("Search"));
    assert!(h.ax_reads.borrow().iter().all(|b| *b == APP));

    c.stop_live().unwrap();
    assert_eq!(brain.expect("live.stop"), json!({}));
}

/// Drive on the whole screen never clicks something the planner did not see:
/// a window that popped up over the point since the frame, or a window
/// covering a control the coordinate fallback was about to click.
#[test]
fn drive_refuses_clicks_that_would_land_on_a_window_that_covers_the_target() {
    use glidepath_client_core::privacy::WindowInfo;
    let other = TargetBinding {
        pid: 777,
        start_time: 7,
    };
    let (client_end, brain_end) = mem_pair();
    let (mut backends, h) = fakes::backends(None);
    let mut capture = fakes::FakeCapture::new();
    capture.windows = vec![WindowInfo {
        owner: APP,
        rect: [0.0, 0.0, 1280.0, 800.0],
        on_screen: true,
    }];
    let popups = capture.popups.clone();
    backends.capture = Box::new(capture);
    let mut cfg = ClientConfig::new("glidepath-windows/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    cfg.screen_elements = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    h.tree
        .borrow_mut()
        .push(button("Drawn play button", [200, 500, 40, 40], true));
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    brain.expect("ax.elements");

    // A plain click where the planner saw the app: it goes out.
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c1", "line": "click 600 300", "frame_seq": 1, "mode": "drive"}]),
    );
    assert_eq!(r[0]["ok"], json!(true), "{}", r[0]);
    let posted = h.posted.borrow().len();

    // A dialog of another app pops up over that point after the frame.
    popups.borrow_mut().push(WindowInfo {
        owner: other,
        rect: [500.0, 250.0, 300.0, 200.0],
        on_screen: true,
    });
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c2", "line": "click 600 300", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c3", "line": "scroll 600 300 0 120", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c4", "line": "click 100 100", "frame_seq": 1, "mode": "drive"},
        ]),
    );
    assert_eq!(r[0]["error"], json!(glidepath_client_core::session::COVERED));
    assert_eq!(r[1]["error"], json!(glidepath_client_core::session::COVERED));
    assert_eq!(r[2]["ok"], json!(true), "outside the popup: {}", r[2]);
    assert_eq!(
        h.posted.borrow().len(),
        posted + 3,
        "only the click outside the popup went out"
    );
    popups.borrow_mut().clear();

    // The coordinate fallback: another app's window covers the drawn button.
    h.tree.borrow_mut().push(AxNode {
        role: "group".into(),
        owner: Some(other),
        rect: [210, 510, 20, 20],
        ..Default::default()
    });
    let posted = h.posted.borrow().len();
    let el = json!({"table": "t1", "n": 1});
    let r = command(
        &mut brain,
        &mut c,
        json!([{"cmd_id": "c5", "line": "press #1", "frame_seq": 1, "mode": "drive", "element": el}]),
    );
    assert_eq!(
        r[0]["error"],
        json!(glidepath_client_core::session::COVERED),
        "{}",
        r[0]
    );
    assert_eq!(h.posted.borrow().len(), posted, "nothing was clicked");
}

/// With background element reads (the Windows worker), a frame never waits
/// for its table: the table follows, tagged with the frame it was read for;
/// nothing is re-read while the app stays put; a read is dropped when the
/// app's windows moved while it ran.
#[test]
fn element_tables_follow_their_frames_and_stale_reads_are_dropped() {
    let (mut c, mut brain, h) = session(Mode::Background, true);
    *h.ax_background.borrow_mut() = true;
    h.tree.borrow_mut().push(button("Search", [600, 300, 80, 30], true));

    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert!(brain.idle(), "the frame went out without waiting for its table");
    assert_eq!(*h.ax_asked.borrow(), vec![1]);

    // Another frame while frame 1's read runs: no second read in flight.
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert_eq!(*h.ax_asked.borrow(), vec![1]);

    // The read finishes: its table is tagged with the frame it was read for.
    h.ax_finished.borrow_mut().push(1);
    assert!(c.pump(Duration::from_millis(20)).unwrap().is_none());
    let table = brain.expect("ax.elements");
    assert_eq!(table["frame_seq"], json!(1));
    assert_eq!(table["elements"][0]["title"], json!("Search"));

    // Nothing changed since: the next frame does not read again, and says
    // so at once (the brain waits for a table of the frame it plans from).
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert_eq!(*h.ax_asked.borrow(), vec![1]);
    let same = brain.expect("ax.elements");
    assert_eq!(
        same,
        json!({"table": table["table"], "frame_seq": 3, "frame": table["frame"], "unchanged": true})
    );
    assert!(brain.idle());

    // The window moves: a new read; it moves again before that read is
    // done, so its numbers would point at the old place, and it is dropped.
    use glidepath_client_core::privacy::WindowInfo;
    let dialog = |rect| WindowInfo {
        owner: APP,
        rect,
        on_screen: true,
    };
    h.popups.borrow_mut().push(dialog([150.0, 120.0, 300.0, 200.0])); // the app opens a dialog
    assert!(c.capture_once().unwrap());
    brain.expect("media");
    brain.expect("media.frame.meta");
    assert_eq!(*h.ax_asked.borrow(), vec![1, 4]);
    h.popups.borrow_mut()[0].rect = [400.0, 300.0, 300.0, 200.0]; // and the user drags it
    h.ax_finished.borrow_mut().push(4);
    assert!(c.pump(Duration::from_millis(20)).unwrap().is_none());
    assert!(brain.idle(), "a stale table is never sent");
    assert!(
        c.log.iter().any(|l| l.contains("dropped: the windows moved")),
        "{:?}",
        c.log
    );
}

/// A document one writes in takes no value as a whole: it is focused and typed
/// into, at its end, and only while it has the keyboard.
#[test]
fn a_document_is_typed_into_at_its_end() {
    use glidepath_client_core::backend::Focused;
    let mut editor = button("Editor", [100, 100, 600, 400], true);
    editor.role = "field".into();
    let (mut c, mut brain, h) = drive_with_table(vec![editor]);
    let write = |brain: &mut Brain, c: &mut Client<MemTransport>, id: &str| {
        let mut line = cmd(id, "type #1 \"hello\"");
        line["element"] = json!({"table": "t1", "n": 1});
        command(brain, c, json!([line])).remove(0)
    };
    let on = |pid| Focused {
        pid,
        role: "document".into(),
        title: "Editor".into(),
        editable: Some(true),
    };
    *h.focus.borrow_mut() = Some(on(APP.pid + 1));
    let r = write(&mut brain, &mut c, "c1");
    assert_eq!(r["ok"], json!(false), "{r}");
    assert!(h.posted.borrow().is_empty(), "another app has the keyboard");
    *h.focus.borrow_mut() = Some(on(APP.pid));
    let r = write(&mut brain, &mut c, "c2");
    assert_eq!(
        (&r["ok"], &r["observed"]["fallback"]),
        (&json!(true), &json!("typed")),
        "{r}"
    );
    let posted = format!("{:?}", h.posted.borrow());
    assert!(
        posted.contains("hello") && posted.find("End").or(posted.find("end")) < posted.find("hello"),
        "{posted}"
    );
}

/// Keys meant for the field pressed just before. Measured on Windows: the
/// name box of a file was gone, Ctrl+A marked every file, and all were renamed.
#[test]
fn keys_for_a_field_wait_for_it_and_never_go_to_a_list() {
    use glidepath_client_core::backend::Focused;
    let (mut c, mut brain, h) = drive_with_table(vec![button("Send", [600, 300, 80, 30], true)]);
    let on = |role: &str| Focused {
        pid: APP.pid,
        role: role.into(),
        title: "heron".into(),
        editable: None,
    };
    let every = |brain: &mut Brain, c: &mut Client<MemTransport>, id: &str, expect: Value| {
        let mut line = cmd(id, "press ctrl+a");
        line["expect"] = expect;
        command(brain, c, json!([line])).remove(0)
    };
    *h.focus.borrow_mut() = Some(on("row"));
    let r = every(&mut brain, &mut c, "c1", json!({"text": true}));
    assert_eq!(r["error"], json!("context_changed: the focused element changed"), "{r}");
    assert!(h.posted.borrow().is_empty(), "nothing is marked in the list");
    let r = every(&mut brain, &mut c, "c2", json!({}));
    assert_eq!(r["ok"], json!(true), "asked for as such, it runs: {r}");
    for (id, role) in [("c3", "field"), ("c4", "document"), ("c5", "group")] {
        *h.focus.borrow_mut() = Some(on(role));
        let r = every(&mut brain, &mut c, id, json!({"text": true}));
        assert_eq!(r["ok"], json!(true), "{role}: {r}");
    }
}

/// Another app comes to the front and takes a while to read: the brain is
/// told once that the table it has is of the window before (measured: File
/// Explorer, and every task there was planned from the console behind it).
#[test]
fn the_brain_is_told_when_its_table_is_of_the_window_before() {
    use glidepath_client_core::privacy::WindowInfo;
    let (mut c, mut brain, h) = drive_with_table(vec![button("Send", [600, 300, 80, 30], true)]);
    while !brain.idle() {}
    *h.ax_background.borrow_mut() = true;
    let frame = |c: &mut Client<MemTransport>, brain: &mut Brain| {
        assert!(c.capture_once().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta")["seq"].as_u64().unwrap()
    };
    let explorer = TargetBinding { pid: 77, start_time: 5 };
    h.popups.borrow_mut().push(WindowInfo {
        owner: explorer,
        rect: [50.0, 50.0, 700.0, 500.0],
        on_screen: true,
    });
    *h.foreground.borrow_mut() = Some(explorer);
    let seq = frame(&mut c, &mut brain);
    let told = brain.expect("ax.elements");
    assert_eq!(
        told,
        json!({"table": "t1", "frame_seq": seq, "frame": [1280, 800], "reading": true})
    );
    let next = frame(&mut c, &mut brain);
    assert!(brain.idle(), "said once");
    assert_eq!(*h.ax_asked.borrow().last().unwrap() as u64, seq);

    // The user goes back before that read is done: it is of a window behind now, and dropped.
    *h.foreground.borrow_mut() = Some(APP);
    h.ax_finished.borrow_mut().push(seq as u32);
    assert!(c.pump(Duration::ZERO).unwrap().is_none());
    assert!(
        c.log.iter().any(|l| l.contains("another app is in front")),
        "{:?}",
        c.log
    );
    assert_eq!(
        *h.ax_asked.borrow().last().unwrap() as u64,
        next,
        "the one in front is read at once"
    );
    h.ax_finished.borrow_mut().push(next as u32);
    assert!(c.pump(Duration::ZERO).unwrap().is_none());
    let back = brain.expect("ax.elements");
    assert_eq!(back["unchanged"], json!(true), "its table holds again: {back}");
}

/// The elements are read again as soon as they may differ: with the first
/// frame after input (even while a read from before it still runs), and,
/// without input, when the picture changed.
#[test]
fn elements_are_read_again_after_input_and_when_the_picture_changes() {
    let (mut c, mut brain, h) = drive_with_table(vec![button("Send", [600, 300, 80, 30], true)]);
    while !brain.idle() {}
    *h.ax_background.borrow_mut() = true;
    let frame = |c: &mut Client<MemTransport>, brain: &mut Brain| {
        assert!(c.capture_once().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta");
    };
    let finish = |c: &mut Client<MemTransport>, h: &FakeHandles, seq: u32| {
        h.ax_finished.borrow_mut().push(seq);
        assert!(c.pump(Duration::ZERO).unwrap().is_none());
    };
    frame(&mut c, &mut brain);
    let first = *h.ax_asked.borrow().last().unwrap();
    // A click while that read still runs, then the frame that follows it.
    command(&mut brain, &mut c, json!([cmd("c1", "press enter")]));
    frame(&mut c, &mut brain);
    assert_eq!(*h.ax_asked.borrow(), vec![first], "one read at a time");
    // The old read ends: what it found is sent, and the new frame's is read
    // at once.
    finish(&mut c, &h, first);
    assert_eq!(brain.expect("ax.elements")["frame_seq"], json!(first));
    assert_eq!(*h.ax_asked.borrow(), vec![first, first + 1]);
    h.tree.borrow_mut()[0].title = Some("Sent".into());
    finish(&mut c, &h, first + 1);
    let sent = brain.expect("ax.elements");
    assert_eq!(
        (&sent["frame_seq"], &sent["elements"][0]["title"]),
        (&json!(first + 1), &json!("Sent"))
    );

    // Still the same picture: no read, now or after the shortest gap.
    std::thread::sleep(Duration::from_millis(210));
    frame(&mut c, &mut brain);
    assert_eq!(brain.expect("ax.elements")["unchanged"], json!(true));
    assert_eq!(h.ax_asked.borrow().len(), 2);
    // Another picture: read.
    h.drawn.borrow_mut().push(1);
    frame(&mut c, &mut brain);
    assert_eq!(h.ax_asked.borrow().len(), 3);
    finish(&mut c, &h, first + 3);
    assert_eq!(
        brain.expect("ax.elements")["unchanged"],
        json!(true),
        "the same elements after all"
    );
    // A picture that keeps changing over the same elements (a video) is
    // read less and less often.
    std::thread::sleep(Duration::from_millis(210));
    h.drawn.borrow_mut().push(1);
    frame(&mut c, &mut brain);
    assert_eq!(h.ax_asked.borrow().len(), 3, "not before twice the gap");
    std::thread::sleep(Duration::from_millis(210));
    h.drawn.borrow_mut().push(1);
    frame(&mut c, &mut brain);
    assert_eq!(h.ax_asked.borrow().len(), 4);
}

/// A browser builds a page's elements only once someone reads them, and
/// draws nothing new for it: a still picture is read again soon, then less
/// and less often.
#[test]
fn elements_that_come_without_a_new_picture_are_found_soon() {
    let (mut c, mut brain, h) = drive_with_table(vec![button("Back", [10, 10, 80, 30], true)]);
    while !brain.idle() {}
    *h.ax_background.borrow_mut() = true;
    let read = |c: &mut Client<MemTransport>, brain: &mut Brain| {
        let before = h.ax_asked.borrow().len();
        assert!(c.capture_once().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta");
        let asked = h.ax_asked.borrow().clone();
        if asked.len() > before {
            h.ax_finished.borrow_mut().push(*asked.last().unwrap());
            assert!(c.pump(Duration::ZERO).unwrap().is_none());
        }
        (asked.len() > before, brain.expect("ax.elements"))
    };
    assert!(read(&mut c, &mut brain).0);
    h.tree
        .borrow_mut()
        .push(button("Opening hours", [30, 170, 90, 20], true));
    assert!(!read(&mut c, &mut brain).0, "not with every frame");
    std::thread::sleep(Duration::from_millis(610));
    let (again, table) = read(&mut c, &mut brain);
    assert!(again);
    assert_eq!(table["elements"][1]["title"], json!("Opening hours"));
    // Nothing new since: 300 ms, then 600.
    std::thread::sleep(Duration::from_millis(310));
    assert_eq!(read(&mut c, &mut brain).1["unchanged"], json!(true));
    std::thread::sleep(Duration::from_millis(310));
    assert!(!read(&mut c, &mut brain).0, "twice as long");
    std::thread::sleep(Duration::from_millis(310));
    assert!(read(&mut c, &mut brain).0);
}

/// A press refused because its control is gone: the next frame's table is new
/// at once, though the picture did not change and the last read was just now.
#[test]
fn a_stale_press_makes_the_next_frame_read_the_controls_again() {
    let (mut c, mut brain, h) = drive_with_table(vec![button("Next", [10, 10, 80, 30], true)]);
    while !brain.idle() {}
    *h.ax_background.borrow_mut() = true;
    assert!(c.capture_once().unwrap());
    h.ax_finished.borrow_mut().push(*h.ax_asked.borrow().last().unwrap());
    c.pump(Duration::ZERO).unwrap();
    while !brain.idle() {}
    let asked = h.ax_asked.borrow().len();
    assert!(c.capture_once().unwrap());
    assert_eq!(h.ax_asked.borrow().len(), asked, "nothing changed: not read again");
    while !brain.idle() {}

    h.tree.borrow_mut()[0].title = Some("Continue to step 2".into());
    let mut press = cmd("c1", "press #1");
    press["element"] = json!({"table": "t1", "n": 1});
    let r = command(&mut brain, &mut c, json!([press]));
    assert_eq!(r[0]["error"], json!("stale_target"));
    assert!(c.capture_once().unwrap());
    assert_eq!(h.ax_asked.borrow().len(), asked + 1);
}

/// The brain's stop is already here when a batch comes up: none of it runs,
/// and the next task's commands do.
#[test]
fn a_stop_that_has_arrived_comes_before_the_commands_ahead_of_it() {
    let (mut c, mut brain, h) = drive_session();
    brain.say(
        "computer.commands",
        json!({"cmds": [cmd("c1", "type \"a\""), cmd("c2", "press b")]}),
    );
    brain.say("computer.label.updated", json!({"label": "Paused"}));
    for _ in 0..3 {
        c.pump(Duration::ZERO).unwrap();
    }
    assert!(h.posted.borrow().is_empty(), "{:?}", h.posted.borrow());
    assert!(brain.idle());
    let r = command(&mut brain, &mut c, json!([cmd("c3", "press c")]));
    assert_eq!(r[0]["ok"], json!(true));
}

/// A slow planner (ChatGPT through Codex takes seconds per turn) refers to
/// the frame it planned from many frames later: its clicks still map to that
/// frame, and keys and text never needed one.
#[test]
fn a_slow_planners_commands_still_map_to_the_frame_it_planned_from() {
    let (mut c, mut brain, h) = drive_session();
    for _ in 0..20 {
        assert!(c.capture_once().unwrap());
        while !brain.idle() {}
    }
    let r = command(
        &mut brain,
        &mut c,
        json!([
            {"cmd_id": "c1", "line": "press enter", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c2", "line": "type \"milk\"", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c3", "line": "click 640 360", "frame_seq": 1, "mode": "drive"},
            {"cmd_id": "c4", "line": "press enter", "frame_seq": 999, "mode": "drive"},
            {"cmd_id": "c5", "line": "click 640 360", "frame_seq": 999, "mode": "drive"},
        ]),
    );
    for (i, want_ok) in [true, true, true, true, false].into_iter().enumerate() {
        assert_eq!(r[i]["ok"], json!(want_ok), "{}", r[i]);
    }
    assert_eq!(
        r[4]["error"],
        json!("no_frame_mapping"),
        "a click needs the frame it was planned on"
    );
    assert!(!h.posted.borrow().is_empty());
}

#[test]
fn a_wait_right_after_a_ready_open_is_skipped() {
    // Seen with Gemini on Windows: open "Microsoft Edge", then wait 2000.
    // open already waited until the app answered, so that wait only costs
    // time. After a web link (the page may still load), an app that was not
    // ready, or any other line, a wait runs in full.
    let (mut c, mut brain, _h) = drive_session();
    let run = |c: &mut Client<MemTransport>, brain: &mut Brain, cmds: &[(&str, &str)]| {
        let cmds: Vec<Value> = cmds.iter().map(|(id, l)| cmd(id, l)).collect();
        let n = cmds.len();
        let start = Instant::now();
        let before = c.results.len();
        brain.say("computer.commands", json!({ "cmds": cmds }));
        while c.results.len() < before + n {
            c.pump(Duration::from_secs(5)).unwrap();
        }
        while !brain.idle() {}
        start.elapsed()
    };
    let took = run(
        &mut c,
        &mut brain,
        &[("c1", "open \"Notepad\""), ("c2", "wait 3000"), ("c3", "press a")],
    );
    assert!(took < Duration::from_millis(1000), "{took:?}");
    let took = run(
        &mut c,
        &mut brain,
        &[("c4", "open \"https://example.com\""), ("c5", "wait 300")],
    );
    assert!(took >= Duration::from_millis(300), "a link keeps its wait: {took:?}");
    let took = run(&mut c, &mut brain, &[("c6", "open \"Slow App\""), ("c7", "wait 300")]);
    assert!(
        took >= Duration::from_millis(300),
        "a not-ready app keeps its wait: {took:?}"
    );
    let took = run(
        &mut c,
        &mut brain,
        &[("c8", "open \"Notepad\""), ("c9", "press a"), ("c10", "wait 300")],
    );
    assert!(
        took >= Duration::from_millis(300),
        "only the line right after the open: {took:?}"
    );
}

#[test]
fn an_approved_line_runs_only_in_the_window_it_was_approved_in() {
    // The WhatsApp incident (18 Dec 2026): a yes given for one window must
    // not post input into another. The brain sends the window token from
    // client.state with each approved line; the client checks it last.
    let (client_end, brain_end) = mem_pair();
    let (backends, h) = fakes::backends(None);
    // A long pid: the token is random hex, and two digits turn up in it by chance.
    let pid = 31_415_926;
    *h.foreground.borrow_mut() = Some(TargetBinding { pid, start_time: 1 });
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    assert!(c.capture_once().unwrap());
    let state = brain.state();
    while !brain.idle() {}
    let front = state["front"].as_str().expect("a front token").to_string();
    assert_eq!(front.len(), 16, "opaque: {front}");
    assert!(!front.contains(&pid.to_string()), "no pid in the token: {front}");

    let send = |c: &mut Client<MemTransport>, brain: &mut Brain, id: &str, expect: Value| {
        let mut one = cmd(id, "press return");
        one["expect"] = expect;
        brain.say("computer.commands", json!({ "cmds": [one] }));
        let before = c.results.len();
        while c.results.len() == before {
            c.pump(Duration::from_secs(5)).unwrap();
        }
        c.results.last().unwrap().clone()
    };
    let posted = h.posted.borrow().len();
    let same = send(&mut c, &mut brain, "c1", json!({ "front": front }));
    assert!(same.ok, "{same:?}");
    assert!(
        h.posted.borrow().len() > posted,
        "the approved window is in front: it runs"
    );

    *h.foreground.borrow_mut() = Some(TargetBinding { pid: 11, start_time: 1 });
    let posted = h.posted.borrow().len();
    let other = send(&mut c, &mut brain, "c2", json!({ "front": front }));
    assert!(!other.ok);
    assert!(
        other.error.as_deref().unwrap_or("").starts_with("context_changed"),
        "{other:?}"
    );
    assert_eq!(h.posted.borrow().len(), posted, "nothing posted in another window");

    // A second window of the very same program is another window too.
    *h.foreground.borrow_mut() = Some(TargetBinding { pid, start_time: 1 });
    *h.foreground_window.borrow_mut() = 7;
    let second = send(&mut c, &mut brain, "c3", json!({ "front": front }));
    assert!(!second.ok, "{second:?}");
    *h.foreground_window.borrow_mut() = 0;
    assert!(send(&mut c, &mut brain, "c4", json!({ "front": front })).ok);
}

#[test]
fn a_window_the_user_brings_forward_is_reported_without_a_command() {
    // Found on a real desktop: the next approval was bound to the window that
    // had been in front after the last command, and refused.
    let (client_end, brain_end) = mem_pair();
    let (backends, h) = fakes::backends(None);
    *h.foreground.borrow_mut() = Some(TargetBinding { pid: 10, start_time: 1 });
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    c.start(Duration::from_secs(1)).unwrap();
    brain.expect("session.create");
    // Frames for a while, as the host sends them; every front reported.
    let fronts = |c: &mut Client<MemTransport>, brain: &mut Brain| {
        let end = Instant::now() + Duration::from_millis(900);
        while Instant::now() < end {
            c.capture_once().unwrap();
            c.pump(Duration::from_millis(20)).unwrap();
        }
        let mut seen = Vec::new();
        while let Some(m) = brain.0.recv(Duration::ZERO).unwrap() {
            if let Incoming::Text(t) = m {
                let v: Value = serde_json::from_str(&t).unwrap();
                if v["type"] == "client.state" {
                    seen.push(v["data"]["front"].as_str().map(str::to_string));
                }
            }
        }
        seen
    };
    brain.say("computer.commands", json!({ "cmds": [cmd("c1", "press return")] }));
    let first = fronts(&mut c, &mut brain);
    let old = first.last().expect("a report after the command").clone();
    assert!(old.is_some());
    assert_eq!(fronts(&mut c, &mut brain), [], "the same window: nothing to report");

    *h.foreground.borrow_mut() = Some(TargetBinding { pid: 11, start_time: 1 });
    let after = fronts(&mut c, &mut brain);
    assert!(!after.is_empty(), "the brain must hear of the new window");
    assert!(after.iter().all(|f| f.is_some() && *f != old), "{after:?}");
    assert_eq!(fronts(&mut c, &mut brain), [], "and only once it changed");
}

/// A whole-screen session with an overlay: what it was told to show is in the
/// returned list. `window`: the app's window, on top of the desktop.
type Shown = Rc<RefCell<Vec<Change>>>;

fn drawing_session(mode: Mode, tree: Vec<AxNode>) -> (Client<MemTransport>, Brain, FakeHandles, Shown) {
    let (client_end, brain_end) = mem_pair();
    let (backends, handles) = fakes::backends(None);
    handles.popups.borrow_mut().push(window_at(100.0, 100.0));
    *handles.foreground.borrow_mut() = Some(APP);
    *handles.tree.borrow_mut() = tree;
    let mut cfg = ClientConfig::new("glidepath-test/0.1");
    cfg.mode = mode;
    cfg.drive_consent = mode == Mode::Drive;
    cfg.screen_elements = true;
    let mut brain = Brain(brain_end);
    brain.say("session.created", json!({"session": "s_1", "brain": "glidepath/0.2"}));
    let mut c = Client::new(cfg, client_end, backends);
    let shown = Shown::default();
    let sink = shown.clone();
    c.drawer = Some(Box::new(move |change| sink.borrow_mut().push(change.clone())));
    c.start(Duration::from_secs(1)).unwrap();
    let create = brain.expect("session.create");
    assert!(create["capabilities"].as_array().unwrap().contains(&json!("draw")));
    assert!(c.capture_once().unwrap());
    while !brain.idle() {}
    (c, brain, handles, shown)
}

fn window_at(x: f64, y: f64) -> WindowInfo {
    WindowInfo {
        owner: APP,
        rect: [x, y, 800.0, 500.0],
        on_screen: true,
    }
}

fn draw_line(id: &str, line: &str, mode: Mode) -> Value {
    json!({"cmd_id": id, "line": line, "frame_seq": 1, "mode": mode.as_str()})
}

fn errors(results: &[Value]) -> Vec<String> {
    results
        .iter()
        .map(|r| r["error"].as_str().unwrap_or("").to_string())
        .collect()
}

#[test]
fn drawings_reach_the_overlay_in_every_mode_and_post_nothing() {
    for mode in [Mode::Guide, Mode::DryRun, Mode::Drive] {
        let (mut c, mut brain, h, shown) = drawing_session(mode, vec![button("Send", [300, 300, 80, 30], true)]);
        let mut on_element = draw_line("c2", "circle #1 \"Press this\"", mode);
        on_element["element"] = json!({"table": "t1", "n": 1});
        let r = command(
            &mut brain,
            &mut c,
            json!([
                draw_line("c1", "box 200 200 100 50 \"Here\" @a keep", mode),
                on_element,
                draw_line("c3", "answer \"**Done**\"", mode),
                draw_line("c4", "erase @a", mode),
            ]),
        );
        assert_eq!(errors(&r), ["", "", "", ""], "{mode:?}");
        assert!(r.iter().all(|r| r["observed"]["via"] == json!("overlay")), "{r:?}");
        let shown = shown.borrow();
        let shapes: Vec<String> = shown
            .iter()
            .map(|c| match c {
                Change::Add(m) => m.shape.clone(),
                other => format!("{other:?}"),
            })
            .collect();
        assert_eq!(shapes, ["box", "circle", "answer", "Remove([1])"]);
        assert!(h.posted.borrow().is_empty());
        assert!(h.approached.borrow().is_empty(), "the pointer stays put");
    }
}

#[test]
fn a_client_without_an_overlay_acknowledges_the_old_ink_lines_and_shows_nothing() {
    let (mut c, mut brain, _h) = drive_session();
    let r = command(
        &mut brain,
        &mut c,
        json!([
            cmd("c1", "circle 100 100 20"),
            cmd("c2", "arrow 1 1 50 50"),
            cmd("c3", "clear")
        ]),
    );
    assert!(
        r.iter()
            .all(|r| r["ok"] == json!(true) && r["observed"]["via"] == json!("noop")),
        "{r:?}"
    );
}

#[test]
fn nothing_is_drawn_over_a_password_field() {
    let password = AxNode {
        role: "field".into(),
        secure: true,
        enabled: true,
        owner: Some(APP),
        rect: [300, 300, 200, 30],
        ..Default::default()
    };
    // Read with the app's elements, or hit-tested when the app is too slow to read.
    for slow in [false, true] {
        let (mut c, mut brain, h, shown) = drawing_session(Mode::Guide, vec![password.clone()]);
        if slow {
            *h.tree_error.borrow_mut() = Some("uia_timeout: slow".into());
            h.popups.borrow_mut()[0].rect[0] = 101.0; // the list read before is out of date
        }
        let r = command(
            &mut brain,
            &mut c,
            json!([
                draw_line("c1", "box 290 290 220 50", Mode::Guide),
                draw_line(
                    "c2",
                    "card 290 292 \"Your session expired, please sign in again now\"",
                    Mode::Guide
                ),
                draw_line("c3", "box 600 400 50 20 \"Fine here\"", Mode::Guide),
            ]),
        );
        let e = errors(&r);
        assert!(e[0].starts_with("draw_secure_field"), "slow={slow}: {e:?}");
        assert!(
            e[1].starts_with("draw_secure_field"),
            "text covers it too, slow={slow}: {e:?}"
        );
        assert_eq!(e[2], "");
        assert_eq!(shown.borrow().len(), 1);
    }
}

#[test]
fn one_escape_clears_the_drawings_and_the_brain_hears_it() {
    let (mut c, mut brain, _h, shown) = drawing_session(Mode::Guide, vec![]);
    command(
        &mut brain,
        &mut c,
        json!([draw_line("c1", "box 200 200 100 50 @a keep", Mode::Guide)]),
    );
    while !brain.idle() {}
    assert_eq!(
        c.on_user_event(esc(1.0)).unwrap(),
        Decision::Ignore,
        "one Esc stops nothing in Guide"
    );
    assert_eq!(
        brain.expect("draw.event"),
        json!({"kind": "cleared", "ids": ["a"], "by": "user"})
    );
    assert_eq!(shown.borrow().last(), Some(&Change::Remove(vec![1])));
    // Nothing left: another Esc says nothing about drawings.
    c.on_user_event(esc(9.0)).unwrap();
    assert!(brain.idle());
}

#[test]
fn drawings_move_with_their_window_and_leave_with_it() {
    let (mut c, mut brain, h, shown) = drawing_session(Mode::Guide, vec![]);
    command(
        &mut brain,
        &mut c,
        json!([draw_line("c1", "box 200 200 100 50 @a keep", Mode::Guide)]),
    );
    while !brain.idle() {}
    let events = |brain: &mut Brain| {
        let mut found = Vec::new();
        while let Some(Incoming::Text(t)) = brain
            .0
            .recv(Duration::from_millis(20))
            .unwrap()
            .or(None)
            .map(|m| match m {
                Incoming::Binary(_) => Incoming::Text("{}".into()),
                other => other,
            })
        {
            let v: Value = serde_json::from_str(&t).unwrap();
            if v["type"] == "draw.event" {
                found.push(v["data"].clone());
            }
        }
        found
    };
    h.popups.borrow_mut()[0] = window_at(130.0, 90.0);
    c.capture_once().unwrap();
    assert_eq!(
        events(&mut brain),
        [json!({"kind": "moved", "ids": ["a"], "by": "client"})]
    );
    assert_eq!(
        shown.borrow().last(),
        Some(&Change::Move {
            keys: vec![1],
            dx: 30.0,
            dy: -10.0
        })
    );
    h.popups.borrow_mut().clear();
    c.capture_once().unwrap();
    assert_eq!(
        events(&mut brain),
        [json!({"kind": "dismissed", "ids": ["a"], "by": "client"})]
    );
    assert_eq!(shown.borrow().last(), Some(&Change::Remove(vec![1])));
}

#[test]
fn the_pointer_travels_before_the_last_checks_and_the_user_can_cut_it_short() {
    let (mut c, mut brain, h, _shown) = drawing_session(Mode::Drive, vec![]);
    let r = command(
        &mut brain,
        &mut c,
        json!([cmd("c1", "click 300 300"), cmd("c2", "press a")]),
    );
    assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
    assert_eq!(
        *h.approached.borrow(),
        [(300.5, 300.5, 0)],
        "once, and before anything was posted"
    );
    // The user grabs the mouse while the agent drags: it lets go, clicks nothing.
    command(&mut brain, &mut c, json!([cmd("c3", "hold mouse")]));
    let before = h.posted.borrow().len();
    *h.approach_error.borrow_mut() = Some("interrupted: the user moved the mouse".into());
    let r = command(&mut brain, &mut c, json!([cmd("c4", "move 500 300")]));
    assert!(errors(&r)[0].starts_with("interrupted"), "{r:?}");
    assert!(h.held.borrow().is_empty());
    let after: Vec<String> = h.posted.borrow()[before..].iter().map(|(_, e)| e.to_string()).collect();
    assert_eq!(after.last().map(String::as_str), Some("mouse_up left"), "{after:?}");
}

#[test]
fn a_new_click_is_held_apart_from_the_last_one_before_the_last_checks() {
    // Measured on Windows: two clicks on one file by two tasks made a double
    // click, which opened it.
    let (mut c, mut brain, h, _shown) = drawing_session(Mode::Drive, vec![]);
    let r = command(
        &mut brain,
        &mut c,
        json!([
            cmd("c1", "click 300 300"),
            cmd("c2", "click 300 300 left x2"),
            cmd("c3", "move 300 300"),
            cmd("c4", "scroll 300 300 0 3")
        ]),
    );
    assert!(r.iter().all(|r| r["ok"] == json!(true)), "{r:?}");
    let apart: Vec<_> = h.apart.borrow().iter().map(|(x, y, _)| (*x, *y)).collect();
    assert_eq!(
        apart,
        [(300.5, 300.5); 2],
        "each click once, its own two presses together"
    );
    // A stop while it waits: nothing is clicked.
    let before = h.posted.borrow().len();
    *h.apart_error.borrow_mut() = Some("interrupted: the task was stopped".into());
    let r = command(&mut brain, &mut c, json!([cmd("c5", "click 300 300")]));
    assert!(errors(&r)[0].starts_with("interrupted"), "{r:?}");
    assert_eq!(h.posted.borrow().len(), before);
}

#[test]
fn the_elements_come_with_the_title_of_the_window_in_front_and_of_no_other() {
    // Measured in benchmarks/eval: two notes open, and the model could not
    // tell which of them it was looking at.
    let (mut c, mut brain, h) = session(Mode::Background, true);
    h.tree.borrow_mut().push(button("File", [600, 300, 80, 30], true));
    let mut table = |c: &mut Client<MemTransport>| {
        assert!(c.capture_once().unwrap());
        brain.expect("media");
        brain.expect("media.frame.meta");
        brain.expect("ax.elements")
    };
    *h.foreground_title.borrow_mut() = Some("mail - Outlook".into());
    *h.foreground.borrow_mut() = Some(TargetBinding { pid: 77, start_time: 1 });
    assert!(table(&mut c)["window"].is_null(), "another app is in front");

    *h.foreground.borrow_mut() = Some(APP);
    *h.foreground_title.borrow_mut() = Some("heron.txt - Notepad".into());
    h.drawn.borrow_mut().push(1);
    std::thread::sleep(Duration::from_millis(400));
    let first = table(&mut c);
    assert_eq!(first["window"], json!("heron.txt - Notepad"));

    // The same menus under another title: said, not "unchanged".
    *h.foreground_title.borrow_mut() = Some("willow.txt - Notepad".into());
    h.drawn.borrow_mut().push(2);
    std::thread::sleep(Duration::from_millis(400));
    let second = table(&mut c);
    assert_eq!(second["window"], json!("willow.txt - Notepad"));
    assert_ne!(second["table"], first["table"]);
}

#[test]
fn a_switch_while_the_focus_is_read_is_seen_before_anything_is_posted() {
    // Measured in benchmarks/eval (switched-away): the user brought another
    // note forward just then. Its text field has the same name, so only the
    // window tells them apart, and the approved Return went into it.
    let (mut c, mut brain, h, _shown) = drawing_session(Mode::Drive, vec![]);
    *h.focus.borrow_mut() = focus(APP.pid, "document", "Text Editor");
    command(&mut brain, &mut c, json!([cmd("c0", "press a")]));
    pump_for(&mut c, 320);
    let state = brain.state();
    while !brain.idle() {}
    let mut line = cmd("c1", "press return");
    line["expect"] = json!({ "front": state["front"], "focus": { "role": "document", "title": "Text Editor" } });
    let r = command(&mut brain, &mut c, json!([line.clone()]));
    assert_eq!(r[0]["ok"], json!(true), "{r:?}");
    // Typing takes a while, so it is held to the window this was looked up for. The line before named none.
    let window = *h.foreground_window.borrow();
    assert_eq!(*h.held_to.borrow(), [None, Some(window)]);

    // Until the reports after that line are out: they read the focus too.
    pump_for(&mut c, 1500);
    let reads = *h.focus_reads.borrow();
    pump_for(&mut c, 300);
    assert_eq!(*h.focus_reads.borrow(), reads, "quiet");
    let posted = h.posted.borrow().len();
    *h.switch_at_focus.borrow_mut() = Some((h.foreground_window.clone(), 7));
    line["cmd_id"] = json!("c2");
    let r = command(&mut brain, &mut c, json!([line]));
    assert_eq!(errors(&r), ["context_changed: another window is in front"]);
    assert_eq!(h.posted.borrow().len(), posted, "nothing went into the other window");
}
