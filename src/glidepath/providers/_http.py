"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any, AsyncIterator

import httpx

from ..config import _is_loopback
from ..redact import redact_provider_text
from .base import ProviderError, StreamTiming

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
# A model server on this machine (Ollama, LM Studio, vLLM, llama.cpp) may load
# weights from disk before its first token, which can take well over a minute.
LOCAL_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)
USER_AGENT = "glidepath/0.1"

# Statuses that describe a passing condition, not a rejected request (as
# NVIDIA NOCA's agent retries them, agent/src/noca_agent/audit.py). A model
# request has no effect on the desktop, so repeating it before anything has
# streamed is safe; once a line has streamed, nothing is repeated.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
MAX_RETRIES = 2
# A 429 is retried only when the provider says how long to wait and that wait
# is short. A longer or unstated wait is a quota, not a blip: fail at once
# rather than keep spending requests against it.
MAX_RETRY_AFTER_S = 5.0
BACKOFF_S = 0.5

# base URL -> (event loop, pooled client). An httpx.AsyncClient belongs to
# the loop that first used it (its pool holds loop-owned sockets and locks),
# so a client from a finished loop must never be handed to the next one: the
# CLI runs several asyncio.run() blocks in one process.
_clients: dict[str, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}


def _origin(url: str) -> str:
    """Keep local and remote pools separate without caching paths or query strings."""
    target = httpx.URL(url)
    return f"{target.scheme}://{target.netloc.decode('ascii')}"


def client(base_url: str = "") -> httpx.AsyncClient:
    """One pooled client per base URL and event loop so TLS sessions are reused."""
    loop = asyncio.get_running_loop()
    entry = _clients.get(base_url)
    if entry is None or entry[0] is not loop or entry[1].is_closed:
        # Match doctor: a local model should not require NO_PROXY to be reachable.
        local = _is_loopback(httpx.URL(base_url).host)
        c = httpx.AsyncClient(
            timeout=LOCAL_TIMEOUT if local else DEFAULT_TIMEOUT,
            headers={"user-agent": USER_AGENT},
            trust_env=not local,
        )
        _clients[base_url] = (loop, c)
    else:
        c = entry[1]
    return c


async def aclose_all() -> None:
    """Close this loop's pooled clients. Clients from another loop cannot be
    closed safely from here; they are dropped and reclaimed by the GC."""
    loop = asyncio.get_running_loop()
    for key in [k for k, (owner, _) in _clients.items() if owner is loop]:
        await _clients.pop(key)[1].aclose()


def _safe_error_text(body: bytes, limit: int = 400) -> str:
    """Error message only, with credentials scrubbed. Drops account ids and
    other echoed fields; keeps the error code when the body has one."""
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, list) and err and isinstance(err[0], dict):
            err = err[0].get("error", err[0])
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err.get("status") or err)
            code = err.get("code") or err.get("status")
            if isinstance(code, (str, int)) and str(code) not in text:
                # After the message, not before: "invalid_api_key: Incorrect..."
                # reads to redact() as "api_key: <value>" and loses a word.
                text = f"{text} ({code})"
        else:
            text = str(err)
    except (ValueError, AttributeError):
        pass
    # Scrub before cutting, so a key is never left half-visible at the limit.
    return redact_provider_text(text)[:limit]


async def _sse_data(resp: httpx.Response) -> AsyncIterator[str | None]:
    """Mark event boundaries with None, including a missing final blank line."""
    async for line in resp.aiter_lines():
        if not line:
            yield None
        elif line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                break
            if data:
                yield data
    yield None


def retry_after(resp: httpx.Response) -> float | None:
    """The provider's `Retry-After` in seconds (delta form only), else None."""
    raw = resp.headers.get("retry-after", "").strip()
    try:
        wait = float(raw)
    except ValueError:
        return None
    return wait if wait >= 0 else None


def retry_delay(resp: httpx.Response | None, attempt: int) -> float | None:
    """Seconds to wait before retry `attempt` (1-based), or None to fail now.
    `resp` None: the connection failed before any response."""
    if attempt > MAX_RETRIES:
        return None
    backoff = BACKOFF_S * 2 ** (attempt - 1) * random.uniform(0.5, 1.0)
    if resp is None:
        return backoff
    if resp.status_code not in RETRYABLE_STATUS:
        return None
    wait = retry_after(resp)
    if resp.status_code == 429 and (wait is None or wait > MAX_RETRY_AFTER_S):
        return None
    if wait is not None:
        return None if wait > MAX_RETRY_AFTER_S else max(wait, backoff)
    return backoff


class ProviderHTTPError(ProviderError):
    """An HTTP error status from a provider, after any retries."""

    def __init__(self, message: str, status: int, retries: int = 0) -> None:
        super().__init__(message)
        self.status = status
        self.retries = retries


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming | None = None,
    base_url: str = "",
) -> AsyncIterator[dict[str, Any]]:
    """POST `payload` and yield each SSE `data:` JSON object as it arrives."""
    c = client(base_url or _origin(url))
    attempt = 0
    while True:
        try:
            async with c.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code < 400:
                    if timing:
                        timing.mark_headers()
                    async for event in _events(resp):
                        yield event
                    return
                body = await resp.aread()
                attempt += 1
                delay = retry_delay(resp, attempt)
                if delay is None:
                    retried = f" after {attempt - 1} retries" if attempt > 1 else ""
                    raise ProviderHTTPError(
                        f"HTTP {resp.status_code} from {httpx.URL(url).host}{retried}: {_safe_error_text(body)}",
                        resp.status_code,
                        attempt - 1,
                    )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # Nothing was sent to the model: the request can be made again.
            attempt += 1
            delay = retry_delay(None, attempt)
            if delay is None:
                raise ProviderError(f"cannot reach {httpx.URL(url).host}: {type(exc).__name__}") from exc
        await asyncio.sleep(delay)


async def _events(resp: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Each SSE `data:` JSON object of a successful response."""
    pending: list[str] = []
    async for data in _sse_data(resp):
        if data is None:
            if not pending:
                continue
            raw = "\n".join(pending)
            pending.clear()
        elif pending:
            pending.append(data)
            continue
        else:
            # Some compatible servers omit separators between complete objects.
            raw = data
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            # Only an incomplete first line can continue after a newline.
            if data is not None and exc.pos == len(raw):
                pending.append(data)
            continue
        if isinstance(event, dict):
            yield event


async def post_json(
    url: str, *, headers: dict[str, str], payload: dict[str, Any], base_url: str = "", timeout: float | None = None
) -> dict[str, Any]:
    c = client(base_url or _origin(url))
    resp = await c.post(url, headers=headers, json=payload, timeout=timeout or DEFAULT_TIMEOUT)
    if resp.status_code >= 400:
        raise ProviderError(f"HTTP {resp.status_code} from {httpx.URL(url).host}: {_safe_error_text(resp.content)}")
    return resp.json()
