"""site_stage_keepalive_v2 must hold cryo tank ullage below the 285 kPa relief threshold.

v1 (edge-43311) ran cryocooler_kw 0.0; geo_campaign stages at LEO then logged TELEMETRY ANOMALY
[cryo_ullage] at 315 kPa. Command range: cryocooler_kw 0..120 (spacerace-docs/FLIGHT_VM_SPEC.md).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from evals.vm_shim import load_entry

V1 = Path(__file__).resolve().parent.parent / "flight_sw" / "site_stage_keepalive_v1.py"
V2 = Path(__file__).resolve().parent.parent / "flight_sw" / "site_stage_keepalive_v2.py"


@pytest.fixture(scope="module")
def step():
    return load_entry(V2, "step_site")


def test_overpressure_drives_cooler_hard(step):
    cmd = step({"lox_ullage_kpa": 150.0, "lh2_ullage_kpa": 315.0, "lch4_ullage_kpa": None,
                "fuel_lox_t": 5.0, "fuel_lh2_t": 1.0}, {})
    assert cmd["cryocooler_kw"] >= 100.0
    assert cmd["cryocooler_kw"] <= 120.0


def test_just_over_threshold_uses_floor(step):
    assert step({"lox_ullage_kpa": 251.0}, {})["cryocooler_kw"] == 20.0


def test_normal_pressure_with_propellant_gets_baseline(step):
    cmd = step({"lox_ullage_kpa": 200.0, "lh2_ullage_kpa": 200.0, "lch4_ullage_kpa": 200.0,
                "fuel_lox_t": 3.0, "fuel_lh2_t": 0.0, "fuel_lch4_t": 0.0}, {})
    assert cmd["cryocooler_kw"] == 10.0


def test_dry_stage_normal_pressure_cooler_off(step):
    cmd = step({"lox_ullage_kpa": 200.0, "fuel_lox_t": 0.0, "fuel_lh2_t": 0.0, "fuel_lch4_t": 0.0}, {})
    assert cmd["cryocooler_kw"] == 0.0


@pytest.mark.parametrize("telem", [{}, {k: None for k in (
    "lox_ullage_kpa", "lh2_ullage_kpa", "lch4_ullage_kpa", "fuel_lox_t", "fuel_lh2_t", "fuel_lch4_t",
    "sel_latched", "in_conjunction", "collision_risk_pct", "health", "bus_temp_k")}])
def test_empty_or_none_telemetry_does_not_crash(step, telem):
    cmd = step(telem, {})
    assert 0.0 <= cmd["cryocooler_kw"] <= 120.0
    assert cmd["enabled"] is True


@pytest.mark.parametrize("telem", [
    {},
    {"sel_latched": True, "in_conjunction": True, "health": 0.5, "bus_temp_k": 200.0},
    {"collision_risk_pct": 5.0, "health": 0.99, "bus_temp_k": 300.0},
])
def test_v1_behaviour_kept_apart_from_cryo(step, telem):
    v1 = load_entry(V1, "step_site")(dict(telem), {})
    v2 = step(dict(telem), {})
    v1.pop("cryocooler_kw")
    v2.pop("cryocooler_kw")
    assert v1 == v2
