//! The user shows a task once, and it becomes steps of a routine.
//!
//! Only while the user asked for it, and only in the session's target app.
//! Each left click becomes the role and the name of the control it landed
//! on, as the element tables name it. Typing is never watched: the monitor
//! says that a key was typed, not which one, and when the user is done the
//! field's text is compared here with the words of the request. A match goes
//! out as the position of those words, anything else as nothing.
//!
//! The first thing that a rule keeps out (a password field, a private name, a
//! dialog, a part without a name) becomes a `plan` step: a replay hands over
//! to the planner there, so nothing after it is recorded or even looked at.
//! The user hears which rule it was, never what it was about. Of another app
//! only the process id is read.
//!
//! The result goes to the brain, which checks it like any saved plan and
//! offers it for the user to save. It runs nothing and permits nothing.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::names;
use crate::privacy::{TargetBinding, element_table};
use crate::protocol::brain::{RoutineAction, RoutineAfter, RoutineDemonstrated, RoutineFact, RoutineStep};
use crate::protocol::ev;
use crate::session::Client;
use crate::transport::Transport;

/// One thing the user did, as little of it as this needs.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Input {
    /// The left button went down here (global points).
    Click {
        x: f64,
        y: f64,
    },
    /// Another button did.
    OtherClick {
        x: f64,
        y: f64,
    },
    /// The left button came up here.
    Release {
        x: f64,
        y: f64,
    },
    Scroll,
    /// A key that types or edits text. Never which one.
    Typed,
    Return,
    /// Tab: the typing goes to another field from here on.
    Leave,
    /// A shortcut, a function key or Esc: something a step cannot say.
    Shortcut,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Seen {
    pub input: Input,
    /// Seconds on the monitor's clock.
    pub t: f64,
}

/// Why something was not recorded.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rule {
    Password,
    Private,
    Dialog,
    Unnamed,
    Alike,
    Scrolled,
    Late,
    OtherClick,
    Shortcut,
    NotClicked,
    NotSearch,
    NotRequested,
    OtherApp,
}

impl Rule {
    /// For the user. It names the rule and quotes nothing.
    pub fn message(self) -> &'static str {
        match self {
            Rule::Password => "A password field is never recorded. The AI takes over there.",
            Rule::Private => {
                "A control named like a sign-in, an account or a payment is never recorded. The AI takes over there."
            }
            Rule::Dialog => "A dialog is never recorded. The AI takes over there.",
            Rule::Unnamed => "That part of the window has no name to find it by. The AI takes over there.",
            Rule::Alike => "Several controls there have the same name. The AI takes over there.",
            Rule::Scrolled => "You scrolled to that one, and it may be out of view next time. The AI takes over there.",
            Rule::Late => "The app was too slow to say what you clicked. The AI takes over there.",
            Rule::OtherClick => "Only single left clicks are recorded. The AI takes over there.",
            Rule::Shortcut => "Keyboard shortcuts are not recorded. The AI takes over there.",
            Rule::NotClicked => "Typing counts only in a field you clicked first. The AI takes over there.",
            Rule::NotSearch => "Typing is recorded only in a search field. The AI takes over there.",
            Rule::NotRequested => {
                "What you typed is not part of your request, so it is not recorded. The AI takes over there."
            }
            Rule::OtherApp => "What you do in another app is not recorded.",
        }
    }
}

/// The controls a step can name: `ROUTINE_ROLES` of the brain, without the
/// roles that hold nothing to press.
const ROLES: [&str; 11] = [
    "button", "field", "link", "tab", "menuitem", "cell", "row", "checkbox", "radio", "combobox", "slider",
];
/// The controls a condition can name. Links, rows, cells and tabs are named
/// by what they hold (`CONTROL_ROLES` in src/glidepath/tasks/conditions.py,
/// which has the last word on every fact).
const FACT_ROLES: [&str; 7] = ["button", "field", "menuitem", "checkbox", "radio", "combobox", "slider"];
const FACT_CHARS: usize = 60;
/// Of each kind of fact: the most one message carries. The brain keeps fewer.
const MAX_FACTS: usize = 40;
/// One more than the brain takes, which then says so (`MAX_STEPS`).
const MAX_SENT: usize = 41;
/// Words of a search term (`MAX_WORDS` of the brain).
const MAX_WORDS: usize = 6;
/// A click that was looked at later than this may show what it did, not what
/// it was on: the button is usually down for about 0.1 s.
const LATE_S: f64 = 0.25;
/// The app has taken the last key by now.
const TYPED: Duration = Duration::from_millis(80);
/// When the app is read again after something the user did.
const READS: [Duration; 2] = [Duration::from_millis(300), Duration::from_millis(1500)];
const DOUBLE_CLICK_S: f64 = 0.5;
const SAME_PLACE: f64 = 6.0;

/// One control of the target app, in global points.
#[derive(Debug, Clone)]
struct Control {
    role: String,
    name: String,
    /// Any of its names is one that is never recorded.
    private: bool,
    rect: [f64; 4],
}

#[derive(Debug, Clone, Default)]
struct Screen {
    controls: Vec<Control>,
    /// Every control is listed; a list cut short proves no absence.
    whole: bool,
}

impl Screen {
    fn count(&self, role: &str, name: &str) -> usize {
        self.controls
            .iter()
            .filter(|c| c.role == role && c.name == name)
            .count()
    }
    /// What a condition may name, each once.
    fn facts(&self) -> Vec<RoutineFact> {
        let mut out: Vec<RoutineFact> = Vec::new();
        for c in &self.controls {
            let fact = RoutineFact {
                role: c.role.clone(),
                title: c.name.clone(),
            };
            let good = FACT_ROLES.contains(&c.role.as_str())
                && !c.name.is_empty()
                && c.name.chars().count() <= FACT_CHARS
                && !c.name.chars().any(char::is_numeric)
                && !c.private;
            if good && !out.contains(&fact) {
                out.push(fact);
            }
        }
        out
    }
}

/// The field the user clicked last, and what is known of the typing in it.
/// No Debug: its text must not end up in a log.
struct Field {
    role: String,
    name: String,
    at: (f64, f64),
    typed: bool,
    /// Its text, read after the last key. It never leaves this struct.
    text: Option<String>,
}

impl Field {
    /// Only a search field takes words of the request, so only that is read.
    fn takes_words(&self) -> bool {
        self.name.to_lowercase().contains("search")
    }
}

/// A demonstration that is running. Dropping it forgets everything.
pub struct Demonstration {
    request: String,
    target: TargetBinding,
    /// Processes of the client itself: clicks on its panel are not steps.
    own: Vec<u32>,
    region: [f64; 4],
    start: Option<Screen>,
    /// The user did nothing yet: a read still shows what they start from.
    untouched: bool,
    now: Screen,
    steps: Vec<RoutineStep>,
    field: Option<Field>,
    typed_at: Option<Instant>,
    /// The last click: when (monitor clock), where, and whether it was a step.
    click: Option<(f64, f64, f64, bool)>,
    scrolled: bool,
    acted: Option<(Instant, usize)>,
    reading: Option<u32>,
    reads: u32,
    /// What was kept out since the host last asked.
    pub kept_out: Vec<Rule>,
}

fn plan_step() -> RoutineStep {
    RoutineStep {
        action: RoutineAction::Plan,
        role: None,
        label: None,
        word: None,
        words: None,
    }
}

fn step(action: RoutineAction, role: &str, label: &str) -> RoutineStep {
    RoutineStep {
        action,
        role: Some(role.into()),
        label: Some(label.into()),
        ..plan_step()
    }
}

/// Where `text` stands in the request, as whole words: the first one's
/// position from 1, and how many. Only plain words that say nothing private.
fn position(request: &str, text: &str) -> Option<(u32, u32)> {
    let words: Vec<String> = request.split_whitespace().map(str::to_lowercase).collect();
    let want: Vec<String> = text.split_whitespace().map(str::to_lowercase).collect();
    let plain = |w: &String| w.chars().count() <= 40 && w.chars().all(char::is_alphabetic);
    if !(1..=MAX_WORDS).contains(&want.len()) || !want.iter().all(plain) || names::private(&want.join(" ")) {
        return None;
    }
    let at = words.windows(want.len()).position(|w| w == want)?;
    Some((at as u32 + 1, want.len() as u32))
}

fn near(a: (f64, f64), b: (f64, f64)) -> bool {
    (a.0 - b.0).abs() <= SAME_PLACE && (a.1 - b.1).abs() <= SAME_PLACE
}

impl Demonstration {
    /// Read the app as it is before the first step. `own`: the client's own
    /// processes.
    pub fn start(b: &mut Backends, target: TargetBinding, own: Vec<u32>, request: &str) -> Result<Self, String> {
        let screens = b.capture.displays();
        let bounds: Vec<[f64; 4]> = screens.iter().filter_map(|d| b.capture.display_bounds(d.id)).collect();
        let edge = |f: fn(&[f64; 4]) -> f64, pick: fn(f64, f64) -> f64| bounds.iter().map(f).reduce(pick);
        let (Some(x), Some(y), Some(right), Some(bottom)) = (
            edge(|r| r[0], f64::min),
            edge(|r| r[1], f64::min),
            edge(|r| r[0] + r[2], f64::max),
            edge(|r| r[1] + r[3], f64::max),
        ) else {
            return Err("unknown display".into());
        };
        let mut d = Demonstration {
            request: names::clean(request),
            target,
            own,
            // Every screen, one pixel to a point: tables and clicks agree.
            region: [x, y, right - x, bottom - y],
            start: None,
            untouched: true,
            now: Screen::default(),
            steps: Vec::new(),
            field: None,
            typed_at: None,
            click: None,
            scrolled: false,
            // A browser lists the controls of its page only some time after
            // it was first asked: read it again before the first click.
            acted: Some((Instant::now(), 0)),
            reading: None,
            reads: 0,
            kept_out: Vec::new(),
        };
        d.start = d.read(b);
        d.now = d.start.clone().unwrap_or_default();
        Ok(d)
    }

    /// How many things the user did are steps a replay can do by itself.
    pub fn count(&self) -> usize {
        self.steps.len() - usize::from(self.over()) + usize::from(self.field.is_some())
    }

    /// A rule kept something out: the planner takes over there.
    fn over(&self) -> bool {
        self.steps.last().is_some_and(|s| s.action == RoutineAction::Plan)
    }

    fn frame(&self) -> [u32; 2] {
        [self.region[2].round() as u32, self.region[3].round() as u32]
    }

    fn screen(&self, tree: &[crate::privacy::AxNode]) -> Screen {
        let (table, cut) = element_table(tree, self.target, self.frame());
        let controls = table
            .into_iter()
            .map(|e| {
                let all = [&e.title, &e.label, &e.placeholder, &e.id];
                let all: Vec<String> = all.into_iter().flatten().map(|n| names::clean(n)).collect();
                // An automation id is the programmer's name for it, not one the app shows.
                let shown = all.len() - usize::from(e.id.is_some());
                Control {
                    private: all.iter().any(|n| names::private(n)),
                    name: all[..shown].iter().find(|n| !n.is_empty()).cloned().unwrap_or_default(),
                    role: e.role,
                    rect: [
                        e.x as f64 + self.region[0],
                        e.y as f64 + self.region[1],
                        e.w as f64,
                        e.h as f64,
                    ],
                }
            })
            .collect();
        Screen { controls, whole: !cut }
    }

    fn read(&mut self, b: &mut Backends) -> Option<Screen> {
        let tree = b.ax.tree(self.target, self.region, self.frame()).ok()?;
        Some(self.screen(&tree))
    }

    fn keep_out(&mut self, rule: Rule) {
        self.kept_out.push(rule);
        self.field = None;
        self.typed_at = None;
        if !self.over() {
            self.steps.push(plan_step());
        }
    }

    /// Something the user did. `now`: the monitor's clock.
    pub fn see(&mut self, b: &mut Backends, seen: Seen, now: f64) {
        if self.over() {
            return;
        }
        self.untouched = false;
        match seen.input {
            Input::Click { x, y } => self.clicked(b, x, y, seen.t, now),
            Input::OtherClick { x, y } => {
                let hit = b.ax.shown_at(self.target.pid, x, y);
                if hit.is_some_and(|s| s.pid == self.target.pid) {
                    self.typing_ends(b);
                    self.keep_out(Rule::OtherClick);
                }
            }
            Input::Release { x, y } => {
                // Dragged: what was pressed is not what the click did.
                if let Some((_, cx, cy, true)) = self.click
                    && !near((x, y), (cx, cy))
                {
                    self.not_a_click();
                }
            }
            Input::Scroll => {
                // `now` stays what was in view before the scrolling.
                self.scrolled = true;
                (self.acted, self.reading) = (None, None);
                return;
            }
            Input::Typed | Input::Return | Input::Leave | Input::Shortcut => {
                match b.capture.foreground() {
                    Some(front) if self.own.contains(&front.pid) => return,
                    // Typing in another app is that app's: nothing here looks at it.
                    Some(front) if front != self.target => return self.note(Rule::OtherApp),
                    _ => self.key(b, seen.input),
                }
                if seen.input == Input::Typed {
                    return;
                }
            }
        }
        self.acted = Some((Instant::now(), 0));
    }

    fn key(&mut self, b: &mut Backends, key: Input) {
        match (key, &mut self.field) {
            (Input::Typed, Some(f)) => {
                (f.typed, f.text) = (true, None);
                self.typed_at = Some(Instant::now());
            }
            (Input::Typed, None) => self.keep_out(Rule::NotClicked),
            (Input::Leave, _) => self.typing_ends(b),
            (Input::Return, Some(f)) if f.typed => {
                let (role, name) = (f.role.clone(), f.name.clone());
                self.typing_ends(b);
                if !self.over() {
                    self.steps.push(step(RoutineAction::Submit, &role, &name));
                }
            }
            _ => {
                self.typing_ends(b);
                if !self.over() {
                    self.keep_out(Rule::Shortcut);
                }
            }
        }
    }

    /// The last click was the start of a drag or the first of two: its press
    /// is not what it did. In a field both only select text.
    fn not_a_click(&mut self) {
        if self.field.is_none() && self.steps.last().is_some_and(|s| s.action == RoutineAction::Press) {
            self.steps.pop();
            self.keep_out(Rule::OtherClick);
        }
    }

    fn note(&mut self, rule: Rule) {
        if self.kept_out.last() != Some(&rule) {
            self.kept_out.push(rule);
        }
    }

    fn clicked(&mut self, b: &mut Backends, x: f64, y: f64, t: f64, now: f64) {
        if let Some((at, cx, cy, stepped)) = self.click
            && t - at <= DOUBLE_CLICK_S
            && near((x, y), (cx, cy))
        {
            self.click = None;
            if stepped {
                self.not_a_click();
            }
            return;
        }
        self.click = Some((t, x, y, false));
        let asked = Instant::now();
        let hit = b.ax.shown_at(self.target.pid, x, y);
        let late = now - t + asked.elapsed().as_secs_f64() > LATE_S;
        if hit.as_ref().is_some_and(|h| self.own.contains(&h.pid)) {
            return;
        }
        self.typing_ends(b);
        if self.over() {
            return;
        }
        let Some(hit) = hit else {
            return self.keep_out(Rule::Unnamed);
        };
        if hit.pid != self.target.pid {
            return self.note(Rule::OtherApp);
        }
        if late {
            return self.keep_out(Rule::Late);
        }
        if hit.chain.iter().any(|p| p.secure) {
            return self.keep_out(Rule::Password);
        }
        if hit.dialog {
            return self.keep_out(Rule::Dialog);
        }
        let Some(part) = hit.chain.iter().find(|p| ROLES.contains(&p.role.as_str())) else {
            return self.keep_out(Rule::Unnamed);
        };
        // What the table knows of it: more names than the hit test gives.
        let same = |c: &&Control| c.role == part.role && (0..4).all(|i| (c.rect[i] - part.rect[i]).abs() <= 2.0);
        let listed = self.now.controls.iter().find(same);
        let mut name = names::clean(&part.name);
        if name.is_empty() && !self.scrolled {
            name = listed.map(|c| c.name.clone()).unwrap_or_default();
        }
        if names::private(&name) || listed.is_some_and(|c| c.private) {
            return self.keep_out(Rule::Private);
        }
        if name.is_empty() {
            return self.keep_out(Rule::Unnamed);
        }
        let seen = self.now.count(&part.role, &name);
        if seen > 1 {
            return self.keep_out(Rule::Alike);
        }
        if self.scrolled && seen == 0 {
            return self.keep_out(Rule::Scrolled);
        }
        self.scrolled = false;
        self.click = Some((t, x, y, true));
        if part.role == "field" {
            self.field = Some(Field {
                name,
                role: part.role.clone(),
                at: (x, y),
                typed: false,
                text: None,
            });
        } else {
            self.steps.push(step(RoutineAction::Press, &part.role, &name));
        }
    }

    /// The user goes on from the field they clicked: its step is known now.
    fn typing_ends(&mut self, b: &mut Backends) {
        self.typed_at = None;
        let Some(f) = self.field.take() else { return };
        if !f.typed {
            return self.steps.push(step(RoutineAction::Focus, &f.role, &f.name));
        }
        if !f.takes_words() {
            return self.keep_out(Rule::NotSearch);
        }
        let text = f.text.or_else(|| b.ax.value_at(self.target.pid, f.at.0, f.at.1));
        match text.and_then(|t| position(&self.request, &t)) {
            Some((word, words)) => self.steps.push(RoutineStep {
                word: Some(word),
                words: (words > 1).then_some(words),
                ..step(RoutineAction::Type, &f.role, &f.name)
            }),
            None => self.keep_out(Rule::NotRequested),
        }
    }

    /// Between the user's actions: read a field once they stop typing, and
    /// the app once it has answered.
    pub fn idle(&mut self, b: &mut Backends) {
        if self.typed_at.is_some_and(|at| at.elapsed() >= TYPED) {
            self.typed_at = None;
            if let Some(f) = self.field.as_mut().filter(|f| f.takes_words()) {
                f.text = b.ax.value_at(self.target.pid, f.at.0, f.at.1);
            }
        }
        while let Some((tag, tree)) = b.ax.poll_tree() {
            if self.reading == Some(tag) {
                self.reading = None;
                if let Ok(tree) = tree {
                    self.shows(self.screen(&tree));
                }
            }
        }
        if let Some((at, n)) = self.acted
            && n < READS.len()
            && at.elapsed() >= READS[n]
            && self.reading.is_none()
        {
            self.acted = Some((at, n + 1));
            self.reads += 1;
            if b.ax.begin_tree(self.reads, self.target, self.region, self.frame()) {
                self.reading = Some(self.reads);
            } else if let Some(screen) = self.read(b) {
                self.shows(screen);
            }
        }
    }

    fn shows(&mut self, screen: Screen) {
        self.now = screen;
        if self.untouched {
            self.start = Some(self.now.clone());
        }
    }

    /// The user is done: what goes to the brain. It holds roles, names and
    /// word positions, and nothing that a rule kept out.
    pub fn finish(&mut self, b: &mut Backends) -> RoutineDemonstrated {
        self.typing_ends(b);
        // The planner judges the end of a task it finishes itself.
        let end = if self.over() { None } else { self.read(b) };
        let start = self.start.take().unwrap_or_default();
        let later: Vec<&RoutineStep> = self.steps.iter().skip(1).collect();
        let first = start.facts();
        let used = |f: &&RoutineFact| {
            later
                .iter()
                .any(|s| s.role.as_ref() == Some(&f.role) && s.label.as_ref() == Some(&f.title))
        };
        let before: Vec<RoutineFact> = first.iter().filter(used).take(MAX_FACTS).cloned().collect();
        let after = end.filter(|e| e.whole && start.whole).map(|end| {
            let new = |a: Vec<RoutineFact>, old: &Screen| -> Vec<RoutineFact> {
                let fresh = a.into_iter().filter(|f| old.count(&f.role, &f.title) == 0);
                fresh.take(MAX_FACTS).collect()
            };
            RoutineAfter {
                appeared: new(end.facts(), &start),
                gone: new(first.clone(), &end),
            }
        });
        let mut steps = std::mem::take(&mut self.steps);
        steps.truncate(MAX_SENT);
        RoutineDemonstrated {
            request: self.request.clone(),
            steps,
            before,
            after: after.filter(|a| !(a.appeared.is_empty() && a.gone.is_empty())),
        }
    }
}

impl<T: Transport> Client<T> {
    /// Watch the user show `request` in the session's target app. The caller
    /// has the user's yes for this one time.
    pub fn demonstrate(&mut self, request: &str) -> Result<Demonstration, String> {
        let target = self.cfg.scope.binding().ok_or("Showing a task needs one app")?;
        if self.b.probe.start_time(target.pid) != Some(target.start_time) {
            return Err("The app is gone.".into());
        }
        let own = self.cfg.skip_pids.clone();
        Demonstration::start(&mut self.b, target, own, request)
    }

    /// What the user did since the last call, and the reads that are due.
    /// `now`: the clock of `Seen::t`.
    pub fn watch(&mut self, d: &mut Demonstration, seen: impl IntoIterator<Item = Seen>, now: f64) {
        for s in seen {
            d.see(&mut self.b, s, now);
        }
        d.idle(&mut self.b);
    }

    /// Send what was shown; the brain answers with `routine.review`.
    pub fn end_demonstration(&mut self, d: &mut Demonstration) -> Result<(), String> {
        let shown = d.finish(&mut self.b);
        self.send(ev::ROUTINE_DEMONSTRATED, &shown)
    }
}
