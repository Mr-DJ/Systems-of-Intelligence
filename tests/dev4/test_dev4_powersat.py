"""Dev 4: PowerSat design chooser and the `plan-beam` CLI (beamed-energy NEV case). No network."""

import pytest

from ground_segment import market as M


@pytest.fixture
def mods(catalog):
    # the conftest catalog plus the 120 kW ROSA (values from the live catalog)
    return catalog["modules"] + [{"kind": "solar_array", "import_cost": 15_000.0, "mass_t": 0.85,
                                  "power_gen_kw": 120.0, "heat_gen_kw": 4.0}]


@pytest.fixture
def mods_frame_heat(mods):
    # the live frame_orbital also generates 3 kW, rejects 6 kW, draws 4 kW and stores 50 kWh
    out = [dict(m) for m in mods]
    for m in out:
        if m["kind"] == "frame_orbital":
            m.update(heat_gen_kw=3.0, heat_reject_kw=6.0, power_draw_kw=4.0, storage_kwh=50.0)
    return out


def test_bare_powersat_budgets_by_hand(mods_frame_heat):
    d = M.powersat_design({"frame_orbital": 1, "solar_power_transmitter": 1}, mods_frame_heat, "geo_ring",
                          manufacturing_mult=0.95)
    assert d["mass_t"] == pytest.approx(6.8)
    assert d["build_cost_usd"] == pytest.approx(96_900.0)            # (34,000 + 68,000) x 0.95
    assert d["beamed_mwh"] == pytest.approx(3.556224)                # 420 kW x 8.64 h x 1.00 x 0.98
    assert d["beamed_mwh_low"] == pytest.approx(3.556224 * 0.82)
    assert d["draw_kw"] == pytest.approx(16.0) and d["avg_gen_kw"] == 0.0 and not d["power_ok"]
    # 71 kW heat, 42 kW rated rejection: 42 x (364^4 - 212^4) / 9.19e9 = 71.0 -> ~364 K, above the 335 K hold band
    assert d["T_bus_eq_k"] == pytest.approx(364.0, abs=0.5) and not d["thermal_ok"]
    assert d["vacuum_only"] == "no" and not d["closes"]


def test_meo_beam_and_eclipse_by_hand():
    assert M.longest_eclipse_h("geo_ring") == pytest.approx(1.1556, abs=1e-3)   # geometric: 2 asin(6371/42164)/2pi x 23.934
    assert M.longest_eclipse_h("meo_ring") == pytest.approx(1.2096)             # (1 - 0.86) x 8.64 beats geometric 0.92 h
    assert M.longest_eclipse_h("meo_ring", duty_min=1.0) == pytest.approx(0.9221, abs=1e-3)


def test_chosen_design_is_lightest_closing(mods_frame_heat):
    for node, mwh in (("geo_ring", 3.556224), ("meo_ring", 2.746276)):     # meo: 3.6288 x 0.88 x 0.86
        c = M.choose_powersat(mods_frame_heat, node, manufacturing_mult=0.95)
        assert c["modules"] == {"frame_orbital": 1, "solar_power_transmitter": 1, "solar_array": 1, "radiator": 1}
        assert c["mass_t"] == pytest.approx(8.65)
        assert c["build_cost_usd"] == pytest.approx(119_700.0)          # 126,000 x 0.95
        assert c["beamed_mwh"] == pytest.approx(mwh, rel=1e-6)
        assert c["draw_kw"] == pytest.approx(17.5)                       # frame 4 + transmitter 12 + radiator 1.5
        # 75 kW heat on 222 kW rated: radiators reject exactly the load at T_eq
        assert M.radiator_rejection_kw(222.0, c["T_bus_eq_k"], 212.0) == pytest.approx(75.0, rel=1e-6)
        assert 218.0 <= c["T_bus_eq_k"] <= 335.0
        assert c["storage_kwh"] == pytest.approx(110.0)                  # frame 50 + transmitter 60
        assert c["eclipse_need_kwh"] == pytest.approx(17.5 * M.longest_eclipse_h(node) / 0.92)
        assert c["vacuum_only"] == "unknown" and c["closes"]


def test_transmitter_powering_bus_shrinks_the_beam(mods_frame_heat):
    d = M.powersat_design({"frame_orbital": 1, "solar_power_transmitter": 1, "radiator": 1}, mods_frame_heat,
                          "geo_ring", transmitter_powers_bus=True)
    assert d["power_ok"] and d["closes"]
    assert d["beamed_mwh"] == pytest.approx((420.0 * 0.98 - 17.5) / 1000.0 * 8.64)


def test_two_transmitters_are_vacuum_only(mods_frame_heat):
    d = M.powersat_design({"frame_orbital": 1, "solar_power_transmitter": 2, "solar_array": 1, "radiator": 2},
                          mods_frame_heat, "geo_ring")
    assert d["vacuum_only"] == "yes" and not d["closes"]


def test_register_blueprint_action_shape(mods_frame_heat):
    c = M.choose_powersat(mods_frame_heat, "geo_ring")
    assert M.register_blueprint_action(c, "PowerSat-GEO-1") == {
        "kind": "register_blueprint", "name": "PowerSat-GEO-1", "frame": "frame_orbital",
        "modules": ["solar_power_transmitter", "solar_array", "radiator"]}


def test_h3s_reach_interpolation():
    assert M.h3s_dv_at_sso(8.0) == pytest.approx(5.72)
    assert M.h3s_dv_at_sso(8.65) == pytest.approx(6.05 - 0.41 * 0.65 / 1.8 - 0.33)
    assert M.h3s_dv_at_sso(6.8) == pytest.approx(6.00)                    # exactly the geo_ring need: no margin


def test_beam_launch_case_by_hand():
    kw = dict(now_tick=3194, arrival_tick=4000, vehicle_build_usd=391_935.0, propellant_usd=200_000.0,
              payload_build_usd=119_700.0, payload_owned=False, output_per_tick=3.556224, sector="beamed_energy",
              world_supply=80.0, cap_now=129.6, base_price=480.0, insured=True, stand_runs_usd=0.0)
    c = M.launch_plan_case(score_tick=4000, **kw)                       # no revenue yet
    assert c["cash_out_today_usd"] == pytest.approx(391_935 + 119_700 + 31_354.8 + 200_000)
    assert c["hold_hardware_nev_usd"] == 0.0
    assert c["nev_vs_hold_failure_usd"] == pytest.approx(-742_989.8 + 176_370.75)
    assert c["nev_vs_hold_success_usd"] == pytest.approx(-742_989.8 + 1.10 * 119_700)
    one = M.launch_plan_case(score_tick=4001, **kw)                     # one tick of sales
    # q_cap grows (161 - 115) / 10080 per tick over 806 ticks; price = 480 / (1 + 0.65 x 83.556 / cap)
    cap = 129.6 + 46.0 / 10_080 * (4000 - 3194)
    rev = 3.556224 * 480.0 / (1 + 0.65 * 83.556224 / cap)
    assert one["expected_revenue_if_arrived_usd"] == pytest.approx(rev)
    assert rev == pytest.approx(1_212.8, abs=0.1)              # cap 133.28 -> $341.03/MWh


class _Resp:
    def __init__(self, data):
        self._d = data

    def json(self):
        return self._d


def test_plan_beam_cli_runs_on_fakes(monkeypatch, capsys, catalog, mods_frame_heat):
    import httpx

    cat = dict(catalog, tick=3194, modules=mods_frame_heat,
               earth_spaceports=[dict(catalog["earth_spaceports"][0], manufacturing_cost_mult=0.95)],
               nodes=[{"id": "geo_ring", "collision_risk_pct": 3.4,
                       "orbital_elements": {"a": 42164.0, "period_hours": 23.934}},
                      {"id": "meo_ring", "collision_risk_pct": 71.5}],
               economy={"company": {"hitl_flight_fee_usd": 2000.0, "hitl_autonomy_fee_usd": 750.0}})
    macro = {"sectors": {"beamed_energy": {"tick_world_supply": 80.0, "demand_capacity": 129.6,
                                           "base_price_usd": 480.0, "clearing_price_usd": 343.0}}}
    monkeypatch.setattr(httpx, "get", lambda url, timeout=30: _Resp(cat if url.endswith("/v1/catalog") else macro))
    M._main(["plan-beam", "--extra-cost", "50000"])
    out = capsys.readouterr().out
    assert "CHOSEN @ geo_ring" in out and "CHOSEN @ meo_ring" in out and "ASSUMPTIONS" in out
    assert '"kind": "register_blueprint"' in out
    assert "SHORT by" in out and "REACHES" in out
    assert out.count("\n    4000  0.5 |") == 2
    assert "extra cost $50,000" in out
