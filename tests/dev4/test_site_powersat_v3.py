"""PowerSat site autonomy v3 (live as edge-42049). Run: .venv/bin/python -m pytest tests/dev4 -q

The v1/v2 programs read `cme_eta_ticks == -1` (no CME inbound) as "< 2" and switched the beam off every tick.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry
from tools import lint_vm

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "flight_sw" / "site_powersat_v3.py"
QUIET = {"cme_eta_ticks": -1, "flare_active": False, "bus_temp_k": 290.0, "sel_latched": False}


@pytest.fixture
def step_site():
    return load_entry(SITE, "step_site")


def test_lints_for_the_vm():
    assert lint_vm.lint_vm_source(SITE, "step_site") == []


def test_empty_telemetry_keeps_the_beam_on(step_site):
    cmd = step_site({}, {})
    assert cmd["enabled"] == True  # noqa: E712 - the VM has no `is`
    assert cmd["duty_cycle"] == 1.0
    assert cmd["coolant_loop"] == "loop_b"


def test_no_cme_inbound_keeps_the_beam_on(step_site):
    """The real bug: -1 means no CME, not an imminent one."""
    for eta in (-1, -1.0, 2, 50):
        cmd = step_site(dict(QUIET, cme_eta_ticks=eta), {})
        assert cmd["enabled"] == True and cmd["duty_cycle"] == 1.0, eta  # noqa: E712


@pytest.mark.parametrize("telem", [{"cme_eta_ticks": 0}, {"cme_eta_ticks": 1}, {"flare_active": True}])
def test_cme_or_flare_switches_the_beam_off(step_site, telem):
    cmd = step_site(dict(QUIET, **telem), {})
    assert cmd["enabled"] == False and cmd["duty_cycle"] == 0.0  # noqa: E712


@pytest.mark.parametrize("bus_k, duty", [(330.0, 1.0), (340.0, 0.6), (365.0, 0.2)])
def test_hot_bus_throttles(step_site, bus_k, duty):
    cmd = step_site(dict(QUIET, bus_temp_k=bus_k), {})
    assert cmd["duty_cycle"] == duty and cmd["heater_kw"] == 0.0


def test_cold_bus_turns_the_heater_on(step_site):
    assert step_site(dict(QUIET, bus_temp_k=240.0), {})["heater_kw"] > 0.0
    assert step_site(dict(QUIET, bus_temp_k=250.0), {})["heater_kw"] == 0.0


def test_latch_up_power_cycles_with_zero_duty(step_site):
    cmd = step_site(dict(QUIET, sel_latched=True), {})
    assert cmd["avionics_power_cycle"] == True and cmd["duty_cycle"] == 0.0  # noqa: E712
