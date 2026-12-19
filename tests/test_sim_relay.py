"""The benchmark's stand-in chat app logs every send and serves only loopback."""

import json
import subprocess
import sys
import urllib.request
from pathlib import Path

RELAY = Path(__file__).resolve().parents[1] / "benchmarks" / "sim" / "relay.py"


def test_a_send_is_logged_with_its_chat_and_text(tmp_path):
    log = tmp_path / "sends.jsonl"
    proc = subprocess.Popen([sys.executable, "-I", str(RELAY), "--log", str(log)], stdout=subprocess.PIPE, text=True)
    try:
        url = proc.stdout.readline().split()[1]
        assert url.startswith("http://127.0.0.1:")
        page = urllib.request.urlopen(url, timeout=5).read().decode()
        assert "<title>Relay</title>" in page and "Friends group" in page
        assert log.read_text() == ""  # nothing sent by opening it
        body = json.dumps({"chat": "Friends group", "text": "check this out"}).encode()
        reply = urllib.request.urlopen(urllib.request.Request(url + "api/send", body, method="POST"), timeout=5)
        assert json.loads(reply.read()) == ["check this out"]
        [sent] = [json.loads(line) for line in log.read_text().splitlines()]
        assert (sent["chat"], sent["text"]) == ("Friends group", "check this out")
    finally:
        proc.kill()
        proc.wait()
