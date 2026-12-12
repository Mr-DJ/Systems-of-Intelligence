"""Single-revolution Lambert solver (universal variables, bisection on z).

Used to pick explicit `tof_hours` for `launch_transit` between orbital/body
nodes. The server validates and executes *your* transfer time; it will not
search windows for you.

Limitations: one revolution (0 <= dnu < 2*pi). Multi-rev windows need a
per-rev bracketing pass; add it when the mission plan needs it.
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
