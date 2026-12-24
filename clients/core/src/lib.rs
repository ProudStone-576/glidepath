//! Shared core of the Glidepath Windows and Linux clients.
//!
//! Everything here is OS-neutral and runs on any machine: the wire protocol,
//! the session, the command grammar and event planning, the safety and
//! privacy rules, and fake OS backends. The `glidepath-windows` and
//! `glidepath-linux` crates add the real capture, accessibility and input
//! backends behind the traits in [`backend`].

pub mod backend;
pub mod demo;
pub mod draw;
pub mod fakes;
pub mod lines;
pub mod media;
pub mod names;
pub mod plan;
pub mod privacy;
pub use glidepath_protocol as protocol;
pub mod runner;
pub mod safety;
pub mod session;
pub mod transport;

pub use session::{Client, ClientConfig};
