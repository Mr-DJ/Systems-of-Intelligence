"""market.py: demand, costs and the #21 review fixes (issue #31)."""
import math

import pytest

from ground_segment import market as M


def test_price_curve_and_marginal_revenue_positive():
    assert M.clearing_price("orbital_compute", 90, 90) == pytest.approx(620 / 1.65)
    h = 1e-6
    f = lambda q: q * M.clearing_price("orbital_compute", q + 10, 90)  # noqa: E731
    assert M.marginal_revenue("orbital_compute", 5, 10, 90) == pytest.approx((f(5 + h) - f(5 - h)) / (2 * h), rel=1e-5)
    assert M.marginal_revenue("orbital_compute", 1e6, 10, 90) > 0


def test_spot_cost_small_order_is_ask():
    assert M.spot_buy_cost(100.0, 0.001, "lox") == pytest.approx(0.107, rel=1e-3)


def test_new_seller_marginal_equals_gross():
    a = M.asset_case("x", "orbital_compute", 4.5, 72_000, 1000, world_supply=15.5, our_supply=0, cap=90)
    assert a["revenue_per_tick"] == pytest.approx(a["gross_revenue_per_tick"])
    assert a["cannibalised_per_tick"] == pytest.approx(0.0)


def test_marginal_revenue_counts_price_drop_on_existing_sales():
    """Review #21 point 1: with 20 PFLOP already sold, the gain is q_new*P_new - q_old*P_old, not output*P_new."""
    a = M.asset_case("x", "orbital_compute", 4.5, 72_000, 1000, world_supply=60, our_supply=20, cap=90)
    p_old = M.clearing_price("orbital_compute", 60, 90)
    p_new = M.clearing_price("orbital_compute", 64.5, 90)
    assert a["revenue_per_tick"] == pytest.approx(24.5 * p_new - 20 * p_old)
    assert a["revenue_per_tick"] < a["gross_revenue_per_tick"]
    assert a["payback_ticks_module_only"] == pytest.approx(72_000 / a["revenue_per_tick"])


def test_transmitter_subtracts_own_draw():
    """Review #21 point 2: 12 kW of the 420 kW is the module's own draw."""
    assert M.transmitter_mwh("geo_ring") == pytest.approx(0.408 * 8.64 * 1.0 * 0.98)
    assert M.transmitter_mwh("geo_ring") / M.transmitter_mwh("geo_ring", draw_kw=0.0) == pytest.approx(408 / 420)


def test_full_payback_includes_support(catalog):
    """Review #21 point 3: payback with launch, frame, radiator and fuel as well as module-only."""
    support = M.support_capex(catalog)
    fill = M.load_fill_cost(catalog["spot_prices_by_hub"]["earth_andoya"], M.MK1_LOAD_T)
    assert support == pytest.approx(34_000 + 9_000 + fill)
    a = M.asset_case("tx", "beamed_energy", 3.4, 68_000, 1800, 33.5, cap=121.6, support_capex_usd=support)
    assert a["payback_ticks_full"] > a["payback_ticks_module_only"]
    assert a["full_capex_usd"] == pytest.approx(68_000 + support)


def test_default_vehicle_is_full_mk1_load(catalog):
    """Review #21 point 4: ~520 t Mk-I load (quickstart step 3), not 360 t."""
    assert sum(M.MK1_LOAD_T.values()) == pytest.approx(520.1)
    rows = {r["spaceport_id"]: r for r in M.rank_spaceports(catalog, "sso_polar")}
    mids = catalog["spot_prices_by_hub"]["earth_andoya"]
    assert rows["earth_andoya"]["fill_cost_usd"] == pytest.approx(M.load_fill_cost(mids, M.MK1_LOAD_T))
    assert rows["earth_andoya"]["fill_cost_usd"] == pytest.approx(
        M.vehicle_fill_cost(mids, [("methalox", 410.0), ("hydrolox", 110.0)]), rel=0.01)


def test_collision_risk_shortens_expected_life():
    assert M.expected_ticks_alive(0.0, 500) == 500
    assert M.expected_ticks_alive(100.0, 8000) == pytest.approx(100 / math.log(1000), rel=1e-6)
    assert M.expected_ticks_alive(1.3, 8000) > M.expected_ticks_alive(5.7, 8000) > M.expected_ticks_alive(100, 8000)
    assert M.expected_ticks_alive(50.0, 100) == pytest.approx(100 * 0.5 / math.log(2))


def test_money_plan_ranks_debris_free_orbits_first(catalog, macro):
    """Review #31: debris risk is part of the score; at 100% SSO/LEO lose money, MEO/GEO don't."""
    plan = {c["asset"].split(" @ ")[1].split(" ")[0] + ":" + c["sector"]: c for c in M.money_plan(catalog, macro)}
    meo, geo = plan["meo_ring:beamed_energy"], plan["geo_ring:beamed_energy"]
    sso, leo = plan["sso_polar:beamed_energy"], plan["leo_return:beamed_energy"]
    assert meo["collision_risk_pct"] == 1.3 and sso["collision_risk_pct"] == 100.0
    assert meo["risk_adjusted_net_to_end"] > 0 and geo["risk_adjusted_net_to_end"] > 0
    assert sso["risk_adjusted_net_to_end"] < 0 and leo["risk_adjusted_net_to_end"] < 0


def test_missing_prices_rank_last(catalog):
    rows = M.rank_spaceports({**catalog, "spot_prices_by_hub": {}, "spot_prices_earth": None}, "leo_equatorial")
    assert all(r["score_usd"] is None for r in rows)
    alc = next(r for r in M.rank_spaceports(catalog, "leo_equatorial") if r["spaceport_id"] == "earth_alcantara")
    assert alc["fill_cost_usd"] is not None and alc["fill_cost_usd"] > 0  # Earth mids x multiplier fallback


def test_budget_catches_eclipse_brownout(catalog):
    b = M.power_thermal_budget({"compute_cluster": 1, "solar_power_transmitter": 1, "radiator": 2},
                               catalog["modules"], node="leo_return")
    assert b["eclipse_ok"] is False and b["ok"] is False
