"""Dev 4 local checks for market.py thermal equilibrium, forecast and launch EV (offer to the Evaluator)."""
import json
import math

import pytest

from ground_segment import market as M

MODS = [
    {"kind": "frame_orbital", "mass_t": 3.0, "import_cost": 34000.0, "power_gen_kw": 0.0, "power_draw_kw": 4.0,
     "heat_gen_kw": 3.0, "heat_reject_kw": 6.0, "storage_kwh": 50.0},
    {"kind": "solar_array", "mass_t": 0.85, "import_cost": 15000.0, "power_gen_kw": 120.0, "power_draw_kw": 0.0,
     "heat_gen_kw": 4.0, "heat_reject_kw": 0.0, "storage_kwh": 0.0},
    {"kind": "radiator", "mass_t": 1.0, "import_cost": 9000.0, "power_gen_kw": 0.0, "power_draw_kw": 1.5,
     "heat_gen_kw": 0.0, "heat_reject_kw": 180.0, "storage_kwh": 0.0},
    {"kind": "compute_cluster", "mass_t": 2.4, "import_cost": 72000.0, "power_gen_kw": 0.0, "power_draw_kw": 180.0,
     "heat_gen_kw": 176.0, "heat_reject_kw": 24.0, "storage_kwh": 40.0},
    {"kind": "battery_bank", "mass_t": 1.0, "import_cost": 16000.0, "power_gen_kw": 0.0, "power_draw_kw": 0.0,
     "heat_gen_kw": 2.0, "heat_reject_kw": 0.0, "storage_kwh": 850.0},
]
KIT = {"frame_orbital": 1, "compute_cluster": 1, "solar_array": 3, "battery_bank": 1, "radiator": 2}


def test_equilibrium_balances_heat():
    T = M.bus_equilibrium_k(193.0, 390.0, 250.0)
    assert M.radiator_rejection_kw(390.0, T, 250.0) == pytest.approx(193.0, rel=1e-6)
    assert M.bus_equilibrium_k(0.0, 390.0, 250.0) == 250.0
    assert M.bus_equilibrium_k(10.0, 0.0, 250.0) == math.inf


def test_compute_station_mk1_is_not_thermally_limited():
    b = M.power_thermal_budget(KIT, MODS, "sso_polar", T_sink=250.0)
    assert b["heat_kw"] == pytest.approx(193.0)
    assert b["rated_reject_kw"] == pytest.approx(390.0)
    assert 300.0 < b["T_bus_eq_k"] < 310.0 and b["compute_factor"] == 1.0 and b["thermal_ok"]


def test_max_duty_cycle_respects_limit():
    one_rad = dict(KIT, radiator=1)
    d = M.max_duty_cycle(one_rad, MODS, "sso_polar", T_limit_k=335.0)
    assert 0.0 < d < 1.5
    T = M.power_thermal_budget(one_rad, MODS, "sso_polar", duty_cycle=d)["T_bus_eq_k"]
    assert T == pytest.approx(335.0, abs=0.5)


def test_compute_factor_derates():
    assert M.compute_thermal_factor(300) == 1.0
    assert M.compute_thermal_factor(360) == pytest.approx(0.5)
    assert M.compute_thermal_factor(400) == 0.0


def test_supply_slope():
    assert M.supply_slope_per_tick([(0, 1.0)]) == 0.0
    assert M.supply_slope_per_tick([(0, 0.0), (10, 5.0), (20, 10.0)]) == pytest.approx(0.5)


def test_revenue_forecast_flat_matches_asset_case_and_growth_lowers_it():
    flat = M.revenue_forecast("beamed_energy", 3.0, 9000, 30.0, 120.0, 0.0, end_tick=9010)
    expected = sum(3.0 * M.clearing_price("beamed_energy", 33.0, M.q_cap("beamed_energy", t, 120.0, 9000))
                   for t in range(9000, 9010))
    assert flat["revenue_usd"] == pytest.approx(expected)
    grow = M.revenue_forecast("beamed_energy", 3.0, 9000, 30.0, 120.0, 1.0, end_tick=9010)
    assert grow["revenue_usd"] < flat["revenue_usd"]


def test_launch_go_no_go_breakeven_has_zero_ev():
    g = M.launch_go_no_go(2_000_000, 365_000, 90_000)
    at = M.launch_go_no_go(2_000_000, 365_000, 90_000, p_success=g["breakeven_p_success"])
    assert at["expected_value_usd"] == pytest.approx(0.0, abs=1e-6)


def test_record_macro_sample_dedupes(tmp_path):
    p = tmp_path / "m.jsonl"
    macro = {"tick": 5, "sectors": {"beamed_energy": {"tick_world_supply": 1.0, "demand_capacity": 2.0}}}
    assert len(M.record_macro_sample(str(p), macro)) == 1
    assert len(M.record_macro_sample(str(p), macro)) == 1
    assert json.loads(p.read_text().splitlines()[0])["supply"]["beamed_energy"] == 1.0
