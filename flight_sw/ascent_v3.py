import math

# Ascent v3 = ascent_v2 with a bigger Stage 1 reserve for booster recovery (48 t instead of 28 t). Nothing else
# differs. With 48 t, booster_landing_v1 lands under both readings of the recovery drag area (see
# tools/sim_landing.py); the price is about 2.5 t less Stage 2 propellant at cutoff. Use ascent_v2 when the
# booster is not being recovered.
# Closed-loop direct ascent for the Starter Lifter Mk-I.
# Throttle 0 ends the flight (SECO), so there is no coast-and-circularize: the burn must end in orbit.
# Stage 1: open-loop gravity turn, staying lofted. Stage 2: steer vertical speed to reach ~0 at TARGET_H
# while building horizontal speed; cut off as soon as the orbit is inside the server's envelope.
# Live-VM rules (see tools/lint_vm.py): no tuples (the server rejected them at tick 1051), bare builtins
# (sqrt, asin, degrees) instead of math.*, no module-level state, gravity from mu/r^2, real bools.


def body_mu(telem):
    # Gravitational parameter without assuming one telemetry layout. A stand run of ascent_h3s_v1 died at T+0 with
    # KeyError 'body_mu_m3_s2' (issue #54): the live v18.3 server did not send it, though it had earlier in the
    # day. Fall back to surface gravity x radius^2, then to Earth's constant, so no layout can raise here.
    mu = telem.get("body_mu_m3_s2", 0.0)
    if mu <= 0.0:
        rb = telem.get("body_radius_m", 6371000.0)
        g0 = telem.get("body_g_ms2", 0.0)
        if g0 <= 0.0:
            g0 = telem.get("gravity_ms2", 0.0)
        mu = g0 * rb * rb if g0 > 0.0 else 398600441800000.0
    return mu


def apsides(telem):
    # returns [apoapsis_m, periapsis_m, eccentricity] as a list (the VM has no tuples)
    r = telem["r_m"]
    mu = body_mu(telem)
    rb = telem.get("body_radius_m", 6371000.0)
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    disc = 1.0 + 2.0 * en * h * h / (mu * mu)
    ecc = sqrt(disc) if disc > 0.0 else 0.0
    if en >= -0.000001:
        return [1000000000000.0, r - rb, ecc]
    a = -mu / (2.0 * en)
    return [a * (1.0 + ecc) - rb, a * (1.0 - ecc) - rb, ecc]


def step(telem, mem):
    TARGET_H = 200000.0      # m, aim altitude for the end of the burn
    SECO_PERI = 152000.0     # m, server minimum is 145 km
    MAX_G = 6.0              # keep well under the 13 g limit
    alt = telem["alt_m"]
    r = telem["r_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    q = telem["dyn_pressure_pa"]
    orb = apsides(telem)
    apo = orb[0]
    peri = orb[1]
    ecc = orb[2]

    # 1. SECO as soon as the orbit is valid (peri >= 145 km, e < 0.22, apo < 4x target)
    if peri >= SECO_PERI and ecc < 0.2 and apo < 3.0 * TARGET_H:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    stage = telem["stage_idx"]
    sep = bool(stage == 0 and telem["stage_fuel_t"] <= 48.0)   # leave ~48 t for booster landing
    jettison = bool(telem["fairing_attached"]) and alt > 100000.0 and q < 50.0

    # throttle: max-Q bucket in the atmosphere, g-limit later
    acc_max = telem["max_thrust_kn"] * 1000.0 / (telem["mass_t"] * 1000.0)
    throttle = 1.0
    if q > 0.70 * telem["max_q_limit_pa"]:
        throttle = 0.7
    g_thr = MAX_G * 9.80665 / acc_max if acc_max > 0.0 else 1.0
    throttle = clamp(min(throttle, g_thr), 0.32, 1.0)

    if stage == 0:
        # gravity turn: vertical to 1 km, then ease over, staying above ~35 deg through staging
        if alt < 1000.0:
            pitch = 89.5
        elif alt < 45000.0:
            frac = (alt - 1000.0) / 44000.0
            pitch = 89.5 - 47.0 * sqrt(frac)
        else:
            pitch = 42.0
    else:
        # closed-loop: track a desired vertical speed that goes to 0 at TARGET_H
        vr_des = clamp((TARGET_H - alt) / 35.0, -150.0, 600.0)
        g_loc = body_mu(telem) / (r * r)
        a_r_need = g_loc - vt * vt / r + 0.06 * (vr_des - vr)
        a_thr = acc_max * throttle
        s = clamp(a_r_need / a_thr, -0.6, 0.97) if a_thr > 0.0 else 0.0
        pitch = degrees(asin(s))

    return {"throttle": throttle, "pitch_deg": pitch, "stage_sep": sep, "fairing_jettison": jettison}
