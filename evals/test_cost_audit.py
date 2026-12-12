"""Offline tests for evals/cost_audit.py with fabricated receipts (no network)."""
import hashlib
import json

from evals import cost_audit as ca


def R(tick, summary, ok=True):
    return {"tick": tick, "ok": ok, "summary": summary}


def test_parse_amount_skips_unit_prices():
    assert ca.parse_amount("bought 10.00t lox at earth_andoya for $1330 ($133/t)") == 1330.0
    assert ca.parse_amount("bought 816.97t lox for $108,662 ($133/t)") == 108662.0
    assert ca.parse_amount("drew $1.5M of credit") == 1.5e6
    assert ca.parse_amount("refueled asm-1 at leo: onboard now 5.00t total") is None


def test_categories_and_totals():
    receipts = [
        R(10, "bought 816.97t lox at earth_andoya for $108662 ($133/t)"),
        R(10, "bought 5.00t lh2 at earth_andoya for $2775 ($555/t)"),
        R(11, "built 'Lifter-5' (asm-9) at earth_andoya for $250000"),
        R(12, "Launched asm-9 -> leo (azimuth 51.6 deg, transit tr-1) launch cost $12000"),
        R(13, "repaired asm-9 for $4000"),
        R(14, "drew $1000000 credit (2% origination fee $20000)"),
        R(15, "repaid $500000 credit"),
        R(16, "sold 2.00t semiconductors for $275000"),
        R(17, "refueled asm-9 at earth_andoya: onboard now 821.97t total"),
        R(18, "bought 99t lox for $9999", ok=False),  # refused: not spend
    ]
    stands = [{"run_id": "fl-1", "tick": 5, "phase": "ascent", "fee_charged_usd": 2000.0,
               "source_path": None, "source_sha256": None}]
    rep = ca.audit(receipts, stand_runs=stands)
    t = rep["totals"]
    assert t["spot_buy"] == 108662 + 2775
    assert t["build"] == 250000
    assert t["launch"] == 12000
    assert t["repair"] == 4000
    assert t["test_stand"] == 2000
    assert t["credit_fee"] == 20000
    assert t["credit_draw"] == 1_000_000 and t["spot_sell"] == 275000 and t["credit_repay"] == 500000
    assert rep["total_spend"] == 108662 + 2775 + 250000 + 12000 + 4000 + 2000 + 20000
    assert not [f for f in rep["flags"] if f[0] in ("SNAPSHOT", "DOUBLE")]
    assert "TOTAL SPEND" in ca.format_report(rep, source="test")


def test_any_snapshot_fee_is_flagged():
    rep = ca.audit([R(20, "state snapshot fee charged: $2500")])
    assert rep["totals"]["snapshot_fee"] == 2500
    assert [k for k, _ in rep["flags"]] == ["SNAPSHOT"]
    rep = ca.audit([], events=[{"tick": 21, "message": "Full telemetry snapshot fee $25000 charged"}])
    assert any(k == "SNAPSHOT" for k, _ in rep["flags"])


def test_unexplained_cash_drop_is_flagged_but_revenue_and_receipts_are_not():
    def P(tick, cash, rev):
        return {"tick": tick, "cash": cash, "credit_debt": 0.0, "beamed_power_revenue_usd": rev}
    pulses = [P(1, 100000, 0), P(2, 110000, 10000), P(3, 107500, 10000),  # $2.5k vanished at tick 3
              P(4, 116000, 20000), P(5, 106000, 20000)]                   # $10k explained by a buy at tick 5
    rep = ca.audit([R(5, "bought 75t lox for $10000 ($133/t)")], pulses)
    cash = [m for k, m in rep["flags"] if k == "CASH"]
    assert len(cash) == 1 and "tick 3" in cash[0]


def test_credit_interest_from_debt_growth():
    pulses = [{"tick": t, "cash": 0.0, "credit_debt": 1_000_000 + 150 * (t - 1)} for t in (1, 2, 3)]
    rep = ca.audit([], pulses)
    assert rep["interest_from_debt"] == 300 and rep["totals"]["credit_fee"] == 300


def test_double_send_flags():
    s = "bought 10.00t lox at earth_andoya for $1330 ($133/t)"
    assert any(k == "DOUBLE" for k, _ in ca.audit([R(100, s), R(103, s)])["flags"])
    assert not any(k == "DOUBLE" for k, _ in ca.audit([R(100, s), R(110, s)])["flags"])
    buy = [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 10.0}]
    sent = [{"idempotency_key": "m:buy:100", "tick": 100, "actions_json": json.dumps(buy)},
            {"idempotency_key": "m:buy:102", "tick": 102, "actions_json": json.dumps(buy)}]
    assert any(k == "DOUBLE" and "two keys" in m for k, m in ca.audit([], actions_sent=sent)["flags"])
    sell = [{"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": -10.0}]
    sent_sell = [dict(r, actions_json=json.dumps(sell)) for r in sent]
    assert not ca.audit([], actions_sent=sent_sell)["flags"]  # selling is not a paid action


def test_insufficient_cash_refusal_flagged():
    rep = ca.audit([R(30, "insufficient cash: need $250000, have $1200", ok=False)])
    assert [k for k, _ in rep["flags"]] == ["CASHOUT"]
    assert rep["total_spend"] == 0


def test_stand_run_sim_matching(tmp_path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "sim_ascent.py").write_text("")
    src = tmp_path / "asc.py"
    src.write_text("def step(t, m):\n    return {}\n")
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    good = {"run_id": "ok", "phase": "ascent", "source_path": "asc.py", "source_sha256": sha, "fee_charged_usd": 2000}
    changed = dict(good, run_id="changed", source_sha256="0" * 64)
    missing = dict(good, run_id="missing", source_path="gone.py")
    rep = ca.audit([], stand_runs=[good, changed, missing], root=tmp_path)
    stand = [m for k, m in rep["flags"] if k == "STAND"]
    assert len(stand) == 2 and any("changed" in m for m in stand) and any("not in the repo" in m for m in stand)
    assert rep["totals"]["test_stand"] == 6000


def test_db_mode_end_to_end(tmp_path, capsys):
    from ground_segment.ingestor import open_db, persist_packet
    path = tmp_path / "gs.db"
    conn = open_db(str(path))
    pk = [{"seq": 1, "tick": 50, "kind": "telemetry_pulse", "data": {"tick": 50, "cash": 1e6, "credit_debt": 0.0}},
          {"seq": 2, "tick": 51, "kind": "action_receipt",
           "data": {"ok": True, "summary": "bought 10.00t lox at earth_andoya for $1330 ($133/t)", "tick": 51}},
          {"seq": 3, "tick": 52, "kind": "action_receipt",
           "data": {"ok": True, "summary": "telemetry snapshot fee $2500", "tick": 52}}]
    for p in pk:
        persist_packet(conn, 0, p)
    conn.commit()
    conn.close()
    assert ca.main(["--db", str(path)]) == 1  # snapshot fee -> non-zero exit
    out = capsys.readouterr().out
    assert "spot_buy" in out and "$1,330" in out and "[SNAPSHOT]" in out
