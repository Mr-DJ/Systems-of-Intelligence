"""Single-revolution Lambert solver (universal variables, Stumpff functions, bisection-safeguarded).

lambert(r1, r2, tof_s, mu, prograde=True) -> (v1, v2)  [km, s, km^3/s^2 -> km/s]
"""
from __future__ import annotations

import math

from .ephemeris import Vec, cross, dot, norm, scale, sub


def _stumpff_c(z: float) -> float:
    if z > 1e-6:
        return (1 - math.cos(math.sqrt(z))) / z
    if z < -1e-6:
        return (math.cosh(math.sqrt(-z)) - 1) / (-z)
    return 0.5 - z / 24 + z * z / 720


def _stumpff_s(z: float) -> float:
    if z > 1e-6:
        sz = math.sqrt(z)
        return (sz - math.sin(sz)) / (sz ** 3)
    if z < -1e-6:
        sz = math.sqrt(-z)
        return (math.sinh(sz) - sz) / (sz ** 3)
    return 1 / 6 - z / 120 + z * z / 5040


class LambertError(ValueError):
    pass


def lambert(r1: Vec, r2: Vec, tof_s: float, mu: float, prograde: bool = True,
            ref_normal: Vec = (0.0, 0.0, 1.0)) -> tuple[Vec, Vec]:
    if tof_s <= 0:
        raise LambertError("tof must be positive")
    R1, R2 = norm(r1), norm(r2)
    c12 = cross(r1, r2)
    cos_dnu = max(-1.0, min(1.0, dot(r1, r2) / (R1 * R2)))
    dnu = math.acos(cos_dnu)
    hz = dot(c12, ref_normal)
    if prograde and hz < 0 or (not prograde) and hz >= 0:
        dnu = 2 * math.pi - dnu
    A = math.sin(dnu) * math.sqrt(R1 * R2 / (1 - math.cos(dnu)))
    if abs(A) < 1e-12:
        raise LambertError("degenerate geometry (180 deg transfer)")

    def y(z: float) -> float:
        C, S = _stumpff_c(z), _stumpff_s(z)
        return R1 + R2 + A * (z * S - 1) / math.sqrt(C)

    def F(z: float) -> float:
        yz = y(z)
        if yz < 0:
            return float("nan")
        C, S = _stumpff_c(z), _stumpff_s(z)
        return (yz / C) ** 1.5 * S + A * math.sqrt(yz) - math.sqrt(mu) * tof_s

    # F(z) is monotonic increasing. Bracket: lo where y(z) >= 0, hi just below (2*pi)^2 (single rev).
    lo, hi = -400.0, 4 * math.pi ** 2 - 1e-6
    k = 0
    while (y(lo) < 0 or math.isnan(F(lo))) and k < 400:
        lo += 1.0 if lo < -1 else 0.01
        k += 1
    f_lo, f_hi = F(lo), F(hi)
    if math.isnan(f_lo) or f_lo > 0:
        raise LambertError("tof too short (hyperbolic limit)")
    if math.isnan(f_hi) or f_hi < 0:
        raise LambertError("tof exceeds single-revolution range")
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        fm = F(mid)
        if math.isnan(fm):
            lo = mid
            continue
        if fm > 0:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-12:
            break
    z = 0.5 * (lo + hi)
    yz = y(z)
    f = 1 - yz / R1
    g = A * math.sqrt(yz / mu)
    gdot = 1 - yz / R2
    v1 = scale(sub(r2, scale(r1, f)), 1 / g)
    v2 = scale(sub(scale(r2, gdot), r1), 1 / g)
    return v1, v2
