"""Local 0.5 s polar RK4 ascent sim for the Starter Lifter Mk-I, built from the event physics spec (/docs/physics).

Runs a flight_sw step(telem, mem) script for $0 so it can be tuned before paying $2,000 for the test stand.

  .venv/bin/python tools/sim_ascent.py flight_sw/ascent_v1.py                # one nominal flight, verbose
  .venv/bin/python tools/sim_ascent.py flight_sw/ascent_v1.py --seeds 50     # random-variation sweep
  options: --lat 69.294 --az 90 --elev 18 --wind 0 --payload 0 --max-q 52000
  defaults are our home spaceport earth_andoya (catalog: 69.294 N, 18 m, azimuth corridor -20..95 deg);
  --az outside the corridor is refused, like the server and the flight stand do.

Approximations (not in the public spec, so this will not match the server exactly):
  * fairing and frame mass (FAIRING_T, BUS_T below) are fitted to two stand runs, not read from the catalog
  * stage dry masses use the spec's dry-mass-floor formula
  * steering is instantaneous (no attitude dynamics), which the spec also implies
Treat results as a filter before the paid test stand, not as proof.
"""
import argparse
import math
import random
from pathlib import Path

R = 6_371_000.0
G0 = 9.80665
# The server's gravity is g0 * (R / r)^2, i.e. mu = g0 * R^2 (0.14% below the real Earth value). Evidence: with
# this mu the replay of Dev 1's two stand runs (issue #30) ends at 195 x 205 km and 200 x 207 km, against the
# server's 199.4 x 205.4 km and 195.8 x 206.3 km. With the real 3.986004418e14 the perigees are 177 and 178 km.
# The Stage 2 propellant left matches to 0.01 t either way. The live telemetry (v18.3) has no body_mu_m3_s2 at all.
MU = G0 * R * R
ATM_TOP = 110_000.0
# Calibrated against Dev 1's two flight-stand runs (issue #30: earth_andoya, azimuth -20, the old no-reserve
# ascent script on origin/ground-segment). With these masses this sim reproduces the server to 0.01 t:
#   payload 0 t:    18.63 t left in Stage 2, 32.83 t at cutoff   (stand: 18.63 t, 32.83 t)
#   payload 12.5 t:  7.34 t left in Stage 2, 34.04 t at cutoff   (stand:  7.34 t, 34.05 t)
# The Mk-I blueprint dry mass is the two stages (41.6 t) + launcher frame + fairing.
FAIRING_T = 1.6   # dropped at fairing_jettison
BUS_T = 4.21      # launcher frame, carried to orbit on the last stage
MIN_SAFE_PERI = ATM_TOP + 35_000.0  # 145 km
K_SG = 1.7415e-4             # Earth Sutton-Graves constant (PHYSICS_SPEC planetary table)
UNFAIRED_QDOT_MAX = 280_000.0  # W/m^2, ascent RUD limit without fairing
# earth_andoya from GET /v1/catalog
HOME_LAT, HOME_ELEV, AZ_MIN, AZ_MAX = 69.294, 18.0, -20.0, 95.0


def stage_dry_mass(m_prop, tank_frac, f_total_kn, n_eng, eps, reusable):
    m_eng = max(f_total_kn / 1150.0, 0.08 * n_eng)
    m_reuse = min(4.5, 0.6 + 0.012 * m_prop) if reusable else 0.0
    return max(0.6, m_prop * tank_frac + m_eng + 0.004 * (eps - 8) + m_reuse + 0.45)


def isp_vac(base, eps):
    eps_norm = max(0.0, min(1.0, math.log(eps / 8.0) / math.log(15.0)))
    return base * (0.91 + 0.13 * eps_norm)


STAGES = [  # Starter Lifter Mk-I
    dict(name="S1", prop=410.0, isp_base=378.0, tank=0.048, n=9, f_eng=890.0, eps=16.0, reusable=True),
    dict(name="S2", prop=110.0, isp_base=455.0, tank=0.075, n=2, f_eng=580.0, eps=78.0, reusable=False),
]
for s in STAGES:
    s["dry"] = stage_dry_mass(s["prop"], s["tank"], s["n"] * s["f_eng"], s["n"], s["eps"], s["reusable"])
    s["isp_vac"] = isp_vac(s["isp_base"], s["eps"])

# PHYSICS_SPEC default max_q_limit_pa is 52 kPa (notes quote 54 kPa for the starter fairing; use the stricter one)
FAIRING_D, FAIRING_L = 4.8, 12.5
MAX_Q = 52_000.0

# PHYSICS_SPEC "Propellant Chemistry": base vacuum Isp (s), tank mass fraction
PROPELLANTS = {"kerolox": (342.0, 0.042), "methalox": (378.0, 0.048), "hydrolox": (455.0, 0.075)}


def make_vehicle(name, stages, fairing_d, fairing_l, fairing_t=FAIRING_T, bus_t=BUS_T):
    """A launcher for fly(vehicle=...). Each stage: dict(name, propellant, prop, n, f_eng, eps, reusable).
    Dry mass comes from the spec's dry-mass floor and Isp from the nozzle ratio, as for the Mk-I above."""
    built = []
    for st in stages:
        isp_base, tank = PROPELLANTS[st["propellant"]]
        st = dict(st, isp_base=isp_base, tank=tank)
        st["dry"] = stage_dry_mass(st["prop"], tank, st["n"] * st["f_eng"], st["n"], st["eps"], st["reusable"])
        st["isp_vac"] = isp_vac(isp_base, st["eps"])
        built.append(st)
    return dict(name=name, stages=built, fairing_d=fairing_d, fairing_l=fairing_l, fairing_t=fairing_t, bus_t=bus_t)


# Heavy-3S (bp-38505, designed at tick 2339, issue #54). The receipt gives 93.7 t total dry; the dry-mass floor
# gives 88.0 t for the three stages, so 5.7 t is launcher frame + fairing. The default follows the Mk-I
# calibration above: the 4.21 t frame rides to orbit on the last stage and the rest (1.49 t) is fairing.
# Worst case: bus_t=5.7, fairing_t=0.0.
def heavy_3s(fairing_t=1.49, bus_t=BUS_T):
    return make_vehicle("Heavy-3S", [
        dict(name="S1", propellant="methalox", prop=650.0, n=20, f_eng=1100.0, eps=16.0, reusable=False),
        dict(name="S2", propellant="hydrolox", prop=320.0, n=4, f_eng=1000.0, eps=120.0, reusable=False),
        dict(name="S3", propellant="hydrolox", prop=100.0, n=1, f_eng=480.0, eps=120.0, reusable=False),
    ], fairing_d=5.0, fairing_l=14.0, fairing_t=fairing_t, bus_t=bus_t)


# Named vehicles for the command line and tools/sim_preflight.py (--vehicle). None means the Mk-I default.
VEHICLES = {"mk1": lambda: None, "heavy3s": heavy_3s}


def atmosphere(h_asl, atm_disp):
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, 300.0
    h_eff = (1.04 if h_asl < 12_000 else 0.90) * 8400.0
    tau = max(0.0, min(1.0, (ATM_TOP - h_asl) / 6000.0))
    decay = math.exp(-h_asl / h_eff) * tau * atm_disp
    temp = max(190.0, 288.0 - 0.0055 * min(h_asl, 12_000.0))
    return 1.225 * decay, 101_325.0 * decay, max(180.0, math.sqrt(401.8 * temp))


def wind(h_asl, live_shear, wind_disp):
    z = (h_asl - 11_500.0) / 4200.0
    if live_shear != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = max(0.0, min(1.0, (ATM_TOP - h_asl) / 35_000.0))
        return sign * live_shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * 26.0 * math.exp(-0.5 * z * z)


def drag_coeff(mach, fairing, fairing_l=FAIRING_L, fairing_d=FAIRING_D):
    f = max(1.5, min(12.0, fairing_l / fairing_d)) if fairing else 2.8
    cd = max(0.14, min(0.34, 0.34 / math.sqrt(f)))
    cd += 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
    if mach > 1.25:
        cd += 0.13 / math.sqrt(max(0.3, mach * mach - 0.85))
    return cd * (1.0 if fairing else 2.75)


def apsides(r, vr, vt):
    e_spec = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    ecc = math.sqrt(max(0.0, 1.0 + 2.0 * e_spec * h * h / (MU * MU)))
    if e_spec >= 0:
        return 1e12, r - R, ecc
    a = -MU / (2.0 * e_spec)
    return a * (1 + ecc) - R, a * (1 - ecc) - R, ecc


ASCENT_KEYS = {"throttle", "active_engines", "pitch_deg", "stage_sep", "fairing_jettison"}


def bad_command(cmd, n_engines):
    """Why a returned command breaks the ascent output contract (FLIGHT_VM_SPEC 2.2), or None."""
    if not isinstance(cmd, dict):
        return f"step returned {type(cmd).__name__}, not a dict"
    extra = set(cmd) - ASCENT_KEYS
    if extra:
        return f"unknown ascent command key {sorted(extra)}"
    for key in ("throttle", "pitch_deg", "active_engines"):
        if key in cmd:
            v = cmd[key]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v) or math.isinf(v):
                return f"{key} is not a finite number: {v!r}"
    if not -90.0 <= cmd.get("pitch_deg", 90.0) <= 90.0:
        return f"pitch_deg outside [-90, 90]: {cmd['pitch_deg']}"
    if "active_engines" in cmd and not 1 <= cmd["active_engines"] <= n_engines:
        return f"active_engines outside 1..{n_engines}: {cmd['active_engines']}"
    return None


def load_step(path):
    ns = {"clamp": lambda x, lo, hi: max(lo, min(hi, x)), "fabs": abs, "isnan": math.isnan, "isinf": math.isinf}
    for n in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot", "exp", "log", "log10",
              "floor", "ceil", "radians", "degrees", "pow"):
        ns[n] = getattr(math, n)
    exec(compile(Path(path).read_text(), str(path), "exec"), ns)
    return ns["step"]


def fly(step, lat=HOME_LAT, az=90.0, elev=HOME_ELEV, live_shear=0.0, payload=0.0, seed=None, target_alt=220_000.0,
        verbose=False, t_max=1200.0, max_q=None, vehicle=None, stage_disp=0.0, telem_layout="live",
        telem_g_scale=1.0, server_apsides=True):
    """vehicle: a make_vehicle() dict with any number of stages; default is the Starter Lifter Mk-I.
    stage_disp (e.g. 0.03): per-seed, per-stage +/- spread on each stage's thrust and Isp, on top of the common
    thrust dispersion; a stress case for weak upper stages. 0 (the default) leaves results unchanged.
    telem_layout: "live" sends only keys in the live server's telemetry list (SKILL.md v18.3, no body_mu_m3_s2);
    "v18.4" adds body_mu_m3_s2 as the downloaded documents describe and as the server sent on the morning runs.
    telem_g_scale: scales body_g_ms2, gravity_ms2 and local_g_ms2 in the telemetry only (not the physics). The
    Heavy-3S stand run at tick 3703 cut off 8 km lower than the script's own perigee, which is what a script mu
    about 0.07% below the server's does; 0.9993 reproduces it.
    server_apsides: the live layout also carries the server's own apoapsis_m and periapsis_m (true values here).
    The result has missed_cutoff_steps: the longest run of steps where the orbit was valid by the server's rule
    and the script kept thrusting."""
    veh = vehicle or dict(stages=STAGES, fairing_d=FAIRING_D, fairing_l=FAIRING_L, fairing_t=FAIRING_T, bus_t=BUS_T)
    stages = veh["stages"]
    q_lim_faired = max_q if max_q else MAX_Q
    rng = random.Random(seed)
    atm_disp = rng.uniform(0.985, 1.015) if seed is not None else 1.0
    thrust_disp = rng.uniform(0.990, 1.010) if seed is not None else 1.0
    wind_disp = rng.uniform(-1.0, 1.0) if seed is not None else 0.0
    srng = random.Random(None if seed is None else 7919 * seed + 1)  # separate stream: other dispersions unchanged
    spread = stage_disp if seed is not None else 0.0
    st_thr = [srng.uniform(1 - spread, 1 + spread) if spread else 1.0 for _ in stages]
    st_isp = [srng.uniform(1 - spread, 1 + spread) if spread else 1.0 for _ in stages]

    v_rot = 465.1 * math.cos(math.radians(lat)) * math.sin(math.radians(az))
    r, th, vr, vt = R, 0.0, 0.0, v_rot
    stage = 0
    fuel = [s["prop"] for s in stages]
    fairing = True
    mem = {}
    dt, t = 0.5, 0.0
    peak_q = peak_g = 0.0
    valid_run = missed_cutoff_steps = 0
    events = []
    sep_state = None  # Stage 1 state at stage_sep, the initial condition for tools/sim_landing.py

    def mass_kg():
        m = sum(stages[i]["dry"] + fuel[i] for i in range(stage, len(stages)))
        return (m + payload + veh["bus_t"] + (veh["fairing_t"] if fairing else 0.0)) * 1000.0

    throttle_out = 0.0
    g_now = 0.0
    while t < t_max:
        alt = r - R
        h_asl = max(0.0, alt) + elev
        rho, p_amb, a_snd = atmosphere(h_asl, atm_disp)
        v_air_t = vt - v_rot * (r / R) - wind(h_asl, live_shear, wind_disp)
        v_air = math.hypot(vr, v_air_t)
        mach = v_air / a_snd
        q = 0.5 * rho * v_air * v_air
        s = stages[stage]
        loss = max(0.0, min(0.72, (p_amb / 101_325.0) * (0.045 + 0.0072 * s["eps"])))
        eta = max(0.20, 1.0 - loss)
        f_max_kn = s["n"] * s["f_eng"] * eta * thrust_disp * st_thr[stage]
        isp_now = s["isp_vac"] * st_isp[stage]
        m = mass_kg()
        apo, peri, ecc = apsides(r, vr, vt)

        telem = {"phase": "ascent", "body_id": "earth", "t": t, "alt_m": alt, "r_m": r, "body_radius_m": R,
                 "body_g_ms2": G0 * telem_g_scale, "gravity_ms2": G0 * telem_g_scale,
                 "local_g_ms2": MU / (r * r) * telem_g_scale, "rot_vel_ms": v_rot,
                 "target_alt_m": target_alt, "downrange_m": th * R, "v_radial_ms": vr, "v_tangential_ms": vt,
                 "v_rel_tangential_ms": vt - v_rot * (r / R), "v_air_ms": v_air, "speed_ms": math.hypot(vr, vt),
                 "orbital_speed_ms": math.hypot(vr, vt), "mach": mach, "dyn_pressure_pa": q,
                 "max_q_limit_pa": q_lim_faired if fairing or h_asl >= ATM_TOP else 14_000.0, "atm_pressure_pa": p_amb,
                 "g_load": g_now, "mass_t": m / 1000.0, "stage_idx": stage, "stage_fuel_t": fuel[stage],
                 "engine_count": s["n"], "single_engine_thrust_kn": s["f_eng"], "min_throttle": 0.32,
                 "max_thrust_kn": f_max_kn, "isp_eff_s": isp_now * eta, "nozzle_eps": s["eps"],
                 "fairing_attached": fairing, "wind_shear_ms": live_shear}
        if telem_layout == "v18.4":
            telem["body_mu_m3_s2"] = MU
        elif server_apsides:
            telem["apoapsis_m"], telem["periapsis_m"] = apo, peri
        cmd = step(telem, mem) or {}
        why = bad_command(cmd, s["n"])
        if why:
            return dict(outcome="bad_command", error=why, t=t, events=events)
        valid_now = peri >= MIN_SAFE_PERI and ecc < 0.22 and apo < 4 * max(target_alt, MIN_SAFE_PERI)
        valid_run = valid_run + 1 if valid_now else 0
        missed_cutoff_steps = max(missed_cutoff_steps, valid_run - 1)
        thr = float(cmd.get("throttle", 0.0))
        thr = 0.0 if thr < 0.01 else max(0.32, min(1.0, thr))
        throttle_out = thr
        pitch = math.radians(max(-90.0, min(90.0, float(cmd.get("pitch_deg", 90.0)))))

        # stage_sep is handled before the cutoff check: Dev 1's stand script commands stage_sep together with
        # throttle 0.0 and the server separated and flew on, so throttle 0 on that step is not a SECO.
        if cmd.get("stage_sep") and stage < len(stages) - 1:
            events.append(f"T+{t:.1f}s stage sep alt={alt/1e3:.1f} km {s['name']} fuel={fuel[stage]:.1f} t "
                          f"v={math.hypot(vr, vt):.0f}")
            if stage == 0:
                mem["_s1sep"] = fuel[0]
                sep_state = dict(t=t, alt_m=alt, downrange_m=th * R, v_r=vr, v_t=vt, fuel_t=fuel[0])
            stage += 1
            continue
        # SECO check: orbit counts only when the script commands cutoff inside the envelope
        if thr == 0.0 and alt > 0:
            ok = peri >= MIN_SAFE_PERI and ecc < 0.22 and apo < 4 * max(target_alt, MIN_SAFE_PERI)
            outcome = "orbit_achieved" if ok else "seco_outside_envelope"
            events.append(f"T+{t:.1f}s SECO apo={apo/1e3:.1f} km peri={peri/1e3:.1f} km e={ecc:.3f}")
            # vacuum dv left in the last stage, i.e. what a transfer burn can still use
            last = len(stages) - 1
            m_end = mass_kg() - (veh["fairing_t"] * 1000.0 if fairing else 0.0)
            dv_left = (stages[last]["isp_vac"] * st_isp[last] * G0 * math.log(m_end / (m_end - fuel[last] * 1000.0))
                       if stage == last and fuel[last] > 0 else 0.0)
            return dict(dv_left_ms=dv_left, missed_cutoff_steps=missed_cutoff_steps, outcome=outcome, t=t,
                        apo_km=apo / 1e3, peri_km=peri / 1e3, ecc=ecc,
                        peak_q=peak_q, peak_g=peak_g, s1_fuel_at_sep=mem.get("_s1sep"), events=events,
                        s2_fuel_left=fuel[-1], sep_state=sep_state, fuel_left=list(fuel), stage=stage,
                        mass_t=m / 1000.0)

        if cmd.get("fairing_jettison") and fairing:
            fairing = False
            events.append(f"T+{t:.1f}s fairing jettison alt={alt/1e3:.1f} km q={q:.0f}")

        # fuel exhaustion
        f_n = f_max_kn * 1000.0 * thr if fuel[stage] > 0 else 0.0
        mdot = f_n / (isp_now * eta * G0) / 1000.0  # t/s
        if fuel[stage] <= 0 and stage == len(stages) - 1:
            return dict(outcome="fuel_exhausted", t=t, apo_km=apo / 1e3, peri_km=peri / 1e3, ecc=ecc,
                        peak_q=peak_q, peak_g=peak_g, events=events, s2_fuel_left=0.0)

        # limits
        aoa = abs(pitch - math.atan2(vr, v_air_t)) if v_air > 40 else 0.0
        q_lim = q_lim_faired if fairing or h_asl >= ATM_TOP else 14_000.0
        if q > q_lim or (q > 5000 and q * math.sin(min(math.pi, aoa)) > 0.30 * q_lim):
            return dict(outcome="rud_aero", t=t, alt_km=alt / 1e3, q=q, aoa_deg=math.degrees(aoa), events=events)
        if not fairing and rho > 0.0:
            q_dot = K_SG * math.sqrt(rho / 1.5) * v_air ** 3
            if q_dot > UNFAIRED_QDOT_MAX:
                return dict(outcome="rud_unfaired_heating", t=t, alt_km=alt / 1e3, q_dot=q_dot, events=events)
        if alt < -1.0:
            return dict(outcome="impact", t=t, events=events)

        cd_a = drag_coeff(mach, fairing, veh["fairing_l"], veh["fairing_d"]) * math.pi * (max(1.0, veh["fairing_d"]) / 2) ** 2
        f_r, f_t = f_n * math.sin(pitch), f_n * math.cos(pitch)

        def deriv(rr, vvr, vvt):
            vat = vvt - v_rot * (rr / R) - wind(max(0.0, rr - R) + elev, live_shear, wind_disp)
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
        fuel[stage] = max(0.0, fuel[stage] - mdot * dt)
        if r < R:  # still on the pad
            r, vr = R, max(0.0, vr)
        g = (f_n / m) / G0
        g_now = g
        peak_g, peak_q = max(peak_g, g), max(peak_q, q)
        if g > 13.0:
            return dict(outcome="rud_g_load", t=t, events=events)
        if verbose and int(t * 2) % 40 == 0:
            print(f"T+{t:6.1f} st={stage} alt={alt/1e3:7.1f}km vr={vr:7.0f} vt={vt:7.0f} q={q:7.0f} "
                  f"pitch={math.degrees(pitch):5.1f} thr={throttle_out:.2f} fuel={fuel[stage]:6.1f}t "
                  f"apo={min(apo, 9e9)/1e3:8.0f} peri={peri/1e3:8.0f}")
        t += dt
    apo, peri, ecc = apsides(r, vr, vt)
    return dict(outcome="timeout_no_seco", t=t, apo_km=apo / 1e3, peri_km=peri / 1e3, ecc=ecc, events=events)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("script")
    ap.add_argument("--seeds", type=int, default=0)
    ap.add_argument("--lat", type=float, default=HOME_LAT)
    ap.add_argument("--az", type=float, default=90.0)
    ap.add_argument("--elev", type=float, default=HOME_ELEV)
    ap.add_argument("--max-q", type=float, default=MAX_Q)
    ap.add_argument("--wind", type=float, default=0.0)
    ap.add_argument("--payload", type=float, default=0.0)
    ap.add_argument("--vehicle", choices=sorted(VEHICLES), default="mk1")
    ap.add_argument("--stage-disp", type=float, default=0.0, help="per-stage thrust/Isp spread per seed, e.g. 0.03")
    a = ap.parse_args()
    if a.lat == HOME_LAT and not (AZ_MIN <= a.az <= AZ_MAX):
        ap.error(f"--az {a.az} is outside earth_andoya's corridor [{AZ_MIN}, {AZ_MAX}]")
    step = load_step(a.script)
    veh = VEHICLES[a.vehicle]()
    vs = veh["stages"] if veh else STAGES
    print(f"{a.vehicle} stage dry masses (t):", {s["name"]: round(s["dry"], 2) for s in vs},
          "Isp vac:", {s["name"]: round(s["isp_vac"], 1) for s in vs})
    if a.seeds == 0:
        res = fly(step, a.lat, a.az, a.elev, a.wind, a.payload, None, verbose=True, max_q=a.max_q, vehicle=veh)
        for e in res.pop("events", []):
            print("  ", e)
        print(res)
    else:
        outcomes = {}
        for sd in range(a.seeds):
            res = fly(load_step(a.script), a.lat, a.az, a.elev, a.wind, a.payload, sd, max_q=a.max_q, vehicle=veh,
                      stage_disp=a.stage_disp)
            outcomes.setdefault(res["outcome"], []).append(res)
        for k, v in outcomes.items():
            ex = v[0]
            print(f"{k}: {len(v)}/{a.seeds}  e.g. " + ", ".join(f"{x}={ex[x]:.2f}" if isinstance(ex.get(x), float) else f"{x}={ex.get(x)}"
                                                         for x in ("apo_km", "peri_km", "ecc", "peak_q", "s2_fuel_left") if x in ex))
            dvs = sorted(x["dv_left_ms"] for x in v if x.get("dv_left_ms"))
            if dvs:
                print(f"   dv left (m/s): min {dvs[0]:.0f}  median {dvs[len(dvs) // 2]:.0f}  max {dvs[-1]:.0f}")
