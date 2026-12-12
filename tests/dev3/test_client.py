import asyncio
import json

import httpx
import pytest

from ground_segment.client import Client


def make(handler):
    return Client("https://example.test/", "sr-secret", transport=httpx.MockTransport(handler), backoff_s=(0, 0, 0))


def run(coro):
    return asyncio.run(coro)


def test_actions_carry_the_key_and_auth_and_return_queued():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"ok": True, "queued": 1, "deduplicated": False})

    status, body = run(make(handler).post_actions("m:fuel:10", [{"kind": "spot_trade"}]))
    assert (status, body["queued"]) == (200, 1)
    assert seen[0].url.path == "/v1/company/actions" and seen[0].headers["authorization"] == "Bearer sr-secret"
    assert json.loads(seen[0].content) == {"actions": [{"kind": "spot_trade"}], "idempotency_key": "m:fuel:10"}


def test_actions_are_retried_with_the_same_key_on_503_and_resets():
    bodies = []

    def handler(req):
        bodies.append(req.content)
        if len(bodies) == 1:
            raise httpx.ConnectError("reset")
        if len(bodies) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True, "queued": 0, "deduplicated": True})

    status, body = run(make(handler).post_actions("m:fuel:10", [{"kind": "spot_trade"}]))
    assert status == 200 and body["deduplicated"] is True
    assert len(bodies) == 3 and len(set(bodies)) == 1


def test_a_400_is_not_retried():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(400, json={"error": "unknown field"})

    assert run(make(handler).post_actions("k", [{}]))[0] == 400
    assert len(calls) == 1


def test_retries_stop_after_three_backoffs():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(429, json={"error": "rate_limited"})

    assert run(make(handler).post_actions("k", [{}]))[0] == 429
    assert len(calls) == 4


def test_actions_without_a_key_are_never_posted():
    with pytest.raises(ValueError):
        run(make(lambda req: httpx.Response(200, json={})).post_actions("", [{}]))


def test_missing_token_or_url_is_refused():
    with pytest.raises(ValueError):
        Client("https://example.test", "")


def test_there_is_no_way_to_call_paid_or_metered_endpoints():
    public = [n for n in dir(Client) if not n.startswith("_")]
    assert sorted(public) == ["aclose", "from_env", "listings", "post_actions", "whoami"]  # listings: a free public GET
