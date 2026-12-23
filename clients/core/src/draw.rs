//! Drawing on the user's screen (`x-draw` in protocol/glidepath-protocol.v1.json):
//! which drawings are up, where they are in global points, and when they go.
//!
//! The brain's draw lines are parsed by `glidepath_lines` (the grammar the
//! Python brain writes, line for line: sizes, text limits, no text that asks
//! for a password). This module places them, keeps the client's limits and
//! hands [`Change`]s to the overlay. It posts no input and reads no screen.

use std::time::{Duration, Instant};

use glidepath_lines::draw::base_verb;
use glidepath_lines::{Command, Elements, Parsed, parse_line};
use serde::Serialize;
use serde_json::Value;

use crate::plan::Mapping;
use crate::privacy::{TargetBinding, WindowInfo, intersect};
use crate::protocol::AxElement;

/// At most this many drawings on screen: the oldest one not kept goes first.
pub const MAX_ON_SCREEN: usize = 24;
/// At most this many drawings that stay until they are erased (`keep`).
pub const MAX_KEPT: usize = 8;
/// A drawing that is not kept fades after this long.
pub const LIFE: Duration = Duration::from_secs(6);
/// Text past this many characters adds reading time.
const QUICK_READ: usize = 60;
const READ_PER_CHAR: Duration = Duration::from_millis(55);
/// A written answer stays at least this long, and no text longer than LONGEST.
const ANSWER_LIFE: Duration = Duration::from_secs(20);
const LONGEST: Duration = Duration::from_secs(180);
/// Ink is drawn at this pace (points per second) unless the line says.
const INK_SPEED: f64 = 700.0;
/// Radius of a step's numbered badge, in text points.
const BADGE: f64 = 14.0;
/// An outline around an element leaves this much air (points).
const AIR: f64 = 5.0;

pub const LIMIT: &str = "draw_limit: at most 8 kept drawings; erase or clear first";
pub const SECURE_FIELD: &str = "draw_secure_field: a password field is there; nothing is drawn over it";

/// One drawing as an overlay shows it, in global points.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Mark {
    /// The client's number for it: `Remove` and `Move` name it.
    pub key: u64,
    /// box, circle, ellipse, line, arrow, stroke, pen, marker, step, label,
    /// card, text or answer.
    pub shape: String,
    /// box, circle and ellipse: two opposite corners. line and arrow: both
    /// ends. stroke, pen and marker: the path. Everything else: its anchor.
    pub points: Vec<[f64; 2]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    /// Where the text goes: x, y, width, height. The overlay never writes
    /// outside it, so what was checked for password fields is what it covers.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text_area: Option<[f64; 4]>,
    /// The number on a `step` badge.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub n: Option<i64>,
    /// `#AARRGGBB`; absent: the overlay's own colour.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub color: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<i64>,
    /// Points per second for ink.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speed: Option<f64>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub straight: bool,
    /// Fades after this long; absent: stays until it is removed.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub life_ms: Option<u64>,
}

/// What an overlay does next.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Change {
    Add(Mark),
    Remove(Vec<u64>),
    Move { keys: Vec<u64>, dx: f64, dy: f64 },
}

/// A window a drawing sits on: it follows that window.
#[derive(Debug, Clone, Copy, PartialEq)]
struct Anchor {
    owner: TargetBinding,
    rect: [f64; 4],
}

struct Placed {
    mark: Mark,
    id: Option<String>,
    until: Option<Instant>,
    /// The shape without its text.
    shape: [f64; 4],
    anchor: Option<Anchor>,
}

/// The names of drawings something happened to (`draw.event` ids; unnamed
/// ones count, but have no name to send).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Touched {
    pub count: usize,
    pub ids: Vec<String>,
}

impl Touched {
    fn add(&mut self, p: &Placed) {
        self.count += 1;
        self.ids.extend(p.id.clone());
    }
}

/// The drawings on screen.
#[derive(Default)]
pub struct Board {
    next: u64,
    placed: Vec<Placed>,
}

/// Does this line draw? (`box`, `el_box` forms, `erase`, `clear` ...)
pub fn is_draw_line(line: &str) -> bool {
    let word: String = line
        .trim_start()
        .chars()
        .take_while(|c| c.is_ascii_alphabetic())
        .collect();
    glidepath_lines::draw::is_draw_verb(&word)
}

/// Parse a draw line against the frame and the element table it was planned on.
pub fn parse(line: &str, frame: [u32; 2], table: &str, elements: &[AxElement]) -> Result<Command, String> {
    let known = Elements {
        table: Value::from(table),
        items: elements
            .iter()
            .filter_map(|e| Some((i64::from(e.n?), serde_json::to_value(e).ok()?)))
            .collect(),
    };
    let (w, h) = (i64::from(frame[0]), i64::from(frame[1]));
    match parse_line(line, Some(w), Some(h), 0, Some(&known), true) {
        Some(Parsed::Command(c)) => Ok(c),
        Some(Parsed::Rejected(r)) => Err(format!("bad_command: {}", r.reason)),
        None => Err("bad_command: not a drawing".into()),
    }
}

/// An answer that names no place on the screen.
pub fn floats(cmd: &Command) -> bool {
    cmd.verb == "answer" && !cmd.args.contains_key("x") && !cmd.args.contains_key("element")
}

/// `#rrggbb`, `#rrggbbaa` or a name, as `#AARRGGBB`.
fn argb(color: &str) -> String {
    let named = match color {
        "red" => "ff3b30",
        "orange" => "ff9500",
        "yellow" => "ffcc00",
        "green" => "34c759",
        "mint" => "00c7be",
        "teal" => "30b0c7",
        "cyan" => "32ade6",
        "blue" => "007aff",
        "indigo" => "5856d6",
        "purple" => "af52de",
        "pink" => "ff2d55",
        "brown" => "a2845e",
        "gray" => "8e8e93",
        "white" => "ffffff",
        "black" => "000000",
        hex => hex.trim_start_matches('#'),
    };
    // The parser let only 6 or 8 hex digits through.
    match named.len() {
        8 => format!("#{}{}", &named[6..], &named[..6]),
        _ => format!("#ff{named}"),
    }
}

fn bounds_of(points: &[[f64; 2]]) -> [f64; 4] {
    let axis = |i: usize| {
        points
            .iter()
            .fold((f64::MAX, f64::MIN), |(lo, hi), p| (lo.min(p[i]), hi.max(p[i])))
    };
    let ((x0, x1), (y0, y1)) = (axis(0), axis(1));
    // A lone anchor still covers its point.
    [x0, y0, (x1 - x0).max(1.0), (y1 - y0).max(1.0)]
}

fn union(a: [f64; 4], b: [f64; 4]) -> [f64; 4] {
    let (x, y) = (a[0].min(b[0]), a[1].min(b[1]));
    let (right, bottom) = ((a[0] + a[2]).max(b[0] + b[2]), (a[1] + a[3]).max(b[1] + b[3]));
    [x, y, right - x, bottom - y]
}

/// Room for a text in text points, on the generous side: the overlay measures
/// the real glyphs and stays inside.
fn text_size(shape: &str, text: &str) -> [f64; 2] {
    let columns = |line: &str| line.chars().map(|c| if c >= '\u{1100}' { 2 } else { 1 }).sum::<usize>();
    let (wrap, line_height, pad) = match shape {
        "answer" if columns(text) > 1500 => (84, 21.0, [40.0, 40.0]),
        "answer" => (60, 21.0, [40.0, 40.0]),
        "card" | "text" => (44, 20.0, [30.0, 26.0]),
        _ => (48, 19.0, [22.0, 14.0]),
    };
    let widest = text.lines().map(columns).max().unwrap_or(0).clamp(2, wrap);
    // A little over a full line of slack for every few lines broken at words.
    let lines: usize = text.lines().map(|l| (columns(l) * 9).div_ceil(wrap * 8).max(1)).sum();
    [widest as f64 * 8.4 + pad[0], lines.max(1) as f64 * line_height + pad[1]]
}

/// Move an area inside another (its top left corner wins when it is larger).
fn keep_inside(area: [f64; 4], region: [f64; 4]) -> [f64; 4] {
    let (w, h) = (area[2].min(region[2]), area[3].min(region[3]));
    let x = area[0].min(region[0] + region[2] - w).max(region[0]);
    let y = area[1].min(region[1] + region[3] - h).max(region[1]);
    [x, y, w, h]
}

/// Where a drawing's text goes. `corner` places an answer without a place.
fn text_area(cmd: &Command, verb: &str, points: &[[f64; 2]], text: &str, scene: &Scene, corner: usize) -> [f64; 4] {
    let (region, s) = (scene.map.region, scene.text_scale);
    let [w, h] = text_size(verb, text).map(|v| v * s);
    let gap = 5.0 * s;
    let beside = |top: f64, bottom: f64, above_first: bool| {
        let (above, below) = (top - gap - h, bottom + gap);
        match above_first {
            true if above >= region[1] => above,
            false if below + h > region[1] + region[3] && above >= region[1] => above,
            _ => below,
        }
    };
    let (x, y) = match (verb, points) {
        // An answer without a place: bottom right, top right, then the left.
        (_, []) => {
            let edge = 24.0 * s;
            let x = match corner {
                0 | 1 => region[0] + region[2] - w - edge,
                _ => region[0] + edge,
            };
            let y = match corner {
                0 | 2 => region[1] + region[3] - h - edge * 2.5,
                _ => region[1] + edge,
            };
            (x, y)
        }
        ("box" | "highlight" | "circle" | "ellipse", _) => {
            let b = bounds_of(points);
            (b[0], beside(b[1], b[1] + b[3], true))
        }
        ("arrow", [tail, tip, ..]) => (tail[0] - w / 2.0, beside(tail[1], tail[1], tail[1] < tip[1])),
        ("step", [p, ..]) => (p[0] + (BADGE + 5.0) * s, p[1] - h / 2.0),
        (_, [p, ..]) => match element_rect(cmd, &scene.map) {
            Some([left, top, _, bottom]) => (left, beside(top, bottom, false)),
            None => (p[0], p[1]),
        },
    };
    keep_inside([x, y, w, h], region)
}

fn length(points: &[[f64; 2]]) -> f64 {
    points
        .windows(2)
        .map(|p| (p[1][0] - p[0][0]).hypot(p[1][1] - p[0][1]))
        .sum()
}

/// The element a line names, in global points: left, top, right, bottom.
fn element_rect(cmd: &Command, map: &Mapping) -> Option<[f64; 4]> {
    let el = cmd.args.get("element")?;
    let side = |k: &str| el.get(k).and_then(Value::as_f64).unwrap_or(0.0);
    let (sx, sy) = (map.region[2] / map.frame[0] as f64, map.region[3] / map.frame[1] as f64);
    let (x, y) = (map.region[0] + side("x") * sx, map.region[1] + side("y") * sy);
    Some([x, y, x + side("w") * sx, y + side("h") * sy])
}

/// Where a line's drawing goes, in global points.
fn place(cmd: &Command, map: &Mapping) -> Vec<[f64; 2]> {
    let (sx, sy) = (map.region[2] / map.frame[0] as f64, map.region[3] / map.frame[1] as f64);
    let edge = |x: f64, y: f64| [map.region[0] + x * sx, map.region[1] + y * sy];
    let at = |x: i64, y: i64| edge(x as f64 + 0.5, y as f64 + 0.5);
    let corners = |x: f64, y: f64, w: f64, h: f64| vec![edge(x, y), edge(x + w, y + h)];
    let verb = base_verb(&cmd.verb);
    if let Some([left, top, right, bottom]) = element_rect(cmd, map) {
        let around = |rx: f64, ry: f64| {
            let (cx, cy) = ((left + right) / 2.0, (top + bottom) / 2.0);
            vec![[cx - rx, cy - ry], [cx + rx, cy + ry]]
        };
        return match verb {
            "box" | "highlight" => vec![[left - AIR, top - AIR], [right + AIR, bottom + AIR]],
            // An oval that holds the whole element: a circle around a wide
            // field would cover half the window.
            "circle" | "ellipse" => around(
                (right - left) / 2.0 * 1.2 + AIR * 1.6,
                (bottom - top) / 2.0 * 1.35 + AIR * 1.6,
            ),
            "arrow" => {
                // From the roomier side, so it stays inside the screen.
                let (cx, cy) = ((left + right) / 2.0, (top + bottom) / 2.0);
                let middle = [map.region[0] + map.region[2] / 2.0, map.region[1] + map.region[3] / 2.0];
                let (dx, dy) = (
                    if cx < middle[0] { 1.0 } else { -1.0 },
                    if cy < middle[1] { 1.0 } else { -1.0 },
                );
                let tip = [cx, if dy > 0.0 { bottom + AIR } else { top - AIR }];
                vec![[cx + dx * 110.0, tip[1] + dy * 80.0], tip]
            }
            _ => vec![[left, top]],
        };
    }
    let n = |k: &str| cmd.int(k);
    match verb {
        "box" | "highlight" | "ellipse" | "erase" if cmd.args.contains_key("w") => {
            corners(n("x") as f64, n("y") as f64, n("w") as f64, n("h") as f64)
        }
        "circle" => {
            let (x, y, r) = (n("x") as f64 + 0.5, n("y") as f64 + 0.5, n("r") as f64);
            corners(x - r, y - r, 2.0 * r, 2.0 * r)
        }
        "line" | "arrow" => vec![at(n("x1"), n("y1")), at(n("x2"), n("y2"))],
        "stroke" => pairs(cmd, "pts").iter().map(|p| at(p[0], p[1])).collect(),
        "pen" | "marker" => {
            let mut p = [n("x"), n("y")];
            let mut path = vec![at(p[0], p[1])];
            for m in pairs(cmd, "moves") {
                p = [p[0] + m[0], p[1] + m[1]];
                path.push(at(p[0], p[1]));
            }
            path
        }
        _ if cmd.args.contains_key("x") => vec![at(n("x"), n("y"))],
        _ => vec![], // an answer without a place
    }
}

fn pairs(cmd: &Command, key: &str) -> Vec<[i64; 2]> {
    let all = cmd.args.get(key).and_then(Value::as_array);
    all.into_iter()
        .flatten()
        .filter_map(|p| Some([p.get(0)?.as_i64()?, p.get(1)?.as_i64()?]))
        .collect()
}

/// The window on top at a point, as an anchor: `skip` are the client's own.
fn anchor_at(windows: &[WindowInfo], x: f64, y: f64, skip: &[u32]) -> Option<Anchor> {
    windows
        .iter()
        .filter(|w| w.on_screen && !skip.contains(&w.owner.pid))
        .find(|w| intersect(w.rect, [x, y, 1.0, 1.0]).is_some())
        .map(|w| Anchor {
            owner: w.owner,
            rect: w.rect,
        })
}

/// How far an anchor's window moved: None when it is gone, hidden or resized
/// (what the drawing pointed at is then somewhere else inside it).
fn moved(anchor: &Anchor, windows: &[WindowInfo]) -> Option<(f64, f64)> {
    let same = |w: &&WindowInfo| {
        w.on_screen && w.owner == anchor.owner && w.rect[2] == anchor.rect[2] && w.rect[3] == anchor.rect[3]
    };
    let mut candidates = windows.iter().filter(same);
    let first = candidates.next()?;
    let exact = std::iter::once(first).chain(candidates).find(|w| w.rect == anchor.rect);
    let w = exact.unwrap_or(first);
    Some((w.rect[0] - anchor.rect[0], w.rect[1] - anchor.rect[1]))
}

/// The frame a line was planned on, and the screen now.
pub struct Scene<'a> {
    pub map: Mapping,
    /// The windows when that frame was captured, and now.
    pub then: &'a [WindowInfo],
    pub now: &'a [WindowInfo],
    pub skip: &'a [u32],
    /// Global points per text point (Windows works in physical pixels),
    /// times the user's own text size.
    pub text_scale: f64,
}

/// A drawing worked out but not on the board yet, so the caller can check
/// what is under it first.
pub struct Draft {
    placed: Placed,
}

impl Draft {
    /// The areas it covers, in global points: its shape and its text.
    pub fn covers(&self) -> impl Iterator<Item = [f64; 4]> {
        std::iter::once(self.placed.shape).chain(self.placed.mark.text_area)
    }
    /// The app whose window it is drawn on.
    pub fn on(&self) -> Option<TargetBinding> {
        self.placed.anchor.map(|a| a.owner)
    }
}

impl Placed {
    fn bounds(&self) -> [f64; 4] {
        self.mark.text_area.map_or(self.shape, |t| union(self.shape, t))
    }
    fn shift(&mut self, dx: f64, dy: f64) {
        let rects = [Some(&mut self.shape), self.mark.text_area.as_mut()];
        for r in rects.into_iter().flatten() {
            r[0] += dx;
            r[1] += dy;
        }
        for p in &mut self.mark.points {
            p[0] += dx;
            p[1] += dy;
        }
        if let Some(a) = &mut self.anchor {
            a.rect[0] += dx;
            a.rect[1] += dy;
        }
    }
}

impl Board {
    pub fn is_empty(&self) -> bool {
        self.placed.is_empty()
    }

    pub fn len(&self) -> usize {
        self.placed.len()
    }

    /// Forget drawings whose time is over (the overlay fades them itself).
    pub fn expire(&mut self, now: Instant) {
        self.placed.retain(|p| p.until.is_none_or(|t| t > now));
    }

    /// Take every drawing off.
    pub fn clear(&mut self) -> Option<(Change, Touched)> {
        self.take(|_| true)
    }

    fn take(&mut self, gone: impl Fn(&Placed) -> bool) -> Option<(Change, Touched)> {
        let mut keys = Vec::new();
        let mut touched = Touched::default();
        self.placed.retain(|p| {
            if !gone(p) {
                return true;
            }
            keys.push(p.mark.key);
            touched.add(p);
            false
        });
        (!keys.is_empty()).then_some((Change::Remove(keys), touched))
    }

    /// `erase @id`, `erase X Y W H` or `clear`; None for a line that draws.
    pub fn erase(&mut self, cmd: &Command, map: &Mapping, now: Instant) -> Option<Vec<Change>> {
        self.expire(now);
        let gone = match cmd.verb.as_str() {
            "clear" => self.clear(),
            "erase" => match cmd.args.get("id").and_then(Value::as_str) {
                Some(id) => self.take(|p| p.id.as_deref() == Some(id)),
                None => {
                    let area = bounds_of(&place(cmd, map));
                    self.take(|p| intersect(p.bounds(), area).is_some())
                }
            },
            _ => return None,
        };
        Some(gone.map(|(c, _)| c).into_iter().collect())
    }

    /// Work out where a drawing goes. A window that moved since the frame
    /// takes the drawing along; one that closed or changed size makes the
    /// line stale. `corner` (0-3): where an answer without a place goes.
    pub fn draft(&self, cmd: &Command, scene: &Scene, corner: usize, now: Instant) -> Result<Draft, String> {
        let verb = base_verb(&cmd.verb);
        let mut points = place(cmd, &scene.map);
        let (mut anchor, mut shift) = (None, (0.0, 0.0));
        if !points.is_empty() {
            let b = bounds_of(&points);
            let (cx, cy) = (b[0] + b[2] / 2.0, b[1] + b[3] / 2.0);
            // An arrow belongs to the window its tip is on.
            let [ax, ay] = if verb == "arrow" { points[1] } else { [cx, cy] };
            anchor = anchor_at(scene.then, ax, ay, scene.skip);
            if let Some(a) = &anchor {
                shift = moved(a, scene.now).ok_or("stale_target")?;
            }
        }
        let word = |k: &str| cmd.args.get(k).and_then(Value::as_str);
        let flag = |k: &str| cmd.args.get(k).and_then(Value::as_bool).unwrap_or(false);
        let text = word("text").or(word("label")).map(str::to_string);
        let ink = matches!(verb, "stroke" | "pen" | "marker");
        let speed = ink.then(|| cmd.args.get("speed").and_then(Value::as_f64).unwrap_or(INK_SPEED));
        let life = (!flag("keep")).then(|| {
            let chars = text.as_ref().map_or(0, |t| t.chars().count());
            let reading = READ_PER_CHAR * chars.saturating_sub(QUICK_READ) as u32;
            let least = if verb == "answer" { ANSWER_LIFE } else { LIFE };
            let drawing = speed.map_or(0.0, |s| length(&points) / s);
            (least + reading + Duration::from_secs_f64(drawing)).min(LONGEST)
        });
        let area = text.as_ref().map(|t| text_area(cmd, verb, &points, t, scene, corner));
        let writes = matches!(verb, "label" | "card" | "text" | "answer");
        if let (true, Some([x, y, ..])) = (writes, area) {
            points = vec![[x, y]]; // where the text starts, once it fits the screen
        }
        let mut shape = bounds_of(&points);
        if verb == "step" {
            let r = BADGE * scene.text_scale;
            shape = [points[0][0] - r, points[0][1] - r, 2.0 * r, 2.0 * r];
        }
        let mut draft = Draft {
            placed: Placed {
                mark: Mark {
                    key: 0, // numbered when it goes up
                    shape: if verb == "highlight" { "box" } else { verb }.to_string(),
                    points,
                    text,
                    text_area: area,
                    n: cmd.args.get("n").and_then(Value::as_i64),
                    color: word("color").map(argb),
                    width: cmd.args.get("width").and_then(Value::as_i64),
                    speed,
                    straight: flag("straight"),
                    life_ms: life.map(|d| d.as_millis() as u64),
                },
                id: word("id").map(str::to_string),
                until: life.map(|d| now + d),
                shape,
                anchor,
            },
        };
        draft.placed.shift(shift.0, shift.1);
        Ok(draft)
    }

    /// Put a drawing up: what the overlay takes off first, then the new one.
    pub fn add(&mut self, draft: Draft, now: Instant) -> Result<Vec<Change>, String> {
        self.expire(now);
        let mut new = draft.placed;
        let answer = new.mark.shape == "answer";
        // The same name draws it again in its new place; one written answer at a time.
        let replaced = |p: &Placed| (new.id.is_some() && p.id == new.id) || (answer && p.mark.shape == "answer");
        let kept = self.placed.iter().filter(|p| p.until.is_none() && !replaced(p)).count();
        if new.until.is_none() && kept >= MAX_KEPT {
            return Err(LIMIT.into());
        }
        let mut changes: Vec<Change> = self.take(replaced).map(|(c, _)| c).into_iter().collect();
        while self.placed.len() >= MAX_ON_SCREEN {
            // At most MAX_KEPT are kept, so one that fades is always there.
            let Some(i) = self.placed.iter().position(|p| p.until.is_some()) else {
                return Err(LIMIT.into());
            };
            changes.push(Change::Remove(vec![self.placed.remove(i).mark.key]));
        }
        self.next += 1;
        new.mark.key = self.next;
        changes.push(Change::Add(new.mark.clone()));
        self.placed.push(new);
        Ok(changes)
    }

    /// Follow the windows drawings sit on. Returns the overlay's changes, the
    /// drawings that moved, and those taken off because their window closed,
    /// was hidden or changed size.
    pub fn follow(&mut self, windows: &[WindowInfo], now: Instant) -> (Vec<Change>, Touched, Touched) {
        self.expire(now);
        let mut changes: Vec<Change> = Vec::new();
        let mut shifted = Touched::default();
        for p in &mut self.placed {
            let Some(a) = p.anchor.as_ref() else { continue };
            let Some((dx, dy)) = moved(a, windows) else { continue };
            if (dx, dy) == (0.0, 0.0) {
                continue;
            }
            p.shift(dx, dy);
            shifted.add(p);
            let key = p.mark.key;
            match changes.last_mut() {
                Some(Change::Move { keys, dx: x, dy: y }) if (*x, *y) == (dx, dy) => keys.push(key),
                _ => changes.push(Change::Move {
                    keys: vec![key],
                    dx,
                    dy,
                }),
            }
        }
        let gone = self.take(|p| p.anchor.as_ref().is_some_and(|a| moved(a, windows).is_none()));
        let lost = gone.map_or_else(Touched::default, |(c, t)| {
            changes.push(c);
            t
        });
        (changes, shifted, lost)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const MAP: Mapping = Mapping {
        region: [100.0, 50.0, 640.0, 400.0],
        frame: [1280, 800],
    };
    const APP: TargetBinding = TargetBinding { pid: 7, start_time: 1 };

    fn window(rect: [f64; 4]) -> WindowInfo {
        WindowInfo {
            owner: APP,
            rect,
            on_screen: true,
        }
    }

    fn el(n: u32, x: i64, y: i64, w: i64, h: i64) -> AxElement {
        serde_json::from_value(serde_json::json!({
            "n": n, "role": "button", "title": "Send", "x": x, "y": y, "w": w, "h": h
        }))
        .unwrap()
    }

    fn cmd(line: &str) -> Command {
        parse(line, MAP.frame, "t1", &[el(3, 200, 100, 80, 40)]).unwrap()
    }

    fn put(b: &mut Board, line: &str, now: Instant) -> Result<Vec<Change>, String> {
        let c = cmd(line);
        if let Some(changes) = b.erase(&c, &MAP, now) {
            return Ok(changes);
        }
        let scene = Scene {
            map: MAP,
            then: &[],
            now: &[],
            skip: &[],
            text_scale: 1.0,
        };
        b.add(b.draft(&c, &scene, 0, now)?, now)
    }

    fn mark(changes: &[Change]) -> Mark {
        match changes.last() {
            Some(Change::Add(m)) => m.clone(),
            other => panic!("{other:?}"),
        }
    }

    #[test]
    fn draw_lines_are_told_from_the_rest() {
        for line in [
            "box 1 2 3 4",
            "circle 1 2 3",
            "clear",
            " answer \"hi\"",
            "erase @a",
            "step 1 2 3",
        ] {
            assert!(is_draw_line(line), "{line}");
        }
        for line in ["click 1 2", "boxes 1 2", "say \"circle\"", "point 1 2", ""] {
            assert!(!is_draw_line(line), "{line}");
        }
    }

    #[test]
    fn shapes_land_where_the_frame_shows_them() {
        let (mut b, now) = (Board::default(), Instant::now());
        // The frame has two pixels per point here.
        let m = mark(&put(&mut b, "box 200 100 80 40 \"Send\" color=red", now).unwrap());
        assert_eq!(m.points, [[200.0, 100.0], [240.0, 120.0]]);
        assert_eq!(
            (m.text.as_deref(), m.color.as_deref()),
            (Some("Send"), Some("#ffff3b30"))
        );
        assert_eq!(m.life_ms, Some(6000));
        let m = mark(&put(&mut b, "highlight 0 0 1280 800 keep", now).unwrap());
        assert_eq!((m.shape.as_str(), m.life_ms), ("box", None));
        assert_eq!(m.points, [[100.0, 50.0], [740.0, 450.0]], "to the frame's very edge");
        let m = mark(&put(&mut b, "circle 200 100 20", now).unwrap());
        assert_eq!(m.points, [[190.25, 90.25], [210.25, 110.25]]);
        let m = mark(&put(&mut b, "pen 0 0 20 0 0 40 width=3 speed=slow", now).unwrap());
        assert_eq!(m.points, [[100.25, 50.25], [110.25, 50.25], [110.25, 70.25]]);
        assert_eq!((m.width, m.speed), (Some(3), Some(300.0)));
        assert_eq!(m.life_ms, Some(6100), "the time it takes to draw comes on top");
        let m = mark(&put(&mut b, "step 2 10 10 \"Next\"", now).unwrap());
        assert_eq!((m.n, m.points.len()), (Some(2), 1));
        let m = mark(&put(&mut b, "label 10 10 \"x\" color=#11223380", now).unwrap());
        assert_eq!(m.color.as_deref(), Some("#80112233"));
    }

    #[test]
    fn elements_are_outlined_with_some_air() {
        let (mut b, now) = (Board::default(), Instant::now());
        let m = mark(&put(&mut b, "box #3", now).unwrap());
        assert_eq!(m.points, [[195.0, 95.0], [245.0, 125.0]]);
        let m = mark(&put(&mut b, "circle #3", now).unwrap());
        let [a, z] = [m.points[0], m.points[1]];
        assert!(a[0] < 200.0 && a[1] < 100.0 && z[0] > 240.0 && z[1] > 120.0, "{m:?}");
        let m = mark(&put(&mut b, "arrow #3 \"here\"", now).unwrap());
        assert_eq!(m.points[1], [220.0, 125.0], "the tip touches the element");
        assert!(
            parse("box #9", MAP.frame, "t1", &[])
                .unwrap_err()
                .contains("no element #9")
        );
    }

    #[test]
    fn text_finds_room_beside_what_it_names_and_inside_the_screen() {
        let region = MAP.region;
        let inside = |a: [f64; 4]| {
            a[0] >= region[0]
                && a[1] >= region[1]
                && a[0] + a[2] <= region[0] + region[2]
                && a[1] + a[3] <= region[1] + region[3]
        };
        let (mut b, now) = (Board::default(), Instant::now());
        let mut area = |line: &str| {
            let m = mark(&put(&mut b, line, now).unwrap());
            let a = m.text_area.unwrap();
            assert!(inside(a), "{line}: {a:?}");
            a
        };
        // The element spans y 100..120 on screen.
        assert!(area("label #3 \"Press this\"")[1] >= 120.0, "below the element");
        let a = area("box #3 \"Send\"");
        assert!(a[1] + a[3] <= 95.0, "above the outline: {a:?}");
        assert!(area("box 0 0 200 100 \"Top\"")[1] >= 100.0, "no room above: below");
        for line in [
            "card 1279 799 \"In the last corner\"",
            "step 3 1270 5 \"At the edge\"",
            "arrow 2 2 300 300 \"from here\"",
            "answer \"No place given\"",
        ] {
            area(line);
        }
        let long = area(&format!("answer \"{}\"", "word ".repeat(700)));
        assert_eq!(long[3], region[3], "as tall as the screen at most");
        // Wide scripts take the room of two letters.
        let (latin, cjk) = (
            text_size("label", "abcdefgh")[0],
            text_size(
                "label",
                "\u{4f60}\u{597d}\u{4f60}\u{597d}\u{4f60}\u{597d}\u{4f60}\u{597d}",
            )[0],
        );
        assert!(cjk > latin + 50.0, "{latin} {cjk}");
    }

    #[test]
    fn an_answer_without_a_place_can_take_any_corner() {
        let (b, now) = (Board::default(), Instant::now());
        let scene = Scene {
            map: MAP,
            then: &[],
            now: &[],
            skip: &[],
            text_scale: 1.0,
        };
        let at = |corner| {
            let d = b.draft(&cmd("answer \"Hi\""), &scene, corner, now).unwrap();
            let [x, y, ..] = d.covers().last().unwrap();
            (x > 400.0, y > 250.0)
        };
        assert_eq!(
            [at(0), at(1), at(2), at(3)],
            [(true, true), (true, false), (false, true), (false, false)]
        );
    }

    #[test]
    fn text_stays_long_enough_to_read() {
        let (mut b, now) = (Board::default(), Instant::now());
        let life = |b: &mut Board, line: &str| mark(&put(b, line, now).unwrap()).life_ms.unwrap();
        assert_eq!(life(&mut b, "card 10 10 \"Short\""), 6_000);
        assert_eq!(life(&mut b, &format!("card 10 10 \"{}\"", "a".repeat(260))), 17_000);
        assert_eq!(life(&mut b, "answer \"Yes.\""), 20_000);
        assert_eq!(life(&mut b, &format!("answer \"{}\"", "b".repeat(3900))), 180_000);
    }

    #[test]
    fn a_line_that_asks_for_a_password_is_never_drawn() {
        for line in [
            "card 10 10 \"Enter your password here\"",
            "label 5 5 \"Type the security code\"",
        ] {
            assert!(
                parse(line, MAP.frame, "t1", &[]).unwrap_err().contains("never asks"),
                "{line}"
            );
        }
    }

    #[test]
    fn the_same_name_replaces_and_one_answer_shows_at_a_time() {
        let (mut b, now) = (Board::default(), Instant::now());
        let first = mark(&put(&mut b, "box 0 0 10 10 @a keep", now).unwrap());
        let again = put(&mut b, "box 50 50 10 10 @a keep", now).unwrap();
        assert_eq!(again[0], Change::Remove(vec![first.key]));
        assert_eq!(b.len(), 1);
        let answer = mark(&put(&mut b, "answer \"one\"", now).unwrap());
        assert_eq!(
            put(&mut b, "answer \"two\"", now).unwrap()[0],
            Change::Remove(vec![answer.key])
        );
        assert_eq!(b.len(), 2);
        assert_eq!(put(&mut b, "erase @a", now).unwrap(), [Change::Remove(vec![2])]);
        assert_eq!(put(&mut b, "erase @a", now).unwrap(), [], "nothing left by that name");
        assert_eq!(put(&mut b, "clear", now).unwrap(), [Change::Remove(vec![4])]);
        assert!(b.is_empty());
    }

    #[test]
    fn an_area_is_erased_by_what_it_touches() {
        let (mut b, now) = (Board::default(), Instant::now());
        put(&mut b, "box 0 0 40 40", now).unwrap();
        put(&mut b, "box 600 600 40 40", now).unwrap();
        assert_eq!(
            put(&mut b, "erase 20 20 40 40", now).unwrap(),
            [Change::Remove(vec![1])]
        );
        assert_eq!(b.len(), 1);
    }

    #[test]
    fn the_limits_hold_and_the_oldest_one_that_fades_goes_first() {
        let (mut b, now) = (Board::default(), Instant::now());
        for _ in 0..MAX_KEPT {
            put(&mut b, "box 0 0 10 10 keep", now).unwrap();
        }
        assert_eq!(put(&mut b, "box 0 0 10 10 keep", now).unwrap_err(), LIMIT);
        for _ in MAX_KEPT..MAX_ON_SCREEN {
            put(&mut b, "circle 50 50 5", now).unwrap();
        }
        let over = put(&mut b, "circle 60 60 5", now).unwrap();
        assert_eq!(over[0], Change::Remove(vec![MAX_KEPT as u64 + 1]));
        assert_eq!(b.len(), MAX_ON_SCREEN);
        // Six seconds on, only the kept ones are left.
        b.expire(now + LIFE);
        assert_eq!(b.len(), MAX_KEPT);
    }

    #[test]
    fn drawings_follow_their_window_and_go_with_it() {
        let (mut b, now) = (Board::default(), Instant::now());
        let at = |x: f64, y: f64| [window([x, y, 300.0, 200.0])];
        // Drawn from a frame in which the window was 10 points further left.
        let (then, moved_since) = (at(150.0, 60.0), at(160.0, 60.0));
        let scene = Scene {
            map: MAP,
            then: &then,
            now: &moved_since,
            skip: &[],
            text_scale: 1.0,
        };
        let d = b.draft(&cmd("box 200 100 80 40 @send keep"), &scene, 0, now).unwrap();
        assert_eq!(d.covers().collect::<Vec<_>>(), [[210.0, 100.0, 40.0, 20.0]]);
        assert_eq!(d.on(), Some(APP));
        b.add(d, now).unwrap();
        assert_eq!(
            b.follow(&moved_since, now),
            (vec![], Touched::default(), Touched::default())
        );
        let (changes, shifted, lost) = b.follow(&at(165.0, 90.0), now);
        assert_eq!(
            changes,
            [Change::Move {
                keys: vec![1],
                dx: 5.0,
                dy: 30.0
            }]
        );
        assert_eq!((shifted.ids, lost.count), (vec!["send".to_string()], 0));
        // Resized: what it pointed at is somewhere else now.
        let (changes, _, lost) = b.follow(&[window([165.0, 90.0, 500.0, 200.0])], now);
        assert_eq!((changes, lost.count), (vec![Change::Remove(vec![1])], 1));
        // A window that closed since the frame: nothing to draw on.
        let gone = Scene {
            map: MAP,
            then: &then,
            now: &[],
            skip: &[],
            text_scale: 1.0,
        };
        assert_eq!(
            b.draft(&cmd("box 200 100 80 40"), &gone, 0, now).err().as_deref(),
            Some("stale_target")
        );
    }
}
