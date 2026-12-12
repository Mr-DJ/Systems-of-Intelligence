"""flight_sw/site_power_beam_v1.py: the step_site program a power-beaming satellite must carry (BRIEF3 blocker).

Hand-built telemetry only, no network. The command set and ranges are copied from the site autonomy contract
(doc_flight-vm.txt section 3, the same list in the live v18.3 skill.md section 6.3)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from evals.vm_shim import load_entry  # noqa: E402
from tools import lint_vm  # noqa: E402

SCRIPT = ROOT / "flight_sw" / "site_power_beam_v1.py"

# Documented step_site command keys and ranges (bool keys map to None).
NUM_RANGES = {"duty_cycle": [0.0, 1.5], "priority": [1, 5], "heater_kw": [0.0, 150.0],
              "cryocooler_kw": [0.0, 120.0], "drill_rpm": [-120.0, 180.0], "bakeout_kw": [0.0, 50.0],
              "eds_dust_sweep_kw": [0.0, 25.0], "repair_kw": [0.0, float("inf")]}
BOOL_KEYS = {"enabled", "auto_repair", "purge_valve_open", "gimbal_dither", "edac_scrub",
             "avionics_power_cycle", "evade_conjunction"}
STR_KEYS = {"recipe", "extract_target", "power_beam_target_node"}
COOLANT = {0, 1, 2, 3, "stowed", "loop_a", "loop_b", "dual"}
DOCUMENTED = set(NUM_RANGES) | BOOL_KEYS | STR_KEYS | {"coolant_loop", "vent"}

NOMINAL = {"tick": 3100, "node_id": "geo_ring", "in_transit": False, "solar_flux": 1.0, "bus_temp_k": 290.0,
           "solar_gen_kw": 420.0, "battery_pct": 0.9, "last_power_ratio": 1.0, "health": 1.0,
           "in_conjunction": False, "sel_latched": False, "edac_seu_count": 0}


@pytest.fixture(scope="module")
def step_site():
    return load_entry(SCRIPT, "step_site")


def _run(step_site, **over):
    cmd = step_site({**NOMINAL, **over}, {})
    _assert_valid(cmd)
    return cmd


def _assert_valid(cmd):
    assert isinstance(cmd, dict)
    for key, val in cmd.items():
        assert key in DOCUMENTED, key
        if key in NUM_RANGES:
            lo, hi = NUM_RANGES[key]
            assert isinstance(val, (int, float)) and not isinstance(val, bool), (key, val)
            assert lo <= val <= hi, (key, val)
        elif key in BOOL_KEYS:
            assert isinstance(val, bool), (key, val)
        elif key in STR_KEYS:
            assert isinstance(val, str) and val, (key, val)
        elif key == "coolant_loop":
            assert val in COOLANT, val


def test_vm_lint_passes():
    errors, _warnings = lint_vm.lint_vm_report(SCRIPT, "step_site")
    assert errors == []


def test_nominal_sunlit_beams_full_duty_to_the_target(step_site):
    cmd = _run(step_site)
    assert cmd["duty_cycle"] == 1.0
    assert cmd["enabled"] is True
    assert cmd["power_beam_target_node"] == "earth"
    assert cmd["heater_kw"] == 0.0
    assert "evade_conjunction" not in cmd and "auto_repair" not in cmd


def test_hot_bus_throttles(step_site):
    warm = _run(step_site, bus_temp_k=335.0)["duty_cycle"]
    assert 0.2 < warm < 1.0
    assert _run(step_site, bus_temp_k=344.0)["duty_cycle"] < warm
    hot = _run(step_site, bus_temp_k=360.0)
    assert hot["duty_cycle"] == 0.0 and hot["heater_kw"] == 0.0 and hot["coolant_loop"] == "dual"


def test_cold_bus_heats(step_site):
    cmd = _run(step_site, bus_temp_k=225.0)
    assert cmd["heater_kw"] > 0.0
    assert _run(step_site, bus_temp_k=150.0)["heater_kw"] == 40.0  # capped well inside 0..150


def test_eclipse_with_low_battery_throttles(step_site):
    dark = {"solar_flux": 0.0, "solar_gen_kw": 0.0}
    assert _run(step_site, battery_pct=0.1, **dark)["duty_cycle"] == 0.0
    assert _run(step_site, battery_pct=0.4, **dark)["duty_cycle"] <= 0.4
    assert _run(step_site, battery_pct=0.9, **dark)["duty_cycle"] == 1.0
    assert _run(step_site, battery_pct=10.0, **dark)["duty_cycle"] == 0.0  # 0..100 scale is understood
    assert _run(step_site, battery_pct=0.1)["duty_cycle"] == 0.5  # sunlit: recharging, half duty


def test_brownout_throttles(step_site):
    assert _run(step_site, last_power_ratio=0.7)["duty_cycle"] <= 0.6


def test_conjunction_evades(step_site):
    assert _run(step_site, in_conjunction=True)["evade_conjunction"] is True


def test_damage_turns_on_auto_repair_and_latch_up_power_cycles(step_site):
    assert _run(step_site, health=0.7)["auto_repair"] is True
    assert _run(step_site, health=70.0)["auto_repair"] is True
    assert _run(step_site, sel_latched=True)["avionics_power_cycle"] is True
    assert _run(step_site, edac_seu_count=12)["edac_scrub"] is True


def test_empty_telem_is_safe(step_site):
    cmd = step_site({}, {})
    _assert_valid(cmd)
    assert cmd["duty_cycle"] <= 0.5  # never full beam on missing data
    assert cmd["heater_kw"] == 0.0  # a missing temperature never turns the heater on
    assert "evade_conjunction" not in cmd and "auto_repair" not in cmd


def test_none_values_are_safe(step_site):
    cmd = step_site({k: None for k in NOMINAL}, {})
    _assert_valid(cmd)
    assert cmd["duty_cycle"] <= 0.5 and cmd["heater_kw"] == 0.0


@pytest.mark.parametrize("temp", [100.0, 218.0, 250.0, 300.0, 320.0, 345.0, 400.0])
@pytest.mark.parametrize("batt", [0.0, 0.3, 1.0, 55.0])
@pytest.mark.parametrize("sun", [0.0, 1.0])
def test_every_command_is_in_the_documented_set_and_range(step_site, temp, batt, sun):
    mem = {}
    cmd = step_site({**NOMINAL, "bus_temp_k": temp, "battery_pct": batt, "solar_flux": sun,
                     "solar_gen_kw": 420.0 * sun, "in_conjunction": True, "health": 0.5}, mem)
    _assert_valid(cmd)
    assert mem == {}  # no persistent state needed
