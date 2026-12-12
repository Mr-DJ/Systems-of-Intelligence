import asyncio

import httpx

from ground_segment import daemon
from ground_segment.client import Client
from tests.dev3.test_daemon import BUY, OneShot, client

ok = lambda req: httpx.Response(200, json={"queued": 1})


def alerts(db, ref=None):
    q, args = "SELECT ref, message FROM decisions WHERE kind='alert'", ()
    if ref:
        q, args = q + " AND ref=?", (ref,)
    return db.execute(q, args).fetchall()


def test_halted_tick_records_nothing(db, spec):
    daemon.set_halt(db, "halt", "stop")
    assert daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True) == []
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0


def test_halted_sender_posts_nothing_until_resume(db, spec):
    daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True)
    daemon.set_halt(db, "halt", "stop")
    assert asyncio.run(daemon.send_once(db, client(ok))) is None
    assert db.execute("SELECT http_status FROM actions_sent").fetchone()[0] is None
    daemon.set_halt(db, "resume", "go")
    assert asyncio.run(daemon.send_once(db, client(ok))) == "m:fuel:10"


def test_halted_tick_still_resolves_receipts(db, spec, stream):
    policy = OneShot()
    daemon.tick_once(db, spec, policy, {"tick": 10}, armed=True)
    asyncio.run(daemon.send_once(db, client(ok)))
    daemon.set_halt(db, "halt", "stop")
    stream.receipt(11)
    daemon.tick_once(db, spec, policy, {"tick": 11}, armed=True)
    assert [r.outcome for r in policy.resolved] == ["done"]


def test_latest_halt_or_resume_row_wins(db):
    assert not daemon.is_halted(db)
    daemon.set_halt(db, "halt", "a")
    assert daemon.is_halted(db)
    daemon.set_halt(db, "resume", "b")
    assert not daemon.is_halted(db)
    daemon.set_halt(db, "halt", "c")
    assert daemon.is_halted(db)


def test_resume_lets_the_tick_record_again(db, spec):
    daemon.set_halt(db, "halt", "x")
    daemon.set_halt(db, "resume", "y")
    assert daemon.tick_once(db, spec, OneShot(), {"tick": 10}, armed=True) == ["m:fuel:10"]


def test_cli_writes_the_halt_and_resume_rows(tmp_path, monkeypatch):
    path = str(tmp_path / "g.db")
    monkeypatch.setenv("DB_PATH", path)
    daemon.main(["halt", "bad", "price"])
    daemon.main(["resume", "ok"])
    conn = daemon.open_db(path)
    rows = [tuple(r) for r in conn.execute("SELECT actor, kind, message FROM decisions ORDER BY id")]
    assert rows == [("operator", "halt", "bad price"), ("operator", "resume", "ok")]


def test_a_fresh_snapshot_acts(db, spec):
    assert daemon.tick_once(db, spec, OneShot(), {"tick": 10, "age_s": 1}, armed=True) == ["m:fuel:10"]
    assert alerts(db) == []


def test_a_stale_snapshot_skips_deciding_and_alerts_once(db, spec):
    stale = {"tick": 10, "age_s": daemon.STALE_AFTER_S + 5}
    for _ in range(5):
        assert daemon.tick_once(db, spec, OneShot(), stale, armed=True) == []
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0
    assert [r[0] for r in alerts(db)] == ["snapshot_stale"]


def test_a_stale_snapshot_still_resolves_receipts(db, spec, stream):
    policy = OneShot()
    daemon.tick_once(db, spec, policy, {"tick": 10}, armed=True)
    asyncio.run(daemon.send_once(db, client(ok)))
    stream.receipt(11)
    daemon.tick_once(db, spec, policy, {"tick": 11, "age_s": 99}, armed=True)
    assert [r.outcome for r in policy.resolved] == ["done"]


def test_recovery_alerts_once(db, spec):
    daemon.tick_once(db, spec, OneShot(), {"tick": 10, "age_s": 60}, armed=True)
    for t in (11, 12, 13):
        daemon.tick_once(db, spec, OneShot(), {"tick": t, "age_s": 1}, armed=True)
    assert [r[0] for r in alerts(db)] == ["snapshot_stale", "snapshot_fresh"]


def test_latest_telemetry_reports_its_age(db, stream):
    stream.pulse(10)
    assert daemon.latest_telemetry(db)["age_s"] <= 2
    db.execute("UPDATE stream_packets SET received_at = datetime('now', '-60 seconds')")
    assert daemon.latest_telemetry(db)["age_s"] >= 59


def test_the_same_invalid_intent_alerts_once_over_ten_ticks(db, spec):
    class Always(OneShot):
        def decide(self, snapshot, conn):
            return [daemon.Intent("m", "fuel", self.actions)]

    policy = Always([{**BUY, "surprise": 1}])
    for t in range(10, 20):
        daemon.tick_once(db, spec, policy, {"tick": t}, armed=True)
    assert len(alerts(db, "m:fuel")) == 1


def test_a_different_error_alerts_again(db, spec):
    class Always(OneShot):
        def decide(self, snapshot, conn):
            return [daemon.Intent("m", "fuel", self.actions)]

    policy = Always([{**BUY, "surprise": 1}])
    for t in (10, 11):
        daemon.tick_once(db, spec, policy, {"tick": t}, armed=True)
    policy.actions = [{**BUY, "other": 1}]
    for t in (12, 13):
        daemon.tick_once(db, spec, policy, {"tick": t}, armed=True)
    assert len(alerts(db, "m:fuel")) == 2
