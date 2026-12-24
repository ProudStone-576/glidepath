//! Live mode's audio: the default microphone in and the agent's voice out,
//! both PCM16, 24 kHz, mono, through the Windows wave API (winmm). Polled from
//! the session's own loop (no callback thread): the recorder hands over each
//! finished 50 ms buffer, the player queues what it is given and frees what
//! has played.

use std::collections::VecDeque;

use windows::Win32::Media::Audio::{
    CALLBACK_NULL, HWAVEIN, HWAVEOUT, WAVE_FORMAT_PCM, WAVE_MAPPER, WAVEFORMATEX, WAVEHDR, WHDR_DONE, waveInAddBuffer,
    waveInClose, waveInGetNumDevs, waveInOpen, waveInPrepareHeader, waveInReset, waveInStart, waveInUnprepareHeader,
    waveOutClose, waveOutGetNumDevs, waveOutOpen, waveOutPrepareHeader, waveOutReset, waveOutUnprepareHeader,
    waveOutWrite,
};

pub const RATE: u32 = 24_000;
/// 50 ms of PCM16 mono at 24 kHz.
pub const FRAME_BYTES: usize = 2_400;
const RECORD_BUFFERS: usize = 16;

fn format() -> WAVEFORMATEX {
    WAVEFORMATEX {
        wFormatTag: WAVE_FORMAT_PCM as u16,
        nChannels: 1,
        nSamplesPerSec: RATE,
        nAvgBytesPerSec: RATE * 2,
        nBlockAlign: 2,
        wBitsPerSample: 16,
        cbSize: 0,
    }
}

fn check(code: u32, what: &str) -> Result<(), String> {
    if code == 0 {
        Ok(())
    } else {
        Err(format!("{what} failed (winmm error {code})"))
    }
}

pub const NO_MICROPHONE: &str = "no microphone is connected";
pub const NO_SPEAKERS: &str = "no speakers are connected";

/// How many recording devices Windows lists.
pub fn microphones() -> u32 {
    // SAFETY: a count of devices; no arguments.
    unsafe { waveInGetNumDevs() }
}

/// How many playback devices Windows lists.
pub fn speakers() -> u32 {
    // SAFETY: a count of devices; no arguments.
    unsafe { waveOutGetNumDevs() }
}

/// One wave buffer whose header and bytes stay at a fixed address while the
/// device owns them (boxed, never moved until unprepared).
struct Buffer {
    header: WAVEHDR,
    data: Vec<u8>,
}

impl Buffer {
    fn new(data: Vec<u8>) -> Box<Buffer> {
        let mut b = Box::new(Buffer {
            header: WAVEHDR::default(),
            data,
        });
        b.header.lpData = windows::core::PSTR(b.data.as_mut_ptr());
        b.header.dwBufferLength = b.data.len() as u32;
        b
    }
    fn done(&self) -> bool {
        // SAFETY: the device sets WHDR_DONE in this header behind our back; read
        // the (packed, so possibly unaligned) field through a raw pointer.
        let flags = unsafe { std::ptr::read_unaligned(std::ptr::addr_of!(self.header.dwFlags)) };
        flags & WHDR_DONE != 0
    }
}

const HEADER: u32 = std::mem::size_of::<WAVEHDR>() as u32;

/// The default microphone, recording continuously into a ring of buffers.
pub struct Recorder {
    device: HWAVEIN,
    ring: VecDeque<Box<Buffer>>,
}

impl Recorder {
    pub fn start() -> Result<Recorder, String> {
        if microphones() == 0 {
            return Err(NO_MICROPHONE.into());
        }
        let mut device = HWAVEIN::default();
        // SAFETY: the format lives for the call; no callback is registered.
        check(
            unsafe { waveInOpen(Some(&mut device), WAVE_MAPPER, &format(), None, None, CALLBACK_NULL) },
            "opening the microphone",
        )?;
        let mut r = Recorder {
            device,
            ring: VecDeque::new(),
        };
        for _ in 0..RECORD_BUFFERS {
            let mut b = Buffer::new(vec![0; FRAME_BYTES]);
            // SAFETY: the boxed header and bytes stay put until `Drop` unprepares them.
            unsafe {
                check(
                    waveInPrepareHeader(r.device, &mut b.header, HEADER),
                    "preparing a microphone buffer",
                )?;
                check(
                    waveInAddBuffer(r.device, &mut b.header, HEADER),
                    "queueing a microphone buffer",
                )?;
            }
            r.ring.push_back(b);
        }
        // SAFETY: an open device with buffers queued.
        check(unsafe { waveInStart(r.device) }, "starting the microphone")?;
        Ok(r)
    }

    /// Every buffer recorded since the last call, oldest first.
    pub fn drain(&mut self) -> Result<Vec<Vec<u8>>, String> {
        let mut out = Vec::new();
        while self.ring.front().is_some_and(|b| b.done()) {
            let mut b = self.ring.pop_front().expect("checked above");
            let n = (b.header.dwBytesRecorded as usize).min(b.data.len());
            if n > 0 {
                out.push(b.data[..n].to_vec());
            }
            b.header.dwFlags &= !WHDR_DONE;
            b.header.dwBytesRecorded = 0;
            // SAFETY: the buffer is still prepared; the device takes it back.
            check(
                unsafe { waveInAddBuffer(self.device, &mut b.header, HEADER) },
                "requeueing a microphone buffer",
            )?;
            self.ring.push_back(b);
        }
        Ok(out)
    }
}

impl Drop for Recorder {
    fn drop(&mut self) {
        // SAFETY: reset returns every buffer to us before they are unprepared and freed.
        unsafe {
            let _ = waveInReset(self.device);
            for b in &mut self.ring {
                let _ = waveInUnprepareHeader(self.device, &mut b.header, HEADER);
            }
            let _ = waveInClose(self.device);
        }
    }
}

/// The default speakers, playing the agent's voice as it streams in.
pub struct Player {
    device: HWAVEOUT,
    queued: VecDeque<Box<Buffer>>,
}

impl Player {
    pub fn open() -> Result<Player, String> {
        if speakers() == 0 {
            return Err(NO_SPEAKERS.into());
        }
        let mut device = HWAVEOUT::default();
        // SAFETY: the format lives for the call; no callback is registered.
        check(
            unsafe { waveOutOpen(Some(&mut device), WAVE_MAPPER, &format(), None, None, CALLBACK_NULL) },
            "opening the speakers",
        )?;
        Ok(Player {
            device,
            queued: VecDeque::new(),
        })
    }

    /// Queue PCM16 mono 24 kHz audio after what is already playing.
    pub fn play(&mut self, pcm: &[u8]) -> Result<(), String> {
        self.reap();
        if pcm.len() < 2 {
            return Ok(());
        }
        let mut b = Buffer::new(pcm[..pcm.len() / 2 * 2].to_vec());
        // SAFETY: the boxed buffer stays queued (and in place) until it has played.
        unsafe {
            check(
                waveOutPrepareHeader(self.device, &mut b.header, HEADER),
                "preparing speech",
            )?;
            check(waveOutWrite(self.device, &mut b.header, HEADER), "playing speech")?;
        }
        self.queued.push_back(b);
        Ok(())
    }

    /// Stop at once and drop what is queued (the user spoke over the agent).
    pub fn stop(&mut self) {
        // SAFETY: reset marks every queued buffer done; reap then frees them.
        unsafe {
            let _ = waveOutReset(self.device);
        }
        self.reap();
    }

    /// Milliseconds of speech still queued.
    pub fn pending_ms(&mut self) -> u64 {
        self.reap();
        self.queued.iter().map(|b| b.data.len() as u64).sum::<u64>() * 1000 / (RATE as u64 * 2)
    }

    fn reap(&mut self) {
        while self.queued.front().is_some_and(|b| b.done()) {
            let mut b = self.queued.pop_front().expect("checked above");
            // SAFETY: the device is done with this buffer.
            unsafe {
                let _ = waveOutUnprepareHeader(self.device, &mut b.header, HEADER);
            }
        }
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        self.stop();
        // SAFETY: nothing is queued after stop.
        unsafe {
            let _ = waveOutClose(self.device);
        }
    }
}
