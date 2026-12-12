"""Patched-conic transfer planner and porkchop search -> explicit `tof_hours` for launch_transit.

Two regimes, matching the server's "3D patched-conic Lambert at (depart_sim_hours, tof_hours)":

* Same sphere of influence (e.g. leo_return -> geo_ring, leo -> lunar_gateway, leo -> llo_depot):
  Lambert around the shared central body between the two node states. Departure dv is the vector
  difference from the departure node velocity. When the target orbits a secondary body (Moon), the
  arrival is a hyperbolic capture into the target orbit (Oberth).
* Interplanetary (Earth system -> Mars/NEA/belt/Jupiter): heliocentric Lambert between parent-body
  centres; ejection and capture via dv = sqrt(v_inf^2 + v_esc^2) - v_circ at the parking radii.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict

from .constants import BODIES, MU_KM3, SIM_HOURS_PER_TICK
from .ephemeris import Ephemeris, norm, sub, tick_hours
from .lambert import LambertError, lambert

EARTH_SYSTEM = {"earth", "moon"}


@dataclass
class TransferSolution:
    from_node: str
    to_node: str
    depart_tick: int
    tof_hours: float
    dv_depart_kms: float
    dv_arrive_kms: float
    regime: str
    prograde: bool

    @property
    def dv_total_kms(self) -> float:
        return self.dv_depart_kms + self.dv_arrive_kms

    @property
    def arrive_tick(self) -> float:
        return self.depart_tick + self.tof_hours / SIM_HOURS_PER_TICK

    def as_dict(self) -> dict:
        d = asdict(self)
        d["dv_total_kms"] = self.dv_total_kms
        d["arrive_tick"] = self.arrive_tick
        return d


def _oberth(v_inf: float, mu: float, r_p: float) -> float:
    v_circ = math.sqrt(mu / r_p)
    return math.sqrt(v_inf * v_inf + 2 * mu / r_p) - v_circ


def _system_of(eph: Ephemeris, node: str) -> str:
    """Top-level heliocentric system a node belongs to (earth, mars, jupiter, or the node itself)."""
    body = eph.central_body(node)
    if body in EARTH_SYSTEM:
        return "earth"
    if body == "sun":
        return node
    return body


def _orbit_radius_km(eph: Ephemeris, node: str, body: str) -> float:
    el = eph.elements(node)
    if el and el.parent == body and el.period_hours > 0 and el.lat_deg is None and el.parent != "sun":
        return el.a_km
    b = BODIES.get(body)
    if b:
        return b["R_km"] + b["park_km"]
    return 1000.0


def _mu(body: str) -> float:
    if body in MU_KM3:
        return MU_KM3[body]
    b = BODIES.get(body)
    if b:
        return b["g0"] * (b["R_km"] * 1000) ** 2 / 1e9
    return 1e-6  # tiny asteroids: effectively zero gravity


def evaluate(eph: Ephemeris, from_node: str, to_node: str, depart_tick: float, tof_hours: float) -> TransferSolution:
    t0 = tick_hours(depart_tick)
    t1 = t0 + tof_hours
    tof_s = tof_hours * 3600.0
    sys_a, sys_b = _system_of(eph, from_node), _system_of(eph, to_node)
    best: TransferSolution | None = None
    for prograde in (True, False):
        try:
            if sys_a == sys_b == "earth":
                sol = _earth_system(eph, from_node, to_node, t0, t1, tof_s, prograde)
            else:
                sol = _interplanetary(eph, from_node, to_node, sys_a, sys_b, t0, t1, tof_s, prograde)
        except (LambertError, ZeroDivisionError, ValueError):
            continue
        dv1, dv2, regime = sol
        cand = TransferSolution(from_node, to_node, int(depart_tick), tof_hours, dv1, dv2, regime, prograde)
        if best is None or cand.dv_total_kms < best.dv_total_kms:
            best = cand
    if best is None:
        raise LambertError(f"no Lambert solution for {from_node}->{to_node} tof={tof_hours}h")
    return best


def _earth_system(eph, a, b, t0, t1, tof_s, prograde):
    mu = MU_KM3["earth"]
    (ea, _), (eb, _) = eph.parent_state("earth", t0), eph.parent_state("earth", t1)
    ra, va = eph.helio_state(a, t0)
    rb, vb = eph.helio_state(b, t1)
    ev0, ev1 = eph.parent_state("earth", t0)[1], eph.parent_state("earth", t1)[1]
    r1, v_dep = sub(ra, ea), sub(va, ev0)
    r2, v_arr = sub(rb, eb), sub(vb, ev1)
    body_b = eph.central_body(b)
    if body_b == "moon":
        (mr, mv) = eph.parent_state("moon", t1)
        r2 = sub(mr, eb)  # aim at the Moon's centre, capture hyperbolically
        v1, v2 = lambert(r1, r2, tof_s, mu, prograde)
        v_inf = norm(sub(v2, sub(mv, ev1)))
        dv2 = _oberth(v_inf, MU_KM3["moon"], _orbit_radius_km(eph, b, "moon"))
        return norm(sub(v1, v_dep)), dv2, "earth-moon"
    if eph.central_body(a) == "moon":
        (mr, mv) = eph.parent_state("moon", t0)
        r1 = sub(mr, ea)
        v1, v2 = lambert(r1, r2, tof_s, mu, prograde)
        v_inf = norm(sub(v1, sub(mv, ev0)))
        dv1 = _oberth(v_inf, MU_KM3["moon"], _orbit_radius_km(eph, a, "moon"))
        return dv1, norm(sub(v_arr, v2)), "moon-earth"
    v1, v2 = lambert(r1, r2, tof_s, mu, prograde)
    return norm(sub(v1, v_dep)), norm(sub(v_arr, v2)), "geocentric"


def _interplanetary(eph, a, b, sys_a, sys_b, t0, t1, tof_s, prograde):
    mu_sun = MU_KM3["sun"]
    ca = "earth" if sys_a == "earth" else sys_a
    cb = "earth" if sys_b == "earth" else sys_b
    ra, va = eph.parent_state(ca, t0) if ca in ("earth", "mars", "jupiter") else eph.helio_state(ca, t0)
    rb, vb = eph.parent_state(cb, t1) if cb in ("earth", "mars", "jupiter") else eph.helio_state(cb, t1)
    v1, v2 = lambert(ra, rb, tof_s, mu_sun, prograde)
    vinf_a, vinf_b = norm(sub(v1, va)), norm(sub(v2, vb))
    body_a = "earth" if sys_a == "earth" else eph.central_body(a) if eph.central_body(a) != "sun" else a
    body_b = "earth" if sys_b == "earth" else eph.central_body(b) if eph.central_body(b) != "sun" else b
    dv1 = _oberth(vinf_a, _mu(body_a), _orbit_radius_km(eph, a, body_a)) if _mu(body_a) > 1e-3 else vinf_a
    dv2 = _oberth(vinf_b, _mu(body_b), _orbit_radius_km(eph, b, body_b)) if _mu(body_b) > 1e-3 else vinf_b
    return dv1, dv2, "heliocentric"


def default_tof_grid(eph: Ephemeris, from_node: str, to_node: str) -> list[float]:
    """Log-spaced tof candidates scaled to the transfer's Hohmann time, within the server's 1..200000 h."""
    sa, sb = _system_of(eph, from_node), _system_of(eph, to_node)
    if sa == sb == "earth":
        lo, hi = 1.0, 24 * 12.0
    else:
        lo, hi = 24 * 20.0, 24 * 1500.0
    n = 160
    return [lo * (hi / lo) ** (i / (n - 1)) for i in range(n)]


def best_tof(eph: Ephemeris, from_node: str, to_node: str, depart_tick: int,
             tof_grid: list[float] | None = None, max_tof_hours: float | None = None) -> TransferSolution:
    grid = tof_grid or default_tof_grid(eph, from_node, to_node)
    if max_tof_hours:
        grid = [t for t in grid if t <= max_tof_hours]
    best = None
    for tof in grid:
        try:
            s = evaluate(eph, from_node, to_node, depart_tick, tof)
        except LambertError:
            continue
        if best is None or s.dv_total_kms < best.dv_total_kms:
            best = s
    if best is None:
        raise LambertError("no feasible tof in grid")
    # local refine (golden section on tof around the grid optimum)
    lo, hi = best.tof_hours / 1.08, best.tof_hours * 1.08
    for _ in range(40):
        m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        try:
            f1 = evaluate(eph, from_node, to_node, depart_tick, m1).dv_total_kms
            f2 = evaluate(eph, from_node, to_node, depart_tick, m2).dv_total_kms
        except LambertError:
            break
        if f1 < f2:
            hi = m2
        else:
            lo = m1
    try:
        refined = evaluate(eph, from_node, to_node, depart_tick, round(0.5 * (lo + hi), 3))
        if refined.dv_total_kms < best.dv_total_kms:
            best = refined
    except LambertError:
        pass
    best.tof_hours = min(200000.0, max(1.0, best.tof_hours))
    return best


def porkchop(eph: Ephemeris, from_node: str, to_node: str, depart_ticks: list[int],
             tof_grid: list[float] | None = None) -> list[TransferSolution]:
    """Best solution per departure tick; sort by dv to choose a launch window."""
    out = []
    for t in depart_ticks:
        try:
            out.append(best_tof(eph, from_node, to_node, t, tof_grid))
        except LambertError:
            pass
    return out
