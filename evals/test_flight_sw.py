from __future__ import annotations

import math
from pathlib import Path

from evals.vm_shim import load_entry
from tools import lint_vm

ROOT = Path(__file__).resolve().parents[1]
FLIGHT = ROOT / "flight_sw"
MU_EARTH = 3.986004418e14
R_EARTH = 6.371e6


def _circular_telem(alt_m: float = 250_000.0) -> dict:
    r = R_EARTH + alt_m
    v = math.sqrt(MU_EARTH / r)
    return {
        "alt_m": alt_m,
        "r_m": r,
        "body_radius_m": R_EARTH,
        "body_mu_m3_s2": MU_EARTH,
        "v_radial_ms": 0.0,
        "v_tangential_ms": v,
        "dyn_pressure_pa": 0.0,
        "max_q_limit_pa": 54_000.0,
        "target_alt_m": 200_000.0,
        "stage_idx": 1,
        "stage_fuel_t": 0.0,
        "fairing_attached": False,
        "mass_t": 30.0,
        "max_thrust_kn": 600.0,
        "local_g_ms2": 9.3,
    }


def test_every_flight_script_passes_vm_lint():
    scripts = sorted(FLIGHT.glob("*.py"))
    assert scripts, "no flight software found"
    for path in scripts:
        entry = "step_site" if "site" in path.name else "step"
        assert lint_vm.lint_vm_source(path, entry) == [], f"{path.name} fails VM lint"


def test_ascent_v1_commands_explicit_seco():
    step = load_entry(FLIGHT / "ascent_v1.py", "step")
    cmd = step(_circular_telem(), {})
    assert cmd["throttle"] == 0.0


def test_ascent_v2_commands_explicit_seco():
    step = load_entry(FLIGHT / "ascent_v2.py", "step")
    cmd = step(_circular_telem(), {})
    assert cmd["throttle"] == 0.0


def test_site_autonomy_sheds_load_on_low_battery():
    step_site = load_entry(FLIGHT / "site_autonomy_v1.py", "step_site")
    telem = {
        "battery_pct": 0.1,
        "bus_temp_k": 250.0,
        "fuel_lh2_t": 0.0,
        "flare_active": False,
        "cme_eta_ticks": 99,
        "solar_dust_coat": 0.0,
    }
    assert step_site(telem, {})["duty_cycle"] == 0.0
