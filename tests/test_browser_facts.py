"""Browser facts over local CDP from Glidepath's own profile. A fake CDP
endpoint (local HTTP list plus WebSocket pages); no browser is started."""

import asyncio
import json
import socket
from contextlib import asynccontextmanager

import pytest

from glidepath import browser
from glidepath.browser import PageState, Reader

YT = dict(
    url="https://www.youtube.com/results?search_query=tame+impala",
    title="tame impala - YouTube",
    visible=True,
    focused=True,
    selection="",
    media=[dict(kind="video", paused=False, ended=False, time=12)],
    fields=[
        dict(name="Search", type="text", filled=True),
        dict(name="Password", type="password", filled=False),
        dict(name="Remember me", type="checkbox", checked=True),
    ],
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@asynccontextmanager
async def fake_cdp(pages):
    """pages: {target_id: page state dict, or None for a page that never answers}."""
    from websockets.asyncio.server import serve
    from websockets.datastructures import Headers
    from websockets.http11 import Response

    port = free_port()
    sent = []

    def http(connection, request):
        if request.path == "/json/list":
            body = json.dumps(
                [
                    dict(id=t, type="page", url="x", webSocketDebuggerUrl=f"ws://127.0.0.1:{port}/devtools/page/{t}")
                    for t in pages
                ]
                + [dict(id="sw", type="service_worker", webSocketDebuggerUrl=f"ws://127.0.0.1:{port}/devtools/sw")]
            ).encode()
            return Response(200, "OK", Headers({"Content-Type": "application/json"}), body)
        return None

    async def page(ws):
        target = ws.request.path.rsplit("/", 1)[-1]
        async for raw in ws:
            msg = json.loads(raw)
            sent.append(msg)
            state = pages.get(target)
            if state is None:
                await asyncio.sleep(5)  # a hung page
                continue
            await ws.send(json.dumps(dict(id=msg["id"], result=dict(result=dict(type="object", value=state)))))

    async with serve(page, "127.0.0.1", port, process_request=http):
        yield port, sent


def read(pages, **kw):
    async def go():
        async with fake_cdp(pages) as (port, sent):
            page = await Reader("unused", port=port).front(**kw)
            return page, sent

    return asyncio.run(go())


def test_the_focused_page_reports_address_media_and_which_fields_are_filled_never_their_values():
    page, sent = read({"bg": dict(YT, focused=False, url="https://example.com/"), "yt": YT})
    assert page.url.startswith("https://www.youtube.com/results") and page.playing
    facts = page.facts()
    assert "search_query tame impala" in facts and "media playing" in facts
    assert "search filled" in facts and "remember me checked" in facts
    assert all("value" not in f for f in page.fields)
    # One fixed, read-only expression per page; nothing else was sent.
    assert {m["method"] for m in sent} == {"Runtime.evaluate"}
    assert all(m["params"]["expression"] == browser.PAGE_STATE for m in sent)


def test_the_page_expression_never_reads_a_value_out():
    # It returns filled/checked/selected, never .value as data.
    assert "value:" not in browser.PAGE_STATE and "f.value" not in browser.PAGE_STATE
    assert 'type !== "password"' in browser.PAGE_STATE


def test_a_browser_behind_another_app_says_nothing():
    page, _ = read({"yt": dict(YT, focused=False)})
    assert page is None
    page, _ = read({"yt": dict(YT, focused=False)}, focused_only=False)
    assert page is not None


def test_a_hung_page_or_no_browser_reads_as_nothing_quickly(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "READ_TIMEOUT_S", 0.2)
    page, _ = read({"hung": None})
    assert page is None
    assert asyncio.run(Reader(str(tmp_path)).front()) is None  # no DevToolsActivePort: never reads


def test_only_glidepaths_own_profile_port_is_read(tmp_path):
    assert browser.debug_port(str(tmp_path)) is None
    profile = browser.profile_dir(str(tmp_path))
    profile.mkdir()
    (profile / "DevToolsActivePort").write_text("9333\n/devtools/browser/abc\n", encoding="utf-8")
    assert browser.debug_port(str(tmp_path)) == 9333
    (profile / "DevToolsActivePort").write_text("not a port\n", encoding="utf-8")
    assert browser.debug_port(str(tmp_path)) is None


def test_no_method_outside_the_allowlist_is_ever_sent():
    with pytest.raises(PermissionError):
        asyncio.run(Reader("x", port=1)._call("ws://127.0.0.1:1/x", "Input.dispatchKeyEvent", {}))
    with pytest.raises(PermissionError):
        asyncio.run(Reader("x", port=1)._call("ws://127.0.0.1:1/x", "Page.navigate", {"url": "https://a.b"}))


def test_start_uses_its_own_profile_and_a_local_port(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(browser.subprocess, "Popen", lambda args, **kw: seen.append(args))
    browser.start(str(tmp_path), exe="C:/b/msedge.exe", headless=True)
    args = seen[0]
    assert f"--user-data-dir={browser.profile_dir(str(tmp_path))}" in args
    assert "--remote-debugging-address=127.0.0.1" in args and "--remote-debugging-port=0" in args


def test_facts_without_media_or_query():
    facts = PageState(url="https://example.com/", title="Example Domain", visible=True, focused=True).facts()
    assert facts == ["https://example.com/", "example domain"]
