"""Lessons loop (ground_segment/lessons.py): recorded outcomes -> deterministic lessons -> decisions -> prompt.
Offline: in-memory DB from schema.sql, no network, no Anthropic client."""
import asyncio
import json
from pathlib import Path

from ground_segment import lessons as L
from ground_segment import strategist as S

LOX = "insufficient lox at leo_return: need 42.5 t, have 0"
PAD = "no owned Earth pad available and public pad fee exceeds max_auto_pad_fee_usd"
COOLANT = {"severity": "warning", "category": "subsystem_fault",
           "message": "TELEMETRY ANOMALY: coolant_loop leak on asm-007 at leo_freeflyer"}
RUNAWAY = {"severity": "critical", "category": "thermal_runaway",
           "message": "CATASTROPHIC THERMAL RUNAWAY: Assembly asm-007 at leo_freeflyer exceeded 395 K (431.2 K)"}
KESSLER = {"severity": "critical", "category": "collision",
           "message": "KESSLER ORBITAL COLLISION: asm-009 at sso_polar degraded below 40% health"}


def seed(conn):
    def pkt(seq, tick, kind, data):
        conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (1,?,?,?,?)",
                     (seq, tick, kind, data if isinstance(data, str) else json.dumps(data)))
    conn.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                 "VALUES (1, 10, 1200, 0, ?, '{}')", (LOX,))
    conn.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                 "VALUES (1, 11, 1201, 1, 'refuel ok', '{}')")
    pkt(20, 1300, "event", COOLANT)
    pkt(21, 1310, "event", RUNAWAY)
    pkt(22, 1400, "event", KESSLER)
    pkt(23, 1401, "event", "{not json")                         # malformed: skipped
    pkt(24, 1402, "event", {"category": None, "message": None})  # empty: no lesson
    pkt(25, 1403, "event", {"severity": "info", "category": "contract_settlement", "message": "paid $300"})
    conn.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, "
                 "achieved_apoapsis_m, achieved_periapsis_m, payload_json) VALUES "
                 "('flt-1', 1250, 'asm-007', 'ascent', 'orbit_achieved', 'ok', 212000, 146900, '{}')")
    conn.commit()


def by_kind(ls):
    return {x.kind: x for x in ls}


def test_extract_today_cases(db):
    seed(db)
    ls = L.extract(db, 0)
    k = by_kind(ls)
    assert set(k) == {"insufficient_propellant", "coolant_leak", "thermal_runaway", "collision", "periapsis_margin"}
    assert k["insufficient_propellant"].ref == "lesson:insufficient_propellant:leo_return:lox"
    assert "check fuel_lox_t before any orbital leg" in k["insufficient_propellant"].rule
    assert "need 42.5 t, have 0" in k["insufficient_propellant"].fact
    assert "isolate the loop" in k["coolant_leak"].rule
    assert k["thermal_runaway"].ref == "lesson:thermal_runaway:leo_freeflyer"
    assert k["collision"].rule == "avoid parking at sso_polar while collision_risk_pct is high"
    assert "146.9 km" in k["periapsis_margin"].fact and "within 10 km of the 145 km rule" in k["periapsis_margin"].rule
    assert L.extract(db, 0) == ls  # deterministic


def test_since_seq_filters_receipts_and_events(db):
    seed(db)
    assert {x.kind for x in L.extract(db, 21)} == {"collision", "periapsis_margin"}


def test_other_refusals_and_unknowns():
    assert L.lesson_from_refusal(5, PAD).ref == "lesson:pad_fee:earth"
    assert "max_auto_pad_fee_usd" in L.lesson_from_refusal(5, PAD).rule
    assert "vacuum shipyard" in L.lesson_from_refusal(5, "blueprint heavy_mk2 is vacuum-shipyard only").rule
    unk = L.lesson_from_refusal(5, "weird new reason 17")
    assert unk.kind == "refusal" and unk.rule == "" and "weird new reason 17" in unk.fact
    assert L.lesson_from_refusal(6, "weird new reason 18").ref == unk.ref  # numbers don't split the key
    tb = L.lesson_from_event(7, {"category": "subsystem_fault", "message": "thermal_bus overload at geo_ring"})
    assert "throttle duty" in tb.rule
    assert L.lesson_from_event(7, "not a dict") is None
    far = L.lesson_from_flight({"flight_id": "f2", "tick": 1, "phase": "ascent", "outcome": "orbit_achieved",
                                "diagnostic": "", "achieved_periapsis_m": 180000})
    assert far.kind == "flight" and far.rule == ""


def test_record_idempotent_and_recent_order(db):
    seed(db)
    assert L.record(db, L.extract(db, 0)) == 5
    assert L.record(db, L.extract(db, 0)) == 0
    rows = db.execute("SELECT ref FROM decisions WHERE actor='lessons' AND kind='lesson'").fetchall()
    assert len(rows) == len({r[0] for r in rows}) == 5
    db.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
               "VALUES (1, 30, 1500, 0, ?, '{}')", (PAD,))
    db.commit()
    assert L.record(db, L.extract(db, 0)) == 1
    lines = L.recent(db)
    assert len(lines) == 6 and "max_auto_pad_fee_usd" in lines[0]  # newest first
    assert len(L.recent(db, limit=2)) == 2


def test_extract_on_empty_db(db):
    assert L.extract(db, 0) == [] and L.recent(db) == []


def test_strategist_situation_has_lessons_without_claude(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    db = S.open_db(str(tmp_path / "g.db"))  # check_same_thread=False: step() reads in a worker thread
    db.executescript((Path(S.__file__).parent / "schema.sql").read_text())
    seed(db)
    pulse = {"cash": 1_000_000, "credit_debt": 0, "assemblies": []}
    db.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) "
               "VALUES (1, 40, 1600, 'telemetry_pulse', ?)", (json.dumps(pulse),))
    db.commit()
    st = S.Strategist(db, None)  # no client: deterministic only, never calls the API
    asyncio.run(st.step(now=1e9, macro=None, catalog=None, rfps=None))
    s = S.situation(db, None)
    assert len(s["lessons"]) == 5 and any("fuel_lox_t" in x for x in s["lessons"])
    assert "`lessons`" in S.SYSTEM_PROMPT


def test_learn_never_raises(monkeypatch, db):
    monkeypatch.setattr(L, "extract", lambda conn, since_seq=0: 1 / 0)
    assert S.learn(db) == 0
