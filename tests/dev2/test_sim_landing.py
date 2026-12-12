"""Tests for tools/sim_landing.py (booster_landing physics, PHYSICS_SPEC §4) and flight_sw/booster_landing_v1.py.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import lint_vm, sim_ascent, sim_landing

ROOT = Path(__file__).resolve().parents[2]
LANDER = ROOT / "flight_sw" / "booster_landing_v1.py"
ASCENT_RECOVERY = ROOT / "flight_sw" / "ascent_v3.py"   # ascent_v2 with a bigger Stage 1 reserve


def coast(telem, mem):
    return {"throttle": 0.0, "pitch_deg": 90.0}


# ---------- spec formulas ----------

def test_recovery_reference_area_is_clamped():
    assert sim_landing.recovery_area(0.0) == 7.0
    assert sim_landing.recovery_area(100.0) == pytest.approx(11.0)
    assert sim_landing.recovery_area(1000.0) == 28.0


def test_landing_zone_rtls_asds_and_neither():
    assert sim_landing.landing_zone(900.0) == "rtls"
    assert sim_landing.landing_zone(-1400.0) == "rtls"
    assert sim_landing.landing_zone(10_000.0) is None
    assert sim_landing.landing_zone(20_000.0) == "asds"
    assert sim_landing.landing_zone(680_000.0) == "asds"
    assert sim_landing.landing_zone(700_000.0) is None


def test_standalone_state_matches_the_flight_stand_default():
    st = sim_landing.standalone_state(v_rot=100.0)
    assert st["alt_m"] == 62_000.0
    assert st["downrange_m"] == 95_000.0
    assert st["v_r"] == 380.0
    assert st["v_t"] == 1650.0


# ---------- flight engine ----------

def test_unpowered_booster_crashes():
    init = dict(alt_m=2_000.0, downrange_m=100_000.0, v_r=-50.0, v_t=0.0)
    res = sim_landing.fly(coast, init=init, v_rot=0.0)
    assert res["outcome"] == "crash_touchdown_speed"
    assert res["v_touchdown"] > 50.0
    assert res["zone"] == "asds"


def test_soft_touchdown_outside_both_zones_is_not_a_recovery():
    def hover(telem, mem):  # one engine holding the booster's weight
        one_engine_n = telem["max_thrust_kn"] * 1000.0 / telem["engine_count"]
        return {"throttle": telem["mass_t"] * 1000.0 * telem["local_g_ms2"] / one_engine_n,
                "active_engines": 1, "pitch_deg": 90.0}

    init = dict(alt_m=0.3, downrange_m=10_000.0, v_r=-1.0, v_t=0.0)
    res = sim_landing.fly(hover, init=init, v_rot=0.0)
    assert res["outcome"] == "landed_outside_zone", res
    assert res["v_touchdown"] == pytest.approx(1.0, abs=0.2)


def test_telemetry_has_landing_fields_and_surface_relative_speed():
    seen = {}

    def spy(telem, mem):
        if not seen:
            seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_landing.fly(spy)
    assert seen["phase"] == "booster_landing"
    assert seen["stage_idx"] == 0 and seen["engine_count"] == 9
    # v_rel_t = v_t - v_rot * (r / R): at 62 km the pad's rotation speed is about 1% higher than at the surface
    assert seen["v_rel_tangential_ms"] == pytest.approx(1550.0, abs=3.0)
    assert seen["v_surface_ms"] == pytest.approx((1550.0 ** 2 + 380.0 ** 2) ** 0.5, abs=3.0)
    assert seen["speed_ms"] == seen["v_surface_ms"]
    assert seen["pad_error_m"] == pytest.approx(95_000.0)
    assert seen["max_touchdown_speed_ms"] == 3.5
    assert seen["max_q_limit_pa"] == 72_000.0


def test_dynamic_pressure_over_72_kpa_is_a_rud():
    init = dict(alt_m=8_000.0, downrange_m=100_000.0, v_r=-900.0, v_t=200.0)
    res = sim_landing.fly(coast, init=init, v_rot=0.0)
    assert res["outcome"] == "rud_aero"


def test_nine_engines_at_full_throttle_exceed_the_g_limit():
    def blast(telem, mem):
        return {"throttle": 1.0, "pitch_deg": 180.0}

    res = sim_landing.fly(blast)
    assert res["outcome"] == "rud_g_load"


def test_omitted_pitch_means_straight_up_not_retrograde():
    """Thrust at +90 deg (the default) must not remove horizontal speed."""
    def no_pitch(telem, mem):
        return {"throttle": 0.32 if telem["t"] < 20.0 else 0.0, "active_engines": 1}

    def retro(telem, mem):
        return {"throttle": 0.32 if telem["t"] < 20.0 else 0.0, "active_engines": 1, "pitch_deg": 180.0}

    a = sim_landing.fly(no_pitch, t_max=20.0)
    b = sim_landing.fly(retro, t_max=20.0)
    assert a["outcome"] == b["outcome"] == "timeout"
    assert a["v_rel_t"] > b["v_rel_t"] + 50.0


def test_pitch_outside_the_landing_range_is_rejected():
    res = sim_landing.fly(lambda telem, mem: {"throttle": 0.0, "pitch_deg": 200.0})
    assert res["outcome"] == "bad_command"


def test_unknown_command_key_is_rejected():
    res = sim_landing.fly(lambda telem, mem: {"throttle": 0.0, "pitch_deg": 90.0, "stage_sep": True})
    assert res["outcome"] == "bad_command"


def test_throttle_below_floor_is_raised_to_the_deep_throttle_floor():
    burn = {}

    def low(telem, mem):
        burn.setdefault("f0", telem["stage_fuel_t"])
        burn["f1"] = telem["stage_fuel_t"]
        return {"throttle": 0.1, "active_engines": 1, "pitch_deg": 180.0}

    sim_landing.fly(low, t_max=10.0)
    one_engine_floor = sim_landing.fly(
        lambda telem, mem: {"throttle": 0.32, "active_engines": 1, "pitch_deg": 180.0}, t_max=10.0)
    assert burn["f0"] - burn["f1"] > 0.0
    assert one_engine_floor["fuel_left_t"] == pytest.approx(burn["f1"], abs=0.2)


def test_ascent_sim_reports_the_separation_state():
    res = sim_ascent.fly(sim_ascent.load_step(ROOT / "flight_sw" / "ascent_v2.py"), az=-20.0)
    sep = res["sep_state"]
    assert sep["fuel_t"] == pytest.approx(28.0, abs=3.0)
    assert sep["alt_m"] > 40_000.0 and sep["v_r"] > 0.0 and sep["downrange_m"] > 0.0


# ---------- booster_landing_v1 ----------

def test_lander_passes_vm_lint():
    assert lint_vm.lint_vm_source(LANDER, "step") == []


@pytest.mark.parametrize("area_mode", ["fuel", "design"])
def test_lander_lands_from_the_stand_default_state(area_mode):
    res = sim_landing.fly(sim_landing.load_step(LANDER), area_mode=area_mode)
    assert res["outcome"] == "landed", res
    assert res["v_touchdown"] <= 3.5
    assert res["zone"] in ("asds", "rtls")
    assert res["peak_q"] <= 72_000.0 and res["peak_g"] <= 14.5


def test_lander_lands_from_the_real_ascent_separation_state():
    asc = sim_ascent.fly(sim_ascent.load_step(ROOT / "flight_sw" / "ascent_v2.py"), az=-20.0, payload=13.5)
    res = sim_landing.fly(sim_landing.load_step(LANDER), init=asc["sep_state"], az=-20.0)
    assert res["outcome"] == "landed", res


def test_lander_survives_zero_thrust_telemetry():
    """The spec does not say what max_thrust_kn reads at fuel-out; a division by zero would be a charged vm_error."""
    step = sim_landing.load_step(LANDER)
    seen = {}

    def spy(telem, mem):
        if not seen:
            seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_landing.fly(spy, t_max=1.0)
    for ph in range(5):
        for alt in (60_000.0, 20_000.0, 2_000.0, 20.0, 1.0):
            telem = dict(seen, max_thrust_kn=0.0, stage_fuel_t=0.0, alt_m=alt, v_radial_ms=-200.0)
            cmd = step(telem, {"ph": ph})
            assert set(cmd) <= sim_landing.LANDING_KEYS and -180.0 <= cmd["pitch_deg"] <= 180.0


def test_sim_can_report_only_the_active_engines_thrust():
    """thrust_telem="active": max_thrust_kn covers the engines burning in the last command, 0 while coasting."""
    seen = []

    def spy(telem, mem):
        seen.append(telem["max_thrust_kn"])
        return {"throttle": 1.0 if len(seen) == 2 else 0.0, "active_engines": 3, "pitch_deg": 180.0}

    sim_landing.fly(spy, t_max=2.0, thrust_telem="active")
    assert seen[0] == 0.0 and seen[1] == 0.0
    assert seen[2] == pytest.approx(3 * 890.0, rel=0.02)
    assert seen[3] == 0.0


@pytest.mark.parametrize("area_mode", ["design", "fuel"])
def test_lander_does_not_depend_on_max_thrust_while_coasting(area_mode):
    """The spec does not say what max_thrust_kn reads with engines off or with fewer engines active."""
    asc = sim_ascent.fly(sim_ascent.load_step(ASCENT_RECOVERY), az=-20.0, payload=12.5)
    res = sim_landing.fly(sim_landing.load_step(LANDER), init=asc["sep_state"], az=-20.0, area_mode=area_mode,
                          thrust_telem="active")
    assert res["outcome"] == "landed", res
    assert res["peak_q"] <= 66_000.0 and res["peak_g"] <= 13.0 and res["fuel_left_t"] >= 2.0


def test_lander_lands_from_the_stand_default_with_active_only_thrust_telemetry():
    res = sim_landing.fly(sim_landing.load_step(LANDER), thrust_telem="active")
    assert res["outcome"] == "landed", res


def test_recovery_ascent_keeps_a_bigger_stage_1_reserve_and_still_reaches_orbit():
    assert lint_vm.lint_vm_source(ASCENT_RECOVERY, "step") == []
    res = sim_ascent.fly(sim_ascent.load_step(ASCENT_RECOVERY), az=-20.0, payload=12.5)
    assert res["outcome"] == "orbit_achieved", res
    assert res["sep_state"]["fuel_t"] == pytest.approx(48.0, abs=3.0)
    assert res["s2_fuel_left"] > 2.0


@pytest.mark.parametrize("area_mode", ["design", "fuel"])
def test_lander_lands_from_the_recovery_ascent_under_both_area_readings(area_mode):
    asc = sim_ascent.fly(sim_ascent.load_step(ASCENT_RECOVERY), az=-20.0, payload=12.5)
    res = sim_landing.fly(sim_landing.load_step(LANDER), init=asc["sep_state"], az=-20.0, area_mode=area_mode)
    assert res["outcome"] == "landed", res
    assert res["peak_q"] <= 66_000.0 and res["fuel_left_t"] >= 2.0


def test_lander_sweep_meets_the_98_percent_gate():
    cells = sim_landing.sweep(LANDER, seeds=20)
    gated = [cell for cell in cells if cell["gate"]]
    assert len(gated) >= 21, "the gate matrix lost cells (an ascent case never reached stage_sep?)"
    both = [cell for cell in gated if "ascent_v3" in cell["name"]]
    assert {"area=fuel" in cell["name"] for cell in both} == {True, False}, "ascent_v3 must be gated under both readings"
    for cell in gated:
        assert cell["success"] >= 0.98, cell
        assert cell["max_v_touchdown"] <= 3.0 and cell["max_q"] <= 66_000.0 and cell["max_g"] <= 13.0, cell
