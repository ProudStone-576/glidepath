"""Bounded retries of a model request before anything streams. No network."""

import asyncio

import httpx
import pytest

from glidepath.providers import _http
from glidepath.providers.base import ProviderError

URL = "https://models.example.test/v1/chat"
OK = b'data: {"text": "click #1"}\n\ndata: [DONE]\n\n'


def serve(monkeypatch, replies):
    """Answer each request with the next (status, headers, body); count them."""
    calls = []

    def handler(request):
        status, headers, body = replies[min(len(calls), len(replies) - 1)]
        calls.append(request)
        return httpx.Response(status, headers=headers, content=body)

    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(_http, "client", lambda base_url="": mock)
    monkeypatch.setattr(_http, "BACKOFF_S", 0.001)
    return calls


def stream():
    async def go():
        return [e async for e in _http.sse_json(URL, headers={}, payload={})]

    return asyncio.run(go())


def test_a_passing_server_error_is_retried_and_the_answer_streams_once(monkeypatch):
    calls = serve(monkeypatch, [(503, {}, b"busy"), (502, {}, b"bad gateway"), (200, {}, OK)])
    assert stream() == [{"text": "click #1"}]
    assert len(calls) == 3


def test_retries_are_bounded(monkeypatch):
    calls = serve(monkeypatch, [(503, {}, b'{"error": {"message": "overloaded"}}')])
    with pytest.raises(_http.ProviderHTTPError) as err:
        stream()
    assert len(calls) == 1 + _http.MAX_RETRIES
    assert err.value.status == 503 and err.value.retries == _http.MAX_RETRIES
    assert "after 2 retries" in str(err.value) and "overloaded" in str(err.value)


@pytest.mark.parametrize(
    "headers",
    [{}, {"retry-after": "60"}, {"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}],
)
def test_a_quota_429_fails_at_once_without_spending_more_requests(monkeypatch, headers):
    """The user's rule: on 429, do not keep consuming quota."""
    calls = serve(monkeypatch, [(429, headers, b'{"error": {"status": "RESOURCE_EXHAUSTED"}}'), (200, {}, OK)])
    with pytest.raises(_http.ProviderHTTPError) as err:
        stream()
    assert len(calls) == 1 and err.value.status == 429


def test_a_429_with_a_short_retry_after_waits_that_long_and_retries(monkeypatch):
    calls = serve(monkeypatch, [(429, {"retry-after": "0"}, b"slow down"), (200, {}, OK)])
    assert stream() == [{"text": "click #1"}]
    assert len(calls) == 2


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_a_rejected_request_is_not_repeated(monkeypatch, status):
    calls = serve(monkeypatch, [(status, {}, b'{"error": {"message": "no"}}'), (200, {}, OK)])
    with pytest.raises(ProviderError):
        stream()
    assert len(calls) == 1


def test_a_long_server_retry_after_is_not_waited_for(monkeypatch):
    calls = serve(monkeypatch, [(503, {"retry-after": "120"}, b"maintenance"), (200, {}, OK)])
    with pytest.raises(_http.ProviderHTTPError):
        stream()
    assert len(calls) == 1


def test_an_unreachable_server_is_tried_again_then_reported_without_its_path(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("refused", request=request)

    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(_http, "client", lambda base_url="": mock)
    monkeypatch.setattr(_http, "BACKOFF_S", 0.001)
    with pytest.raises(ProviderError) as err:
        stream()
    assert len(calls) == 1 + _http.MAX_RETRIES
    assert "models.example.test" in str(err.value) and "/v1/chat" not in str(err.value)


def test_nothing_is_repeated_once_the_answer_has_started(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=b'data: {"text": "type #1 \\"hi\\""}\n\n' + b"data: {broken")

    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(_http, "client", lambda base_url="": mock)
    assert stream() == [{"text": 'type #1 "hi"'}]
    assert len(calls) == 1
