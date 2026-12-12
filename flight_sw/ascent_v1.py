import math

# Ascent controller for the Starter Lifter Mk-I (starting point from the event cookbook; tune on the local sim).
# VM notes: clamp() is a VM builtin; no `is`, no try/lambda/class, no tuples (live VM rejects them).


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


def compute_apsides(telem):
    r = telem["r_m"]
    r_body = telem.get("body_radius_m", 6371000.0)
    mu = body_mu(telem)
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    energy = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    disc = 1.0 + (2.0 * energy * h * h) / (mu * mu)
    ecc = sqrt(disc) if disc > 0.0 else 0.0
    if energy >= -1e-6:
        return [1000000000000.0, r - r_body, ecc]
    sma = -mu / (2.0 * energy)
    return [sma * (1.0 + ecc) - r_body, sma * (1.0 - ecc) - r_body, ecc]


def step(telem, mem):
    alt = telem["alt_m"]
    q = telem["dyn_pressure_pa"]
    max_q = telem["max_q_limit_pa"]
    orb = compute_apsides(telem)
    apo = orb[0]
    peri = orb[1]
    ecc = orb[2]

    # Explicit engine cutoff (SECO) once in a valid orbit. Server minimum: peri >= 145 km, e < 0.22.
    if peri >= 152000.0 and ecc < 0.20:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    # Stage separation, keeping ~28 t in Stage 1 for a landing attempt
    stage_sep = telem["stage_idx"] == 0 and telem["stage_fuel_t"] <= 28.0

    # Drop the fairing only above the sensible atmosphere
    jettison = telem["fairing_attached"] and alt > 95000.0 and q < 50.0

    if alt < 2000.0:
        pitch = 88.0
    elif alt < 55000.0:
        frac = (alt - 2000.0) / 53000.0
        pitch = 88.0 - 66.0 * (frac ** 0.72)
    else:
        pitch = clamp(18.0 - 0.025 * telem["v_radial_ms"], -6.0, 22.0)

    throttle = 0.65 if q > 0.72 * max_q else 1.0
    return {"throttle": throttle, "pitch_deg": pitch, "stage_sep": stage_sep, "fairing_jettison": jettison}
