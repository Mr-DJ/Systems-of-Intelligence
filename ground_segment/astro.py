"""Launch-direction (azimuth) scanner and J2000 Kepler propagation, from the event cookbook (astrodynamics-workbench).

Check:  .venv/bin/python -c "from ground_segment.astro import evaluate_earth_azimuth as f; print(f(28.57, 35.0, 120.0, 51.64))"
Expected: (45.0, 288.83, 3.95)
"""
import math

V_EQ_EARTH = 465.1  # m/s, equatorial surface rotation speed
SIM_HOURS_PER_TICK = 8.64

# Target inclinations of the six Earth shells (deg)
SHELL_INC = {"leo_equatorial": 2.5, "leo_return": 51.64, "leo_freeflyer": 28.5,
             "sso_polar": 97.6, "meo_ring": 55.0, "geo_ring": 0.2}


def evaluate_earth_azimuth(lat_deg: float, min_az_deg: float, max_az_deg: float,
                           target_inc_deg: float, target_v_orb_ms: float = 7668.0) -> tuple[float, float, float]:
    """Scan the spaceport corridor; return (best_az_deg, v_rot_ms, dv_plane_ms)."""
    lat = math.radians(lat_deg)
    best = None
    steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
    for i in range(steps + 1):
        az_deg = min_az_deg + (max_az_deg - min_az_deg) * (i / steps)
        sin_az = math.sin(math.radians(az_deg))
        inc = math.degrees(math.acos(max(-1.0, min(1.0, math.cos(lat) * sin_az))))
        dv_plane = 2.0 * target_v_orb_ms * math.sin(math.radians(abs(inc - target_inc_deg)) / 2.0)
        v_rot = V_EQ_EARTH * math.cos(lat) * sin_az
        cost = dv_plane - v_rot
        if best is None or cost < best[0]:
            best = (cost, az_deg, v_rot, dv_plane)
    assert best is not None
    return round(best[1], 3), round(best[2], 2), round(best[3], 2)


def solve_kepler_e(mean_anom_rad: float, ecc: float, iters: int = 12) -> float:
    m = math.remainder(mean_anom_rad, math.tau)
    e_anom = m if ecc < 0.8 else math.pi
    for _ in range(iters):
        delta = (e_anom - ecc * math.sin(e_anom) - m) / (1.0 - ecc * math.cos(e_anom))
        e_anom -= delta
        if abs(delta) < 1e-12:
            break
    return e_anom


def kepler_position_km(elem: dict, tick: int) -> tuple[float, float, float]:
    """3D J2000 parent-frame position (km) of a catalog node at a given tick."""
    t_hours = tick * SIM_HOURS_PER_TICK
    a, ecc = elem["semi_major_axis_km"], elem["eccentricity"]
    m = math.radians(elem["mean_anomaly_epoch_deg"]) + math.tau * (t_hours / elem["orbital_period_hours"])
    e_anom = solve_kepler_e(m, ecc)
    x_p = a * (math.cos(e_anom) - ecc)
    y_p = a * math.sqrt(max(0.0, 1.0 - ecc * ecc)) * math.sin(e_anom)
    inc, raan, argp = (math.radians(elem[k]) for k in ("inclination_deg", "lon_asc_node_deg", "arg_periapsis_deg"))
    cO, sO, cw, sw, ci, si = math.cos(raan), math.sin(raan), math.cos(argp), math.sin(argp), math.cos(inc), math.sin(inc)
    x = (cO * cw - sO * sw * ci) * x_p + (-cO * sw - sO * cw * ci) * y_p
    y = (sO * cw + cO * sw * ci) * x_p + (-sO * sw + cO * cw * ci) * y_p
    z = (sw * si) * x_p + (cw * si) * y_p
    return (x, y, z)
