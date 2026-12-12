import math

# DRAFT, NOT QUALIFIED. Ascent for the 3-stage Heavy-3S (bp-38505, issue #54): ascent_v2's guidance with a second
# stage_sep. It has passed tools/lint_vm.py and 30 of 30 local sim flights per payload (6.8 / 8 / 9.8 / 11.95 t,
# Andoya, azimuth -20), but not the full preflight sweep, and nothing has run on the server.
# Stage 1 and 2 are expended (burned to depletion). Stage 3 has a thrust-to-weight of about 0.4, so it thrusts
# close to horizontal for about 420 s; the wanted vertical speed fades to 0 as speed reaches circular, which ends
# the burn in a near-circular orbit of about 165 x 230 km.
# Still to do before a stand run: (1) Stage 3 thrust and Isp dispersions in the sweep; (2) check that vehicle mass
# dropped after the second stage_sep and cut off safely if it did not; (3) tools/sim_preflight.py for this vehicle.
# Fly it locally:
#   from tools import sim_ascent as A
#   A.fly(A.load_step("flight_sw/ascent_h3s_v1.py"), az=-20.0, payload=8.0, vehicle=A.heavy_3s(), t_max=2500.0)

def apsides(telem):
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
    TARGET_H = 230000.0      # m, altitude Stage 3 steers to and the apoapsis cap (3x) for cutoff
    TARGET_H2 = 260000.0     # m, altitude Stage 2 steers to: hand over high, Stage 3 cannot hold altitude
    SECO_PERI = 160000.0     # m, server minimum is 145 km
    MAX_G = 5.0
    PITCH_END = 30.0         # deg, Stage 1 pitch held above TURN_END
    TURN_END = 50000.0       # m
    TAU = 40.0               # s, altitude error -> wanted vertical speed
    VR_MAX = 300.0           # m/s, fastest wanted climb
    V_TAPER = 800.0          # m/s below circular speed where the wanted vertical speed starts fading to 0
    S_MIN = -0.2             # thrust may point at most this far below horizontal (sine)
    S_MAX_2 = 0.95           # Stage 2 sine limit
    S_MAX_3 = 0.5            # Stage 3 sine limit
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

    stage = telem["stage_idx"]
    sep = bool(stage < 2 and telem["stage_fuel_t"] <= 0.5)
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
        short = clamp((sqrt(telem["body_mu_m3_s2"] / r) - vt) / V_TAPER, 0.0, 1.0)
        vr_des = clamp((target - alt) / TAU, -150.0, VR_MAX) * short
        g_loc = telem["body_mu_m3_s2"] / (r * r)
        a_r_need = g_loc - vt * vt / r + 0.06 * (vr_des - vr)
        a_thr = acc_max * throttle
        s_max = S_MAX_2 if stage == 1 else S_MAX_3
        s = clamp(a_r_need / a_thr, S_MIN, s_max) if a_thr > 0.0 else 0.0
        pitch = degrees(asin(s))

    return {"throttle": throttle, "pitch_deg": pitch, "stage_sep": sep, "fairing_jettison": jettison}
