"""Dev 4 local checks for strategist.py with a fake Claude client (offer to the Evaluator)."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from ground_segment import strategist as S

SCHEMA = (Path(S.__file__).parent / "schema.sql").read_text()
MACRO = {"tick": 1100, "sectors": {
    "orbital_compute": {"tick_world_supply": 250.0, "demand_capacity": 95.0, "clearing_price_usd": 227.0, "base_price_usd": 620.0},
    "beamed_energy": {"tick_world_supply": 30.0, "demand_capacity": 121.0, "clearing_price_usd": 412.0, "base_price_usd": 480.0}}}
READ = {"summary": "No income; cash leaking.", "biggest_risk": "Another launch loss.",
        "recommendations": [
            {"title": "Hold launches", "reasoning": "Fix ascent first.", "costs_money": False,
             "expected_nev_gain_usd": 0, "actions_json": "[]"},
            {"title": "Open pad to rivals", "reasoning": "Free fees.", "costs_money": False,
             "expected_nev_gain_usd": 5000,
             "actions_json": json.dumps([{"kind": "set_earth_pad_tariff", "spaceport_id": "earth_andoya",
                                          "public_access": True, "launch_fee_usd": 40000}])},
            {"title": "Bad json", "reasoning": "x", "costs_money": True, "expected_nev_gain_usd": 1,
             "actions_json": "not json"}]}


def db(tmp_path, cash=(2_800_000, 2_799_000), ticks=(1000, 1010)):
    conn = sqlite3.connect(tmp_path / "g.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for i, (t, c) in enumerate(zip(ticks, cash)):
        p = {"cash": c, "credit_debt": 0, "orbital_compute_revenue_usd": 518972.69, "beamed_power_revenue_usd": 0,
             "home_weather": {"clearance": "clear"}, "assemblies": [{"label": "Lifter-4", "health": 1.0}]}
        conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (7,?,?,?,?)",
                     (i + 1, t, "telemetry_pulse", json.dumps(p)))
    conn.commit()
    return conn


class FakeClient:
    def __init__(self, result=None, exc=None, stop="end_turn"):
        self.calls = 0
        outer = self

        async def create(**kw):
            outer.calls += 1
            outer.kw = kw
            if exc:
                raise exc
            return SimpleNamespace(stop_reason=stop, stop_details=SimpleNamespace(category="cyber"),
                                   model="claude-fable-5-2", content=[SimpleNamespace(type="text", text=json.dumps(result))])
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))


def decisions(conn):
    return [(r["kind"], r["message"]) for r in conn.execute("SELECT kind, message FROM decisions ORDER BY id")]


def test_situation_cash_trend_and_forecasts(tmp_path):
    s = S.situation(db(tmp_path), MACRO)
    assert s["cash_change_per_tick"] == pytest.approx(-100.0)
    assert s["revenue_per_tick"] == 0.0 and s["remaining_ticks"] == 10_080 - 1010
    assert s["forecasts"]["transmitter_sso"]["revenue_to_end_usd"] > 0
    assert "no income while spending" in S.deterministic_read(s)


def test_advisory_mode_logs_but_writes_no_directives(tmp_path):
    conn = db(tmp_path)
    fc = FakeClient(READ)
    r = asyncio.run(S.Strategist(conn, fc, llm_every_s=0).step(now=1000, macro=MACRO))
    assert r["llm"] and r["directives"] == 0
    assert fc.kw["model"] == "claude-fable-5-2" and fc.kw["fallbacks"] == "default"
    kinds = [k for k, _ in decisions(conn)]
    assert kinds.count("recommendation") == 3 and "strategy" in kinds
    assert conn.execute("SELECT COUNT(*) FROM directives").fetchone()[0] == 0


def test_propose_mode_writes_only_valid_pending_directives_idempotently(tmp_path):
    conn = db(tmp_path)
    st = S.Strategist(conn, FakeClient(READ), llm_every_s=0, propose=True)
    assert asyncio.run(st.step(now=1000, macro=MACRO))["directives"] == 1
    assert asyncio.run(st.step(now=2000, macro=MACRO))["directives"] == 0   # same tick -> same idempotency key
    row = conn.execute("SELECT status, idempotency_key, actions_json FROM directives").fetchone()
    assert row["status"] == "pending" and row["idempotency_key"] == "strategist:open-pad-to-rivals:1010"
    assert json.loads(row["actions_json"])[0]["kind"] == "set_earth_pad_tariff"


def test_api_outage_is_logged_once_then_recovery(tmp_path):
    conn = db(tmp_path)
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    st = S.Strategist(conn, FakeClient(exc=err), llm_every_s=0)
    for now in (1, 2, 3):
        assert asyncio.run(st.step(now=now, macro=MACRO))["llm"] is False
    assert [k for k, _ in decisions(conn)].count("llm_unavailable") == 1
    st.client = FakeClient(READ)
    assert asyncio.run(st.step(now=4, macro=MACRO))["llm"] is True
    assert "llm_recovered" in [k for k, _ in decisions(conn)]


def test_refusal_and_no_client(tmp_path):
    conn = db(tmp_path)
    asyncio.run(S.Strategist(conn, FakeClient(READ, stop="refusal"), llm_every_s=0).step(now=1, macro=MACRO))
    assert decisions(conn)[-1][0] == "llm_refused"
    conn2 = db(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path)
    st = S.Strategist(conn2, None, llm_every_s=600)
    asyncio.run(st.step(now=1000, macro=MACRO))
    asyncio.run(st.step(now=1100, macro=MACRO))          # not due yet
    assert [k for k, _ in decisions(conn2)].count("status") == 1


def test_llm_cadence_and_triggers(tmp_path):
    conn = db(tmp_path)
    fc = FakeClient(READ)
    st = S.Strategist(conn, fc, llm_every_s=600)
    asyncio.run(st.step(now=1000, macro=MACRO))
    asyncio.run(st.step(now=1060, macro=MACRO))
    assert fc.calls == 1
    conn.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json) "
                 "VALUES ('f1', 1011, 'asm', 'ascent', 'rud', 'max_q', '{}')")
    conn.commit()
    r = asyncio.run(st.step(now=1120, macro=MACRO))
    assert fc.calls == 2 and "new flight log" in r["triggers"]
