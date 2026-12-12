import math

# Ascent for the 3-stage Heavy-3S (bp-38505, issue #54). Guidance is Dev 2's draft (dev2/heavy3s-draft, e18735a):
# ascent_v2's closed loop with a second stage_sep, Stage 2 handing over high, and the wanted vertical speed fading
# to 0 as speed reaches circular, so the weak Stage 3 (thrust-to-weight ~0.4) ends in a near-circular orbit of
# about 165 x 230 km. Stages 1 and 2 are expended (burned to depletion).
# Added for gate 2 (PR #66): a stage_sep guard. The VM spec does not say a second stage_sep is honoured. If a
# stage is empty and stage_idx has not moved SEP_TRIES steps after the request, the script cuts the engines
# instead of flying on with the dead stage (without the guard the sim ends in rud_unfaired_heating at T+810 s).
# Qualified locally with tools/sim_preflight.py --vehicle heavy3s; nothing has run on the server yet.
# Live-VM rules (tools/lint_vm.py): no tuples, bare builtins, no module-level state, real bools.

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
    TARGET_H = 230000.0      # m, altitude Stage 3 steers to and the apoapsis cap (3x) for cutoff
    TARGET_H2 = 260000.0     # m, altitude Stage 2 steers to: hand over high, Stage 3 cannot hold altitude
    SECO_PERI = 160000.0     # m, server minimum is 145 km
    SECO_PERI_MIN = 149000.0 # m, perigee the last-chance cutoff accepts
    APO_GIVE_UP = 320000.0   # m, apoapsis above which the last-chance cutoff applies
    H_FLOOR = 175000.0       # m, below this a sinking Stage 3 may pitch up harder
    S_MAX_LOW = 0.8          # Stage 3 sine limit below H_FLOOR
    MAX_G = 5.0
    PITCH_END = 30.0         # deg, Stage 1 pitch held above TURN_END
    TURN_END = 50000.0       # m
    TAU = 40.0               # s, altitude error -> wanted vertical speed
    VR_MAX = 300.0           # m/s, fastest wanted climb
    V_TAPER = 800.0          # m/s below circular speed where the wanted vertical speed starts fading to 0
    S_MIN = -0.2             # thrust may point at most this far below horizontal (sine)
    S_MAX_2 = 0.95           # Stage 2 sine limit
    S_MAX_3 = 0.5            # Stage 3 sine limit
    LAST_STAGE = 2
    SEP_FUEL_T = 0.5         # t left in a stage when it is dropped
    SEP_TRIES = 6            # steps to wait for stage_idx to move after a stage_sep request
    alt = telem["alt_m"]
    r = telem["r_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    q = telem["dyn_pressure_pa"]
    orb = apsides(telem)
    apo = orb[0]
    peri = orb[1]
    ecc = orb[2]

    if peri >= SECO_PERI and ecc < 0.2 and apo < 3.0 * TARGET_H:
        return {"throttle": 0.0, "pitch_deg": 0.0}
    # Last-chance cutoff (issue #67). A weak Stage 3 circularises low: perigee stops rising while apoapsis climbs,
    # so the cutoff above is never met and the stage would burn dry. Once apoapsis is past APO_GIVE_UP the orbit
    # only gets worse, so cut off as soon as perigee clears the server's 145 km rule with a little margin.
    if peri >= SECO_PERI_MIN and ecc < 0.2 and apo > APO_GIVE_UP:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    stage = telem["stage_idx"]
    sep = False
    if stage < LAST_STAGE and telem["stage_fuel_t"] <= SEP_FUEL_T:
        if mem.get("sep_stage", -1) != stage:
            mem["sep_stage"] = stage
            mem["sep_tries"] = 0
        mem["sep_tries"] = mem["sep_tries"] + 1
        if mem["sep_tries"] > SEP_TRIES:
            # stage_sep was not honoured: the empty stage is still attached. Cut off rather than fly on.
            mem["sep_failed"] = stage
            return {"throttle": 0.0, "pitch_deg": 0.0}
        sep = True
    jettison = bool(telem["fairing_attached"]) and alt > 100000.0 and q < 50.0

    acc_max = telem["max_thrust_kn"] * 1000.0 / (telem["mass_t"] * 1000.0)
    throttle = 1.0
    if q > 0.70 * telem["max_q_limit_pa"]:
        throttle = 0.7
    g_thr = MAX_G * 9.80665 / acc_max if acc_max > 0.0 else 1.0
    throttle = clamp(min(throttle, g_thr), 0.32, 1.0)

    if stage == 0:
        if alt < 1000.0:
            pitch = 89.5
        elif alt < TURN_END:
            frac = (alt - 1000.0) / (TURN_END - 1000.0)
            pitch = 89.5 - (89.5 - PITCH_END) * sqrt(frac)
        else:
            pitch = PITCH_END
    else:
        # wanted vertical speed: climb toward the target altitude, fading to 0 as speed reaches circular,
        # so the burn ends in a near-circular orbit wherever it is
        target = TARGET_H2 if stage == 1 else TARGET_H
        short = clamp((sqrt(body_mu(telem) / r) - vt) / V_TAPER, 0.0, 1.0)
        vr_des = clamp((target - alt) / TAU, -150.0, VR_MAX) * short
        g_loc = body_mu(telem) / (r * r)
        a_r_need = g_loc - vt * vt / r + 0.06 * (vr_des - vr)
        a_thr = acc_max * throttle
        s_max = S_MAX_2 if stage == 1 else S_MAX_3
        if stage == 2 and alt < H_FLOOR and vr < 0.0:
            s_max = S_MAX_LOW
        s = clamp(a_r_need / a_thr, S_MIN, s_max) if a_thr > 0.0 else 0.0
        pitch = degrees(asin(s))

    return {"throttle": throttle, "pitch_deg": pitch, "stage_sep": sep, "fairing_jettison": jettison}
