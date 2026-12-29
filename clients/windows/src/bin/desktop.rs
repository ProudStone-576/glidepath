#[cfg(not(windows))]
fn main() {
    eprintln!("The desktop host requires Windows.");
    std::process::exit(2);
}

#[cfg(windows)]
fn main() {
    if let Err(reason) = host::run() {
        eprintln!("{reason}");
        std::process::exit(1);
    }
}

#[cfg(windows)]
mod host {
    use glidepath_client_core::{
        Client, ClientConfig,
        demo::Demonstration,
        fakes,
        privacy::{CaptureScope, private_display},
        protocol::{BrainEvent, Mode},
        safety::{Decision, UserEvent, UserEventKind},
        transport::WsTransport,
    };
    use glidepath_windows::{CLIENT_NAME, win};
    use serde_json::{Value, json};
    use std::{
        cell::RefCell,
        io::{self, Read, Write},
        rc::Rc,
        sync::{
            Arc,
            atomic::{AtomicBool, Ordering},
            mpsc::{self, Receiver},
        },
        time::{Duration, Instant},
    };
    use windows::{
        Win32::UI::HiDpi::GetDpiForSystem,
        Win32::UI::WindowsAndMessaging::{
            IDYES, MB_DEFBUTTON2, MB_ICONWARNING, MB_SETFOREGROUND, MB_TOPMOST, MB_YESNO, MessageBoxW,
        },
        core::{HSTRING, w},
    };

    fn emit(event: Value) {
        let _ = writeln!(io::stdout().lock(), "{event}");
    }

    fn approve(message: &str) -> bool {
        let text = HSTRING::from(message);
        let before = win::launch::front_window();
        // SAFETY: both strings live until this modal call returns.
        let yes = unsafe {
            MessageBoxW(
                None,
                &text,
                w!("Glidepath · Confirm action"),
                MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST,
            ) == IDYES
        };
        if yes {
            win::launch::give_back(before);
        }
        yes
    }

    fn packet(input: &mut impl Read) -> io::Result<Vec<u8>> {
        let mut size = [0; 4];
        input.read_exact(&mut size)?;
        let n = u32::from_le_bytes(size);
        // The first packet holds the saved routines.
        if !(1..=1 << 20).contains(&n) {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut body = vec![0; n as usize];
        input.read_exact(&mut body)?;
        Ok(body)
    }

    fn listen(stop: Arc<AtomicBool>) -> Receiver<Vec<u8>> {
        let (tx, rx) = mpsc::sync_channel(128);
        std::thread::spawn(move || {
            let mut input = io::stdin().lock();
            while let Ok(data) = packet(&mut input) {
                if data[0] == 0 || tx.try_send(data).is_err() {
                    break;
                }
            }
            stop.store(true, Ordering::Release);
        });
        rx
    }

    /// The realtime model the panel chose for Live, if any.
    fn live_model(config: &Value) -> Option<&str> {
        config["live_provider"]
            .as_str()
            .map(str::trim)
            .filter(|s| !s.is_empty())
    }

    fn setup(config: &Value, stop: Arc<AtomicBool>) -> Result<Client<WsTransport>, String> {
        let mut cfg = ClientConfig::new(CLIENT_NAME);
        cfg.mode = config["mode"].as_str().and_then(Mode::parse).ok_or("Invalid mode")?;
        // The user's saved routines (the panel's settings); the brain checks each.
        cfg.routines = config["routines"].as_array().cloned();
        // It keeps their conditions, and counts how their replays went.
        cfg.learn = true;
        // The panel changes its own text and pointer speed when asked.
        cfg.look = true;
        // Its recordings end by themselves, once the user is quiet.
        cfg.hands_free = true;
        let demo = config["demo"] == true;
        let name = config["target"].as_str();
        if demo && cfg.mode != Mode::DryRun {
            return Err("Demo needs Dry-run".into());
        }
        let teach = config["teach"].is_string();
        if teach && (demo || cfg.mode != Mode::DryRun || name.is_none()) {
            return Err("Showing a task needs one app, in Dry-run".into());
        }
        if cfg.mode == Mode::Background && name.is_none() {
            return Err("Choose an app".into());
        }
        let target = name.map(win::find_target).transpose()?;
        if let Some(t) = target
            && Some(t.pid as u64) != config["pid"].as_u64()
        {
            return Err("Target instance changed. Select the app again.".into());
        }
        if cfg.mode == Mode::Drive {
            let scope = name.unwrap_or("the primary screen (all applications)");
            let model = config["model"].as_str().ok_or("Missing model")?;
            // In Live the realtime model sees the screen and hears the
            // microphone; the chosen AI plans the long jobs it hands over.
            let shares = match live_model(config) {
                Some(live) => format!("Share {scope} and your microphone with {live}, and {scope} with {model}"),
                None => format!("Share {scope} with {model}"),
            };
            cfg.drive_consent = approve(&format!(
                "Allow Drive for this session?\n\n{shares}. Glidepath can move your pointer, click and type. Live voice accepts successive requests until stopped.\n\nPress Esc twice to stop. Avoid elevated windows."
            ));
            if !cfg.drive_consent {
                return Err("Drive was declined.".into());
            }
        }
        let devices = if demo {
            fakes::backends(None).0
        } else {
            win::backends(target, cfg.mode == Mode::Background)?
        };
        if let (Some(binding), Some(name)) = (target, name) {
            let display = private_display(binding, &devices.capture.displays(), &devices.capture.windows())
                .ok_or("Target has no visible window")?;
            cfg.scope = CaptureScope::Private {
                display,
                binding,
                name: name.into(),
            };
        }
        if !demo && target.is_none() {
            // Whole screen: number the frontmost app's controls with each frame.
            cfg.screen_elements = true;
            cfg.skip_pids = win::own_processes();
        }
        if teach {
            // The user's clicks on the panel are not steps.
            cfg.skip_pids = win::own_processes();
        }
        let socket = WsTransport::connect(config["url"].as_str().ok_or("Missing planner")?, Duration::from_secs(5))?;
        let mut client = Client::new(cfg, socket, devices);
        let monitor = if demo {
            None
        } else {
            Some(win::monitor::Monitor::start()?)
        };
        if monitor.is_some() {
            // Focus WinEvents from the monitor's thread: after commands,
            // focus is read when it may have moved, not every 40 ms.
            client.set_focus_events(Box::new(win::monitor::focus_event_count));
            // A window of another app appearing, closing or moving makes a
            // frame due at once; the panel's own windows never do.
            win::monitor::ignore_windows_of(&win::own_processes());
            client.set_window_events(Box::new(win::monitor::window_event_count));
        }
        let asking = stop.clone();
        client.set_user_monitor(Box::new(move || {
            if stop.load(Ordering::Acquire) {
                return vec![
                    UserEvent {
                        kind: UserEventKind::KeyDown { escape: true },
                        tag: 0,
                        t: 0.0
                    };
                    2
                ];
            }
            monitor.as_ref().map(|m| m.drain()).unwrap_or_default()
        }));
        client.confirmation = Some(Box::new(move |request| {
            emit(json!({"state":"Waiting"}));
            let question = format!("Allow this action?\n\n{}", request.summary);
            let before = win::launch::front_window();
            let Some(yes) = win::ask::ask(&question, &asking) else {
                return approve(&question);
            };
            if yes {
                win::launch::give_back(before); // should the user have looked elsewhere meanwhile
            }
            yes
        }));
        client.observer = Some(Box::new(|line, point| {
            let verb = line.split_whitespace().next().unwrap_or("");
            emit(json!({"step":verb, "point":point}));
        }));
        // The panel's overlay shows drawings unless the user turned them off.
        if config["draw"] == true {
            client.drawer = Some(Box::new(|change| emit(json!({ "draw": change }))));
        }
        apply(&mut client, config);
        Ok(client)
    }

    /// What the user set in the panel, at the start or by asking for it in
    /// the middle of a session: how fast the pointer moves (pixels per
    /// second; null: at once) and how large text on the screen is.
    fn apply(client: &mut Client<WsTransport>, look: &Value) {
        client.set_pointer_speed(look["pointer"].as_f64());
        // SAFETY: a plain read of the system's scale.
        let screen = unsafe { GetDpiForSystem() } as f64 / 96.0;
        let size = look["text_size"].as_f64().unwrap_or(1.0).clamp(0.75, 2.5);
        client.set_text_scale(screen.max(1.0) * size);
    }

    /// How loud 50 ms of PCM16 is, 0 to 1, for the panel's level meter.
    fn loudness(pcm: &[u8]) -> f64 {
        let n = (pcm.len() / 2).max(1) as f64;
        let sum: f64 = pcm
            .chunks_exact(2)
            .map(|b| (i16::from_le_bytes([b[0], b[1]]) as f64 / 32768.0).powi(2))
            .sum();
        ((sum / n).sqrt() * 6.0).min(1.0)
    }

    fn deliver(client: &mut Client<WsTransport>, data: &[u8], seq: &mut u32) -> Result<(), String> {
        match data[0] {
            1 => client.send_text(std::str::from_utf8(&data[1..]).map_err(|e| e.to_string())?),
            4 => {
                let look: Value = serde_json::from_slice(&data[1..]).map_err(|e| e.to_string())?;
                apply(client, &look);
                Ok(())
            }
            2 if data.len() > 1 && data.len() % 2 == 1 => {
                *seq += 1;
                client.send_audio(*seq, &data[1..])
            }
            3 => client.end_audio(),
            _ => Err("Invalid voice packet".into()),
        }
    }

    /// The brain's errors that no later request in this session can get past.
    const ENDS_SESSION: [&str; 3] = ["missing_key", "dry_run_only", "bad_event"];

    fn event(e: BrainEvent, live: bool) -> Result<bool, String> {
        match e {
            BrainEvent::Label(label) => emit(json!({"state":label.label})),
            BrainEvent::Say(s) => emit(json!({"say":s.text})),
            BrainEvent::Error(e) if live && e.code.starts_with("audio") => emit(json!({"warning":e.message})),
            // A saved routine list the brain refused: none of it is loaded; the task goes on.
            BrainEvent::Error(e) if e.code == "routines_invalid" => emit(json!({"warning":e.message})),
            // The model said done and the screen did not show it: an honest
            // end of the task, not a failure of this host.
            BrainEvent::Error(e) if e.code == "unverified" => {
                // A question it answered without touching anything left nothing to confirm.
                let answered = e.receipt.as_ref().is_some_and(|r| r["verdict"] == "answered");
                if let Some(r) = e.receipt {
                    emit(json!({ "receipt": r }));
                }
                let (kind, end) = if answered {
                    ("answered", "Answered")
                } else {
                    ("unconfirmed", "Not confirmed")
                };
                emit(json!({ kind: e.message }));
                emit(json!({"state": if live { "Listening" } else { end }}));
                return Ok(!live);
            }
            BrainEvent::Error(e) => {
                if let Some(r) = e.receipt {
                    emit(json!({ "receipt": r }));
                }
                // Hands-free: a task that failed, or that the user declined to
                // confirm, is over; the conversation is not.
                if live && !ENDS_SESSION.contains(&e.code.as_str()) {
                    emit(json!({"warning": e.message}));
                    emit(json!({"state": "Listening"}));
                    return Ok(false);
                }
                return Err(e.message);
            }
            // Always before the task's own end, which can end this host.
            BrainEvent::RoutineReplayed(r) => emit(json!({ "replayed": r })),
            BrainEvent::TaskUpdated(t) if t.state == "done" => {
                if let Some(r) = t.receipt {
                    emit(json!({ "receipt": r }));
                }
                if let Some(r) = t.routine {
                    emit(json!({ "routine": r }));
                }
                emit(json!({"state": if live { "Listening" } else { "Finished" }}));
                return Ok(!live);
            }
            // Hands-free: the user took over, or said something else. That ends
            // the task, not the conversation.
            BrainEvent::TaskUpdated(t) if t.state == "stopped" && live => emit(json!({"state":"Listening"})),
            BrainEvent::TaskUpdated(t) if t.state == "stopped" => return Err("Planner stopped the task.".into()),
            _ => {}
        }
        Ok(false)
    }

    /// A demonstration nobody ends is ended.
    const SHOW_S: f64 = 300.0;
    const DONE_SHOWING: u8 = 5;

    /// The user does the task and this host watches: no frame is captured and
    /// nothing is sent before they press "Done showing". Cancel, Esc twice and
    /// the time limit forget it all.
    fn teach(
        client: &mut Client<WsTransport>,
        request: &str,
        packets: &Receiver<Vec<u8>>,
        stop: &AtomicBool,
    ) -> Result<(), String> {
        let mut d = client.demonstrate(request)?;
        // From here on: a click before the app was read first is not a step.
        let showing = win::monitor::Showing::start()?;
        emit(json!({"teach": "watching"}));
        let since = client.now();
        let mut told = 0;
        let mut tell = |d: &mut Demonstration| {
            for rule in d.kept_out.drain(..) {
                emit(json!({"rule": rule.message()}));
            }
            if d.count() != told {
                told = d.count();
                emit(json!({"shown": told}));
            }
        };
        loop {
            let user = client.poll_user()?;
            let over = client.now() - since > SHOW_S;
            if over || user == Decision::KillAll || stop.load(Ordering::Acquire) || client.stopped() {
                emit(json!({"teach": if over { "timeout" } else { "canceled" }}));
                return Ok(());
            }
            client.watch(&mut d, showing.drain(), win::monitor::now());
            tell(&mut d);
            if packets.try_iter().any(|p| p[0] == DONE_SHOWING) {
                break;
            }
            if let Some(BrainEvent::Error(e)) = client.pump(Duration::from_millis(10))? {
                return Err(e.message);
            }
        }
        drop(showing);
        client.end_demonstration(&mut d)?;
        for rule in d.kept_out.drain(..) {
            emit(json!({"rule": rule.message()}));
        }
        let asked = Instant::now();
        while asked.elapsed() < Duration::from_secs(10) {
            match client.pump(Duration::from_millis(50))? {
                Some(BrainEvent::RoutineReview(r)) => {
                    emit(json!({ "review": r }));
                    return Ok(());
                }
                Some(BrainEvent::Error(e)) => return Err(e.message),
                _ => {}
            }
        }
        Err("The planner did not answer.".into())
    }

    pub fn run() -> Result<(), String> {
        let bytes = packet(&mut io::stdin()).map_err(|e| e.to_string())?;
        let config: Value = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
        win::init()?;
        let stop = Arc::new(AtomicBool::new(false));
        let rx = listen(stop.clone());
        let mut client = setup(&config, stop.clone())?;
        if stop.load(Ordering::Acquire) {
            return Ok(());
        }
        // Live mode: one realtime model hears the microphone, watches the
        // screen and acts, all in this session (the panel chose the model).
        let live_model = live_model(&config).map(str::to_string);
        // Drive consent and the user's own Live model choice are only taken
        // from the app that started the planner: it proves itself with its token.
        let owner = if client.cfg.mode == Mode::Drive || live_model.is_some() {
            Some(
                config["owner"]
                    .as_str()
                    .filter(|s| s.len() >= 32)
                    .ok_or("Drive and Live need the matching Glidepath desktop app and host.")?,
            )
        } else {
            None
        };
        let created = client.start_with_owner(Duration::from_secs(5), owner)?;
        if let Some(request) = config["teach"].as_str() {
            if !created.routines_learn {
                return Err("This planner cannot learn from you. Update Glidepath.".into());
            }
            return teach(&mut client, request, &rx, &stop);
        }
        if !client.capture_once()? {
            return Err("No initial frame available.".into());
        }
        let live = config["live"] == true || live_model.is_some();
        let mut talk = None;
        let speaker = Rc::new(RefCell::new(None::<win::audio::Player>));
        if let Some(model) = &live_model {
            // Speech is optional (no speakers: transcripts only); the microphone is not.
            *speaker.borrow_mut() = win::audio::Player::open().ok();
            let sink = speaker.clone();
            client.voice = Some(Box::new(move |pcm: &[u8]| {
                if let Some(p) = sink.borrow_mut().as_mut() {
                    let _ = p.play(pcm);
                }
            }));
            let speaks = speaker.borrow().is_some();
            client.start_live(Some(model), speaks)?;
            talk = Some(win::audio::Recorder::start()?);
        }
        emit(json!({"ready":true}));
        let mut frame = Instant::now();
        let mut every = Duration::from_millis(650);
        let mut seq = 0;
        let (mut level, mut metered) = (0.0f64, Instant::now());
        while live || client.now() < 180.0 {
            let user = client.poll_user()?;
            // Hands-free, the user's own mouse or keys stop what the agent is
            // doing (in-flight commands are cancelled) and it goes on
            // listening; Esc twice ends it. A one-off request ends on either.
            // Also one seen in the middle of a batch, by the queue itself.
            let took_over = std::mem::take(&mut client.took_over);
            let ends = user == Decision::KillAll || (took_over && !live);
            if live && took_over {
                emit(json!({
                    "warning": "You took over, so I stopped. I am still listening.",
                    "by": client.took_over_by,
                }));
            }
            if stop.load(Ordering::Acquire) || ends || client.stopped() {
                break;
            }
            if let Some(mic) = talk.as_mut() {
                for chunk in mic.drain()? {
                    seq += 1;
                    client.send_audio(seq, &chunk)?;
                    level = level.max(loudness(&chunk));
                }
                if metered.elapsed() >= Duration::from_millis(100) {
                    emit(json!({"level": (level * 100.0).round()}));
                    (level, metered) = (0.0, Instant::now());
                }
            }
            for data in rx.try_iter().take(8) {
                // In Live the host records the microphone itself.
                match (data[0], &live_model) {
                    // Typed while talking: part of the same conversation.
                    (1, Some(_)) => {
                        client.send_live_text(std::str::from_utf8(&data[1..]).map_err(|e| e.to_string())?)?
                    }
                    (2 | 3, Some(_)) => {}
                    _ => deliver(&mut client, &data, &mut seq)?,
                }
            }
            let incoming = client.pump(Duration::from_millis(30))?;
            let incoming = match incoming {
                Some(BrainEvent::LiveState(s)) => {
                    if let Some(fps) = s.fps.filter(|f| *f > 0.0) {
                        every = Duration::from_secs_f64((1.0 / fps).max(0.25));
                    }
                    emit(json!({"live": {"on": s.on, "provider": s.provider, "error": s.error}}));
                    if !s.on {
                        return Err(s.error.unwrap_or_else(|| "Live mode ended.".into()));
                    }
                    None
                }
                Some(BrainEvent::LiveTranscript(t)) => {
                    emit(json!({"transcript": {"role": t.role, "text": t.text, "final": t.is_final}}));
                    None
                }
                Some(BrainEvent::LiveActivity(a)) => {
                    // The user started talking over the agent: its voice stops at once.
                    if a.who == "user"
                        && (a.active || a.interrupted)
                        && let Some(p) = speaker.borrow_mut().as_mut()
                    {
                        p.stop();
                    }
                    emit(json!({"activity": {"who": a.who, "active": a.active}}));
                    None
                }
                other => other,
            };
            client.labels.clear();
            client.said.clear();
            client.log.clear();
            for result in client.results.drain(..) {
                emit(json!({"ok":result.ok,"reason":result.error}));
            }
            if client.stopped() {
                break;
            }
            if let Some(e) = incoming
                && event(e, live)?
            {
                return Ok(());
            }
            if frame.elapsed() >= every || client.frame_due() {
                if !client.capture_once()? {
                    return Err("Capture target is unavailable.".into());
                }
                frame = Instant::now();
            }
        }
        if live_model.is_some() {
            let _ = client.stop_live();
        }
        client.release_input();
        emit(json!({"state":"Stopped"}));
        Ok(())
    }

    #[test]
    fn a_stopped_task_ends_a_request_but_not_a_conversation() {
        let stopped = || {
            BrainEvent::TaskUpdated(
                serde_json::from_value(json!({"task_id": "t1", "state": "stopped", "title": "open Paint"})).unwrap(),
            )
        };
        assert_eq!(event(stopped(), true), Ok(false));
        assert!(event(stopped(), false).is_err());
    }

    #[test]
    fn how_a_replay_went_ends_neither_a_request_nor_a_conversation() {
        for live in [true, false] {
            let replayed = json!({"name": "weekly report", "ok": false, "step": 2, "reason": "interface_changed"});
            let e = BrainEvent::RoutineReplayed(serde_json::from_value(replayed).unwrap());
            assert_eq!(event(e, live), Ok(false));
        }
    }

    #[test]
    fn a_failed_task_ends_a_request_but_not_a_conversation() {
        let failed = |code: &str| {
            let data = json!({"code": code, "message": "Task stopped: command failed or denied"});
            BrainEvent::Error(serde_json::from_value(data).unwrap())
        };
        for code in ["stopped", "error", "stuck", "timeout", "instant", "task"] {
            assert_eq!(event(failed(code), true), Ok(false), "{code}");
            assert!(event(failed(code), false).is_err(), "{code}");
        }
        assert!(event(failed("missing_key"), true).is_err());
    }

    #[test]
    fn loudness_runs_from_silence_to_full() {
        assert_eq!(loudness(&[0; 2400]), 0.0);
        assert_eq!(loudness(&[]), 0.0);
        let square = |a: i16| -> Vec<u8> {
            (0..1200)
                .flat_map(|i| if i % 2 == 0 { a } else { -a }.to_le_bytes())
                .collect()
        };
        assert_eq!(loudness(&square(20000)), 1.0);
        let quiet = loudness(&square(600));
        assert!(quiet > 0.05 && quiet < 0.3, "{quiet}");
    }

    #[test]
    fn rejects_bad_frames() {
        assert!(packet(&mut &[0u8; 4][..]).is_err());
        assert!(packet(&mut &[255u8; 4][..]).is_err());
        assert!(packet(&mut &[1u8, 0, 16, 0][..]).is_err(), "over 1 MiB");
        assert!(packet(&mut &[1u8, 0, 0, 0][..]).is_err());
        assert_eq!(packet(&mut &[2u8, 0, 0, 0, 1, 99][..]).unwrap(), [1, 99]);
    }
}
