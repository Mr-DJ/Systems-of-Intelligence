"""Smaller findings from the red-team pass in issue #99.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry
from tools import lint_vm, sim_landing

ROOT = Path(__file__).resolve().parents[2]
LANDER = ROOT / "flight_sw" / "booster_landing_v1.py"
SITE = ROOT / "flight_sw" / "site_autonomy_v1.py"


def _telem_row():
    seen = {}

    def spy(telem, mem):
        if not seen:
            seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_landing.fly(spy, t_max=1.0)
    return seen


@pytest.mark.parametrize("engines", [1, 2, 3, 4])
def test_lander_never_asks_for_more_engines_than_the_stage_has(engines):
    step = sim_landing.load_step(LANDER)
    row = _telem_row()
    for ph in range(5):
        for alt, vr in ((60_000.0, -900.0), (20_000.0, -700.0), (2_000.0, -150.0), (50.0, -10.0)):
            telem = dict(row, engine_count=engines, max_thrust_kn=890.0 * engines, alt_m=alt, v_radial_ms=vr,
                         dyn_pressure_pa=65_000.0, downrange_m=900_000.0)
            cmd = step(telem, {"ph": ph})
            assert 1 <= cmd.get("active_engines", 1) <= engines, (ph, alt, cmd)


def test_lander_lands_when_thrust_telemetry_is_zero_while_coasting_and_the_engine_rating_is_missing():
    """max_thrust_kn only covers burning engines and single_engine_thrust_kn is absent: 48 m/s crash before."""
    base = sim_landing.load_step(LANDER)

    def no_rating(telem, mem):
        t = dict(telem)
        t.pop("single_engine_thrust_kn", None)
        return base(t, mem)

    res = sim_landing.fly(no_rating, thrust_telem="active")
    assert res["outcome"] == "landed", res


def test_site_heater_comes_on_before_the_bus_freezes():
    """Freeze damage starts below 218 K and batteries derate below 238 K (live SKILL.md): 200 K is too late."""
    step_site = load_entry(SITE, "step_site")
    base = {"battery_pct": 0.9, "fuel_lh2_t": 0.0, "flare_active": False, "cme_eta_ticks": -1.0, "solar_dust_coat": 0.0}
    assert step_site(dict(base, bus_temp_k=290.0), {})["heater_kw"] == 0.0
    assert step_site(dict(base, bus_temp_k=240.0), {})["heater_kw"] > 0.0
    assert step_site(dict(base, bus_temp_k=220.0), {})["heater_kw"] >= step_site(dict(base, bus_temp_k=240.0), {})["heater_kw"]
    assert step_site(dict(base, bus_temp_k=205.0), {})["heater_kw"] <= 150.0


def test_lint_checks_site_telemetry_keys(tmp_path):
    bad = tmp_path / "bad_site.py"
    bad.write_text('def step_site(telem, mem):\n    t = telem["bus_temperature_k"]\n    return {}\n')
    assert any("bus_temperature_k" in e for e in lint_vm.lint_vm_source(bad, "step_site"))
    ok = tmp_path / "ok_site.py"
    ok.write_text('def step_site(telem, mem):\n    t = telem["bus_temp_k"]\n    x = telem["inv_lox"]\n'
                  '    y = telem.get("dep_water_ice", 0.0)\n    return {}\n')
    assert lint_vm.lint_vm_source(ok, "step_site") == []
    assert lint_vm.lint_vm_source(SITE, "step_site") == []
