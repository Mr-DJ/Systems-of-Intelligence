"""Checks onboard scripts against the Space Race Python-subset VM rules before paying for a test-stand run.

Usage: .venv/bin/python tools/lint_vm.py flight_sw/ascent_v1.py step
       .venv/bin/python tools/lint_vm.py flight_sw/site_fdir_v1.py step_site
Based on the event cookbook (cookbooks/local-rk4-hitl-pipeline) and FLIGHT_VM_SPEC.md §1.

Errors fail the lint (exit 1). Warnings are printed but do not fail: they flag things the spec
does not settle (method calls other than dict.get, while loops vs the ops budget, recursion).

Live-server evidence beats the cookbook: at tick 1051 ascent_v2 failed to compile on the server with
"unexpected token Comma", so the VM has no tuples (no `return a, b`, no `a, b = ...`, no `(a, b)`),
even though the cookbook skeleton uses them. For the same reason only the spec's bare builtins are
accepted for maths (`sqrt(x)`, not `math.sqrt(x)`); `math.pi`, `math.e`, `math.tau` stay allowed.
"""
import ast
import io
import sys
import tokenize
from pathlib import Path

FORBIDDEN_NODES = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal,
                   ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom, ast.AsyncFunctionDef,
                   ast.Await, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Raise,
                   ast.JoinedStr, ast.Set, ast.Starred, ast.NamedExpr, ast.Match, ast.Tuple)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)
MAX_BYTES = 24_576

# FLIGHT_VM_SPEC.md §1 "Builtins & Constants"
VM_BUILTINS = {"abs", "fabs", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
               "exp", "log", "log10", "pow", "floor", "ceil", "round", "radians", "degrees", "clamp",
               "min", "max", "sum", "len", "int", "float", "bool", "isnan", "isinf", "range"}
# `math.<name>`: only the spec's three constants. Functions must be called by their bare builtin name.
MATH_ATTRS = {"pi", "e", "tau"}
KNOWN_METHODS = {"get"}  # d.get(k, default) is the only method the spec names

# step(telem, mem) keys in the live server's own GET /SKILL.md section 6.2 ("Space Race v18.3", fetched at tick
# ~2950). The v18.4 documents in spacerace-docs/ also list body_mu_m3_s2; the live server does not send it, and a
# stand run died at T+0 on that key (issue #54). A hard read telem["k"] of a key outside this list is an error;
# telem.get("k", default) is only a warning, because it cannot raise.
LIVE_TELEM_KEYS = frozenset("""
ablator_remaining_t alt_m anchor_grapple_armed anchor_required_above_ms aoa_deg apoapsis_m
atm_pressure_pa body_g_ms2 body_id body_radius_m boulder_hazard chute_max_mass_t
chutes_deployed closing_speed_ms cone_angle_deg convective_heat_wm2 downrange_m dyn_pressure_pa
engine_count escape_vel_ms fairing_attached g_load gravity_ms2 heat_flux_wm2
isp_eff_s local_g_ms2 mach mars_retro_required mass_t max_accel_ms2
max_q_limit_pa max_rcs_accel_ms2 max_thrust_kn max_touchdown_speed_ms mean_motion_rad_s min_throttle
nozzle_eps orbital_speed_ms pad_error_m periapsis_m phase r_m
radiative_heat_wm2 range_m rcs_fuel_t rel_vx_ms rel_vy_ms rel_x_m
rel_y_m rot_vel_ms single_engine_thrust_kn speed_ms stage_fuel_t stage_idx
stopping_dist_m t target_alt_m target_orb_vel_ms terrain_slope_deg twr_local
v_air_ms v_radial_ms v_rel_tangential_ms v_surface_ms v_tangential_ms wind_shear_ms
""".split())

# step_site(telem, mem) keys from the same live SKILL.md, section 6.3, plus inv_<commodity> and dep_<commodity>.
LIVE_SITE_KEYS = frozenset("""
ambient_temp_k anomaly_code auger_glaze_mm auger_motor_amps base_draw_kw battery_cap_kwh
battery_kwh battery_pct bus_temp_k cell_voltage_v cme_eta_ticks collision_risk_pct
coolant_loop_cmd cryocooler_kw_cmd drill_bit_temp_k drill_rpm edac_seu_count env_temp_k
fault_stress flare_active fuel_lch4_t fuel_lh2_t fuel_lox_t full_duty_draw_kw
gimbal_az_deg has_active_fault health heat_gen_kw heat_reject_kw heater_kw_cmd
in_conjunction in_transit last_power_ratio last_thermal_ratio lch4_ullage_kpa lh2_ullage_kpa
loop_a_kpa loop_b_kpa lox_ullage_kpa node_id nuclear_gen_kw orbital_debris_t
public_beacon recipe_energy_mult recipe_streak repair_parts_needed_t sel_latched solar_dust_coat
solar_flux solar_gen_kw stack_fouling stack_temp_k storage_cap_t storage_used_t
tick ticks_to_lighting_change tps_integrity
""".split())
SITE_KEY_PREFIXES = ("inv_", "dep_")


def _live_key(entry: str, key) -> bool:
    if entry == "step_site":
        return key in LIVE_SITE_KEYS or (isinstance(key, str) and key.startswith(SITE_KEY_PREFIXES))
    return key in LIVE_TELEM_KEYS


def lint_vm_report(path: Path, entry: str) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for one onboard script."""
    src = path.read_text()
    errs: list[str] = []
    warns: list[str] = []
    size = len(src.encode("utf-8"))
    if size > MAX_BYTES:
        errs.append(f"Source is {size} B; the limit is {MAX_BYTES} B")
    tree = ast.parse(src, filename=str(path))
    # The live server's compiler has no triple-quoted strings: a module docstring came back as
    # "compile error: line 1: unterminated string literal" (issue #54). Use # comments instead.
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.STRING and tok.string.lstrip("rRbBuUfF")[:3] in ('"""', "'''"):
            errs.append(f"Line {tok.start[0]}: triple-quoted string (docstring) - the live VM rejects it with "
                        "'unterminated string literal'; use # comments")

    entry_fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == entry), None)
    if entry_fn is None:
        errs.append(f"Missing top-level entry point: def {entry}(telem, mem):")
    else:
        a = entry_fn.args
        n_pos = len(a.posonlyargs) + len(a.args)
        if n_pos != 2 or a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
            errs.append(f"Line {entry_fn.lineno}: entry point must be exactly def {entry}(telem, mem):")

    defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    callable_names = VM_BUILTINS | defined

    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if entry in ("step", "step_site"):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "telem"
                    and isinstance(node.slice, ast.Constant) and not _live_key(entry, node.slice.value)):
                errs.append(f"Line {line}: telem[{node.slice.value!r}] is not in the live server's telemetry "
                            "(KeyError at T+0 on the stand); use telem.get(key, default) with a fallback")
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "telem" and node.args
                    and isinstance(node.args[0], ast.Constant) and not _live_key(entry, node.args[0].value)):
                warns.append(f"Line {line}: telem.get({node.args[0].value!r}) reads a key the live server does "
                             "not send; the default is what the script will get")
        if isinstance(node, ast.Tuple):
            errs.append(f"Line {line}: tuple (comma expression) - the live VM rejects it with "
                        "'unexpected token Comma'; return a list and index it instead")
        elif isinstance(node, FORBIDDEN_NODES):
            errs.append(f"Line {line}: {type(node).__name__} is not supported by the VM")
        elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
            errs.append(f"Line {line}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"Line {line}: augmented {type(node.op).__name__} (//=, %=, **=) not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" or a.asname for a in node.names):
            errs.append(f"Line {line}: only a plain 'import math' is allowed")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"Line {line}: 'from ... import' not allowed; use 'import math'")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "math":
            if node.attr not in MATH_ATTRS:
                hint = f"; call the bare builtin {node.attr}()" if node.attr in VM_BUILTINS else ""
                errs.append(f"Line {line}: math.{node.attr} is not allowed (only math.pi/e/tau){hint}")
        elif isinstance(node, ast.While):
            warns.append(f"Line {line}: while loop; make sure it is bounded (4,000 ops/step flight, 2,400 ops/tick site)")

        if isinstance(node, ast.Call):
            fn = node.func
            if node.keywords:
                errs.append(f"Line {line}: keyword arguments in calls are not in the VM grammar")
            if isinstance(fn, ast.Name) and fn.id not in callable_names:
                errs.append(f"Line {line}: {fn.id}() is not a VM builtin or a function defined in this file")
            elif isinstance(fn, ast.Attribute) and not (isinstance(fn.value, ast.Name) and fn.value.id == "math"):
                if fn.attr not in KNOWN_METHODS:
                    warns.append(f"Line {line}: .{fn.attr}() method call; the spec only names d.get()")

    for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)):
        if any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == fn.name
               for c in ast.walk(fn)):
            warns.append(f"Line {fn.lineno}: {fn.name}() is recursive; the VM caps depth at 16")
    return errs, warns


def lint_vm_source(path: Path, entry: str) -> list[str]:
    """Errors only (the contract evals/test_flight_sw.py relies on)."""
    return lint_vm_report(path, entry)[0]


if __name__ == "__main__":
    p = Path(sys.argv[1])
    entry = sys.argv[2] if len(sys.argv) > 2 else "step"
    issues, warnings = lint_vm_report(p, entry)
    for msg in warnings:
        print("VM LINT WARNING:", msg)
    for msg in issues:
        print("VM LINT ERROR:", msg)
    if issues:
        sys.exit(1)
    print(f"OK: {p} passes Space Race Python-subset VM checks")
