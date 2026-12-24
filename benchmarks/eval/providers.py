"""Which real models this computer can reach, what they cost, and the one key
each needs. Keys come from the environment or from what the Glidepath app
saved (encrypted for this Windows account); they are handed to the brain's
environment and never printed, logged or written."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
import urllib.request
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

# What the app itself offers for each vendor (clients/windows/desktop/Desktop.cs).
MODELS = {
    "anthropic": ["anthropic:claude-sonnet-5-5", "anthropic:claude-haiku-5-5"],
    "openai": ["openai:gpt-6-luna"],
    "gemini": ["gemini:gemini-3.5-flash-lite"],
    "openrouter": ["openrouter:anthropic/claude-haiku-5.5"],
    "deepseek": [],  # found, but no default model with pictures: name one with --model
    "vercel": [],
}
LOCAL = {"ollama", "lmstudio", "vllm", "openai-compatible"}
# A task as measured with the stand-in and small local models: about five turns.
TOKENS_IN, TOKENS_OUT = 20_000, 600


@dataclass
class Found:
    vendor: str
    where: str
    models: list[str]
    env: dict[str, str] = field(default_factory=dict, repr=False)


def _unseal(sealed: str) -> str:
    """What Settings.cs sealed with DPAPI for this Windows account."""

    class Blob(ctypes.Structure):
        _fields_ = [("n", ctypes.c_ulong), ("p", ctypes.POINTER(ctypes.c_char))]

    def blob(data: bytes):
        return Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))

    data, more, out = blob(base64.b64decode(sealed)), blob(b"Glidepath API key v1"), Blob()
    crypt = ctypes.WinDLL("crypt32").CryptUnprotectData
    if not crypt(ctypes.byref(data), None, ctypes.byref(more), None, None, 1, ctypes.byref(out)):
        return ""
    try:
        return ctypes.string_at(out.p, out.n).decode("utf-8")
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = (ctypes.c_void_p,)
        free(out.p)


def saved_keys() -> dict[str, str]:
    try:
        path = Path(os.environ["APPDATA"]) / "Glidepath" / "settings.json"
        keys = json.loads(path.read_text(encoding="utf-8-sig")).get("Keys") or {}
        return {v: k for v, sealed in keys.items() if (k := _unseal(sealed))}
    except (KeyError, OSError, ValueError, AttributeError):
        return {}


def _json(url: str, body: dict | None = None, seconds: float = 5) -> dict:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=seconds) as r:
        return json.load(r)


def ollama_models(base: str) -> list[str]:
    """Installed models that take pictures and answer without thinking first."""
    root, out = base.removesuffix("/v1"), []
    try:
        for m in _json(root + "/api/tags").get("models", []):
            can = _json(root + "/api/show", {"model": m["name"]}).get("capabilities", [])
            if "vision" in can and "-cloud" not in m["name"] and not re.fullmatch(r"qwen3-vl:\d+b", m["name"]):
                out.append("ollama:" + m["name"])
    except (OSError, ValueError):
        return out
    return out


def codex() -> bool:
    """A Codex app signed in with ChatGPT, asked the way Glidepath asks."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
        from glidepath.providers import chatgpt

        path = chatgpt.find_codex()
        return bool(path) and chatgpt.login_status(path) == "chatgpt"
    except Exception:
        return False


def found(ollama: str) -> list[Found]:
    from glidepath.config import DEFAULT_KEY_ENVS

    saved, out = saved_keys(), []
    for vendor, models in MODELS.items():
        names = DEFAULT_KEY_ENVS[vendor]
        env = next(((n, os.environ[n]) for n in names if os.environ.get(n)), None)
        if env or vendor in saved:
            key = env[1] if env else saved[vendor]
            out.append(Found(vendor, env[0] if env else "saved in Glidepath", models, {names[0]: key}))
    if codex():
        out.append(Found("chatgpt", "signed-in Codex app", ["chatgpt:"]))
    if local := ollama_models(ollama):
        out.append(Found("ollama", "Ollama on this computer", local))
    return out


def environment(spec: str, found: list[Found]) -> dict[str, str] | None:
    vendor = spec.partition(":")[0]
    vendor = "chatgpt" if vendor == "codex" else vendor
    if vendor in LOCAL:
        return {}
    return next((f.env for f in found if f.vendor == vendor), None)


def warm(spec: str, base: str) -> None:
    """Load a local model before the first task, as a user's second request finds it."""
    if spec.startswith("ollama:"):
        ask = [{"role": "user", "content": "hi"}]
        try:
            _json(base + "/chat/completions", {"model": spec[7:], "messages": ask, "max_tokens": 1}, 600)
        except OSError as exc:
            print(f"the model did not load: {exc}", flush=True)


@cache
def _prices() -> dict[str, dict]:
    """OpenRouter's public list (no key, nothing about this computer is sent)."""
    try:
        rows = _json("https://openrouter.ai/api/v1/models", seconds=20)["data"]
        return {re.sub(r"[^a-z0-9/]", "", r["id"].lower()): r["pricing"] for r in rows if ":" not in r["id"]}
    except (OSError, ValueError, KeyError):
        return {}


def price(spec: str) -> dict | None:
    """US dollars per million tokens, list price; None when it is not known."""
    vendor, _, model = spec.partition(":")
    if vendor in LOCAL:
        return {"in": 0.0, "out": 0.0, "source": "runs on this computer"}
    if vendor in ("chatgpt", "codex"):
        return None  # counts against the plan, not per token
    name = model if vendor in ("openrouter", "vercel") else {"gemini": "google"}.get(vendor, vendor) + "/" + model
    row = _prices().get(re.sub(r"[^a-z0-9/]", "", name.lower()))
    if row is None:
        return None
    return {"in": float(row["prompt"]) * 1e6, "out": float(row["completion"]) * 1e6, "source": "openrouter.ai list"}


def table(found: list[Found], tasks: int) -> str:
    if not found:
        return (
            "No real model found. Any one of these is enough:\n"
            "  - save a key in the Glidepath app, or set ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY or "
            "OPENROUTER_API_KEY\n  - sign in to the Codex app with ChatGPT\n"
            "  - install Ollama and run: ollama pull gemma4:e2b-it-qat"
        )
    out = [f"{tasks} tasks for each model:"]
    for f in found:
        for spec in f.models or [f"{f.vendor}: (name a model with --model {f.vendor}:...)"]:
            p = price(spec) if f.models else None
            cost = "cost not known" if p is None else "free, on this computer"
            if p and p["in"]:
                usd = tasks * (TOKENS_IN * p["in"] + TOKENS_OUT * p["out"]) / 1e6
                cost = f"about ${usd:.2f}"
            elif f.vendor == "chatgpt":
                cost = "uses your ChatGPT plan's limits"
            out.append(f"  {spec:<44} {cost:<32} key: {f.where}")
    return "\n".join(out)
