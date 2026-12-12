"""Dev 4 local checks for the strategist's snapshot-fee and debris watches (fake DB rows, catalog and macro;
no network, no Claude)."""
import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from ground_segment import strategist as S

SCHEMA = (Path(S.__file__).parent / "schema.sql").read_text()
MACRO = {"tick": 1100, "sectors": {
    "orbital_compute": {"tick_world_supply": 250.0, "demand_capacity": 95.0, "clearing_price_usd": 227.0, "base_price_usd": 620.0},
    "beamed_energy": {"tick_world_supply": 30.0, "demand_capacity": 121.0, "clearing_price_usd": 412.0, "base_price_usd": 480.0}}}
LEO_ASM = {"assembly_id": "asm-1", "label": "Sat-1", "node_id": "leo_return", "in_transit": False, "health": 1.0}
PAD_ASM = {"assembly_id": "asm-2", "label": "Lifter-4", "node_id": "earth_andoya", "in_transit": False, "health": 1.0}


def catalog(risk: dict, tick=1100, impacts=()):
    return {"tick": tick, "recent_impacts": list(impacts),
            "nodes": [{"id": n, "collision_risk_pct": r, "orbital_debris_t": r / 2} for n, r in risk.items()]}


RISKY = catalog({"leo_return": 100.0, "sso_polar": 100.0, "meo_ring": 1.3, "geo_ring": 5.7, "earth_andoya": 0.0},
                impacts=[{"tick": 1099, "node_id": "leo_return", "kind": "orbital_collision", "debris_added_t": 9.7,
                          "affected_assembly_id": None}])


def make_db(path, cash_steps, start=1000, cash0=2_800_000.0, assemblies=(PAD_ASM,)):
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    add_pulses(conn, cash_steps, start, cash0, assemblies)
    return conn


def add_pulses(conn, cash_steps, start=None, cash0=None, assemblies=(PAD_ASM,)):
    """One pulse per tick; cash_steps[i] is the cash change into tick start+i (first entry ignored)."""
    last = conn.execute("SELECT tick, payload_json, seq FROM stream_packets WHERE kind='telemetry_pulse' "
                        "ORDER BY seq DESC LIMIT 1").fetchone()
    tick = start if last is None else last["tick"] + 1
    cash = cash0 if last is None else json.loads(last["payload_json"])["cash"]
    seq = 0 if last is None else last["seq"]
    for i, d in enumerate(cash_steps):
        cash += d if (last is not None or i) else 0
        p = {"cash": cash, "credit_debt": 0, "orbital_compute_revenue_usd": 0, "beamed_power_revenue_usd": 0,
             "home_weather": {"clearance": "clear"}, "assemblies": list(assemblies)}
        seq += 1
        conn.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (7,?,?,?,?)",
                     (seq, tick + i, "telemetry_pulse", json.dumps(p)))
    conn.commit()


def alerts(conn):
    return [(r["ref"], r["message"]) for r in
            conn.execute("SELECT ref, message FROM decisions WHERE kind='alert' ORDER BY id")]


def pulses(steps, start=1000):
    cash, out = 1_000_000.0, []
    for i, d in enumerate(steps):
        cash += d if i else 0
        out.append({"tick": start + i, "cash": cash})
    return out


# --------------------------------------------------------------------------- snapshot fees (pure)
def test_fee_drain_counts_multiples_and_skips_receipt_ticks():
    steps = [0] + [-270.0, 0, -540.2, -269.8, 0, -270.1, -1080.0, 0] * 4 + [-90_000.0]
    p = pulses(steps)
    f = S.snapshot_fee_drain(p, busy_ticks={p[-1]["tick"]}, remaining_ticks=1000)
    assert f["charges"] == 9 * 4 and f["window_ticks"] == 32
    assert f["avg_charge_usd"] == pytest.approx(270.0, abs=0.1)
    assert f["charges_per_16_ticks"] == pytest.approx(18.0)
    assert f["drain_per_tick_usd"] == pytest.approx(9 * 270.0 / 8, rel=1e-3)
    assert f["projected_loss_to_end_usd"] == pytest.approx(9 * 270.0 / 8 * 1000, rel=1e-3)
    assert f["skipped_receipt_intervals"] == 1 and f["other_unexplained_drops_usd"] == 0 and f["active"]


def test_fee_unit_reads_multi_charge_drops_as_whole_charges():
    """Evaluator #50 blocker: $270 charges in a 1x/2x/4x pattern; ceil(d/450) read 4 x $270 as 3 x $360."""
    assert S.fee_unit_usd([1080.0, 1080.0, 540.0, 270.0]) == pytest.approx(270.0)
    # Only 4x drops seen: 4 x $270 and 3 x $360 fit equally well, so the size is ambiguous, but every dollar
    # is still counted as drain (the old code could miss these entirely).
    f = S.snapshot_fee_drain(pulses([0] + [-1080.0, 0, 0, 0] * 10))
    assert f["drain_per_tick_usd"] == pytest.approx(270.0, rel=1e-3) and f["other_unexplained_drops_usd"] == 0
    assert S.fee_unit_usd([540.0, 1080.0]) == pytest.approx(270.0)
    for steps, rate in (([-1080.0, 0, -540.0, 0, -1080.0, 0, -270.0, 0], 2970 / 8),   # ~$371/tick
                        ([-1080.0, 0, 0, 0, 0, 0, 0, -270.0, 0, 0], 1350 / 10),       # the $105-ish case: mostly 4x
                        ([-540.0, 0, -270.0, 0, -540.0, 0, 0, 0], 1350 / 8)):
        f = S.snapshot_fee_drain(pulses([0] + steps * 6))
        assert f["avg_charge_usd"] == pytest.approx(270.0, abs=0.5)
        assert f["drain_per_tick_usd"] == pytest.approx(rate, rel=1e-3) and f["active"]
        assert f["other_unexplained_drops_usd"] == 0


def test_credit_interest_is_not_a_fee():
    """Evaluator #50 note 1: a steady 0.015%/tick interest on debt is not a snapshot-fee drain."""
    debt = 1_333_333.0                                 # interest $200/tick
    p = pulses([0] + [-200.0] * 40)
    for x in p:
        x["credit_debt"] = debt
    f = S.snapshot_fee_drain(p)
    assert f["charges"] == 0 and f["active"] is False
    p2 = pulses([0] + [-200.0, -470.0, -200.0, -740.0] * 10)       # fees of $270 on top of the interest
    for x in p2:
        x["credit_debt"] = debt
    f2 = S.snapshot_fee_drain(p2)
    assert f2["charges"] == 30 and f2["avg_charge_usd"] == pytest.approx(270.0, abs=0.5)


def test_fee_drain_on_dev1_stream_case():
    """Dev 1 #50: about -$51/tick over 1868-1916, -$73/tick over 1921-1951, then exactly $0 from 1951 on.
    Active while the old daemon ran; stopped 32 ticks after the last charge."""
    steps = {t: 0.0 for t in range(1868, 2006)}
    for t in range(1870, 1917, 5):                 # 10 charges in 48 ticks ~ $56/tick
        steps[t] = -270.0
    for t in range(1924, 1952, 4):                 # 7 charges in 30 ticks ~ $63/tick, one doubled
        steps[t] = -270.0
    steps[1940] = -540.0
    ticks = sorted(steps)

    def window(end):
        sel = [t for t in ticks if end - 59 <= t <= end]
        cash, out = 2_726_599.0, []
        for t in sel:
            cash += steps[t] if out else 0
            out.append({"tick": t, "cash": cash})
        return out
    running = S.snapshot_fee_drain(window(1951))
    assert running["active"] and running["avg_charge_usd"] == pytest.approx(270.0, abs=0.5)
    assert 40 < running["drain_per_tick_usd"] < 90
    assert S.snapshot_fee_drain(window(1975))["active"] is True        # 27 ticks since the last charge (1948)
    stopped = S.snapshot_fee_drain(window(2005))
    assert stopped["active"] is False and stopped["projected_loss_to_end_usd"] == 0


def test_fee_drain_ignores_non_fee_spending_and_revenue():
    p = pulses([0, -270.0, -270.0, -55_000.0, -270.0])
    p[4]["orbital_compute_revenue_usd"] = 500.0      # revenue that tick hides part of the charge
    p[4]["cash"] += 500.0
    f = S.snapshot_fee_drain(p)
    assert f["charges"] == 3 and f["other_unexplained_drops_usd"] == pytest.approx(55_000.0)
    assert S.snapshot_fee_drain(pulses([0, 0, 0]))["active"] is False
    assert S.snapshot_fee_drain(pulses([0])) is None


def test_fee_alert_start_change_stop_only_on_change():
    on = {"active": True, "drain_per_tick_usd": 100.0, "charges": 20, "window_ticks": 59, "charges_per_16_ticks": 5.4,
          "avg_charge_usd": 270.0, "projected_loss_to_end_usd": 900_000, "last_charge_tick": 1059}
    msg, st = S.fee_alert(on, None)
    assert msg.startswith("snapshot-fee drain started") and st == {"active": True, "drain": 100.0}
    assert S.fee_alert({**on, "drain_per_tick_usd": 140.0}, st) == (None, st)      # +40%: quiet, keep reference
    msg, st2 = S.fee_alert({**on, "drain_per_tick_usd": 160.0}, st)
    assert msg.startswith("snapshot-fee drain changed") and st2["drain"] == 160.0
    msg, st3 = S.fee_alert({**on, "active": False}, st2)
    assert msg.startswith("snapshot-fee drain stopped") and st3["active"] is False
    assert S.fee_alert({**on, "active": False}, st3)[0] is None


# --------------------------------------------------------------------------- loop: fee alerts
def test_strategist_fee_alerts_start_once_then_stop(tmp_path):
    conn = make_db(tmp_path / "g.db", [0] + [-270.0, -270.0, 0, 0] * 15)
    st = S.Strategist(conn, None, llm_every_s=600)
    r = asyncio.run(st.step(now=1000, macro=MACRO))
    assert "snapshot-fee alert" in r["triggers"]
    asyncio.run(st.step(now=1060, macro=MACRO))
    a = alerts(conn)
    assert len(a) == 1 and a[0][0].startswith("snapshot_fee:on:") and "started" in a[0][1]
    assert "snapshot-fee drain" in conn.execute("SELECT message FROM decisions WHERE kind='status'").fetchone()[0]
    st2 = S.Strategist(conn, None, llm_every_s=600)        # restart: state comes back from the decisions log
    asyncio.run(st2.step(now=0, macro=MACRO))
    assert len(alerts(conn)) == 1
    add_pulses(conn, [0.0] * 40)
    asyncio.run(st2.step(now=60, macro=MACRO))
    a = alerts(conn)
    assert len(a) == 2 and a[1][0] == "snapshot_fee:off" and "stopped" in a[1][1]


def test_strategist_fee_rate_change_alert(tmp_path):
    conn = make_db(tmp_path / "g.db", [0] + [-270.0, 0] * 30)
    st = S.Strategist(conn, None, llm_every_s=600)
    asyncio.run(st.step(now=0, macro=MACRO))
    add_pulses(conn, [-540.0] * 60)                          # 0.5 -> 2 charges per tick
    asyncio.run(st.step(now=60, macro=MACRO))
    a = alerts(conn)
    assert [m.split(":")[0] for _, m in a] == ["snapshot-fee drain started", "snapshot-fee drain changed"]


# --------------------------------------------------------------------------- debris
def test_debris_view_flags_unsafe_shells_and_our_nodes(tmp_path):
    conn = make_db(tmp_path / "g.db", [0, -270.0], assemblies=(PAD_ASM, LEO_ASM))
    s = S.situation(conn, MACRO, catalog=RISKY, catalog_meta={"age_s": 10, "last_fetch_ok": True, "stale": False})
    d = s["debris"]
    assert d["unsafe_shells"] == ["sso_polar", "leo_return"] and d["recent_impacts"] == 1
    assert d["our_nodes"]["leo_return"]["assemblies"] == ["Sat-1"] and d["recent_impacts_at_our_nodes"] == 1
    geo = d["targets"]["geo_ring"]
    assert geo["risk_pct"] == 5.7 and geo["band"] == "<25%" and geo["do_not_send_hardware"] is False
    fc = s["forecasts"]
    assert "transmitter_sso" not in fc                                   # Dev 2 review on #39
    assert fc["transmitter_meo"]["do_not_send_hardware"] is False and fc["transmitter_meo"]["collision_risk_pct"] == 1.3
    assert fc["transmitter_geo"]["do_not_send_hardware"] is False
    text = S.deterministic_read(s)
    assert "UNSAFE shells" in text and "do not send hardware): sso_polar 100%, leo_return 100%" in text
    assert "shells below 50%: meo_ring 1%, geo_ring 6%" in text and "our hardware at debris risk: leo_return" in text


def test_inbound_transit_uses_launch_destination(tmp_path):
    moving = {"assembly_id": "asm-9", "label": "Tug", "node_id": "earth_andoya", "in_transit": True}
    conn = make_db(tmp_path / "g.db", [0, 0], assemblies=(moving,))
    conn.execute("INSERT INTO actions_sent (idempotency_key, tick, n_actions, actions_json) VALUES ('k', 1000, 1, ?)",
                 (json.dumps([{"kind": "launch_transit", "assembly_id": "asm-9", "destination_node": "sso_polar"}]),))
    conn.commit()
    d = S.situation(conn, None, catalog=RISKY)["debris"]
    assert d["our_nodes"]["sso_polar"]["inbound"] == ["Tug"] and "earth_andoya" not in d["our_nodes"]


def test_debris_alerts_on_band_changes_only(tmp_path):
    conn = make_db(tmp_path / "g.db", [0, 0], assemblies=(PAD_ASM, LEO_ASM))
    st = S.Strategist(conn, None, llm_every_s=600)
    r = asyncio.run(st.step(now=0, macro=MACRO, catalog=RISKY))
    assert "debris alert" in r["triggers"]
    assert sorted(ref for ref, _ in alerts(conn)) == ["debris:leo_return:3", "debris:sso_polar:3"]
    assert "do not send hardware" in alerts(conn)[0][1]
    asyncio.run(st.step(now=60, macro=MACRO, catalog=RISKY))             # unchanged: no new rows
    assert len(alerts(conn)) == 2
    calmer = catalog({"leo_return": 100.0, "sso_polar": 30.0, "meo_ring": 26.0, "geo_ring": 5.7})
    asyncio.run(S.Strategist(conn, None, llm_every_s=600).step(now=0, macro=MACRO, catalog=calmer))  # restarted
    new = alerts(conn)[2:]
    assert sorted(ref for ref, _ in new) == ["debris:meo_ring:1", "debris:sso_polar:1"]
    assert all("below the 50% do-not-send line" in m for _, m in new)


def test_catalog_fetched_at_most_every_5_minutes_and_kept_on_failure(tmp_path, monkeypatch):
    conn = make_db(tmp_path / "g.db", [0, 0])
    calls, replies = [], [RISKY, None, None]

    async def fake_catalog(base_url):
        calls.append(base_url)
        return replies[len(calls) - 1]

    async def fake_macro(base_url):
        return MACRO
    monkeypatch.setattr(S, "fetch_catalog", fake_catalog)
    monkeypatch.setattr(S, "fetch_macro", fake_macro)

    async def no_rfps(base_url):
        return None
    monkeypatch.setattr(S, "fetch_rfps", no_rfps)                     # no network in tests
    st = S.Strategist(conn, None, base_url="https://example.invalid", llm_every_s=600)
    asyncio.run(st.step(now=0))
    asyncio.run(st.step(now=60))
    asyncio.run(st.step(now=240))
    assert len(calls) == 1
    asyncio.run(st.step(now=300))                                        # fetch fails: keep last good copy
    assert len(calls) == 2 and st.catalog is RISKY
    assert st.prev["debris"]["stale"] is True and st.prev["debris"]["unsafe_shells"] == ["sso_polar", "leo_return"]
    assert "stale" in " ".join(S.debris_read(st.prev["debris"]))


def test_claude_snapshot_carries_fees_and_debris(tmp_path):
    conn = make_db(tmp_path / "g.db", [0] + [-270.0] * 20)
    seen = {}

    async def create(**kw):
        seen.update(kw)
        read = {"summary": "s", "biggest_risk": "r", "recommendations": []}
        return SimpleNamespace(stop_reason="end_turn", stop_details=None, model="m",
                               content=[SimpleNamespace(type="text", text=json.dumps(read))])
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    asyncio.run(S.Strategist(conn, client, llm_every_s=0).step(now=1, macro=MACRO, catalog=RISKY))
    snap = json.loads(seen["messages"][0]["content"].split("\n", 1)[1])
    assert snap["snapshot_fees"]["charges"] == 20 and snap["debris"]["unsafe_shells"] == ["sso_polar", "leo_return"]
    assert "snapshot_fees" in seen["system"] and "do not send hardware" in seen["system"]


def test_no_catalog_and_no_telemetry_do_not_crash(tmp_path):
    conn = sqlite3.connect(tmp_path / "e.db", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    st = S.Strategist(conn, None, llm_every_s=0)
    assert asyncio.run(st.step(now=0, macro=None))["tick"] is None
    r = asyncio.run(st.step(now=1, macro=None, catalog=RISKY))
    assert r["tick"] is None and "UNSAFE shells" in S.deterministic_read(st.prev)
    assert {ref for ref, _ in alerts(conn)} == {"debris:sso_polar:3", "debris:leo_return:3"}
