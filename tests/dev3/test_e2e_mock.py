"""End to end against Dev 1's mock server: the real ingestor, the real armed daemon, one SQLite file.

Nothing here talks to the game: the mock binds 127.0.0.1 on a free port and the token is a dummy set
with monkeypatch. The mock sends `telemetry_pulse` packets only, never an `action_receipt`, so some tests
play the server's part by putting receipts (in the live wording) into the mock's stream ring; the
ingestor then records them exactly as it would record the server's.
"""
import asyncio
import contextlib
import functools
import json
import time

import pytest

from ground_segment import daemon, ingestor, missions
from ground_segment.client import Client
from ground_segment.ingestor import open_db
from mock.mock_server import MockWorld, running

TICK_MS = 150
MISSION = {"assembly_id": "asm-1", "destination_node": "leo_return", "launch_azimuth_deg": 90.0,
           "fuel": {"lox": 100.0}}


@pytest.fixture
def e2e(tmp_path, monkeypatch):
    """Mock on a free localhost port, env pointed at it; the real .env is never read."""
    world = MockWorld(ring_size=64)
    with running(world, tick_ms=TICK_MS) as srv:
        db_path = str(tmp_path / "ground.db")
        monkeypatch.setenv("SPACERACE_API_URL", srv.url)
        monkeypatch.setenv("SPACERACE_API_TOKEN", "sr-dummy-test-token")
        monkeypatch.setenv("DB_PATH", db_path)
        monkeypatch.setenv("CONTROL_ARMED", "1")
        monkeypatch.setattr(ingestor, "load_env", lambda: None)
        monkeypatch.setattr(daemon, "load_env", lambda: None)
        monkeypatch.setattr(daemon, "POLL_SECONDS", 0.03)
        # The mock's WS handler never answers a close frame, so a cancelled ingestor would wait out the
        # websockets default close_timeout (10 s) on every test.
        monkeypatch.setattr(ingestor.websockets, "connect",
                            functools.partial(ingestor.websockets.connect, close_timeout=0.1))
        conn = open_db(db_path)
        try:
            yield srv, conn
        finally:
            conn.close()


def run_async(coro, timeout=15.0):
    asyncio.run(asyncio.wait_for(coro, timeout))


async def until(cond, timeout=6.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.03)
    raise AssertionError(f"timed out waiting for {what}")


async def stop(*tasks):
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@contextlib.asynccontextmanager
async def ground(conn):
    """Ingestor + armed daemon as tasks; both cancelled on the way out."""
    ing = asyncio.ensure_future(ingestor.run_ingestor())
    dmn = asyncio.ensure_future(daemon.run())
    tasks = {"ingestor": ing, "daemon": dmn}
    try:
        await until(lambda: conn.execute("SELECT COUNT(*) FROM stream_packets").fetchone()[0] > 0, what="pulses")
        yield tasks
    finally:
        await stop(*tasks.values())


def inject(srv, kind, data):
    """Put a packet into the mock's stream from its own loop (the world is not thread safe)."""
    def put():
        w = srv.world
        w.seq += 1
        w.ring.append({"seq": w.seq, "tick": w.tick, "kind": kind, "data": {**data, "tick": w.tick}})
    srv.loop.call_soon_threadsafe(put)


def receipt(srv, summary, ok=True, created_id=None):
    inject(srv, "action_receipt", {"company_id": srv.world.company_id, "ok": ok, "summary": summary,
                                   "created_id": created_id})


def state(conn, mid="m1"):
    return missions.load(conn, mid).state


def sent(conn, mid="m1"):
    return conn.execute("SELECT idempotency_key, step, http_status, outcome FROM actions_sent WHERE mission = ? "
                        "ORDER BY rowid", (mid,)).fetchall()


def posted_keys(srv):
    return [p["idempotency_key"] for p in list(srv.world.actions)]


async def after_send(srv, conn, step):
    """Wait until the batch for `step` was answered, then one more mock tick, so receipts come after it."""
    await until(lambda: any(r[1] == step and r[2] == 200 for r in sent(conn)), what=f"{step} sent")
    t = srv.world.tick
    await until(lambda: srv.world.tick > t, what="next tick")


# ---------------------------------------------------------------- 1. start-up

def test_the_ingestor_records_mock_pulses_and_the_armed_daemon_starts_without_error(e2e):
    srv, conn = e2e

    async def go():
        async with ground(conn) as tasks:
            await until(lambda: conn.execute("SELECT COUNT(*) FROM stream_packets WHERE kind = 'telemetry_pulse'")
                        .fetchone()[0] >= 5, what="5 pulses")
            assert ingestor.STATE["connected"] is True
            assert daemon.latest_telemetry(conn)["tick"] > 0
            for name, task in tasks.items():
                assert not task.done(), f"{name} stopped: {task.exception() if task.done() else ''}"
    run_async(go())


# ---------------------------------------------------------------- 2. one mission as far as the mock goes

def test_the_fuel_batch_reaches_the_mock_once_and_with_no_receipt_from_the_mock_the_mission_holds(e2e):
    """The mock never emits action_receipt, so the batch can only time out. That is the mock's gap; the
    control loop does the right thing: one post, deterministic key, HOLD after RECEIPT_TIMEOUT_TICKS."""
    srv, conn = e2e

    async def go():
        async with ground(conn):
            missions.add(conn, "m1", MISSION)
            missions.approve(conn, "m1", "fuel")
            await until(lambda: state(conn) == "HOLD", timeout=8.0, what="HOLD")
        m = missions.load(conn, "m1")
        assert m.data["hold_reason"] == "fuel timeout: no receipt"
        rows = sent(conn)
        assert [(r[1], r[2], r[3]) for r in rows] == [("fuel", 200, "timeout")]
        key = rows[0][0]
        assert key.startswith("m1:fuel:") and int(key.rsplit(":", 1)[1]) > 0
        assert posted_keys(srv) == [key]
        body = srv.world.actions[0]
        assert body["actions"] == [
            {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 100.0},
            {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 100.0}]
        assert set(body) == {"actions", "idempotency_key"}
    run_async(go())


def test_with_receipts_in_the_stream_the_mission_fuels_launches_and_then_waits_for_an_assembly_the_mock_never_lists(e2e):
    srv, conn = e2e

    async def go():
        async with ground(conn):
            missions.add(conn, "m1", MISSION)
            missions.approve(conn, "m1", "fuel")
            await after_send(srv, conn, "fuel")
            receipt(srv, "bought 100.00t lox at earth_cape_canaveral for $13300 ($133/t)")
            receipt(srv, "refueled asm-1 at earth_cape_canaveral: onboard now 100.00t total")
            await until(lambda: state(conn) == "AWAITING_WEATHER", what="AWAITING_WEATHER")
            assert sent(conn)[0][3] == "done"

            missions.approve(conn, "m1", "launch")
            await after_send(srv, conn, "launch")
            receipt(srv, "Launched asm-1 -> leo_return (azimuth 90.0 deg, transit tr-1)", created_id="tr-1")
            await until(lambda: state(conn) == "LAUNCHED", what="LAUNCHED")
            m = missions.load(conn, "m1")
            assert m.data["transit_id"] == "tr-1"
            # Where it stops: mock pulses always have assemblies == [], so asm-1 is never seen in transit
            # or at leo_return; after MISSING_ASSEMBLY_TICKS the mission would go to HOLD.
            t = srv.world.tick
            await until(lambda: srv.world.tick >= t + 5, what="5 more ticks")
            assert state(conn) == "LAUNCHED"
        launch = srv.world.actions[1]["actions"]
        assert launch == [{"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "leo_return",
                           "launch_azimuth_deg": 90.0}]
        assert len(posted_keys(srv)) == len(set(posted_keys(srv))) == 2
    run_async(go())


# ---------------------------------------------------------------- 4. restart mid-mission

def test_a_daemon_killed_and_restarted_mid_mission_posts_nothing_twice_and_buys_once(e2e):
    srv, conn = e2e

    async def go():
        async with ground(conn) as tasks:
            missions.add(conn, "m1", MISSION)
            missions.approve(conn, "m1", "fuel")
            await after_send(srv, conn, "fuel")
            await stop(tasks["daemon"])  # killed while the fuel batch waits for its receipts
            tasks["daemon"] = asyncio.ensure_future(daemon.run())
            t = srv.world.tick
            await until(lambda: srv.world.tick >= t + 3, what="3 ticks with the new daemon")
            receipt(srv, "bought 100.00t lox at earth_cape_canaveral for $13300 ($133/t)")
            receipt(srv, "refueled asm-1 at earth_cape_canaveral: onboard now 100.00t total")
            await until(lambda: state(conn) == "AWAITING_WEATHER", what="AWAITING_WEATHER")
            await stop(tasks["daemon"])  # and again after the purchase closed
            tasks["daemon"] = asyncio.ensure_future(daemon.run())
            t = srv.world.tick
            await until(lambda: srv.world.tick >= t + 4, what="4 ticks with the third daemon")
            assert not tasks["daemon"].done()
        keys = posted_keys(srv)
        assert len(keys) == 1 and keys[0].startswith("m1:fuel:")
        buys = [a for p in srv.world.actions for a in p["actions"] if a["kind"] == "spot_trade"]
        assert len(buys) == 1
        assert state(conn) == "AWAITING_WEATHER"
        assert [(r[1], r[3]) for r in sent(conn)] == [("fuel", "done")]
    run_async(go())


# ---------------------------------------------------------------- 3. shapes: mock vs control loop

def test_mock_pulses_carry_the_fields_the_missions_read_except_assemblies(e2e):
    srv, conn = e2e

    async def go():
        async with ground(conn):
            await until(lambda: daemon.latest_telemetry(conn) is not None, what="a pulse")
    run_async(go())
    snap = daemon.latest_telemetry(conn)
    assert isinstance(snap["cash"], float) and snap["cash"] > missions.CASH_FLOOR
    assert snap["home_weather"]["clearance"] == "clear"
    assert snap["assemblies"] == []
    if not snap["assemblies"]:
        pytest.skip("MOCK GAP: telemetry_pulse.assemblies is always [], so assembly_id/node_id/in_transit/"
                    "label/health are never exercised and no mission can get past LAUNCHED")


def test_the_mock_acks_a_batch_with_the_icd_shape(e2e):
    srv, _ = e2e

    async def go():
        client = Client.from_env()
        try:
            status, body = await client.post_actions("e2e:ack:1", [{"kind": "cancel_market_order", "order_id": "o-1"}])
        finally:
            await client.aclose()
        assert status == 200
        assert body == {"ok": True, "company_id": srv.world.company_id, "queued": 1, "deduplicated": False}
    run_async(go())


# ---------------------------------------------------------------- 5. same key twice

def test_the_same_idempotency_key_posted_twice_is_deduplicated_by_the_server(e2e):
    """PROTOCOL_ICD §2: a duplicate key returns queued 0, deduplicated true. The control loop relies on it
    (send_once/mark_sent/reconcile all have a deduplicated branch, unit-tested in test_dispatcher)."""
    srv, _ = e2e
    answers = []

    async def go():
        client = Client.from_env()
        try:
            for _ in range(2):
                answers.append(await client.post_actions(
                    "e2e:dup:1", [{"kind": "cancel_market_order", "order_id": "o-1"}]))
        finally:
            await client.aclose()
    run_async(go())
    assert answers[0] == (200, {"ok": True, "company_id": srv.world.company_id, "queued": 1, "deduplicated": False})
    second = answers[1][1]
    if second.get("deduplicated") is not True:
        assert len(srv.world.actions) == 2  # the mock queued it again
        pytest.skip(f"MOCK GAP: a repeated idempotency_key is queued again ({json.dumps(second)}); "
                    "the ICD says queued 0, deduplicated true")
    assert second["queued"] == 0
