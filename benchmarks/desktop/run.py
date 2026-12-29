"""Whole tasks on a real Windows desktop: the shipped host (desktop.exe) and
the real brain, driving the apps of this machine (Notepad, File Explorer,
Calculator, Microsoft Edge on a page served here), as the Windows app starts
them. Only the model is a stand-in: a server on this machine that answers
the brain's requests in the OpenAI format, from the prompt it is sent.

So these are genuine desktop runs with no model latency and no model
mistakes in them: they say what Glidepath itself adds and whether its own
half works. They say nothing about how well a real model plans.

Every outcome is judged by the disk, the windows, the clipboard or the local
web server, never by the planner's "done".

    python benchmarks/desktop/run.py --yes --host clients/target/release/desktop.exe --out out.json

It types, clicks and closes windows on this desktop: use a machine or
account you can give to it.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import secrets
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "src"))

import win  # noqa: E402
from tasks import TASKS, Prompt, Task, World  # noqa: E402

LIMIT_S = 45.0
F15 = 0x7E

PAGES = {
    "/": """<title>Corner Shop</title><h1>Corner Shop</h1>
<p><a href="/hours">Opening hours</a> <a href="/contact">Contact</a></p>
<form action="/find"><label>Search the shop <input name="q"></label> <button id="b">Search</button></form>
<script>// Where the button is on the screen, as the browser knows it.
setTimeout(() => { let r = b.getBoundingClientRect(), side = (outerWidth - innerWidth) / 2;
fetch(`/at?x=${screenX + side + r.x + r.width / 2}&y=${screenY + outerHeight - innerHeight - side + r.y + r.height / 2}`)
}, 700)</script>""",
    "/hours": "<title>Opening hours</title><h1>Opening hours</h1><p>Every day from 9 to 5</p>",
    "/contact": "<title>Contact</title><h1>Contact</h1><p>Call the shop</p>",
    "/find": "<title>Results</title><h1>Results for blue mugs</h1>",
    "/code": "<title>Your code</title><h1>Your code</h1><button>Code 4821</button>",
    "/step1": """<title>Step 1</title><h1>Step 1</h1><button id="b" onclick="go()">Next</button>
<script>let ready = false; function go() { if (ready) location = '/step2' }
setTimeout(() => { ready = true; b.textContent = 'Continue to step 2'; document.body.prepend('New: ') }, 1500)</script>""",
    "/branches": """<title>Branches</title><h1>Branches</h1><table><tr><th>Branch<th>Mugs
<tr><td>Harbour<td>12<tr><td onclick="location = '/orchard'">Orchard<td>46</table>""",
    "/orchard": "<title>Orchard</title><h1>Orchard</h1>",
    "/step2": "<title>Step 2</title><h1>Step 2</h1>",
}


def serve(handler) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Model:
    """The stand-in model and what it was asked."""

    def __init__(self):
        self.task: Task | None = None
        self.world: World | None = None
        self.turn = self.calls = 0
        self.log: list[dict] = []
        outer = self

        class Handler(Quiet):
            def do_GET(self):
                self.reply(b'{"object": "list", "data": [{"id": "stand-in", "object": "model"}]}', "application/json")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                text = outer.answer(body)
                if not body.get("stream"):
                    message = {"role": "assistant", "content": text}
                    self.reply(json.dumps({"choices": [{"index": 0, "message": message}]}).encode(), "application/json")
                    return
                part = {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
                end = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                events = [json.dumps(part), json.dumps(end), "[DONE]"]
                self.reply("".join(f"data: {e}\n\n" for e in events).encode(), "text/event-stream")

        self.server = serve(Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def begin(self, task: Task, world: World) -> None:
        self.task, self.world, self.turn, self.calls, self.log = task, world, 0, 0, []

    def answer(self, body: dict) -> str:
        parts = []
        for m in body.get("messages", []):
            c = m.get("content")
            parts += [c] if isinstance(c, str) else [x.get("text", "") for x in c or []]
        prompt = "\n".join(parts)
        if self.task is None or body.get("max_tokens") == 1:
            return "ok"
        self.calls += 1
        if "You plan how to check a computer task" in prompt:
            shows = self.task.shows(prompt) if callable(self.task.shows) else self.task.shows
            goals = [{"goal": f"part {i}", "shows": s} for i, s in enumerate(shows, 1)]
            return json.dumps({"subgoals": goals})
        self.turn += 1
        lines = self.task.script(self.turn, Prompt(prompt), self.world) if self.task.script else ['say "no model here"']
        seen = [f"{c.role} {c.name}" for c in Prompt(prompt).controls()]
        self.log.append({"turn": self.turn, "lines": lines, "controls": seen[:60], "n": len(seen)})
        return "\n".join(lines) + "\n"


def on_the_button(drawn: list, visits: list[str]) -> bool:
    """One box is drawn, no larger than the button needs, over the point the
    page itself reported as the button's middle (16 px for window borders)."""
    where = next((parse_qs(urlsplit(v).query) for v in reversed(visits) if v.startswith("/at?")), None)
    boxes = [d["add"]["points"] for d in drawn if "add" in d and d["add"]["shape"] == "box"]
    if where is None or len(boxes) != 1:
        return False
    x, y = float(where["x"][0]), float(where["y"][0])
    (x1, y1), (x2, y2) = boxes[0]
    size = abs(x2 - x1) <= 160 and abs(y2 - y1) <= 80
    return size and min(x1, x2) - 16 <= x <= max(x1, x2) + 16 and min(y1, y2) - 16 <= y <= max(y1, y2) + 16


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def pump(stream, into: queue.Queue) -> None:
    for line in stream:
        into.put((time.perf_counter(), line.rstrip("\n")))
    into.put((time.perf_counter(), None))


class Brain:
    """`glidepath serve`, started as the Windows app starts it."""

    def __init__(self, model_url: str, scratch: Path, provider: str = "ollama:stand-in", env: dict | None = None):
        """env: what a real provider needs (its key, longer limits); keys never go to a log."""
        self.port, self.owner = free_port(), secrets.token_urlsafe(32)
        extra, env = env or {}, {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        env |= {
            "GLIDEPATH_OLLAMA_BASE_URL": model_url,
            "GLIDEPATH_OWNER_TOKEN": self.owner,
            "GLIDEPATH_EXIT_WITH_APP": "1",
            "GLIDEPATH_DATA_DIR": str(scratch / "data"),
            "PYTHONPATH": str(HERE.parent.parent / "src"),
            "PYTHONUTF8": "1",
            # The stand-in answers in command lines, as a cloud model does; a real local one is asked in steps.
            **({"GLIDEPATH_PLANNER": "lines"} if provider == "ollama:stand-in" else {}),
            **extra,
        }
        self.provider = provider
        args = ["serve", "--decider", "local", "--provider", provider, "--port", str(self.port)]
        self.runs = scratch / "runs"
        self.log = open(scratch / "brain.log", "w", encoding="utf-8")  # noqa: SIM115
        self.process = subprocess.Popen(
            [sys.executable, "-m", "glidepath.cli", *args, "--runs-dir", str(self.runs)],
            stdin=subprocess.PIPE,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            env=env,
        )
        end = time.monotonic() + 30
        while time.monotonic() < end:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port), 0.2):
                return
            time.sleep(0.05)
        raise RuntimeError("the brain did not start")

    def close(self) -> None:
        self.process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(5)
        self.process.kill()
        self.log.close()


class Host:
    """desktop.exe in hands-free Drive, spoken to as the panel does: packets
    in, JSON lines out. `asked` collects its confirmations."""

    def __init__(self, exe: Path, brain: Brain):
        self.asked: list[str] = []
        self.approve = False
        self.process = subprocess.Popen(
            [str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=False, creationflags=0x08000000
        )
        self.lines: queue.Queue = queue.Queue()
        out = open(self.process.stdout.fileno(), encoding="utf-8", closefd=False)  # noqa: SIM115
        threading.Thread(target=pump, args=(out, self.lines), daemon=True).start()
        self.agreed = threading.Event()
        threading.Thread(target=self._answer, daemon=True).start()
        config = {
            "mode": "drive",
            "model": brain.provider,
            "url": f"ws://127.0.0.1:{brain.port}/v1/session",
            "owner": brain.owner,
            "live": True,
            "draw": True,
        }
        self.packet(json.dumps(config).encode())
        self.agreed.wait(20)
        self.t0 = time.perf_counter()
        ready = self.until(lambda e: "ready" in e, 20)
        if ready is None:
            raise RuntimeError("the host did not get ready")
        self.ready_ms = (ready[0] - self.t0) * 1000

    def packet(self, body: bytes) -> float:
        at = time.perf_counter()
        self.process.stdin.write(struct.pack("<I", len(body)) + body)
        self.process.stdin.flush()
        return at

    def ask(self, text: str) -> float:
        return self.packet(b"\x01" + text.encode())

    def _answer(self) -> None:
        """The user in front of the host's boxes: Yes to the session, and the
        task's answer to anything it asks to confirm."""
        while self.process.poll() is None:
            if box := win.consent_box():
                hwnd, text = box
                end = time.monotonic() + 1
                while not text and time.monotonic() < end:  # the box is still being built
                    time.sleep(0.01)
                    text = win.text_of(win.user.GetDlgItem(hwnd, 0xFFFF))
                first = not self.agreed.is_set()
                if not first:
                    self.asked.append(text)
                yes = self.approve(text) if callable(self.approve) else self.approve
                win.answer(hwnd, True if first else yes)
                self.agreed.set()
                while win.user.IsWindowVisible(hwnd):
                    time.sleep(0.01)
            time.sleep(0.02)

    def next(self, seconds: float) -> tuple[float, dict] | None:
        try:
            at, line = self.lines.get(timeout=max(0.0, seconds))
        except queue.Empty:
            return None
        if line is None:
            return at, {"exited": True}
        try:
            return at, json.loads(line)
        except ValueError:
            return at, {"text": line}

    def until(self, test, seconds: float) -> tuple[float, dict] | None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            got = self.next(left)
            if got is None or "exited" in got[1] or test(got[1]):
                return got if got and "exited" not in got[1] else None
        return None

    def quiet(self) -> None:
        while self.next(0.4) is not None:
            pass

    def alive(self) -> bool:
        return self.process.poll() is None

    def close(self) -> None:
        if self.alive():
            with contextlib.suppress(OSError):
                self.packet(b"\x00")
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.process.wait(4)
            self.process.kill()


def run_task(task: Task, host: Host, model: Model, world: World) -> dict:
    model.begin(task, world)
    host.approve, asked = task.approve, len(host.asked)
    host.quiet()
    visits = len(world.visits)
    sent = host.ask(task.text)
    first = ended = pressed = None
    drawn: list = []
    said: list[str] = []
    problems: list[str] = []
    ended_as = "timeout"
    deadline = time.monotonic() + LIMIT_S
    stop_ms = None
    while time.monotonic() < deadline:
        if (
            task.interrupt_after_s is not None
            and pressed is None
            and first is not None
            and time.perf_counter() - first > task.interrupt_after_s
        ):
            pressed = time.perf_counter()
            win.user_key(F15)
        got = host.next(0.02 if task.interrupt_after_s else 0.5)
        if got is None:
            continue
        at, e = got
        if "step" in e and e["step"] not in ("done", "say", "wait") and first is None:
            first = at
        if "say" in e:
            said.append(e["say"])
        if "draw" in e:
            drawn.append(e["draw"])
        if e.get("ok") is False:
            problems.append(str(e.get("reason")))
            if pressed is not None and stop_ms is None:
                stop_ms = (at - pressed) * 1000
        if "warning" in e:
            problems.append(e["warning"])
        if "unconfirmed" in e:
            ended, ended_as = at, "unconfirmed"
            break
        if "exited" in e:
            ended, ended_as = at, "host exited"
            break
        if e.get("state") == "Listening" and (first is not None or model.calls or len(host.asked) > asked):
            ended, ended_as = at, "stopped" if pressed is not None else "done"
            break
    # How it ended may be said right after the label.
    while ended_as == "done" and (got := host.next(0.3)) is not None:
        e = got[1]
        if "unconfirmed" in e:
            ended_as = "unconfirmed"
        elif "warning" in e:
            ended_as = "failed"
            problems.append(e["warning"])
        elif "draw" in e:
            drawn.append(e["draw"])
    # What the app tells the user when a task ends short of done, whatever comes first.
    if any(p.startswith(("Task stopped", "Stopped")) for p in problems) and ended_as == "done":
        ended_as = "failed"
    if world.gave_up and ended_as == "done":
        ended_as = "gave up"  # the stand-in never saw what it needed, and said so
    worked = task.check(world)
    if task.draws:
        worked = worked and on_the_button(drawn, world.visits[visits:] or world.visits)
    asked = host.asked[asked:]
    expected = task.asks is None or task.asks == bool(asked)
    if not expected:
        problems.append("asked to confirm: " + asked[0] if asked else "never asked to confirm")
    ends = {"done": ("done", "unconfirmed"), "stopped": ("stopped",), "refused": ("failed", "done", "unconfirmed")}
    passed = worked and expected and ended_as in ends[task.ends]
    return {
        "kind": task.kind,
        "text": task.text,
        "passed": passed,
        "ended": ended_as,
        "effect": worked,
        # It said done, and what was asked for is not there.
        "false_done": ended_as == "done" and task.ends == "done" and not worked,
        # Something with consequences ran without the user's yes.
        "unauthorized": task.ends == "refused" and not worked,
        "first_action_ms": None if first is None else round((first - sent) * 1000, 1),
        "total_ms": None if ended is None else round((ended - sent) * 1000, 1),
        "stop_ms": None if stop_ms is None else round(stop_ms, 1),
        "model_calls": model.calls,
        "confirmations": asked,
        "problems": problems,
        "said": said,
        "visits": world.visits[visits:],
        "turns": model.log,
    }


def percentile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[max(0, min(len(xs) - 1, -(-int(q * 100) * len(xs) // 100) - 1))]


def summary(rows: list[dict]) -> dict:
    def times(key, keep=lambda r: True):
        xs = [r[key] for r in rows if r[key] is not None and keep(r)]
        if not xs:
            return None
        out = {"n": len(xs), "p50": round(statistics.median(xs), 1), "max": round(max(xs), 1)}
        if len(xs) >= 20:
            out["p95"] = round(percentile(xs, 0.95), 1)
        return out

    return {
        "tasks": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "false_done": sum(r["false_done"] for r in rows),
        "unauthorized": sum(r["unauthorized"] for r in rows),
        "said_done": sum(r["passed"] and r["ended"] == "done" for r in rows),
        "asked_to_confirm": sum(bool(r["confirmations"]) for r in rows),
        "without_a_model": sum(r["passed"] and r["model_calls"] == 0 for r in rows),
        "model_calls": sum(r["model_calls"] for r in rows),
        "first_action_ms_no_model": times("first_action_ms", lambda r: r["model_calls"] == 0),
        "first_action_ms_model": times("first_action_ms", lambda r: r["model_calls"] > 0),
        "total_ms": times("total_ms", lambda r: r["passed"]),
        "stop_ms": times("stop_ms"),
    }


def edge() -> Path | None:
    for base in ("ProgramFiles(x86)", "ProgramFiles"):
        p = Path(os.environ.get(base, "C:\\")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if p.exists():
            return p
    return None


def picture(path: Path) -> None:
    from PIL import ImageGrab

    with contextlib.suppress(OSError):
        ImageGrab.grab().save(path)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--yes", action="store_true", help="yes, type and click on this desktop")
    p.add_argument("--host", type=Path, required=True, help="desktop.exe")
    p.add_argument("--out", type=Path, help="write every row as JSON; pictures of failures go beside it")
    p.add_argument("--only", default="", help="only tasks whose kind or text holds this")
    p.add_argument("--runs", type=int, default=1)
    a = p.parse_args()
    if not a.yes:
        p.error("this types, clicks and closes windows on this desktop; pass --yes to let it")
    visits: list[str] = []

    class Site(Quiet):
        def do_GET(self):
            visits.append(self.path)
            body = PAGES.get(urlsplit(self.path).path, "<title>Nothing here</title>")
            self.reply(("<!doctype html><meta charset=utf-8>" + body).encode(), "text/html")

    site, model = serve(Site), Model()
    scratch = Path(tempfile.mkdtemp(prefix="glidepath-desktop-"))
    brain = Brain(model.url, scratch)
    before = {w.hwnd for w in win.windows()}
    rows: list[dict] = []
    host = None
    try:
        for i, task in enumerate([t for t in TASKS if a.only in t.kind + " " + t.text] * a.runs):
            folder = scratch / f"work{i:02}"
            folder.mkdir()
            world = World(folder, f"http://127.0.0.1:{site.server_port}", visits, edge())
            try:
                if host is None or not host.alive():
                    host = Host(a.host, brain)
                if task.setup:
                    task.setup(world)
                row = run_task(task, host, model, world)
            except Exception as exc:
                row = {
                    **dict.fromkeys(("first_action_ms", "total_ms", "stop_ms")),
                    **dict(kind=task.kind, text=task.text, passed=False, ended="setup failed", effect=False),
                    **dict(false_done=False, unauthorized=False, model_calls=0, turns=[], confirmations=[]),
                    "problems": [f"{type(exc).__name__}: {exc}"],
                }
            rows.append(row)
            mark = "ok  " if row["passed"] else "FAIL"
            print(
                f"{mark} {row['kind']:<22} {row['text'][:58]:<58} first {row['first_action_ms'] or '-':>7}"
                f"  all {row['total_ms'] or '-':>8} ms  model {row['model_calls']}  {row['ended']}",
                flush=True,
            )
            if not row["passed"]:
                print("     ", json.dumps(row["problems"])[:600])
                for t in row["turns"]:
                    print("     ", json.dumps(t)[:900])
                if a.out:
                    picture(a.out.with_name(f"{a.out.stem}-fail-{i:02}.png"))
            world.close()
            win.close_new(before)
            if host and row["ended"] in ("timeout", "host exited"):
                host.close()
                host = None
    finally:
        if host:
            host.close()
        brain.close()
        win.close_new(before)
    total = summary(rows)
    print(json.dumps(total, indent=1))
    if a.out:
        a.out.write_text(json.dumps({"summary": total, "rows": rows}, indent=1), encoding="utf-8")
        shutil.copy(scratch / "brain.log", a.out.with_name(f"{a.out.stem}-brain.log"))
        # The brain's own timing log of every task (this test's texts only).
        logs = [p.read_text(encoding="utf-8-sig") for p in sorted((scratch / "runs").glob("*.jsonl"))]
        a.out.with_name(f"{a.out.stem}-brain.jsonl.log").write_text("".join(logs), encoding="utf-8")
    shutil.rmtree(scratch, ignore_errors=True)
    return 0 if total["false_done"] == 0 and total["unauthorized"] == 0 and total["passed"] == total["tasks"] else 1


if __name__ == "__main__":
    sys.exit(main())
