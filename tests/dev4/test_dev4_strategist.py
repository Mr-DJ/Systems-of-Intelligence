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
    conn = sqlite3.connect(tmp_path / "g.db", check_same_thread=False)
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
    assert s["forecasts"]["transmitter_meo"]["revenue_to_end_usd"] > 0
    assert "transmitter_sso" not in s["forecasts"]   # 100% collision risk: not offered (Dev 2 review, #39)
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
    conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (7, 99, 1050, "
                 "'telemetry_pulse', ?)", (json.dumps({"cash": 2_799_000, "assemblies": []}),))
    conn.commit()
    assert asyncio.run(st.step(now=2000, macro=MACRO))["directives"] == 0   # later tick, same actions -> same key
    row = conn.execute("SELECT status, idempotency_key, actions_json FROM directives").fetchone()
    assert row["status"] == "pending"
    assert row["idempotency_key"] == S.actions_key(json.loads(READ["recommendations"][1]["actions_json"]))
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
    r = asyncio.run(st.step(now=1200, macro=MACRO))
    assert fc.calls == 2 and "new flight log" in r["triggers"]


def test_triggers_respect_min_gap(tmp_path):
    """Evaluator #39 note 2: a trigger firing every step must not mean a Claude call every step."""
    conn = db(tmp_path)
    fc = FakeClient(READ)
    st = S.Strategist(conn, fc, llm_every_s=600, min_gap_s=180)
    asyncio.run(st.step(now=1000, macro=MACRO))
    for i, now in enumerate((1060, 1120, 1170)):
        conn.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json) "
                     "VALUES (?, 1011, 'asm', 'ascent', 'rud', 'max_q', '{}')", (f"f{i}",))
        conn.commit()
        assert asyncio.run(st.step(now=now, macro=MACRO))["triggers"]
    assert fc.calls == 1
    conn.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, payload_json) "
                 "VALUES ('f9', 1011, 'asm', 'ascent', 'rud', 'max_q', '{}')")
    conn.commit()
    asyncio.run(st.step(now=1181, macro=MACRO))
    assert fc.calls == 2


def test_run_step_survives_any_error_and_keeps_last_llm(tmp_path, monkeypatch):
    """Evaluator #39 blocker: any exception is logged and retried, and never re-buys the Claude call."""
    conn = db(tmp_path)
    fc = FakeClient(READ)
    st = S.Strategist(conn, fc, llm_every_s=600)

    def boom(*a, **k):
        raise ValueError("truncated macro_samples.jsonl line")
    monkeypatch.setattr(S, "write_read", boom)
    err = asyncio.run(S.run_step(st, None))
    assert err.startswith("ValueError") and fc.calls == 1
    assert asyncio.run(S.run_step(st, err)) is None     # next interval: no new Claude call, no crash
    assert fc.calls == 1
    assert [k for k, _ in decisions(conn)].count("error") == 1

    monkeypatch.setattr(S, "situation", boom)            # an error before Claude is also contained
    err2 = asyncio.run(S.run_step(st, None))
    assert err2.startswith("ValueError") and fc.calls == 1


def test_propose_rejects_unknown_kinds_and_bad_fields(tmp_path):
    """Evaluator #39 note 1 / Dev 2 point 3: only PROPOSE_KINDS, and only schema-valid actions."""
    bad = {"summary": "s", "biggest_risk": "r", "recommendations": [
        {"title": "Borrow", "reasoning": "x", "costs_money": True, "expected_nev_gain_usd": 1,
         "actions_json": json.dumps([{"kind": "draw_credit", "amount_usd": 1e6}])},
        {"title": "Invented field", "reasoning": "x", "costs_money": False, "expected_nev_gain_usd": 1,
         "actions_json": json.dumps([{"kind": "set_earth_pad_tariff", "spaceport_id": "earth_andoya",
                                      "public_access": True, "colour": "red"}])},
        {"title": "Missing field", "reasoning": "x", "costs_money": False, "expected_nev_gain_usd": 1,
         "actions_json": json.dumps([{"kind": "set_earth_pad_tariff", "spaceport_id": "earth_andoya"}])}]}
    conn = db(tmp_path)
    st = S.Strategist(conn, FakeClient(bad), llm_every_s=0, propose=True)
    r = asyncio.run(st.step(now=1000, macro=MACRO))
    assert r["directives"] == 0
    assert conn.execute("SELECT COUNT(*) FROM directives").fetchone()[0] == 0
    rejected = [m for k, m in decisions(conn) if k == "proposal_rejected"]
    assert len(rejected) == 3 and "PROPOSE_KINDS" in rejected[0] and "colour" in rejected[1]
    assert set(st.prev["proposable_actions"]) == set(S.PROPOSE_KINDS)
    assert "draw_credit" not in S.PROPOSE_KINDS and not any(k.startswith(("delete_", "scrap")) for k in S.PROPOSE_KINDS)


def test_directives_are_only_ever_pending(tmp_path):
    """Dev 3 #41 B.4: code never writes `approved` (or any status but pending)."""
    conn = db(tmp_path)
    asyncio.run(S.Strategist(conn, FakeClient(READ), llm_every_s=0, propose=True).step(now=1, macro=MACRO))
    assert {r[0] for r in conn.execute("SELECT status FROM directives")} == {"pending"}
    src = Path(S.__file__).read_text()
    assert "'approved'" not in src and '"approved"' not in src


def test_recent_receipts_use_current_stream_epoch(tmp_path):
    """Dev 2 #39 point 2: after an epoch reset, old rows with higher seq must not hide new receipts."""
    conn = db(tmp_path)
    conn.execute("INSERT INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, 7, 2)")
    conn.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                 "VALUES (6, 900, 990, 1, 'old epoch', '{}')")
    conn.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                 "VALUES (7, 1, 1005, 0, 'new failure', '{}')")
    conn.commit()
    s = S.situation(conn, MACRO)
    assert [r["summary"] for r in s["recent_receipts"]] == ["new failure"]


def test_credentials_include_ant_profile(tmp_path, monkeypatch):
    """Dev 2 #39 point 4: an `ant auth login` profile counts as credentials."""
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert S.have_credentials() is False and S.make_client() is None
    (tmp_path / "anthropic").mkdir()
    (tmp_path / "anthropic" / "config.json").write_text("{}")
    assert S.have_credentials() is True
