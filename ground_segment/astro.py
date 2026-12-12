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


# --------------------------------------------------------------------------- lifter reach (calibrated)
# Starter Lifter Mk-I as our telemetry reports it (bp_starter_lifter_mk1): S1 reusable methalox, S2 hydrolox.
# thrust_kn is the stage total (S1 9 x 890 kN, S2 2 x 580 kN; tools/sim_preflight.py KNOWN_FACTS).
# bus_t is what the measured SECO stack weighs beyond the S2 dry mass: 14.21 t - 9.989 t (see MK1_SECO_DRY_T).
STARTER_LIFTER_MK1 = {
    "stages": [
        {"name": "Booster-S1", "propellant": "methalox", "prop_t": 410.0, "dry_t": 31.627, "eps": 16.0,
         "thrust_kn": 8010.0},
        {"name": "Upper-S2", "propellant": "hydrolox", "prop_t": 110.0, "dry_t": 9.989, "eps": 78.0,
         "thrust_kn": 1160.0},
    ],
    "fairing_t": 1.615,
    "bus_t": 4.221,
    "cargo_capacity_t": 13.5,
}

# Calibration data: two server-measured HITL flight-stand runs, GitHub issue #30 on Mr-DJ/Systems-of-Intelligence
# (Dev 1 comment). earth_andoya, azimuth -20 deg, flight_sw/ascent_v2.py, SECO at ~200 km circular
# (199 x 205 km and 196 x 206 km).
STAND_RUNS = ((0.0, 18.63), (12.5, 7.34))  # (payload t, S2 propellant left at SECO t)
STAND_LAT_DEG, STAND_AZ_DEG, STAND_ALT_KM = 69.294, -20.0, 200.0
# S2 + bus dry stack at SECO: 32.83 - 18.63 = 14.20 t (run 1), 34.05 - 7.34 - 12.5 = 14.21 t (run 2).
MK1_SECO_DRY_T = 14.21
# ascent_v2 separates S1 at stage_fuel_t <= 28 t (booster-landing reserve), so the stand runs burned 382 t of S1.
S1_RESERVE_T = 28.0
# S1 average Isp = Isp_vac * eta_p. eta_p is the rules' nozzle backpressure (/docs/physics 4.2,
# loss = p_amb/101325 * (0.045 + 0.0072 * eps)); its time average over ascent_v2's S1 burn in the local RK4 sim
# (tools/sim_ascent.py, az -20, 0 t and 12.5 t) is 0.942 and 0.939. Taken from the rules, not fitted.
S1_ISP_AVG_FACTOR = 0.94
# Ascent dv need = v_circ(200 km) - v_rot(lat, az) + ASCENT_LOSS_BASE_MS + S2_GRAVITY_LOSS_MS2 * t_S2burn.
# A constant loss cannot fit both runs: the 12.5 t run burned 11.3 t more S2 propellant, i.e. 272 m/s more S2 dv,
# while its S1 dv is only 143 m/s lower, so a constant-loss fit needs S1_ISP_AVG_FACTOR = 1.79 (unphysical).
# The extra need is gravity loss during the longer S2 burn (S2 T/W is below 1 at ignition), so the second
# parameter is a loss rate per second of S2 burn. Both are fitted exactly to STAND_RUNS by fit_ascent_losses().
# Only az -20 from Andoya was measured: other azimuths/sites move the need by v_rot alone, and payloads outside
# 0..12.5 t are extrapolations.
ASCENT_LOSS_BASE_MS = 839.58
S2_GRAVITY_LOSS_MS2 = 2.9091

# Earth shell planes (inc_deg, lon_asc_node_deg) from /v1/catalog orbital_elements (static, tick ~1780).
# Orbit-to-orbit launch_transit is a 3D patched-conic Lambert between the two nodes' states, so the plane change
# it charges is the angle between the orbit normals (inclination AND node), not just the inclination difference.
SHELL_PLANE = {"leo_equatorial": (2.5, 18.0), "leo_return": (51.64, 112.0), "leo_freeflyer": (28.5, 148.0),
               "sso_polar": (97.6, 78.0), "meo_ring": (55.0, 45.0), "geo_ring": (0.2, 0.0)}
# /docs/actions launch_transit: Earth surface launches go to LEO/SSO nodes only; MEO/GEO need a second,
# orbit-to-orbit leg from one of these.
LAUNCH_SHELLS = ("leo_equatorial", "leo_return", "leo_freeflyer", "sso_polar")


def v_rot_ms(lat_deg: float, az_deg: float) -> float:
    """Surface rotational assist (/docs/physics 2): 465.1 * cos(lat) * sin(az)."""
    return V_EQ_EARTH * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))


def achieved_inc_deg(lat_deg: float, az_deg: float) -> float:
    """Direct-ascent inclination (/docs/physics 2): cos(inc) = cos(lat) * sin(az)."""
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def plane_angle_deg(inc1_deg: float, raan1_deg: float, inc2_deg: float, raan2_deg: float) -> float:
    """Angle between two orbit planes: cos(t) = cos i1 cos i2 + sin i1 sin i2 cos(dOmega)."""
    i1, i2, dn = math.radians(inc1_deg), math.radians(inc2_deg), math.radians(raan2_deg - raan1_deg)
    c = math.cos(i1) * math.cos(i2) + math.sin(i1) * math.sin(i2) * math.cos(dn)
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def raise_dv_ms(from_alt_km: float, to_alt_km: float) -> float:
    """Coplanar Hohmann between two circular Earth orbits; negative when lowering (approximates the saving of a
    lower insertion)."""
    if to_alt_km == from_alt_km:
        return 0.0
    dv = hohmann_dv_ms(MU_KM3["earth"], 6371.0 + from_alt_km, 6371.0 + to_alt_km)["dv_total_ms"]
    return dv if to_alt_km > from_alt_km else -dv


def _s1_dv_ms(payload_t: float, lifter: dict, s1_reserve_t: float) -> float:
    """S1 dv; the fairing rides through S1 (ascent_v2 drops it ~15 s into the S2 burn, modelled as at S2 ignition)."""
    s1, s2 = lifter["stages"]
    upper = s2["dry_t"] + lifter["bus_t"] + s2["prop_t"] + payload_t + lifter["fairing_t"]
    m0 = s1["dry_t"] + s1["prop_t"] + upper
    isp = isp_vac_s(s1["propellant"], s1["eps"]) * S1_ISP_AVG_FACTOR
    return rocket_dv_ms(isp, m0, m0 - (s1["prop_t"] - s1_reserve_t))


def _s2_burn_dv_s(payload_t: float, used_t: float, lifter: dict) -> tuple[float, float]:
    """(ideal dv, burn time s) of S2 burning `used_t` at full vacuum thrust."""
    s2 = lifter["stages"][1]
    isp = isp_vac_s(s2["propellant"], s2["eps"])
    m0 = s2["dry_t"] + lifter["bus_t"] + s2["prop_t"] + payload_t
    return rocket_dv_ms(isp, m0, m0 - used_t), used_t * isp * G0 / s2["thrust_kn"]


def fit_ascent_losses(runs=STAND_RUNS, lifter: dict = STARTER_LIFTER_MK1, s1_reserve_t: float = S1_RESERVE_T,
                      lat_deg: float = STAND_LAT_DEG, az_deg: float = STAND_AZ_DEG,
                      alt_km: float = STAND_ALT_KM) -> tuple[float, float]:
    """Solve (ASCENT_LOSS_BASE_MS, S2_GRAVITY_LOSS_MS2) exactly from two stand runs (payload t, S2 prop left t)."""
    (p1, l1), (p2, l2) = runs
    s2_prop = lifter["stages"][1]["prop_t"]
    base = v_circ_ms(MU_KM3["earth"], 6371.0 + alt_km) - v_rot_ms(lat_deg, az_deg)
    rows = []
    for p, left in ((p1, l1), (p2, l2)):
        dv2, t2 = _s2_burn_dv_s(p, s2_prop - left, lifter)
        rows.append((_s1_dv_ms(p, lifter, s1_reserve_t) + dv2 - base, t2))
    (y1, t1), (y2, t2) = rows
    k = (y2 - y1) / (t2 - t1)
    return y1 - k * t1, k


def _ascent_to_stand_orbit(payload_t: float, lat_deg: float, az_deg: float, lifter: dict,
                           s1_reserve_t: float) -> tuple[float, float]:
    """(S2 propellant left t, dv still missing m/s) at SECO in the STAND_ALT_KM orbit, calibrated model."""
    s2_prop = lifter["stages"][1]["prop_t"]
    base = (v_circ_ms(MU_KM3["earth"], 6371.0 + STAND_ALT_KM) - v_rot_ms(lat_deg, az_deg) + ASCENT_LOSS_BASE_MS
            - _s1_dv_ms(payload_t, lifter, s1_reserve_t))

    def short(used: float) -> float:  # dv still missing after burning `used` t of S2 (decreasing in `used`)
        dv2, t2 = _s2_burn_dv_s(payload_t, used, lifter)
        return base + S2_GRAVITY_LOSS_MS2 * t2 - dv2

    if short(s2_prop) > 0.0:
        return 0.0, short(s2_prop)
    lo, hi = 0.0, s2_prop
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if short(mid) > 0.0 else (lo, mid)
    return s2_prop - hi, 0.0


def s2_prop_left_t(payload_t: float, lat_deg: float = STAND_LAT_DEG, az_deg: float = STAND_AZ_DEG,
                   lifter: dict = STARTER_LIFTER_MK1, s1_reserve_t: float = S1_RESERVE_T) -> float:
    """S2 propellant left at SECO in the ~200 km stand orbit (calibrated); 0.0 if S2 runs dry first."""
    return _ascent_to_stand_orbit(payload_t, lat_deg, az_deg, lifter, s1_reserve_t)[0]


def orbit_dv_left_ms(payload_t: float, parking_alt_km: float = STAND_ALT_KM, lat_deg: float = STAND_LAT_DEG,
                     az_deg: float = STAND_AZ_DEG, lifter: dict = STARTER_LIFTER_MK1,
                     s1_reserve_t: float = S1_RESERVE_T) -> float:
    """Calibrated S2 dv left in a circular `parking_alt_km` orbit carrying `payload_t`. Negative when the lifter
    does not make orbit (minus the dv it is short). The ascent is calibrated at STAND_ALT_KM; another parking
    altitude is charged as a coplanar Hohmann from there."""
    left, missing = _ascent_to_stand_orbit(payload_t, lat_deg, az_deg, lifter, s1_reserve_t)
    if missing > 0.0:
        return -missing - max(0.0, raise_dv_ms(STAND_ALT_KM, parking_alt_km))
    s2 = lifter["stages"][1]
    dry = s2["dry_t"] + lifter["bus_t"] + payload_t
    dv = rocket_dv_ms(isp_vac_s(s2["propellant"], s2["eps"]), dry + left, dry)
    return dv - raise_dv_ms(STAND_ALT_KM, parking_alt_km)


def lifter_dv_ms(payload_t: float, lifter: dict = STARTER_LIFTER_MK1, s1_reserve_t: float = 0.0) -> float:
    """Ideal (loss-free) dv of the whole stack carrying `payload_t`, S1 at its average in-atmosphere Isp."""
    s2 = lifter["stages"][1]
    m0 = s2["dry_t"] + lifter["bus_t"] + s2["prop_t"] + payload_t
    return _s1_dv_ms(payload_t, lifter, s1_reserve_t) + rocket_dv_ms(
        isp_vac_s(s2["propellant"], s2["eps"]), m0, m0 - s2["prop_t"])


def max_payload_t(dv_after_parking_ms: float, parking_alt_km: float = STAND_ALT_KM, lat_deg: float = STAND_LAT_DEG,
                  az_deg: float = STAND_AZ_DEG, lifter: dict = STARTER_LIFTER_MK1,
                  s1_reserve_t: float = S1_RESERVE_T) -> float:
    """Largest payload with `dv_after_parking_ms` left in the parking orbit (0.0 if an empty lifter falls short).
    Not capped at the cargo limit."""
    def ok(p: float) -> bool:
        return orbit_dv_left_ms(p, parking_alt_km, lat_deg, az_deg, lifter, s1_reserve_t) >= dv_after_parking_ms

    if not ok(0.0):
        return 0.0
    lo, hi = 0.0, 100.0
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if ok(mid) else (lo, mid)
    return lo


def launch_leg(lat_deg: float, min_az_deg: float, max_az_deg: float, shell: str,
               parking_alt_km: float = STAND_ALT_KM) -> dict:
    """Earth launch into a LEO/SSO shell. Returns the best in-corridor azimuth and the dv the upper stage spends
    after reaching the parking orbit: Hohmann up to the shell + the rules' plane change at the shell's orbital speed
    (dv_plane = 2 v_orb sin(|inc_achieved - inc_target| / 2)). The azimuth minimises that dv minus the rotational
    assist, because the calibrated ascent turns 1 m/s of assist into ~1 m/s more dv left."""
    alt = SHELL_A_KM[shell] - 6371.0
    v_orb = v_circ_ms(MU_KM3["earth"], SHELL_A_KM[shell])
    best = None
    steps = max(1, int(round((max_az_deg - min_az_deg) * 4)))
    for i in range(steps + 1):
        az = min_az_deg + (max_az_deg - min_az_deg) * i / steps
        inc = achieved_inc_deg(lat_deg, az)
        need = raise_dv_ms(parking_alt_km, alt) + plane_change_dv_ms(v_orb, inc - SHELL_INC[shell])
        cost = need - v_rot_ms(lat_deg, az)
        if best is None or cost < best[0]:
            best = (cost, az, need, inc)
    assert best is not None
    _, az, need, inc = best
    return {"shell": shell, "azimuth_deg": round(az, 2), "inc_achieved_deg": round(inc, 2), "dv_need_ms": need,
            "route": f"launch az {az:.1f} (inc {inc:.1f})"}


def transfer_dv_ms(from_shell: str, to_shell: str, planes: dict = SHELL_PLANE) -> dict:
    """Orbit-to-orbit estimate: Hohmann with the plane change (angle between the two node planes, inclination and
    node) split between the two burns at the cheapest ratio (1 deg steps). The server instead charges the
    ejection + capture burns of its 3D Lambert at the caller's tof; a well-chosen tof costs about this, a poor
    one more."""
    i1, o1 = planes[from_shell]
    i2, o2 = planes[to_shell]
    ang = plane_angle_deg(i1, o1, i2, o2)
    mu, r1, r2 = MU_KM3["earth"], SHELL_A_KM[from_shell], SHELL_A_KM[to_shell]
    v1, v2 = v_circ_ms(mu, r1), v_circ_ms(mu, r2)
    at = 0.5 * (r1 + r2)
    u1 = math.sqrt(mu * (2 / r1 - 1 / at)) * 1000.0  # transfer-orbit speed at r1 and at r2
    u2 = math.sqrt(mu * (2 / r2 - 1 / at)) * 1000.0
    best = None
    for i in range(int(ang) + 2):
        d1 = min(float(i), ang)
        b1 = math.sqrt(max(0.0, v1 ** 2 + u1 ** 2 - 2 * v1 * u1 * math.cos(math.radians(d1))))
        b2 = math.sqrt(max(0.0, u2 ** 2 + v2 ** 2 - 2 * u2 * v2 * math.cos(math.radians(ang - d1))))
        if best is None or b1 + b2 < best[0]:
            best = (b1 + b2, b1, b2, d1)
    assert best is not None
    return {"dv1_ms": best[1], "dv2_ms": best[2], "dv_total_ms": best[0], "plane_angle_deg": ang,
            "plane_at_first_burn_deg": best[3], "tof_hours": math.pi * math.sqrt(at ** 3 / mu) / 3600.0}


def shell_need_ms(lat_deg: float, min_az_deg: float, max_az_deg: float, shell: str,
                  planes: dict = SHELL_PLANE, parking_alt_km: float = STAND_ALT_KM) -> dict:
    """Cheapest post-parking dv into any Earth shell: a direct launch leg (LEO/SSO shells only) or a launch into
    another LEO/SSO shell plus an orbit-to-orbit transfer, whichever is cheaper net of rotational assist."""
    best = None
    if shell in LAUNCH_SHELLS:
        r = launch_leg(lat_deg, min_az_deg, max_az_deg, shell, parking_alt_km)
        best = (r["dv_need_ms"] - v_rot_ms(lat_deg, r["azimuth_deg"]), {**r, "via": None})
    for via in LAUNCH_SHELLS:
        if via == shell:
            continue
        leg = launch_leg(lat_deg, min_az_deg, max_az_deg, via, parking_alt_km)
        x = transfer_dv_ms(via, shell, planes)
        total = leg["dv_need_ms"] + x["dv_total_ms"]
        cost = total - v_rot_ms(lat_deg, leg["azimuth_deg"])
        if best is None or cost < best[0]:
            best = (cost, {"shell": shell, "azimuth_deg": leg["azimuth_deg"], "dv_need_ms": total, "via": via,
                           "inc_achieved_deg": leg["inc_achieved_deg"], "tof_hours": x["tof_hours"],
                           "route": f"{leg['route']} -> {via} -> transfer, plane {x['plane_angle_deg']:.1f} deg"})
    assert best is not None
    return best[1]


def great_circle_km(lat1_deg: float, lon1_deg: float, lat2_deg: float, lon2_deg: float,
                    r_km: float = 6371.0) -> float:
    """Surface great-circle distance (haversine), the length `earth_surface_transfer` charges per tonne-km."""
    p1, p2 = math.radians(lat1_deg), math.radians(lat2_deg)
    dp, dl = p2 - p1, math.radians(lon2_deg - lon1_deg)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r_km * math.asin(min(1.0, math.sqrt(h)))


def shell_collision_risk(catalog: dict) -> dict[str, float]:
    """collision_risk_pct per Earth shell from a /v1/catalog pull."""
    return {n["id"]: float(n["collision_risk_pct"]) for n in catalog.get("nodes", [])
            if n["id"] in SHELL_A_KM and n.get("collision_risk_pct") is not None}


def shell_planes(catalog: dict) -> dict[str, tuple[float, float]]:
    """(inc_deg, lon_asc_node_deg) per Earth shell from a /v1/catalog pull, SHELL_PLANE where missing."""
    out = dict(SHELL_PLANE)
    for n in catalog.get("nodes", []):
        el = n.get("orbital_elements") or {}
        if n["id"] in SHELL_A_KM and el.get("inc_deg") is not None:
            out[n["id"]] = (float(el["inc_deg"]), float(el.get("lon_asc_node_deg") or 0.0))
    return out


def reach_table(lat_deg: float, min_az_deg: float, max_az_deg: float, payload_t: float | None = None,
                lifter: dict = STARTER_LIFTER_MK1, risk: dict | None = None, planes: dict = SHELL_PLANE,
                s1_reserve_t: float = S1_RESERVE_T) -> list[dict]:
    """Per Earth shell, calibrated to the stand runs: dv needed after the 200 km parking orbit, S2 dv available
    there with `payload_t` (0 t if None), max payload (capped at cargo capacity), collision_risk_pct of the shell
    and of the launch shell a MEO/GEO route passes through (from `risk`, e.g. shell_collision_risk(catalog)) and,
    if `payload_t` is given, whether it fits."""
    p = payload_t or 0.0
    rows = []
    for shell in SHELL_A_KM:
        r = shell_need_ms(lat_deg, min_az_deg, max_az_deg, shell, planes)
        r["dv_avail_ms"] = orbit_dv_left_ms(p, STAND_ALT_KM, lat_deg, r["azimuth_deg"], lifter, s1_reserve_t)
        r["max_payload_t"] = min(max_payload_t(r["dv_need_ms"], STAND_ALT_KM, lat_deg, r["azimuth_deg"], lifter,
                                               s1_reserve_t), lifter["cargo_capacity_t"])
        r["collision_risk_pct"] = (risk or {}).get(shell)
        r["via_collision_risk_pct"] = (risk or {}).get(r["via"]) if r["via"] else None
        if payload_t is not None:
            r["fits"] = r["dv_avail_ms"] >= r["dv_need_ms"] and payload_t <= lifter["cargo_capacity_t"]
        rows.append(r)
    return sorted(rows, key=lambda r: r["dv_need_ms"])


# --------------------------------------------------------------------------- kick stage / custom stage sizing
# A vacuum-built hydrolox kick stage: eps 120 (Isp 473.2 s), one 110 kN engine. Any StageSpec fields work.
KICK_HYDROLOX = {"propellant": "hydrolox", "eps": 120.0, "engine_count": 1, "thrust_per_engine_kn": 110.0,
                 "vacuum_built": True, "reusable": False}


def size_stage_for_dv(payload_t: float, dv_ms: float, stage: dict = KICK_HYDROLOX) -> dict:
    """Propellant and dry mass of one stage that pushes `payload_t` through `dv_ms`, with the dry mass at the
    rules' floor (stage_dry_mass_floor_t) and Isp from the expansion ratio (isp_vac_s). `feasible` is False when
    the tank-mass fraction makes the dv unreachable at any size."""
    isp = isp_vac_s(stage["propellant"], stage["eps"])
    ratio = math.exp(dv_ms / (isp * G0))

    def dry(prop: float) -> float:
        return stage_dry_mass_floor_t(stage["propellant"], prop, stage["engine_count"],
                                      stage["thrust_per_engine_kn"], stage["eps"], stage.get("reusable", False),
                                      stage.get("vacuum_built", False))

    prop, feasible = 0.0, True
    for _ in range(200):  # fixed point prop = (R - 1)(payload + dry(prop)); contracts while (R-1)*tank_frac < 1
        new = (ratio - 1.0) * (payload_t + dry(prop))
        if new > 1e5:
            feasible = False
            break
        if abs(new - prop) < 1e-9:
            prop = new
            break
        prop = new
    d = dry(prop)
    return {"isp_s": isp, "prop_t": prop, "dry_t": d, "stage_t": prop + d, "gross_t": prop + d + payload_t,
            "feasible": feasible}


def size_stack_for_dv(payload_t: float, dv_ms: float, stages: list[dict]) -> dict:
    """Size a two- or three-stage stack (listed bottom to top) for `dv_ms`, split evenly between the stages and
    sized from the top down. Even split is optimal only for equal Isp and structure; good enough to size."""
    sized, top = [], payload_t
    for st in reversed(stages):
        s = size_stage_for_dv(top, dv_ms / len(stages), st)
        sized.insert(0, s)
        top = s["gross_t"]
    return {"stages": sized, "gross_t": top, "feasible": all(s["feasible"] for s in sized)}


def kick_stage_plan(payload_t: float, dv_after_parking_ms: float, stage: dict = KICK_HYDROLOX,
                    lat_deg: float = STAND_LAT_DEG, az_deg: float = STAND_AZ_DEG,
                    lifter: dict = STARTER_LIFTER_MK1) -> dict:
    """Kick stage carried as Mk-I cargo: the Mk-I S2 first spends its calibrated leftover dv pushing payload + kick
    stage, the kick stage supplies the rest. Returns the smallest such kick stage (10 m/s steps), `feasible`, and
    `fits_cargo` (payload + kick stage within the cargo limit). When no split works, the fields describe a kick
    stage doing all of `dv_after_parking_ms` alone, for scale.
    ASSUMPTION: the server lets S2 leftovers and a carried stage both fire for the transfer (not in the docs)."""
    for i in range(0, int(dv_after_parking_ms // 10) + 1):
        kick_dv = i * 10.0
        s = size_stage_for_dv(payload_t, kick_dv, stage)
        if not s["feasible"]:
            break
        s2_dv = orbit_dv_left_ms(s["gross_t"], STAND_ALT_KM, lat_deg, az_deg, lifter)
        if s2_dv + kick_dv >= dv_after_parking_ms:
            return {**s, "kick_dv_ms": kick_dv, "s2_dv_ms": s2_dv, "payload_t": payload_t, "feasible": True,
                    "fits_cargo": s["gross_t"] <= lifter["cargo_capacity_t"]}
    s = size_stage_for_dv(payload_t, dv_after_parking_ms, stage)
    return {**s, "kick_dv_ms": dv_after_parking_ms, "s2_dv_ms": 0.0, "payload_t": payload_t, "feasible": False,
            "fits_cargo": False}


def kick_stage_max_payload_t(dv_after_parking_ms: float, stage: dict = KICK_HYDROLOX,
                             lat_deg: float = STAND_LAT_DEG, az_deg: float = STAND_AZ_DEG,
                             lifter: dict = STARTER_LIFTER_MK1) -> float:
    """Largest payload a Mk-I + kick stage (kick_stage_plan) delivers within the cargo limit (0.0 if none)."""
    def ok(p: float) -> bool:
        k = kick_stage_plan(p, dv_after_parking_ms, stage, lat_deg, az_deg, lifter)
        return k["feasible"] and k["fits_cargo"]

    lo, hi = 0.0, lifter["cargo_capacity_t"]
    if not ok(lo):
        return 0.0
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if ok(mid) else (lo, mid)
    return lo


def _main(argv: list[str] | None = None) -> None:
    """python -m ground_segment.astro reach [SPACEPORT] [--payload T]  (public catalog, $0, no token)."""
    import argparse
    import json
    import os
    import urllib.request
    ap = argparse.ArgumentParser(prog="python -m ground_segment.astro")
    ap.add_argument("cmd", choices=["reach"])
    ap.add_argument("spaceport", nargs="?", default="earth_andoya")
    ap.add_argument("--payload", type=float, default=None, help="payload mass in t, e.g. 9.8 for one transmitter")
    a = ap.parse_args(argv)
    base = os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/")
    with urllib.request.urlopen(f"{base}/v1/catalog", timeout=30) as r:
        cat = json.load(r)
    sp = {s["id"]: s for s in cat["earth_spaceports"]}[a.spaceport]
    p = a.payload or 0.0
    print(f"{sp['id']} lat {sp['lat_deg']:.2f}, corridor [{sp['min_azimuth_deg']}, {sp['max_azimuth_deg']}] deg; "
          f"Starter Lifter Mk-I calibrated to stand runs (issue #30), {p:.2f} t payload, "
          f"{STAND_ALT_KM:.0f} km parking, catalog tick {cat.get('tick')}")
    print(f"  {'shell':15s} {'need':>7s} {'avail':>7s} {'max t':>6s} {'risk%':>6s}  route")
    rows = reach_table(sp["lat_deg"], sp["min_azimuth_deg"], sp["max_azimuth_deg"], a.payload,
                       risk=shell_collision_risk(cat), planes=shell_planes(cat))
    for r in rows:
        fit = "" if a.payload is None else ("  fits" if r["fits"] else "  NO")
        risk = "   n/a" if r["collision_risk_pct"] is None else f"{r['collision_risk_pct']:6.1f}"
        via = "" if r["via_collision_risk_pct"] is None else f" (risk {r['via_collision_risk_pct']:.0f}%)"
        print(f"  {r['shell']:15s} {r['dv_need_ms']:7.0f} {r['dv_avail_ms']:7.0f} {r['max_payload_t']:6.2f} "
              f"{risk}  {r['route']}{via}{fit}")


if __name__ == "__main__":
    _main()
