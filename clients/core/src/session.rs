//! One client session with the brain: send frames and element tables, run the
//! brain's commands through the mode gate, answer confirmations and queries.
//!
//! Defaults are the safe ones: dry-run mode (plan, post nothing), full-screen
//! capture unless the user picks Private mode, confirmations denied by a
//! client without UI, Esc twice stops everything.

use std::collections::VecDeque;
use std::collections::hash_map::RandomState;
use std::hash::BuildHasher;
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};

use crate::backend::{AxAction, Backends};
use crate::draw::{self, Board, Change, Scene, Touched};
use crate::lines::{self, Line};
use crate::media::{self, MediaKind};
use crate::plan::{self, Mapping};
use crate::privacy::{self, AxNode, CaptureScope, FrameGuard, TargetBinding};
use crate::protocol::brain::{DrawBy, DrawEvent, DrawKind};
use crate::protocol::*;
use crate::safety::{self, ConfirmPolicy, Decision, InputArbiter, UserEvent};
use crate::transport::{Halts, Incoming, Transport};

#[derive(Debug, Clone)]
pub struct ClientConfig {
    /// `client` in session.create, e.g. "glidepath-windows/0.1".
    pub client_name: String,
    pub mode: Mode,
    pub scope: CaptureScope,
    pub drive_consent: bool,
    pub confirm: ConfirmPolicy,
    /// `platform` in session.create (macos, windows, linux): the brain plans
    /// ctrl shortcuts on Windows and Linux. From the client name by default.
    pub platform: Option<String>,
    /// Whole-screen sessions: send the frontmost app's element table with
    /// each frame, so the planner can act on controls by number everywhere,
    /// not only in a session bound to one app. The frame already shows the
    /// whole screen; secure fields stay out of every table.
    pub screen_elements: bool,
    /// Processes whose windows are never read or picked as frontmost (the
    /// client's own panel and overlay).
    pub skip_pids: Vec<u32>,
    /// Routines the user saved (protocol `routines.set` rows: name and plan).
    /// Some, even empty, offers the `routines` capability: the brain then
    /// replays "run <name>" and offers a candidate after a verified task.
    pub routines: Option<Vec<Value>>,
    /// The host stores conditions with a routine, counts its replays and can
    /// send a demonstration (capability `routines.learn`, with `routines`).
    pub learn: bool,
    /// The host changes the look of its on-screen text and its pointer speed
    /// itself when the user asks (capability `look`), so a Live model that
    /// hears the same words leaves it alone.
    pub look: bool,
    /// Silence ends the user's recordings, not a key they let go of
    /// (capability `voice.handsfree`): the brain may begin with a spoken
    /// "stop" or "open <app>" before it.
    pub hands_free: bool,
}

impl ClientConfig {
    pub fn new(client_name: &str) -> Self {
        ClientConfig {
            client_name: client_name.to_string(),
            mode: Mode::DryRun,
            scope: CaptureScope::FullScreen { display: 1 },
            drive_consent: false,
            confirm: ConfirmPolicy::Deny,
            platform: platform_of(client_name).map(str::to_string),
            screen_elements: false,
            skip_pids: Vec::new(),
            routines: None,
            learn: false,
            look: false,
            hands_free: false,
        }
    }
}

/// A command is in flight for some 15 ms, and a fast agent sends one every few
/// hundred: a key pressed between two steps is meant to stop it just as much.
/// Measured in benchmarks/eval: three keys pressed while a form was filled in
/// and sent stopped nothing. Longer than this and the user has seen it think.
const HANDS_OFF: Duration = Duration::from_millis(1500);

/// Drains the user's input since the last call (the OS monitor).
pub type UserMonitor = Box<dyn FnMut() -> Vec<UserEvent>>;
/// How many OS events so far said keyboard focus may have moved (foreground,
/// focus, name or state changes; WinEvents on Windows), or None when the
/// watch is off or lost. While the count stands still the focus read is
/// skipped; any event, or None, reads it again as before.
pub type FocusEvents = Box<dyn FnMut() -> Option<u64>>;
/// How many OS events so far said a top-level window appeared, closed,
/// moved, minimized or was cloaked (WinEvents on Windows), or None when the
/// watch is off. A change makes a frame due at once (at most every
/// WINDOW_FRAME_GAP); the window list itself is still read for every frame,
/// since these events arrive after the change.
pub type WindowEvents = Box<dyn FnMut() -> Option<u64>>;
pub type Confirmation = Box<dyn FnMut(&ConfirmRequest) -> bool>;
pub type StepObserver = Box<dyn FnMut(&str, Option<(f64, f64)>)>;
/// Shows drawings on the user's screen (an overlay that takes no input and
/// stays out of the captured frames).
pub type Drawer = Box<dyn FnMut(&Change)>;
/// Live mode's agent voice: PCM16, 24 kHz, mono, as it streams in.
pub type VoiceSink = Box<dyn FnMut(&[u8])>;

/// Frames are kept this long (and at most KEEP_FRAMES of them), so a slow
/// model's commands still map to the frame it planned from. Only the place of
/// the frame and of its windows are kept, not the picture. A model on a CPU
/// took 66 s for one turn (qwen3-vl:4b, benchmarks/eval): its click was
/// refused and the task stopped. An old frame lets nothing through: the window
/// under the point must still be the one that frame showed.
const KEEP_FOR: Duration = Duration::from_secs(300);
const KEEP_FRAMES: usize = 1200;
/// When the elements are read again (in the background, one read at a time).
/// Input was posted, the app or its windows changed: with the next frame.
/// The picture changed: no sooner than TABLE_GAP after the last read, and
/// twice as long each time such a read finds the same elements (a video),
/// up to TABLE_REFRESH. The picture is the same: after TABLE_SETTLE, for what
/// pixels do not show (a browser builds a page's elements once someone reads
/// them), and twice as long each time nothing is new, up to TABLE_IDLE.
const TABLE_GAP: Duration = Duration::from_millis(200);
const TABLE_REFRESH: Duration = Duration::from_millis(1500);
const TABLE_SETTLE: Duration = Duration::from_millis(300);
const TABLE_IDLE: Duration = Duration::from_millis(5000);
/// After input is posted, frames follow at these delays (then the host's
/// usual pace), so the planner sees the app's reaction without waiting a
/// whole capture interval.
const FOLLOW_UP: [Duration; 2] = [Duration::from_millis(70), Duration::from_millis(250)];
/// After commands run, keyboard focus is polled every FOCUS_POLL and
/// `client.state` goes out once it has not changed for FOCUS_SETTLED (the
/// brain trusts such a report at once), or after FOCUS_SETTLE_LIMIT as it
/// is; an unsettled report is sent again after STATE_AGAIN, when the brain
/// trusts any report.
const FOCUS_POLL: Duration = Duration::from_millis(40);
const FOCUS_SETTLED: Duration = Duration::from_millis(200);
const FOCUS_SETTLE_LIMIT: Duration = Duration::from_millis(1000);
const STATE_AGAIN: Duration = Duration::from_millis(1300);
/// The least time between frames made due by window events, so dragging a
/// window cannot flood the brain with frames.
const WINDOW_FRAME_GAP: Duration = Duration::from_millis(150);

/// A focus read while it settles: what, unchanged since when, read when.
type FocusSeen = (Option<(String, String, Option<bool>)>, Instant, Instant);
const TABLE_LIMIT: Duration = Duration::from_millis(2500);
/// A list of password fields older than this is read again before drawing.
const SECURE_REFRESH: Duration = Duration::from_millis(2500);

/// A background element-table read in flight: what it was asked for.
struct PendingTable {
    seq: u32,
    target: TargetBinding,
    region: [f64; 4],
    size: [u32; 2],
    /// The app's window rects when it was asked: moved windows make it stale.
    rects: Vec<[f64; 4]>,
    asked: Instant,
    /// The picture it was asked with (`Client::picture`).
    picture: u64,
    /// Input was posted since: what it finds may be from before that.
    outdated: bool,
}

/// What the last element table was read from.
struct TableBasis {
    target: TargetBinding,
    /// The app's window rects.
    rects: Vec<[f64; 4]>,
    at: Instant,
    picture: u64,
}

/// Where one app's password fields are (global points): the app, its window
/// rects then, when they were read, and the fields.
struct SecureFields {
    target: TargetBinding,
    windows: Vec<[f64; 4]>,
    at: Instant,
    fields: Vec<[f64; 4]>,
}

/// A web or mail link, not an app name (`open "https://..."`).
fn is_link(target: &str) -> bool {
    let t = target.trim().to_ascii_lowercase();
    ["http://", "https://", "mailto:"].iter().any(|p| t.starts_with(p))
}

fn rects_of(windows: &[privacy::WindowInfo], target: TargetBinding) -> Vec<[f64; 4]> {
    windows
        .iter()
        .filter(|w| w.owner == target && w.on_screen)
        .map(|w| w.rect)
        .collect()
}

/// An approved line whose window or focus changed since the approval
/// (`WireCommand.expect`): refused, nothing posted.
pub const CONTEXT_CHANGED: &str = "context_changed";
pub const COVERED: &str = "off_target_window: another window is now over that point; nothing was clicked";
pub const UNKNOWN_AT_POINT: &str =
    "off_target_window: Windows could not say what is under that point; nothing was clicked";
/// The accessibility backends' answer for a control with no press action.
pub const NO_PRESS: &str = "bad_command: element has no press action";
/// An editor whose text is typed, never set as a whole: setting it would drop
/// its formatting and what the user can undo.
pub const TYPED_INTO: &str = "bad_command: this text is typed, not set";
const KEEP_TABLES: usize = 8;
/// What has the focus and takes no text (`Expect::text`).
const NO_TEXT_ROLES: [&str; 7] = ["row", "button", "link", "tab", "menuitem", "checkbox", "radio"];
const TEXT_FOCUS_WAIT: Duration = Duration::from_millis(800);

pub struct Client<T: Transport> {
    pub cfg: ClientConfig,
    t: T,
    pub(crate) b: Backends,
    started: Instant,
    ids: u64,
    pub session: Option<String>,
    seq: u32,
    frames: VecDeque<(u32, Mapping)>,
    /// The windows on screen when each frame was captured (seq, windows).
    frame_windows: VecDeque<(u32, Instant, Vec<privacy::WindowInfo>)>,
    /// Background element reads: the one in flight, what the last table was
    /// read from (None: read again), and the least time to the next read
    /// for a changed picture.
    pending: Option<PendingTable>,
    table_basis: Option<TableBasis>,
    table_gap: Duration,
    /// The least time to the next read while the picture stays the same.
    table_idle: Duration,
    /// Counts the frames whose picture differs from the one before, and the
    /// last picture itself.
    picture: u64,
    last_jpeg: Vec<u8>,
    /// The brain's stops, seen as they arrive.
    halts: Option<Halts>,
    /// When input was last posted, and how many follow-up frames went out since.
    follow_up: Option<(Instant, usize)>,
    /// The newest frame when input was last posted.
    input_seq: u32,
    /// When commands last ran, and how many state reports went out since.
    state_due: Option<(Instant, usize)>,
    /// The window in front as last reported.
    front_told: Option<String>,
    /// The id of the last command this client ran.
    last_cmd: Option<String>,
    focus_seen: Option<FocusSeen>,
    /// The last app named in `frontmost_app`: one process lookup per app.
    front_name: Option<(TargetBinding, Option<String>)>,
    guard: FrameGuard,
    /// Recent element tables: id, the app instance they were read from, elements.
    tables: VecDeque<(String, TargetBinding, Vec<AxElement>)>,
    last_table: Option<(TargetBinding, Vec<AxElement>, [u32; 2])>,
    /// The app the brain was told is being read (`tell_reading`), until its table goes out.
    reading_told: Option<TargetBinding>,
    /// The window title sent with it.
    last_title: Option<String>,
    table_serial: u32,
    arbiter: InputArbiter,
    /// Commands not finished yet, the running one first.
    queue: VecDeque<WireCommand>,
    /// When the `wait` at the front of the queue is over.
    wake: Option<Instant>,
    /// When the agent last posted input, for [`HANDS_OFF`]. None once the user
    /// has taken over or answered a question: what they do next is theirs.
    acted: Option<Instant>,
    /// The user took over, also in the middle of a batch. The host reads and
    /// clears it, to say so.
    pub took_over: bool,
    /// What kind of input that was, for the log. Never which key.
    pub took_over_by: &'static str,
    /// The last command run opened an app that came back ready (its window
    /// in front and answering): a `wait` right after it is skipped.
    opened_ready: bool,
    /// Keys the `front` window token: random per client, so a token says
    /// only "the same window as before", never which app.
    salt: RandomState,
    /// Results not sent yet.
    finished: Vec<CommandResult>,
    stopped: bool,
    /// The OS user-input monitor (low-level hooks on Windows), polled between
    /// brain messages and before every command, so takeover and Esc twice
    /// fire while a batch runs.
    monitor: Option<UserMonitor>,
    focus_events: Option<FocusEvents>,
    /// The focus-event count taken just before the last focus read.
    focus_mark: Option<u64>,
    window_events: Option<WindowEvents>,
    /// The window-event count and the time when the last frame was captured.
    window_mark: Option<(Option<u64>, Instant)>,
    pub confirmation: Option<Confirmation>,
    pub observer: Option<StepObserver>,
    /// Shows drawings. Some offers the `draw` capability; without one draw
    /// lines are acknowledged and nothing is shown.
    pub drawer: Option<Drawer>,
    board: Board,
    secure: Option<SecureFields>,
    text_scale: f64,
    /// Plays Live mode's agent voice; without one the audio is dropped.
    pub voice: Option<VoiceSink>,
    /// Local-only notes (never sent to the brain or a model).
    pub log: Vec<String>,
    pub said: Vec<String>,
    pub labels: Vec<String>,
    pub results: Vec<CommandResult>,
}

impl<T: Transport> Client<T> {
    pub fn new(cfg: ClientConfig, t: T, mut b: Backends) -> Self {
        let guard = FrameGuard::new(&cfg.scope);
        let halts = t.halts();
        if let Some(halts) = &halts {
            b.input.watch_halts(halts.clone());
        }
        Client {
            cfg,
            t,
            b,
            started: Instant::now(),
            ids: 0,
            session: None,
            seq: 0,
            frames: VecDeque::new(),
            frame_windows: VecDeque::new(),
            pending: None,
            table_basis: None,
            table_gap: TABLE_GAP,
            table_idle: TABLE_SETTLE,
            picture: 0,
            last_jpeg: Vec::new(),
            halts,
            follow_up: None,
            input_seq: 0,
            state_due: Some((Instant::now(), 0)),
            front_told: None,
            last_cmd: None,
            focus_seen: None,
            front_name: None,
            guard,
            tables: VecDeque::new(),
            last_table: None,
            reading_told: None,
            last_title: None,
            table_serial: 0,
            arbiter: InputArbiter::new(),
            queue: VecDeque::new(),
            wake: None,
            acted: None,
            took_over: false,
            took_over_by: "",
            opened_ready: false,
            salt: RandomState::new(),
            finished: Vec::new(),
            stopped: false,
            monitor: None,
            focus_events: None,
            focus_mark: None,
            window_events: None,
            window_mark: None,
            confirmation: None,
            observer: None,
            drawer: None,
            board: Board::default(),
            secure: None,
            text_scale: 1.0,
            voice: None,
            log: Vec::new(),
            said: Vec::new(),
            labels: Vec::new(),
            results: Vec::new(),
        }
    }

    pub fn now(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    pub fn stopped(&self) -> bool {
        self.stopped
    }

    pub(crate) fn send(&mut self, kind: &str, data: &impl Serialize) -> Result<(), String> {
        self.ids += 1;
        let text = encode(kind, self.session.as_deref(), self.now(), self.ids, data);
        self.t.send_text(text)
    }

    fn binding(&self) -> Option<TargetBinding> {
        self.cfg.scope.binding()
    }

    /// Send `session.create` and wait for `session.created`.
    pub fn start(&mut self, timeout: Duration) -> Result<SessionCreated, String> {
        self.start_with_owner(timeout, None)
    }

    /// Only the desktop process that launched this planner can attest to user consent.
    pub fn start_with_owner(&mut self, timeout: Duration, owner: Option<&str>) -> Result<SessionCreated, String> {
        let mut modes = vec![Mode::DryRun];
        if self.cfg.mode != Mode::DryRun {
            modes.push(self.cfg.mode);
        }
        let target_app = match &self.cfg.scope {
            CaptureScope::Private { name, .. } => Some(name.clone()),
            CaptureScope::FullScreen { .. } => None,
        };
        let mut capabilities = vec![CAPABILITIES[0].to_string()];
        if target_app.is_some() || self.cfg.screen_elements {
            // Tables for the bound app, or for the frontmost app on the whole screen.
            capabilities.push(CAPABILITIES[1].to_string());
        }
        if self.cfg.routines.is_some() {
            capabilities.push("routines".to_string());
            if self.cfg.learn {
                capabilities.push("routines.learn".to_string());
            }
        }
        if self.drawer.is_some() {
            capabilities.push("draw".to_string());
        }
        if self.cfg.look {
            capabilities.push("look".to_string());
        }
        if self.cfg.hands_free {
            capabilities.push("voice.handsfree".to_string());
        }
        // The brain uses the first display until the frame metadata arrives.
        let mut displays = self.b.capture.displays();
        if self.cfg.platform.as_deref() == Some("windows")
            && let CaptureScope::Private { display, .. } = self.cfg.scope
            && let Some(index) = displays.iter().position(|d| d.id == display)
        {
            displays[..=index].rotate_right(1);
        }
        let create = SessionCreate {
            client: self.cfg.client_name.clone(),
            displays,
            modes,
            mode: self.cfg.mode,
            input_backend: if self.cfg.mode.posts_nothing() {
                "dry-run".into()
            } else {
                self.b.input.name().into()
            },
            target_app,
            capabilities,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            platform: self.cfg.platform.clone(),
        };
        if let Some(token) = owner {
            let mut data = serde_json::to_value(create).map_err(|e| e.to_string())?;
            data["owner_token"] = json!(token);
            self.send(ev::SESSION_CREATE, &data)?;
        } else {
            self.send(ev::SESSION_CREATE, &create)?;
        }
        let deadline = Instant::now() + timeout;
        while Instant::now() < deadline {
            if let Some(BrainEvent::SessionCreated(c)) = self.pump(deadline - Instant::now())? {
                if c.routines
                    && let Some(rows) = self.cfg.routines.clone()
                {
                    // Only after the brain says it takes them; never starts a task.
                    self.send(ev::ROUTINES_SET, &json!({ "routines": rows }))?;
                }
                return Ok(c);
            }
        }
        Err("no session.created from the brain".into())
    }

    pub fn send_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text }))
    }

    /// Typed into the running Live conversation: its model answers.
    pub fn send_live_text(&mut self, text: &str) -> Result<(), String> {
        self.send(ev::INPUT_TEXT_APPEND, &json!({ "text": text, "live": true }))
    }

    pub fn send_audio(&mut self, seq: u32, pcm: &[u8]) -> Result<(), String> {
        self.t
            .send_binary(media::encode(MediaKind::AudioIn, self.now(), seq, pcm))
    }

    /// Start Live mode: one realtime model hears the audio sent with
    /// `send_audio`, watches the frames and acts through the usual commands.
    /// `provider`: e.g. "gemini-live:..." or "openai-realtime:..."; None is the
    /// brain's default. `speak`: the agent answers aloud (`voice`).
    pub fn start_live(&mut self, provider: Option<&str>, speak: bool) -> Result<(), String> {
        let start = LiveStart {
            provider: provider.map(str::to_string),
            speak: Some(speak),
        };
        self.send(ev::LIVE_START, &start)
    }

    pub fn stop_live(&mut self) -> Result<(), String> {
        self.send(ev::LIVE_STOP, &json!({}))
    }

    pub fn end_audio(&mut self) -> Result<(), String> {
        self.send("input.audio.end", &json!({}))
    }

    /// Capture and send one frame if the scope allows it, then the target's
    /// element table (Private mode). Returns whether a frame was sent.
    /// A follow-up frame is due now: input was posted and the next of the
    /// FOLLOW_UP delays has passed. Hosts capture then, besides their pace.
    /// Also due when a window appeared, closed or moved since the last frame
    /// (at most every WINDOW_FRAME_GAP).
    pub fn frame_due(&mut self) -> bool {
        let follow_up = self
            .follow_up
            .is_some_and(|(at, n)| n < FOLLOW_UP.len() && at.elapsed() >= FOLLOW_UP[n]);
        follow_up || self.windows_changed()
    }

    fn windows_changed(&mut self) -> bool {
        let Some(count) = self.window_events.as_mut().and_then(|f| f()) else {
            return false;
        };
        match self.window_mark {
            Some((seen, at)) => seen != Some(count) && at.elapsed() >= WINDOW_FRAME_GAP,
            None => false, // no frame yet: the host's first capture comes anyway
        }
    }

    fn posted_input(&mut self) {
        self.follow_up = Some((Instant::now(), 0));
        self.acted = Some(Instant::now());
        self.input_seq = self.seq;
        // The elements known so far are from before it.
        self.table_basis = None;
        self.table_gap = TABLE_GAP;
        self.table_idle = TABLE_SETTLE;
        if let Some(p) = &mut self.pending {
            p.outdated = true;
        }
    }

    /// The brain sent a stop this client has not come to yet.
    fn halted(&self) -> bool {
        self.halts.as_ref().is_some_and(Halts::pending)
    }

    pub fn capture_once(&mut self) -> Result<bool, String> {
        if self.stopped || self.guard.tripped().is_some() {
            return Ok(false);
        }
        if let Some((at, n)) = self.follow_up {
            // A frame now counts for every follow-up delay already passed.
            let n = FOLLOW_UP.iter().skip(n).take_while(|d| at.elapsed() >= **d).count() + n;
            self.follow_up = (n < FOLLOW_UP.len()).then_some((at, n));
        }
        self.poll_tables()?;
        // Taken before the window list is read, so a change during the read
        // makes the next frame due.
        let count = self.window_events.as_mut().and_then(|f| f());
        self.window_mark = Some((count, Instant::now()));
        // Live layout first (#748): bounds, windows and input must agree
        // with the OS right now, not with startup coordinates.
        self.b.capture.refresh();
        let display = self.cfg.scope.display();
        let bounds = self.b.capture.display_bounds(display).ok_or("unknown display")?;
        let windows = self.b.capture.windows();
        let plan = match privacy::plan_capture(&self.cfg.scope, bounds, &windows) {
            Ok(p) => p,
            Err(why) => {
                self.log.push(format!("no frame: {why:?}"));
                return Ok(false);
            }
        };
        // Commands run in this same loop, so every input acknowledged so far
        // was posted before this instant and none during the grab.
        let captured = self.now();
        let frame = self.b.capture.grab(display, &plan)?;
        if !self.guard.allow(frame.owner, self.b.probe.as_ref()) {
            self.log
                .push(format!("capture stopped: {}", self.guard.tripped().unwrap_or("guard")));
            return Ok(false);
        }
        self.seq += 1;
        let seq = self.seq;
        let size = [frame.width, frame.height];
        if frame.jpeg != self.last_jpeg {
            self.picture += 1;
            self.last_jpeg.clone_from(&frame.jpeg);
        }
        self.t
            .send_binary(media::encode(MediaKind::ScreenFrame, self.now(), seq, &frame.jpeg))?;
        let private = plan.keep.is_some();
        let meta = FrameMeta {
            seq,
            width: frame.width,
            height: frame.height,
            display,
            scale: frame.width as f64 / plan.region[2],
            changed_rect: None,
            region: private.then_some(plan.region),
            windows: plan.windows,
            captured: Some(captured),
        };
        self.send(ev::FRAME_META, &meta)?;
        self.frames.push_back((
            seq,
            Mapping {
                region: plan.region,
                frame: size,
            },
        ));
        self.frame_windows.push_back((seq, Instant::now(), windows.clone()));
        // Both lists grow together: trim them together, oldest first.
        while self.frames.len() > 1
            && (self.frames.len() > KEEP_FRAMES
                || self
                    .frame_windows
                    .front()
                    .is_some_and(|(_, at, _)| at.elapsed() > KEEP_FOR))
        {
            self.frames.pop_front();
            self.frame_windows.pop_front();
        }
        self.follow_windows(&windows)?;
        self.table_for_frame(seq, plan.region, size, &windows)?;
        // The user may have changed windows since the last command. The brain
        // binds a yes to the window it was told is in front, so it must know.
        if self.state_due.is_none()
            && matches!(self.cfg.scope, CaptureScope::FullScreen { .. })
            && self.front_token() != self.front_told
        {
            self.state_due = Some((Instant::now(), 0));
            self.focus_seen = None;
        }
        self.report_state()?;
        Ok(true)
    }

    /// The element table for the frame just sent: read now, or begun in the
    /// background and sent when ready.
    fn table_for_frame(
        &mut self,
        seq: u32,
        region: [f64; 4],
        size: [u32; 2],
        windows: &[privacy::WindowInfo],
    ) -> Result<(), String> {
        let bound = self.binding();
        let Some(target) = self.table_target(region, windows) else {
            return Ok(());
        };
        if self.pending.is_none() && self.table_holds(target, &rects_of(windows, target), size, self.table_idle, None) {
            // The same picture, and nothing done since: say so at once, so
            // the brain does not wait for a table that will not come.
            return self.send_unchanged(seq, size);
        }
        if self.request_table(target, seq, region, size, windows) {
            return self.tell_reading(target, seq, size); // read in the background, sent when it is ready
        }
        match self.send_table(target, seq, region, size) {
            Ok(()) => Ok(()),
            Err(e) if bound.is_some() => Err(e),
            // An elevated, closing or hung app: the frame still went out and
            // the planner falls back to coordinates for this one.
            Err(e) => {
                self.log.push(format!("no element table for the frontmost app: {e}"));
                Ok(())
            }
        }
    }

    /// The app whose elements a frame of `region` comes with: the session's
    /// target, else the one in front.
    fn table_target(&self, region: [f64; 4], windows: &[privacy::WindowInfo]) -> Option<TargetBinding> {
        self.binding().or_else(|| {
            self.cfg
                .screen_elements
                .then(|| privacy::frontmost(windows, region, &self.cfg.skip_pids, self.b.capture.foreground()))?
        })
    }

    /// The table the brain has is of another app than the one in front, whose
    /// first read takes a while (measured: File Explorer, over 300 ms). Say so
    /// once: the brain planned every such task from the window before.
    fn tell_reading(&mut self, target: TargetBinding, seq: u32, size: [u32; 2]) -> Result<(), String> {
        let other = self.last_table.as_ref().is_some_and(|(t, ..)| *t != target);
        let (true, Some((table, _, _)), false) = (other, self.tables.back(), self.reading_told == Some(target)) else {
            return Ok(());
        };
        let table = table.clone();
        self.reading_told = Some(target);
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: None,
                truncated: None,
                unchanged: None,
                reading: Some(true),
                window: None,
            },
        )
    }

    /// The last table was read from this app where it is now, no longer ago
    /// than `same` when the picture is still the one it was read with, or
    /// `changed` when it is not (None: then it never holds).
    fn table_holds(
        &self,
        target: TargetBinding,
        rects: &[[f64; 4]],
        size: [u32; 2],
        same: Duration,
        changed: Option<Duration>,
    ) -> bool {
        self.table_basis.as_ref().is_some_and(|b| {
            let limit = if b.picture == self.picture { Some(same) } else { changed };
            b.target == target
                && b.rects == rects
                && self.last_table.as_ref().is_some_and(|(_, _, s)| *s == size)
                && limit.is_some_and(|l| b.at.elapsed() < l)
        })
    }

    /// Background element reads (backends that offer them): at most one in
    /// flight, and a new one only when the last table may no longer hold
    /// (TABLE_GAP). Returns false when the backend reads only synchronously.
    fn request_table(
        &mut self,
        target: TargetBinding,
        seq: u32,
        region: [f64; 4],
        size: [u32; 2],
        windows: &[privacy::WindowInfo],
    ) -> bool {
        if let Some(p) = &self.pending {
            if p.asked.elapsed() < TABLE_LIMIT {
                return true; // still reading; this frame goes without a new table
            }
            self.log
                .push(format!("element read for frame {} took too long; dropped", p.seq));
            self.pending = None;
        }
        let rects = rects_of(windows, target);
        if self.table_holds(target, &rects, size, self.table_idle, Some(self.table_gap)) {
            return true; // too soon to read again
        }
        if !self.b.ax.begin_tree(seq, target, region, size) {
            return false;
        }
        self.pending = Some(PendingTable {
            seq,
            target,
            region,
            size,
            rects,
            asked: Instant::now(),
            picture: self.picture,
            outdated: false,
        });
        true
    }

    /// Send a background read that has finished, tagged with the frame it
    /// was read for. Dropped when it is not the read in flight or the app's
    /// windows moved while it was read (its numbers would point elsewhere).
    fn poll_tables(&mut self) -> Result<(), String> {
        while let Some((tag, result)) = self.b.ax.poll_tree() {
            let Some(p) = self.pending.take_if(|p| p.seq == tag) else {
                continue; // a read already given up on
            };
            let windows = self.b.capture.windows();
            if rects_of(&windows, p.target) != p.rects {
                self.log
                    .push(format!("element read for frame {} dropped: the windows moved", p.seq));
                continue;
            }
            if self.table_target(p.region, &windows) != Some(p.target) {
                self.log.push(format!(
                    "element read for frame {} dropped: another app is in front",
                    p.seq
                ));
                self.read_again()?;
                continue;
            }
            match result {
                Ok(tree) => {
                    self.note_secure(p.target, p.region, p.size, &tree, p.rects.clone());
                    let table = self.table_serial;
                    self.send_tree(p.target, p.seq, p.size, &tree)?;
                    if p.outdated {
                        // Read around the time of the input: read again now,
                        // for the newest frame, not with the next one.
                        self.read_again()?;
                        continue;
                    }
                    let moved = self.table_basis.as_ref().is_some_and(|b| b.picture != p.picture);
                    let same = table == self.table_serial;
                    self.table_gap = if moved && same {
                        (self.table_gap * 2).min(TABLE_REFRESH)
                    } else {
                        TABLE_GAP
                    };
                    self.table_idle = if moved || !same {
                        TABLE_SETTLE
                    } else {
                        (self.table_idle * 2).min(TABLE_IDLE)
                    };
                    self.table_basis = Some(TableBasis {
                        target: p.target,
                        rects: p.rects,
                        at: p.asked,
                        picture: p.picture,
                    });
                }
                Err(e) => self.log.push(format!("no element table: {e}")),
            }
        }
        Ok(())
    }

    /// Begin the element read for the newest frame, if it shows the screen
    /// after the last input.
    fn read_again(&mut self) -> Result<(), String> {
        let Some((seq, map)) = self.frames.back().copied().filter(|(seq, _)| *seq > self.input_seq) else {
            return Ok(()); // the frame that follows the input brings it
        };
        let windows = self.b.capture.windows();
        self.table_for_frame(seq, map.region, map.frame, &windows)
    }

    fn send_table(&mut self, target: TargetBinding, seq: u32, region: [f64; 4], size: [u32; 2]) -> Result<(), String> {
        let tree = self.b.ax.tree(target, region, size)?;
        let rects = rects_of(&self.b.capture.windows(), target);
        self.note_secure(target, region, size, &tree, rects);
        self.send_tree(target, seq, size, &tree)
    }

    fn send_tree(&mut self, target: TargetBinding, seq: u32, size: [u32; 2], tree: &[AxNode]) -> Result<(), String> {
        let (elements, truncated) = privacy::element_table(tree, target, size);
        // Only of the app whose elements these are: no other app is named.
        let front = self.b.capture.foreground() == Some(target);
        let window = front.then(|| self.b.capture.foreground_title()).flatten();
        let same = self.last_table.as_ref() == Some(&(target, elements.clone(), size)) && self.last_title == window;
        if same && !self.tables.is_empty() {
            return self.send_unchanged(seq, size);
        }
        self.table_serial += 1;
        let table = format!("t{}", self.table_serial);
        self.tables.push_back((table.clone(), target, elements.clone()));
        while self.tables.len() > KEEP_TABLES {
            self.tables.pop_front();
        }
        self.last_table = Some((target, elements.clone(), size));
        self.reading_told = None;
        self.last_title.clone_from(&window);
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: Some(elements),
                truncated: truncated.then_some(true),
                unchanged: None,
                reading: None,
                window,
            },
        )
    }

    /// The last table sent is also frame `seq`'s.
    fn send_unchanged(&mut self, seq: u32, size: [u32; 2]) -> Result<(), String> {
        let Some((table, _, _)) = self.tables.back() else {
            return Ok(());
        };
        let table = table.clone();
        self.reading_told = None;
        self.send(
            ev::AX_ELEMENTS,
            &AxElements {
                table,
                frame_seq: seq,
                frame: size,
                elements: None,
                truncated: None,
                unchanged: Some(true),
                reading: None,
                window: None,
            },
        )
    }

    /// Receive and handle at most one message, and carry on after a `wait`
    /// that is over. Returns early when a `wait` ends before `timeout`.
    pub fn pump(&mut self, timeout: Duration) -> Result<Option<BrainEvent>, String> {
        let left = |t: Instant| t.saturating_duration_since(Instant::now());
        let timeout = self.wake.map_or(timeout, |t| timeout.min(left(t)));
        self.poll_tables()?;
        self.report_state()?;
        let timeout = if self.state_due.is_some() {
            timeout.min(FOCUS_POLL)
        } else {
            timeout
        };
        let text = match self.t.recv(timeout)? {
            // Only when nothing has arrived: a stop already sent comes first.
            None => return self.run_queue().map(|_| None),
            Some(Incoming::Binary(b)) => {
                // Live mode's agent voice; any other media from the brain is ignored.
                if let Ok((MediaKind::VoiceOut, _, _, pcm)) = media::decode(&b)
                    && let Some(play) = self.voice.as_mut()
                {
                    play(pcm);
                }
                return Ok(None);
            }
            Some(Incoming::Closed) => return Err("brain closed the session".into()),
            Some(Incoming::Text(t)) => t,
        };
        let event = BrainEvent::parse(&text)?;
        self.handle(&event)?;
        Ok(Some(event))
    }

    fn handle(&mut self, event: &BrainEvent) -> Result<(), String> {
        match event {
            BrainEvent::SessionCreated(c) => self.session = Some(c.session.clone()),
            BrainEvent::Label(l) => {
                if matches!(l.label.as_str(), "Paused" | "Listening") {
                    if let Some(h) = &self.halts {
                        h.handle();
                    }
                    // The task ended. As on macOS, what is left never runs and
                    // nothing stays held; the brain forgets its holds here too.
                    self.queue.clear();
                    self.wake = None;
                    self.release_input();
                }
                self.labels.push(l.label.clone());
            }
            BrainEvent::Say(s) => self.said.push(s.text.clone()),
            BrainEvent::Error(e) => self.log.push(format!("brain error {}: {}", e.code, e.message)),
            BrainEvent::Commands(c) => {
                self.queue.extend(c.cmds.iter().cloned());
                self.run_queue()?;
            }
            BrainEvent::ConfirmRequest(r) => {
                if self.confirmation.is_some() {
                    self.release_input();
                }
                let approved = !self.stopped
                    && match self.confirmation.as_mut() {
                        Some(ask) => ask(r),
                        None => self.cfg.confirm == ConfirmPolicy::Approve,
                    };
                self.acted = None; // the click or key that answered is no takeover
                self.log.push(format!("confirm {:?}: {}", approved, r.summary));
                self.send(
                    ev::CONFIRM_REPLY,
                    &ConfirmReply {
                        confirm_id: r.confirm_id.clone(),
                        approved,
                    },
                )?;
            }
            BrainEvent::AxQuery(q) => {
                // Only the bound target's elements; on the whole screen with
                // screen_elements, the focused app's (as with the tables);
                // otherwise nothing (no other app is read).
                let latest = self.frames.back().map(|(_, m)| *m);
                let target = self.readable_app();
                let (elements, frame) = match (target, latest) {
                    (Some(target), Some(m)) => {
                        let tree = self.b.ax.tree(target, m.region, m.frame)?;
                        (privacy::element_table(&tree, target, m.frame).0, Some(m.frame))
                    }
                    _ => (Vec::new(), None),
                };
                let app = match &self.cfg.scope {
                    CaptureScope::Private { name, .. } => Some(name.clone()),
                    CaptureScope::FullScreen { .. } => None,
                };
                self.send(
                    ev::AX_RESULT,
                    &AxResult {
                        query_id: q.query_id.clone(),
                        app,
                        elements,
                        frame,
                    },
                )?;
            }
            BrainEvent::LiveActivity(_)
            | BrainEvent::LiveTranscript(_)
            | BrainEvent::LiveState(_)
            | BrainEvent::TaskUpdated(_)
            | BrainEvent::RoutineReview(_)
            | BrainEvent::RoutineReplayed(_)
            | BrainEvent::Other(_) => {}
        }
        Ok(())
    }

    /// Run queued commands up to a `wait` that is not over, and send their
    /// results. It never sleeps: frames, queries and stop go on meanwhile.
    fn run_queue(&mut self) -> Result<(), String> {
        while let Some(c) = self.queue.front().cloned() {
            // The user moves first: a takeover or Esc twice since the last
            // command NACKs the rest, which then never run.
            if self.poll_user()? != Decision::Ignore {
                break;
            }
            // So does the brain's stop, already here: the next message
            // received is it or one before it.
            if self.halted() {
                break;
            }
            let line = lines::parse(&c.line);
            if let Ok(Line::Wait { ms }) = line
                && !self.stopped
                && !self.opened_ready
            {
                let now = Instant::now();
                if now < *self.wake.get_or_insert(now + Duration::from_millis(ms)) {
                    break;
                }
                self.wake = None;
            }
            let result = self.execute(&c);
            if c.element.is_some() && result.error.as_deref() == Some("stale_target") {
                // The table the brain chose from is out of date, whatever the
                // picture says: the next frame reads the controls again.
                self.table_basis = None;
                self.table_idle = TABLE_SETTLE;
            }
            // `open` already waited for the app: a fixed wait after it only
            // costs time. A web link is different: its page may still load.
            self.opened_ready = matches!(&line, Ok(Line::Open { target }) if !is_link(target))
                && result.ok
                && result
                    .observed
                    .as_ref()
                    .is_some_and(|o| o.get("ready") == Some(&Value::Bool(true)));
            self.finished.push(result);
            self.queue.pop_front();
            self.last_cmd = Some(c.cmd_id.clone());
            self.state_due = Some((Instant::now(), 0));
            self.focus_seen = None;
        }
        self.send_results()
    }

    fn send_results(&mut self) -> Result<(), String> {
        if self.finished.is_empty() {
            return Ok(());
        }
        let results = std::mem::take(&mut self.finished);
        self.results.extend(results.iter().cloned());
        self.send(ev::COMMAND_RESULTS, &CommandResults { results })
    }

    fn execute(&mut self, c: &WireCommand) -> CommandResult {
        if self.observer.is_some() {
            let position = self.destination(c);
            if let Some(notify) = &mut self.observer {
                notify(&c.line, position);
            }
        }
        let outcome = self.run(c);
        let at = self.now();
        match outcome {
            Ok(observed) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: true,
                at,
                error: None,
                observed: Some(observed),
            },
            Err(error) => CommandResult {
                cmd_id: c.cmd_id.clone(),
                ok: false,
                at,
                error: Some(error),
                observed: None,
            },
        }
    }

    fn destination(&self, c: &WireCommand) -> Option<(f64, f64)> {
        let seq = c.frame_seq.or(c.seq);
        let (_, map) = self.frames.iter().rev().find(|(s, _)| seq.is_none_or(|n| *s == n))?;
        let (x, y) = match lines::parse(&c.line).ok()? {
            Line::Draw => return None, // the overlay has the drawing's own place
            Line::Move { x, y } | Line::Click { x, y, .. } | Line::Double { x, y } | Line::Scroll { x, y, .. } => {
                (x, y)
            }
            Line::Drag { x2, y2, .. } => (x2, y2),
            Line::NoInput { verb } if verb == "point" => {
                let mut words = c.line.split_whitespace().skip(1);
                (words.next()?.parse().ok()?, words.next()?.parse().ok()?)
            }
            _ => {
                let reference = c.element.as_ref()?;
                let (_, _, table) = self.tables.iter().find(|(id, _, _)| id == &reference.table)?;
                let e = table.iter().find(|e| e.n == Some(reference.n))?;
                (e.x + e.w / 2, e.y + e.h / 2)
            }
        };
        map.to_global(x, y).ok()
    }

    fn run(&mut self, c: &WireCommand) -> Result<Value, String> {
        if self.stopped {
            return Err("bad_command: stopped by the user".into());
        }
        let line = lines::parse(&c.line).map_err(|e| format!("bad_command: {e}"))?;
        if line == Line::Draw && self.drawer.is_some() {
            return self.draw(c);
        }
        if !line.posts_input() {
            return Ok(json!({ "via": "noop" }));
        }
        let target = self.binding();
        self.b.input.only_into(None);
        safety::check_mode(self.cfg.mode, c.mode, self.cfg.drive_consent, target.is_some())?;
        if self.cfg.mode != Mode::DryRun {
            self.check_expect(c)?;
        }
        if line.is_element() {
            return self.run_element(c, &line);
        }
        if matches!(&line, Line::Release { key } if key == "all") {
            if self.cfg.mode == Mode::DryRun {
                return Ok(json!({ "via": "dry-run", "planned": ["release all"] }));
            }
            // The brain's own `release all` ends a drag where the pointer is.
            let released = self.release(false);
            return Ok(json!({ "via": "hid-events", "released": released }));
        }
        if let Line::Open { target } = &line {
            return self.open(target);
        }
        let seq = c.frame_seq.or(c.seq);
        let named = seq.and_then(|seq| self.frames.iter().find(|(s, _)| *s == seq).map(|(_, m)| *m));
        // Keys, text, holds and waits act where the keyboard focus is: they
        // need no frame. Pointer lines need the exact frame they were planned on.
        let mapping = match (named, line.point()) {
            (Some(m), _) => m,
            (None, None) => self.frames.back().map(|(_, m)| *m).unwrap_or(Mapping {
                region: [0.0, 0.0, 1.0, 1.0],
                frame: [1, 1],
            }),
            (None, Some(_)) => return Err("no_frame_mapping".into()),
        };
        let seq = seq.unwrap_or(0);
        let events = plan::plan(&line, &mapping)?;
        if self.cfg.mode == Mode::DryRun {
            let planned: Vec<String> = events.iter().map(ToString::to_string).collect();
            return Ok(json!({ "via": "dry-run", "planned": planned }));
        }
        if let Some((x, y)) = line.point() {
            let (gx, gy) = mapping.to_global(x, y)?;
            let presses = events.iter().any(|e| matches!(e, plan::PlannedEvent::MouseDown { .. }));
            self.approach(gx, gy, target, presses)?;
        }
        if self.cfg.mode == Mode::Drive && target.is_none() {
            self.check_point(&line, &mapping, seq)?;
        }
        match self.b.input.post(&events, self.cfg.mode, target) {
            Ok(via) => {
                self.posted_input();
                Ok(json!({ "via": via }))
            }
            Err(e) => {
                // Part of the events may have gone out: let go of anything
                // the agent still holds before reporting the failure.
                let released = self.release_input();
                if !released.is_empty() {
                    self.log.push(format!("released after a failed post: {released:?}"));
                }
                Err(e)
            }
        }
    }

    /// A draw line: worked out from the frame it was planned on, kept off
    /// password fields, then shown. It posts nothing, so it runs in every
    /// mode, Guide and dry-run included.
    fn draw(&mut self, c: &WireCommand) -> Result<Value, String> {
        let seq = c.frame_seq.or(c.seq);
        let frame = self.frames.iter().rev().find(|(s, _)| seq.is_none_or(|n| *s == n));
        let (seq, map) = *frame.ok_or("no_frame_mapping")?;
        let elements = match &c.element {
            Some(r) => {
                let (_, target, table) = self
                    .tables
                    .iter()
                    .find(|(id, _, _)| *id == r.table)
                    .ok_or("stale_target")?;
                if self.binding().is_some_and(|b| b != *target) {
                    return Err("off_target_app".into());
                }
                table.clone()
            }
            None => Vec::new(),
        };
        let table = c.element.as_ref().map_or("", |r| r.table.as_str());
        let cmd = draw::parse(&c.line, map.frame, table, &elements)?;
        let now = Instant::now();
        let changes = match self.board.erase(&cmd, &map, now) {
            Some(changes) => changes,
            None => {
                let windows = self.b.capture.windows();
                let then = self.frame_windows.iter().find(|(s, _, _)| *s == seq);
                let scene = Scene {
                    map,
                    then: then.map_or(&[], |(_, _, w)| w),
                    now: &windows,
                    skip: &self.cfg.skip_pids,
                    text_scale: self.text_scale,
                };
                // An answer without a place may take any free corner.
                let corners = if draw::floats(&cmd) { 4 } else { 1 };
                let drafts: Vec<_> = (0..corners)
                    .map(|corner| self.board.draft(&cmd, &scene, corner, now))
                    .collect::<Result<_, _>>()?;
                let free = drafts
                    .into_iter()
                    .find(|d| !self.over_secure_field(d, &windows))
                    .ok_or(draw::SECURE_FIELD)?;
                self.board.add(free, now)?
            }
        };
        self.show(&changes);
        Ok(json!({ "via": "overlay" }))
    }

    fn show(&mut self, changes: &[Change]) {
        if let Some(drawer) = self.drawer.as_mut() {
            changes.iter().for_each(drawer);
        }
    }

    /// Where the password fields of an app are, from a tree just read. Only
    /// their frames are kept: no name, no value.
    fn note_secure(
        &mut self,
        target: TargetBinding,
        region: [f64; 4],
        size: [u32; 2],
        tree: &[AxNode],
        windows: Vec<[f64; 4]>,
    ) {
        if self.drawer.is_none() {
            return;
        }
        fn walk(n: &AxNode, out: &mut Vec<[i64; 4]>) {
            if n.secure {
                out.push(n.rect);
            }
            n.children.iter().for_each(|c| walk(c, out));
        }
        let mut found = Vec::new();
        tree.iter().for_each(|n| walk(n, &mut found));
        let (sx, sy) = (region[2] / size[0] as f64, region[3] / size[1] as f64);
        let fields = found
            .iter()
            .map(|r| {
                [
                    region[0] + r[0] as f64 * sx,
                    region[1] + r[1] as f64 * sy,
                    r[2] as f64 * sx,
                    r[3] as f64 * sy,
                ]
            })
            .collect();
        self.secure = Some(SecureFields {
            target,
            windows,
            at: Instant::now(),
            fields,
        });
    }

    /// Would this drawing touch a password field? The app's list from the
    /// last element read when its windows have not moved since, else a new
    /// read. A window of another app, or an app too slow to read whole, is
    /// hit-tested across the drawing instead.
    fn over_secure_field(&mut self, draft: &draw::Draft, windows: &[privacy::WindowInfo]) -> bool {
        let areas: Vec<[f64; 4]> = draft.covers().collect();
        let Some(target) = self.readable_app() else {
            return self.secure_at(&areas);
        };
        if draft.on().is_some_and(|app| app != target) && self.secure_at(&areas) {
            return true;
        }
        let rects = rects_of(windows, target);
        let fresh = |s: &SecureFields| s.target == target && s.windows == rects && s.at.elapsed() < SECURE_REFRESH;
        if !self.secure.as_ref().is_some_and(fresh) {
            let Some((_, m)) = self.frames.back().copied() else {
                return self.secure_at(&areas);
            };
            match self.b.ax.tree(target, m.region, m.frame) {
                Ok(tree) => self.note_secure(target, m.region, m.frame, &tree, rects),
                Err(e) => {
                    self.log.push(format!("password fields: {e}; checked by hit test"));
                    return self.secure_at(&areas);
                }
            }
        }
        let fields = self.secure.as_ref().map_or(&[][..], |s| &s.fields);
        let touches = |f: &[f64; 4]| areas.iter().any(|a| privacy::intersect(*f, *a).is_some());
        fields.iter().any(touches)
    }

    /// Hit tests at the middle and near the corners of each area.
    fn secure_at(&mut self, areas: &[[f64; 4]]) -> bool {
        const SPOTS: [(f64, f64); 5] = [(0.5, 0.5), (0.1, 0.1), (0.9, 0.1), (0.1, 0.9), (0.9, 0.9)];
        let spots = areas
            .iter()
            .flat_map(|[x, y, w, h]| SPOTS.map(|(fx, fy)| (x + w * fx, y + h * fy)));
        for (x, y) in spots {
            let hit = self.b.ax.hit_chain(x, y);
            if hit.is_some_and(|(_, chain)| chain.iter().any(|p| p.secure)) {
                return true;
            }
        }
        false
    }

    /// Global points per text point: the screen's scale times the user's
    /// text size for what is written on it.
    pub fn set_text_scale(&mut self, scale: f64) {
        self.text_scale = scale;
    }

    /// Drive with a pointer speed: bring the pointer there first, so that the
    /// last checks see the screen as it is when the click lands. `presses`: a
    /// button goes down there, as a click of its own (`Input::apart`).
    fn approach(&mut self, x: f64, y: f64, target: Option<TargetBinding>, presses: bool) -> Result<(), String> {
        if self.cfg.mode != Mode::Drive {
            return Ok(());
        }
        let mut there = self.b.input.approach(x, y, target);
        if presses && there.is_ok() {
            there = self.b.input.apart(x, y);
        }
        there.inspect_err(|_| {
            self.release_input();
        })
    }

    /// Drawings go with the window they sit on, and off with one that closed
    /// or changed size. The brain hears about both.
    fn follow_windows(&mut self, windows: &[privacy::WindowInfo]) -> Result<(), String> {
        if self.board.is_empty() {
            return Ok(());
        }
        let (changes, shifted, lost) = self.board.follow(windows, Instant::now());
        self.show(&changes);
        self.draw_event(DrawKind::Moved, shifted, DrawBy::Client)?;
        self.draw_event(DrawKind::Dismissed, lost, DrawBy::Client)
    }

    fn draw_event(&mut self, kind: DrawKind, what: Touched, by: DrawBy) -> Result<(), String> {
        if what.count == 0 {
            return Ok(());
        }
        let event = DrawEvent {
            kind,
            ids: (!what.ids.is_empty()).then_some(what.ids),
            by: Some(by),
        };
        self.send(ev::DRAW_EVENT, &event)
    }

    /// The user pressed Esc: every drawing goes, and the brain is told so it
    /// does not draw them again.
    fn wipe_drawings(&mut self) -> Result<(), String> {
        self.board.expire(Instant::now());
        let Some((change, what)) = self.board.clear() else {
            return Ok(());
        };
        self.show(&[change]);
        self.draw_event(DrawKind::Cleared, what, DrawBy::User)
    }

    /// How fast the pointer travels in Drive (points per second); None: at once.
    pub fn set_pointer_speed(&mut self, points_per_s: Option<f64>) {
        self.b.input.set_pointer_speed(points_per_s);
    }

    /// `client.state.front`: the window in front as an opaque token.
    fn front_token(&self) -> Option<String> {
        self.front_window().map(|(token, _)| token)
    }

    /// The token, and the window it stands for.
    fn front_window(&self) -> Option<(String, u64)> {
        let b = self.b.capture.foreground()?;
        let window = self.b.capture.foreground_window();
        Some((
            format!("{:016x}", self.salt.hash_one((b.pid, b.start_time, window))),
            window,
        ))
    }

    /// A line the user approved runs only in the context they approved it
    /// in: the same window in front and, for keys, the same focused element.
    /// Checked right before posting; nothing is posted when it fails.
    fn check_expect(&mut self, c: &WireCommand) -> Result<(), String> {
        let Some(expect) = &c.expect else {
            return Ok(());
        };
        if expect.text == Some(true) {
            self.focus_takes_text()?;
        }
        let focus = expect.focus.as_ref().map(|want| match self.read_focus() {
            Some((role, title, _)) if role == want.role && title == want.title => Ok(()),
            _ => Err(format!("{CONTEXT_CHANGED}: the focused element changed")),
        });
        // Last, with nothing slow between it and the post. The focus is read
        // from the app, which takes milliseconds: measured in benchmarks/eval,
        // the user switched to another note in that time, whose text field has
        // the same name, and the approved Return went into it.
        if let Some(front) = &expect.front {
            match self.front_window() {
                // Typing goes on for longer than this look: it is held to the
                // window from here on (`Input::only_into`).
                Some((token, window)) if token == *front => self.b.input.only_into(Some(window)),
                _ => return Err(format!("{CONTEXT_CHANGED}: another window is in front")),
            }
        }
        focus.unwrap_or(Ok(()))
    }

    /// The field pressed just before (or the name box F2 opens) may take a
    /// moment to get the focus. Measured in benchmarks/eval on Windows: the
    /// name box of a file had gone, Ctrl+A marked every file in the folder
    /// instead of its text, and Rename then renamed them all.
    fn focus_takes_text(&mut self) -> Result<(), String> {
        let end = Instant::now() + TEXT_FOCUS_WAIT;
        loop {
            match self.read_focus() {
                Some((role, ..)) if NO_TEXT_ROLES.contains(&role.as_str()) => {}
                _ => return Ok(()), // a field, or not known: as before
            }
            if Instant::now() >= end || self.halted() {
                return Err(format!("{CONTEXT_CHANGED}: the focused element changed"));
            }
            std::thread::sleep(Duration::from_millis(15));
        }
    }

    /// Drive on the whole screen: a click, drag or scroll lands only on the
    /// app whose window was on top there in the frame the planner saw. A
    /// window that appeared over the point since then (a popup, another app)
    /// makes it refuse instead of clicking it.
    fn check_point(&self, line: &Line, mapping: &Mapping, seq: u32) -> Result<(), String> {
        if !self.b.capture.hit_tests() || matches!(line, Line::Move { .. }) {
            return Ok(());
        }
        let Some((x, y)) = line.point() else { return Ok(()) };
        let (gx, gy) = mapping.to_global(x, y)?;
        let seen = self
            .frame_windows
            .iter()
            .find(|(s, _, _)| *s == seq)
            .and_then(|(_, _, w)| privacy::owner_at(w, gx, gy, &self.cfg.skip_pids));
        let Some(seen) = seen else {
            return Ok(()); // the desktop itself was there: nothing to compare with
        };
        match self.b.capture.window_at(gx, gy) {
            Some(now) if now == seen => Ok(()),
            Some(_) => Err(COVERED.into()),
            None => Err(UNKNOWN_AT_POINT.into()),
        }
    }

    /// Let go of every key and button the agent holds (drive mode), as a stop
    /// does: a held mouse button goes back to where it went down first.
    /// Returns the names released; a failure is logged, never fatal.
    pub fn release_input(&mut self) -> Vec<String> {
        self.release(true)
    }

    fn release(&mut self, back: bool) -> Vec<String> {
        if self.cfg.mode.posts_nothing() {
            return Vec::new();
        }
        let res = if back {
            self.b.input.let_go()
        } else {
            self.b.input.release_all()
        };
        match res {
            Ok(names) => names,
            Err(e) => {
                self.log.push(format!("release failed: {e}"));
                Vec::new()
            }
        }
    }

    /// The OS user-input monitor, polled between brain messages and before
    /// every command.
    pub fn set_user_monitor(&mut self, monitor: UserMonitor) {
        self.monitor = Some(monitor);
    }

    /// The OS focus-event count, so settling focus after commands reads it
    /// only when something may have changed.
    pub fn set_focus_events(&mut self, events: FocusEvents) {
        self.focus_events = Some(events);
    }

    /// The OS window-event count, so a window that appears, closes or moves
    /// makes a frame due at once instead of at the host's next frame.
    pub fn set_window_events(&mut self, events: WindowEvents) {
        self.window_events = Some(events);
    }

    /// Feed everything the user did since the last poll to the session.
    /// Returns the strongest decision (KillAll over Interrupt over Ignore).
    pub fn poll_user(&mut self) -> Result<Decision, String> {
        let events = match self.monitor.as_mut() {
            Some(m) => m(),
            None => return Ok(Decision::Ignore),
        };
        let mut strongest = Decision::Ignore;
        for e in events {
            match self.on_user_event(e)? {
                Decision::KillAll => strongest = Decision::KillAll,
                Decision::Interrupt if strongest == Decision::Ignore => strongest = Decision::Interrupt,
                _ => {}
            }
        }
        Ok(strongest)
    }

    /// `open "name"`: no input events. A session with a target app opens only
    /// that app (`Notepad` is `notepad.exe`). Dry-run plans it; otherwise the
    /// input backend starts it (or says it has no launcher).
    fn open(&mut self, name: &str) -> Result<Value, String> {
        let app = |s: &str| s.trim().to_lowercase().trim_end_matches(".exe").to_string();
        if let CaptureScope::Private { name: target, .. } = &self.cfg.scope
            && app(name) != app(target)
        {
            return Err("off_target_app".into());
        }
        if self.cfg.mode == Mode::DryRun {
            return Ok(json!({ "via": "dry-run", "planned": ["open"] }));
        }
        let started = Instant::now();
        let opened = self.b.input.open(name)?;
        self.posted_input();
        // How long until the app's window was in front and answering: the
        // planner needs no fixed wait after an open.
        Ok(json!({
            "via": opened.via,
            "opened_app": opened.app,
            "ready": opened.ready,
            // The window it brought up: how the brain knows that it has lost the front since.
            "front": self.front_token(),
            "ms": started.elapsed().as_millis() as u64,
        }))
    }

    /// `press #N` in Drive when the app did not answer the whole-tree re-read
    /// in time: click the element's centre only if a hit test there finds
    /// this very control (same app, role and name, its rect within 2 px of
    /// where the table put it) at the point, or as an ancestor of what is
    /// there. Anything else fails as the read did; a window on top fails as
    /// covered. Nothing is clicked unchecked.
    fn press_by_hit(
        &mut self,
        target: TargetBinding,
        el: &AxElement,
        m: plan::Mapping,
        slow: String,
    ) -> Result<Value, String> {
        let Some(name) = el.title.as_deref().filter(|t| !t.is_empty()) else {
            return Err(slow); // nothing to recognize it by
        };
        if el.enabled == Some(false) {
            return Err("element_disabled".into());
        }
        let (cx, cy) = (el.x + el.w / 2, el.y + el.h / 2);
        let (gx, gy) = m.to_global(cx, cy)?;
        let (left, top) = m.to_global(el.x, el.y)?;
        let sx = m.region[2] / m.frame[0] as f64;
        let sy = m.region[3] / m.frame[1] as f64;
        let want = [left, top, el.w as f64 * sx, el.h as f64 * sy];
        let slack = 2.0f64.max(2.0 * sx.max(sy));
        let same_place = |r: [f64; 4]| (0..4).all(|i| (r[i] - want[i]).abs() <= slack);
        self.approach(gx, gy, None, true)?;
        match self.b.ax.hit_chain(gx, gy) {
            Some((pid, chain)) if pid == target.pid => {
                if !chain
                    .iter()
                    .any(|p| p.role == el.role && p.name == name && same_place(p.rect))
                {
                    return Err("stale_target".into());
                }
            }
            Some(_) => return Err(COVERED.into()),
            None => return Err(slow),
        }
        let click = Line::Click {
            x: cx,
            y: cy,
            button: lines::Button::Left,
            count: 1,
        };
        let events = plan::plan(&click, &m)?;
        let read_back = json!({ "role": el.role, "title": el.title, "label": el.label });
        match self.b.input.post(&events, self.cfg.mode, None) {
            Ok(via) => {
                self.posted_input();
                Ok(json!({ "via": via, "element": read_back, "fallback": "click", "checked": "hit_test" }))
            }
            Err(e) => {
                self.release_input();
                Err(e)
            }
        }
    }

    fn run_element(&mut self, c: &WireCommand, line: &Line) -> Result<Value, String> {
        if self.binding().is_none() && !self.cfg.screen_elements {
            return Err("no_target_app".into()); // this session sends no tables
        }
        let r = c.element.as_ref().ok_or("bad_command: element line without a table")?;
        let n = match line {
            Line::PressElement { n } | Line::TypeElement { n, .. } | Line::FocusElement { n } => *n,
            _ => unreachable!(),
        };
        if n != r.n {
            return Err("bad_command: element id differs from the table reference".into());
        }
        // The app the table was read from: the bound app, or on the whole
        // screen the app that was frontmost for that frame.
        let (_, target, table) = self
            .tables
            .iter()
            .find(|(t, _, _)| *t == r.table)
            .ok_or("stale_target")?;
        let target = *target;
        if self.binding().is_some_and(|b| b != target) {
            return Err("off_target_app".into());
        }
        let el = table.iter().find(|e| e.n == Some(n)).cloned().ok_or("stale_target")?;
        // Re-read: the element must still be there with the same role, name and frame.
        let m = self.frames.back().map(|(_, m)| *m).ok_or("no_frame_mapping")?;
        let same = |e: &AxElement| {
            e.role == el.role
                && (
                    e.title.as_ref(),
                    e.label.as_ref(),
                    e.placeholder.as_ref(),
                    e.id.as_ref(),
                ) == (
                    el.title.as_ref(),
                    el.label.as_ref(),
                    el.placeholder.as_ref(),
                    el.id.as_ref(),
                )
                && (e.x - el.x).abs() <= 1
                && (e.y - el.y).abs() <= 1
                && (e.w - el.w).abs() <= 1
                && (e.h - el.h).abs() <= 1
        };
        // By itself where that proves as much, else with the whole app.
        let alone = self.b.ax.reread(target, &el, m.region, m.frame);
        let find = |nodes: &[privacy::AxNode]| {
            let (now, _) = privacy::element_table(nodes, target, m.frame);
            now.into_iter().find(same)
        };
        let current = match alone.and_then(|node| find(&[node])) {
            Some(e) => e,
            None => match self.b.ax.tree(target, m.region, m.frame) {
                Ok(tree) => find(&tree).ok_or("stale_target")?,
                // A big web page can take longer to read whole than the limit.
                Err(slow)
                    if slow.starts_with("uia_timeout")
                        && self.cfg.mode == Mode::Drive
                        && matches!(line, Line::PressElement { .. }) =>
                {
                    return self.press_by_hit(target, &el, m, slow);
                }
                Err(e) => return Err(e),
            },
        };
        let action = match line {
            Line::PressElement { .. } => AxAction::Press,
            Line::FocusElement { .. } => AxAction::Focus,
            Line::TypeElement { text, .. } => AxAction::Insert(text.clone()),
            _ => unreachable!(),
        };
        if current.enabled == Some(false) && action != AxAction::Focus {
            return Err("element_disabled".into());
        }
        // Background mode must not steal foreground focus (#747): a Focus
        // action (or Press on a text field, which focuses) is refused
        // recoverably so the planner can use coordinates or ask for Drive.
        // Dry-run above already planned it without posting anything.
        if self.cfg.mode == Mode::Background
            && (matches!(action, AxAction::Focus)
                || (matches!(action, AxAction::Press)
                    && matches!(current.role.as_str(), "field" | "combobox" | "document")))
        {
            return Err(
                "background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode"
                    .into(),
            );
        }
        let read_back = json!({ "role": current.role, "title": current.title, "label": current.label });
        if self.cfg.mode == Mode::DryRun {
            let verb = match action {
                AxAction::Press => "press",
                AxAction::Focus => "focus",
                AxAction::Insert(_) => "insert",
            };
            return Ok(json!({ "via": "dry-run", "planned": [format!("ax {verb} #{n}")], "element": read_back }));
        }
        match self.b.ax.act(target, &current, &action) {
            Ok(via) => {
                self.posted_input();
                Ok(json!({ "via": via, "element": read_back }))
            }
            // At the end of what is there, as a field's text is added to.
            Err(e) if self.cfg.mode == Mode::Drive && e == TYPED_INTO => {
                let AxAction::Insert(text) = action else {
                    return Err(e);
                };
                self.b.ax.act(target, &current, &AxAction::Press)?;
                match self.b.ax.focused() {
                    Some(f) if f.pid == target.pid && matches!(f.role.as_str(), "field" | "document") => {}
                    _ => return Err(format!("{CONTEXT_CHANGED}: the focused element changed")),
                }
                let mut events = plan::plan(&lines::parse("press ctrl+end")?, &m)?;
                events.extend(plan::plan(&Line::Type { text }, &m)?);
                match self.b.input.post(&events, self.cfg.mode, None) {
                    Ok(via) => {
                        self.posted_input();
                        Ok(json!({ "via": via, "element": read_back, "fallback": "typed" }))
                    }
                    Err(e) => {
                        self.release_input();
                        Err(e)
                    }
                }
            }
            // A control with no accessible press action (custom-drawn
            // buttons): in Drive, click its centre, re-read a moment ago.
            Err(e) if self.cfg.mode == Mode::Drive && e == NO_PRESS => {
                let (cx, cy) = (current.x + current.w / 2, current.y + current.h / 2);
                // Only if this very control (or one of its parts) is what a
                // click there hits now: never a window that covers it.
                let (gx, gy) = m.to_global(cx, cy)?;
                let (left, top) = m.to_global(current.x.max(0), current.y.max(0))?;
                let sx = m.region[2] / m.frame[0] as f64;
                let sy = m.region[3] / m.frame[1] as f64;
                let rect = [
                    left - 2.0,
                    top - 2.0,
                    current.w as f64 * sx + 4.0,
                    current.h as f64 * sy + 4.0,
                ];
                let inside = |r: [f64; 4]| {
                    r[0] >= rect[0]
                        && r[1] >= rect[1]
                        && r[0] + r[2] <= rect[0] + rect[2]
                        && r[1] + r[3] <= rect[1] + rect[3]
                };
                self.b.input.apart(gx, gy).inspect_err(|_| {
                    self.release_input();
                })?;
                match self.b.ax.element_at(gx, gy) {
                    Some((pid, hit)) if pid == target.pid && inside(hit) => {}
                    Some(_) => return Err(COVERED.into()),
                    None => return Err(UNKNOWN_AT_POINT.into()),
                }
                let click = Line::Click {
                    x: cx,
                    y: cy,
                    button: lines::Button::Left,
                    count: 1,
                };
                let events = plan::plan(&click, &m)?;
                match self.b.input.post(&events, self.cfg.mode, None) {
                    Ok(via) => {
                        self.posted_input();
                        Ok(json!({ "via": via, "element": read_back, "fallback": "click" }))
                    }
                    Err(e) => {
                        self.release_input();
                        Err(e)
                    }
                }
            }
            Err(e) => Err(e),
        }
    }

    /// Feed one user input event from the OS monitor. Esc twice stops the
    /// session for good; other user input NACKs what is in flight.
    ///
    /// Takeover applies while commands are in flight or the agent holds a key
    /// or button, and a key, click or scroll also counts for [`HANDS_OFF`]
    /// after its last action. It does not apply in background or guide mode
    /// (the user keeps working elsewhere there). Esc twice applies in every
    /// mode. Both let go of whatever the agent holds.
    pub fn on_user_event(&mut self, e: UserEvent) -> Result<Decision, String> {
        if e.tag != safety::EVENT_TAG && e.kind == (safety::UserEventKind::KeyDown { escape: true }) {
            self.wipe_drawings()?;
        }
        let interrupts = !matches!(self.cfg.mode, Mode::Background | Mode::Guide);
        // A nudge of the mouse between two steps is no takeover.
        let meant = e.kind != safety::UserEventKind::MouseMove;
        let acting = meant && self.acted.is_some_and(|t| t.elapsed() < HANDS_OFF);
        let busy = interrupts && (!self.queue.is_empty() || !self.b.input.held().is_empty() || acting);
        let d = self.arbiter.observe(e, busy);
        let scope = match d {
            Decision::Ignore => return Ok(d),
            Decision::Interrupt => NackScope::UserInput,
            Decision::KillAll => {
                self.stopped = true;
                NackScope::Escape
            }
        };
        if d == Decision::Interrupt {
            self.took_over = true;
            self.took_over_by = match e.kind {
                safety::UserEventKind::KeyDown { .. } | safety::UserEventKind::KeyUp => "key",
                safety::UserEventKind::MouseDown | safety::UserEventKind::MouseUp => "click",
                safety::UserEventKind::MouseMove => "move",
                safety::UserEventKind::Scroll => "scroll",
            };
        }
        let released = self.release_input();
        self.acted = None;
        self.wake = None;
        let cmd_ids: Vec<String> = self.queue.drain(..).map(|c| c.cmd_id).collect();
        let at = self.now();
        self.finished.extend(cmd_ids.iter().map(|id| CommandResult {
            cmd_id: id.clone(),
            ok: false,
            at,
            error: Some("bad_command: interrupted by the user".into()),
            observed: None,
        }));
        let nack = InputNack {
            scope,
            cmd_ids,
            released,
        };
        self.send(ev::INPUT_NACK, &nack)?;
        self.send_results()?;
        Ok(d)
    }

    /// The app whose elements and focus may be read: the bound target, or on
    /// the whole screen with screen_elements the frontmost app (never this
    /// client's own windows). None otherwise: no other app is read.
    fn readable_app(&self) -> Option<TargetBinding> {
        self.binding().or_else(|| {
            let (_, m) = self.frames.back()?;
            self.cfg.screen_elements.then(|| {
                privacy::frontmost(
                    &self.b.capture.windows(),
                    m.region,
                    &self.cfg.skip_pids,
                    self.b.capture.foreground(),
                )
            })?
        })
    }

    /// `client.state.frontmost_app`: the target's name while it is in front;
    /// on the whole screen the image name of the frontmost app on the
    /// captured display (never this client's own windows).
    fn frontmost_app(&mut self) -> Option<String> {
        let front = match self.binding() {
            Some(_) => self.b.capture.foreground(),
            None => {
                let (_, m) = self.frames.back()?;
                privacy::frontmost(
                    &self.b.capture.windows(),
                    m.region,
                    &self.cfg.skip_pids,
                    self.b.capture.foreground(),
                )
            }
        };
        let capture = &self.b.capture;
        let named = &mut self.front_name;
        privacy::frontmost_for_wire(front, &self.cfg.scope, |pid| {
            let app = front?;
            if let Some((_, name)) = named.as_ref().filter(|(seen, _)| *seen == app) {
                return name.clone();
            }
            let name = capture.app_name(pid);
            *named = Some((app, name.clone()));
            name
        })
    }

    /// The focused element (role, name) when it belongs to the app that may
    /// be read; None otherwise.
    fn read_focus(&mut self) -> Option<(String, String, Option<bool>)> {
        let app = self.readable_app()?;
        let f = self.b.ax.focused().filter(|f| f.pid == app.pid)?;
        Some((f.role, f.title, f.editable))
    }

    /// `client.state`: held keys, the pointer and keyboard focus. Sent once
    /// the first frame is out, then after commands run: when the focus has
    /// settled (or FOCUS_SETTLE_LIMIT passed), and if it had not, again
    /// STATE_AGAIN after the commands.
    fn report_state(&mut self) -> Result<(), String> {
        let Some((at, sent)) = self.state_due else {
            return Ok(());
        };
        if self.frames.is_empty() {
            return Ok(()); // nothing shown yet: no app to read focus in
        }
        let settled = if self.last_cmd.is_none() {
            // The first report, before any command: nothing moved the focus,
            // so there is nothing to settle. It goes out with the first frame,
            // so the brain knows this client reports focus before it acts.
            self.state_due = None;
            self.focus_seen = Some((self.read_focus(), Instant::now(), Instant::now()));
            None
        } else if sent == 0 {
            if self
                .focus_seen
                .as_ref()
                .is_some_and(|(_, _, read)| read.elapsed() < FOCUS_POLL)
            {
                return Ok(());
            }
            let now = Instant::now();
            // Taken before the read, so an event during it counts as a change.
            let count = self.focus_events.as_mut().and_then(|f| f());
            if count.is_some()
                && count == self.focus_mark
                && at.elapsed() < FOCUS_SETTLE_LIMIT
                && self
                    .focus_seen
                    .as_ref()
                    .is_some_and(|(_, since, _)| now - *since < FOCUS_SETTLED)
            {
                // No OS event since the last read: the focus is as it was.
                // The read that concludes it settled is still a real one.
                return Ok(());
            }
            self.focus_mark = count;
            let focus = self.read_focus();
            let since = match &self.focus_seen {
                Some((seen, since, _)) if *seen == focus => *since,
                _ => now,
            };
            self.focus_seen = Some((focus, since, now));
            let steady = now - since;
            if steady < FOCUS_SETTLED && at.elapsed() < FOCUS_SETTLE_LIMIT {
                return Ok(());
            }
            self.state_due = (steady < FOCUS_SETTLED).then_some((at, 1));
            Some(steady)
        } else if at.elapsed() >= STATE_AGAIN {
            self.state_due = None;
            self.focus_seen = Some((self.read_focus(), Instant::now(), Instant::now()));
            None
        } else {
            return Ok(());
        };
        let after_cmd = self.last_cmd.clone();
        let ax_focus = self
            .focus_seen
            .take()
            .and_then(|(f, _, _)| f)
            .map(|(role, title, editable)| AxFocus {
                role,
                title,
                editable,
                context: None,
                after_cmd,
                settled_ms: settled.map(|d| d.as_millis() as u64),
            });
        let pointer = match (self.b.capture.pointer(), self.frames.back()) {
            (Some((x, y)), Some((_, m))) => m.to_frame(x, y),
            _ => Point { x: 0.0, y: 0.0 },
        };
        let front = self.front_token();
        self.front_told.clone_from(&front);
        let state = ClientState {
            held: self.b.input.held(),
            frontmost_app: self.frontmost_app(),
            pointer,
            drive_consent: (self.cfg.mode == Mode::Drive).then_some(self.cfg.drive_consent),
            front,
            ax_focus,
        };
        self.send(ev::CLIENT_STATE, &state)
    }
}

/// Exit, an error or a panic: never leave a key or button down.
impl<T: Transport> Drop for Client<T> {
    fn drop(&mut self) {
        let _ = self.release_input();
    }
}
