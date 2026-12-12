"""Two-body propagation with fixed-step RK4.

Independent of the Lambert solver, so tests can verify a Lambert solution by
propagating its initial state and comparing against the target position.
"""

from __future__ import annotations

import math

Vec3 = tuple[float, float, float]


def _accel(r: Vec3, mu: float) -> Vec3:
    d2 = r[0] * r[0] + r[1] * r[1] + r[2] * r[2]
    k = -mu / (d2 * math.sqrt(d2))
    return (k * r[0], k * r[1], k * r[2])


def _axpy(a: Vec3, b: Vec3, h: float) -> Vec3:
    return (a[0] + h * b[0], a[1] + h * b[1], a[2] + h * b[2])


def propagate_rk4(
    r: Vec3, v: Vec3, tof_s: float, mu: float, dt_s: float = 10.0
) -> tuple[Vec3, Vec3]:
    if tof_s < 0.0:
        raise ValueError("tof must be non-negative")
    steps = max(1, math.ceil(tof_s / dt_s))
    h = tof_s / steps
    rr, vv = r, v
    for _ in range(steps):
        k1r, k1v = vv, _accel(rr, mu)
        k2r = _axpy(vv, k1v, 0.5 * h)
        k2v = _accel(_axpy(rr, k1r, 0.5 * h), mu)
        k3r = _axpy(vv, k2v, 0.5 * h)
        k3v = _accel(_axpy(rr, k2r, 0.5 * h), mu)
        k4r = _axpy(vv, k3v, h)
        k4v = _accel(_axpy(rr, k3r, h), mu)
        rr = tuple(
            rr[i] + (h / 6.0) * (k1r[i] + 2 * k2r[i] + 2 * k3r[i] + k4r[i])
            for i in range(3)
        )
        vv = tuple(
            vv[i] + (h / 6.0) * (k1v[i] + 2 * k2v[i] + 2 * k3v[i] + k4v[i])
            for i in range(3)
        )
    return rr, vv  # type: ignore[return-value]
