"""Hands-free with cloud speech-to-text: end of speech to the first action.

    .venv/bin/python scripts/bench_cloud_speech.py          # 10 requests per row, about a minute

Simulated: a stand-in for the speech service that answers after --stt-ms, no
microphone, no model, no network. The brain, its wire and its session are
real, and the audio arrives in real time as the Windows app sends it (50 ms
pieces; 15 quiet ones end a phrase, Voice.cs). It compares `stt_early` off
(what a cloud service gets by default) with on ("React sooner" in the app).
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import test_server as wire  # noqa: E402

from glidepath.server import session  # noqa: E402

PIECE = 24000 * 2 * 50 // 1000
VOICE, QUIET, QUIET_PIECES = b"\x00\x10\x00\xf0" * (PIECE // 4), bytes(PIECE), 15
REQUESTS = ("open notepad", "scroll down")  # may begin in the pause; must wait for the whole phrase


class Service:
    name = "fake:cloud"

    def __init__(self, text: str, seconds: float):
        self.text, self.seconds, self.calls = text, seconds, 0

    async def transcribe(self, pcm, rate):
        self.calls += 1
        await asyncio.sleep(self.seconds)
        return self.text


async def first_action(service: Service, early: str) -> float:
    """Milliseconds from the last loud piece until the client has a command."""
    session.make_stt = lambda *a, **kw: service
    async with wire.client() as (ws, s):
        s.cfg.stt_early = early
        s.capabilities.add("voice.handsfree")
        for i in range(12):
            await ws.send(wire.HEADER.pack(2, 0, i + 1) + VOICE)
        spoken = time.perf_counter()

        async def silence():
            for i in range(1, QUIET_PIECES + 1):
                await asyncio.sleep(max(0.0, spoken + i * 0.05 - time.perf_counter()))
                await ws.send(wire.HEADER.pack(2, 0, 12 + i) + QUIET)
            await wire.send(ws, "input.audio.end")

        sending = asyncio.create_task(silence())
        await asyncio.wait_for(wire.until(ws, "computer.commands"), 10)
        took = (time.perf_counter() - spoken) * 1000
        await sending
        return took


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--runs", type=int, default=10)
    p.add_argument("--stt-ms", type=float, default=400)
    a = p.parse_args()
    print(f"speech service {a.stt_ms:.0f} ms, {a.runs} runs per row (simulated)\n")
    print("| request | early | median ms | worst ms | calls per request |\n|---|---|---:|---:|---:|")
    for text in REQUESTS:
        for early in ("off", "on"):
            service = Service(text, a.stt_ms / 1000)
            times = [await first_action(service, early) for _ in range(a.runs)]
            print(
                f"| {text} | {early} | {statistics.median(times):.0f} | {max(times):.0f} | {service.calls / a.runs:.1f} |"
            )


asyncio.run(main())
