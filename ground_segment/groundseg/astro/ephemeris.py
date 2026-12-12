"""J2000 Keplerian ephemeris for every catalog node, with the server's hierarchical parent frames.

Frame facts verified against /v1/catalog `state_vector.pos_km` (exact to < 1 km for sun-parented and
Earth-orbital nodes):

* Elements rotate perifocal -> ecliptic (x, y, z) with the standard (Omega, i, omega) 3-1-3 sequence.
* The server publishes pos_km = [x, z, -y] (ecliptic plane is the server's x-z plane). Use
  `to_server_frame` / `from_server_frame` when comparing.
* M(t) = M0 + 2*pi * t_hours / period_hours, t_hours = tick * 8.64.
* Hidden parents not published as elements:
    earth   heliocentric orbit       -> standard elements, M0 fitted from a catalog snapshot
    moon    geocentric orbit         -> a=384400, e=0.0549, i=5.145, Om=125.08, w=318.15, M0=135.27, P=655.728 h (exact)
    earth_moon_l1/l2                 -> Moon vector scaled by node a / 384400 (L1 ~50 km, L2 ~5000 km)
    earth_moon_l4/l5                 -> Moon vector rotated +/-60 deg about the lunar orbit normal (exact)
    sun_earth_l1/l2                  -> Earth vector scaled by (1 -/+ 1.5e6 km / r)
    jupiter heliocentric orbit       -> standard elements, M0 fitted
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Iterable

from .constants import AU_KM, SIM_HOURS_PER_TICK

Vec = tuple[float, float, float]


# ------------------------------------------------------------------ vector ops
def add(a: Vec, b: Vec) -> Vec: return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def sub(a: Vec, b: Vec) -> Vec: return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def scale(a: Vec, k: float) -> Vec: return (a[0] * k, a[1] * k, a[2] * k)
def dot(a: Vec, b: Vec) -> float: return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def norm(a: Vec) -> float: return math.sqrt(dot(a, a))
def cross(a: Vec, b: Vec) -> Vec:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
def unit(a: Vec) -> Vec:
    n = norm(a)
    return scale(a, 1.0 / n) if n else a


def rotate_about(v: Vec, k: Vec, ang: float) -> Vec:
    c, s = math.cos(ang), math.sin(ang)
    kxv = cross(k, v)
    kd = dot(k, v)
    return tuple(v[i] * c + kxv[i] * s + k[i] * kd * (1 - c) for i in range(3))  # type: ignore


def to_server_frame(v: Vec) -> Vec:
    return (v[0], v[2], -v[1])


def from_server_frame(s: Iterable[float]) -> Vec:
    s = list(s)
    return (s[0], -s[2], s[1])


# -------------------------------------------------------------------- elements
@dataclass(frozen=True)
class Elements:
    a: float                 # km, or AU when parent == "sun" (catalog convention)
    e: float
    inc_deg: float
    lon_asc_node_deg: float
    arg_periapsis_deg: float
    mean_anomaly_0_deg: float
    period_hours: float
    parent: str
    lat_deg: float | None = None
    lon_deg: float | None = None

    @staticmethod
    def from_catalog(oe: dict) -> "Elements":
        return Elements(
            a=float(oe["a"]), e=float(oe.get("e") or 0.0), inc_deg=float(oe.get("inc_deg") or 0.0),
            lon_asc_node_deg=float(oe.get("lon_asc_node_deg") or 0.0),
            arg_periapsis_deg=float(oe.get("arg_periapsis_deg") or 0.0),
            mean_anomaly_0_deg=float(oe.get("mean_anomaly_0_deg") or 0.0),
            period_hours=float(oe.get("period_hours") or 0.0), parent=str(oe.get("parent") or "sun"),
            lat_deg=oe.get("lat_deg"), lon_deg=oe.get("lon_deg"),
        )

    @property
    def a_km(self) -> float:
        return self.a * AU_KM if self.parent == "sun" else self.a

    def state(self, t_hours: float) -> tuple[Vec, Vec]:
        """Position (km) and velocity (km/s) relative to the parent, ecliptic J2000 frame."""
        a, e = self.a_km, self.e
        if self.period_hours <= 0:  # surface node of a non-rotating parent: fixed offset
            if self.lat_deg is None:
                return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
            la, lo = math.radians(self.lat_deg), math.radians(self.lon_deg or 0.0)
            return (a * math.cos(la) * math.cos(lo), a * math.cos(la) * math.sin(lo), a * math.sin(la)), (0.0, 0.0, 0.0)
        n = 2 * math.pi / self.period_hours  # rad/hour
        M = math.radians(self.mean_anomaly_0_deg) + n * t_hours
        M = math.fmod(M, 2 * math.pi)
        E = M if e < 0.8 else math.pi
        for _ in range(60):
            f = E - e * math.sin(E) - M
            E -= f / (1 - e * math.cos(E))
            if abs(f) < 1e-13:
                break
        cE, sE = math.cos(E), math.sin(E)
        q = math.sqrt(max(0.0, 1 - e * e))
        xp, yp = a * (cE - e), a * q * sE
        n_s = n / 3600.0
        edot = n_s / (1 - e * cE)
        vxp, vyp = -a * sE * edot, a * q * cE * edot
        O, i, w = (math.radians(self.lon_asc_node_deg), math.radians(self.inc_deg),
                   math.radians(self.arg_periapsis_deg))
        cO, sO, ci, si, cw, sw = math.cos(O), math.sin(O), math.cos(i), math.sin(i), math.cos(w), math.sin(w)
        r11, r12 = cO * cw - sO * sw * ci, -cO * sw - sO * cw * ci
        r21, r22 = sO * cw + cO * sw * ci, -sO * sw + cO * cw * ci
        r31, r32 = sw * si, cw * si
        return ((r11 * xp + r12 * yp, r21 * xp + r22 * yp, r31 * xp + r32 * yp),
                (r11 * vxp + r12 * vyp, r21 * vxp + r22 * vyp, r31 * vxp + r32 * vyp))


MOON_GEO = Elements(a=384_400.0, e=0.0549, inc_deg=5.145, lon_asc_node_deg=125.08, arg_periapsis_deg=318.15,
                    mean_anomaly_0_deg=135.27, period_hours=655.728, parent="earth")
EARTH_HELIO_DEFAULT = Elements(a=1.0, e=0.0167086, inc_deg=0.0, lon_asc_node_deg=0.0, arg_periapsis_deg=102.9372,
                               mean_anomaly_0_deg=0.0, period_hours=8766.0, parent="sun")
JUPITER_HELIO_DEFAULT = Elements(a=5.2026, e=0.0484, inc_deg=1.303, lon_asc_node_deg=100.464,
                                 arg_periapsis_deg=273.867, mean_anomaly_0_deg=0.0, period_hours=103_982.0,
                                 parent="sun")
SE_L_OFFSET_KM = 1.5e6


def tick_hours(tick: float) -> float:
    return tick * SIM_HOURS_PER_TICK


@dataclass
class Ephemeris:
    nodes: dict[str, dict]
    earth: Elements = EARTH_HELIO_DEFAULT
    jupiter: Elements = JUPITER_HELIO_DEFAULT
    moon: Elements = MOON_GEO
    fit_report: dict = field(default_factory=dict)

    @staticmethod
    def from_catalog(catalog: dict, calibrate: bool = True) -> "Ephemeris":
        eph = Ephemeris(nodes={n["id"]: n for n in catalog["nodes"]})
        if calibrate:
            eph.calibrate(catalog)
        return eph

    # ----------------------------------------------------------- parents
    def elements(self, node_id: str) -> Elements | None:
        oe = self.nodes[node_id].get("orbital_elements")
        return Elements.from_catalog(oe) if oe else None

    def parent_state(self, parent: str, t_h: float) -> tuple[Vec, Vec]:
        """Heliocentric state (km, km/s) of a frame origin."""
        if parent == "sun":
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        if parent == "earth":
            return self.earth.state(t_h)
        if parent == "moon":
            (er, ev), (mr, mv) = self.earth.state(t_h), self.moon.state(t_h)
            return add(er, mr), add(ev, mv)
        if parent == "jupiter":
            return self.jupiter.state(t_h)
        if parent == "mars":
            return self.elements("mars").state(t_h) if "mars" in self.nodes else ((0, 0, 0), (0, 0, 0))
        if parent.startswith("earth_moon_l"):
            (er, ev), (mr, mv) = self.earth.state(t_h), self.moon.state(t_h)
            k = parent[-1]
            if k in "45":
                h = unit(cross(mr, mv))
                ang = math.radians(60 if k == "4" else -60)
                return add(er, rotate_about(mr, h, ang)), add(ev, rotate_about(mv, h, ang))
            f = (326_400.0 if k == "1" else 448_900.0) / 384_400.0
            return add(er, scale(mr, f)), add(ev, scale(mv, f))
        if parent.startswith("sun_earth_l"):
            er, ev = self.earth.state(t_h)
            f = 1 - SE_L_OFFSET_KM / norm(er) if parent.endswith("1") else 1 + SE_L_OFFSET_KM / norm(er)
            return scale(er, f), scale(ev, f)
        if parent in self.nodes:  # e.g. an asteroid body hosting nodes
            return self.helio_state(parent, t_h)
        raise KeyError(f"unknown parent frame {parent}")

    def local_state(self, node_id: str, t_h: float) -> tuple[Vec, Vec]:
        el = self.elements(node_id)
        if el is None:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        if el.parent.startswith(("earth_moon_l", "sun_earth_l")):
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)  # node sits on the libration point (halo ignored)
        if el.parent == node_id:  # body surface node whose parent is itself (earth, moon)
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        return el.state(t_h)

    def helio_state(self, node_id: str, t_h: float) -> tuple[Vec, Vec]:
        el = self.elements(node_id)
        parent = el.parent if el else "sun"
        if el and parent == "sun":
            return el.state(t_h)
        if el and parent == node_id:
            return self.parent_state(node_id, t_h)
        pr, pv = self.parent_state(parent, t_h)
        lr, lv = self.local_state(node_id, t_h)
        return add(pr, lr), add(pv, lv)

    def state_at_tick(self, node_id: str, tick: float) -> tuple[Vec, Vec]:
        return self.helio_state(node_id, tick_hours(tick))

    def central_body(self, node_id: str) -> str:
        """The gravitating body a node orbits / sits on, for patched conics."""
        el = self.elements(node_id)
        p = el.parent if el else "sun"
        if p.startswith(("earth_moon_l", "sun_earth_l")):
            return "earth"
        if p == node_id:
            return node_id
        return p

    # -------------------------------------------------------- calibration
    def _observed(self, catalog: dict, node_id: str) -> Vec | None:
        n = {x["id"]: x for x in catalog["nodes"]}.get(node_id)
        if not n or not n.get("state_vector"):
            return None
        return from_server_frame(n["state_vector"]["pos_km"])

    def calibrate(self, catalog: dict) -> dict:
        """Fit M0 of the hidden Earth and Jupiter heliocentric orbits to one catalog snapshot."""
        t_h = float(catalog.get("sim_hours") or tick_hours(catalog["tick"]))
        report = {}
        # Earth center from any Earth-orbital (non-surface) node.
        for nid in ("leo_return", "geo_ring", "meo_ring", "leo_equatorial"):
            obs = self._observed(catalog, nid)
            el = self.elements(nid) if nid in self.nodes else None
            if obs is not None and el is not None:
                center = sub(obs, el.state(t_h)[0])
                self.earth, err = _fit_m0(self.earth, center, t_h)
                report["earth"] = {"m0_deg": self.earth.mean_anomaly_0_deg, "err_km": err}
                break
        obs = self._observed(catalog, "jupiter_orbit")
        if obs is not None and "jupiter_orbit" in self.nodes:
            center = sub(obs, self.elements("jupiter_orbit").state(t_h)[0])
            self.jupiter, err = _fit_m0(self.jupiter, center, t_h)
            report["jupiter"] = {"m0_deg": self.jupiter.mean_anomaly_0_deg, "err_km": err}
        report["residuals_km"] = self.residuals(catalog)
        self.fit_report = report
        return report

    def residuals(self, catalog: dict) -> dict[str, float]:
        t_h = float(catalog.get("sim_hours") or tick_hours(catalog["tick"]))
        out = {}
        for n in catalog["nodes"]:
            if n.get("state_vector") and n.get("orbital_elements"):
                try:
                    out[n["id"]] = round(norm(sub(self.helio_state(n["id"], t_h)[0],
                                                  from_server_frame(n["state_vector"]["pos_km"]))), 1)
                except KeyError:
                    pass
        return out


def _fit_m0(el: Elements, target: Vec, t_h: float) -> tuple[Elements, float]:
    """Fit M0 by 1-D search on position error; plane and shape come from the defaults."""
    def err(m0: float) -> float:
        return norm(sub(replace(el, mean_anomaly_0_deg=m0).state(t_h)[0], target))

    best = min((err(m), m) for m in [x * 0.5 for x in range(720)])
    lo, hi = best[1] - 0.5, best[1] + 0.5
    for _ in range(80):  # golden-section
        m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        if err(m1) < err(m2):
            hi = m2
        else:
            lo = m1
    m0 = 0.5 * (lo + hi)
    fitted = replace(el, mean_anomaly_0_deg=m0 % 360.0)
    return fitted, norm(sub(fitted.state(t_h)[0], target))
