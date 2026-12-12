"""flight_sw/site_power_beam_v3.py: site_power_beam_v2 plus the cookbook's storm rule, for the two GEO satellites.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry
from tools import lint_vm, sim_site

FLIGHT = Path(__file__).resolve().parents[2] / "flight_sw"
SCRIPT = FLIGHT / "site_power_beam_v3.py"
V2 = FLIGHT / "site_power_beam_v2.py"
# GeoSat-A / GeoSat-B after deployment at geo_ring (issue #54, tick 4762): bus 290 K, health 1.0, risk 4.2%
GEO = {"bus_temp_k": 290.0, "health": 1.0, "collision_risk_pct": 4.2, "battery_pct": 0.6, "loop_a_kpa": 250.0,
       "loop_b_kpa": 250.0, "solar_gen_kw": 400.0, "cme_eta_ticks": -1.0, "flare_active": False,
       "edac_seu_count": 0, "sel_latched": False, "in_conjunction": False}


def _step(path=SCRIPT):
    return load_entry(path, "step_site")


def test_lint_passes():
    errors, _ = lint_vm.lint_vm_report(SCRIPT, "step_site")
    assert errors == []


def test_dry_run_is_go_on_every_row():
    assert [r for r in sim_site.dry_run(SCRIPT) if not r["ok"]] == []


def test_geo_readings_keep_the_beam_on():
    cmd = _step()(dict(GEO), {})
    assert cmd["enabled"] == True and cmd["duty_cycle"] == 1.0  # noqa: E712
    assert cmd["evade_conjunction"] == True and cmd["auto_repair"] == True  # noqa: E712
    assert "power_beam_target_node" not in cmd


@pytest.mark.parametrize("storm", [
    {"flare_active": True}, {"cme_eta_ticks": 0.0}, {"cme_eta_ticks": 1.0}, {"cme_eta_ticks": 2.0},
    {"cme_eta_ticks": 0},
])
def test_a_storm_takes_the_load_off_without_disabling_the_site(storm):
    cmd = _step()(dict(GEO, **storm), {})
    assert cmd["duty_cycle"] == 0.0
    assert cmd["enabled"] == True  # noqa: E712 - False latches on the server; duty 0 is the shed


@pytest.mark.parametrize("calm", [
    {"cme_eta_ticks": -1.0}, {"cme_eta_ticks": -1}, {"cme_eta_ticks": None}, {"cme_eta_ticks": 3.0},
    {"cme_eta_ticks": 40.0}, {"flare_active": None}, {"flare_active": False},
])
def test_no_storm_no_cut(calm):
    assert _step()(dict(GEO, **calm), {})["duty_cycle"] == 1.0


def test_the_beam_comes_back_on_the_first_tick_after_the_storm():
    step, mem = _step(), {}
    seq = [dict(GEO, cme_eta_ticks=2.0), dict(GEO, cme_eta_ticks=1.0), dict(GEO, cme_eta_ticks=0.0),
           dict(GEO, flare_active=True), dict(GEO)]
    duties = [step(t, mem)["duty_cycle"] for t in seq]
    assert duties == [0.0, 0.0, 0.0, 0.0, 1.0]


def test_scrub_and_evasion_still_run_during_a_storm():
    cmd = _step()(dict(GEO, flare_active=True, edac_seu_count=9, collision_risk_pct=66.0), {})
    assert cmd["edac_scrub"] == True and cmd["evade_conjunction"] == True  # noqa: E712
    assert cmd["duty_cycle"] == 0.0


BUS = [200.0, 244.0, 290.0, 335.0, 336.0, 340.0, 344.9, 345.0, 346.0, 360.0, 380.0, 396.0, 405.0]


@pytest.mark.parametrize("bus", BUS)
def test_outside_a_storm_it_commands_exactly_what_the_reviewed_v2_commands(bus):
    rows = [dict(GEO, bus_temp_k=bus), dict(GEO, bus_temp_k=bus, loop_a_kpa=150.0),
            dict(GEO, bus_temp_k=bus, sel_latched=True), dict(GEO, bus_temp_k=bus, edac_seu_count=9),
            dict(GEO, bus_temp_k=bus, health=0.6), {}, {k: None for k in GEO}]
    m3, m2 = {}, {}
    s3, s2 = _step(), _step(V2)
    for row in rows:
        assert s3(dict(row), m3) == s2(dict(row), m2)
