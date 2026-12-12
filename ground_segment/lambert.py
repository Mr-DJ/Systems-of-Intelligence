"""Single-revolution Lambert solver (universal variables, bisection on z).

Used to pick explicit `tof_hours` for `launch_transit` between orbital/body
nodes. The server validates and executes *your* transfer time; it will not
search windows for you.

Limitations: one revolution (0 <= dnu < 2*pi). Multi-rev windows need a
per-rev bracketing pass; add it when the mission plan needs it.

Window planning (below `lambert`): patched-conic transfer costing between catalog
nodes and a porkchop search that returns the `tof_hours` to put on
`launch_transit`. Run it on a fresh catalog pull:

    python -m ground_segment.lambert leo_return llo_depot --window 60
"""

from __future__ import annotations

import math

Vec3 = tuple[float, float, float]

_TWO_PI = 2.0 * math.pi


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm(a: Vec3) -> float:
    return math.sqrt(_dot(a, a))


def _stumpff(z: float) -> tuple[float, float]:
    """Return (C(z), S(z))."""
    if z > 1e-9:
        s = math.sqrt(z)
        return (1.0 - math.cos(s)) / z, (s - math.sin(s)) / (s**3)
    if z < -1e-9:
        s = math.sqrt(-z)
        return (math.cosh(s) - 1.0) / (-z), (math.sinh(s) - s) / (s**3)
    return 0.5, 1.0 / 6.0


def lambert(
    mu: float,
    r1: Vec3,
    r2: Vec3,
    tof_s: float,
    *,
    prograde: bool = True,
    max_iter: int = 200,
) -> tuple[Vec3, Vec3]:
    """Return (v1, v2) for a transfer from r1 to r2 in `tof_s` seconds."""
    if tof_s <= 0.0:
        raise ValueError("time of flight must be positive")
    r1n, r2n = _norm(r1), _norm(r2)
    if r1n <= 0.0 or r2n <= 0.0:
        raise ValueError("position vectors must be non-zero")

    cos_dnu = max(-1.0, min(1.0, _dot(r1, r2) / (r1n * r2n)))
    dnu = math.acos(cos_dnu)
    cz = _cross(r1, r2)[2]
    if (prograde and cz < 0.0) or (not prograde and cz >= 0.0):
        dnu = _TWO_PI - dnu

    sin_dnu = math.sin(dnu)
    denom = 1.0 - cos_dnu
    if abs(sin_dnu) < 1e-10 or denom < 1e-12:
        raise ValueError("collinear transfer geometry is not supported")
    A = sin_dnu * math.sqrt(r1n * r2n / denom)

    sqrt_mu = math.sqrt(mu)

    def y_of(z: float) -> float:
        c, s = _stumpff(z)
        return r1n + r2n + A * (z * s - 1.0) / math.sqrt(c)

    def f_of(z: float) -> float | None:
        c, s = _stumpff(z)
        if not math.isfinite(c) or c <= 1e-12:
            return None
        y = y_of(z)
        if y < 0.0:
            return None
        return (y / c) ** 1.5 * s + A * math.sqrt(y) - sqrt_mu * tof_s

    # C(z) -> 0 as z -> 4*pi^2, so stop just short of the singularity.
    lo, hi = -4.0 * math.pi**2, 4.0 * math.pi**2 - 0.1
    f_lo = f_of(lo)
    f_hi = f_of(hi)
    if f_lo is None:
        f_lo = -math.inf
    if f_hi is None or f_lo > 0.0 or f_hi < 0.0:
        raise ValueError(
            "no single-revolution solution for this geometry/TOF "
            "(widen the search or add multi-rev support)"
        )

    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        f_mid = f_of(mid)
        if f_mid is None:
            lo = mid
            continue
        if f_mid < 0.0:
            lo = mid
        else:
            hi = mid

    z = 0.5 * (lo + hi)
    y = y_of(z)
    f = 1.0 - y / r1n
    g = A * math.sqrt(y / mu)
    if abs(g) < 1e-12:
        raise ValueError("degenerate Lambert solution (g ~ 0)")
    gdot = 1.0 - y / r2n
    v1 = tuple((r2[i] - f * r1[i]) / g for i in range(3))
    v2 = tuple((gdot * r2[i] - r1[i]) / g for i in range(3))
    return v1, v2  # type: ignore[return-value]


# --------------------------------------------------------------------------- transfer windows
# Regimes match the server's "3D patched-conic Lambert at (depart_sim_hours, tof_hours)":
#   * Earth system -> Earth system: Lambert around Earth between node states; a Moon-orbit target is a
#     hyperbolic capture (Oberth) at the target orbit radius.
#   * Interplanetary: heliocentric Lambert between parent-body centres, Oberth ejection/capture at the
#     parking radii. Units: km, s, km^3/s^2.
from dataclasses import asdict, dataclass  # noqa: E402

from . import astro  # noqa: E402

SIM_HOURS_PER_TICK = 8.64


@dataclass
class Transfer:
    from_node: str
    to_node: str
    depart_tick: int
    tof_hours: float
    dv_depart_ms: float
    dv_arrive_ms: float
    regime: str

    @property
    def dv_total_ms(self) -> float:
        return self.dv_depart_ms + self.dv_arrive_ms

    @property
    def arrive_tick(self) -> float:
        return self.depart_tick + self.tof_hours / SIM_HOURS_PER_TICK

    def as_dict(self) -> dict:
        return {**asdict(self), "dv_total_ms": self.dv_total_ms, "arrive_tick": self.arrive_tick}


def _system(eph: "astro.Ephemeris", node: str) -> str:
    body = eph.central_body(node)
    if body in ("earth", "moon"):
        return "earth"
    return node if body == "sun" else body


def _orbit_radius_km(eph: "astro.Ephemeris", node: str, body: str) -> float:
    el = eph.elements(node) or {}
    if el.get("parent") == body and (el.get("period_hours") or 0) > 0 and el.get("lat_deg") is None:
        return float(el["a"])
    r, _, park = astro.BODY_R_G_PARK.get(body, (0.0, 0.0, 0.0))
    return r + park if r else 1000.0


def _mu_km3(body: str) -> float:
    if body in astro.MU_KM3:
        return astro.MU_KM3[body]
    r, g0, _ = astro.BODY_R_G_PARK.get(body, (0.0, 0.0, 0.0))
    return g0 * (r * 1000.0) ** 2 / 1e9 if r else 0.0


def _capture_or_vinf(v_inf_kms: float, body: str, r_km: float) -> float:
    mu = _mu_km3(body)
    return astro.oberth_dv_ms(v_inf_kms * 1000.0, mu, r_km) if mu > 1e-3 else v_inf_kms * 1000.0


def _vsub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def evaluate_transfer(eph: "astro.Ephemeris", from_node: str, to_node: str, depart_tick: float,
                      tof_hours: float) -> Transfer:
    """Cheapest of the prograde / retrograde single-rev solutions for this (depart, tof)."""
    t0 = depart_tick * SIM_HOURS_PER_TICK
    t1 = t0 + tof_hours
    tof_s = tof_hours * 3600.0
    sa, sb = _system(eph, from_node), _system(eph, to_node)
    best = None
    for prograde in (True, False):
        try:
            if sa == sb == "earth":
                dv1, dv2, regime = _earth_system(eph, from_node, to_node, t0, t1, tof_s, prograde)
            else:
                dv1, dv2, regime = _interplanetary(eph, from_node, to_node, sa, sb, t0, t1, tof_s, prograde)
        except (ValueError, ZeroDivisionError):
            continue
        cand = Transfer(from_node, to_node, int(depart_tick), tof_hours, dv1, dv2, regime)
        if best is None or cand.dv_total_ms < best.dv_total_ms:
            best = cand
    if best is None:
        raise ValueError(f"no single-rev solution {from_node}->{to_node} at tof={tof_hours:.2f} h")
    return best


def _earth_system(eph, a, b, t0, t1, tof_s, prograde):
    mu = astro.MU_KM3["earth"]
    (e0, ev0), (e1, ev1) = eph.parent_state("earth", t0), eph.parent_state("earth", t1)
    ra, va = eph.helio_state(a, t0)
    rb, vb = eph.helio_state(b, t1)
    r1, v_dep = _vsub(ra, e0), _vsub(va, ev0)
    r2, v_arr = _vsub(rb, e1), _vsub(vb, ev1)
    if eph.central_body(b) == "moon":
        mr, mv = eph.parent_state("moon", t1)
        v1, v2 = lambert(mu, r1, _vsub(mr, e1), tof_s, prograde=prograde)
        v_inf = astro.norm(_vsub(v2, _vsub(mv, ev1)))
        return (astro.norm(_vsub(v1, v_dep)) * 1000.0,
                _capture_or_vinf(v_inf, "moon", _orbit_radius_km(eph, b, "moon")), "earth->moon")
    if eph.central_body(a) == "moon":
        mr, mv = eph.parent_state("moon", t0)
        v1, v2 = lambert(mu, _vsub(mr, e0), r2, tof_s, prograde=prograde)
        v_inf = astro.norm(_vsub(v1, _vsub(mv, ev0)))
        return (_capture_or_vinf(v_inf, "moon", _orbit_radius_km(eph, a, "moon")),
                astro.norm(_vsub(v_arr, v2)) * 1000.0, "moon->earth")
    v1, v2 = lambert(mu, r1, r2, tof_s, prograde=prograde)
    return astro.norm(_vsub(v1, v_dep)) * 1000.0, astro.norm(_vsub(v_arr, v2)) * 1000.0, "geocentric"


def _interplanetary(eph, a, b, sa, sb, t0, t1, tof_s, prograde):
    def centre(system, t):
        return eph.parent_state(system, t) if system in ("earth", "mars", "jupiter") else eph.helio_state(system, t)

    (ra, va), (rb, vb) = centre(sa, t0), centre(sb, t1)
    v1, v2 = lambert(astro.MU_KM3["sun"], ra, rb, tof_s, prograde=prograde)
    body_a = sa if sa != a else a
    body_b = sb if sb != b else b
    return (_capture_or_vinf(astro.norm(_vsub(v1, va)), body_a, _orbit_radius_km(eph, a, body_a)),
            _capture_or_vinf(astro.norm(_vsub(v2, vb)), body_b, _orbit_radius_km(eph, b, body_b)),
            "heliocentric")


def tof_grid(eph: "astro.Ephemeris", from_node: str, to_node: str, n: int = 160) -> list[float]:
    """Log-spaced candidates inside the server's 1..200000 h range."""
    lo, hi = (1.0, 288.0) if _system(eph, from_node) == _system(eph, to_node) == "earth" else (480.0, 36_000.0)
    return [lo * (hi / lo) ** (i / (n - 1)) for i in range(n)]


def best_tof(eph: "astro.Ephemeris", from_node: str, to_node: str, depart_tick: int,
             grid: list[float] | None = None, max_tof_hours: float | None = None) -> Transfer:
    """Minimum-dv tof_hours for a departure tick: grid search, then golden-section refinement."""
    cands = [t for t in (grid or tof_grid(eph, from_node, to_node)) if not max_tof_hours or t <= max_tof_hours]
    best = None
    for tof in cands:
        try:
            s = evaluate_transfer(eph, from_node, to_node, depart_tick, tof)
        except ValueError:
            continue
        if best is None or s.dv_total_ms < best.dv_total_ms:
            best = s
    if best is None:
        raise ValueError(f"no feasible tof for {from_node}->{to_node} at tick {depart_tick}")

    def cost(t: float) -> float:
        try:
            return evaluate_transfer(eph, from_node, to_node, depart_tick, t).dv_total_ms
        except ValueError:
            return math.inf

    lo, hi = best.tof_hours / 1.08, best.tof_hours * 1.08
    for _ in range(40):
        m1, m2 = lo + 0.382 * (hi - lo), lo + 0.618 * (hi - lo)
        if cost(m1) < cost(m2):
            hi = m2
        else:
            lo = m1
    t_ref = round(min(200_000.0, max(1.0, 0.5 * (lo + hi))), 3)
    if cost(t_ref) < best.dv_total_ms:
        best = evaluate_transfer(eph, from_node, to_node, depart_tick, t_ref)
    return best


def porkchop(eph: "astro.Ephemeris", from_node: str, to_node: str, depart_ticks: list[int]) -> list[Transfer]:
    """Best transfer per departure tick, cheapest first: pick the launch window from the top rows."""
    out = []
    for t in depart_ticks:
        try:
            out.append(best_tof(eph, from_node, to_node, t))
        except ValueError:
            pass
    return sorted(out, key=lambda s: s.dv_total_ms)


def _main(argv: list[str] | None = None) -> None:
    import argparse
    import json

    import httpx

    ap = argparse.ArgumentParser(description="Best tof_hours / porkchop window between two catalog nodes.")
    ap.add_argument("from_node")
    ap.add_argument("to_node")
    ap.add_argument("--window", type=int, default=0, help="search this many departure ticks from now")
    ap.add_argument("--step", type=int, default=1)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    a = ap.parse_args(argv)
    # Always a fresh public catalog pull: its `tick` is the live tick, so windows never start in the past.
    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    eph = astro.Ephemeris(cat)
    t0 = int(cat["tick"])
    if not a.window:
        print(json.dumps(best_tof(eph, a.from_node, a.to_node, t0).as_dict(), indent=2))
        return
    print(f"live tick {t0}; ephemeris fit {eph.fit}")
    print(f"{'depart':>7} {'tof_h':>9} {'arrive':>8} {'dv_dep':>8} {'dv_arr':>8} {'dv_tot':>8}")
    for s in porkchop(eph, a.from_node, a.to_node, list(range(t0, t0 + a.window, a.step)))[: a.top]:
        print(f"{s.depart_tick:>7} {s.tof_hours:>9.2f} {s.arrive_tick:>8.1f} {s.dv_depart_ms:>8.0f} "
              f"{s.dv_arrive_ms:>8.0f} {s.dv_total_ms:>8.0f}")


if __name__ == "__main__":
    _main()
