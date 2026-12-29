//! UI Automation on the bound target only: ElementFromHandleBuildCache on each
//! of the target's top-level windows with one cache request (control view,
//! subtree), then `uia::to_ax`. Field values are read afterwards for plain
//! text fields only; a password field, and anything under one, is never read.
//!
//! A Store app is read from its CoreWindow (winlist::owner), never from the
//! frame host that draws every Store app.
//!
//! Acting never touches the pointer: InvokePattern, TogglePattern,
//! SelectionItemPattern, ExpandCollapsePattern, ValuePattern.SetValue and
//! SetFocus on the element the session picked from the table, and as the last
//! press choice LegacyIAccessible DoDefaultAction (classic Win32 controls with
//! none of those patterns). One action is chosen in `uia::plan_act`; never a
//! password field.

use glidepath_client_core::backend::{Accessibility, AxAction, Focused, HitPart, Shown};
use glidepath_client_core::privacy::{AxNode, TargetBinding};
use glidepath_client_core::protocol::AxElement;
use windows::Win32::Foundation::POINT;
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationCacheRequest, IUIAutomationElement, IUIAutomationExpandCollapsePattern,
    IUIAutomationInvokePattern, IUIAutomationLegacyIAccessiblePattern, IUIAutomationSelectionItemPattern,
    IUIAutomationTextPattern, IUIAutomationTogglePattern, IUIAutomationValuePattern, TreeScope_Subtree,
    UIA_AutomationIdPropertyId, UIA_BoundingRectanglePropertyId, UIA_ControlTypePropertyId,
    UIA_ExpandCollapsePatternId, UIA_HelpTextPropertyId, UIA_InvokePatternId, UIA_IsDialogPropertyId,
    UIA_IsEnabledPropertyId, UIA_IsPasswordPropertyId, UIA_IsReadOnlyAttributeId, UIA_LegacyIAccessiblePatternId,
    UIA_NamePropertyId, UIA_PROPERTY_ID, UIA_ProcessIdPropertyId, UIA_SelectionItemPatternId, UIA_TextPatternId,
    UIA_TogglePatternId, UIA_ValuePatternId, UIA_WindowIsModalPropertyId,
};
use windows::core::BSTR;

use std::collections::VecDeque;
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

use super::probe;
use crate::uia::{self, Patterns, UiaAct, UiaElement, property};
use crate::winlist;

// The pure module's ids are the SDK's: checked when this compiles for Windows.
const _: () = {
    assert!(UIA_BoundingRectanglePropertyId.0 == property::BOUNDING_RECTANGLE);
    assert!(UIA_ProcessIdPropertyId.0 == property::PROCESS_ID);
    assert!(UIA_ControlTypePropertyId.0 == property::CONTROL_TYPE);
    assert!(UIA_NamePropertyId.0 == property::NAME);
    assert!(UIA_IsEnabledPropertyId.0 == property::IS_ENABLED);
    assert!(UIA_AutomationIdPropertyId.0 == property::AUTOMATION_ID);
    assert!(UIA_HelpTextPropertyId.0 == property::HELP_TEXT);
    assert!(UIA_IsPasswordPropertyId.0 == property::IS_PASSWORD);
};

/// Bounds of one read, so a huge app cannot stall the session.
const MAX_NODES: usize = 3000;
const MAX_DEPTH: usize = 40;
/// A tree read stops adding nodes after this long (what it has is used).
const READ_BUDGET: Duration = Duration::from_millis(1200);
/// How long the session waits for the worker before giving up on a call.
const TREE_WAIT: Duration = Duration::from_millis(1500);
const ACT_WAIT: Duration = Duration::from_millis(2000);
const HIT_WAIT: Duration = Duration::from_millis(500);
/// Ancestors a hit chain climbs from the element under the point.
const HIT_CHAIN: usize = 8;
/// How far up a focused element without a name looks for one.
const FOCUS_ANCESTORS: usize = 4;
const FOCUS_TITLE_CHARS: usize = 120;

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("uia: {what}: {e}")
}

fn point(x: f64, y: f64) -> POINT {
    POINT {
        x: x.floor() as i32,
        y: y.floor() as i32,
    }
}

/// The UI Automation client itself. It lives on the worker thread only.
struct Uia {
    /// Background mode (#747): focus-stealing UIA actions are refused.
    background: bool,
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    /// The same properties of one element, without what is under it.
    one: IUIAutomationCacheRequest,
    /// Live elements of the last read, indexed by `UiaElement::handle`.
    store: Vec<IUIAutomationElement>,
    last: Vec<UiaElement>,
    /// The current read stops descending after this instant.
    deadline: Option<Instant>,
}

impl Uia {
    fn new(background: bool) -> Result<Uia, String> {
        // SAFETY: COM is initialized (MTA) by win::init.
        unsafe {
            let uia: IUIAutomation =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER).map_err(err("CUIAutomation"))?;
            let request = || {
                let cache = uia.CreateCacheRequest().map_err(err("cache request"))?;
                for id in property::CACHED {
                    cache.AddProperty(UIA_PROPERTY_ID(id)).map_err(err("cache property"))?;
                }
                Ok::<_, String>(cache)
            };
            let (cache, one) = (request()?, request()?);
            cache.SetTreeScope(TreeScope_Subtree).map_err(err("tree scope"))?;
            cache
                .SetTreeFilter(&uia.ControlViewCondition().map_err(err("control view"))?)
                .map_err(err("tree filter"))?;
            Ok(Uia {
                background,
                uia,
                cache,
                one,
                store: Vec::new(),
                last: Vec::new(),
                deadline: None,
            })
        }
    }

    /// The cached properties of one element: no value, nothing under it.
    fn own(e: &IUIAutomationElement) -> UiaElement {
        // SAFETY: cached reads on an element from this thread's UIA client.
        unsafe {
            let r = e.CachedBoundingRectangle().unwrap_or_default();
            let control_type = e.CachedControlType().map(|c| c.0).unwrap_or(0); // unknown: "group", never listed as a control
            let is_password = e.CachedIsPassword().map(|b| b.as_bool()).unwrap_or(true); // unknown: treat as secret
            let cached = |id| e.GetCachedPropertyValue(UIA_PROPERTY_ID(id)).ok();
            // Without its pattern a property answers a default, not "none".
            let has = |id| cached(id).is_some_and(|v| bool::try_from(&v).unwrap_or(false));
            let toggle = has(property::HAS_TOGGLE)
                .then(|| cached(property::TOGGLE_STATE).and_then(|v| i32::try_from(&v).ok()))
                .flatten();
            let selected = has(property::HAS_SELECTED).then(|| has(property::IS_SELECTED));
            let expand = has(property::HAS_EXPAND)
                .then(|| cached(property::EXPAND_STATE).and_then(|v| i32::try_from(&v).ok()))
                .flatten();
            UiaElement {
                control_type,
                name: e.CachedName().map(|s| s.to_string()).unwrap_or_default(),
                automation_id: e.CachedAutomationId().map(|s| s.to_string()).unwrap_or_default(),
                help_text: e.CachedHelpText().map(|s| s.to_string()).unwrap_or_default(),
                is_enabled: e.CachedIsEnabled().map(|b| b.as_bool()).unwrap_or(false),
                is_password,
                value: if is_password {
                    None
                } else {
                    uia::state_value(control_type, toggle, selected)
                },
                expand,
                process_id: e.CachedProcessId().unwrap_or(0) as u32,
                // Screen rect for now; mapped to frame pixels by `tree`.
                rect: [
                    r.left as i64,
                    r.top as i64,
                    (r.right - r.left) as i64,
                    (r.bottom - r.top) as i64,
                ],
                ..Default::default()
            }
        }
    }

    /// One cached element to the pure struct; its value read only when allowed.
    fn read(
        &mut self,
        e: &IUIAutomationElement,
        under_password: bool,
        in_page: bool,
        depth: usize,
    ) -> Result<UiaElement, String> {
        let mut out = Self::own(e);
        out.handle = self.store.len();
        let (control_type, is_password) = (out.control_type, out.is_password);
        if !is_password && !under_password && out.value.is_none() {
            out.value = uia::menu_value(control_type, out.expand, in_page);
        }
        let page = in_page || (control_type == uia::control::DOCUMENT && is_browser_of(e));
        let in_page = in_page || control_type == uia::control::DOCUMENT;
        // SAFETY: reads on an element from this thread's UIA client.
        unsafe {
            self.store.push(e.clone());
            if control_type == uia::control::DOCUMENT
                && !is_password
                && !under_password
                && !page
                && let Some(text) = editor_text(e)
            {
                out.editor = true;
                out.value = Some(uia::clip_value(&text)).filter(|t| !t.is_empty());
            }
            if uia::reads_value(control_type, is_password, under_password)
                && let Ok(p) = e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                && let Ok(v) = p.CurrentValue()
            {
                out.value = Some(uia::clip_value(&v.to_string()));
            }
            if depth < MAX_DEPTH
                && self.store.len() < MAX_NODES
                && self.deadline.is_none_or(|d| Instant::now() < d)
                && let Ok(children) = e.GetCachedChildren()
            {
                let n = children.Length().unwrap_or(0);
                for i in 0..n {
                    if self.store.len() >= MAX_NODES {
                        break;
                    }
                    if let Ok(c) = children.GetElement(i) {
                        let child = self.read(&c, under_password || is_password, in_page, depth + 1)?;
                        out.children.push(child);
                    }
                }
            }
            Ok(out)
        }
    }

    fn patterns(e: &IUIAutomationElement) -> Patterns {
        // SAFETY: pattern queries on a live element; failures mean "not supported".
        unsafe {
            Patterns {
                invoke: e
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .is_ok(),
                toggle: e
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .is_ok(),
                selection_item: e
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .is_ok(),
                expand_collapse: e
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .is_ok(),
                value: e
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .is_ok(),
                default_action: e
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.CurrentDefaultAction())
                    .is_ok_and(|a| !a.is_empty()),
            }
        }
    }
}

fn map_rects(e: &mut UiaElement, region: [f64; 4], frame: [u32; 2]) {
    let r = e.rect;
    e.rect = uia::frame_rect([r[0] as f64, r[1] as f64, r[2] as f64, r[3] as f64], region, frame);
    for c in &mut e.children {
        map_rects(c, region, frame);
    }
}

impl Uia {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        self.store.clear();
        self.last.clear();
        self.deadline = Some(Instant::now() + READ_BUDGET);
        if probe::start_time(target.pid) != Some(target.start_time) {
            return Err("uia: the target app exited".into());
        }
        // Only the target's own top-level windows: no other process is read.
        let windows = probe::windows();
        for (hwnd, _) in winlist::paint_order(&windows, target).into_iter().rev() {
            // A Store app is read from its CoreWindow: the frame around it
            // belongs to the frame host, and to_ax drops other processes' nodes.
            let (pid, root) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid {
                continue; // changed owner between the list and the read
            }
            // SAFETY: a window of the target, checked just above.
            let root = match unsafe { self.uia.ElementFromHandleBuildCache(probe::hwnd(root), &self.cache) } {
                Ok(r) => r,
                Err(_) => continue, // closed between the list and the read
            };
            let mut e = self.read(&root, false, false, 0)?;
            map_rects(&mut e, region, frame);
            self.last.push(e);
        }
        let start = probe::memo_start_time();
        Ok(self.last.iter().map(|e| uia::to_ax(e, &start)).collect())
    }

    /// One control of the last read, read again by itself: a few calls to the
    /// app where its whole tree takes hundreds. It counts only while it is
    /// what a click on its middle would hit: a control that was taken out of
    /// the window, or is covered, is left to the whole read.
    fn reread(
        &mut self,
        target: TargetBinding,
        element: &AxElement,
        region: [f64; 4],
        frame: [u32; 2],
    ) -> Option<AxNode> {
        if probe::start_time(target.pid) != Some(target.start_time) {
            return None;
        }
        let start = probe::memo_start_time();
        let known = uia::locate(&self.last, element, &start, target)?;
        let live = self.store.get(known.handle)?;
        // SAFETY: calls on a live element from this thread's client; one that is gone fails.
        let mut e = Self::own(&unsafe { live.BuildUpdatedCache(&self.one) }.ok()?);
        e.editor = known.editor;
        let [x, y, w, h] = e.rect;
        if !self.shows(live, point((x + w / 2) as f64, (y + h / 2) as f64)) {
            return None;
        }
        map_rects(&mut e, region, frame);
        Some(uia::to_ax(&e, &start))
    }

    /// The element, or a part of it, is what is at the point.
    fn shows(&self, live: &IUIAutomationElement, at: POINT) -> bool {
        // SAFETY: a UIA hit test and parent walk; elements are only compared.
        unsafe {
            let (Ok(mut hit), Ok(walker)) = (self.uia.ElementFromPoint(at), self.uia.ControlViewWalker()) else {
                return false;
            };
            for _ in 0..HIT_CHAIN {
                if self.uia.CompareElements(&hit, live).is_ok_and(|same| same.as_bool()) {
                    return true;
                }
                match walker.GetParentElement(&hit) {
                    Ok(p) => hit = p,
                    Err(_) => return false,
                }
            }
            false
        }
    }

    /// The focused element: role and name only (never its value). An
    /// unnamed one (a bare text area) takes its nearest named ancestor's.
    fn focused(&mut self) -> Option<Focused> {
        // SAFETY: current-property reads on elements from this thread's client.
        unsafe {
            let e = self.uia.GetFocusedElement().ok()?;
            let pid = e.CurrentProcessId().ok()? as u32;
            let role = uia::role(e.CurrentControlType().map(|c| c.0).unwrap_or(0));
            let named = |e: &IUIAutomationElement| {
                [e.CurrentName(), e.CurrentHelpText()]
                    .into_iter()
                    .flatten()
                    .map(|s| s.to_string().trim().to_string())
                    .find(|s| !s.is_empty())
            };
            let mut title = named(&e);
            if title.is_none() {
                let walker = self.uia.ControlViewWalker().ok()?;
                let mut up = e.clone();
                for _ in 0..FOCUS_ANCESTORS {
                    let Ok(parent) = walker.GetParentElement(&up) else {
                        break;
                    };
                    if parent.CurrentProcessId().ok() != Some(pid as i32) {
                        break; // the desktop or another app: not this element's name
                    }
                    title = named(&parent);
                    if title.is_some() {
                        break;
                    }
                    up = parent;
                }
            }
            let editable = (role == "document").then(|| document_editable(&e, pid)).flatten();
            Some(Focused {
                pid,
                role: role.to_string(),
                title: title
                    .map(|t| t.chars().take(FOCUS_TITLE_CHARS).collect())
                    .unwrap_or_default(),
                editable,
            })
        }
    }

    fn element_at(&mut self, x: f64, y: f64) -> Option<(u32, [f64; 4])> {
        // SAFETY: a UIA hit test; the element is only read.
        unsafe {
            let e = self.uia.ElementFromPoint(point(x, y)).ok()?;
            let pid = e.CurrentProcessId().ok()? as u32;
            let r = e.CurrentBoundingRectangle().ok()?;
            Some((
                pid,
                [
                    r.left as f64,
                    r.top as f64,
                    (r.right - r.left) as f64,
                    (r.bottom - r.top) as f64,
                ],
            ))
        }
    }

    fn hit_chain(&mut self, x: f64, y: f64) -> Option<(u32, Vec<HitPart>)> {
        // SAFETY: a UIA hit test and parent walk; elements are only read.
        unsafe {
            let mut e = self.uia.ElementFromPoint(point(x, y)).ok()?;
            let pid = e.CurrentProcessId().ok()? as u32;
            let walker = self.uia.ControlViewWalker().ok()?;
            let mut chain = Vec::new();
            for _ in 0..HIT_CHAIN {
                let r = e.CurrentBoundingRectangle().ok()?;
                chain.push(HitPart {
                    role: uia::role(e.CurrentControlType().map(|c| c.0).unwrap_or(0)).to_string(),
                    name: e.CurrentName().map(|s| s.to_string()).unwrap_or_default(),
                    rect: [
                        r.left as f64,
                        r.top as f64,
                        (r.right - r.left) as f64,
                        (r.bottom - r.top) as f64,
                    ],
                    // Unknown counts as secret, as in the tree.
                    secure: e.CurrentIsPassword().map(|b| b.as_bool()).unwrap_or(true),
                });
                match walker.GetParentElement(&e) {
                    Ok(p) if p.CurrentProcessId().ok() == Some(pid as i32) => e = p,
                    _ => break,
                }
            }
            Some((pid, chain))
        }
    }

    /// What the user clicked in `app` (`demo`). Of another app only the
    /// process id is read.
    fn shown_at(&mut self, app: u32, x: f64, y: f64) -> Option<Shown> {
        let (pid, _) = self.element_at(x, y)?;
        let (mut chain, mut dialog) = (Vec::new(), false);
        if pid == app {
            // Asked again: the window under the point can have changed between the two.
            let (again, parts) = self.hit_chain(x, y)?;
            if again != app {
                return None;
            }
            (chain, dialog) = (parts, self.in_dialog(app, x, y));
        }
        Some(Shown { pid, chain, dialog })
    }

    /// Whether a dialog or a modal window holds the element under a point.
    /// An element that is gone counts as in one.
    fn in_dialog(&self, app: u32, x: f64, y: f64) -> bool {
        // SAFETY: a UIA hit test and parent walk; elements are only read.
        unsafe {
            let (Ok(mut e), Ok(walker)) = (self.uia.ElementFromPoint(point(x, y)), self.uia.ControlViewWalker()) else {
                return true;
            };
            for _ in 0..MAX_DEPTH {
                let is = |id| {
                    e.GetCurrentPropertyValue(id)
                        .map(|v| bool::try_from(&v).unwrap_or(false))
                };
                // Windows before 1809 does not know IsDialog; its own dialogs have this class.
                let classic = e.CurrentClassName().is_ok_and(|c| c == "#32770");
                if classic
                    || is(UIA_IsDialogPropertyId).unwrap_or(false)
                    || is(UIA_WindowIsModalPropertyId).unwrap_or(true)
                {
                    return true;
                }
                match walker.GetParentElement(&e) {
                    Ok(p) if p.CurrentProcessId().ok() == Some(app as i32) => e = p,
                    _ => return false,
                }
            }
            true
        }
    }

    /// The text of the plain field of `app` under a point (`demo`), by the
    /// rules of the tree: never a password field's, nor anything under one.
    fn value_at(&self, app: u32, x: f64, y: f64) -> Option<String> {
        // SAFETY: a UIA hit test and parent walk; elements are only read.
        unsafe {
            let walker = self.uia.ControlViewWalker().ok()?;
            let mut e = self.uia.ElementFromPoint(point(x, y)).ok()?;
            let mut found = None;
            for _ in 0..HIT_CHAIN {
                // Unknown counts as secret, as in the tree.
                if e.CurrentProcessId().ok()? as u32 != app || e.CurrentIsPassword().ok()?.as_bool() {
                    return None;
                }
                let kind = e.CurrentControlType().ok()?.0;
                if found.is_none() && uia::role(kind) == "field" && uia::reads_value(kind, false, false) {
                    found = Some(e.clone());
                }
                match walker.GetParentElement(&e) {
                    Ok(p) if p.CurrentProcessId().ok() == Some(app as i32) => e = p,
                    _ => break,
                }
            }
            let field = found?.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId);
            Some(uia::clip_value(&field.ok()?.CurrentValue().ok()?.to_string()))
        }
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let start = probe::memo_start_time();
        let found = uia::locate(&self.last, element, &start, target)
            .ok_or("stale_target")?
            .clone();
        let live = self.store.get(found.handle).ok_or("stale_target")?.clone();
        let mut e = found;
        e.patterns = Self::patterns(&live);
        // The current text, to append to (never read for a password field:
        // plan_act refuses those before anything is read or written).
        let current = if matches!(action, AxAction::Insert(_)) && !e.is_password {
            // SAFETY: ValuePattern on a live, non-password element of the target.
            unsafe {
                let p = live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .ok();
                if let Some(p) = &p
                    && p.CurrentIsReadOnly().map(|b| b.as_bool()).unwrap_or(true)
                {
                    return Err("bad_command: the field is read-only".into());
                }
                p.and_then(|p| p.CurrentValue().ok()).map(|v| v.to_string())
            }
        } else {
            None
        };
        let act = uia::plan_act(&e, action, current.as_deref(), self.background)?;
        // SAFETY: pattern calls on a live element of the bound target.
        let done = super::monitor::during_own_act(|| unsafe {
            match &act {
                UiaAct::Invoke => live
                    .GetCurrentPatternAs::<IUIAutomationInvokePattern>(UIA_InvokePatternId)
                    .and_then(|p| p.Invoke()),
                UiaAct::Toggle => live
                    .GetCurrentPatternAs::<IUIAutomationTogglePattern>(UIA_TogglePatternId)
                    .and_then(|p| p.Toggle()),
                UiaAct::Select => live
                    .GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                    .and_then(|p| p.Select()),
                UiaAct::Expand => live
                    .GetCurrentPatternAs::<IUIAutomationExpandCollapsePattern>(UIA_ExpandCollapsePatternId)
                    .and_then(|p| p.Expand()),
                UiaAct::DefaultAction => live
                    .GetCurrentPatternAs::<IUIAutomationLegacyIAccessiblePattern>(UIA_LegacyIAccessiblePatternId)
                    .and_then(|p| p.DoDefaultAction()),
                UiaAct::Focus => live.SetFocus(),
                UiaAct::SetValue(v) => live
                    .GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
                    .and_then(|p| p.SetValue(&BSTR::from(v.as_str()))),
            }
        });
        if done.is_err() && uia::only_focuses(&e, action) {
            // SAFETY: focus calls on the same live element.
            let there = super::monitor::during_own_act(|| unsafe {
                live.SetFocus().is_ok() || live.CurrentHasKeyboardFocus().is_ok_and(|b| b.as_bool())
            });
            return if there {
                Ok(UiaAct::Focus.via())
            } else {
                Err("stale_target".into())
            };
        }
        done.map_err(|e| uia::act_error(e.code().0).map_or_else(|| err("act")(e), Into::into))?;
        Ok(act.via())
    }
}

// ------------------------------------------------------------------ worker
// Every UI Automation call runs on a worker thread that owns its UIA
// objects. The session's loop (input, Esc twice, frames) only waits for one
// up to a limit, so a slow or hung app cannot freeze control; a reply that
// comes too late is dropped, never applied.
//
// Two workers: element reads and the actions that use their live elements
// run in order on one; focus reads and hit tests, which keep no state, run
// on the other, so they never wait behind a long element read of an app
// that just opened.

enum Job {
    Tree {
        id: u64,
        tag: Option<u32>,
        target: TargetBinding,
        region: [f64; 4],
        frame: [u32; 2],
    },
    One {
        id: u64,
        target: TargetBinding,
        element: Box<AxElement>,
        region: [f64; 4],
        frame: [u32; 2],
    },
    Act {
        id: u64,
        target: TargetBinding,
        element: Box<AxElement>,
        action: AxAction,
    },
    At {
        id: u64,
        x: f64,
        y: f64,
    },
    Chain {
        id: u64,
        x: f64,
        y: f64,
    },
    Shown {
        id: u64,
        app: u32,
        x: f64,
        y: f64,
    },
    Value {
        id: u64,
        app: u32,
        x: f64,
        y: f64,
    },
    Focus {
        id: u64,
    },
}

enum Done {
    Tree {
        id: u64,
        tag: Option<u32>,
        result: Result<Vec<AxNode>, String>,
    },
    One {
        id: u64,
        result: Option<AxNode>,
    },
    Act {
        id: u64,
        result: Result<&'static str, String>,
    },
    At {
        id: u64,
        result: Option<(u32, [f64; 4])>,
    },
    Chain {
        id: u64,
        result: Option<(u32, Vec<HitPart>)>,
    },
    Shown {
        id: u64,
        result: Option<Shown>,
    },
    Value {
        id: u64,
        result: Option<String>,
    },
    Focus {
        id: u64,
        result: Option<Focused>,
    },
}

impl Done {
    fn id(&self) -> u64 {
        match self {
            Done::Tree { id, .. }
            | Done::One { id, .. }
            | Done::Act { id, .. }
            | Done::At { id, .. }
            | Done::Chain { id, .. }
            | Done::Shown { id, .. }
            | Done::Value { id, .. }
            | Done::Focus { id, .. } => *id,
        }
    }
}

/// One worker thread: its jobs in, its replies out.
struct Worker {
    jobs: Sender<Job>,
    done: Receiver<Done>,
}

impl Worker {
    fn spawn(name: &str, background: bool) -> Result<Worker, String> {
        let (jobs, inbox) = mpsc::channel::<Job>();
        let (outbox, done) = mpsc::channel::<Done>();
        let (ready_tx, ready) = mpsc::channel::<Result<(), String>>();
        std::thread::Builder::new()
            .name(name.into())
            .spawn(move || {
                // SAFETY: this thread's own COM apartment, before any UIA object.
                let hr = unsafe {
                    windows::Win32::System::Com::CoInitializeEx(None, windows::Win32::System::Com::COINIT_MULTITHREADED)
                };
                if hr.is_err() {
                    let _ = ready_tx.send(Err(format!("COM: {}", windows::core::Error::from(hr))));
                    return;
                }
                let mut uia = match Uia::new(background) {
                    Ok(u) => {
                        let _ = ready_tx.send(Ok(()));
                        u
                    }
                    Err(e) => {
                        let _ = ready_tx.send(Err(e));
                        return;
                    }
                };
                for job in inbox {
                    let reply = match job {
                        Job::Tree {
                            id,
                            tag,
                            target,
                            region,
                            frame,
                        } => Done::Tree {
                            id,
                            tag,
                            result: uia.tree(target, region, frame),
                        },
                        Job::One {
                            id,
                            target,
                            element,
                            region,
                            frame,
                        } => Done::One {
                            id,
                            result: uia.reread(target, &element, region, frame),
                        },
                        Job::Act {
                            id,
                            target,
                            element,
                            action,
                        } => Done::Act {
                            id,
                            result: uia.act(target, &element, &action),
                        },
                        Job::At { id, x, y } => Done::At {
                            id,
                            result: uia.element_at(x, y),
                        },
                        Job::Chain { id, x, y } => Done::Chain {
                            id,
                            result: uia.hit_chain(x, y),
                        },
                        Job::Shown { id, app, x, y } => Done::Shown {
                            id,
                            result: uia.shown_at(app, x, y),
                        },
                        Job::Value { id, app, x, y } => Done::Value {
                            id,
                            result: uia.value_at(app, x, y),
                        },
                        Job::Focus { id } => Done::Focus {
                            id,
                            result: uia.focused(),
                        },
                    };
                    if outbox.send(reply).is_err() {
                        break; // the session is gone
                    }
                }
            })
            .map_err(|e| format!("uia worker: {e}"))?;
        ready
            .recv_timeout(Duration::from_secs(10))
            .map_err(|_| "uia: the worker did not start".to_string())??;
        Ok(Worker { jobs, done })
    }
}

/// The session's handle on the UI Automation workers.
pub struct WinAx {
    /// Element reads and actions on their elements, in order.
    reads: Worker,
    /// Focus reads and hit tests.
    quick: Worker,
    next: u64,
    /// Background reads that finished while a call was waiting.
    parked: VecDeque<(u32, Result<Vec<AxNode>, String>)>,
}

impl WinAx {
    pub fn new(background: bool) -> Result<WinAx, String> {
        Ok(WinAx {
            reads: Worker::spawn("glidepath-uia", background)?,
            quick: Worker::spawn("glidepath-uia-quick", background)?,
            next: 0,
            parked: VecDeque::new(),
        })
    }

    fn submit(&mut self, job: impl FnOnce(u64) -> Job) -> Result<u64, String> {
        self.next += 1;
        let id = self.next;
        let job = job(id);
        let worker = match job {
            Job::Tree { .. } | Job::One { .. } | Job::Act { .. } => &self.reads,
            Job::At { .. } | Job::Chain { .. } | Job::Shown { .. } | Job::Value { .. } | Job::Focus { .. } => {
                &self.quick
            }
        };
        worker
            .jobs
            .send(job)
            .map_err(|_| "uia: the worker stopped".to_string())?;
        Ok(id)
    }

    /// The reply to call `id` from the quick or the reads queue, waiting at most
    /// `limit`. Background reads that finish meanwhile are parked for
    /// `poll_tree`; stale replies are dropped.
    fn wait(&mut self, quick: bool, id: u64, limit: Duration, what: &str) -> Result<Done, String> {
        let deadline = Instant::now() + limit;
        loop {
            let done = if quick { &self.quick.done } else { &self.reads.done };
            match done.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
                Ok(Done::Tree {
                    tag: Some(tag), result, ..
                }) => self.parked.push_back((tag, result)),
                Ok(d) if d.id() == id => return Ok(d),
                Ok(_) => {} // a reply to a call that already gave up
                Err(RecvTimeoutError::Timeout) => {
                    return Err(format!(
                        "uia_timeout: the app did not answer {what} within {} ms",
                        limit.as_millis()
                    ));
                }
                Err(RecvTimeoutError::Disconnected) => return Err("uia: the worker stopped".into()),
            }
        }
    }
}

impl Accessibility for WinAx {
    fn tree(&mut self, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> Result<Vec<AxNode>, String> {
        let id = self.submit(|id| Job::Tree {
            id,
            tag: None,
            target,
            region,
            frame,
        })?;
        match self.wait(false, id, TREE_WAIT, "a read")? {
            Done::Tree { result, .. } => result,
            _ => Err("uia: mismatched reply".into()),
        }
    }

    fn reread(
        &mut self,
        target: TargetBinding,
        element: &AxElement,
        region: [f64; 4],
        frame: [u32; 2],
    ) -> Option<AxNode> {
        let element = Box::new(element.clone());
        let id = self
            .submit(|id| Job::One {
                id,
                target,
                element,
                region,
                frame,
            })
            .ok()?;
        match self.wait(false, id, HIT_WAIT, "a read of one control").ok()? {
            Done::One { result, .. } => result,
            _ => None,
        }
    }

    fn act(&mut self, target: TargetBinding, element: &AxElement, action: &AxAction) -> Result<&'static str, String> {
        let id = self.submit(|id| Job::Act {
            id,
            target,
            element: Box::new(element.clone()),
            action: action.clone(),
        })?;
        match self.wait(false, id, ACT_WAIT, "the action")? {
            Done::Act { result, .. } => result,
            _ => Err("uia: mismatched reply".into()),
        }
    }

    fn element_at(&mut self, x: f64, y: f64) -> Option<(u32, [f64; 4])> {
        let id = self.submit(|id| Job::At { id, x, y }).ok()?;
        match self.wait(true, id, HIT_WAIT, "a hit test").ok()? {
            Done::At { result, .. } => result,
            _ => None,
        }
    }

    fn hit_chain(&mut self, x: f64, y: f64) -> Option<(u32, Vec<HitPart>)> {
        let id = self.submit(|id| Job::Chain { id, x, y }).ok()?;
        match self.wait(true, id, HIT_WAIT, "a hit test").ok()? {
            Done::Chain { result, .. } => result,
            _ => None,
        }
    }

    fn shown_at(&mut self, app: u32, x: f64, y: f64) -> Option<Shown> {
        let id = self.submit(|id| Job::Shown { id, app, x, y }).ok()?;
        match self.wait(true, id, HIT_WAIT, "a hit test").ok()? {
            Done::Shown { result, .. } => result,
            _ => None,
        }
    }

    fn value_at(&mut self, app: u32, x: f64, y: f64) -> Option<String> {
        let id = self.submit(|id| Job::Value { id, app, x, y }).ok()?;
        match self.wait(true, id, HIT_WAIT, "a field read").ok()? {
            Done::Value { result, .. } => result,
            _ => None,
        }
    }

    fn focused(&mut self) -> Option<Focused> {
        let id = self.submit(|id| Job::Focus { id }).ok()?;
        match self.wait(true, id, HIT_WAIT, "a focus read").ok()? {
            Done::Focus { result, .. } => result,
            _ => None,
        }
    }

    fn begin_tree(&mut self, tag: u32, target: TargetBinding, region: [f64; 4], frame: [u32; 2]) -> bool {
        self.submit(|id| Job::Tree {
            id,
            tag: Some(tag),
            target,
            region,
            frame,
        })
        .is_ok()
    }

    fn poll_tree(&mut self) -> Option<(u32, Result<Vec<AxNode>, String>)> {
        while let Ok(d) = self.reads.done.try_recv() {
            if let Done::Tree {
                tag: Some(tag), result, ..
            } = d
            {
                self.parked.push_back((tag, result));
            }
        }
        self.parked.pop_front()
    }
}

/// A document of a browser: the web page, which nobody writes in.
fn is_browser_of(e: &IUIAutomationElement) -> bool {
    // SAFETY: a cached read on an element from this thread's client.
    let pid = unsafe { e.CachedProcessId() }.unwrap_or(0) as u32;
    probe::image_path(pid).is_none_or(|p| super::launch::is_browser(&p))
}

/// The beginning of the text of a document one can write in; None when it is
/// read-only, or does not say. At most what the table holds is asked for: a
/// document can be huge.
fn editor_text(e: &IUIAutomationElement) -> Option<String> {
    // SAFETY: current-pattern reads on an element from this thread's client.
    unsafe {
        let whole = e
            .GetCurrentPatternAs::<IUIAutomationTextPattern>(UIA_TextPatternId)
            .ok()?
            .DocumentRange()
            .ok()?;
        let read_only = match e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId) {
            Ok(p) => p.CurrentIsReadOnly().ok()?.as_bool(),
            Err(_) => bool::try_from(&whole.GetAttributeValue(UIA_IsReadOnlyAttributeId).ok()?).ok()?,
        };
        if read_only {
            return None;
        }
        Some(whole.GetText(uia::MAX_VALUE_CHARS as i32 + 1).ok()?.to_string())
    }
}

/// `ax_focus.editable` for a focused document (`uia::document_editable`):
/// a browser's page, or UIA's ValuePattern.IsReadOnly. Reads only.
fn document_editable(e: &IUIAutomationElement, pid: u32) -> Option<bool> {
    let browser = probe::image_path(pid).is_some_and(|p| super::launch::is_browser(&p));
    // SAFETY: a current-pattern read on an element from this thread's client.
    let read_only = unsafe {
        e.GetCurrentPatternAs::<IUIAutomationValuePattern>(UIA_ValuePatternId)
            .ok()
            .and_then(|p| p.CurrentIsReadOnly().ok())
            .map(|b| b.as_bool())
    };
    uia::document_editable(browser, read_only)
}
#[cfg(test)]
mod e2e {
    //! A focus read while a long element read is running. Opt-in (real
    //! desktop, read only: nothing is clicked or typed):
    //! GLIDEPATH_WINDOWS_E2E=1, run with --nocapture.
    use super::*;

    /// The on-screen app whose element read takes longest: that read is the
    /// one a focus read used to queue behind.
    fn slowest_app(ax: &mut WinAx, region: [f64; 4], frame: [u32; 2]) -> Option<(TargetBinding, f64)> {
        let mut pids: Vec<u32> = probe::windows()
            .iter()
            .map(|(h, _)| probe::owner_of(probe::hwnd(*h)).0)
            .collect();
        pids.sort_unstable();
        pids.dedup();
        pids.into_iter()
            .filter_map(|pid| {
                let target = TargetBinding {
                    pid,
                    start_time: probe::start_time(pid)?,
                };
                let t = Instant::now();
                ax.tree(target, region, frame).ok()?;
                Some((target, t.elapsed().as_secs_f64() * 1000.0))
            })
            .max_by(|a, b| a.1.total_cmp(&b.1))
    }

    #[test]
    fn a_focus_read_does_not_wait_for_an_element_read() {
        if std::env::var("GLIDEPATH_WINDOWS_E2E").as_deref() != Ok("1") {
            return;
        }
        crate::win::init().unwrap();
        let mut ax = WinAx::new(false).unwrap();
        let (region, frame) = ([0.0, 0.0, 1920.0, 1080.0], [1920, 1080]);
        let (target, tree_ms) = slowest_app(&mut ax, region, frame).expect("no app with an element tree");
        let mut during = Vec::new();
        for round in 0..5u32 {
            assert!(ax.begin_tree(round, target, region, frame));
            let t = Instant::now();
            let _ = ax.focused();
            during.push(t.elapsed().as_secs_f64() * 1000.0);
            // Let the read finish before the next round.
            let wait = Instant::now();
            while ax.poll_tree().is_none() && wait.elapsed() < TREE_WAIT {
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        during.sort_by(|a, b| a.total_cmp(b));
        println!(
            "element read of pid {}: {tree_ms:.0} ms; focus read during it: {during:.1?} ms",
            target.pid
        );
        assert!(during[2] < 100.0, "focus read waited for the element read: {during:?}");
    }
}
