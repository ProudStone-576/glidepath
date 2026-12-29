//! The OS seams. Each client implements these for its platform; `fakes`
//! implements them for tests on any OS.

use crate::plan::PlannedEvent;
use crate::privacy::{AxNode, CapturePlan, ProcessProbe, TargetBinding, WindowInfo};
use crate::protocol::{AxElement, DisplayInfo, Mode};
use crate::transport::Halts;

/// One encoded frame.
#[derive(Debug, Clone)]
pub struct Frame {
    pub jpeg: Vec<u8>,
    pub width: u32,
    pub height: u32,
    /// The process the pixels came from: Some(binding) for a Private-mode
    /// frame built only from that process's windows, None for full screen.
    pub owner: Option<TargetBinding>,
}

pub trait Capture {
    /// Re-read the display layout before bounds are used for a frame
    /// (#748). Default: no-op for backends that already read live
    /// coordinates (X11) or cannot change (portal snapshots). The session
    /// calls this at the top of every capture cycle.
    fn refresh(&mut self) {}
    fn displays(&self) -> Vec<DisplayInfo>;
    /// `[x, y, w, h]` of a display in global points.
    fn display_bounds(&self, display: u32) -> Option<[f64; 4]>;
    /// Top-level windows with their owning process (for Private mode).
    fn windows(&self) -> Vec<WindowInfo>;
    /// The app instance that owns the window with keyboard focus, when the
    /// OS can tell. Default: unknown (the stacking order decides).
    fn foreground(&self) -> Option<TargetBinding> {
        None
    }
    /// The window with keyboard focus itself (its handle; never sent), for
    /// apps with several windows in one process. Default: not told apart.
    fn foreground_window(&self) -> u64 {
        0
    }
    /// The title of that window, as its title bar shows it. Default: unknown.
    fn foreground_title(&self) -> Option<String> {
        None
    }
    /// The image name of a process, without its extension (`msedge`):
    /// `client.state.frontmost_app` in whole-screen sessions. Default: unknown.
    fn app_name(&self, _pid: u32) -> Option<String> {
        None
    }
    /// Whether `window_at` answers: hit testing is checked before Drive
    /// clicks only on backends that can do it.
    fn hit_tests(&self) -> bool {
        false
    }
    /// The process whose top-level window is under a global point right now
    /// (click-through windows skipped), as a click there would land.
    /// The pointer in global points, when the OS reports it.
    fn pointer(&self) -> Option<(f64, f64)> {
        None
    }

    fn window_at(&self, _x: f64, _y: f64) -> Option<u32> {
        None
    }
    /// Capture what `plan` allows: its region, masked to `plan.keep` when set.
    /// Windows: Windows.Graphics.Capture (per window in Private mode).
    /// Linux: X11 per-window capture, or the ScreenCast portal on Wayland.
    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String>;
}

#[derive(Debug, Clone, PartialEq)]
pub enum AxAction {
    Press,
    Focus,
    Insert(String),
}

/// The element with keyboard focus, from the accessibility API.
#[derive(Debug, Clone, PartialEq)]
pub struct Focused {
    pub pid: u32,
    pub role: String,
    /// Its name (else help text, else the nearest named ancestor's), never its value.
    pub title: String,
    /// false: known to take no typing (a read-only document, a web page
    /// itself); true: an editable value; None: the backend cannot tell.
    pub editable: Option<bool>,
}

/// One element on a hit test's chain: role, name and global rect.
#[derive(Debug, Clone, PartialEq)]
pub struct HitPart {
    pub role: String,
    pub name: String,
    pub rect: [f64; 4],
    /// A password or other protected field.
    pub secure: bool,
}

/// What one of the user's own clicks landed on, while they show a task
/// (`demo`): as `hit_chain`, and whether a dialog holds it.
#[derive(Debug, Clone, PartialEq)]
pub struct Shown {
    pub pid: u32,
    /// Empty when `pid` is not the app that was asked about.
    pub chain: Vec<HitPart>,
    pub dialog: bool,
}

pub trait Accessibility {
    /// The bound target's accessibility tree, rects in pixels of the frame
    /// that shows `region` at `frame` size. Reads only that process.
    /// Windows: UI Automation. Linux: AT-SPI.
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String>;
    /// One control of the last tree, read again by itself, when it is still
    /// what shows at its middle. None when that is not so, or the backend
    /// cannot tell: the whole tree is then read again.
    fn reread(
        &mut self,
        _target: TargetBinding,
        _element: &AxElement,
        _region: [f64; 4],
        _frame: [u32; 2],
    ) -> Option<AxNode> {
        None
    }
    /// Act on an element without the pointer (invoke, focus, set value).
    /// Returns the `observed.via` value: ax-press, ax-focus, ax-insert, ax-value.
    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String>;
    /// The control under a global point right now: its process and global
    /// `[x, y, w, h]`. None when unknown (a coordinate fallback is then refused).
    /// The element with keyboard focus anywhere on the desktop, or None when
    /// unknown. The session only sends it when it belongs to the target app.
    fn focused(&mut self) -> Option<Focused> {
        None
    }

    fn element_at(&mut self, _x: f64, _y: f64) -> Option<(u32, [f64; 4])> {
        None
    }
    /// What a click at a global point would hit: the owning pid, and from
    /// the smallest element there up through its ancestors (at most a few
    /// levels), each one's normalized role, name and global rect. None when
    /// the backend cannot tell. A quick check of one control when reading
    /// the whole tree is too slow.
    fn hit_chain(&mut self, _x: f64, _y: f64) -> Option<(u32, Vec<HitPart>)> {
        None
    }
    /// The control of `app` under a point the user clicked. For any other app
    /// only its process id is read.
    fn shown_at(&mut self, app: u32, x: f64, y: f64) -> Option<Shown> {
        let (pid, mut chain) = self.hit_chain(x, y)?;
        if pid != app {
            chain.clear();
        }
        let dialog = chain.iter().any(|p| p.role == "dialog");
        Some(Shown { pid, chain, dialog })
    }
    /// The text of the plain field of `app` under a point, for one comparison
    /// on this device (`demo`). None for a password field, for anything that
    /// is not a field, and where a backend cannot read it.
    fn value_at(&mut self, _app: u32, _x: f64, _y: f64) -> Option<String> {
        None
    }
    /// Start reading `target`'s tree in the background; the result comes
    /// back from `poll_tree` with `tag`. False: this backend reads only
    /// synchronously (`tree`), and the session does that instead.
    fn begin_tree(&mut self, _tag: u32, _target: TargetBinding, _region: [f64; 4], _frame: [u32; 2]) -> bool {
        false
    }
    /// A background read that has finished, with its tag. Never blocks.
    fn poll_tree(&mut self) -> Option<(u32, Result<Vec<AxNode>, String>)> {
        None
    }
}

/// What `Input::open` started.
#[derive(Debug, Clone, PartialEq)]
pub struct Opened {
    /// `observed.via`.
    pub via: &'static str,
    /// The app that came to the front, when the backend can tell.
    pub app: Option<String>,
    /// Its window came to the front and answers input (the app is ready);
    /// false: started, but not ready within the backend's limit.
    pub ready: bool,
}

pub trait Input {
    /// `input_backend` in session.create.
    fn name(&self) -> &'static str;
    /// Post events. Background mode delivers to `target` only (no pointer
    /// takeover); drive mode posts system input. Returns `observed.via`.
    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String>;
    /// The window the next post was approved for (`Capture::foreground_window`;
    /// None: any). A backend that types over time sends no key once another
    /// one is in front, the first one included.
    fn only_into(&mut self, _window: Option<u64>) {}
    /// The brain's stops, seen as they arrive. A backend whose actions take
    /// time (typing, the pointer's way, an app starting) ends the one under
    /// way with an error as soon as one is pending.
    fn watch_halts(&mut self, _halts: Halts) {}
    /// Keys and buttons the agent holds down now (`plan::Held::names`). A
    /// backend that posts system input tracks them, leaves them out of its
    /// "user holds a modifier" check, and lets go of them in `release_all`.
    fn held(&self) -> Vec<String> {
        Vec::new()
    }
    /// Let go of everything the agent holds; returns what was released. The
    /// session calls it on Esc twice, user takeover, a failed post, `release
    /// all` and exit. A backend whose post fails part way through also
    /// releases before returning the error.
    fn release_all(&mut self) -> Result<Vec<String>, String> {
        Ok(Vec::new())
    }
    /// Let go as a stop does (Esc twice, takeover, a failed post, exit): a
    /// held mouse button first goes back to where it went down
    /// (`Held::let_go_events`), so the control it was dragged onto does not
    /// fire. Backends that hold a button override it.
    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_all()
    }
    /// How fast the pointer travels to where it acts, in points per second;
    /// None (the default) puts it there at once. Backends without a pointer
    /// of their own ignore it.
    fn set_pointer_speed(&mut self, _points_per_s: Option<f64>) {}
    /// Drive: bring the pointer to a point at that speed, before the last
    /// checks and the post. Nothing is pressed; the user's own input or
    /// hand on the mouse stops it with an error. At once: does nothing.
    fn approach(&mut self, _x: f64, _y: f64, _target: Option<TargetBinding>) -> Result<(), String> {
        Ok(())
    }
    /// Drive, before the last checks: a new click at this point must not make
    /// a double click with the one before it. A backend whose system pairs
    /// clicks by time and place waits that time out; a stop or the user's own
    /// input ends the wait with an error.
    fn apart(&mut self, _x: f64, _y: f64) -> Result<(), String> {
        Ok(())
    }
    /// `open "name"` outside dry-run: start an app by name, or open an http,
    /// https or mailto link the brain has checked. Returns `observed.via`.
    /// Backends without a launcher say so.
    fn open(&mut self, _name: &str) -> Result<Opened, String> {
        Err("bad_command: this client cannot open apps or folders yet".into())
    }
}

/// Every OS seam a client needs, boxed so the session is OS-neutral.
pub struct Backends {
    pub capture: Box<dyn Capture>,
    pub ax: Box<dyn Accessibility>,
    pub input: Box<dyn Input>,
    pub probe: Box<dyn ProcessProbe>,
}
