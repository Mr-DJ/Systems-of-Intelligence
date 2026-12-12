"""Local 0.5 s polar RK4 booster_landing sim for the Starter Lifter Mk-I Stage 1 (PHYSICS_SPEC §4).

Runs a flight_sw step(telem, mem) recovery script for $0 before it goes on the paid flight stand.

  .venv/bin/python tools/sim_landing.py flight_sw/booster_landing_v1.py              # one flight, verbose
  .venv/bin/python tools/sim_landing.py flight_sw/booster_landing_v1.py --sweep      # gate matrix, exit 1 below 98%
  options: --fuel 28 --area design|fuel --az 90 --from-ascent flight_sw/ascent_v2.py --payload 13.5 --seeds 50

Start state: the flight stand's standalone default (62 km, 95 km downrange, v_r +380 m/s, v_t = v_rot + 1550 m/s),
or the Stage 1 state at stage_sep from tools/sim_ascent.py (--from-ascent).

What the spec does not say, so the sweep covers a range instead of trusting one guess:
  * Stage 1 fuel in the standalone start (swept 15 / 28 / 45 t). The stand's `fuel_fraction` field scales it:
    28 t of 410 t is fuel_fraction 0.068.
  * Whether `m_prop_s1_t` in A_ref = clamp(6.5 + 0.045 * m_prop_s1_t, 7, 28) is the stage's design load
    (410 t -> 24.95 m^2, --area design) or the fuel left (about 7.8 m^2, --area fuel). Both are swept.
  * Whether `load` counts drag. This sim counts thrust + drag (the stricter reading).
  * What `max_thrust_kn` reads with engines off or with fewer engines burning (thrust_telem "all" / "active").
The sweep gates on the design-load reading with drag x0.8 / x1.0 / x1.2 for every start. The fuel-left reading
is gated from flight_sw/ascent_v3.py (48 t Stage 1 reserve), which keeps enough fuel to brake without the drag.
From ascent_v2.py (28 t) and the lighter stand starts that reading cannot be flown; those cells print as "info".
Treat results as a filter before the paid stand, not as proof. This tool never calls the Space Race API.
"""
from __future__ import annotations

import argparse
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import sim_ascent as asc  # noqa: E402

MU, R, G0 = asc.MU, asc.R, asc.G0
S1 = asc.STAGES[0]
CD_RECOVERY = 1.15
MAX_Q = 72_000.0           # Pa
MAX_G = 14.5
MAX_TOUCHDOWN = 3.5        # m/s, surface-relative
RTLS_PAD_ERROR = 1_500.0   # m
ASDS_MIN, ASDS_MAX = 20_000.0, 680_000.0  # m downrange
LANDING_KEYS = {"throttle", "active_engines", "pitch_deg"}
DEFAULT_FUEL_T = 28.0      # ascent_v2 separates with about 28 t left in Stage 1


def recovery_area(m_prop_t: float) -> float:
    return max(7.0, min(28.0, 6.5 + 0.045 * m_prop_t))


def landing_zone(downrange_m: float):
    """'rtls', 'asds' or None for a touchdown at this downrange distance."""
    if abs(downrange_m) <= RTLS_PAD_ERROR:
        return "rtls"
    if ASDS_MIN <= downrange_m <= ASDS_MAX:
        return "asds"
    return None


def standalone_state(v_rot: float, fuel_t: float = DEFAULT_FUEL_T) -> dict:
    """The flight stand's start state for a standalone booster_landing test (FLIGHT_VM_SPEC §4)."""
    return dict(alt_m=62_000.0, downrange_m=95_000.0, v_r=380.0, v_t=v_rot + 1550.0, fuel_t=fuel_t)


def rot_speed(lat: float, az: float) -> float:
    return 465.1 * math.cos(math.radians(lat)) * math.sin(math.radians(az))


load_step = asc.load_step


def _bad(cmd) -> str | None:
    """Why a returned command breaks the booster_landing output contract, or None."""
    if not isinstance(cmd, dict):
        return f"step returned {type(cmd).__name__}, not a dict"
    extra = set(cmd) - LANDING_KEYS
    if extra:
        return f"unknown booster_landing command key {sorted(extra)}"
    for key in ("throttle", "pitch_deg", "active_engines"):
        if key in cmd:
            v = cmd[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
                return f"{key} is not a finite number: {v!r}"
    if not -180.0 <= cmd.get("pitch_deg", 90.0) <= 180.0:
        return f"pitch_deg outside [-180, 180]: {cmd['pitch_deg']}"
    if "active_engines" in cmd and not 1 <= cmd["active_engines"] <= S1["n"]:
        return f"active_engines outside 1..{S1['n']}: {cmd['active_engines']}"
    return None


def fly(step, init=None, lat=asc.HOME_LAT, az=90.0, elev=asc.HOME_ELEV, v_rot=None, seed=None,
        area_mode="design", cd_scale=1.0, thrust_telem="all", t_max=1500.0, verbose=False):
    """Fly one recovery. Returns a dict with `outcome`:
    landed | landed_outside_zone | crash_touchdown_speed | rud_aero | rud_g_load | bad_command | script_error | timeout

    thrust_telem: what `max_thrust_kn` reports, which the spec leaves open. "all" = every engine at the current
    back-pressure; "active" = only the engines burning in the previous command (0 while coasting).
    """
    rng = random.Random(seed)
    atm_disp = rng.uniform(0.985, 1.015) if seed is not None else 1.0
    thrust_disp = rng.uniform(0.990, 1.010) if seed is not None else 1.0
    if v_rot is None:
        v_rot = rot_speed(lat, az)
    st = dict(standalone_state(v_rot))
    if init:
        st.update({k: v for k, v in init.items() if k in ("alt_m", "downrange_m", "v_r", "v_t", "fuel_t")})
    r, th, vr, vt, fuel = R + st["alt_m"], st["downrange_m"] / R, st["v_r"], st["v_t"], st["fuel_t"]
    n_eng = S1["n"]
    mem = {}
    dt, t = 0.5, 0.0
    peak_q = peak_g = peak_qdot = 0.0
    g_now = 0.0
    fuel0 = fuel
    burning = 0   # engines burning in the previous command

    def result(outcome, **extra):
        out = dict(outcome=outcome, t=t, alt_m=r - R, downrange_km=th * R / 1e3, v_r=vr,
                   v_rel_t=vt - v_rot * (r / R), fuel_left_t=fuel, fuel_used_t=fuel0 - fuel,
                   peak_q=peak_q, peak_g=peak_g, peak_qdot=peak_qdot)
        out.update(extra)
        return out

    while t < t_max:
        alt = r - R
        h_asl = max(0.0, alt) + elev
        rho, p_amb, a_snd = asc.atmosphere(h_asl, atm_disp)
        v_rel_t = vt - v_rot * (r / R)          # booster recovery: zero synoptic wind term
        v_air = math.hypot(vr, v_rel_t)
        q = 0.5 * rho * v_air * v_air
        q_dot = asc.K_SG * math.sqrt(rho / 2.0) * v_air ** 3
        loss = max(0.0, min(0.72, (p_amb / 101_325.0) * (0.045 + 0.0072 * S1["eps"])))
        eta = max(0.20, 1.0 - loss)
        f_max_kn = n_eng * S1["f_eng"] * eta * thrust_disp
        m = (S1["dry"] + fuel) * 1000.0

        telem = {"phase": "booster_landing", "body_id": "earth", "t": t, "alt_m": alt, "r_m": r, "body_radius_m": R,
                 "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0, "local_g_ms2": MU / (r * r),
                 "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2.0 * MU / R), "target_alt_m": 0.0,
                 "downrange_m": th * R, "pad_error_m": abs(th * R),
                 "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": v_rel_t,
                 "v_surface_ms": v_air, "v_air_ms": v_air, "speed_ms": v_air,
                 "orbital_speed_ms": math.hypot(vr, vt), "wind_shear_ms": 0.0,
                 "mach": v_air / a_snd, "dyn_pressure_pa": q, "max_q_limit_pa": MAX_Q, "aoa_deg": 0.0,
                 "atm_pressure_pa": p_amb, "heat_flux_wm2": q_dot, "convective_heat_wm2": q_dot,
                 "radiative_heat_wm2": 0.0, "g_load": g_now, "mass_t": m / 1000.0, "stage_idx": 0,
                 "stage_fuel_t": fuel, "engine_count": n_eng, "single_engine_thrust_kn": S1["f_eng"],
                 "min_throttle": 0.32,
                 "max_thrust_kn": f_max_kn if thrust_telem == "all" else f_max_kn * burning / n_eng, "isp_eff_s": S1["isp_vac"] * eta,
                 "nozzle_eps": S1["eps"], "fairing_attached": False, "max_touchdown_speed_ms": MAX_TOUCHDOWN}
        try:
            cmd = step(telem, mem)
        except Exception as exc:  # noqa: BLE001 - on the stand any script error is a charged, failed run
            return result("script_error", error=f"{type(exc).__name__}: {exc}")
        why = _bad(cmd)
        if why:
            return result("bad_command", error=why)
        thr = float(cmd.get("throttle", 0.0))
        thr = 0.0 if thr < 0.01 else max(0.32, min(1.0, thr))
        engines = int(cmd.get("active_engines", n_eng))
        pitch = math.radians(float(cmd.get("pitch_deg", 90.0)))  # omitted = +90 (radial up), NOT retrograde
        burning = engines if thr > 0.0 else 0

        f_n = f_max_kn * 1000.0 * thr * (engines / n_eng) if fuel > 0.0 else 0.0
        mdot = f_n / (S1["isp_vac"] * eta * G0) / 1000.0  # t/s
        if q > MAX_Q:
            return result("rud_aero", q=q)
        peak_q, peak_qdot = max(peak_q, q), max(peak_qdot, q_dot)

        area = recovery_area(S1["prop"] if area_mode == "design" else fuel)
        cd_a = CD_RECOVERY * cd_scale * area
        f_r, f_t = f_n * math.sin(pitch), f_n * math.cos(pitch)
        drag_now = q * cd_a
        d_r0 = -drag_now * vr / v_air if v_air > 1e-6 else 0.0
        d_t0 = -drag_now * v_rel_t / v_air if v_air > 1e-6 else 0.0
        g_now = math.hypot(f_r + d_r0, f_t + d_t0) / m / G0
        peak_g = max(peak_g, g_now)
        if g_now > MAX_G:
            return result("rud_g_load", g=g_now)

        def deriv(rr, vvr, vvt):
            vat = vvt - v_rot * (rr / R)
            va = math.hypot(vvr, vat)
            d = 0.5 * rho * va * va * cd_a
            d_r = -d * vvr / va if va > 1e-6 else 0.0
            d_t = -d * vat / va if va > 1e-6 else 0.0
            return (vvr, vvt / rr - v_rot / R,
                    (f_r + d_r) / m - MU / (rr * rr) + vvt * vvt / rr,
                    (f_t + d_t) / m - vvr * vvt / rr)

        k1 = deriv(r, vr, vt)
        k2 = deriv(r + 0.5 * dt * k1[0], vr + 0.5 * dt * k1[2], vt + 0.5 * dt * k1[3])
        k3 = deriv(r + 0.5 * dt * k2[0], vr + 0.5 * dt * k2[2], vt + 0.5 * dt * k2[3])
        k4 = deriv(r + dt * k3[0], vr + dt * k3[2], vt + dt * k3[3])
        r += dt / 6 * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        th += dt / 6 * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        vr += dt / 6 * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        vt += dt / 6 * (k1[3] + 2 * k2[3] + 2 * k3[3] + k4[3])
        fuel = max(0.0, fuel - mdot * dt)
        t += dt
        if verbose and int(t * 2) % 20 == 0:
            print(f"T+{t:6.1f} alt={alt/1e3:7.2f}km dr={th*R/1e3:6.1f}km vr={vr:7.1f} vrel_t={v_rel_t:7.1f} "
                  f"q={q:7.0f} g={g_now:5.2f} thr={thr:.2f}x{engines if thr else 0} "
                  f"pitch={math.degrees(pitch):6.1f} fuel={fuel:5.1f}t ph={mem.get('ph')}")

        if r <= R:
            v_td = math.hypot(vr, vt - v_rot)
            zone = landing_zone(th * R)
            if v_td > MAX_TOUCHDOWN:
                return result("crash_touchdown_speed", v_touchdown=v_td, zone=zone)
            return result("landed" if zone else "landed_outside_zone", v_touchdown=v_td, zone=zone)
    return result("timeout")


# ---------- gate matrix ----------

STAND_FUELS = (15.0, 28.0, 45.0)
# (ascent script, azimuth deg, payload t, gate the fuel-left reading too)
ASCENT_STARTS = (("ascent_v3.py", -20.0, 0.0, True), ("ascent_v3.py", -20.0, 12.5, True),
                 ("ascent_v3.py", 30.0, 12.5, True), ("ascent_v3.py", 90.0, 12.5, True),
                 ("ascent_v2.py", -20.0, 0.0, False), ("ascent_v2.py", -20.0, 13.5, False))
AREA_MODES = ("design", "fuel")
# (label, area_mode, drag scale, thrust_telem). "thrust=active" = max_thrust_kn reports only the burning engines.
DRAG_CASES = (("area=design", "design", 1.0, "all"), ("area=design drag x0.8", "design", 0.8, "all"),
              ("area=design drag x1.2", "design", 1.2, "all"), ("area=design thrust=active", "design", 1.0, "active"),
              ("area=fuel", "fuel", 1.0, "all"), ("area=fuel drag x0.8", "fuel", 0.8, "all"),
              ("area=fuel thrust=active", "fuel", 1.0, "active"))


def sweep(script, seeds=50, loader=None):
    """Fly the gate matrix. Returns one dict per cell: name, gate, n, success (0..1), outcomes, worst-case numbers.

    Starts: the stand's standalone default with 15 / 28 / 45 t of fuel, and real stage_sep states from
    flight_sw/ascent_v3.py (48 t reserve) and ascent_v2.py (28 t reserve). The design-load reading of A_ref is
    always gated; the fuel-left reading is gated only where the start keeps enough fuel for it (ascent_v3).
    `loader(path)` builds step(); tools/sim_preflight.py passes its VM-builtins-only sandbox loader.
    """
    script = Path(script)
    loader = loader or load_step
    starts = [(f"stand fuel={f:g}t", 90.0, [dict(fuel_t=f)] * seeds, False) for f in STAND_FUELS]
    for name, az, payload, gate_fuel in ASCENT_STARTS:
        seps = []
        for sd in range(seeds):
            res = asc.fly(asc.load_step(ROOT / "flight_sw" / name), az=az, payload=payload, seed=sd)
            if res.get("sep_state"):
                seps.append(res["sep_state"])
        if seps:
            starts.append((f"{name[:-3]} az={az:g} payload={payload:g}t", az, seps, gate_fuel))
    cells = []
    for name, az, inits, gate_fuel in starts:
        for label, mode, cd_scale, thrust_telem in DRAG_CASES:
            runs = [fly(loader(script), init=init, az=az, seed=sd, area_mode=mode, cd_scale=cd_scale,
                        thrust_telem=thrust_telem) for sd, init in enumerate(inits)]
            outcomes = {}
            for res in runs:
                outcomes[res["outcome"]] = outcomes.get(res["outcome"], 0) + 1
            landed = [res for res in runs if res["outcome"] == "landed"]
            cell = dict(name=f"{name} {label}", gate=mode == "design" or gate_fuel, n=len(runs),
                        success=len(landed) / len(runs), outcomes=outcomes,
                        errors=sorted({res["error"] for res in runs if "error" in res}))
            if landed:
                cell.update(max_v_touchdown=max(res["v_touchdown"] for res in landed),
                            max_q=max(res["peak_q"] for res in landed), max_g=max(res["peak_g"] for res in landed),
                            min_fuel_left_t=min(res["fuel_left_t"] for res in landed),
                            downrange_km=[min(res["downrange_km"] for res in landed),
                                          max(res["downrange_km"] for res in landed)],
                            zones=sorted({res["zone"] for res in landed}))
            cells.append(cell)
    return cells


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("script")
    ap.add_argument("--sweep", action="store_true", help="fly the gate matrix; exit 1 if any cell is below --min-success")
    ap.add_argument("--seeds", type=int, default=50)
    ap.add_argument("--min-success", type=float, default=0.98)
    ap.add_argument("--fuel", type=float, default=DEFAULT_FUEL_T)
    ap.add_argument("--area", choices=AREA_MODES, default="design")
    ap.add_argument("--lat", type=float, default=asc.HOME_LAT)
    ap.add_argument("--az", type=float, default=90.0)
    ap.add_argument("--from-ascent", metavar="ASCENT_SCRIPT", help="start from this ascent script's stage_sep state")
    ap.add_argument("--payload", type=float, default=0.0)
    a = ap.parse_args()
    if a.seeds < 1:
        ap.error("--seeds must be at least 1")
    print(f"Stage 1: dry {S1['dry']:.2f} t, Isp vac {S1['isp_vac']:.1f} s, {S1['n']} x {S1['f_eng']:.0f} kN, "
          f"A_ref design {recovery_area(S1['prop']):.2f} m^2")
    if a.sweep:
        ok = True
        for cell in sweep(a.script, a.seeds):
            good = cell["success"] >= a.min_success
            ok = ok and (good or not cell["gate"])
            tag = "ok  " if good else "FAIL" if cell["gate"] else "info"
            print(f"{tag} {cell['name']:<50} {cell['success']*100:5.1f}% of {cell['n']}  "
                  + (f"v_td<={cell['max_v_touchdown']:.2f} q<={cell['max_q']/1e3:.1f}kPa g<={cell['max_g']:.1f} "
                     f"fuel>={cell['min_fuel_left_t']:.1f}t dr={cell['downrange_km'][0]:.0f}..{cell['downrange_km'][1]:.0f}km "
                     f"{'/'.join(cell['zones'])}" if "zones" in cell else "")
                  + ("" if good else f"  {cell['outcomes']} {cell['errors'][:2]}"))
        print("GO (local sim only)" if ok else "NO-GO")
        return 0 if ok else 1
    init = dict(fuel_t=a.fuel)
    if a.from_ascent:
        res = asc.fly(asc.load_step(a.from_ascent), lat=a.lat, az=a.az, payload=a.payload)
        init = res.get("sep_state")
        if not init:
            print("ascent never reached stage_sep:", res.get("outcome"))
            return 1
        print("stage_sep state:", {k: round(v, 1) for k, v in init.items()})
    res = fly(load_step(a.script), init=init, lat=a.lat, az=a.az, area_mode=a.area, verbose=True)
    print({k: (round(v, 2) if isinstance(v, float) else v) for k, v in res.items()})
    return 0 if res["outcome"] == "landed" else 1


if __name__ == "__main__":
    sys.exit(main())
