"""After the last mission that can pay back, the campaign repays the credit line from cash above the reserve."""
from ground_segment.geo_campaign import Config, apply_results, new_state, next_actions

CFG = dict(min_price_usd=150.0, max_risk_pct=40.0, min_payback_ratio=1.1, mission_budget_usd=1_140_000.0,
           kits_per_mission=2, cash_reserve_usd=10_000.0, last_start_tick=7300, repay_when_done=True, max_missions=40)


def snap(tick, cash, debt=2_700_000.0, price=280.0):
    return {"tick": tick, "cash_usd": cash,
            "market": {"tick": tick, "price_usd": price, "risk_pct": 14.0, "peak_price_usd": price, "debt_usd": debt}}


def test_no_repay_while_missions_still_pay_back():
    s, d = next_actions(new_state(), snap(6000, 500_000.0), Config(**CFG))
    assert d.kind != "post"


def test_repays_once_the_payback_gate_closes():
    s, d = next_actions(new_state(), snap(7280, 400_000.0), Config(**CFG))
    assert d.kind == "post" and d.actions == [{"kind": "repay_credit", "amount": 390_000.0}]


def test_repays_after_the_last_start_tick_and_caps_at_the_debt():
    s, d = next_actions(new_state(), snap(7400, 400_000.0, debt=120_000.0), Config(**CFG))
    assert d.kind == "post" and d.actions == [{"kind": "repay_credit", "amount": 120_000.0}]


def test_small_cash_or_unknown_debt_repays_nothing():
    cfg = Config(**CFG)
    assert next_actions(new_state(), snap(7400, 60_000.0), cfg)[1].kind != "post"
    assert next_actions(new_state(), snap(7400, 400_000.0, debt=None), cfg)[1].kind != "post"
    assert next_actions(new_state(), snap(7400, 400_000.0, debt=0.0), cfg)[1].kind != "post"


def test_off_by_default_in_the_dataclass_and_on_from_env():
    assert Config().repay_when_done is False and Config.from_env({}).repay_when_done is True
    off = Config(**{**CFG, "repay_when_done": False})
    assert next_actions(new_state(), snap(7400, 400_000.0), off)[1].kind != "post"


def test_each_repayment_gets_a_new_key():
    cfg = Config(**CFG)
    s, d = next_actions(new_state(), snap(7400, 400_000.0), cfg)
    s["pending"] = {"key": d.key, "step": d.step, "mission_no": d.mission_no, "actions": d.actions, "since_tick": 7400,
                    "posted": True}
    s = apply_results(s, [{"ok": True, "summary": "repaid", "tick": 7401}], 7401, cfg)
    s2, d2 = next_actions(s, snap(7420, 300_000.0, debt=2_310_000.0), cfg)
    assert d2.kind == "post" and d2.key != d.key and d2.actions[0]["amount"] == 290_000.0
