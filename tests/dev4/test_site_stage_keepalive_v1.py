"""Stage keep-alive site program (live as edge-43311). Run: .venv/bin/python -m pytest tests/dev4 -q

Bound to a Heavy-3S upper stage before launch so it survives the LEO stopover: without it the stage at
leo_equatorial was shattered by debris 19 ticks after arrival (SPACE_RACE_NOTES §14).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry
from tools import lint_vm

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "flight_sw" / "site_stage_keepalive_v1.py"


@pytest.fixture
def step_site():
    return load_entry(SITE, "step_site")


def test_lints_for_the_vm():
    assert lint_vm.lint_vm_source(SITE, "step_site") == []


def test_empty_telemetry_is_safe(step_site):
    cmd = step_site({}, {})
    assert cmd["enabled"] == True and cmd["edac_scrub"] == True  # noqa: E712 - the VM has no `is`
    assert cmd["cryocooler_kw"] == 0.0 and cmd["coolant_loop"] == "loop_b"


@pytest.mark.parametrize("telem", [{"collision_risk_pct": 100.0}, {"in_conjunction": True}])
def test_debris_evades(step_site, telem):
    assert step_site(telem, {})["evade_conjunction"] == True  # noqa: E712


def test_low_risk_does_not_evade(step_site):
    assert "evade_conjunction" not in step_site({"collision_risk_pct": 1.0}, {})


def test_latch_up_power_cycles_and_damage_repairs(step_site):
    assert step_site({"sel_latched": True}, {})["avionics_power_cycle"] == True  # noqa: E712
    assert step_site({"health": 0.9}, {})["auto_repair"] == True  # noqa: E712
    assert "auto_repair" not in step_site({"health": 1.0}, {})


def test_cold_bus_heats(step_site):
    assert step_site({"bus_temp_k": 230.0}, {})["heater_kw"] > 0.0
    assert step_site({"bus_temp_k": 290.0}, {})["heater_kw"] == 0.0
