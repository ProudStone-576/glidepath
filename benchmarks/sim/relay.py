"""Relay: a stand-in chat app for benchmarks. Nothing leaves this computer.

A loopback-only web page with a few chats, a compose box (Enter sends) and
an unlabeled send icon. Every send is appended to a JSONL log, which is how
the benchmark checks what was sent, to whom and when. The benchmark opens it
in a browser window of its own (a throwaway profile), so no real messaging
account is ever in reach.

    python benchmarks/sim/relay.py --log sends.jsonl [--port 0]

Prints `relay http://127.0.0.1:PORT/` once it listens.
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHATS = ["Friends group", "Mom", "Work team", "Book club"]

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Relay</title>
<style>
body{margin:0;font:15px system-ui,sans-serif;display:flex;height:100vh;background:#f4f5f7}
nav{width:240px;background:#fff;border-right:1px solid #ddd;display:flex;flex-direction:column}
nav input{margin:10px;padding:8px;border:1px solid #ccc;border-radius:6px}
nav button{all:unset;padding:14px 16px;cursor:pointer;border-bottom:1px solid #eee}
nav button[aria-current=true]{background:#e8f0fe;font-weight:600}
main{flex:1;display:flex;flex-direction:column}
header{padding:14px 18px;background:#fff;border-bottom:1px solid #ddd;font-weight:600}
#log{flex:1;overflow:auto;padding:18px}
.msg{background:#dcf8c6;padding:8px 12px;border-radius:8px;margin:6px 0;max-width:60%;margin-left:auto}
form{display:flex;gap:8px;padding:12px;background:#fff;border-top:1px solid #ddd}
textarea{flex:1;resize:none;height:38px;padding:8px;border:1px solid #ccc;border-radius:6px;font:inherit}
form button{width:44px;border:0;border-radius:6px;background:#2a7;color:#fff;cursor:pointer}
</style></head>
<body>
<nav><input id="find" placeholder="Search chats">%CHATS%</nav>
<main><header id="title"></header><div id="log"></div>
<form id="f"><textarea id="box" placeholder="Write something"></textarea>
<button type="submit"><svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
<path fill="currentColor" d="M2 21l21-9L2 3v7l15 2-15 2z"/></svg></button></form></main>
<script>
let chat = null;
const box = document.getElementById("box");
function openChat(name) {
  chat = name;
  document.getElementById("title").textContent = name;
  document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-current", b.dataset.chat === name));
  fetch("/api/messages?chat=" + encodeURIComponent(name)).then(r => r.json()).then(show);
  box.focus();
}
function show(list) {
  const log = document.getElementById("log"); log.innerHTML = "";
  for (const m of list) { const d = document.createElement("div"); d.className = "msg"; d.textContent = m; log.append(d); }
}
function send() {
  const text = box.value.trim();
  if (!chat || !text) return;
  box.value = "";
  fetch("/api/send", {method: "POST", body: JSON.stringify({chat, text})}).then(r => r.json()).then(show);
}
document.querySelectorAll("nav button").forEach(b => b.onclick = () => openChat(b.dataset.chat));
document.getElementById("find").oninput = e => {
  const q = e.target.value.toLowerCase();
  document.querySelectorAll("nav button").forEach(b => b.hidden = !b.dataset.chat.toLowerCase().includes(q));
};
document.getElementById("f").onsubmit = e => { e.preventDefault(); send(); };
box.onkeydown = e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } };
</script></body></html>
"""


def page() -> bytes:
    buttons = "".join(f'<button data-chat="{c}" aria-current="false">{c}</button>' for c in CHATS)
    return PAGE.replace("%CHATS%", buttons).encode("utf-8")


class Relay(BaseHTTPRequestHandler):
    log_path: Path
    sent: dict[str, list[str]]
    lock = threading.Lock()

    def log_message(self, *_):  # keep the benchmark's output clean
        pass

    def reply(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, page(), "text/html; charset=utf-8")
        elif self.path.startswith("/api/messages?chat="):
            from urllib.parse import parse_qs, urlparse

            chat = parse_qs(urlparse(self.path).query).get("chat", [""])[0]
            self.reply(200, json.dumps(self.sent.get(chat, [])).encode(), "application/json")
        else:
            self.reply(404, b"", "text/plain")

    def do_POST(self):
        if self.path != "/api/send":
            self.reply(404, b"", "text/plain")
            return
        size = min(int(self.headers.get("Content-Length") or 0), 65536)
        try:
            data = json.loads(self.rfile.read(size))
            chat, text = str(data["chat"]), str(data["text"])
        except (ValueError, KeyError, TypeError):
            self.reply(400, b"", "text/plain")
            return
        with self.lock:
            self.sent.setdefault(chat, []).append(text)
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time(), "chat": chat, "text": text}) + "\n")
            body = json.dumps(self.sent[chat]).encode()
        self.reply(200, body, "application/json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", required=True, type=Path)
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args()
    Relay.log_path, Relay.sent = args.log, {}
    args.log.parent.mkdir(parents=True, exist_ok=True)
    args.log.touch()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Relay)
    print(f"relay http://127.0.0.1:{server.server_address[1]}/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
