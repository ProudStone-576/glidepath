//! What a demonstration records, and above all what it does not: the rules of
//! `demo`, on the fake backends. Nothing on this machine is watched.

use std::time::Duration;

use glidepath_client_core::backend::Backends;
use glidepath_client_core::demo::{Demonstration, Input, Rule, Seen};
use glidepath_client_core::fakes::{self, FakeHandles};
use glidepath_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use glidepath_client_core::protocol::Mode;
use glidepath_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use glidepath_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const OTHER: TargetBinding = TargetBinding { pid: 77, start_time: 1 };
const PANEL: TargetBinding = TargetBinding { pid: 9, start_time: 1 };
const REQUEST: &str = "play tame impala on the player";

fn node(role: &str, title: &str, rect: [i64; 4]) -> AxNode {
    AxNode {
        role: role.into(),
        title: Some(title.into()).filter(|t: &String| !t.is_empty()),
        enabled: true,
        owner: Some(APP),
        rect,
        ..Default::default()
    }
}

/// The player: a row of controls 100 points apart, each 80 wide.
fn at(i: i64) -> [i64; 4] {
    [100 * i + 10, 100, 80, 30]
}

struct Show {
    b: Backends,
    h: FakeHandles,
    d: Demonstration,
    t: f64,
}

impl Show {
    fn new(nodes: Vec<AxNode>) -> Show {
        Show::of(REQUEST, nodes)
    }
    fn of(request: &str, nodes: Vec<AxNode>) -> Show {
        let (mut b, h) = fakes::backends(Some(APP));
        *h.tree.borrow_mut() = nodes;
        *h.foreground.borrow_mut() = Some(APP);
        let d = Demonstration::start(&mut b, APP, vec![PANEL.pid], request).unwrap();
        Show { b, h, d, t: 10.0 }
    }
    fn see(&mut self, input: Input) {
        self.t += 1.0;
        let seen = Seen { input, t: self.t };
        self.d.see(&mut self.b, seen, self.t);
    }
    fn click(&mut self, i: i64) {
        self.see(Input::Click {
            x: (100 * i + 50) as f64,
            y: 115.0,
        });
    }
    /// The user types in a field: only its text and "a key" change.
    fn type_in(&mut self, i: usize, text: &str) {
        self.h.tree.borrow_mut()[i].value = Some(text.into());
        self.see(Input::Typed);
    }
    fn settle(&mut self) {
        std::thread::sleep(Duration::from_millis(320));
        self.d.idle(&mut self.b);
    }
    fn end(mut self) -> (Value, Vec<Rule>) {
        let shown = serde_json::to_value(self.d.finish(&mut self.b)).unwrap();
        (shown, std::mem::take(&mut self.d.kept_out))
    }
    fn steps(self) -> (Value, Vec<Rule>) {
        let (shown, rules) = self.end();
        (shown["steps"].clone(), rules)
    }
}

fn player() -> Vec<AxNode> {
    vec![
        node("button", "Library", at(0)),
        node("field", "Search songs", at(1)),
        node("button", "Play", at(2)),
    ]
}

fn press(label: &str) -> Value {
    json!({"action": "press", "role": "button", "label": label})
}

#[test]
fn clicks_and_a_search_become_steps_with_word_positions_only() {
    let mut s = Show::new(player());
    s.click(0);
    s.click(1);
    s.type_in(1, "Tame Impala");
    assert_eq!(s.d.count(), 2, "the field counts while it is typed in");
    s.see(Input::Return);
    s.click(2);
    let (shown, rules) = s.end();
    assert_eq!(rules, []);
    assert_eq!(
        shown["steps"],
        json!([
            press("Library"),
            {"action": "type", "role": "field", "label": "Search songs", "word": 2, "words": 2},
            {"action": "submit", "role": "field", "label": "Search songs"},
            press("Play"),
        ])
    );
    // What later steps use was there at the start; the first step's own is not a condition.
    assert_eq!(
        shown["before"],
        json!([{"role": "field", "title": "Search songs"}, {"role": "button", "title": "Play"}])
    );
    let text = shown.to_string();
    assert!(!text.contains("Tame Impala"), "a field's text never leaves: {text}");
}

/// A browser answers the first read with its own buttons and lists the page
/// a moment later: what the user starts from is the page.
#[test]
fn a_page_that_is_listed_a_moment_later_is_still_what_the_user_started_from() {
    let mut s = Show::new(vec![node("button", "Back", at(5))]);
    *s.h.tree.borrow_mut() = player();
    s.settle();
    s.click(0);
    s.click(2);
    // What a click brings is no part of the start.
    s.h.tree.borrow_mut().push(node("button", "Pause", at(3)));
    s.settle();
    let (shown, rules) = s.end();
    assert_eq!(rules, []);
    assert_eq!(shown["before"], json!([{"role": "button", "title": "Play"}]));
    let after = json!({"appeared": [{"role": "button", "title": "Pause"}]});
    assert_eq!(shown["after"], after, "nothing else is new");

    let mut two = Show::new(vec![node("button", "Back", at(5))]);
    *two.h.tree.borrow_mut() = vec![node("button", "Open", at(0)), node("button", "Open", at(1))];
    two.settle();
    two.click(0);
    assert_eq!(two.steps(), (json!([{"action": "plan"}]), vec![Rule::Alike]));
}

#[test]
fn typing_that_is_not_in_the_request_is_never_sent() {
    for text in ["my diary entry", "impala tame", "tame impalas", "", "4111 1111"] {
        let mut s = Show::new(player());
        s.click(0);
        s.click(1);
        s.type_in(1, text);
        s.click(2);
        let (shown, rules) = s.end();
        assert_eq!(rules, [Rule::NotRequested], "{text:?}");
        let wire = shown.to_string();
        assert!(text.is_empty() || !wire.contains(text), "{wire}");
        assert_eq!(shown["steps"], json!([press("Library"), {"action": "plan"}]));
        assert!(shown.get("after").is_none(), "the planner judges that end");
    }
}

#[test]
fn only_the_text_after_the_last_key_counts() {
    let mut s = Show::new(player());
    s.click(1);
    s.type_in(1, "tame");
    std::thread::sleep(Duration::from_millis(100));
    s.d.idle(&mut s.b);
    s.type_in(1, "tame impala live");
    let (steps, _) = s.steps();
    assert_eq!(steps, json!([{"action": "plan"}]));
    // Read once the user stopped typing: a field that empties itself later is no matter.
    let mut s = Show::new(player());
    s.click(1);
    s.type_in(1, "tame impala");
    std::thread::sleep(Duration::from_millis(100));
    s.d.idle(&mut s.b);
    s.h.tree.borrow_mut()[1].value = None;
    s.see(Input::Return);
    let (steps, _) = s.steps();
    assert_eq!(steps[0]["word"], json!(2));
    assert_eq!(steps[1]["action"], json!("submit"));
}

#[test]
fn a_field_that_is_not_a_search_field_is_never_read() {
    let mut nodes = player();
    nodes[1].title = Some("Message".into());
    let mut s = Show::new(nodes);
    s.click(1);
    s.type_in(1, "tame impala");
    std::thread::sleep(Duration::from_millis(100));
    s.d.idle(&mut s.b);
    s.click(2);
    assert_eq!(s.h.values_read.borrow().len(), 0);
    let (steps, rules) = s.steps();
    assert_eq!((steps, rules), (json!([{"action": "plan"}]), vec![Rule::NotSearch]));
    // Clicked and left alone, it is a focus step.
    let mut nodes = player();
    nodes[1].title = Some("Message".into());
    let mut s = Show::new(nodes);
    s.click(1);
    let (steps, rules) = s.steps();
    assert_eq!(steps, json!([{"action": "focus", "role": "field", "label": "Message"}]));
    assert_eq!(rules, []);
}

/// The control in the middle is one that is never recorded.
fn kept_out(change: impl FnOnce(&mut AxNode), secret: &str) -> Rule {
    let mut nodes = player();
    change(&mut nodes[1]);
    let mut s = Show::new(nodes);
    s.click(0);
    s.click(1);
    s.see(Input::Typed);
    s.see(Input::Return);
    s.click(2);
    assert_eq!(s.h.values_read.borrow().len(), 0, "its text is not even read here");
    let (shown, rules) = s.end();
    assert_eq!(shown["steps"], json!([press("Library"), {"action": "plan"}]));
    let wire = shown.to_string();
    assert!(!wire.contains(secret), "{wire}");
    assert_eq!(rules.len(), 1);
    assert!(!rules[0].message().contains(secret), "a rule quotes nothing");
    rules[0]
}

#[test]
fn sensitive_controls_are_never_recorded_or_sent() {
    let password = |n: &mut AxNode| {
        n.secure = true;
        n.value = Some("hunter2".into());
    };
    assert_eq!(kept_out(password, "Search songs"), Rule::Password);
    let named = |title: &'static str| move |n: &mut AxNode| n.title = Some(title.into());
    for name in [
        "Card number",
        "Search your account",
        "Hasło",
        "Pаsswоrd",
        "One-time code\u{200b}",
    ] {
        assert_eq!(kept_out(named(name), name), Rule::Private, "{name}");
    }
    // Any of its names, also one the screen does not show.
    let id = |n: &mut AxNode| n.id = Some("txtPassword".into());
    assert_eq!(kept_out(id, "txtPassword"), Rule::Private);
    let hint = |n: &mut AxNode| n.placeholder = Some("PIN".into());
    assert_eq!(kept_out(hint, "PIN"), Rule::Private);
    let bare = |n: &mut AxNode| n.title = None;
    assert_eq!(kept_out(bare, "Search songs"), Rule::Unnamed);
    let same = |n: &mut AxNode| {
        n.role = "button".into();
        n.title = Some("Play".into());
    };
    assert_eq!(kept_out(same, "Search songs"), Rule::Alike);
    let picture = |n: &mut AxNode| n.role = "image".into();
    assert_eq!(kept_out(picture, "Search songs"), Rule::Unnamed);
}

#[test]
fn a_dialog_is_never_recorded() {
    let mut nodes = player();
    let mut dialog = node("dialog", "Delete everything?", [300, 300, 300, 200]);
    dialog.children.push(node("button", "Delete", [320, 320, 80, 30]));
    nodes.push(dialog);
    let mut s = Show::new(nodes);
    s.click(0);
    s.see(Input::Click { x: 330.0, y: 330.0 });
    let (shown, rules) = s.end();
    assert_eq!(rules, [Rule::Dialog]);
    assert_eq!(shown["steps"], json!([press("Library"), {"action": "plan"}]));
    assert!(!shown.to_string().contains("Delete"));
}

#[test]
fn another_app_is_not_recorded_and_ends_nothing() {
    let mut nodes = player();
    let mut chat = node("button", "Send to Anna", [600, 300, 80, 30]);
    chat.owner = Some(OTHER);
    nodes.push(chat);
    let mut s = Show::new(nodes);
    s.click(0);
    s.see(Input::Click { x: 610.0, y: 310.0 });
    *s.h.foreground.borrow_mut() = Some(OTHER);
    s.see(Input::Typed);
    s.see(Input::Return);
    s.see(Input::OtherClick { x: 610.0, y: 310.0 });
    *s.h.foreground.borrow_mut() = Some(APP);
    s.click(2);
    let (shown, rules) = s.end();
    assert_eq!(rules, [Rule::OtherApp], "said once");
    assert_eq!(shown["steps"], json!([press("Library"), press("Play")]));
    assert!(!shown.to_string().contains("Anna"));
}

#[test]
fn the_panel_itself_is_no_step_and_no_rule() {
    let mut nodes = player();
    let mut done = node("button", "Done showing", [600, 300, 120, 30]);
    done.owner = Some(PANEL);
    nodes.push(done);
    let mut s = Show::new(nodes);
    s.click(0);
    s.see(Input::Click { x: 610.0, y: 310.0 });
    *s.h.foreground.borrow_mut() = Some(PANEL);
    s.see(Input::Shortcut);
    let (steps, rules) = s.steps();
    assert_eq!((steps, rules), (json!([press("Library")]), vec![]));
}

#[test]
fn what_a_step_cannot_say_hands_over_to_the_planner() {
    let case = |inputs: &[Input]| {
        let mut s = Show::new(player());
        s.click(0);
        for i in inputs {
            s.see(*i);
        }
        s.click(2);
        let (steps, rules) = s.steps();
        assert_eq!(
            steps.as_array().unwrap().last(),
            Some(&json!({"action": "plan"})),
            "{inputs:?}"
        );
        assert_eq!(rules.len(), 1, "{inputs:?}");
        rules[0]
    };
    let (x, y) = (50.0, 115.0);
    assert_eq!(case(&[Input::Shortcut]), Rule::Shortcut);
    assert_eq!(case(&[Input::Return]), Rule::Shortcut);
    assert_eq!(case(&[Input::Typed]), Rule::NotClicked);
    assert_eq!(case(&[Input::OtherClick { x, y }]), Rule::OtherClick);
    // Tab leaves the field: what is typed next goes somewhere unknown.
    let field = Input::Click { x: 150.0, y };
    assert_eq!(case(&[field, Input::Leave, Input::Typed]), Rule::NotClicked);
    assert_eq!(case(&[Input::Click { x: 700.0, y: 700.0 }]), Rule::Unnamed);
}

#[test]
fn a_double_click_and_a_drag_are_not_presses() {
    let click = Input::Click { x: 50.0, y: 115.0 };
    let twice = |gap: f64| {
        let mut s = Show::new(player());
        for t in [20.0, 20.0 + gap] {
            s.d.see(&mut s.b, Seen { input: click, t }, t);
        }
        s.steps()
    };
    assert_eq!(twice(0.2), (json!([{"action": "plan"}]), vec![Rule::OtherClick]));
    assert_eq!(twice(0.9).0, json!([press("Library"), press("Library")]));
    let mut s = Show::new(player());
    s.see(click);
    s.see(Input::Release { x: 52.0, y: 116.0 });
    assert_eq!(s.d.count(), 1);
    s.see(click);
    s.see(Input::Release { x: 300.0, y: 116.0 });
    assert_eq!(s.steps().0, json!([press("Library"), {"action": "plan"}]));
}

#[test]
fn a_click_that_is_looked_at_too_late_is_not_guessed() {
    let mut s = Show::new(player());
    let click = Input::Click { x: 50.0, y: 115.0 };
    s.d.see(&mut s.b, Seen { input: click, t: 20.0 }, 20.6);
    assert_eq!(s.steps(), (json!([{"action": "plan"}]), vec![Rule::Late]));
}

#[test]
fn a_control_that_was_scrolled_to_is_not_recorded() {
    let mut s = Show::new(player());
    s.see(Input::Scroll);
    s.click(2);
    assert_eq!(s.d.count(), 1, "in view before the scrolling");
    s.see(Input::Scroll);
    s.h.tree.borrow_mut().push(node("button", "Encore", at(5)));
    s.click(5);
    assert_eq!(
        s.steps(),
        (json!([press("Play"), {"action": "plan"}]), vec![Rule::Scrolled])
    );
}

#[test]
fn nothing_after_the_first_rule_is_looked_at() {
    let mut s = Show::new(player());
    s.see(Input::Shortcut);
    let reads = s.h.ax_reads.borrow().len();
    s.settle();
    let settled = s.h.ax_reads.borrow().len();
    s.click(0);
    s.click(1);
    s.type_in(1, "tame impala");
    s.settle();
    assert!(settled <= reads + 1);
    assert_eq!(s.h.ax_reads.borrow().len(), settled);
    assert_eq!(s.h.values_read.borrow().len(), 0);
    assert_eq!(s.steps(), (json!([{"action": "plan"}]), vec![Rule::Shortcut]));
}

#[test]
fn conditions_are_named_controls_without_values_numbers_or_private_names() {
    let mut s = Show::new(player());
    s.click(0);
    s.click(2);
    {
        let mut tree = s.h.tree.borrow_mut();
        tree.remove(0);
        let mut volume = node("slider", "Volume", at(4));
        volume.value = Some("73".into());
        tree.push(volume);
        tree.push(node("button", "Pause", at(5)));
        tree.push(node("button", "3 new messages", at(6)));
        tree.push(node("button", "Sign in", at(7)));
        tree.push(node("text", "Now playing", at(8)));
        tree.push(node("link", "Lonerism", at(9)));
    }
    let (shown, _) = s.end();
    let fact = |role: &str, title: &str| json!({"role": role, "title": title});
    assert_eq!(shown["before"], json!([fact("button", "Play")]));
    assert_eq!(
        shown["after"],
        json!({"appeared": [fact("slider", "Volume"), fact("button", "Pause")], "gone": [fact("button", "Library")]})
    );
    assert!(!shown.to_string().contains("73"));
}

#[test]
fn a_list_cut_short_proves_nothing_appeared_or_went() {
    let mut nodes = player();
    nodes.extend((0..200).map(|i| node("cell", "row", [10, 200 + i, 5, 1])));
    let mut s = Show::new(nodes);
    s.click(0);
    s.h.tree.borrow_mut()[2].title = Some("Pause".into());
    assert!(s.end().0.get("after").is_none());
}

fn text(m: &mut MemTransport) -> Vec<Value> {
    let mut out = Vec::new();
    while let Ok(Some(m)) = m.recv(Duration::from_millis(20)) {
        match m {
            Incoming::Text(t) => out.push(serde_json::from_str(&t).unwrap()),
            other => panic!("only text events may go out here: {other:?}"),
        }
    }
    out
}

#[test]
fn a_session_sends_one_message_at_the_end_and_nothing_when_canceled() {
    let session = || {
        let (client_end, mut brain) = mem_pair();
        let created = json!({"session": "s_1", "brain": "b", "routines": true, "routines_learn": true});
        let env = json!({"type": "session.created", "id": "e", "session": "s_1", "ts": 1.0, "data": created});
        brain.send_text(env.to_string()).unwrap();
        let mut cfg = ClientConfig::new("glidepath-windows/0.1");
        (cfg.mode, cfg.routines, cfg.learn) = (Mode::DryRun, Some(vec![]), true);
        cfg.scope = CaptureScope::Private {
            display: 1,
            binding: APP,
            name: "Player".into(),
        };
        let (b, h) = fakes::backends(Some(APP));
        *h.tree.borrow_mut() = player();
        *h.foreground.borrow_mut() = Some(APP);
        let mut c = Client::new(cfg, client_end, b);
        assert!(c.start(Duration::from_secs(1)).unwrap().routines_learn);
        let create = text(&mut brain).remove(0);
        assert!(
            create["data"]["capabilities"]
                .as_array()
                .unwrap()
                .contains(&json!("routines.learn"))
        );
        (c, brain, h)
    };
    let show = |c: &mut Client<MemTransport>, h: &FakeHandles| {
        let mut d = c.demonstrate(REQUEST).unwrap();
        let click = |x: f64, t: f64| Seen {
            input: Input::Click { x, y: 115.0 },
            t,
        };
        c.watch(&mut d, [click(50.0, 1.0)], 1.0);
        c.watch(&mut d, [click(150.0, 2.0)], 2.0);
        h.tree.borrow_mut()[1].value = Some("tame impala".into());
        c.watch(
            &mut d,
            [Seen {
                input: Input::Typed,
                t: 3.0,
            }],
            3.0,
        );
        std::thread::sleep(Duration::from_millis(330));
        c.watch(&mut d, [], 4.0);
        d
    };
    let (mut c, mut brain, h) = session();
    let mut d = show(&mut c, &h);
    assert_eq!(
        text(&mut brain),
        Vec::<Value>::new(),
        "nothing goes out while the user shows"
    );
    c.end_demonstration(&mut d).unwrap();
    let sent = text(&mut brain);
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["type"], json!("routine.demonstrated"));
    assert_eq!(sent[0]["data"]["steps"][1]["words"], json!(2));
    assert!(h.posted.borrow().is_empty() && h.acted.borrow().is_empty() && *h.grabs.borrow() == 0);

    let (mut c, mut brain, h) = session();
    drop(show(&mut c, &h));
    drop(c);
    let left = brain.recv(Duration::from_millis(20));
    assert!(
        !matches!(left, Ok(Some(Incoming::Text(_) | Incoming::Binary(_)))),
        "{left:?}"
    );
}

#[test]
fn it_needs_one_app_that_is_still_there() {
    let (client_end, _brain) = mem_pair();
    let mut c = Client::new(ClientConfig::new("x"), client_end, fakes::backends(None).0);
    assert!(c.demonstrate(REQUEST).is_err(), "the whole screen");
    let (client_end, _brain) = mem_pair();
    let mut cfg = ClientConfig::new("x");
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: OTHER,
        name: "Gone".into(),
    };
    let mut c = Client::new(cfg, client_end, fakes::backends(Some(APP)).0);
    assert!(c.demonstrate(REQUEST).is_err());
}
