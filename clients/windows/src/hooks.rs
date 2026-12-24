//! Low-level keyboard and mouse hook data to the core's user events, pure.
//! The real monitor (`win::monitor`) installs WH_KEYBOARD_LL and WH_MOUSE_LL
//! on a thread of its own, never swallows an event (always CallNextHookEx),
//! and feeds these to the session: Esc twice stops everything, other user
//! input while the agent works takes over.
//!
//! The agent's own SendInput records carry `EVENT_TAG` in dwExtraInfo, so the
//! arbiter ignores them. Input injected by any other program has another tag
//! and counts as the user's, which is the safe side. Background mode posts
//! window messages that never pass through these hooks.

use glidepath_client_core::demo::{Input, Seen};
use glidepath_client_core::safety::{EVENT_TAG, UserEvent, UserEventKind};

pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_KEYUP: u32 = 0x0101;
pub const WM_SYSKEYDOWN: u32 = 0x0104;
pub const WM_SYSKEYUP: u32 = 0x0105;
pub const WM_MOUSEMOVE: u32 = 0x0200;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const WM_RBUTTONDOWN: u32 = 0x0204;
pub const WM_RBUTTONUP: u32 = 0x0205;
pub const WM_MBUTTONDOWN: u32 = 0x0207;
pub const WM_MBUTTONUP: u32 = 0x0208;
pub const WM_MOUSEWHEEL: u32 = 0x020A;
pub const WM_XBUTTONDOWN: u32 = 0x020B;
pub const WM_XBUTTONUP: u32 = 0x020C;
pub const WM_MOUSEHWHEEL: u32 = 0x020E;
pub const VK_ESCAPE: u32 = 0x1B;
pub const EVENT_SYSTEM_FOREGROUND: u32 = 0x0003;
pub const EVENT_OBJECT_FOCUS: u32 = 0x8005;
pub const EVENT_OBJECT_STATECHANGE: u32 = 0x800A;
pub const EVENT_OBJECT_NAMECHANGE: u32 = 0x800C;

/// The WinEvents the monitor listens to for keyboard focus. Location and
/// value changes are left out: they fire constantly and never move focus.
pub const FOCUS_WINEVENTS: [u32; 4] = [
    EVENT_SYSTEM_FOREGROUND,
    EVENT_OBJECT_FOCUS,
    EVENT_OBJECT_STATECHANGE,
    EVENT_OBJECT_NAMECHANGE,
];

pub const EVENT_SYSTEM_MINIMIZESTART: u32 = 0x0016;
pub const EVENT_SYSTEM_MINIMIZEEND: u32 = 0x0017;
pub const EVENT_OBJECT_DESTROY: u32 = 0x8001;
pub const EVENT_OBJECT_SHOW: u32 = 0x8002;
pub const EVENT_OBJECT_HIDE: u32 = 0x8003;
pub const EVENT_OBJECT_LOCATIONCHANGE: u32 = 0x800B;
pub const EVENT_OBJECT_CLOAKED: u32 = 0x8017;
pub const EVENT_OBJECT_UNCLOAKED: u32 = 0x8018;

/// The WinEvents that may change the window list (besides the foreground
/// change, which the focus hooks already receive).
pub const WINDOW_WINEVENTS: [u32; 8] = [
    EVENT_SYSTEM_MINIMIZESTART,
    EVENT_SYSTEM_MINIMIZEEND,
    EVENT_OBJECT_DESTROY,
    EVENT_OBJECT_SHOW,
    EVENT_OBJECT_HIDE,
    EVENT_OBJECT_LOCATIONCHANGE,
    EVENT_OBJECT_CLOAKED,
    EVENT_OBJECT_UNCLOAKED,
];

/// Whether a WinEvent changes a top-level window of another app: shown,
/// hidden, closed, moved, minimized or restored, cloaked, or brought to the
/// front. Events for parts of a window (the caret, the cursor, controls)
/// and for this client's own windows never count.
pub fn window_may_change(event: u32, object: i32, child: i32, top_level: bool, own: bool) -> bool {
    let whole_window = object == 0 && child == 0 && top_level; // OBJID_WINDOW, CHILDID_SELF
    !own && whole_window && (event == EVENT_SYSTEM_FOREGROUND || WINDOW_WINEVENTS.contains(&event))
}

/// Whether a WinEvent may have changed what the session reports as focus
/// (role, title, editable). A new foreground window or focused object
/// always may; a name or state change only in the foreground app, since
/// focus is read there (a clock or download elsewhere never counts).
pub fn focus_may_move(event: u32, in_foreground_app: bool) -> bool {
    match event {
        EVENT_SYSTEM_FOREGROUND | EVENT_OBJECT_FOCUS => true,
        EVENT_OBJECT_STATECHANGE | EVENT_OBJECT_NAMECHANGE => in_foreground_app,
        _ => false,
    }
}

/// What a GetMessageW return value means for a message loop: a message to
/// dispatch (non-zero), WM_QUIT (0), or an error (-1). Treating -1 as a
/// message, as `BOOL::as_bool` does, spins the loop forever.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pumped {
    Message,
    Quit,
    Failed,
}

pub fn pumped(get_message: i32) -> Pumped {
    match get_message {
        0 => Pumped::Quit,
        -1 => Pumped::Failed,
        _ => Pumped::Message,
    }
}

/// When the hook thread dies, Esc twice can no longer be seen: the session
/// stops as if the user pressed it (fail-safe), and the run ends.
pub fn hooks_lost(t: f64) -> [UserEvent; 2] {
    let esc = |t| UserEvent {
        kind: UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    [esc(t), esc(t + 0.01)]
}

/// Input that stops a typed line in drive mode: a key or button press or a
/// scroll by the user, not the agent's own tagged input. Releases and plain
/// pointer moves do not count.
pub fn counts_as_user_input(e: &UserEvent) -> bool {
    e.tag != glidepath_client_core::safety::EVENT_TAG
        && matches!(
            e.kind,
            UserEventKind::KeyDown { .. } | UserEventKind::MouseDown | UserEventKind::Scroll
        )
}

/// KBDLLHOOKSTRUCT fields to an event. `extra` is dwExtraInfo.
pub fn keyboard(wparam: u32, vk: u32, extra: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_KEYDOWN | WM_SYSKEYDOWN => UserEventKind::KeyDown {
            escape: vk == VK_ESCAPE,
        },
        WM_KEYUP | WM_SYSKEYUP => UserEventKind::KeyUp,
        _ => return None,
    };
    Some(UserEvent {
        kind,
        tag: extra as i64,
        t,
    })
}

/// MSLLHOOKSTRUCT fields to an event. `extra` is dwExtraInfo.
pub fn mouse(wparam: u32, extra: usize, t: f64) -> Option<UserEvent> {
    let kind = match wparam {
        WM_MOUSEMOVE => UserEventKind::MouseMove,
        WM_LBUTTONDOWN | WM_RBUTTONDOWN | WM_MBUTTONDOWN | WM_XBUTTONDOWN => UserEventKind::MouseDown,
        WM_LBUTTONUP | WM_RBUTTONUP | WM_MBUTTONUP | WM_XBUTTONUP => UserEventKind::MouseUp,
        WM_MOUSEWHEEL | WM_MOUSEHWHEEL => UserEventKind::Scroll,
        _ => return None,
    };
    Some(UserEvent {
        kind,
        tag: extra as i64,
        t,
    })
}

/// A "mouse move" that moves nothing: the pointer is already there. Windows
/// and virtual machines send these on their own, and three of them in a
/// quarter second would stop a task as if the user had taken the mouse.
/// `was`: where the pointer is before the event; not known: it counts.
pub fn stands_still(wparam: u32, to: (i32, i32), was: Option<(i32, i32)>) -> bool {
    wparam == WM_MOUSEMOVE && was == Some(to)
}

/// How long after a UI Automation action its keys may still arrive, and how
/// long one may take before what is injected counts as the user's again.
pub const OWN_ACT_AFTER_MS: u64 = 250;
pub const OWN_ACT_AT_MOST_MS: u64 = 3000;

/// Input that came from the agent's own UI Automation action. For classic
/// menus and some web controls Windows carries out a press by injecting keys
/// or a click, without the agent's tag: "File" was opened, and the task
/// stopped as if the user had taken over. Only injected input, and only
/// while such an action runs or just after it (`until`). A real key or
/// button is never marked as injected, so it always counts, and so does Esc.
pub fn by_own_act(injected: bool, escape: bool, now_ms: u64, until_ms: u64) -> bool {
    injected && !escape && now_ms < until_ms
}

/// The modifier keys that are down while another key goes down.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Modifiers {
    pub ctrl: bool,
    pub alt: bool,
    /// The right Alt: with Ctrl it is AltGr, which types characters.
    pub right_alt: bool,
    pub win: bool,
}

/// A key press while the user shows a task (`demo`): what kind of thing it
/// was, never which key. None for a release, a modifier by itself, and the
/// agent's own input.
pub fn shown_key(wparam: u32, vk: u32, extra: usize, held: Modifiers, t: f64) -> Option<Seen> {
    if !matches!(wparam, WM_KEYDOWN | WM_SYSKEYDOWN) || extra as i64 == EVENT_TAG {
        return None;
    }
    let types = matches!(vk,
        0x08 | 0x20..=0x28 | 0x2E // Backspace, Space, the caret keys, Delete
        | 0x30..=0x39 | 0x41..=0x5A | 0x60..=0x6F // digits, letters, the number pad
        | 0xBA..=0xC0 | 0xDB..=0xDF | 0xE1 | 0xE2 // punctuation
        | 0x15..=0x1A | 0x1C..=0x1F | 0xE5 | 0xE7 // input methods, and text sent as characters
    );
    let input = match vk {
        // Shift, Ctrl, Alt, the Windows keys and the locks: what they change comes next.
        0x10..=0x12 | 0x14 | 0x5B | 0x5C | 0x90 | 0x91 | 0xA0..=0xA5 => return None,
        _ if held.win => Input::Shortcut,
        _ if held.ctrl && held.right_alt && types => Input::Typed,
        // Select all, copy, paste, cut, redo, undo, and moving or deleting by words.
        0x08 | 0x25..=0x28 | 0x2E | 0x23 | 0x24 | 0x41 | 0x43 | 0x56 | 0x58..=0x5A if held.ctrl && !held.alt => {
            Input::Typed
        }
        _ if held.ctrl || held.alt => Input::Shortcut,
        0x0D => Input::Return,
        0x09 => Input::Leave,
        _ if types => Input::Typed,
        _ => Input::Shortcut,
    };
    Some(Seen { input, t })
}

/// A mouse button or the wheel while the user shows a task. Moves are left
/// out, and the agent's own input.
pub fn shown_mouse(wparam: u32, (x, y): (i32, i32), extra: usize, t: f64) -> Option<Seen> {
    let (x, y) = (x as f64, y as f64);
    let input = match wparam {
        _ if extra as i64 == EVENT_TAG => return None,
        WM_LBUTTONDOWN => Input::Click { x, y },
        WM_LBUTTONUP => Input::Release { x, y },
        WM_RBUTTONDOWN | WM_MBUTTONDOWN | WM_XBUTTONDOWN => Input::OtherClick { x, y },
        WM_MOUSEWHEEL | WM_MOUSEHWHEEL => Input::Scroll,
        _ => return None,
    };
    Some(Seen { input, t })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::EXTRA_INFO;
    use glidepath_client_core::safety::{Decision, InputArbiter};

    #[test]
    fn user_escape_twice_kills_and_agent_input_is_ignored() {
        let mut a = InputArbiter::new();
        let esc = |t| keyboard(WM_KEYDOWN, VK_ESCAPE, 0, t).unwrap();
        assert_eq!(a.observe(esc(0.0), true), Decision::Interrupt);
        assert_eq!(a.observe(esc(0.4), true), Decision::KillAll);
        // The agent's own Esc (tagged) never counts toward Esc twice.
        let mut a = InputArbiter::new();
        let ours = |t| keyboard(WM_KEYDOWN, VK_ESCAPE, EXTRA_INFO, t).unwrap();
        assert_eq!(a.observe(ours(0.0), true), Decision::Ignore);
        assert_eq!(a.observe(ours(0.1), true), Decision::Ignore);
        assert!(!a.kill.stopped());
    }

    #[test]
    fn focus_winevents_count_only_what_can_move_the_reported_focus() {
        assert!(focus_may_move(EVENT_SYSTEM_FOREGROUND, false));
        assert!(focus_may_move(EVENT_OBJECT_FOCUS, false));
        assert!(focus_may_move(EVENT_OBJECT_NAMECHANGE, true));
        assert!(focus_may_move(EVENT_OBJECT_STATECHANGE, true));
        assert!(!focus_may_move(EVENT_OBJECT_NAMECHANGE, false), "another app's clock");
        assert!(!focus_may_move(EVENT_OBJECT_STATECHANGE, false));
        assert!(!focus_may_move(0x800B, true), "location changes never count");
        for e in FOCUS_WINEVENTS {
            assert!(focus_may_move(e, true));
        }
    }

    #[test]
    fn window_winevents_count_whole_top_level_windows_of_other_apps_only() {
        for e in WINDOW_WINEVENTS.iter().chain([EVENT_SYSTEM_FOREGROUND].iter()) {
            assert!(window_may_change(*e, 0, 0, true, false), "{e:#x}");
        }
        assert!(
            !window_may_change(EVENT_OBJECT_LOCATIONCHANGE, -8, 0, true, false),
            "the caret moving"
        );
        assert!(
            !window_may_change(EVENT_OBJECT_LOCATIONCHANGE, -9, 0, true, false),
            "the cursor moving"
        );
        assert!(
            !window_may_change(EVENT_OBJECT_SHOW, 0, 3, true, false),
            "a child element"
        );
        assert!(
            !window_may_change(EVENT_OBJECT_SHOW, 0, 0, false, false),
            "a child window"
        );
        assert!(!window_may_change(EVENT_OBJECT_SHOW, 0, 0, true, true), "our own panel");
        assert!(
            !window_may_change(EVENT_OBJECT_FOCUS, 0, 0, true, false),
            "focus is not the window list"
        );
        assert!(
            !window_may_change(EVENT_OBJECT_NAMECHANGE, 0, 0, true, false),
            "titles are not in the list"
        );
    }

    #[test]
    fn a_failed_message_loop_stops_instead_of_spinning() {
        assert_eq!(pumped(1), Pumped::Message);
        assert_eq!(pumped(0), Pumped::Quit);
        assert_eq!(pumped(-1), Pumped::Failed, "-1 is an error, not a message");
        let mut a = InputArbiter::new();
        let d: Vec<Decision> = hooks_lost(5.0).into_iter().map(|e| a.observe(e, false)).collect();
        assert_eq!(d.last(), Some(&Decision::KillAll), "losing the hooks stops the session");
    }

    #[test]
    fn user_clicks_take_over_and_unknown_messages_are_skipped() {
        let mut a = InputArbiter::new();
        assert_eq!(
            a.observe(mouse(WM_LBUTTONDOWN, 0, 1.0).unwrap(), true),
            Decision::Interrupt
        );
        assert_eq!(
            a.observe(mouse(WM_LBUTTONDOWN, EXTRA_INFO, 1.1).unwrap(), true),
            Decision::Ignore
        );
        assert_eq!(
            keyboard(WM_SYSKEYDOWN, 0x12, 0, 0.0).unwrap().kind,
            UserEventKind::KeyDown { escape: false }
        );
        assert_eq!(mouse(WM_MOUSEHWHEEL, 0, 0.0).unwrap().kind, UserEventKind::Scroll);
        assert!(mouse(0x0999, 0, 0.0).is_none());
        assert!(keyboard(0x0999, VK_ESCAPE, 0, 0.0).is_none());
    }

    #[test]
    fn only_the_users_presses_and_scrolls_stop_a_typed_line() {
        let user = |e: Option<UserEvent>| counts_as_user_input(&e.unwrap());
        assert!(user(keyboard(WM_KEYDOWN, VK_ESCAPE, 0, 0.0)));
        assert!(user(keyboard(WM_SYSKEYDOWN, 0x12, 0, 0.0)));
        assert!(user(mouse(WM_RBUTTONDOWN, 0, 0.0)));
        assert!(user(mouse(WM_MOUSEWHEEL, 0, 0.0)));
        // The agent's own typing is tagged and never stops itself.
        assert!(!user(keyboard(WM_KEYDOWN, 0x41, EXTRA_INFO, 0.0)));
        assert!(!user(mouse(WM_LBUTTONDOWN, EXTRA_INFO, 0.0)));
        // Releases and a bumped mouse do not count.
        assert!(!user(keyboard(WM_KEYUP, 0x10, 0, 0.0)));
        assert!(!user(mouse(WM_LBUTTONUP, 0, 0.0)));
        assert!(!user(mouse(WM_MOUSEMOVE, 0, 0.0)));
    }

    #[test]
    fn a_shown_key_says_its_kind_and_never_which_one() {
        let none = Modifiers::default();
        let key = |vk, held| shown_key(WM_KEYDOWN, vk, 0, held, 1.0).map(|s| s.input);
        for vk in [0x41, 0x5A, 0x31, 0x20, 0x08, 0x2E, 0x25, 0xBA, 0x60, 0xE5, 0xE7] {
            // Equal for every one of them: nothing tells an A from a Z.
            assert_eq!(
                shown_key(WM_KEYDOWN, vk, 0, none, 1.0),
                Some(Seen {
                    input: Input::Typed,
                    t: 1.0
                }),
                "{vk:#x}"
            );
        }
        assert_eq!(key(0x0D, none), Some(Input::Return));
        assert_eq!(key(0x09, none), Some(Input::Leave));
        for vk in [VK_ESCAPE, 0x70, 0x74, 0x5D, 0x2C, 0xAD, 0xFF] {
            assert_eq!(key(vk, none), Some(Input::Shortcut), "{vk:#x}");
        }
        for vk in [0x10, 0x11, 0x12, 0x14, 0x5B, 0xA0, 0xA3, 0xA5] {
            assert_eq!(key(vk, none), None, "a modifier alone: {vk:#x}");
        }
        assert_eq!(shown_key(WM_KEYUP, 0x41, 0, none, 1.0), None);
        assert_eq!(
            shown_key(WM_KEYDOWN, 0x41, EXTRA_INFO, none, 1.0),
            None,
            "the agent's own"
        );
    }

    #[test]
    fn shortcuts_are_told_from_editing_and_from_altgr() {
        let ctrl = Modifiers {
            ctrl: true,
            ..Default::default()
        };
        let alt = Modifiers {
            alt: true,
            ..Default::default()
        };
        let altgr = Modifiers {
            ctrl: true,
            alt: true,
            right_alt: true,
            ..Default::default()
        };
        let win = Modifiers {
            win: true,
            ..Default::default()
        };
        let key = |vk, held| shown_key(WM_SYSKEYDOWN, vk, 0, held, 1.0).unwrap().input;
        for vk in [0x41, 0x43, 0x56, 0x58, 0x59, 0x5A, 0x08, 0x25] {
            assert_eq!(key(vk, ctrl), Input::Typed, "{vk:#x}");
        }
        for vk in [0x53, 0x57, 0x4E, 0x0D, 0x09, 0x74] {
            assert_eq!(key(vk, ctrl), Input::Shortcut, "{vk:#x}");
        }
        assert_eq!(key(0x51, altgr), Input::Typed, "@ on a German keyboard");
        assert_eq!(key(0x73, altgr), Input::Shortcut);
        assert_eq!(key(0x51, alt), Input::Shortcut);
        let both = Modifiers { alt: true, ..ctrl };
        assert_eq!(key(0x56, both), Input::Shortcut);
        assert_eq!(key(0x56, win), Input::Shortcut, "the clipboard history");
    }

    #[test]
    fn a_shown_click_has_its_place_and_moves_are_left_out() {
        let at = |w| shown_mouse(w, (-20, 300), 0, 2.0).map(|s| s.input);
        assert_eq!(at(WM_LBUTTONDOWN), Some(Input::Click { x: -20.0, y: 300.0 }));
        assert_eq!(at(WM_LBUTTONUP), Some(Input::Release { x: -20.0, y: 300.0 }));
        assert_eq!(at(WM_RBUTTONDOWN), Some(Input::OtherClick { x: -20.0, y: 300.0 }));
        assert_eq!(at(WM_MOUSEWHEEL), Some(Input::Scroll));
        assert_eq!(at(WM_RBUTTONUP), None);
        assert_eq!(at(WM_MOUSEMOVE), None);
        assert_eq!(shown_mouse(WM_LBUTTONDOWN, (1, 1), EXTRA_INFO, 2.0), None);
    }

    #[test]
    fn a_move_that_moves_nothing_is_not_the_user() {
        assert!(stands_still(WM_MOUSEMOVE, (5, 9), Some((5, 9))));
        assert!(!stands_still(WM_MOUSEMOVE, (6, 9), Some((5, 9))));
        assert!(!stands_still(WM_MOUSEMOVE, (5, 9), None));
        assert!(!stands_still(WM_LBUTTONDOWN, (5, 9), Some((5, 9))));
        assert!(!stands_still(WM_MOUSEWHEEL, (5, 9), Some((5, 9))));
    }
    #[test]
    fn keys_windows_injects_for_the_agents_own_press_are_not_the_user() {
        assert!(by_own_act(true, false, 100, 350));
        assert!(!by_own_act(true, false, 350, 350)); // later: another program, or the user's own tool
        assert!(!by_own_act(false, false, 100, 350)); // a real key or button always counts
        assert!(!by_own_act(true, true, 100, 350)); // and Esc always stops
        assert!(!by_own_act(true, false, 100, 0)); // no press was made
    }
}
