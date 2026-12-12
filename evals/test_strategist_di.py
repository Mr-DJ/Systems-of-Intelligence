"""Offline checks for the strategist's Durable Intelligence proxy client (no network)."""
import asyncio
import json

import httpx2 as httpx  # the anthropic SDK's HTTP stack
import pytest

from ground_segment import strategist as S

PROXY = "https://di.example.test/v1/proxy/anthropic"
READ = {"summary": "ok", "biggest_risk": "none", "recommendations": []}


def _ok_body():
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-fable-5-2",
            "content": [{"type": "text", "text": json.dumps(READ)}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


@pytest.fixture
def di_env(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DI_ANTHROPIC_PROXY_URL", PROXY)
    monkeypatch.setenv("DI_API_KEY", "dik_test")
    monkeypatch.setenv("DI_PROJECT", "prj_test")


def test_di_configured_needs_all_three(di_env, monkeypatch):
    assert S.di_configured()
    monkeypatch.delenv("DI_PROJECT")
    assert not S.di_configured()


def test_proxy_path_rewrite_and_headers(di_env):
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json=_ok_body())

    client = S.make_di_client(httpx.MockTransport(handler))
    out = asyncio.run(S.ask_claude(client, {"tick": 1}, "claude-fable-5-2"))
    assert out["summary"] == "ok"
    (req,) = seen
    assert req.url.host == "di.example.test"
    assert req.url.path == "/v1/proxy/anthropic/messages"
    assert req.headers["DI-Project"] == "prj_test"
    assert req.headers["x-api-key"] == "dik_test"
    assert req.headers["Authorization"] == "Bearer dik_test"


def test_falls_back_to_direct_on_503(di_env):
    proxy_calls, direct_calls = [], []

    def proxy(req):
        proxy_calls.append(req)
        return httpx.Response(503, json={"type": "error", "error": {"type": "overloaded_error",
                                                                       "message": "Upstream circuit is open"}})

    def direct(req):
        direct_calls.append(req)
        return httpx.Response(200, json=_ok_body())

    import anthropic
    client = S.make_di_client(httpx.MockTransport(proxy))
    client = client.with_options(max_retries=0)
    client._direct_fallback = anthropic.AsyncAnthropic(
        api_key="sk-test", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(direct)))
    out = asyncio.run(S.ask_claude(client, {"tick": 1}, "claude-fable-5-2"))
    assert out["summary"] == "ok"
    assert len(proxy_calls) == 1 and len(direct_calls) == 1
    assert direct_calls[0].url.host == "api.anthropic.com"
    assert "DI-Project" not in direct_calls[0].headers


def test_503_without_fallback_raises(di_env):
    import anthropic
    client = S.make_di_client(httpx.MockTransport(lambda r: httpx.Response(503, json={})))
    client = client.with_options(max_retries=0)
    with pytest.raises(anthropic.APIStatusError):
        asyncio.run(S.ask_claude(client, {"tick": 1}, "claude-fable-5-2"))


def test_4xx_does_not_fall_back(di_env):
    import anthropic
    direct_calls = []
    client = S.make_di_client(httpx.MockTransport(lambda r: httpx.Response(400, json={}))).with_options(max_retries=0)
    client._direct_fallback = anthropic.AsyncAnthropic(
        api_key="sk-test", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: direct_calls.append(r))))
    with pytest.raises(anthropic.BadRequestError):
        asyncio.run(S.ask_claude(client, {"tick": 1}, "claude-fable-5-2"))
    assert direct_calls == []


def test_make_client_without_di_is_unchanged(monkeypatch):
    for k in ("DI_ANTHROPIC_PROXY_URL", "DI_API_KEY", "DI_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    c = S.make_client()
    assert c is not None and getattr(c, "_direct_fallback", None) is None
    assert "di." not in str(c.base_url)


def test_make_client_di_attaches_direct_fallback(di_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    c = S.make_client()
    assert str(c.base_url).startswith(PROXY)
    assert c._direct_fallback is not None
