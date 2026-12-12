"""The risk gate: no new GEO mission while the price is low or collapsing, the destination is too risky,
the mission cannot pay back before scoring, or market data is stale."""
from ground_segment.geo_campaign import Config, risk_gate

GATED = dict(min_price_usd=150.0, max_risk_pct=40.0, max_price_drop_pct=30.0, min_payback_ratio=1.5,
             mission_budget_usd=1_140_000.0, kits_per_mission=2)


def mk(tick=5400, price=260.0, risk=15.0, peak=260.0):
    return {"market": {"tick": tick, "price_usd": price, "risk_pct": risk, "peak_price_usd": peak}}


def test_gate_is_off_with_dataclass_defaults():
    assert risk_gate({}, Config(), 5400) is None


def test_from_env_turns_the_gate_on():
    cfg = Config.from_env({})
    assert (cfg.min_price_usd, cfg.max_risk_pct, cfg.max_price_drop_pct, cfg.min_payback_ratio) == (150.0, 40.0, 30.0, 1.5)
    assert risk_gate({}, cfg, 5400) == "no fresh market data"


def test_healthy_market_passes():
    assert risk_gate(mk(), Config(**GATED), 5400) is None


def test_stale_or_incomplete_data_blocks():
    cfg = Config(**GATED)
    assert risk_gate(mk(tick=5300), cfg, 5400) == "no fresh market data"
    assert risk_gate({"market": {"tick": 5400, "price_usd": None, "risk_pct": 10.0}}, cfg, 5400) == "market data incomplete"


def test_low_price_blocks():
    assert "below 150" in risk_gate(mk(price=120.0, peak=120.0), Config(**GATED), 5400)


def test_high_collision_risk_blocks():
    assert "collision risk 45.0%" in risk_gate(mk(risk=45.0), Config(**GATED), 5400)


def test_collapsing_price_blocks():
    assert "below its recent peak" in risk_gate(mk(price=170.0, peak=260.0), Config(**GATED), 5400)


def test_late_mission_that_cannot_pay_back_blocks():
    cfg = Config(**GATED)
    assert risk_gate(mk(tick=7000), cfg, 7000) is not None and "expected revenue" in risk_gate(mk(tick=7000), cfg, 7000)
    assert risk_gate(mk(tick=6000), cfg, 6000) is None
