"""A supervisor restart (every redeploy is one) must not buy a fresh Claude read.
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import asyncio
import json
import math
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment import strategist as S  # noqa: E402

SCHEMA = (Path(S.__file__).parent / "schema.sql").read_text()
MACRO = {"tick": 1100, "sectors": {
    "orbital_compute": {"tick_world_supply": 250.0, "demand_capacity": 95.0, "clearing_price_usd": 227.0,
                        "base_price_usd": 620.0},
    "beamed_energy": {"tick_world_supply": 30.0, "demand_capacity": 121.0, "clearing_price_usd": 412.0,
                      "base_price_usd": 480.0}}}
READ = {"summary": "Hold.", "biggest_risk": "None.", "recommendations": []}


def make_db(path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for i, (tick, cash) in enumerate(((1000, 2_800_000), (1010, 2_799_000))):
        pulse = {"cash": cash, "credit_debt": 0, "orbital_compute_revenue_usd": 0, "beamed_power_revenue_usd": 0,
                 "home_weather": {"clearance": "clear"}, "assemblies": [{"label": "Lifter-4", "health": 1.0}]}
        conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (7,?,?,?,?)",
                     (i + 1, tick, "telemetry_pulse", json.dumps(pulse)))
    conn.commit()
    return conn


class FakeClient:
    def __init__(self):
        self.calls = 0
        outer = self

        async def create(**kw):
            outer.calls += 1
            return SimpleNamespace(stop_reason="end_turn", stop_details=None, model="claude-fable-5-2",
                                   content=[SimpleNamespace(type="text", text=json.dumps(READ))])
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))


def test_no_earlier_read_means_ask_at_once(tmp_path):
    assert S.restore_last_llm(make_db(tmp_path / "g.db")) == -math.inf


def test_last_read_time_comes_from_our_own_strategy_decisions(tmp_path):
    conn = make_db(tmp_path / "g.db")
    conn.execute("INSERT INTO decisions (tick, actor, kind, message, created_at) VALUES (1, 'strategist', 'strategy',"
                 " 'old', '2026-12-12 20:00:00')")
    conn.execute("INSERT INTO decisions (tick, actor, kind, message, created_at) VALUES (2, 'strategist', 'status',"
                 " 'not a read', '2026-12-12 21:30:00')")
    conn.execute("INSERT INTO decisions (tick, actor, kind, message, created_at) VALUES (3, 'daemon', 'strategy',"
                 " 'another actor', '2026-12-12 21:45:00')")
    conn.commit()
    at = S.restore_last_llm(conn, now=2e9)
    assert time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(at)) == "2026-12-12 20:00:00"


def test_a_timestamp_in_the_future_does_not_block_reads(tmp_path):
    conn = make_db(tmp_path / "g.db")
    conn.execute("INSERT INTO decisions (tick, actor, kind, message, created_at) VALUES (1, 'strategist', 'strategy',"
                 " 'clock skew', '2099-01-01 00:00:00')")
    conn.commit()
    assert S.restore_last_llm(conn, now=1000.0) == 1000.0


def test_a_restarted_strategist_waits_for_the_cadence(tmp_path):
    conn = make_db(tmp_path / "g.db")
    first, client = S.Strategist(conn, FakeClient(), llm_every_s=600), None
    assert asyncio.run(first.step(macro=MACRO))["llm"]          # the read before the restart
    client = FakeClient()
    second = S.Strategist(conn, client, llm_every_s=600)        # the process after the restart
    second.last_llm = S.restore_last_llm(conn)
    now = time.time()
    assert not asyncio.run(second.step(now=now + 60, macro=MACRO))["llm"] and client.calls == 0
    assert asyncio.run(second.step(now=now + 601, macro=MACRO))["llm"] and client.calls == 1


def test_run_restores_the_last_read_time_before_its_first_step(tmp_path, monkeypatch):
    db = tmp_path / "g.db"
    conn = make_db(db)
    conn.execute("INSERT INTO decisions (tick, actor, kind, message) VALUES (1, 'strategist', 'strategy', 'earlier')")
    conn.commit()
    seen = {}

    async def first_step(st, last_error):
        seen["last_llm"] = st.last_llm
        raise asyncio.CancelledError

    monkeypatch.setenv("DB_PATH", str(db))
    monkeypatch.setenv("SPACERACE_API_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(S, "_load_env", lambda: None)
    monkeypatch.setattr(S, "make_client", lambda: FakeClient())
    monkeypatch.setattr(S, "run_step", first_step)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(S.run())
    assert abs(time.time() - seen["last_llm"]) < 5
    started = conn.execute("SELECT message FROM decisions WHERE kind='status' ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "next scheduled Claude read in about" in started
