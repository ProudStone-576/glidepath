//! Fake OS backends: a fixture frame, a scripted accessibility tree, an input
//! recorder. They run on any OS and never touch the real screen, pointer or
//! keyboard, so the whole client is testable on a Mac.

use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use crate::backend::{Accessibility, AxAction, Backends, Capture, Frame, HitPart, Input, Opened};
use crate::plan::{Held, PlannedEvent};
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};

/// 1280x800 JPEG: white, a blue button-sized block in the middle.
pub const FIXTURE_JPEG: &[u8] = include_bytes!("../fixtures/frame.jpg");
pub const FIXTURE_SIZE: [u32; 2] = [1280, 800];

/// A window cell (`FakeCapture::foreground_window`) and what it becomes.
pub type Switch = (Rc<RefCell<u64>>, u64);

pub struct FakeCapture {
    pub display: DisplayInfo,
    pub windows: Vec<WindowInfo>,
    /// The owner the next frames report (Private mode). None = full screen.
    pub owner: Option<TargetBinding>,
    pub grabs: Rc<RefCell<u32>>,
    /// Windows that pop up on top of `windows` (a test adds them after a frame).
    pub popups: Rc<RefCell<Vec<WindowInfo>>>,
    /// The app with keyboard focus, as the OS reports it.
    pub foreground: Rc<RefCell<Option<TargetBinding>>>,
    /// Which of that app's windows it is.
    pub foreground_window: Rc<RefCell<u64>>,
    /// Its title.
    pub foreground_title: Rc<RefCell<Option<String>>>,
    /// Image names by process id (`app_name`).
    pub names: Vec<(u32, String)>,
    /// Appended to the fixture JPEG: another value is another picture.
    pub drawn: Rc<RefCell<Vec<u8>>>,
}

impl FakeCapture {
    pub fn new() -> Self {
        FakeCapture {
            display: DisplayInfo {
                id: 1,
                width_pt: 1280.0,
                height_pt: 800.0,
                scale: 1.0,
                origin: [0.0, 0.0],
            },
            windows: Vec::new(),
            owner: None,
            grabs: Rc::new(RefCell::new(0)),
            popups: Rc::new(RefCell::new(Vec::new())),
            foreground: Rc::new(RefCell::new(None)),
            foreground_window: Rc::default(),
            foreground_title: Rc::default(),
            names: Vec::new(),
            drawn: Rc::default(),
        }
    }
}

impl Default for FakeCapture {
    fn default() -> Self {
        Self::new()
    }
}

impl Capture for FakeCapture {
    fn displays(&self) -> Vec<DisplayInfo> {
        vec![self.display.clone()]
    }
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        (display == self.display.id).then_some([
            self.display.origin[0],
            self.display.origin[1],
            self.display.width_pt,
            self.display.height_pt,
        ])
    }
    fn windows(&self) -> Vec<WindowInfo> {
        let mut all = self.popups.borrow().clone();
        all.extend(self.windows.iter().cloned());
        all
    }
    fn hit_tests(&self) -> bool {
        true
    }
    fn foreground(&self) -> Option<TargetBinding> {
        *self.foreground.borrow()
    }
    fn foreground_title(&self) -> Option<String> {
        self.foreground_title.borrow().clone()
    }
    fn foreground_window(&self) -> u64 {
        *self.foreground_window.borrow()
    }
    fn app_name(&self, pid: u32) -> Option<String> {
        self.names.iter().find(|(p, _)| *p == pid).map(|(_, n)| n.clone())
    }
    fn pointer(&self) -> Option<(f64, f64)> {
        Some((300.0, 200.0))
    }
    fn window_at(&self, x: f64, y: f64) -> Option<u32> {
        crate::privacy::owner_at(&self.windows(), x, y, &[])
    }
    fn grab(&mut self, _display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        *self.grabs.borrow_mut() += 1;
        // The fixture stands in for whatever the plan allows; Private-mode
        // frames report the owner the test set.
        let owner = if plan.keep.is_some() { self.owner } else { None };
        Ok(Frame {
            jpeg: [FIXTURE_JPEG, self.drawn.borrow().as_slice()].concat(),
            width: FIXTURE_SIZE[0],
            height: FIXTURE_SIZE[1],
            owner,
        })
    }
}

#[derive(Default)]
pub struct FakeAccessibility {
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub reads: Rc<RefCell<Vec<TargetBinding>>>,
    /// Background reads, like the Windows worker: when on, `begin_tree`
    /// records the tag in `asked`, and a tag a test moves to `finished` comes
    /// back from `poll_tree` with the tree as it is then.
    pub background: Rc<RefCell<bool>>,
    pub asked: Rc<RefCell<Vec<u32>>>,
    pub finished: Rc<RefCell<Vec<u32>>>,
    /// What has keyboard focus, in any app.
    pub focus: Rc<RefCell<Option<crate::backend::Focused>>>,
    /// How many times `focused` was read (a UI Automation call on Windows).
    pub focus_reads: Rc<RefCell<u32>>,
    /// The window in front once `focused` was read: the user switched meanwhile.
    pub switch_at_focus: Rc<RefCell<Option<Switch>>>,
    /// When set, `tree` fails with it (an app too slow to read whole).
    pub tree_error: Rc<RefCell<Option<String>>>,
    /// What `reread` says of any control; None: this backend cannot.
    pub one: Rc<RefCell<Option<AxNode>>>,
    /// Where a field's text was read (`value_at`).
    pub values_read: Rc<RefCell<Vec<(f64, f64)>>>,
}

impl Accessibility for FakeAccessibility {
    fn tree(&mut self, target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.reads.borrow_mut().push(target);
        if let Some(e) = self.tree_error.borrow().clone() {
            return Err(e);
        }
        Ok(self.tree.borrow().clone())
    }
    fn reread(&mut self, _: TargetBinding, _: &AxElement, _: [f64; 4], _: [u32; 2]) -> Option<AxNode> {
        self.one.borrow().clone()
    }
    fn act(&mut self, _target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let name = element.title.clone().or(element.label.clone()).unwrap_or_default();
        // A custom-drawn control: no accessible press action, as UIA reports it.
        if name.starts_with("Drawn") && *action == AxAction::Press {
            return Err(crate::session::NO_PRESS.into());
        }
        // A document one writes in, such as Notepad's on Windows 11.
        if name.starts_with("Editor") && matches!(action, AxAction::Insert(_)) {
            return Err(crate::session::TYPED_INTO.into());
        }
        self.acted.borrow_mut().push((name, action.clone()));
        Ok(match action {
            AxAction::Press => "ax-press",
            AxAction::Focus => "ax-focus",
            AxAction::Insert(_) => "ax-insert",
        })
    }
    fn focused(&mut self) -> Option<crate::backend::Focused> {
        *self.focus_reads.borrow_mut() += 1;
        if let Some((front, window)) = self.switch_at_focus.borrow_mut().take() {
            *front.borrow_mut() = window;
        }
        self.focus.borrow().clone()
    }
    fn begin_tree(&mut self, tag: u32, target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> bool {
        if !*self.background.borrow() {
            return false;
        }
        self.reads.borrow_mut().push(target);
        self.asked.borrow_mut().push(tag);
        true
    }
    fn poll_tree(&mut self) -> Option<(u32, Result<Vec<AxNode>, String>)> {
        let mut done = self.finished.borrow_mut();
        (!done.is_empty()).then(|| (done.remove(0), Ok(self.tree.borrow().clone())))
    }
    /// The smallest node containing the point (frames here are 1:1 with
    /// global points), whoever owns it: a node of another app on top of a
    /// control stands for a window covering it.
    fn element_at(&mut self, x: f64, y: f64) -> Option<(u32, [f64; 4])> {
        fn walk(n: &AxNode, x: f64, y: f64, best: &mut Option<(u32, [f64; 4])>) {
            let r = [n.rect[0] as f64, n.rect[1] as f64, n.rect[2] as f64, n.rect[3] as f64];
            if x >= r[0] && y >= r[1] && x < r[0] + r[2] && y < r[1] + r[3] {
                if best.is_none_or(|(_, b)| r[2] * r[3] <= b[2] * b[3]) {
                    *best = Some((n.owner.map_or(0, |o| o.pid), r));
                }
                for c in &n.children {
                    walk(c, x, y, best);
                }
            }
        }
        let mut best = None;
        for n in self.tree.borrow().iter() {
            walk(n, x, y, &mut best);
        }
        best
    }
    /// The deepest path of nodes containing the point, smallest first.
    fn hit_chain(&mut self, x: f64, y: f64) -> Option<(u32, Vec<HitPart>)> {
        fn path(n: &AxNode, x: f64, y: f64, out: &mut Vec<(u32, HitPart)>) -> bool {
            let r = [n.rect[0] as f64, n.rect[1] as f64, n.rect[2] as f64, n.rect[3] as f64];
            if !(x >= r[0] && y >= r[1] && x < r[0] + r[2] && y < r[1] + r[3]) {
                return false;
            }
            let part = HitPart {
                role: n.role.clone(),
                name: n.title.clone().unwrap_or_default(),
                rect: r,
                secure: n.secure,
            };
            out.push((n.owner.map_or(0, |o| o.pid), part));
            for c in n.children.iter().rev() {
                if path(c, x, y, out) {
                    break;
                }
            }
            true
        }
        let mut out = Vec::new();
        for n in self.tree.borrow().iter().rev() {
            if path(n, x, y, &mut out) {
                break;
            }
        }
        let (pid, _) = out.last()?.clone();
        Some((pid, out.into_iter().rev().map(|(_, p)| p).collect()))
    }
    fn value_at(&mut self, app: u32, x: f64, y: f64) -> Option<String> {
        fn field(n: &AxNode, r: [f64; 4]) -> Option<&AxNode> {
            let same = n.role == "field" && (0..4).all(|i| n.rect[i] as f64 == r[i]);
            if n.secure || same {
                return (!n.secure).then_some(n);
            }
            n.children.iter().find_map(|c| field(c, r))
        }
        let (pid, chain) = self.hit_chain(x, y)?;
        self.values_read.borrow_mut().push((x, y));
        let part = chain.first().filter(|p| pid == app && !p.secure)?;
        let tree = self.tree.borrow();
        tree.iter().find_map(|n| field(n, part.rect))?.value.clone()
    }
}

/// Records what would be posted and what the agent would hold. `fail_after`
/// makes the next post stop after that many events, like a SendInput call
/// that Windows cuts short; the fake then releases, as a real backend must.
#[derive(Default)]
pub struct FakeInput {
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    /// Every release, with what it let go of.
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    /// Where the pointer was brought first, with how many events were posted
    /// by then; and the reason the next trip is cut short.
    pub approached: Rc<RefCell<Vec<(f64, f64, usize)>>>,
    /// Each new click held apart from the last one, and how much was posted before.
    pub apart: Rc<RefCell<Vec<(f64, f64, usize)>>>,
    pub apart_error: Rc<RefCell<Option<String>>>,
    pub approach_error: Rc<RefCell<Option<String>>>,
    /// The window each post was held to.
    pub held_to: Rc<RefCell<Vec<Option<u64>>>>,
    only_into: Option<u64>,
}

impl Input for FakeInput {
    fn name(&self) -> &'static str {
        "fake"
    }
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        assert!(
            !mode.posts_nothing(),
            "dry-run and guide must never reach an input backend"
        );
        self.held_to.borrow_mut().push(self.only_into);
        let cut = self.fail_after.borrow_mut().take();
        for e in events.iter().take(cut.unwrap_or(usize::MAX)) {
            self.posted.borrow_mut().push((mode, e.clone()));
            self.held.borrow_mut().apply(e);
        }
        if cut.is_some_and(|n| n < events.len()) {
            self.release_all()?;
            return Err("input: blocked part way (fake)".into());
        }
        Ok(if mode == Mode::Background && target.is_some() {
            "pid-events"
        } else {
            "hid-events"
        })
    }
    fn only_into(&mut self, window: Option<u64>) {
        self.only_into = window;
    }
    fn approach(&mut self, x: f64, y: f64, _target: Option<TargetBinding>) -> Result<(), String> {
        let posted = self.posted.borrow().len();
        self.approached.borrow_mut().push((x, y, posted));
        self.approach_error.borrow_mut().take().map_or(Ok(()), Err)
    }
    fn apart(&mut self, x: f64, y: f64) -> Result<(), String> {
        let posted = self.posted.borrow().len();
        self.apart.borrow_mut().push((x, y, posted));
        self.apart_error.borrow_mut().take().map_or(Ok(()), Err)
    }
    /// Opens at once and is ready, except an app whose name starts with
    /// "slow" (started, never ready within the limit).
    fn open(&mut self, name: &str) -> Result<Opened, String> {
        Ok(Opened {
            via: "fake",
            app: Some(name.to_lowercase()),
            ready: !name.to_lowercase().starts_with("slow"),
        })
    }
    fn held(&self) -> Vec<String> {
        self.held.borrow().names()
    }
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().release_events();
        self.release_with(ups)
    }
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        let ups = self.held.borrow().let_go_events();
        self.release_with(ups)
    }
}

impl FakeInput {
    fn release_with(&mut self, ups: Vec<PlannedEvent>) -> Result<Vec<String>, String> {
        let names = self.held.borrow().names();
        let mode = self.posted.borrow().last().map(|(m, _)| *m).unwrap_or(Mode::Drive);
        self.posted.borrow_mut().extend(ups.into_iter().map(|e| (mode, e)));
        self.held.borrow_mut().clear();
        self.released.borrow_mut().push(names.clone());
        Ok(names)
    }
}

#[derive(Default, Clone)]
pub struct FakeProbe {
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
}

impl ProcessProbe for FakeProbe {
    fn start_time(&self, pid: u32) -> Option<u64> {
        self.alive.borrow().get(&pid).copied()
    }
}

/// Handles to inspect the fakes after they are boxed into `Backends`.
pub struct FakeHandles {
    pub grabs: Rc<RefCell<u32>>,
    pub popups: Rc<RefCell<Vec<WindowInfo>>>,
    pub drawn: Rc<RefCell<Vec<u8>>>,
    pub tree: Rc<RefCell<Vec<AxNode>>>,
    pub acted: Rc<RefCell<Vec<(String, AxAction)>>>,
    pub ax_reads: Rc<RefCell<Vec<TargetBinding>>>,
    pub ax_background: Rc<RefCell<bool>>,
    pub ax_asked: Rc<RefCell<Vec<u32>>>,
    pub ax_finished: Rc<RefCell<Vec<u32>>>,
    pub focus: Rc<RefCell<Option<crate::backend::Focused>>>,
    pub focus_reads: Rc<RefCell<u32>>,
    pub switch_at_focus: Rc<RefCell<Option<Switch>>>,
    pub tree_error: Rc<RefCell<Option<String>>>,
    pub one: Rc<RefCell<Option<AxNode>>>,
    pub values_read: Rc<RefCell<Vec<(f64, f64)>>>,
    pub foreground: Rc<RefCell<Option<TargetBinding>>>,
    /// Which of that app's windows it is.
    pub foreground_window: Rc<RefCell<u64>>,
    pub foreground_title: Rc<RefCell<Option<String>>>,
    pub posted: Rc<RefCell<Vec<(Mode, PlannedEvent)>>>,
    pub held: Rc<RefCell<Held>>,
    pub released: Rc<RefCell<Vec<Vec<String>>>>,
    pub fail_after: Rc<RefCell<Option<usize>>>,
    pub approached: Rc<RefCell<Vec<(f64, f64, usize)>>>,
    /// Each new click held apart from the last one, and how much was posted before.
    pub apart: Rc<RefCell<Vec<(f64, f64, usize)>>>,
    pub apart_error: Rc<RefCell<Option<String>>>,
    pub approach_error: Rc<RefCell<Option<String>>>,
    pub held_to: Rc<RefCell<Vec<Option<u64>>>>,
    pub alive: Rc<RefCell<HashMap<u32, u64>>>,
}

/// Fake backends. `target` makes the fake capture report frames from that
/// app instance and lists one window for it; it is also alive in the probe.
pub fn backends(target: Option<TargetBinding>) -> (Backends, FakeHandles) {
    let mut capture = FakeCapture::new();
    let probe = FakeProbe::default();
    if let Some(t) = target {
        capture.owner = Some(t);
        capture.windows.push(WindowInfo {
            owner: t,
            rect: [100.0, 100.0, 800.0, 500.0],
            on_screen: true,
        });
        probe.alive.borrow_mut().insert(t.pid, t.start_time);
    }
    let ax = FakeAccessibility::default();
    let input = FakeInput::default();
    let handles = FakeHandles {
        grabs: capture.grabs.clone(),
        popups: capture.popups.clone(),
        drawn: capture.drawn.clone(),
        tree: ax.tree.clone(),
        acted: ax.acted.clone(),
        ax_reads: ax.reads.clone(),
        ax_background: ax.background.clone(),
        ax_asked: ax.asked.clone(),
        ax_finished: ax.finished.clone(),
        focus: ax.focus.clone(),
        focus_reads: ax.focus_reads.clone(),
        switch_at_focus: ax.switch_at_focus.clone(),
        tree_error: ax.tree_error.clone(),
        one: ax.one.clone(),
        values_read: ax.values_read.clone(),
        foreground: capture.foreground.clone(),
        foreground_window: capture.foreground_window.clone(),
        foreground_title: capture.foreground_title.clone(),
        posted: input.posted.clone(),
        held: input.held.clone(),
        released: input.released.clone(),
        fail_after: input.fail_after.clone(),
        approached: input.approached.clone(),
        apart: input.apart.clone(),
        apart_error: input.apart_error.clone(),
        approach_error: input.approach_error.clone(),
        held_to: input.held_to.clone(),
        alive: probe.alive.clone(),
    };
    (
        Backends {
            capture: Box::new(capture),
            ax: Box::new(ax),
            input: Box::new(input),
            probe: Box::new(probe),
        },
        handles,
    )
}
