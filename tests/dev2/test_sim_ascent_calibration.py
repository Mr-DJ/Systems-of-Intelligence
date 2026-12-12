"""tools/sim_ascent.py against the server: the two flight-stand runs in issue #30, and multi-stage vehicles.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import sim_ascent

STAND_SCRIPT = Path(__file__).parent / "fixtures" / "stand_ascent_v1.py"
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("payload, s2_left_t, mass_at_cutoff_t, peri_km, apo_km",
                         [(0.0, 18.63, 32.83, 199.4, 205.4), (12.5, 7.34, 34.05, 195.8, 206.3)])
def test_sim_reproduces_the_stand_runs(payload, s2_left_t, mass_at_cutoff_t, peri_km, apo_km):
    """Server-measured (earth_andoya, azimuth -20, Mk-I): Stage 2 propellant left, stack mass at cutoff, orbit.
    The stand script reads body_mu_m3_s2, which the server sent that morning, so it flies the documented layout."""
    res = sim_ascent.fly(sim_ascent.load_step(STAND_SCRIPT), az=-20.0, payload=payload, telem_layout="v18.4")
    assert res["outcome"] == "orbit_achieved", res
    assert res["s2_fuel_left"] == pytest.approx(s2_left_t, abs=0.05)
    assert res["mass_t"] == pytest.approx(mass_at_cutoff_t, abs=0.05)
    # the orbit only fits with the server's gravity, mu = g0 * R^2 (with the real Earth mu perigee is 20 km low)
    assert res["peri_km"] == pytest.approx(peri_km, abs=6.0)
    assert res["apo_km"] == pytest.approx(apo_km, abs=2.0)


def test_stage_sep_with_throttle_zero_is_not_a_cutoff():
    """The stand script separates with throttle 0.0 on the same step; the server flew on."""
    res = sim_ascent.fly(sim_ascent.load_step(STAND_SCRIPT), az=-20.0, telem_layout="v18.4")
    assert res["stage"] == 1 and res["sep_state"]["fuel_t"] < 1.0


def test_default_vehicle_is_still_the_mk1():
    res = sim_ascent.fly(sim_ascent.load_step(ROOT / "flight_sw" / "ascent_v2.py"), az=-20.0, payload=12.5)
    assert res["outcome"] == "orbit_achieved"
    assert res["fuel_left"][1] == res["s2_fuel_left"] and len(res["fuel_left"]) == 2
    assert res["sep_state"]["fuel_t"] == pytest.approx(28.0, abs=3.0)


def test_a_three_stage_vehicle_separates_twice():
    veh = sim_ascent.heavy_3s()
    assert [round(s["dry"], 1) for s in veh["stages"]] == [50.8, 28.4, 8.8]   # spec dry-mass floor, 88.0 t in all
    seen = []

    def burn_up(telem, mem):
        if telem["stage_idx"] not in seen:
            seen.append(telem["stage_idx"])
        return {"throttle": 1.0, "pitch_deg": 90.0, "stage_sep": telem["stage_fuel_t"] <= 0.5}

    res = sim_ascent.fly(burn_up, az=-20.0, payload=8.0, vehicle=veh, t_max=700.0)
    assert seen == [0, 1, 2]
    assert res["outcome"] in ("fuel_exhausted", "timeout_no_seco")
