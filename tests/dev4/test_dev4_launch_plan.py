"""Dev 4: launch_plan_case (one launch decision in NEV vs holding) and the `plan-a` CLI. No network."""
import math

import pytest

from ground_segment import market as M

KIT = 175_750.0


def _case(**kw):
    base = dict(now_tick=1000, arrival_tick=1000, score_tick=1000, vehicle_build_usd=0.0, propellant_usd=0.0,
                payload_build_usd=KIT, output_per_tick=0.0, world_supply=100.0, cap_now=100.0, base_price=620.0)
    base.update(kw)
    return M.launch_plan_case(**base)


def test_plan_a_accounting_by_hand():
    # New insured $400k vehicle, $200k propellant, $6k stand runs, owned kit; no revenue, no debris.
    c = _case(vehicle_build_usd=400_000.0, insured=True, propellant_usd=200_000.0, stand_runs_usd=6_000.0)
    assert c["premium_usd"] == pytest.approx(32_000.0)                 # 8% of build cost
    assert c["insurance_payout_usd"] == pytest.approx(180_000.0)       # 45% of build cost
    assert c["cash_out_today_usd"] == pytest.approx(638_000.0)         # 400k + 32k + 200k + 6k
    assert c["hold_hardware_nev_usd"] == pytest.approx(140_600.0)      # 0.8 x kit
    assert c["immediate_nev_change_usd"] == pytest.approx(-118_000.0)  # -438k cash + 0.8 x 400k
    # success: -638,000 + 1.10 x 175,750 - 140,600 (the kit's 0.8x moves to 1.10x)
    assert c["nev_vs_hold_success_usd"] == pytest.approx(-585_275.0)
    # failure: -638,000 + 180,000 payout - 140,600 (kit lost)
    assert c["nev_vs_hold_failure_usd"] == pytest.approx(-598_600.0)
    assert c["expected_nev_change_usd"] == pytest.approx(-591_937.5)   # p = 0.5
    assert c["breakeven_p_success"] == math.inf                        # success itself loses


def test_owned_vehicle_counts_its_salvage_value():
    # Lifter-4-like: owned $200k vehicle and owned kit; only propellant is spent.
    c = _case(vehicle_build_usd=200_000.0, vehicle_owned=True, propellant_usd=90_000.0)
    assert c["cash_out_today_usd"] == pytest.approx(90_000.0)
    assert c["hold_hardware_nev_usd"] == pytest.approx(300_600.0)      # 0.8 x (200,000 + 175,750)
    assert c["immediate_nev_change_usd"] == pytest.approx(0.0)
    assert c["nev_vs_hold_failure_usd"] == pytest.approx(-390_600.0)
    # success: vehicle expended (worth 0), kit 1.10x: -90,000 + 193,325 - 300,600
    assert c["nev_vs_hold_success_usd"] == pytest.approx(-197_275.0)
    with pytest.raises(ValueError):
        _case(vehicle_build_usd=200_000.0, vehicle_owned=True, insured=True)


def test_one_tick_of_revenue_uses_price_with_our_supply():
    c = _case(score_tick=1001, output_per_tick=4.5, pass_share=0.656)
    sold = 4.5 * 0.656                                                  # 2.952 PFLOP
    price = 620.0 / (1.0 + 0.65 * (100.0 + sold) / 100.0)               # 371.44
    assert c["output_sold_per_tick"] == pytest.approx(2.952)
    assert c["expected_revenue_if_arrived_usd"] == pytest.approx(sold * price)
    assert sold * price == pytest.approx(1096.49, abs=0.01)
    # pass share applies to compute only
    e = _case(score_tick=1001, output_per_tick=10.0, pass_share=0.5, sector="beamed_energy", base_price=480.0)
    assert e["output_sold_per_tick"] == 10.0


def test_destination_hazard_halves_the_kit():
    # hazard ln2/100 over 100 ticks: S = 0.5, so kit = 175,750 x (1.10 x 0.5 + 0.05 x 0.5) = 101,056.25
    c = _case(score_tick=1100, hazard_dest=math.log(2) / 100)
    assert c["payload_survival_at_score"] == pytest.approx(0.5)
    assert c["nev_vs_hold_success_usd"] == pytest.approx(101_056.25 - 140_600.0)


def test_breakeven_and_stopover():
    # kit 100k owned, $10k propellant: success = -10k + 110k - 80k = +20k, failure = -90k
    kw = dict(payload_build_usd=100_000.0, propellant_usd=10_000.0)
    c = _case(**kw)
    assert c["nev_vs_hold_success_usd"] == pytest.approx(20_000.0)
    assert c["nev_vs_hold_failure_usd"] == pytest.approx(-90_000.0)
    assert c["breakeven_p_success"] == pytest.approx(90.0 / 110.0)
    assert c["expected_nev_change_usd"] == pytest.approx(-35_000.0)
    at_be = _case(p_success=90.0 / 110.0, **kw)
    assert at_be["expected_nev_change_usd"] == pytest.approx(0.0, abs=1e-6)
    # half the stacks lost at the stopover: given launch = 0.5 x 20k + 0.5 x -90k = -35k -> never pays
    s = _case(hazard_stopover=math.log(2) / 2, stopover_ticks=2, **kw)
    assert s["p_survive_stopover"] == pytest.approx(0.5)
    assert s["expected_nev_change_usd"] == pytest.approx(0.5 * -35_000.0 + 0.5 * -90_000.0)
    assert s["breakeven_p_success"] == math.inf


def test_delay_cost_is_one_tick_of_revenue_without_hazard():
    c = _case(score_tick=1002, output_per_tick=4.5, pass_share=0.656, p_success=1.0)
    sold = 4.5 * 0.656
    assert c["delay_cost_per_tick_usd"] == pytest.approx(sold * 620.0 / (1.0 + 0.65 * (100.0 + sold) / 100.0))


def test_matches_revenue_forecast_without_hazard_and_reports_match_end():
    c = _case(now_tick=2900, arrival_tick=3600, score_tick=M.FINALS_TICK, output_per_tick=4.5, pass_share=0.656,
              world_supply=370.0, supply_slope=0.1)
    f = M.revenue_forecast("orbital_compute", 4.5 * 0.656, 2900, 370.0, 100.0, 0.1, base=620.0,
                           start_tick=3600, end_tick=M.FINALS_TICK)
    assert c["expected_revenue_if_arrived_usd"] == pytest.approx(f["revenue_usd"])
    assert c["match_end"]["score_tick"] == 10_080
    assert c["match_end"]["expected_revenue_if_arrived_usd"] > c["expected_revenue_if_arrived_usd"]


def test_hazard_calibration():
    assert M.HAZARD_AT_100PCT == pytest.approx(math.log(270 / 63) / 665)
    assert M.HAZARD_AT_100PCT == pytest.approx(0.0021884, rel=1e-4)
    assert M.hazard_from_risk_pct(4.07) == pytest.approx(0.0407 * 0.0021884, rel=1e-4)


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def test_plan_a_cli_runs_on_fakes(monkeypatch, capsys, catalog):
    import httpx

    cat = dict(catalog, tick=2900, nodes=[{"id": "eml4_shipyard", "collision_risk_pct": 4.0},
                                          {"id": "sso_polar", "collision_risk_pct": 100.0}],
               economy={"company": {"hitl_flight_fee_usd": 2000.0, "hitl_autonomy_fee_usd": 750.0}})
    macro = {"sectors": {"orbital_compute": {"tick_world_supply": 370.0, "demand_capacity": 100.9,
                                             "base_price_usd": 620.0, "clearing_price_usd": 183.0}}}
    monkeypatch.setattr(httpx, "get", lambda url, timeout=30: _Resp(cat if url.endswith("/v1/catalog") else macro))
    M._main(["plan-a"])
    out = capsys.readouterr().out
    assert "PLAN A" in out and "LIFTER-4" in out and "ASSUMPTIONS" in out and "HOLD baseline" in out
    assert out.count("\n    3600  0.5 |") == 2
