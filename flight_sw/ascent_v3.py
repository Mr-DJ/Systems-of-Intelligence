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
    # Gravitational parameter, m^3/s^2, without assuming one telemetry layout: every read has a default, so no
    # layout can raise (a stand run died at T+0 on a missing body_mu_m3_s2, issue #54).
    # The larger candidate wins. A script mu below the server's makes the script read its perigee too high and
    # cut off early: the Heavy-3S stand run at tick 3703 cut off 8 km under the script's own figure that way. A
    # mu that is slightly too large only delays the cutoff.
    rb = telem.get("body_radius_m", 6371000.0)
    r = telem.get("r_m", rb)
    g0 = telem.get("body_g_ms2", 0.0)
    if g0 <= 0.0:
        g0 = telem.get("gravity_ms2", 0.0)
    mu = max(telem.get("body_mu_m3_s2", 0.0), g0 * rb * rb)
    if mu <= 0.0:
        mu = 398600441800000.0
    # local gravity x r^2 is the physics value if the server means mu / r^2 by it. Take it when it is higher, but
    # only within 0.5%: a figure further off means the key is something else, and a mu that is far too large
    # would stop the script from ever seeing a valid orbit.
    mu_loc = telem.get("local_g_ms2", 0.0) * r * r
    if mu_loc > mu and mu_loc < 1.005 * mu:
        mu = mu_loc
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
    apo = a * (1.0 + ecc) - rb
    peri = a * (1.0 - ecc) - rb
    # The server judges the orbit on its own apsides, and the live telemetry carries them.
    ps = telem.get("periapsis_m", None)
    pa = telem.get("apoapsis_m", None)
    if ps != None and pa != None:
        if abs(ps - peri) < 60000.0 and abs(pa - apo) < 60000.0:
            # close to ours: take the lower perigee and the higher apoapsis
            peri = min(peri, ps)
            apo = max(apo, pa)
        elif ps > 100000.0 and pa >= ps and pa < 100000000.0:
            # far from ours but a real orbit: ours is the one that is off, so use the server's
            peri = ps
            apo = pa
            ecc = (pa - ps) / (pa + ps + 2.0 * rb)
        # anything else (zeros, a missing value) is ignored
    return [apo, peri, ecc]


def step(telem, mem):
    TARGET_H = 200000.0      # m, aim altitude for the end of the burn
    SECO_PERI = 170000.0     # m, server minimum is 145 km
    SECO_PERI_MIN = 147000.0 # m, perigee the last-chance cutoff accepts
    APO_GIVE_UP = 320000.0   # m, apoapsis above which the last-chance cutoff applies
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

    # Engine cutoff. The server's rule: perigee >= 145 km, e < 0.22, apoapsis < 4 x max(target_alt_m, 145 km).
    apo_cap = 3.5 * max(telem.get("target_alt_m", 0.0), 145000.0)
    if peri >= SECO_PERI and ecc < 0.2 and apo < min(3.0 * TARGET_H, apo_cap):
        return {"throttle": 0.0, "pitch_deg": 0.0}
    # Last-chance cutoff (issues #67, #99). A weak upper stage can circularise low: perigee stops rising while
    # apoapsis climbs, and the stage would burn dry. Once apoapsis is past APO_GIVE_UP the orbit only gets worse,
    # so cut off as soon as perigee clears the rule; close to the apoapsis cap, accept a perigee just above it.
    peri_ok = SECO_PERI_MIN if apo < 0.75 * apo_cap else 145500.0
    if peri >= peri_ok and ecc < 0.2 and apo > APO_GIVE_UP and apo < apo_cap:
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
