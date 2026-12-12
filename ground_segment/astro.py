"""Launch-direction (azimuth) scanner, J2000 Kepler propagation and the catalog ephemeris (Dev 4).

Ephemeris facts, verified against /v1/catalog `state_vector.pos_km`:
* The server publishes pos_km = [x, z, -y] of ecliptic J2000 (x, y, z). Sun-parented nodes reproduce to < 1 km.
* Catalog `orbital_elements` use keys a / e / inc_deg / lon_asc_node_deg / arg_periapsis_deg / mean_anomaly_0_deg /
  period_hours / parent; `a` is in AU when parent == "sun", km otherwise.
* Hidden parent frames (not published as elements):
    moon      geocentric a=384400 km, e=0.0549, i=5.145, Om=125.08, w=318.15, M0=135.27, P=655.728 h  (exact)
    earth_moon_l4/l5   Moon vector rotated +/-60 deg about the lunar orbit normal                     (exact)
    earth_moon_l1/l2   Moon vector scaled by a/384400                              (~50 km / ~4,000 km)
    sun_earth_l1/l2    Earth vector scaled by (1 -/+ 1.5e6 km / r)                             (~16,000 km)
    earth, jupiter     standard heliocentric elements with M0 fitted per catalog pull   (~1,000 / 44,000 km)
* Earth surface spaceports use an undocumented rotation phase; launches use azimuth, so they are not modelled.

Check:  .venv/bin/python -c "from ground_segment.astro import evaluate_earth_azimuth as f; print(f(28.57, 35.0, 120.0, 51.64))"
Expected: (45.0, 288.83, 3.95)
"""
from __future__ import annotations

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


def _norm_elements(elem: dict) -> dict:
    """Accept both the cookbook keys (semi_major_axis_km, eccentricity, ...) and the live catalog keys
    (a, e, inc_deg, mean_anomaly_0_deg, period_hours, parent; a in AU when parent == "sun")."""
    if "semi_major_axis_km" in elem:
        return {"a_km": elem["semi_major_axis_km"], "e": elem["eccentricity"], "inc": elem["inclination_deg"],
                "raan": elem["lon_asc_node_deg"], "argp": elem["arg_periapsis_deg"],
                "m0": elem["mean_anomaly_epoch_deg"], "period_h": elem["orbital_period_hours"],
                "parent": elem.get("parent", "earth"), "lat": None, "lon": None}
    parent = elem.get("parent") or "sun"
    a = float(elem["a"])
    return {"a_km": a * AU_KM if parent == "sun" else a, "e": float(elem.get("e") or 0.0),
            "inc": float(elem.get("inc_deg") or 0.0), "raan": float(elem.get("lon_asc_node_deg") or 0.0),
            "argp": float(elem.get("arg_periapsis_deg") or 0.0), "m0": float(elem.get("mean_anomaly_0_deg") or 0.0),
            "period_h": float(elem.get("period_hours") or 0.0), "parent": parent,
            "lat": elem.get("lat_deg"), "lon": elem.get("lon_deg")}


def kepler_state(elem: dict, t_hours: float) -> tuple[Vec3, Vec3]:
    """Parent-frame ecliptic J2000 position (km) and velocity (km/s). Either element schema."""
    el = _norm_elements(elem)
    a, ecc = el["a_km"], el["e"]
    if el["period_h"] <= 0.0:  # surface site on a non-rotating parent: fixed offset
        if el["lat"] is None:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        la, lo = math.radians(el["lat"]), math.radians(el["lon"] or 0.0)
        return (a * math.cos(la) * math.cos(lo), a * math.cos(la) * math.sin(lo), a * math.sin(la)), (0.0, 0.0, 0.0)
    n = math.tau / el["period_h"]  # rad/hour
    e_anom = solve_kepler_e(math.radians(el["m0"]) + n * t_hours, ecc, iters=50)
    cE, sE = math.cos(e_anom), math.sin(e_anom)
    q = math.sqrt(max(0.0, 1.0 - ecc * ecc))
    x_p, y_p = a * (cE - ecc), a * q * sE
    edot = (n / 3600.0) / (1.0 - ecc * cE)
    vx_p, vy_p = -a * sE * edot, a * q * cE * edot
    inc, raan, argp = math.radians(el["inc"]), math.radians(el["raan"]), math.radians(el["argp"])
    cO, sO, cw, sw, ci, si = math.cos(raan), math.sin(raan), math.cos(argp), math.sin(argp), math.cos(inc), math.sin(inc)
    r11, r12 = cO * cw - sO * sw * ci, -cO * sw - sO * cw * ci
    r21, r22 = sO * cw + cO * sw * ci, -sO * sw + cO * cw * ci
    r31, r32 = sw * si, cw * si
    return ((r11 * x_p + r12 * y_p, r21 * x_p + r22 * y_p, r31 * x_p + r32 * y_p),
            (r11 * vx_p + r12 * vy_p, r21 * vx_p + r22 * vy_p, r31 * vx_p + r32 * vy_p))


def kepler_position_km(elem: dict, tick: int) -> tuple[float, float, float]:
    """3D J2000 parent-frame position (km) of a catalog node at a given tick. Either element schema."""
    return kepler_state(elem, tick * SIM_HOURS_PER_TICK)[0]


# --------------------------------------------------------------------------- vectors / frames
Vec3 = tuple[float, float, float]


def _add(a: Vec3, b: Vec3) -> Vec3: return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def _sub(a: Vec3, b: Vec3) -> Vec3: return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _scale(a: Vec3, k: float) -> Vec3: return (a[0] * k, a[1] * k, a[2] * k)
def _dot(a: Vec3, b: Vec3) -> float: return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def _cross(a: Vec3, b: Vec3) -> Vec3: return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
def norm(a: Vec3) -> float: return math.sqrt(_dot(a, a))


def _rotate_about(v: Vec3, k: Vec3, ang: float) -> Vec3:
    c, s = math.cos(ang), math.sin(ang)
    kxv, kd = _cross(k, v), _dot(k, v)
    return (v[0] * c + kxv[0] * s + k[0] * kd * (1 - c), v[1] * c + kxv[1] * s + k[1] * kd * (1 - c),
            v[2] * c + kxv[2] * s + k[2] * kd * (1 - c))


def from_server_frame(pos_km) -> Vec3:
    """Catalog state_vector.pos_km ([x, z, -y]) -> ecliptic (x, y, z)."""
    return (pos_km[0], -pos_km[2], pos_km[1])


def to_server_frame(v: Vec3) -> Vec3:
    return (v[0], v[2], -v[1])


# --------------------------------------------------------------------------- ephemeris
AU_KM = 149_597_870.7
MU_KM3 = {"sun": 1.32712440018e11, "earth": 398_600.4418, "moon": 4_904.8695, "mars": 42_828.37,
          "jupiter": 126_686_534.0}
SHELL_A_KM = {"leo_equatorial": 6778.0, "leo_return": 6778.0, "leo_freeflyer": 6938.0, "sso_polar": 6998.0,
              "meo_ring": 26578.0, "geo_ring": 42164.0}
# Airless/atmospheric body table subset used by planners: (R km, g0, parking alt km)
BODY_R_G_PARK = {"earth": (6371.0, 9.80665, 220), "moon": (1737.4, 1.625, 100), "mars": (3389.5, 3.721, 250),
                 "venus": (6051.8, 8.870, 300), "mercury": (2439.7, 3.700, 150), "belt_ceres": (469.7, 0.284, 50),
                 "belt_psyche": (111.0, 0.124, 25), "jupiter_io": (1821.6, 1.796, 100),
                 "jupiter_europa": (1560.8, 1.315, 100), "jupiter_ganymede": (2634.1, 1.428, 120),
                 "jupiter_callisto": (2410.3, 1.235, 120)}

MOON_GEO = {"a": 384_400.0, "e": 0.0549, "inc_deg": 5.145, "lon_asc_node_deg": 125.08, "arg_periapsis_deg": 318.15,
            "mean_anomaly_0_deg": 135.27, "period_hours": 655.728, "parent": "earth"}
EARTH_HELIO = {"a": 1.0, "e": 0.0167086, "inc_deg": 0.0, "lon_asc_node_deg": 0.0, "arg_periapsis_deg": 102.9372,
               "mean_anomaly_0_deg": 0.0, "period_hours": 8766.0, "parent": "sun"}
JUPITER_HELIO = {"a": 5.2026, "e": 0.0484, "inc_deg": 1.303, "lon_asc_node_deg": 100.464, "arg_periapsis_deg": 273.867,
                 "mean_anomaly_0_deg": 0.0, "period_hours": 103_982.0, "parent": "sun"}
SE_L_OFFSET_KM = 1.5e6


class Ephemeris:
    """Heliocentric ecliptic states for every catalog node. Build from a fresh /v1/catalog pull:
    `eph = Ephemeris(catalog)`; `eph.state(node_id, tick)` -> (pos km, vel km/s)."""

    def __init__(self, catalog: dict, calibrate: bool = True):
        self.nodes = {n["id"]: n for n in catalog["nodes"]}
        self.earth, self.jupiter, self.moon = dict(EARTH_HELIO), dict(JUPITER_HELIO), dict(MOON_GEO)
        self.fit: dict = {}
        if calibrate:
            self.calibrate(catalog)

    def elements(self, node_id: str) -> dict | None:
        return self.nodes[node_id].get("orbital_elements")

    def parent_state(self, parent: str, t_h: float) -> tuple[Vec3, Vec3]:
        if parent == "sun":
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        if parent == "earth":
            return kepler_state(self.earth, t_h)
        if parent == "jupiter":
            return kepler_state(self.jupiter, t_h)
        if parent == "mars" and "mars" in self.nodes:
            return kepler_state(self.elements("mars"), t_h)
        (er, ev), (mr, mv) = kepler_state(self.earth, t_h), kepler_state(self.moon, t_h)
        if parent == "moon":
            return _add(er, mr), _add(ev, mv)
        if parent.startswith("earth_moon_l"):
            k = parent[-1]
            if k in "45":
                h = _cross(mr, mv)
                h = _scale(h, 1.0 / norm(h))
                ang = math.radians(60.0 if k == "4" else -60.0)
                return _add(er, _rotate_about(mr, h, ang)), _add(ev, _rotate_about(mv, h, ang))
            f = (326_400.0 if k == "1" else 448_900.0) / 384_400.0
            return _add(er, _scale(mr, f)), _add(ev, _scale(mv, f))
        if parent.startswith("sun_earth_l"):
            f = 1 - SE_L_OFFSET_KM / norm(er) if parent.endswith("1") else 1 + SE_L_OFFSET_KM / norm(er)
            return _scale(er, f), _scale(ev, f)
        if parent in self.nodes:
            return self.helio_state(parent, t_h)
        raise KeyError(f"unknown parent frame {parent}")

    def helio_state(self, node_id: str, t_h: float) -> tuple[Vec3, Vec3]:
        el = self.elements(node_id)
        if el is None:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        parent = el.get("parent") or "sun"
        if parent == "sun":
            return kepler_state(el, t_h)
        if parent == node_id:  # body surface node whose parent is itself
            return self.parent_state(node_id, t_h)
        pr, pv = self.parent_state(parent, t_h)
        if parent.startswith(("earth_moon_l", "sun_earth_l")):
            return pr, pv  # node sits on the libration point (halo ignored)
        lr, lv = kepler_state(el, t_h)
        return _add(pr, lr), _add(pv, lv)

    def state(self, node_id: str, tick: float) -> tuple[Vec3, Vec3]:
        return self.helio_state(node_id, tick * SIM_HOURS_PER_TICK)

    def central_body(self, node_id: str) -> str:
        el = self.elements(node_id) or {}
        p = el.get("parent") or "sun"
        if p.startswith(("earth_moon_l", "sun_earth_l")):
            return "earth"
        return node_id if p == node_id else p

    def calibrate(self, catalog: dict) -> dict:
        """Fit M0 of the hidden Earth and Jupiter orbits to the catalog snapshot's state vectors."""
        t_h = float(catalog.get("sim_hours") or catalog["tick"] * SIM_HOURS_PER_TICK)
        for nid, body in (("leo_return", "earth"), ("jupiter_orbit", "jupiter")):
            n = self.nodes.get(nid)
            if not n or not n.get("state_vector") or not n.get("orbital_elements"):
                continue
            center = _sub(from_server_frame(n["state_vector"]["pos_km"]), kepler_state(n["orbital_elements"], t_h)[0])
            el = self.earth if body == "earth" else self.jupiter
            m0, err = _fit_m0(el, center, t_h)
            el["mean_anomaly_0_deg"] = m0
            self.fit[body] = {"m0_deg": round(m0, 5), "err_km": round(err, 1)}
        return self.fit

    def residuals_km(self, catalog: dict) -> dict[str, float]:
        """Model vs server state_vector for every node (Earth surface sites are expected to be off)."""
        t_h = float(catalog.get("sim_hours") or catalog["tick"] * SIM_HOURS_PER_TICK)
        out = {}
        for n in catalog["nodes"]:
            if n.get("state_vector") and n.get("orbital_elements"):
                out[n["id"]] = round(norm(_sub(self.helio_state(n["id"], t_h)[0],
                                               from_server_frame(n["state_vector"]["pos_km"]))), 1)
        return out


def _fit_m0(el: dict, target: Vec3, t_h: float) -> tuple[float, float]:
    def err(m0: float) -> float:
        return norm(_sub(kepler_state({**el, "mean_anomaly_0_deg": m0}, t_h)[0], target))

    _, best = min((err(m), m) for m in [i * 0.5 for i in range(720)])
    lo, hi = best - 0.5, best + 0.5
    for _ in range(80):  # golden section
        m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        if err(m1) < err(m2):
            hi = m2
        else:
            lo = m1
    m0 = 0.5 * (lo + hi)
    return m0 % 360.0, err(m0)


# --------------------------------------------------------------------------- dv budgets
G0 = 9.80665
PROPELLANTS = {  # Isp_vac base, tank_mass_frac, lox_frac, fuel commodity
    "kerolox": (342.0, 0.042, 0.720, "rp1"), "methalox": (378.0, 0.048, 0.780, "lch4"),
    "hydrolox": (455.0, 0.075, 0.857, "lh2"), "lh2_ntp": (880.0, 0.115, 0.0, "lh2"),
    "xenon_hall": (2900.0, 0.110, 0.0, "xenon"),
}


def rocket_dv_ms(isp_s: float, m0_t: float, mf_t: float) -> float:
    return isp_s * G0 * math.log(m0_t / mf_t)


def propellant_for_dv_t(isp_s: float, m0_t: float, dv_ms: float) -> float:
    """m_prop = m0 * (1 - exp(-dv / (Isp g0)))."""
    return m0_t * (1.0 - math.exp(-dv_ms / (isp_s * G0)))


def payload_for_dv_t(isp_s: float, dry_t: float, prop_t: float, dv_ms: float) -> float:
    """Largest payload one stage pushes through dv (negative => infeasible)."""
    ratio = math.exp(dv_ms / (isp_s * G0))
    return (dry_t + prop_t - ratio * dry_t) / (ratio - 1.0)


def v_circ_ms(mu_km3: float, r_km: float) -> float:
    return math.sqrt(mu_km3 / r_km) * 1000.0


def oberth_dv_ms(v_inf_ms: float, mu_km3: float, r_p_km: float) -> float:
    """dv = sqrt(v_inf^2 + v_esc^2) - v_circ from a circular parking orbit of radius r_p."""
    vc = v_circ_ms(mu_km3, r_p_km)
    return math.sqrt(v_inf_ms ** 2 + 2.0 * vc ** 2) - vc


def plane_change_dv_ms(v_ms: float, dinc_deg: float) -> float:
    return 2.0 * v_ms * math.sin(math.radians(abs(dinc_deg)) / 2.0)


def hohmann_dv_ms(mu_km3: float, r1_km: float, r2_km: float, dinc_deg: float = 0.0) -> dict:
    """Two-burn Hohmann; the plane change is combined into the burn at the higher radius."""
    v1, v2 = v_circ_ms(mu_km3, r1_km), v_circ_ms(mu_km3, r2_km)
    at = 0.5 * (r1_km + r2_km)
    vp = math.sqrt(mu_km3 * (2 / r1_km - 1 / at)) * 1000.0
    va = math.sqrt(mu_km3 * (2 / r2_km - 1 / at)) * 1000.0
    di = math.radians(dinc_deg)
    if r1_km > r2_km:
        b1, b2 = math.sqrt(v1 ** 2 + vp ** 2 - 2 * v1 * vp * math.cos(di)), abs(v2 - va)
    else:
        b1, b2 = abs(vp - v1), math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(di))
    return {"dv1_ms": b1, "dv2_ms": b2, "dv_total_ms": b1 + b2,
            "tof_hours": math.pi * math.sqrt(at ** 3 / mu_km3) / 3600.0}


def shell_to_shell_dv(from_node: str, to_node: str) -> dict:
    return hohmann_dv_ms(MU_KM3["earth"], SHELL_A_KM[from_node], SHELL_A_KM[to_node],
                         SHELL_INC[to_node] - SHELL_INC[from_node])


def earth_ascent_dv_estimate_ms(alt_km: float, lat_deg: float, az_deg: float, inc_target_deg: float | None = None,
                                losses_ms: float = 1650.0) -> float:
    """ESTIMATE: v_circ + losses - rotational assist + plane change. Calibrate `losses_ms` from our own
    flight_playback.delta_v_expended_ms once we have flown."""
    vc = v_circ_ms(MU_KM3["earth"], 6371.0 + alt_km)
    sin_az = math.sin(math.radians(az_deg))
    v_rot = V_EQ_EARTH * math.cos(math.radians(lat_deg)) * sin_az
    inc = math.degrees(math.acos(max(-1.0, min(1.0, math.cos(math.radians(lat_deg)) * sin_az))))
    dv_plane = plane_change_dv_ms(vc, inc - inc_target_deg) if inc_target_deg is not None else 0.0
    return vc + losses_ms - v_rot + dv_plane


def stage_dry_mass_floor_t(propellant: str, prop_t: float, engine_count: int, thrust_per_engine_kn: float,
                           eps: float = 22.0, reusable: bool = False, vacuum_built: bool = False) -> float:
    """Physical stage dry-mass floor used by design_parametric_vehicle when dry_mass_t is 0."""
    F = engine_count * thrust_per_engine_kn
    if propellant == "lh2_ntp":
        m_eng = 3.2 + F / 95.0
    elif propellant == "xenon_hall":
        m_eng = 0.8 + 0.45 * F
    else:
        m_eng = max(F / 1150.0, 0.08 * engine_count)
    m_reuse = min(4.5, 0.6 + 0.012 * prop_t) if reusable else 0.0
    return max(0.6, prop_t * PROPELLANTS[propellant][1] * (0.82 if vacuum_built else 1.0) + m_eng
               + 0.004 * (eps - 8.0) + m_reuse + 0.45)


def isp_vac_s(propellant: str, eps: float) -> float:
    eps_norm = min(1.0, max(0.0, math.log(eps / 8.0) / math.log(15.0)))
    return PROPELLANTS[propellant][0] * (0.91 + 0.13 * eps_norm)


# --------------------------------------------------------------------------- comms passes
def _angular_diff_deg(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return d if d <= 180.0 else 360.0 - d


def dish_sees(dish_lon_deg: float, tick: int, target_ecliptic_lon_deg: float) -> bool:
    """Ground dish +-118 deg cone, rotating 129.6 deg/tick."""
    return _angular_diff_deg(dish_lon_deg + 129.6 * tick, target_ecliptic_lon_deg) <= 118.0


def pass_fraction(dish_lons_deg: list[float], target_ecliptic_lon_deg: float, start_tick: int = 0,
                  ticks: int = 100) -> float:
    hits = sum(any(dish_sees(lon, t, target_ecliptic_lon_deg) for lon in dish_lons_deg)
               for t in range(start_tick, start_tick + ticks))
    return hits / ticks


def high_gain_bandwidth_kbps(r_au: float, dish_mbps: float = 150.0, relay_boosted: bool = False) -> float:
    bw = (max(25.0, dish_mbps) * 1000.0) / (max(0.015, r_au) ** 2 * 400.0)
    floor = 25_000.0 if r_au <= 0.02 else 80.0
    return min(500_000.0, max(floor, bw * (1.35 if relay_boosted else 1.0)))


def light_lag_ticks(light_time_s: float) -> int:
    return math.ceil(2.0 * light_time_s / 31_104.0)


# --------------------------------------------------------------------------- lifter reach
# Starter Lifter Mk-I as our telemetry reports it (bp_starter_lifter_mk1): S1 reusable methalox, S2 hydrolox.
STARTER_LIFTER_MK1 = {
    "stages": [
        {"name": "Booster-S1", "propellant": "methalox", "prop_t": 410.0, "dry_t": 31.627, "eps": 16.0},
        {"name": "Upper-S2", "propellant": "hydrolox", "prop_t": 110.0, "dry_t": 9.989, "eps": 78.0},
    ],
    "fairing_t": 1.615,
    "cargo_capacity_t": 13.5,
}
PARKING_ALT_KM = 400.0
# ASSUMPTION: S1 burns mostly in atmosphere, so its average Isp is below vacuum (sea-level backpressure loss for
# eps 16 is 16%). 0.95 is a placeholder; calibrate from flight_playback like `losses_ms`.
S1_ISP_AVG_FACTOR = 0.95


def lifter_dv_ms(payload_t: float, lifter: dict = STARTER_LIFTER_MK1, s1_reserve_t: float = 0.0) -> float:
    """Ideal dv of the whole stack carrying `payload_t`. The fairing rides through S1 and is dropped at S2
    ignition (ASSUMPTION). `s1_reserve_t` keeps S1 propellant back, e.g. for booster recovery."""
    s1, s2 = lifter["stages"]
    upper = s2["dry_t"] + s2["prop_t"] + payload_t
    m0 = s1["dry_t"] + s1["prop_t"] + lifter["fairing_t"] + upper
    mf = m0 - (s1["prop_t"] - s1_reserve_t)
    dv1 = rocket_dv_ms(isp_vac_s(s1["propellant"], s1["eps"]) * S1_ISP_AVG_FACTOR, m0, mf)
    dv2 = rocket_dv_ms(isp_vac_s(s2["propellant"], s2["eps"]), upper, s2["dry_t"] + payload_t)
    return dv1 + dv2


def max_payload_t(dv_need_ms: float, lifter: dict = STARTER_LIFTER_MK1, s1_reserve_t: float = 0.0) -> float:
    """Largest payload the lifter carries through `dv_need_ms` (0.0 if even an empty lifter falls short)."""
    if lifter_dv_ms(0.0, lifter, s1_reserve_t) < dv_need_ms:
        return 0.0
    lo, hi = 0.0, 500.0
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if lifter_dv_ms(mid, lifter, s1_reserve_t) >= dv_need_ms else (lo, mid)
    return lo


def dv_to_shell_ms(lat_deg: float, min_az_deg: float, max_az_deg: float, shell: str,
                   losses_ms: float = 1650.0) -> dict:
    """Cheapest dv from a spaceport into an Earth shell.
    * LEO/SSO shells (at or below the 400 km parking orbit, or within 1,000 km of it): direct ascent at the best
      in-corridor azimuth, plane change at the shell's orbital speed.
    * Higher shells (MEO/GEO): the direct formula does not apply (it ignores the climb), so ascend to a 400 km
      parking orbit at the inclination closest to the target, then Hohmann with the plane change at the high burn."""
    a_t = SHELL_A_KM[shell]
    if a_t <= 6371.0 + PARKING_ALT_KM + 1000.0:
        v_t = v_circ_ms(MU_KM3["earth"], a_t)
        az, _, _ = evaluate_earth_azimuth(lat_deg, min_az_deg, max_az_deg, SHELL_INC[shell], v_t)
        return {"shell": shell, "route": "direct", "azimuth_deg": az,
                "dv_ms": earth_ascent_dv_estimate_ms(a_t - 6371.0, lat_deg, az, SHELL_INC[shell], losses_ms)}
    best = None
    lo, hi = min_az_deg, max_az_deg
    for i in range(int((hi - lo) * 2) + 1):  # 0.5 deg scan: trade ascent assist against the later plane change
        az = lo + i * 0.5
        sin_az = math.sin(math.radians(az))
        inc_p = math.degrees(math.acos(max(-1.0, min(1.0, math.cos(math.radians(lat_deg)) * sin_az))))
        up = earth_ascent_dv_estimate_ms(PARKING_ALT_KM, lat_deg, az, None, losses_ms)
        xfer = hohmann_dv_ms(MU_KM3["earth"], 6371.0 + PARKING_ALT_KM, a_t, SHELL_INC[shell] - inc_p)
        total = up + xfer["dv_total_ms"]
        if best is None or total < best["dv_ms"]:
            best = {"shell": shell, "route": f"park {PARKING_ALT_KM:.0f} km @ {inc_p:.1f} deg + Hohmann",
                    "azimuth_deg": round(az, 2), "dv_ms": total, "transfer_dv_ms": xfer["dv_total_ms"],
                    "tof_hours": xfer["tof_hours"]}
    assert best is not None
    return best


def reach_table(lat_deg: float, min_az_deg: float, max_az_deg: float, payload_t: float | None = None,
                lifter: dict = STARTER_LIFTER_MK1, losses_ms: float = 1650.0) -> list[dict]:
    """Per Earth shell: dv needed, the lifter's max payload (capped at cargo capacity) and, if `payload_t` is
    given, whether that payload fits. ESTIMATE: ascent losses and S1 Isp are uncalibrated."""
    rows = []
    for shell in SHELL_A_KM:
        r = dv_to_shell_ms(lat_deg, min_az_deg, max_az_deg, shell, losses_ms)
        cap = min(max_payload_t(r["dv_ms"], lifter), lifter["cargo_capacity_t"])
        r["max_payload_t"] = cap
        if payload_t is not None:
            r["fits"] = cap >= payload_t
        rows.append(r)
    return sorted(rows, key=lambda r: r["dv_ms"])


def _main(argv: list[str] | None = None) -> None:
    """python -m ground_segment.astro reach [SPACEPORT] [--payload T]  (public catalog, $0, no token)."""
    import argparse
    import json
    import os
    import urllib.request
    ap = argparse.ArgumentParser(prog="python -m ground_segment.astro")
    ap.add_argument("cmd", choices=["reach"])
    ap.add_argument("spaceport", nargs="?", default="earth_andoya")
    ap.add_argument("--payload", type=float, default=None, help="payload mass in t, e.g. 11.95 for a Compute Station Mk-I")
    ap.add_argument("--losses", type=float, default=1650.0, help="ascent gravity/drag allowance, m/s")
    a = ap.parse_args(argv)
    base = os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/")
    with urllib.request.urlopen(f"{base}/v1/catalog", timeout=30) as r:
        cat = json.load(r)
    sp = {s["id"]: s for s in cat["earth_spaceports"]}[a.spaceport]
    print(f"{sp['id']} lat {sp['lat_deg']:.2f}, corridor [{sp['min_azimuth_deg']}, {sp['max_azimuth_deg']}] deg; "
          f"Starter Lifter Mk-I, losses {a.losses:.0f} m/s (ESTIMATE)")
    for r in reach_table(sp["lat_deg"], sp["min_azimuth_deg"], sp["max_azimuth_deg"], a.payload, losses_ms=a.losses):
        fit = "" if a.payload is None else ("  fits" if r["fits"] else "  TOO HEAVY")
        print(f"  {r['shell']:15s} dv {r['dv_ms']:7.0f} m/s  max payload {r['max_payload_t']:5.2f} t  "
              f"az {r['azimuth_deg']:7.2f}  {r['route']}{fit}")


if __name__ == "__main__":
    _main()
