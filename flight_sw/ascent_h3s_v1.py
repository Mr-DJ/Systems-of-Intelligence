import math

# Ascent for Heavy-3S (blueprint bp-38505, issue #54): 650 t methalox S1, 320 t hydrolox S2, 100 t hydrolox S3.
# Built on ascent_v2's guidance (no booster recovery: S1 is expendable and burns to depletion).
# Throttle 0 ends the flight (SECO), so the last burn must end in orbit. Stage 3 has a thrust-to-weight of
# only ~0.4, so Stages 1-2 loft the vehicle and Stage 2 delivers most of the orbital speed; Stage 3 finishes
# the orbit and SECOs as soon as it is valid, keeping the rest of its propellant for the transfer.
# Tuned in tools/sim_ascent.py --vehicle heavy3s (Andoya, az -20, 8 t): a flatter Stage 1 turn (26 deg by 33 km)
# and a Stage 2 loft towards 400 km end in a ~153 x 420 km orbit with ~5.9 km/s left in Stage 3.
# Second stage_sep guard: the VM spec does not say a second stage_sep is honoured. If Stage 2 is empty and
# stage_idx has not moved after SEP_TRIES requests, the script cuts the engines (an empty stage cannot reach
# orbit anyway) instead of commanding thrust it does not have.
# Live-VM rules (tools/lint_vm.py): no tuples, bare builtins (sqrt, asin, degrees), no module-level state,
# gravity from mu/r^2, real bools.


def apsides(telem):
    # returns [apoapsis_m, periapsis_m, eccentricity] as a list (the VM has no tuples)
    r = telem["r_m"]
    mu = telem["body_mu_m3_s2"]
    rb = telem["body_radius_m"]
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
    MAX_G = 5.0              # keep well under the 13 g limit
    LAST_STAGE = 2
    SEP_FUEL_T = 0.05        # t left in a stage when it is dropped
    SEP_TRIES = 6            # steps to wait for stage_idx to move after a stage_sep request
    H_S2 = 400000.0          # m, Stage 2 aim altitude: loft so Stage 3 burns mostly horizontally
    TAU_S2 = 60.0            # s, Stage 2 vertical-speed time constant
    TURN_END_M = 33000.0     # m, end of the Stage 1 gravity-turn pitch program
    PITCH_S1_END = 26.0      # deg, Stage 1 pitch after the turn
    H_S3 = 200000.0          # m, Stage 3 aim altitude
    TAU_S3 = 35.0            # s, Stage 3 vertical-speed time constant
    VR_MIN_S3 = 150.0        # m/s, fastest descent Stage 3 may command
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
    fuel = telem["stage_fuel_t"]

    # 2. staging, with a check that the stage really left
    sep = False
    if stage < LAST_STAGE and fuel <= SEP_FUEL_T:
        if mem.get("sep_stage", -1) != stage:
            mem["sep_stage"] = stage
            mem["sep_tries"] = 0
            mem["sep_mass_t"] = telem["mass_t"]
        mem["sep_tries"] = mem["sep_tries"] + 1
        if mem["sep_tries"] > SEP_TRIES:
            # stage_sep was not honoured: the empty stage is still attached. Cut off rather than fly on.
            mem["sep_failed"] = stage
            return {"throttle": 0.0, "pitch_deg": 0.0}
        sep = True
    jettison = bool(telem["fairing_attached"]) and alt > 100000.0 and q < 50.0

    # throttle: max-Q bucket in the atmosphere, g-limit later
    acc_max = telem["max_thrust_kn"] * 1000.0 / (telem["mass_t"] * 1000.0)
    throttle = 1.0
    if q > 0.70 * telem["max_q_limit_pa"]:
        throttle = 0.7
    g_thr = MAX_G * 9.80665 / acc_max if acc_max > 0.0 else 1.0
    throttle = clamp(min(throttle, g_thr), 0.32, 1.0)

    if stage == 0:
        # gravity turn: vertical to 1 km, then ease over, staying lofted through staging
        if alt < 1000.0:
            pitch = 89.5
        elif alt < TURN_END_M:
            frac = (alt - 1000.0) / (TURN_END_M - 1000.0)
            pitch = 89.5 - (89.5 - PITCH_S1_END) * sqrt(frac)
        else:
            pitch = PITCH_S1_END
    else:
        # closed-loop: track a desired vertical speed that goes to 0 at the stage's aim altitude. Stage 2 lofts
        # to H_S2 so the weak Stage 3 can burn mostly horizontally while sinking gently towards H_S3.
        h_aim = H_S2 if stage == 1 else H_S3
        tau = TAU_S2 if stage == 1 else TAU_S3
        vr_des = clamp((h_aim - alt) / tau, -VR_MIN_S3, 600.0)
        g_loc = telem["body_mu_m3_s2"] / (r * r)
        a_r_need = g_loc - vt * vt / r + 0.06 * (vr_des - vr)
        a_thr = acc_max * throttle
        s = clamp(a_r_need / a_thr, -0.6, 0.97) if a_thr > 0.0 else 0.0
        pitch = degrees(asin(s))

    return {"throttle": throttle, "pitch_deg": pitch, "stage_sep": sep, "fairing_jettison": jettison}
