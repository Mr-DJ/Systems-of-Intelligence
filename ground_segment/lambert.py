"""Single-revolution Lambert solver (universal variables, bisection on z).

WARNING: Earth-system transfer dv (`_earth_system`) is unvalidated against the server. On 2026-12-12 a
leo_equatorial->geo_ring leg rated 3,990 m/s here was priced at ~5.6 km/s by the server (refused, tof_hours
6.40). Probe the server with a free refused `launch_transit` before planning an orbital leg from these numbers.

Used to pick explicit `tof_hours` for `launch_transit` between orbital/body
nodes. The server validates and executes *your* transfer time; it will not
search windows for you.

Limitations: one revolution (0 <= dnu < 2*pi). Multi-rev windows need a
per-rev bracketing pass; add it when the mission plan needs it.

Window planning (below `lambert`): patched-conic transfer costing between catalog
nodes and a porkchop search that returns the `tof_hours` to put on
`launch_transit`. Run it on a fresh catalog pull:

    python -m ground_segment.lambert leo_return llo_depot --window 60

Mission plan for the control loop (1-tick windows, margin against the dv left at the stopover, mission JSON):

    python -m ground_segment.lambert plan sso_polar eml4_shipyard --dv-available 4.87 --after 2950

Beam routes (launch site x first LEO/SSO stop x geo_ring/meo_ring/the stop itself, margin per payload):

    python -m ground_segment.lambert routes --window 150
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
                      tof_hours: float, prograde: bool | None = None) -> Transfer:
    """Cheapest of the prograde / retrograde single-rev solutions for this (depart, tof).

    WARNING: Earth-system dv is unvalidated against the server; it under-read a real leo_equatorial->geo_ring
    leg by ~1.6 km/s (2026-12-12).

    `prograde` True/False evaluates only that way round (the `cross(r1, r2).z` convention of `lambert`)."""
    t0 = depart_tick * SIM_HOURS_PER_TICK
    t1 = t0 + tof_hours
    tof_s = tof_hours * 3600.0
    sa, sb = _system(eph, from_node), _system(eph, to_node)
    best = None
    for prograde in ((True, False) if prograde is None else (prograde,)):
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
    """WARNING: unvalidated against the server; under-read a real leo_equatorial->geo_ring leg by ~1.6 km/s
    (2026-12-12)."""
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


# --------------------------------------------------------------------------- mission plan (control loop input)
# Departing a low orbit, the cost swings by several km/s from one tick to the next: a tick is 8.64 h, which moves
# the craft about 0.34 of a revolution round sso_polar (period 1.618 h), so the departure point repeats on a
# 3-tick cycle. Only a 1-tick scan finds the cheap ticks, and a burn that executes one tick late is evaluated by
# the server at (depart + 1, same tof_hours), usually several km/s dearer. `late_dv_ms` shows that cost.
@dataclass
class Window:
    depart_tick: int
    tof_hours: float
    arrive_tick: float
    dv_total_ms: float
    margin_ms: float
    low_margin: bool
    prograde: bool
    other_way_dv_ms: float | None  # same (depart, tof) the other way round, in case the server picks that one
    late_dv_ms: float | None  # same tof_hours evaluated one tick later (burn executed late)

    def as_dict(self) -> dict:
        return asdict(self)


def _dv_or_none(eph, a, b, tick, tof, prograde=None) -> float | None:
    try:
        return evaluate_transfer(eph, a, b, tick, tof, prograde=prograde).dv_total_ms
    except ValueError:
        return None


def mission_windows(eph: "astro.Ephemeris", from_node: str, to_node: str, start_tick: int, n_ticks: int,
                    dv_available_ms: float, min_margin_ms: float = 300.0, top: int = 10,
                    max_tof_hours: float | None = None) -> list[Window]:
    """Cheapest departure windows in [start_tick, start_tick + n_ticks) at 1-tick resolution, cheapest first.

    WARNING: Earth-system dv is unvalidated against the server; it under-read a real leo_equatorial->geo_ring
    leg by ~1.6 km/s (2026-12-12).

    Pure: no network. `tof_hours` is rounded to 0.01 h and every dv is re-evaluated at the rounded value, so the
    numbers are this model's costing at that tof_hours (not yet the server's, see the warning above)."""
    if n_ticks <= 0:
        raise ValueError("n_ticks must be positive")
    rows = []
    for tick in range(int(start_tick), int(start_tick) + int(n_ticks)):
        try:
            s = best_tof(eph, from_node, to_node, tick, max_tof_hours=max_tof_hours)
        except ValueError:
            continue
        tof = round(s.tof_hours, 2)
        try:
            s = evaluate_transfer(eph, from_node, to_node, tick, tof)
        except ValueError:
            continue
        pro = _dv_or_none(eph, from_node, to_node, tick, tof, prograde=True)
        prograde = pro is not None and abs(pro - s.dv_total_ms) < 1e-6
        margin = dv_available_ms - s.dv_total_ms
        rows.append(Window(tick, tof, s.arrive_tick, s.dv_total_ms, margin, margin < min_margin_ms, prograde,
                           _dv_or_none(eph, from_node, to_node, tick, tof, prograde=not prograde),
                           _dv_or_none(eph, from_node, to_node, tick + 1, tof)))
    rows.sort(key=lambda w: w.dv_total_ms)
    return rows[:top]


def check_azimuth(spaceport: dict, azimuth_deg: float) -> None:
    lo, hi = float(spaceport["min_azimuth_deg"]), float(spaceport["max_azimuth_deg"])
    if not lo <= azimuth_deg <= hi:
        raise ValueError(f"azimuth {azimuth_deg} is outside {spaceport.get('id')}'s corridor [{lo}, {hi}]")


def mission_json(window: Window, assembly_id: str, stopover: str, destination: str, launch_azimuth_deg: float,
                 transfer_mode: str = "lambert", kits: list[str] | None = None) -> dict:
    """Mission data in the shape `python -m ground_segment.missions add <id> '<json>'` accepts (two legs)."""
    data: dict = {"assembly_id": assembly_id, "destination_node": stopover,
                  "launch_azimuth_deg": float(launch_azimuth_deg)}
    if kits:
        data["kits"] = list(kits)
    data["onward"] = {"destination_node": destination, "tof_hours": round(window.tof_hours, 2),
                      "transfer_mode": transfer_mode, "depart_tick": int(window.depart_tick)}
    return data


def format_plan(windows: list[Window], dv_available_ms: float, min_margin_ms: float) -> str:
    lines = [f"dv available {dv_available_ms:.0f} m/s; flag margin < {min_margin_ms:.0f} m/s",
             f"{'depart':>7} {'tof_h':>8} {'arrive':>7} {'dv_tot':>7} {'margin':>7} {'way':>5} "
             f"{'other':>7} {'late+1':>7}  flag"]
    for w in windows:
        fmt = (lambda v: f"{v:>7.0f}" if v is not None else f"{'-':>7}")
        lines.append(f"{w.depart_tick:>7} {w.tof_hours:>8.2f} {w.arrive_tick:>7.1f} {w.dv_total_ms:>7.0f} "
                     f"{w.margin_ms:>7.0f} {'pro' if w.prograde else 'retro':>5} {fmt(w.other_way_dv_ms)} "
                     f"{fmt(w.late_dv_ms)}  {'LOW MARGIN' if w.low_margin else 'ok'}")
    return "\n".join(lines)


# --------------------------------------------------------------------------- beam routes (site x stop x destination)
# Which (pad, first LEO/SSO stop, beaming shell) lets a vehicle deliver a power satellite with dv to spare.
#   * Launch sites: the home pad; every Earth pad another company rents out (/v1/rfps `public_utilities` whose
#     node_id is an Earth spaceport); every catalog spaceport as "build a new pad" (/docs/actions build_earth_pad:
#     $650,000, 12 ticks to operational). A vehicle reaches another pad by earth_surface_transfer (great-circle
#     rail/sea, $0.08 per tonne-km, 2..10 ticks) or is built there (cash builds scale by the spaceport's
#     manufacturing_cost_mult; propellant by propellant_cost_mult).
#   * First stops: Earth launches go to LEO/SSO nodes only (/docs/actions launch_transit), at an azimuth inside the
#     corridor; the upper stage pays dv_plane = 2 v_orb sin(|inc_achieved - inc_target| / 2) (/docs/physics 2).
#     astro.launch_leg picks the azimuth and returns the dv spent after the ~200 km parking orbit.
#   * Destinations: geo_ring and meo_ring, plus the first stop itself when it is below UNSAFE_RISK_PCT now.
#     Coupling is /docs/physics line 184; no other node has a documented coupling.
#   * Vehicle: dv left in the parking orbit as a function of payload (table, linear). The default is Dev 2's local
#     sim of Heavy-3S, measured ONLY from earth_andoya at azimuth -20; another site/azimuth adds the difference in
#     rotational assist v_rot (an ESTIMATE: the sim was not run there, losses may differ).
BEAM_COUPLING = {"geo_ring": 1.00, "meo_ring": 0.88, "sso_polar": 0.88,
                 "leo_equatorial": 0.62, "leo_return": 0.62, "leo_freeflyer": 0.62}
BEAM_SHELLS = ("geo_ring", "meo_ring")
UNSAFE_RISK_PCT = 50.0
# (payload t, dv left m/s) in a ~165x230 km orbit, Dev 2's sim, earth_andoya az -20 (BRIEF3, tick ~3080).
HEAVY3S_DV_LEFT = ((6.8, 6330.0), (8.0, 6050.0), (9.8, 5640.0), (11.95, 5200.0))
HEAVY3S_REF_SITE = (69.294, -20.0)  # (lat_deg, azimuth_deg) the table was measured at
HEAVY3S_BUILD_USD, HEAVY3S_PROP_USD, HEAVY3S_DRY_T = 391_935.0, 191_000.0, 93.7
NEW_PAD_USD, NEW_PAD_TICKS = 650_000.0, 12
RAIL_USD_PER_T_KM, RAIL_TICKS = 0.08, (2, 10)
BEAM_PAYLOADS_T = (6.8, 7.8, 9.8)


def dv_left_ms(payload_t: float, table=HEAVY3S_DV_LEFT) -> float:
    """Linear interpolation in a (payload t, dv m/s) table; linear extrapolation off either end."""
    pts = sorted(table)
    if len(pts) < 2:
        raise ValueError("dv table needs two points")
    i = 1
    while i < len(pts) - 1 and payload_t > pts[i][0]:
        i += 1
    (p0, d0), (p1, d1) = pts[i - 1], pts[i]
    return d0 + (d1 - d0) * (payload_t - p0) / (p1 - p0)


def parse_dv_table(text: str) -> tuple[tuple[float, float], ...]:
    """'6.8:6.33,8:6.05' (payload t : dv km/s) -> ((6.8, 6330.0), (8.0, 6050.0))."""
    rows = []
    for part in text.split(","):
        p, dv = part.split(":")
        rows.append((float(p), float(dv) * 1000.0))
    return tuple(sorted(rows))


def launch_sites(catalog: dict, rfps: dict | None, home_id: str) -> list[dict]:
    """Home pad, rented Earth pads (public_utilities on an Earth spaceport) and a new-pad option per spaceport.

    Only ids, numbers and enumerated fields are taken from /v1/rfps."""
    ports = {p["id"]: p for p in catalog.get("earth_spaceports", [])}
    if home_id not in ports:
        raise ValueError(f"home spaceport {home_id} is not in the catalog")
    sites = [{"site": home_id, "option": "home", "fee_usd": 0.0, "wait_ticks": 0, "assembly_id": None}]
    for u in (rfps or {}).get("public_utilities", []) or []:
        node, tariff = u.get("node_id"), u.get("tariff") or {}
        if node not in ports or node == home_id or tariff.get("public_access") is False:
            continue
        fee = tariff.get("launch_fee_usd")
        if fee is None:
            fee = tariff.get("pad_fee_per_landing")
        sites.append({"site": node, "option": "rent", "fee_usd": float(fee or 0.0),
                      "fee_known": fee is not None, "wait_ticks": 0, "assembly_id": u.get("assembly_id")})
    for pid in ports:
        if pid != home_id:
            sites.append({"site": pid, "option": "new_pad", "fee_usd": NEW_PAD_USD, "wait_ticks": NEW_PAD_TICKS,
                          "assembly_id": None})
    return sites


def relocation_cost(home: dict, port: dict, payload_t: float, vehicle_dry_t: float = HEAVY3S_DRY_T,
                    build_usd: float = HEAVY3S_BUILD_USD, prop_usd: float = HEAVY3S_PROP_USD) -> dict:
    """Getting the vehicle to another pad: rail it there or build it there (cheaper of the two), plus the
    propellant price difference. Assumes build_usd / prop_usd were quoted at the home spaceport's multipliers."""
    if port["id"] == home["id"]:
        return {"how": "-", "usd": 0.0, "km": 0.0}
    km = astro.great_circle_km(home["lat_deg"], home["lon_deg"], port["lat_deg"], port["lon_deg"])
    rail = RAIL_USD_PER_T_KM * km * (vehicle_dry_t + payload_t)
    build = build_usd * (float(port.get("manufacturing_cost_mult", 1.0))
                         / float(home.get("manufacturing_cost_mult", 1.0)) - 1.0)
    prop = prop_usd * (float(port.get("propellant_cost_mult", 1.0))
                       / float(home.get("propellant_cost_mult", 1.0)) - 1.0)
    how, usd = ("rail", rail) if rail <= build else ("build there", build)
    return {"how": how, "usd": usd + prop, "km": km, "rail_usd": rail, "build_delta_usd": build,
            "prop_delta_usd": prop}


def first_stops(port: dict) -> list[dict]:
    """Every LEO/SSO node an Earth launch from `port` can enter, with the cheapest in-corridor azimuth and the dv
    spent after the ~200 km parking orbit (raise + ascent plane change)."""
    out = []
    for shell in astro.LAUNCH_SHELLS:
        leg = astro.launch_leg(port["lat_deg"], port["min_azimuth_deg"], port["max_azimuth_deg"], shell)
        out.append({"stop": shell, "azimuth_deg": leg["azimuth_deg"], "inc_achieved_deg": leg["inc_achieved_deg"],
                    "dv_to_stop_ms": leg["dv_need_ms"]})
    return out


def route_pairs(risk: dict[str, float], unsafe_pct: float = UNSAFE_RISK_PCT) -> list[tuple[str, str]]:
    """(first stop, destination) pairs: every launch shell to each beaming shell, and to itself if below unsafe_pct."""
    pairs = [(s, d) for s in astro.LAUNCH_SHELLS for d in BEAM_SHELLS]
    pairs += [(s, s) for s in astro.LAUNCH_SHELLS if risk.get(s, 100.0) < unsafe_pct]
    return pairs


def best_transfers(eph: "astro.Ephemeris", pairs: list[tuple[str, str]], start_tick: int,
                   n_ticks: int) -> dict[tuple[str, str], Window | None]:
    """Cheapest 1-tick window per pair (mission_windows); staying put costs 0. None when no solution."""
    out: dict[tuple[str, str], Window | None] = {}
    for a, b in pairs:
        if a == b:
            out[(a, b)] = Window(int(start_tick), 0.0, float(start_tick), 0.0, 0.0, False, True, None, None)
            continue
        wins = mission_windows(eph, a, b, start_tick, n_ticks, 0.0, top=1)
        out[(a, b)] = wins[0] if wins else None
    return out


def find_routes(catalog: dict, sites: list[dict], transfers: dict, home_id: str,
                payloads=BEAM_PAYLOADS_T, table=HEAVY3S_DV_LEFT, ref_site=HEAVY3S_REF_SITE,
                min_margin_ms: float = 300.0, unsafe_pct: float = UNSAFE_RISK_PCT) -> list[dict]:
    """One row per (site, first stop, destination) in `transfers`. Pure.

    Tier (sort order, then margin): 0 GO (margin >= min_margin for the lightest payload, stop and destination
    below unsafe_pct), 1 THIN (0 <= margin < min_margin), 2 GO/THIN but the first stop is a debris field,
    3 SHORT, 4 UNSAFE destination or no window."""
    ports = {p["id"]: p for p in catalog["earth_spaceports"]}
    home = ports[home_id]
    risk = astro.shell_collision_risk(catalog)
    ref_rot = astro.v_rot_ms(*ref_site)
    light = min(payloads)
    rows = []
    for site in sites:
        port = ports[site["site"]]
        reloc = relocation_cost(home, port, max(payloads))
        for st in first_stops(port):
            rot = astro.v_rot_ms(port["lat_deg"], st["azimuth_deg"]) - ref_rot
            for (a, dest), win in transfers.items():
                if a != st["stop"]:
                    continue
                xfer = win.dv_total_ms if win else None
                need = st["dv_to_stop_ms"] + (xfer if xfer is not None else math.inf)
                avail = {p: dv_left_ms(p, table) + rot for p in payloads}
                margin = {p: avail[p] - need for p in payloads}
                stop_risk, dest_risk = risk.get(st["stop"]), risk.get(dest)
                m = margin[light]
                if win is None or dest_risk is None or dest_risk >= unsafe_pct:
                    tier, verdict = 4, "NO WINDOW" if win is None else "UNSAFE DEST"
                elif m < 0:
                    tier, verdict = 3, "SHORT"
                else:
                    fits = [p for p in payloads if margin[p] >= 0]
                    verdict = f"{'GO' if m >= min_margin_ms else 'THIN'} <= {max(fits):g} t"
                    tier = 0 if m >= min_margin_ms else 1
                    if dest != st["stop"] and (stop_risk is None or stop_risk >= unsafe_pct):
                        tier, verdict = 2, verdict + ", debris stop"
                extra = site["fee_usd"] + reloc["usd"]
                wait = site["wait_ticks"] or (RAIL_TICKS[1] if site["option"] == "rent" else 0)
                rows.append({
                    "site": site["site"], "option": site["option"], "azimuth_deg": st["azimuth_deg"],
                    "stop": st["stop"], "stop_risk_pct": stop_risk, "dest": dest, "dest_risk_pct": dest_risk,
                    "coupling": BEAM_COUPLING.get(dest), "dv_to_stop_ms": st["dv_to_stop_ms"],
                    "transfer_dv_ms": xfer, "depart_tick": win.depart_tick if win and xfer else None,
                    "tof_hours": win.tof_hours if win and xfer else None, "rot_bonus_ms_est": rot,
                    "dv_avail_ms": avail, "margin_ms": margin, "extra_usd": extra, "wait_ticks": wait,
                    "reloc": reloc["how"], "tier": tier, "verdict": verdict, "feasible": tier <= 2})
    rows.sort(key=lambda r: (r["tier"], -r["margin_ms"][light] if math.isfinite(r["margin_ms"][light]) else 0.0,
                             r["extra_usd"]))
    return rows


def cheapest_go(rows: list[dict]) -> dict | None:
    """Clean GO row (tier 0) with the lowest extra cost, then the shortest wait, then the largest margin."""
    go = [r for r in rows if r["tier"] == 0]
    return min(go, key=lambda r: (r["extra_usd"], r["wait_ticks"], -min(r["margin_ms"].values()))) if go else None


def format_routes(rows: list[dict], payloads=BEAM_PAYLOADS_T) -> str:
    def f(v, w=6, d=0):
        return f"{v:>{w}.{d}f}" if v is not None and math.isfinite(v) else f"{'-':>{w}}"

    head = (f"{'site':<26} {'opt':<7} {'az':>5} {'stop':<14} {'risk%':>5} {'dest':<14} {'risk%':>5} {'coup':>4} "
            f"{'toStop':>6} {'xfer':>6} {'dep':>5} {'rot*':>5} "
            + " ".join(f"{'av' + format(p, 'g'):>6}" for p in payloads) + " "
            + " ".join(f"{'mg' + format(p, 'g'):>6}" for p in payloads)
            + f" {'extra$':>8} {'wait':>4} {'move':<11} verdict")
    lines = [head]
    for r in rows:
        lines.append(
            f"{r['site']:<26} {r['option']:<7} {r['azimuth_deg']:>5.1f} {r['stop']:<14} {f(r['stop_risk_pct'], 5)} "
            f"{r['dest']:<14} {f(r['dest_risk_pct'], 5)} {f(r['coupling'], 4, 2)} {f(r['dv_to_stop_ms'])} "
            f"{f(r['transfer_dv_ms'])} {f(r['depart_tick'], 5)} {f(r['rot_bonus_ms_est'], 5)} "
            + " ".join(f(r["dv_avail_ms"][p]) for p in payloads) + " "
            + " ".join(f(r["margin_ms"][p]) for p in payloads)
            + f" {f(r['extra_usd'], 8)} {r['wait_ticks']:>4} {r['reloc']:<11} {r['verdict']}")
    return "\n".join(lines)


def _routes_main(argv: list[str]) -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser(prog="python -m ground_segment.lambert routes",
                                 description="Launch site x first LEO/SSO stop x beaming shell: can the vehicle "
                                             "deliver the payload, with what margin and extra cost.")
    ap.add_argument("--home", default="earth_andoya")
    ap.add_argument("--after", type=int, default=0, help="first departure tick (default: the live tick)")
    ap.add_argument("--window", type=int, default=150, help="departure ticks searched per transfer, 1-tick steps")
    ap.add_argument("--payload", type=float, action="append", default=None, help="t (repeatable)")
    ap.add_argument("--dv-table", default=None, help="'t:km/s,...' dv left in the parking orbit; default Heavy-3S")
    ap.add_argument("--min-margin", type=float, default=300.0, help="m/s")
    ap.add_argument("--top", type=int, default=6, help="rows printed per destination (home-pad rows always printed)")
    ap.add_argument("--catalog-file", default=None, help="saved /v1/catalog instead of a live pull")
    ap.add_argument("--rfps-file", default=None, help="saved /v1/rfps instead of a live pull")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    a = ap.parse_args(argv)
    if a.catalog_file and a.rfps_file:
        cat, rfps = (json.load(open(p)) for p in (a.catalog_file, a.rfps_file))
    else:
        import httpx

        cat = json.load(open(a.catalog_file)) if a.catalog_file else httpx.get(f"{a.base_url}/v1/catalog",
                                                                              timeout=30).json()
        rfps = json.load(open(a.rfps_file)) if a.rfps_file else httpx.get(f"{a.base_url}/v1/rfps", timeout=30).json()
    payloads = tuple(a.payload or BEAM_PAYLOADS_T)
    table = parse_dv_table(a.dv_table) if a.dv_table else HEAVY3S_DV_LEFT
    eph = astro.Ephemeris(cat)
    start = max(int(cat["tick"]), a.after)
    risk = astro.shell_collision_risk(cat)
    sites = launch_sites(cat, rfps, a.home)
    transfers = best_transfers(eph, route_pairs(risk), start, a.window)
    rows = find_routes(cat, sites, transfers, a.home, payloads, table, min_margin_ms=a.min_margin)
    if a.json:
        print(json.dumps(rows, default=str))
        return
    n_rent = sum(s["option"] == "rent" for s in sites)
    print(f"catalog tick {cat['tick']}; departures {start}..{start + a.window - 1}; {len(sites)} site options "
          f"(home {a.home}, {n_rent} rented Earth pads in /v1/rfps public_utilities, "
          f"{len(sites) - 1 - n_rent} new-pad options at ${NEW_PAD_USD:,.0f} / {NEW_PAD_TICKS} ticks)")
    print("dv in m/s. toStop = raise from ~200 km + ascent plane change; xfer = best 1-tick window (plan search); "
          "av = vehicle dv left in parking orbit incl. rot*; mg = av - toStop - xfer")
    print(f"rot* = ESTIMATE: rotational assist vs the table's reference site (lat {HEAVY3S_REF_SITE[0]}, az "
          f"{HEAVY3S_REF_SITE[1]}); the vehicle table was measured only there")
    for dest in BEAM_SHELLS + tuple(s for s in astro.LAUNCH_SHELLS if (s, s) in transfers):
        group = [r for r in rows if r["dest"] == dest]
        shown = group[: a.top] + [r for r in group[a.top:] if r["site"] == a.home]
        print(f"\n== destination {dest} (coupling {BEAM_COUPLING.get(dest)}, "
              f"risk now {risk.get(dest, float('nan')):.1f}%): "
              f"{sum(r['tier'] == 0 for r in group)} clean GO of {len(group)}; best {a.top} + home-pad rows")
        print(format_routes(shown, payloads))
        cheap = cheapest_go(group)
        if cheap:
            print(f"cheapest clean GO: {cheap['site']} ({cheap['option']}) -> {cheap['stop']} -> {dest}, "
                  f"extra ${cheap['extra_usd']:,.0f}, wait {cheap['wait_ticks']} ticks, margin "
                  + ", ".join(f"{p:g} t {cheap['margin_ms'][p]:+.0f}" for p in payloads) + " m/s")
    ok = [r for r in rows if r["tier"] == 0]
    print(f"{len(ok)} clean GO routes, {sum(r['feasible'] for r in rows)} feasible incl. thin/debris-stop, "
          f"of {len(rows)}")


def _plan_main(argv: list[str]) -> None:
    import argparse
    import json

    import httpx

    ap = argparse.ArgumentParser(prog="python -m ground_segment.lambert plan",
                                 description="Best 1-tick departure windows from a stopover node, with the margin "
                                             "against the dv available there, and the two-leg mission JSON.")
    ap.add_argument("stopover")
    ap.add_argument("destination")
    ap.add_argument("--dv-available", type=float, required=True, help="km/s left at the stopover node")
    ap.add_argument("--min-margin", type=float, default=300.0, help="m/s; windows below are flagged")
    ap.add_argument("--after", type=int, default=0, help="first departure tick (default: the live tick)")
    ap.add_argument("--window", type=int, default=300, help="departure ticks to search, 1-tick steps")
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--max-tof", type=float, default=None, help="hours")
    ap.add_argument("--spaceport", default="earth_andoya")
    ap.add_argument("--azimuth", type=float, default=-20.0)
    ap.add_argument("--assembly-id", default="asm-HEAVY3S-TBD")
    ap.add_argument("--kit", action="append", default=None, help="kit id carried on the launch (repeatable)")
    ap.add_argument("--transfer-mode", default="lambert")
    ap.add_argument("--base-url", default="https://space-race.durableintel.com")
    a = ap.parse_args(argv)
    cat = httpx.get(f"{a.base_url}/v1/catalog", timeout=30).json()
    port = next((p for p in cat.get("earth_spaceports", []) if p["id"] == a.spaceport), None)
    if port is None:
        raise SystemExit(f"unknown spaceport {a.spaceport}")
    check_azimuth(port, a.azimuth)
    eph = astro.Ephemeris(cat)
    live = int(cat["tick"])
    start = max(live, a.after)
    dv_ms = a.dv_available * 1000.0
    wins = mission_windows(eph, a.stopover, a.destination, start, a.window, dv_ms, a.min_margin, a.top, a.max_tof)
    print(f"live tick {live}; {a.stopover} -> {a.destination}, departures {start}..{start + a.window - 1}")
    print(format_plan(wins, dv_ms, a.min_margin))
    print("way = Lambert branch by the ecliptic-z convention; other = the other branch at the same depart/tof; "
          "late+1 = same tof_hours if the burn executes one tick late")
    ok = [w for w in wins if not w.low_margin]
    if not ok:
        print("no window clears the margin; no mission JSON printed")
        return
    best = ok[0]
    print(f"mission JSON for the cheapest window, depart {best.depart_tick}: the craft must be at {a.stopover} "
          f"before then, and the burn must execute at that tick (see late+1)")
    print(json.dumps(mission_json(best, a.assembly_id, a.stopover, a.destination, a.azimuth, a.transfer_mode,
                                  a.kit)))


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
    argv = list(argv if argv is not None else __import__("sys").argv[1:])
    if argv[:1] == ["plan"]:
        return _plan_main(argv[1:])
    if argv[:1] == ["routes"]:
        return _routes_main(argv[1:])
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
