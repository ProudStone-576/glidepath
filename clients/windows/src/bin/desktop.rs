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
        Client, ClientConfig, fakes,
        privacy::{CaptureScope, private_display},
        protocol::{BrainEvent, Mode},
        safety::{Decision, UserEvent, UserEventKind},
        transport::WsTransport,
    };
    use glidepath_windows::{CLIENT_NAME, win};
    use serde_json::{Value, json};
    use std::{
        io::{self, Read, Write},
        sync::{
            Arc,
            atomic::{AtomicBool, Ordering},
            mpsc::{self, Receiver},
        },
        time::{Duration, Instant},
    };
    use windows::{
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
        // SAFETY: both strings live until this modal call returns.
        unsafe {
            MessageBoxW(
                None,
                &text,
                w!("Glidepath · Confirm action"),
                MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING | MB_SETFOREGROUND | MB_TOPMOST,
            ) == IDYES
        }
    }

    fn packet(input: &mut impl Read) -> io::Result<Vec<u8>> {
        let mut size = [0; 4];
        input.read_exact(&mut size)?;
        let n = u32::from_le_bytes(size);
        if !(1..=65536).contains(&n) {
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

    fn setup(config: &Value, stop: Arc<AtomicBool>) -> Result<Client<WsTransport>, String> {
        let mut cfg = ClientConfig::new(CLIENT_NAME);
        cfg.mode = config["mode"].as_str().and_then(Mode::parse).ok_or("Invalid mode")?;
        let demo = config["demo"] == true;
        let name = config["target"].as_str();
        if demo && cfg.mode != Mode::DryRun {
            return Err("Demo needs Dry-run".into());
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
            cfg.drive_consent = approve(&format!(
                "Allow Drive for this session?\n\nShare {scope} with {model}. Glidepath can move your pointer, click and type. Live voice accepts successive requests until stopped.\n\nPress Esc twice to stop. Avoid elevated windows."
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
        let socket = WsTransport::connect(config["url"].as_str().ok_or("Missing planner")?, Duration::from_secs(5))?;
        let mut client = Client::new(cfg, socket, devices);
        let monitor = if demo {
            None
        } else {
            Some(win::monitor::Monitor::start()?)
        };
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
        client.confirmation = Some(Box::new(|request| {
            emit(json!({"state":"Waiting"}));
            approve(&format!("Allow this action?\n\n{}", request.summary))
        }));
        client.observer = Some(Box::new(|line, point| {
            let verb = line.split_whitespace().next().unwrap_or("");
            emit(json!({"step":verb, "point":point}));
        }));
        Ok(client)
    }

    fn deliver(client: &mut Client<WsTransport>, data: &[u8], seq: &mut u32) -> Result<(), String> {
        match data[0] {
            1 => client.send_text(std::str::from_utf8(&data[1..]).map_err(|e| e.to_string())?),
            2 if data.len() > 1 && data.len() % 2 == 1 => {
                *seq += 1;
                client.send_audio(*seq, &data[1..])
            }
            3 => client.end_audio(),
            _ => Err("Invalid voice packet".into()),
        }
    }

    fn event(e: BrainEvent, live: bool) -> Result<bool, String> {
        match e {
            BrainEvent::Label(label) => emit(json!({"state":label.label})),
            BrainEvent::Say(s) => emit(json!({"say":s.text})),
            BrainEvent::Error(e) if live && e.code.starts_with("audio") => emit(json!({"warning":e.message})),
            BrainEvent::Error(e) => return Err(e.message),
            BrainEvent::TaskUpdated(t) if t.state == "done" => {
                emit(json!({"state": if live { "Listening" } else { "Finished" }}));
                return Ok(!live);
            }
            BrainEvent::TaskUpdated(t) if t.state == "stopped" => return Err("Planner stopped the task.".into()),
            _ => {}
        }
        Ok(false)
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
        let owner = if client.cfg.mode == Mode::Drive {
            Some(
                config["owner"]
                    .as_str()
                    .filter(|s| s.len() >= 32)
                    .ok_or("Drive needs the matching Glidepath desktop app and host.")?,
            )
        } else {
            None
        };
        client.start_with_owner(Duration::from_secs(5), owner)?;
        if !client.capture_once()? {
            return Err("No initial frame available.".into());
        }
        let live = config["live"] == true;
        emit(json!({"ready":true}));
        let mut frame = Instant::now();
        let mut seq = 0;
        while live || client.now() < 180.0 {
            if stop.load(Ordering::Acquire) || client.poll_user()? != Decision::Ignore || client.stopped() {
                break;
            }
            for data in rx.try_iter().take(8) {
                deliver(&mut client, &data, &mut seq)?;
            }
            let incoming = client.pump(Duration::from_millis(30))?;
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
            if frame.elapsed() >= Duration::from_millis(650) {
                if !client.capture_once()? {
                    return Err("Capture target is unavailable.".into());
                }
                frame = Instant::now();
            }
        }
        client.release_input();
        emit(json!({"state":"Stopped"}));
        Ok(())
    }

    #[test]
    fn rejects_bad_frames() {
        assert!(packet(&mut &[0u8; 4][..]).is_err());
        assert!(packet(&mut &[255u8; 4][..]).is_err());
        assert!(packet(&mut &[1u8, 0, 0, 0][..]).is_err());
        assert_eq!(packet(&mut &[2u8, 0, 0, 0, 1, 99][..]).unwrap(), [1, 99]);
    }
}
