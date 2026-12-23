# Cloud speech to the first action (2026-12-23, simulated)

`scripts/bench_cloud_speech.py`, Linux x86_64, Python 3.13: hands-free, a stand-in speech
service that answers after 400 ms, no model. The Windows app ends a phrase after 750 ms of
quiet. 10 runs per row; milliseconds from the last voiced audio.

| Request | Default: median / worst | "React sooner": median / worst | Speedup |
|---|---:|---:|---:|
| open notepad (may begin in the pause) | 1154 / 1155 | 704 / 704 | 1.6x |
| scroll down (waits for the whole phrase) | 1154 / 1155 | 753 / 755 | 1.5x |

The target of 800 ms is met with a cloud service only when **React sooner** is on (Options,
under the speech service), and only while the service answers within about 450 ms. It is off
by default: a phrase the speaker goes on with after a pause is sent, and billed, twice. Speech
to text on this PC always works this way. Not measured with a real service or microphone.
