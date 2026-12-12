import math

# Booster landing v1: Stage 1 recovery for the Starter Lifter Mk-I, downrange (ASDS) landing.
# The VM gives no default retrograde: pitch_deg is set on every return (missing = +90 deg, straight up).
# Phases (mem["ph"]):
#   0 trim   - right after stage_sep: burn retrograde until the ballistic impact point is inside the ASDS band
#   1 coast  - engines off, wait for the entry burn point
#   2 entry  - burn retrograde down to V_ENTRY before the dense air
#   3 aero   - engines off while drag does the work; a burn holds Q whenever it is heading for the 72 kPa limit.
#              With a small drag area this burn does most of the braking, so it needs fuel: see ascent_v3.
#   4 land   - track a descent-speed profile v_ref(h): hard braking (A_HI) down to H_SW, gentle (A_LOW) to V_TD at
#              H_TD, then V_TD to the ground. Slower than the profile = engines off, so no fuel is spent hovering.
# Live-VM rules (tools/lint_vm.py): no tuples, bare builtins (sqrt, atan2, hypot), no module-level state.


def step(telem, mem):
    DR_MAX = 640000.0      # m, ballistic impact point to aim under (ASDS accepts 20..680 km)
    H_ENTRY = 40000.0      # m, the entry burn is finished by this altitude
    V_ENTRY = 1200.0       # m/s, surface-relative speed allowed at H_ENTRY
    Q_SOFT = 60000.0       # Pa, backup burn if Q is predicted above this (hard limit 72,000)
    Q_LOOK = 4.0           # s, look-ahead for the Q prediction
    A_BURN = 45.0          # m/s^2, thrust acceleration wanted for the trim and entry burns (3 engines at 59 t)
    A_LIM = 40.0           # m/s^2, thrust acceleration wanted for the backup Q burn (2 engines at 40 t)
    RESERVE = 5.0          # t, fuel the trim/entry/backup burns must leave for the landing
    H_LAND = 6000.0        # m, the landing profile takes over below this
    H_SW = 80.0            # m, switch from hard to gentle braking
    A_HI = 18.0            # m/s^2, hard braking (capped at 70% of what three engines can do)
    A_LOW = 4.0            # m/s^2, gentle braking for the last H_SW metres
    KP = 0.6               # 1/s, speed-error gain
    H_TD = 3.0             # m, height where the profile reaches V_TD
    V_TD = 1.5             # m/s, touchdown speed (limit 3.5)

    ph = mem.get("ph", 0)
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vh = telem["v_rel_tangential_ms"]
    vt = telem["v_tangential_ms"]
    v = hypot(vr, vh)
    g = telem["local_g_ms2"]
    m = telem["mass_t"] * 1000.0
    fuel = telem["stage_fuel_t"]
    q = telem["dyn_pressure_pa"]
    # One engine's thrust, N. max_thrust_kn / engine_count is exact if the server reports every engine at the
    # current back-pressure. The spec does not say it does: if it reports 0 while coasting, or only the engines
    # that are burning, fall back to 80% of the rated single-engine thrust (sea-level back-pressure costs 16%),
    # and never go below 600 kN, the least a Mk-I engine gives. Too low a figure only makes the script brake harder.
    n_eng = max(1, int(telem["engine_count"]))
    f1 = max(telem["max_thrust_kn"] * 1000.0 / n_eng, 800.0 * telem.get("single_engine_thrust_kn", 0.0))
    f1 = max(f1, 600000.0)
    retro = degrees(atan2(-vr, -vh)) if v > 1.0 else 90.0
    # engine count grows with mass (9 would exceed 14.5 g) and never exceeds what the stage has
    n_burn = int(clamp(ceil(A_BURN * m / f1), min(3, n_eng), min(5, n_eng)))
    n_lim = int(clamp(ceil(A_LIM * m / f1), min(2, n_eng), min(5, n_eng)))
    a_burn = n_burn * f1 / m

    if ph == 0:
        # flat-ground ballistic estimate; the centrifugal term makes the fall a little longer
        g_eff = max(1.0, g - vt * vt / telem["r_m"])
        t_fall = (vr + sqrt(vr * vr + 2.0 * g_eff * max(alt, 0.0))) / g_eff
        if telem["downrange_m"] + vh * t_fall > DR_MAX and fuel > RESERVE and alt > 45000.0:
            return {"throttle": 1.0, "active_engines": n_burn, "pitch_deg": retro}
        ph = 1

    if ph == 1:
        if vr < 0.0 and alt < H_LAND:
            ph = 3
        elif vr < 0.0 and v > V_ENTRY:
            t_b = (v - V_ENTRY) / max(1.0, a_burn - g)
            drop = -vr * t_b * 0.5 * (1.0 + V_ENTRY / v) - vr * 1.5
            if alt <= H_ENTRY + drop:
                ph = 2
        elif vr < 0.0 and alt <= H_ENTRY:
            ph = 3

    if ph == 2:
        if v <= V_ENTRY or fuel <= RESERVE:
            ph = 3
        else:
            mem["ph"] = ph
            return {"throttle": 1.0, "active_engines": n_burn, "pitch_deg": retro}

    if ph == 3:
        if alt < H_LAND and vr < 0.0:
            ph = 4
        else:
            mem["ph"] = ph
            h_scale = 7560.0 if alt > 12000.0 else 8736.0
            q_pred = q * exp(clamp(-vr * Q_LOOK / h_scale, -3.0, 3.0))
            if q_pred > Q_SOFT and fuel > RESERVE:
                return {"throttle": 1.0, "active_engines": n_lim, "pitch_deg": retro}
            return {"throttle": 0.0, "pitch_deg": retro}

    if ph == 4:
        mem["ph"] = ph
        h = alt - H_TD
        a_hi = clamp(0.7 * (3.0 * f1 / m - g), A_LOW, A_HI)
        v_sw = sqrt(V_TD * V_TD + 2.0 * A_LOW * H_SW)
        if h <= 0.0:
            v_ref = V_TD
            a_ff = 0.0
        elif h <= H_SW:
            v_ref = sqrt(V_TD * V_TD + 2.0 * A_LOW * h)
            a_ff = A_LOW
        else:
            v_ref = sqrt(v_sw * v_sw + 2.0 * a_hi * (h - H_SW))
            a_ff = a_hi
        # feed-forward = the deceleration the profile needs at the current speed (zero when not descending)
        a_r = g + a_ff * clamp(-vr / v_ref, 0.0, 1.5) + KP * (-v_ref - vr)
        # Hover guard. If the thrust the script assumes is off (say the telemetry gave a per-engine figure 20% low),
        # this law can settle into a hover above the pad and burn the tank dry. A healthy descent is never slower
        # than 0.5 m/s above H_TD, so after 2 s of that the commanded thrust is scaled down, 7% a step, and the
        # scale is kept for the rest of the landing.
        if h > 0.0 and vr > -0.5:
            mem["hov"] = mem.get("hov", 0) + 1
            if mem["hov"] > 4:
                mem["ks"] = max(0.5, mem.get("ks", 1.0) * 0.93)
        else:
            mem["hov"] = 0
        a_r = a_r * mem.get("ks", 1.0)
        if a_r < 0.32 * f1 / m:
            if h > 30.0:
                return {"throttle": 0.0, "pitch_deg": retro}     # slower than the profile: fall back onto it
            a_r = 0.32 * f1 / m
        a_t = clamp(-0.4 * vh, -0.6 * a_r, 0.6 * a_r)
        f_need = m * hypot(a_r, a_t)
        n = int(clamp(ceil(f_need / f1), 1, min(3, n_eng)))
        thr = clamp(f_need / (n * f1), 0.32, 1.0)
        return {"throttle": thr, "active_engines": n, "pitch_deg": degrees(atan2(a_r, a_t))}

    mem["ph"] = ph
    return {"throttle": 0.0, "pitch_deg": retro}
