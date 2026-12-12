import asyncio

import httpx

from ground_segment import daemon, dispatcher
from ground_segment.client import Client

BUY = {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 10.0}


class OneShot:
    """Wants one fuel purchase, once."""

    def __init__(self, actions=None):
        self.actions, self.resolved, self.asked = actions or [BUY], [], False

    def decide(self, snapshot, conn):
        if self.asked:
            return []
        self.asked = True
        return [daemon.Intent("m", "fuel", self.actions)]

    def on_resolved(self, resolved, conn):
        self.resolved.append(resolved)


def client(handler):
    return Client("https://example.test", "sr-secret", transport=httpx.MockTransport(handler), backoff_s=(0, 0, 0))


def test_dry_run_records_and_sends_nothing(db, spec):
    assert daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=False) == []
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0


def test_armed_tick_records_then_sender_posts_then_receipt_closes_it(db, spec, stream):
    policy, posted = OneShot(), []

    def handler(req):
        posted.append(req)
        return httpx.Response(200, json={"ok": True, "queued": 1, "deduplicated": False})

    stream.pulse(10)
    assert daemon.tick_once(db, spec, policy, daemon.latest_telemetry(db), armed=True) == ["m:fuel:10"]
    assert asyncio.run(daemon.send_once(db, client(handler))) == "m:fuel:10"
    assert asyncio.run(daemon.send_once(db, client(handler))) is None and len(posted) == 1
    stream.receipt(11, summary="Bought 10 t lox")
    stream.pulse(11)
    daemon.tick_once(db, spec, policy, daemon.latest_telemetry(db), armed=True)
    assert [r.outcome for r in policy.resolved] == ["done"]
    assert db.execute("SELECT http_status, outcome FROM actions_sent").fetchone()[:] == (200, "done")


def test_an_invalid_intent_is_alerted_and_never_recorded(db, spec):
    policy = OneShot([{**BUY, "surprise": 1}])
    assert daemon.tick_once(db, spec, policy, {"tick": 10}, armed=True) == []
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0
    assert "unknown field" in db.execute("SELECT message FROM decisions WHERE kind='alert'").fetchone()[0]


def test_a_failed_receipt_raises_an_alert(db, spec, stream):
    policy = OneShot()
    daemon.tick_once(db, spec, policy, {"tick": 10}, armed=True)
    asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(200, json={"queued": 1}))))
    stream.receipt(11, ok=False, summary="insufficient cash")
    daemon.tick_once(db, spec, policy, {"tick": 11}, armed=True)
    assert "insufficient cash" in db.execute("SELECT message FROM decisions WHERE kind='alert'").fetchone()[0]


def test_server_unavailable_leaves_the_batch_for_the_next_pass(db, spec):
    daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True)
    assert asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(503)))) is None
    assert db.execute("SELECT http_status, outcome FROM actions_sent").fetchone()[:] == (None, None)
    assert asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(200, json={"queued": 1})))) == "m:fuel:10"


def test_a_400_from_the_server_fails_the_batch_with_an_alert(db, spec):
    daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True)
    asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(400, json={"error": "bad"}))))
    assert db.execute("SELECT http_status, outcome FROM actions_sent").fetchone()[:] == (400, "failed")
    assert db.execute("SELECT COUNT(*) FROM decisions WHERE kind='alert'").fetchone()[0] == 1


def test_a_500_is_not_written_off_because_the_server_may_have_queued_it(db, spec):
    daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True)
    assert asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(500)))) is None
    assert db.execute("SELECT http_status, outcome FROM actions_sent").fetchone()[:] == (None, None)


def test_dry_run_starts_without_a_token(monkeypatch, tmp_path):
    monkeypatch.setenv("SPACERACE_API_TOKEN", "")
    monkeypatch.setenv("SPACERACE_API_URL", "")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(daemon, "load_env", lambda: None)
    monkeypatch.setattr(daemon.dispatcher, "load_spec", lambda: {"actions": {}, "enums": {}})

    async def go():
        try:
            await asyncio.wait_for(daemon.run(daemon.NoopPolicy(), armed=False), timeout=0.3)
        except asyncio.TimeoutError:
            return "still running"

    assert asyncio.run(go()) == "still running"
