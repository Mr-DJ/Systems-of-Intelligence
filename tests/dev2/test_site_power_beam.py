"""flight_sw/site_power_beam_v2.py: the beam stays on unless the bus is in danger (PowerSat-1, issue #54).

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry
from tools import lint_vm

SCRIPT = Path(__file__).resolve().parents[2] / "flight_sw" / "site_power_beam_v2.py"
# PowerSat-1 at tick 4280 (Evaluator's live watch on issue #54), with the Loop-A leak from tick 4199
NOW = {"bus_temp_k": 297.9, "health": 0.81, "collision_risk_pct": 100.0, "battery_pct": 0.9, "loop_a_kpa": 150.0,
       "loop_b_kpa": 250.0, "solar_gen_kw": 400.0, "cme_eta_ticks": -1.0, "flare_active": False,
       "edac_seu_count": 0, "sel_latched": False, "in_conjunction": False}


def _step():
    return load_entry(SCRIPT, "step_site")


def test_lint_passes():
    errors, _ = lint_vm.lint_vm_report(SCRIPT, "step_site")
    assert errors == []


def test_powersat_1_readings_keep_the_beam_on_with_repair_and_evasion():
    cmd = _step()(dict(NOW), {})
    assert cmd["enabled"] == True and cmd["duty_cycle"] == 1.0  # noqa: E712
    assert cmd["auto_repair"] == True and cmd["evade_conjunction"] == True  # noqa: E712
    assert cmd["coolant_loop"] == "loop_b"
    assert "power_beam_target_node" not in cmd


@pytest.mark.parametrize("telem", [
    {},                                                                       # every key missing
    dict(NOW, solar_gen_kw=0.0, solar_flux=0.0, battery_pct=0.2),             # eclipse, low battery
    dict(NOW, flare_active=True),                                             # flare
    dict(NOW, cme_eta_ticks=1.0),                                             # CME one tick away
    dict(NOW, cme_eta_ticks=-1.0),                                            # no CME
    dict(NOW, battery_pct=None, bus_temp_k=290.0),                            # a null reading
], ids=["no-keys", "eclipse", "flare", "cme-inbound", "no-cme", "null-battery"])
def test_the_beam_is_never_switched_off_for_a_reading_that_does_not_threaten_the_bus(telem):
    cmd = _step()(telem, {})
    assert cmd["enabled"] == True and cmd["duty_cycle"] == 1.0  # noqa: E712


def test_heat_and_latch_up_do_cut_the_duty():
    step = _step()
    assert step(dict(NOW, bus_temp_k=330.0), {})["duty_cycle"] == 1.0   # inside the 245..335 K band: full income
    assert 0.0 < step(dict(NOW, bus_temp_k=340.0), {})["duty_cycle"] < 1.0
    # PowerSat-1 went from 346 K to 405 K in 14 ticks: no beam at or above the server's 345 K throttle point
    assert step(dict(NOW, bus_temp_k=345.0), {})["duty_cycle"] == 0.0
    assert step(dict(NOW, bus_temp_k=360.0), {})["duty_cycle"] == 0.0
    cmd = step(dict(NOW, sel_latched=True), {})
    assert cmd["avionics_power_cycle"] == True and cmd["duty_cycle"] == 0.0  # noqa: E712
    assert cmd["enabled"] == True  # noqa: E712 - never latch the site off


def test_a_leaking_loop_is_left_for_good_and_the_heater_runs_when_cold():
    step = _step()
    mem = {}
    assert step(dict(NOW), mem)["coolant_loop"] == "loop_b"
    assert step(dict(NOW, loop_a_kpa=250.0), mem)["coolant_loop"] == "loop_b"
    assert step(dict(NOW, bus_temp_k=230.0), {})["heater_kw"] == 40.0
    assert step(dict(NOW, edac_seu_count=9), {})["edac_scrub"] == True  # noqa: E712
