"""The status page shows NEV, cash and the decision log to judges, and /status keeps serving JSON.
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import json
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment import ingestor, supervisor  # noqa: E402

HOSTILE = '<script>alert("x")</script> & "quoted" <img src=x onerror=alert(1)>'


@pytest.fixture
def live_db(tmp_path, monkeypatch):
    """A recorded DB like the live one: 3 pulses, 2 decisions, 1 failed receipt; stream connected."""
    path = tmp_path / "ground_segment.db"
    monkeypatch.setenv("DB_PATH", str(path))
    conn = ingestor.open_db(str(path))
    conn.execute("INSERT INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, 9, 103)")
    for seq, tick, cash in ((101, 3663, 2717662.0), (102, 3664, 2717662.0), (103, 3665, 2717640.47)):
        pulse = {"cash": cash, "credit_debt": 0.0, "orbital_compute_revenue_usd": 518972.69,
                 "beamed_power_revenue_usd": 0.0, "home_weather": {"clearance": "scrub"}, "assemblies": [{}]}
        conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (9,?,?,?,?)",
                     (seq, tick, "telemetry_pulse", json.dumps(pulse)))
    conn.execute("INSERT INTO decisions (tick, actor, kind, message) VALUES (3625, 'strategist', 'recommendation', "
                 "'Hold: no launches to sso_polar')")
    conn.execute("INSERT INTO decisions (tick, actor, kind, message) VALUES (3626, 'strategist', 'alert', ?)",
                 (HOSTILE,))
    conn.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                 "VALUES (9, 90, 3153, 0, 'site autonomy compile error', '{}')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(supervisor, "SERVICES", {"ingestor": {"state": "running", "restarts": 0}})
    monkeypatch.setattr(supervisor, "WHOAMI", {"fetched_at": time.time() - 40, "error": None, "data": {
        "name": "Kevin Swarm", "tick": 3649, "net_economic_value": 3023089.04,
        "physical_off_earth_assets_value": 12427.8}})
    monkeypatch.setattr(ingestor, "STATE", {"connected": True, "last_packet_at": time.time() - 1.0,
                                            "last_error": None, "reconnects": 0})
    monkeypatch.setattr(supervisor, "_SNAPSHOT", {"at": 0.0, "status": None, "decisions": [],
                                                  "decisions_error": None})
    return path


def test_status_json_leads_with_health_and_money_and_keeps_every_old_key(live_db):
    st = supervisor.status()
    assert list(st)[:5] == ["healthy", "last_tick", "cash", "nev", "cash_trend"]
    assert st["healthy"] is True and st["cash"] == 2717640.47 and st["nev"] == 3023089.04
    assert st["cash_trend"]["usd_per_tick"] == round((2717640.47 - 2717662.0) / 2, 2)
    for key in ("uptime_s", "services", "recent_decisions", "directives_by_status", "receipts_failed",
                "receipts_total", "recent_failed_receipts", "stream_epoch", "last_seq", "cursor_updated_at",
                "packets_by_kind", "stream_gaps", "recent_flights", "credit_debt", "orbital_compute_revenue_usd",
                "beamed_power_revenue_usd", "home_weather", "assemblies", "whoami", "stream"):
        assert key in st, key
    newest = st["recent_decisions"][0]
    assert newest["tick"] == 3626 and newest["kind"] == "alert" and newest["created_at"]
    json.dumps(st, default=str)  # still serialisable


def test_page_shows_nev_cash_and_decisions_newest_first(live_db):
    st = supervisor.status()
    page = supervisor.render_dashboard(st, supervisor.decision_log())
    assert "Kevin Swarm ground segment" in page
    assert "$3,023,089" in page and "$2,717,640" in page       # NEV and cash, to the dollar
    per_tick = st["cash_trend"]["usd_per_tick"]                 # about -10.77: a drop, shown with its sign
    assert per_tick < 0 and f"−${abs(per_tick):,.2f}" in page
    assert "Healthy" in page and "Not healthy" not in page
    assert page.index("Net economic value") < page.index("Decision log") < page.index("Services")
    assert page.index("3626") < page.index("Hold: no launches to sso_polar")  # newest decision first
    assert "site autonomy compile error" in page and "1 failed" in page


def test_page_escapes_text_from_the_db(live_db):
    page = supervisor.render_dashboard(supervisor.status(), supervisor.decision_log())
    assert "<script>alert" not in page and "<img src=x" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &quot;quoted&quot;" in page


def test_page_says_why_it_is_not_healthy(live_db, monkeypatch):
    monkeypatch.setattr(ingestor, "STATE", {"connected": False, "last_packet_at": time.time() - 95,
                                            "last_error": "ConnectionClosed", "reconnects": 3})
    monkeypatch.setattr(supervisor, "SERVICES", {"ingestor": {"state": "restarting", "restarts": 3,
                                                              "last_error": "boom <b>"}})
    st = supervisor.status()
    assert st["healthy"] is False
    problems = supervisor.health_problems(st)
    assert "ingestor is restarting" in problems and "stream not connected" in problems
    assert any(p.startswith("no stream packet for 9") for p in problems)
    page = supervisor.render_dashboard(st, [])
    assert "Not healthy" in page and "stream not connected" in page and "boom &lt;b&gt;" in page
    assert "No decisions recorded yet." in page


def test_page_renders_with_no_database_and_no_whoami(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "missing" / "nothing.db"))
    monkeypatch.setattr(supervisor, "SERVICES", {})
    monkeypatch.setattr(supervisor, "WHOAMI", {"fetched_at": None, "error": "polling off", "data": {}})
    monkeypatch.setattr(ingestor, "STATE", {"connected": False, "last_packet_at": None, "last_error": None,
                                            "reconnects": 0})
    st = supervisor.status()
    assert "db_error" in st and st["healthy"] is False
    with pytest.raises(sqlite3.Error):
        supervisor.decision_log()
    page = supervisor.render_dashboard(st, [])
    assert "Not healthy" in page and "not known" in page and "database:" in page
    assert supervisor.render_dashboard({}, [])  # even an empty status renders


def test_unreadable_decision_log_is_not_shown_as_empty_and_keeps_the_last_copy(live_db, monkeypatch):
    _, decisions, error = supervisor.snapshot()
    assert len(decisions) == 2 and error is None

    def locked(limit=0):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(supervisor, "decision_log", locked)
    monkeypatch.setitem(supervisor._SNAPSHOT, "at", 0.0)
    st, decisions, error = supervisor.snapshot()
    assert len(decisions) == 2 and "database is locked" in error  # last good copy kept, error reported
    page = supervisor.render_dashboard(st, decisions, error)
    assert "could not be read just now" in page and "Showing the last copy." in page
    assert "Hold: no launches to sso_polar" in page and "No decisions recorded yet." not in page
    page = supervisor.render_dashboard(st, [], error)
    assert "could not be read just now" in page and "No decisions recorded yet." not in page


def test_money_rounds_before_it_takes_a_sign():
    assert supervisor._usd(-0.004, True) == "$0.00" and supervisor._usd(-0.4) == "$0"
    assert supervisor._usd(-0.32, True) == "−$0.32" and supervisor._usd(-1234.5) == "−$1,234"
    assert supervisor._usd(2717640.47) == "$2,717,640" and supervisor._usd(None) == "not known"


def test_http_routes_page_is_html_and_status_is_json(live_db):
    server = ThreadingHTTPServer(("127.0.0.1", 0), supervisor.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        for path in ("/", "/dashboard", "/dashboard?x=1"):
            with urllib.request.urlopen(base + path, timeout=3) as r:
                assert r.headers["Content-Type"].startswith("text/html"), path
                assert "$3,023,089" in r.read().decode(), path
        for path in ("/status", "/health", "/status/"):
            with urllib.request.urlopen(base + path, timeout=3) as r:
                assert r.headers["Content-Type"] == "application/json", path
                assert json.loads(r.read())["cash"] == 2717640.47, path
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/nope", timeout=3)
        assert err.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_snapshot_reads_the_db_once_per_ttl(live_db, monkeypatch):
    calls = []
    real = supervisor.status
    monkeypatch.setattr(supervisor, "status", lambda: calls.append(1) or real())
    first = supervisor.snapshot()
    assert supervisor.snapshot()[0] is first[0] and len(calls) == 1
    monkeypatch.setitem(supervisor._SNAPSHOT, "at", time.time() - supervisor.SNAPSHOT_TTL_S - 0.1)
    supervisor.snapshot()
    assert len(calls) == 2
