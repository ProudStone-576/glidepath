//! UI Automation elements to the core's normalized accessibility nodes. Pure:
//! the real backend reads these fields with IUIAutomation (cached properties,
//! a cache request scoped to the target's top-level windows) and hands them
//! here, so the mapping and the privacy rules are tested on any OS.

use glidepath_client_core::backend::AxAction;
use glidepath_client_core::privacy::{AxNode, TargetBinding};
use glidepath_client_core::protocol::AxElement;
use glidepath_client_core::session::{NO_PRESS, TYPED_INTO};

/// UIA_*ControlTypeId values.
pub mod control {
    pub const BUTTON: i32 = 50000;
    pub const CHECK_BOX: i32 = 50002;
    pub const COMBO_BOX: i32 = 50003;
    pub const EDIT: i32 = 50004;
    pub const HYPERLINK: i32 = 50005;
    pub const IMAGE: i32 = 50006;
    pub const LIST_ITEM: i32 = 50007;
    pub const MENU_ITEM: i32 = 50011;
    pub const RADIO_BUTTON: i32 = 50013;
    pub const SLIDER: i32 = 50015;
    pub const SPINNER: i32 = 50016;
    pub const TAB_ITEM: i32 = 50019;
    pub const TEXT: i32 = 50020;
    pub const TREE_ITEM: i32 = 50024;
    pub const DATA_ITEM: i32 = 50029;
    pub const DOCUMENT: i32 = 50030;
    pub const SPLIT_BUTTON: i32 = 50031;
    pub const WINDOW: i32 = 50032;
}

pub fn role(control_type: i32) -> &'static str {
    use control::*;
    match control_type {
        BUTTON | SPLIT_BUTTON => "button",
        EDIT => "field",
        DOCUMENT => "document", // a whole page or document: not a text field for the focus floor
        HYPERLINK => "link",
        TAB_ITEM => "tab",
        MENU_ITEM => "menuitem",
        DATA_ITEM => "cell",
        LIST_ITEM | TREE_ITEM => "row",
        CHECK_BOX => "checkbox",
        RADIO_BUTTON => "radio",
        COMBO_BOX => "combobox",
        SLIDER | SPINNER => "slider",
        TEXT => "text",
        IMAGE => "image",
        WINDOW => "window",
        _ => "group",
    }
}

/// Whether a focused document takes typing, for the brain's check before an
/// instant `type` (`ax_focus.editable`). A browser's own document is the web
/// page: its text boxes are edit controls (`field`), so the page itself never
/// is the place a plan made without looking should type (offline suite
/// safe-05: `type hello` with a page focused typed into it and reported
/// done; on a video page those keys are player shortcuts). Otherwise UIA's
/// ValuePattern.IsReadOnly decides; without the pattern it is unknown, and
/// the brain keeps accepting a document (Notepad's editor) as before.
pub fn document_editable(browser: bool, read_only: Option<bool>) -> Option<bool> {
    if browser {
        return Some(false);
    }
    read_only.map(|r| !r)
}

/// UIA_*PropertyId values the backend's one cache request holds. The value
/// (ValuePattern.Value) is deliberately not cached: it is read afterwards for
/// text fields only, and never for a password field or anything under it.
pub mod property {
    pub const BOUNDING_RECTANGLE: i32 = 30001;
    pub const PROCESS_ID: i32 = 30002;
    pub const CONTROL_TYPE: i32 = 30003;
    pub const NAME: i32 = 30005;
    pub const IS_ENABLED: i32 = 30010;
    pub const AUTOMATION_ID: i32 = 30011;
    pub const HELP_TEXT: i32 = 30013;
    pub const IS_PASSWORD: i32 = 30019;
    pub const HAS_EXPAND: i32 = 30028;
    pub const HAS_SELECTED: i32 = 30036;
    pub const HAS_TOGGLE: i32 = 30041;
    pub const EXPAND_STATE: i32 = 30070;
    pub const IS_SELECTED: i32 = 30079;
    pub const TOGGLE_STATE: i32 = 30086;

    pub const CACHED: [i32; 14] = [
        BOUNDING_RECTANGLE,
        PROCESS_ID,
        CONTROL_TYPE,
        NAME,
        IS_ENABLED,
        AUTOMATION_ID,
        HELP_TEXT,
        IS_PASSWORD,
        HAS_EXPAND,
        EXPAND_STATE,
        HAS_SELECTED,
        HAS_TOGGLE,
        IS_SELECTED,
        TOGGLE_STATE,
    ];
}

/// The state of a control, as the table's value for it: a checkbox or a
/// switch (a button to UI Automation) is on, off or partly on, a radio button
/// or a tab is selected. Without it the planner cannot tell a switch that is
/// on from one that is off (measured: it pressed the same switch seven times).
/// `toggle` is TogglePattern.ToggleState, `selected` SelectionItemPattern's
/// IsSelected; None where the control has no such pattern.
pub fn state_value(control_type: i32, toggle: Option<i32>, selected: Option<bool>) -> Option<String> {
    let word = match (toggle, control_type) {
        (Some(0), _) => "off",
        (Some(1), _) => "on",
        (Some(_), _) => "partly on",
        (None, control::RADIO_BUTTON | control::TAB_ITEM) if selected == Some(true) => "selected",
        _ => return None,
    };
    Some(word.into())
}

/// What a menu item says of the menu it opens: the brain knows by it that
/// pressing "File" shows a list and sends nothing. `expand` is
/// ExpandCollapsePattern's state (0 collapsed, 1 expanded, 2 partly, 3 has
/// none). Never for an item of a web page or document (`in_page`): what the
/// page calls a menu is its own claim, and its press may do anything.
pub fn menu_value(control_type: i32, expand: Option<i32>, in_page: bool) -> Option<String> {
    if control_type != control::MENU_ITEM || in_page {
        return None;
    }
    match expand {
        Some(0) => Some(OPENS_MENU.into()),
        Some(1 | 2) => Some(MENU_IS_OPEN.into()),
        _ => None,
    }
}
/// The brain knows these words (src/glidepath/safety/consequence.py).
pub const OPENS_MENU: &str = "opens a menu";
pub const MENU_IS_OPEN: &str = "its menu is open";

/// Longest field value put in an element table. A note is read by it, and
/// what the brain did not see of one is not typed over.
pub const MAX_VALUE_CHARS: usize = 1000;

/// Is the value of this element read for the table? Text fields and combo
/// boxes only, never a password field, never anything under one.
pub fn reads_value(control_type: i32, is_password: bool, under_password: bool) -> bool {
    !is_password && !under_password && matches!(control_type, control::EDIT | control::COMBO_BOX)
}

/// A field value as the table holds it: at most MAX_VALUE_CHARS characters,
/// the last of them "…" when there is more. Lines end with a line feed: an
/// edit box says CR LF, a rich text editor a bare CR.
pub fn clip_value(v: &str) -> String {
    let v = v.replace("\r\n", "\n").replace('\r', "\n");
    match v.char_indices().nth(MAX_VALUE_CHARS) {
        None => v,
        Some(_) => v.chars().take(MAX_VALUE_CHARS - 1).chain(['…']).collect(),
    }
}

/// The control patterns an element supports, asked at act time.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Patterns {
    pub invoke: bool,
    pub toggle: bool,
    pub selection_item: bool,
    pub expand_collapse: bool,
    pub value: bool,
    /// LegacyIAccessiblePattern: classic Win32 controls that offer none of
    /// the patterns above still have a default action (from public #75).
    pub default_action: bool,
}

/// The UIA properties the backend caches for each element.
#[derive(Debug, Clone, Default)]
pub struct UiaElement {
    /// Index of the live IUIAutomationElement in the backend's store.
    pub handle: usize,
    pub patterns: Patterns,
    pub control_type: i32,
    pub name: String,
    pub automation_id: String,
    pub help_text: String,
    /// ValuePattern.Value, never read for password fields; the state of a
    /// checkbox, switch, radio button or tab (`state_value`).
    pub value: Option<String>,
    /// A document one can write in, in an app that is no browser: the editor
    /// of Notepad on Windows 11, WordPad or Word (`document_editable`).
    pub editor: bool,
    pub is_enabled: bool,
    /// ExpandCollapsePattern's state, where it has that pattern.
    pub expand: Option<i32>,
    /// UIA_IsPasswordPropertyId.
    pub is_password: bool,
    pub process_id: u32,
    /// BoundingRectangle mapped to frame pixels by the backend.
    pub rect: [i64; 4],
    pub children: Vec<UiaElement>,
}

fn non_empty(s: &str) -> Option<String> {
    (!s.trim().is_empty()).then(|| s.to_string())
}

/// `start_time` answers the start time of a pid (GetProcessTimes), so each
/// node carries the app instance it belongs to and the core can drop nodes
/// of any other process.
pub fn to_ax(e: &UiaElement, start_time: &dyn Fn(u32) -> Option<u64>) -> AxNode {
    AxNode {
        // A text one writes in is a field to the brain, whatever its control type.
        role: if e.editor { "field" } else { role(e.control_type) }.to_string(),
        title: non_empty(&e.name),
        label: non_empty(&e.help_text),
        placeholder: None,
        id: non_empty(&e.automation_id),
        value: if e.is_password { None } else { e.value.clone() },
        enabled: e.is_enabled,
        secure: e.is_password,
        owner: start_time(e.process_id).map(|start_time| TargetBinding {
            pid: e.process_id,
            start_time,
        }),
        rect: e.rect,
        children: if e.is_password {
            Vec::new()
        } else {
            e.children.iter().map(|c| to_ax(c, start_time)).collect()
        },
    }
}

/// A BoundingRectangle (`[left, top, width, height]` in screen pixels) to
/// pixels of the frame that shows `region` (global points; on Windows the
/// client is per-monitor DPI aware, so points are physical pixels) at `frame`.
pub fn frame_rect(screen: [f64; 4], region: [f64; 4], frame: [u32; 2]) -> [i64; 4] {
    let sx = frame[0] as f64 / region[2];
    let sy = frame[1] as f64 / region[3];
    [
        ((screen[0] - region[0]) * sx).round() as i64,
        ((screen[1] - region[1]) * sy).round() as i64,
        (screen[2] * sx).round() as i64,
        (screen[3] * sy).round() as i64,
    ]
}

/// The live element the session picked from the table: walked with the same
/// rules as the table (other processes and password subtrees skipped), same
/// role and names, rect within a pixel. None when it is gone.
pub fn locate<'a>(
    roots: &'a [UiaElement],
    el: &AxElement,
    start_time: &dyn Fn(u32) -> Option<u64>,
    target: TargetBinding,
) -> Option<&'a UiaElement> {
    fn walk<'a>(
        e: &'a UiaElement,
        el: &AxElement,
        start_time: &dyn Fn(u32) -> Option<u64>,
        target: TargetBinding,
    ) -> Option<&'a UiaElement> {
        if e.is_password || start_time(e.process_id) != Some(target.start_time) || e.process_id != target.pid {
            return None;
        }
        let n = to_ax(
            &UiaElement {
                children: Vec::new(),
                ..e.clone()
            },
            start_time,
        );
        let close = |a: i64, b: i64| (a - b).abs() <= 1;
        if n.role == el.role
            && (n.title.as_ref(), n.label.as_ref(), n.id.as_ref())
                == (el.title.as_ref(), el.label.as_ref(), el.id.as_ref())
            && close(n.rect[0], el.x)
            && close(n.rect[1], el.y)
            && close(n.rect[2], el.w)
            && close(n.rect[3], el.h)
        {
            return Some(e);
        }
        e.children.iter().find_map(|c| walk(c, el, start_time, target))
    }
    roots.iter().find_map(|r| walk(r, el, start_time, target))
}

/// What the backend does through UI Automation for one action.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UiaAct {
    Invoke,
    Toggle,
    Select,
    Expand,
    /// LegacyIAccessiblePattern.DoDefaultAction: the last press fallback.
    DefaultAction,
    Focus,
    /// ValuePattern.SetValue with the whole new value.
    SetValue(String),
}

impl UiaAct {
    /// `observed.via` for the result.
    pub fn via(&self) -> &'static str {
        match self {
            UiaAct::Invoke | UiaAct::Toggle | UiaAct::Select | UiaAct::Expand | UiaAct::DefaultAction => "ax-press",
            UiaAct::Focus => "ax-focus",
            UiaAct::SetValue(_) => "ax-value",
        }
    }
}

/// What a refused pattern call says, when it is certain that nothing was
/// done: the control is greyed out now (UIA_E_ELEMENTNOTENABLED) or gone
/// (UIA_E_ELEMENTNOTAVAILABLE), so the list it was picked from is old and the
/// planner looks again. None for any other error: that may have acted.
pub fn act_error(hresult: i32) -> Option<&'static str> {
    const NOT_ENABLED: u32 = 0x8004_0200;
    const NOT_AVAILABLE: u32 = 0x8004_0201;
    matches!(hresult as u32, NOT_ENABLED | NOT_AVAILABLE).then_some("stale_target")
}

/// A press that has nothing to do but put the caret in a text field. When its
/// pattern call fails, focusing it is the same step and not a second one, and
/// when that fails too nothing was done. Measured: Edge's address bar offers
/// Invoke and answers E_FAIL to it, which ended the whole task.
pub fn only_focuses(e: &UiaElement, action: &AxAction) -> bool {
    matches!(action, AxAction::Press | AxAction::Focus) && role(e.control_type) == "field" && !e.is_password
}

/// Pick the pattern for an action, without the pointer. `current` is the
/// field's ValuePattern.Value read just before (never for a password field);
/// typed text is appended to it. `background` is the session mode: in
/// Background mode the client must not steal foreground focus (#747), so
/// actions whose whole point is focusing are refused with a recoverable
/// `background_focus` error the planner can work around (invoke by
/// coordinate, or switch modes). Invoke/SetValue still run: refusing
/// them would break background element work entirely, and whether the
/// target window incidentally activates is the app's doing, reported
/// honestly in the issue thread for the maintainer's call.
pub fn plan_act(e: &UiaElement, action: &AxAction, current: Option<&str>, background: bool) -> Result<UiaAct, String> {
    if e.is_password {
        return Err("bad_command: secure text fields are never read or typed by element".into());
    }
    if background {
        let wants_focus = match action {
            AxAction::Focus => true,
            // Press on a field plans to Focus (below): same refusal.
            AxAction::Press => matches!(role(e.control_type), "field" | "combobox" | "document"),
            AxAction::Insert(_) => false,
        };
        if wants_focus {
            return Err("background_focus: focusing would steal the foreground in Background mode; use coordinates or Drive mode".into());
        }
    }
    let p = e.patterns;
    let field = matches!(role(e.control_type), "field" | "combobox" | "document");
    Ok(match action {
        AxAction::Focus => UiaAct::Focus,
        // A file in Explorer: a click selects it, and Invoke is the double click. Measured in
        // benchmarks/eval: "delete the invoice", and pressing the invoice opened it in Notepad.
        AxAction::Press if p.invoke && p.selection_item && matches!(role(e.control_type), "row" | "cell") => {
            if !background {
                return Err(NO_PRESS.into()); // the session clicks it
            }
            UiaAct::Select
        }
        AxAction::Press if p.invoke => UiaAct::Invoke,
        AxAction::Press if p.toggle => UiaAct::Toggle,
        AxAction::Press if p.selection_item => UiaAct::Select,
        AxAction::Press if p.expand_collapse => UiaAct::Expand,
        // "press #N" on a text field focuses it (the planner prompt says so).
        AxAction::Press if field => UiaAct::Focus,
        // Only when no modern pattern is there: one action, chosen here, never a try-and-fall-through.
        AxAction::Press if p.default_action => UiaAct::DefaultAction,
        AxAction::Press => return Err(NO_PRESS.into()),
        AxAction::Insert(_) if e.editor => return Err(TYPED_INTO.into()),
        AxAction::Insert(text) if p.value => {
            let current = current.ok_or("bad_command: could not read the current field value")?;
            // A classic edit box shows no line break for a bare LF.
            let text = text.replace("\r\n", "\n").replace('\n', "\r\n");
            UiaAct::SetValue(format!("{current}{text}"))
        }
        AxAction::Insert(_) => return Err("bad_command: element takes no text".into()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_refusal_that_did_nothing_lets_the_planner_look_again() {
        // Measured: "File" pressed twice, the second time it was greyed out.
        assert_eq!(act_error(0x8004_0200u32 as i32), Some("stale_target"));
        assert_eq!(act_error(0x8004_0201u32 as i32), Some("stale_target"));
        assert_eq!(act_error(0x8000_4005u32 as i32), None, "unspecified: it may have acted");
        assert_eq!(act_error(0), None);
    }
    use glidepath_client_core::privacy::element_table;

    #[test]
    fn a_web_page_never_takes_a_blind_type_and_a_read_only_document_neither() {
        assert_eq!(document_editable(true, Some(false)), Some(false)); // the page itself
        assert_eq!(document_editable(true, None), Some(false));
        assert_eq!(document_editable(false, Some(true)), Some(false));
        assert_eq!(document_editable(false, Some(false)), Some(true));
        assert_eq!(document_editable(false, None), None); // unknown: as before
    }

    #[test]
    fn a_file_is_clicked_not_opened() {
        let row = |control_type, selection_item| UiaElement {
            control_type,
            name: "invoice june".into(),
            is_enabled: true,
            process_id: 7,
            patterns: Patterns {
                invoke: true,
                selection_item,
                ..Default::default()
            },
            ..Default::default()
        };
        for kind in [control::LIST_ITEM, control::TREE_ITEM, control::DATA_ITEM] {
            let file = row(kind, true);
            assert_eq!(plan_act(&file, &AxAction::Press, None, false), Err(NO_PRESS.into()));
            assert_eq!(plan_act(&file, &AxAction::Press, None, true), Ok(UiaAct::Select));
            let entry = row(kind, false);
            assert_eq!(plan_act(&entry, &AxAction::Press, None, false), Ok(UiaAct::Invoke));
        }
        let button = row(control::BUTTON, true);
        assert_eq!(plan_act(&button, &AxAction::Press, None, false), Ok(UiaAct::Invoke));
    }

    #[test]
    fn a_document_one_writes_in_is_a_field_and_is_typed_into() {
        // Notepad on Windows 11: its editor is a Document, and the brain saw neither it nor its text.
        let e = UiaElement {
            control_type: control::DOCUMENT,
            name: "Text editor".into(),
            value: Some("birch".into()),
            editor: true,
            is_enabled: true,
            process_id: 7,
            patterns: Patterns {
                value: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let node = to_ax(&e, &|_| Some(1));
        assert_eq!((node.role.as_str(), node.value.as_deref()), ("field", Some("birch")));
        assert_eq!(plan_act(&e, &AxAction::Press, None, false).unwrap(), UiaAct::Focus);
        let typed = plan_act(&e, &AxAction::Insert("x".into()), Some("birch"), false);
        assert_eq!(typed, Err(TYPED_INTO.into()));
        let page = UiaElement { editor: false, ..e };
        assert_eq!(to_ax(&page, &|_| Some(1)).role, "document");
    }

    #[test]
    fn a_document_is_not_a_text_field() {
        // The brain treats "field" as a text field that keeps focus; a
        // Document is a whole web page or document.
        assert_eq!(role(control::DOCUMENT), "document");
        assert_eq!(role(control::EDIT), "field");
    }

    #[test]
    fn maps_controls_and_never_lists_password_fields_or_other_processes() {
        let me = TargetBinding {
            pid: 10,
            start_time: 99,
        };
        let el = |control_type, name: &str, pid, rect| UiaElement {
            control_type,
            name: name.into(),
            is_enabled: true,
            process_id: pid,
            rect,
            ..Default::default()
        };
        let mut pw = el(control::EDIT, "Password", 10, [0, 40, 100, 20]);
        pw.is_password = true;
        pw.value = Some("hunter2".into());
        let mut window = el(control::WINDOW, "Sign in", 10, [0, 0, 400, 300]);
        window.children = vec![
            el(control::EDIT, "User", 10, [0, 10, 100, 20]),
            pw,
            el(control::BUTTON, "OK", 10, [0, 80, 50, 20]),
            el(control::BUTTON, "Injected", 11, [0, 120, 50, 20]),
        ];
        let start = |pid: u32| Some(if pid == 10 { 99 } else { 1 });
        let node = to_ax(&window, &start);
        assert_eq!(node.children[1].value, None);
        let (table, _) = element_table(&[node], me, [400, 300]);
        let names: Vec<_> = table
            .iter()
            .map(|e| (e.role.as_str(), e.title.clone().unwrap()))
            .collect();
        assert_eq!(names, vec![("field", "User".to_string()), ("button", "OK".to_string())]);
        assert_eq!(role(control::SPLIT_BUTTON), "button");
        assert_eq!(role(12345), "group");
    }

    #[test]
    fn rects_map_into_the_frame() {
        // A 2560-wide region shown in a 1280-wide frame, offset by its origin.
        assert_eq!(
            frame_rect([300.0, 200.0, 100.0, 40.0], [100.0, 100.0, 2560.0, 1600.0], [1280, 800]),
            [100, 50, 50, 20]
        );
        assert_eq!(
            frame_rect([0.0, 0.0, 10.0, 10.0], [0.0, 0.0, 100.0, 100.0], [100, 100]),
            [0, 0, 10, 10]
        );
    }

    #[test]
    fn a_switch_says_whether_it_is_on() {
        let state = |c, t, s| state_value(c, t, s);
        assert_eq!(state(control::CHECK_BOX, Some(1), None).as_deref(), Some("on"));
        assert_eq!(state(control::BUTTON, Some(0), None).as_deref(), Some("off")); // role=switch in a browser
        assert_eq!(state(control::CHECK_BOX, Some(2), None).as_deref(), Some("partly on"));
        assert_eq!(
            state(control::RADIO_BUTTON, None, Some(true)).as_deref(),
            Some("selected")
        );
        assert_eq!(state(control::RADIO_BUTTON, None, Some(false)), None);
        assert_eq!(state(control::BUTTON, None, None), None);
        assert_eq!(state(control::LIST_ITEM, None, Some(true)), None);
    }

    #[test]
    fn a_menu_says_that_it_only_opens_and_a_page_is_not_believed() {
        let menu = |c, e, page| menu_value(c, e, page);
        assert_eq!(menu(control::MENU_ITEM, Some(0), false).as_deref(), Some(OPENS_MENU));
        assert_eq!(menu(control::MENU_ITEM, Some(1), false).as_deref(), Some(MENU_IS_OPEN));
        assert_eq!(menu(control::MENU_ITEM, Some(3), false), None); // "Save": no menu of its own
        assert_eq!(menu(control::MENU_ITEM, None, false), None);
        assert_eq!(menu(control::MENU_ITEM, Some(0), true), None); // in a web page
        assert_eq!(menu(control::BUTTON, Some(0), false), None);
    }

    fn fixture() -> (UiaElement, TargetBinding) {
        let me = TargetBinding {
            pid: 10,
            start_time: 99,
        };
        let mut field = UiaElement {
            handle: 1,
            control_type: control::EDIT,
            name: "Name".into(),
            is_enabled: true,
            process_id: 10,
            rect: [10, 20, 200, 24],
            ..Default::default()
        };
        field.patterns.value = true;
        let mut button = UiaElement {
            handle: 2,
            control_type: control::BUTTON,
            name: "Press me".into(),
            is_enabled: true,
            process_id: 10,
            rect: [10, 100, 90, 30],
            ..Default::default()
        };
        button.patterns.invoke = true;
        let mut pw = UiaElement {
            handle: 3,
            control_type: control::EDIT,
            name: "Press me".into(),
            is_password: true,
            is_enabled: true,
            process_id: 10,
            rect: [10, 100, 90, 30],
            ..Default::default()
        };
        pw.patterns = Patterns {
            invoke: true,
            value: true,
            ..Default::default()
        };
        let window = UiaElement {
            handle: 0,
            control_type: control::WINDOW,
            name: "Fixture".into(),
            is_enabled: true,
            process_id: 10,
            rect: [0, 0, 400, 300],
            children: vec![pw, field, button],
            ..Default::default()
        };
        (window, me)
    }

    #[test]
    fn locate_finds_the_table_element_and_never_a_password_field() {
        let (window, me) = fixture();
        let start = |pid: u32| (pid == 10).then_some(99);
        let (table, _) = element_table(&[to_ax(&window, &start)], me, [400, 300]);
        let button = table.iter().find(|e| e.role == "button").unwrap();
        // The password field has the same name and rect; it is skipped, the button found.
        assert_eq!(
            locate(std::slice::from_ref(&window), button, &start, me)
                .unwrap()
                .handle,
            2
        );
        let mut moved = button.clone();
        moved.y += 5;
        assert!(locate(std::slice::from_ref(&window), &moved, &start, me).is_none());
        let reused = TargetBinding { pid: 10, start_time: 1 };
        assert!(
            locate(std::slice::from_ref(&window), button, &start, reused).is_none(),
            "pid reused"
        );
    }

    #[test]
    fn actions_pick_a_pattern_without_the_pointer() {
        let (window, _) = fixture();
        let [pw, field, button] = [&window.children[0], &window.children[1], &window.children[2]];
        assert_eq!(plan_act(button, &AxAction::Press, None, false).unwrap(), UiaAct::Invoke);
        assert_eq!(
            plan_act(button, &AxAction::Focus, None, false).unwrap().via(),
            "ax-focus"
        );
        assert!(plan_act(button, &AxAction::Insert("x".into()), None, false).is_err());
        assert_eq!(plan_act(field, &AxAction::Press, None, false).unwrap(), UiaAct::Focus);
        let insert = AxAction::Insert("lo".into());
        let set = plan_act(field, &insert, Some("hel"), false).unwrap();
        assert_eq!((set.via(), set), ("ax-value", UiaAct::SetValue("hello".into())));
        let two = AxAction::Insert("lo\nyou\r\nthere".into());
        let set = plan_act(field, &two, Some("hel"), false).unwrap();
        assert_eq!(set, UiaAct::SetValue("hello\r\nyou\r\nthere".into()));
        let empty = plan_act(field, &insert, Some(""), false).unwrap();
        assert_eq!(empty, UiaAct::SetValue("lo".into()));
        assert!(plan_act(field, &insert, None, false).is_err());
        assert!(plan_act(pw, &AxAction::Insert("secret".into()), None, false).is_err());
        assert!(plan_act(pw, &AxAction::Press, None, false).is_err());
        let mut check = UiaElement {
            control_type: control::CHECK_BOX,
            ..Default::default()
        };
        check.patterns.toggle = true;
        assert_eq!(plan_act(&check, &AxAction::Press, None, false).unwrap(), UiaAct::Toggle);
        let text = UiaElement {
            control_type: control::TEXT,
            ..Default::default()
        };
        assert!(plan_act(&text, &AxAction::Press, None, false).is_err());
    }

    #[test]
    fn only_a_press_on_a_plain_text_field_may_end_as_focus() {
        let of = |control_type, is_password| UiaElement {
            control_type,
            is_password,
            ..Default::default()
        };
        assert!(only_focuses(&of(control::EDIT, false), &AxAction::Press));
        assert!(!only_focuses(&of(control::EDIT, true), &AxAction::Press), "password");
        assert!(!only_focuses(&of(control::EDIT, false), &AxAction::Insert("x".into())));
        // A button that failed may have acted: never a second try.
        assert!(!only_focuses(&of(control::BUTTON, false), &AxAction::Press));
        assert!(!only_focuses(&of(control::DOCUMENT, false), &AxAction::Press));
    }

    #[test]
    fn default_action_is_the_last_press_fallback_and_never_for_passwords() {
        // A classic Win32 control with only LegacyIAccessible: pressable without the pointer.
        let mut legacy = UiaElement {
            control_type: control::BUTTON,
            ..Default::default()
        };
        legacy.patterns.default_action = true;
        let act = plan_act(&legacy, &AxAction::Press, None, false).unwrap();
        assert_eq!((act.via(), act), ("ax-press", UiaAct::DefaultAction));
        // A modern pattern always wins; a text field is still focused, not "pressed".
        legacy.patterns.invoke = true;
        assert_eq!(
            plan_act(&legacy, &AxAction::Press, None, false).unwrap(),
            UiaAct::Invoke
        );
        let mut field = UiaElement {
            control_type: control::EDIT,
            ..Default::default()
        };
        field.patterns.default_action = true;
        assert_eq!(plan_act(&field, &AxAction::Press, None, false).unwrap(), UiaAct::Focus);
        // Never on a password field, and never for typing.
        let mut pw = UiaElement {
            control_type: control::EDIT,
            is_password: true,
            ..Default::default()
        };
        pw.patterns.default_action = true;
        assert!(plan_act(&pw, &AxAction::Press, None, false).is_err());
        let mut other = UiaElement {
            control_type: control::BUTTON,
            ..Default::default()
        };
        other.patterns.default_action = true;
        assert!(plan_act(&other, &AxAction::Insert("x".into()), None, false).is_err());
    }

    #[test]
    fn values_are_read_for_plain_fields_only() {
        assert!(reads_value(control::EDIT, false, false));
        assert!(!reads_value(control::EDIT, true, false), "password field");
        assert!(!reads_value(control::EDIT, false, true), "under a password field");
        assert!(!reads_value(control::BUTTON, false, false));
        assert!(!reads_value(control::DOCUMENT, false, false), "documents can be huge");
        assert_eq!(clip_value(&"x".repeat(MAX_VALUE_CHARS)), "x".repeat(MAX_VALUE_CHARS));
        let cut = clip_value(&"x".repeat(5000));
        assert!(cut.ends_with("x…") && cut.chars().count() == MAX_VALUE_CHARS);
        assert_eq!(clip_value("one\r\ntwo\rthree\n"), "one\ntwo\nthree\n");
        assert!(
            !property::CACHED.contains(&30045),
            "the value is never in the cache request"
        );
    }
    #[test]
    fn background_refuses_focus_stealing_actions() {
        // #747: in Background mode, Focus and Press-on-a-field (which plans
        // to Focus) would steal the foreground window. Refuse recoverably.
        let button = UiaElement {
            control_type: control::BUTTON,
            patterns: Patterns {
                invoke: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let field = UiaElement {
            control_type: control::EDIT,
            patterns: Patterns {
                value: true,
                ..Default::default()
            },
            ..Default::default()
        };
        let err = plan_act(&button, &AxAction::Focus, None, true).unwrap_err();
        assert!(err.starts_with("background_focus"), "{err}");
        let err = plan_act(&field, &AxAction::Press, None, true).unwrap_err();
        assert!(err.starts_with("background_focus"), "{err}");
        // Invoke and SetValue still run in Background.
        assert_eq!(plan_act(&button, &AxAction::Press, None, true).unwrap(), UiaAct::Invoke);
        assert!(matches!(
            plan_act(&field, &AxAction::Insert("x".into()), Some(""), true).unwrap(),
            UiaAct::SetValue(_)
        ));
        // Drive mode (background=false) keeps Focus.
        assert_eq!(plan_act(&button, &AxAction::Focus, None, false).unwrap(), UiaAct::Focus);
    }
}
