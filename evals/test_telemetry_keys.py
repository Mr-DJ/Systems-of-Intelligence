"""Flight programs may read only the telemetry keys the LIVE server sends, and our sims may send only those.

Gate 3 (#54, tick 2903) cost $2,000 for nothing: `ascent_h3s_v1.py` died at T+0.0 s with
`KeyError: 'body_mu_m3_s2'`. The live server is v18.3, and its `step()` telem has no such key. Only the v18.4
docs in spacerace-docs/ list it. Our sims send it, so lint and preflight said GO.

LIVE_STEP_KEYS / LIVE_SITE_KEYS are copied from the live server's own `GET /SKILL.md` ("Space Race v18.3"),
sections 6.2 and 6.3, fetched at tick ~2910. When the server version changes, re-fetch and update both lists.

The two versions disagree, and Dev 1's records (#54) show `body_mu_m3_s2` *did* work on this server five times
this morning, so which keys a run gets may depend on version or vehicle. Hence two rules:
  * a hard read `telem["k"]` (raises on a missing key) must use a key BOTH versions document (SAFE_STEP_KEYS);
  * a soft read `telem.get("k", default)` may use any key either version documents (KNOWN_STEP_KEYS). The xfails are strict: when Dev 2 fixes a program or a sim, its case XPASSes and the
marker must be removed.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FLIGHT_SW = ROOT / "flight_sw"
SERVER_VERSION = "v18.3"

LIVE_STEP_KEYS = frozenset("""
phase body_id t alt_m r_m body_radius_m downrange_m pad_error_m v_radial_ms v_tangential_ms v_rel_tangential_ms
v_surface_ms v_air_ms wind_shear_ms orbital_speed_ms speed_ms apoapsis_m periapsis_m target_alt_m target_orb_vel_ms
escape_vel_ms rot_vel_ms body_g_ms2 gravity_ms2 local_g_ms2
mach dyn_pressure_pa max_q_limit_pa aoa_deg atm_pressure_pa heat_flux_wm2 convective_heat_wm2 radiative_heat_wm2
ablator_remaining_t g_load mass_t stage_idx stage_fuel_t engine_count single_engine_thrust_kn min_throttle
max_thrust_kn isp_eff_s nozzle_eps max_accel_ms2 twr_local stopping_dist_m fairing_attached
max_touchdown_speed_ms chutes_deployed chute_max_mass_t mars_retro_required terrain_slope_deg boulder_hazard
anchor_required_above_ms anchor_grapple_armed rel_x_m rel_y_m rel_vx_ms rel_vy_ms range_m closing_speed_ms
cone_angle_deg mean_motion_rad_s max_rcs_accel_ms2 rcs_fuel_t
""".split())

# spacerace-docs/FLIGHT_VM_SPEC.md (v18.4) lists body_mu_m3_s2 and omits the "pre-solved helpers" below.
V184_ONLY_STEP_KEYS = frozenset({"body_mu_m3_s2"})
V183_ONLY_STEP_KEYS = frozenset({"apoapsis_m", "periapsis_m", "target_orb_vel_ms", "max_accel_ms2", "twr_local",
                                 "stopping_dist_m", "mars_retro_required"})
SAFE_STEP_KEYS = LIVE_STEP_KEYS - V183_ONLY_STEP_KEYS
KNOWN_STEP_KEYS = LIVE_STEP_KEYS | V184_ONLY_STEP_KEYS

LIVE_SITE_KEYS = frozenset("""
tick node_id in_transit solar_flux ticks_to_lighting_change env_temp_k ambient_temp_k bus_temp_k solar_gen_kw
nuclear_gen_kw base_draw_kw recipe_energy_mult full_duty_draw_kw heat_gen_kw heat_reject_kw battery_kwh
battery_cap_kwh battery_pct last_power_ratio last_thermal_ratio
loop_a_kpa loop_b_kpa coolant_loop_cmd heater_kw_cmd cryocooler_kw_cmd lox_ullage_kpa lh2_ullage_kpa
lch4_ullage_kpa fuel_lox_t fuel_lh2_t fuel_lch4_t drill_rpm drill_bit_temp_k auger_glaze_mm auger_motor_amps
stack_fouling stack_temp_k cell_voltage_v solar_dust_coat gimbal_az_deg edac_seu_count sel_latched health
tps_integrity repair_parts_needed_t flare_active cme_eta_ticks in_conjunction has_active_fault anomaly_code
fault_stress recipe_streak orbital_debris_t collision_risk_pct public_beacon storage_used_t storage_cap_t
""".split())
SITE_PREFIXES = ("inv_", "dep_")

BUG = "BUG for Dev 2 (#54 gate 3): reads/sends 'body_mu_m3_s2', absent from the live v18.3 telem; "


def telem_reads(path: Path) -> tuple[str, set[str], set[str]]:
    """(entry point, keys read as telem["k"], keys read as telem.get("k"))."""
    tree = ast.parse(path.read_text())
    entry = next((n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("step", "step_site")),
                 "")
    hard, soft = set(), set()
    for n in ast.walk(tree):
        if (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "telem"
                and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str)):
            hard.add(n.slice.value)
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "telem"
                and n.args and isinstance(n.args[0], ast.Constant)):
            soft.add(n.args[0].value)
    return entry, hard, soft


def unknown(keys: set[str], entry: str, allowed: frozenset = SAFE_STEP_KEYS) -> set[str]:
    if entry == "step_site":
        return {k for k in keys if k not in LIVE_SITE_KEYS and not k.startswith(SITE_PREFIXES)}
    return {k for k in keys if k not in allowed}


PROGRAMS = sorted(p.name for p in FLIGHT_SW.glob("*.py"))
BROKEN_ON_LIVE = {"ascent_v1.py", "ascent_v2.py", "ascent_v3.py", "ascent_h3s_v1.py"}  # tick ~2910


def _case(name):
    if name in BROKEN_ON_LIVE:
        return pytest.param(name, marks=pytest.mark.xfail(strict=True, reason=BUG + "KeyError at T+0.0 s"))
    return name


@pytest.mark.parametrize("name", [_case(n) for n in PROGRAMS])
def test_program_reads_only_live_telem_keys(name):
    """A telem["k"] the server does not send is a KeyError on the flight computer: the run is lost and paid.
    Read uncertain keys with telem.get(k, fallback) instead."""
    entry, hard, _ = telem_reads(FLIGHT_SW / name)
    assert entry, f"{name} defines neither step() nor step_site()"
    assert unknown(hard, entry) == set(), f"{name} reads keys the live {SERVER_VERSION} server does not send"


@pytest.mark.parametrize("name", PROGRAMS)
def test_program_soft_reads_are_known_keys(name):
    """telem.get("k", d) of a key no version documents never raises, but always gets the default: a typo."""
    entry, _, soft = telem_reads(FLIGHT_SW / name)
    assert unknown(soft, entry, KNOWN_STEP_KEYS) == set(), f"{name}: .get() of keys no server version documents"


def _sim_telem(module: str, **kw) -> set[str]:
    """Keys of the first telem dict a sim hands to step()."""
    import importlib
    sim = importlib.import_module(module)
    seen = []

    def spy(telem, mem):
        seen.append(set(telem))
        return {"throttle": 0.0, "pitch_deg": 90.0}

    try:
        sim.fly(spy, t_max=1.0, **kw)
    except Exception:  # noqa: BLE001 - only the telemetry matters here, not how a 1 s dummy flight ends
        pass
    assert seen, f"{module}.fly never called step()"
    return seen[0]


@pytest.mark.xfail(strict=True, reason=BUG + "the sim sends it, so preflight says GO for a program that dies")
@pytest.mark.parametrize("module", ["sim_ascent", "sim_landing"])
def test_sim_sends_only_live_telem_keys(module):
    """A sim that sends extra keys lets a program pass preflight that the server then kills at T+0."""
    assert _sim_telem(module) - LIVE_STEP_KEYS == set()


def test_v184_list_matches_downloaded_docs(root):
    """Keeps V184_ONLY / V183_ONLY honest whenever spacerace-docs/ is present."""
    spec = root / "spacerace-docs" / "FLIGHT_VM_SPEC.md"
    if not spec.exists():
        pytest.skip("spacerace-docs/ not downloaded")
    import re
    text = spec.read_text()
    block = text[text.index("Kinematics & Planetary Constants"):text.index("EDL, Terrain")]
    block += text[text.index("EDL, Terrain"):text.index("EDL, Terrain") + 600]
    v184 = set(re.findall(r"`([a-z_0-9]+)`", block)) - {"str", "s", "ascent"}  # prose words in the list
    assert v184 == (LIVE_STEP_KEYS - V183_ONLY_STEP_KEYS) | V184_ONLY_STEP_KEYS, v184 ^ (
        (LIVE_STEP_KEYS - V183_ONLY_STEP_KEYS) | V184_ONLY_STEP_KEYS)


def test_docs_version_mismatch_is_known(root):
    """spacerace-docs/ (from /docs/*) says v18.4 while the live /SKILL.md says v18.3; the runtime follows v18.3.
    This test only records that the downloaded docs are not the runtime contract; it skips without them."""
    skill = root / "spacerace-docs" / "SKILL.md"
    if not skill.exists():
        pytest.skip("spacerace-docs/ not downloaded")
    assert "v18.4" in skill.read_text().splitlines()[0], "docs version changed: re-check LIVE_*_KEYS against /SKILL.md"
