//! The WebSocket to the brain, and an in-memory pair for tests.
//!
//! The skeleton speaks plain `ws://` to a brain on this machine only
//! (127.0.0.1, ::1 or localhost). A remote brain over `wss://` is a later,
//! opt-in step.

use std::io::{self, ErrorKind, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::Value;
use tungstenite::{Message, WebSocket};

use crate::protocol::{SESSION_PATH, ev};

/// The brain's stops: counted as they arrive, and again once the session
/// has come to them. In between, an action under way is to end at once.
#[derive(Debug, Clone, Default)]
pub struct Halts {
    arrived: Arc<AtomicU64>,
    handled: Arc<AtomicU64>,
}

impl Halts {
    pub fn arrive(&self) {
        self.arrived.fetch_add(1, Ordering::SeqCst);
    }
    pub fn handle(&self) {
        self.handled.fetch_add(1, Ordering::SeqCst);
    }
    /// A stop has arrived that the session has not come to yet.
    pub fn pending(&self) -> bool {
        self.arrived.load(Ordering::SeqCst) > self.handled.load(Ordering::SeqCst)
    }
}

#[derive(Debug, Clone, PartialEq)]
pub enum Incoming {
    Text(String),
    Binary(Vec<u8>),
    Closed,
}

pub trait Transport {
    fn send_text(&mut self, text: String) -> Result<(), String>;
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String>;
    /// None when nothing arrived within `timeout`.
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String>;
    /// Where this transport counts the brain's stops (`halts`) as they
    /// arrive, before `recv` returns them. None: it only sees a message when
    /// it is received.
    fn halts(&self) -> Option<Halts> {
        None
    }
}

/// Whether this message ends the task: what is queued never runs.
pub fn halts(text: &str) -> bool {
    // Most messages are something else: a full parse only for this kind.
    text.contains(ev::LABEL_UPDATED)
        && serde_json::from_str::<Value>(text).is_ok_and(|v| {
            v["type"] == ev::LABEL_UPDATED && matches!(v["data"]["label"].as_str(), Some("Paused" | "Listening"))
        })
}

/// Parse `ws://HOST:PORT/v1/session` and refuse anything that is not loopback.
pub fn loopback_addr(url: &str) -> Result<SocketAddr, String> {
    let rest = url
        .strip_prefix("ws://")
        .ok_or("only ws:// to a local brain is supported")?;
    let (authority, path) = rest
        .split_once('/')
        .map(|(a, p)| (a, format!("/{p}")))
        .unwrap_or((rest, String::new()));
    if path != SESSION_PATH {
        return Err(format!("brain URL must end in {SESSION_PATH}"));
    }
    if authority.contains('@') {
        return Err("no credentials in the brain URL".into());
    }
    let addrs: Vec<SocketAddr> = authority
        .to_socket_addrs()
        .map_err(|e| format!("bad brain address: {e}"))?
        .collect();
    let addr = addrs.first().copied().ok_or("bad brain address")?;
    if !addrs.iter().all(|a| a.ip().is_loopback()) {
        return Err("the brain must be on this machine (loopback)".into());
    }
    Ok(addr)
}

/// The socket as one of its two WebSocket halves uses it. Both write to it
/// (the reading half answers pings), each frame whole.
struct Half {
    socket: TcpStream,
    writing: Arc<Mutex<()>>,
}

impl Read for Half {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.socket.read(buf)
    }
}

impl Write for Half {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        let _one = self.writing.lock().map_err(|_| io::Error::from(ErrorKind::Other))?;
        self.socket.write_all(buf)?;
        Ok(buf.len())
    }
    fn flush(&mut self) -> io::Result<()> {
        self.socket.flush()
    }
}

/// The brain's WebSocket. Its own thread reads it, so what the brain says
/// is in memory while this client captures, reads elements or types, and a
/// stop is counted the moment it arrives.
pub struct WsTransport {
    out: WebSocket<Half>,
    incoming: Receiver<Result<Incoming, String>>,
    halts: Halts,
}

impl WsTransport {
    pub fn connect(url: &str, timeout: Duration) -> Result<Self, String> {
        let addr = loopback_addr(url)?;
        let socket = TcpStream::connect_timeout(&addr, timeout).map_err(|e| format!("cannot reach the brain: {e}"))?;
        socket.set_nodelay(true).ok();
        socket.set_read_timeout(Some(timeout)).map_err(|e| e.to_string())?;
        let writing = Arc::new(Mutex::new(()));
        let half = |socket| Half {
            socket,
            writing: writing.clone(),
        };
        let other = socket.try_clone().map_err(|e| e.to_string())?;
        let (mut reader, _resp) =
            tungstenite::client::client(url, half(socket)).map_err(|e| format!("handshake failed: {e}"))?;
        reader
            .get_mut()
            .socket
            .set_read_timeout(None)
            .map_err(|e| e.to_string())?;
        // After the handshake a WebSocket is only framing: this one writes
        // what the session sends, on the same socket.
        let out = WebSocket::from_raw_socket(half(other), tungstenite::protocol::Role::Client, None);
        let halts = Halts::default();
        let (tx, incoming) = channel();
        let count = halts.clone();
        std::thread::Builder::new()
            .name("glidepath-brain-reader".into())
            .spawn(move || read_all(reader, &tx, &count))
            .map_err(|e| format!("brain reader: {e}"))?;
        Ok(WsTransport { out, incoming, halts })
    }
}

fn read_all(mut ws: WebSocket<Half>, tx: &Sender<Result<Incoming, String>>, count: &Halts) {
    loop {
        let message = match ws.read() {
            Ok(Message::Text(t)) => {
                if halts(t.as_str()) {
                    count.arrive();
                }
                Ok(Incoming::Text(t.as_str().to_string()))
            }
            Ok(Message::Binary(b)) => Ok(Incoming::Binary(b.to_vec())),
            Ok(Message::Close(_)) => Ok(Incoming::Closed),
            Ok(_) => {
                // A ping: the answer is queued and goes out here.
                let _ = ws.flush();
                continue;
            }
            Err(tungstenite::Error::ConnectionClosed | tungstenite::Error::AlreadyClosed) => Ok(Incoming::Closed),
            Err(e) => Err(e.to_string()),
        };
        let last = matches!(message, Ok(Incoming::Closed) | Err(_));
        if tx.send(message).is_err() || last {
            return;
        }
    }
}

impl Drop for WsTransport {
    fn drop(&mut self) {
        // Ends the reader's blocking read.
        let _ = self.out.get_mut().socket.shutdown(Shutdown::Both);
    }
}

impl Transport for WsTransport {
    fn send_text(&mut self, text: String) -> Result<(), String> {
        self.out.send(Message::text(text)).map_err(|e| e.to_string())
    }
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String> {
        self.out.send(Message::binary(bytes)).map_err(|e| e.to_string())
    }
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String> {
        match self.incoming.recv_timeout(timeout) {
            Ok(message) => message.map(Some),
            Err(RecvTimeoutError::Timeout) => Ok(None),
            Err(RecvTimeoutError::Disconnected) => Ok(Some(Incoming::Closed)),
        }
    }
    fn halts(&self) -> Option<Halts> {
        Some(self.halts.clone())
    }
}

/// One end of an in-memory connection.
pub struct MemTransport {
    tx: Sender<Incoming>,
    rx: Receiver<Incoming>,
    /// The stops this end was sent, and the other end's count.
    halts: Halts,
    peer: Halts,
}

/// (client end, brain end).
pub fn mem_pair() -> (MemTransport, MemTransport) {
    let (a_tx, a_rx) = channel();
    let (b_tx, b_rx) = channel();
    let (a, b) = (Halts::default(), Halts::default());
    let end = |tx, rx, halts, peer| MemTransport { tx, rx, halts, peer };
    (end(a_tx, b_rx, a.clone(), b.clone()), end(b_tx, a_rx, b, a))
}

impl Transport for MemTransport {
    fn halts(&self) -> Option<Halts> {
        Some(self.halts.clone())
    }
    fn send_text(&mut self, text: String) -> Result<(), String> {
        if halts(&text) {
            self.peer.arrive();
        }
        self.tx.send(Incoming::Text(text)).map_err(|_| "peer gone".into())
    }
    fn send_binary(&mut self, bytes: Vec<u8>) -> Result<(), String> {
        self.tx.send(Incoming::Binary(bytes)).map_err(|_| "peer gone".into())
    }
    fn recv(&mut self, timeout: Duration) -> Result<Option<Incoming>, String> {
        match self.rx.recv_timeout(timeout) {
            Ok(m) => Ok(Some(m)),
            Err(RecvTimeoutError::Timeout) => Ok(None),
            Err(RecvTimeoutError::Disconnected) => Ok(Some(Incoming::Closed)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_label_that_ends_the_task_halts() {
        let label = |l: &str| format!(r#"{{"type":"computer.label.updated","data":{{"label":"{l}"}}}}"#);
        assert!(halts(&label("Paused")) && halts(&label("Listening")));
        assert!(!halts(&label("Working")));
        // Text that only talks about it, and broken JSON.
        let said = r#"{"type":"say","data":{"text":"computer.label.updated Paused"}}"#;
        assert!(!halts(said) && !halts("computer.label.updated"));
    }

    /// The brain's stop is counted while this end is busy with something
    /// else, messages keep their order, and pings are answered meanwhile.
    #[test]
    fn a_stop_is_counted_before_it_is_received() {
        let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("ws://{}{SESSION_PATH}", server.local_addr().unwrap());
        let brain = std::thread::spawn(move || {
            let mut ws = tungstenite::accept(server.accept().unwrap().0).unwrap();
            ws.send(Message::text(r#"{"type":"say","data":{"text":"hi"}}"#))
                .unwrap();
            ws.send(Message::Ping(vec![7].into())).unwrap();
            ws.send(Message::text(
                r#"{"type":"computer.label.updated","data":{"label":"Paused"}}"#,
            ))
            .unwrap();
            let mut got = Vec::new();
            while got.len() < 2 {
                got.push(ws.read().unwrap());
            }
            got
        });
        let mut t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
        let count = t.halts().unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(5);
        while !count.pending() {
            assert!(std::time::Instant::now() < deadline, "the stop was not counted");
            std::thread::yield_now();
        }
        t.send_binary(vec![1, 2, 3]).unwrap();
        let mut got = brain.join().unwrap();
        got.sort_by_key(|m| m.is_binary());
        assert_eq!(got, [Message::Pong(vec![7].into()), Message::binary(vec![1, 2, 3])]);
        let mut next = || t.recv(Duration::from_secs(5)).unwrap().unwrap();
        assert!(matches!(next(), Incoming::Text(t) if t.contains("hi")));
        assert!(matches!(next(), Incoming::Text(t) if t.contains("Paused")));
        // The test's brain just hangs up, without a closing handshake.
        assert!(t.recv(Duration::from_secs(5)).is_err());
        assert_eq!(t.recv(Duration::from_secs(5)), Ok(Some(Incoming::Closed)));
    }

    #[test]
    fn only_loopback_brains() {
        assert!(loopback_addr("ws://127.0.0.1:8765/v1/session").is_ok());
        assert!(loopback_addr("ws://[::1]:8765/v1/session").is_ok());
        assert!(loopback_addr("ws://10.0.0.2:8765/v1/session").is_err());
        assert!(loopback_addr("ws://8.8.8.8:80/v1/session").is_err());
        assert!(loopback_addr("wss://127.0.0.1:8765/v1/session").is_err());
        assert!(loopback_addr("ws://127.0.0.1:8765/other").is_err());
        let with_credentials = format!("ws://user{}127.0.0.1:8765/v1/session", '@');
        assert!(loopback_addr(&with_credentials).is_err());
    }
}
