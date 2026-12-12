# Copy of origin/ground-segment:ground/flight/ascent_v1.py (Dev 1), the script flown on the two stand runs in
# issue #30. Kept here only to check the sim against those runs; it is not flight software for this repo.
# Starter Lifter Mk-I ascent guidance  (Space Race onboard VM, Python subset)
# Must stay inside the VM grammar: no `is`, no try/lambda/class, no //= %= **=.
# Strategy: vertical rise -> pitch kick -> air-relative gravity turn on S1 with
# max-Q throttling -> S2 closed-loop "hold climb rate, build horizontal speed"
# guidance -> explicit SECO once periapsis is safely above the atmosphere.

def step(telem, mem):
    mu = telem["body_mu_m3_s2"]
    R = telem["body_radius_m"]
    r = telem["r_m"]
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    q = telem.get("dyn_pressure_pa", 0.0)
    qlim = telem.get("max_q_limit_pa", 52000.0)
    stage = telem.get("stage_idx", 0)
    fuel = telem.get("stage_fuel_t", 0.0)
    mass = telem["mass_t"]
    fmax = telem.get("max_thrust_kn", 0.0)
    g = mu / (r * r)

    # ---- onboard vis-viva orbital elements ----
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    ecc = sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (mu * mu)))
    apo = 1.0e12
    peri = -R
    if en < 0.0:
        a = -mu / (2.0 * en)
        apo = a * (1.0 + ecc) - R
        peri = a * (1.0 - ecc) - R

    tgt = mem.get("tgt_alt", 0.0)
    if tgt == 0.0:
        tgt = max(telem.get("target_alt_m", 0.0), 145000.0)
        mem["tgt_alt"] = tgt
    peri_goal = 175000.0
    hold_alt = 205000.0

    if mem.get("seco", False):
        return {"throttle": 0.0, "pitch_deg": 0.0}

    cmd = {"throttle": 1.0, "pitch_deg": 90.0}

    # ---- SECO: inside a valid orbit with margin ----
    if peri >= peri_goal and ecc < 0.2 and apo < 3.5 * tgt:
        mem["seco"] = True
        return {"throttle": 0.0, "pitch_deg": 0.0}

    if stage == 0:
        # air-relative flight path angle
        vrot = telem.get("rot_vel_ms", 0.0)
        vat = vt - vrot * (r / R) - telem.get("wind_shear_ms", 0.0) * 0.0
        vair = sqrt(vr * vr + vat * vat)
        fpa = 90.0
        if vair > 15.0:
            fpa = degrees(atan2(vr, vat))
        if vair < 60.0:
            pitch = 90.0
        elif vair < 160.0:
            # gentle pitch kick
            pitch = min(fpa, 90.0 - 6.0 * (vair - 60.0) / 100.0)
        else:
            pitch = fpa - 0.6
        pitch = clamp(pitch, 2.0, 90.0)
        thr = 1.0
        # max-Q / g-load management
        if q > 0.80 * qlim:
            thr = clamp(1.0 - (q - 0.80 * qlim) / (0.10 * qlim), 0.32, 1.0)
        gl = telem.get("g_load", 0.0)
        if gl > 5.5:
            thr = clamp(thr * 5.5 / gl, 0.32, 1.0)
        cmd["throttle"] = thr
        cmd["pitch_deg"] = pitch
        if fuel <= mem.get("s1_reserve", 0.15):
            cmd["stage_sep"] = True
            cmd["throttle"] = 0.0
        return cmd

    # ---- Stage 2 closed-loop guidance ----
    if alt > 112000.0 and telem.get("fairing_attached", False):
        cmd["fairing_jettison"] = True
    acc = 0.0
    if mass > 0.0:
        acc = fmax / mass  # kN / t = m/s^2
    if acc < 0.1:
        acc = 0.1
    # desired climb rate tapers to zero at hold altitude
    vr_des = clamp((hold_alt - alt) / 60.0, -60.0, 250.0)
    if peri > 120000.0:
        vr_des = clamp((hold_alt - alt) / 120.0, -40.0, 40.0)
    ar_need = g - vt * vt / r + 0.08 * (vr_des - vr)
    s = clamp(ar_need / acc, -0.8, 0.95)
    pitch = degrees(asin(s))
    if alt < 100000.0 and q > 2000.0:
        # still in the air: don't fight the flow too hard
        vrot = telem.get("rot_vel_ms", 0.0)
        vat = vt - vrot * (r / R)
        fpa = degrees(atan2(vr, vat))
        pitch = clamp(pitch, fpa - 8.0, fpa + 8.0)
    cmd["pitch_deg"] = clamp(pitch, -60.0, 85.0)
    thr = 1.0
    # fine throttle near cut-off so we don't overshoot apoapsis wildly
    if peri > peri_goal - 40000.0:
        thr = 0.5
    cmd["throttle"] = thr
    return cmd
