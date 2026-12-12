"""Delta-v and mass budgets: rocket equation, Oberth burns, Hohmann + plane change, ascent estimate.

The ascent figure is an ESTIMATE (the exact value comes from the server's RK4 flight); everything else
is the closed-form patched-conic physics from /docs/physics.
"""
from __future__ import annotations

import math

from .constants import BODIES, EARTH_ROT_SURFACE_MS, EARTH_SHELLS, G0, MU_KM3


def rocket_dv(isp_s: float, m0_t: float, mf_t: float) -> float:
    return isp_s * G0 * math.log(m0_t / mf_t)


def propellant_for_dv(isp_s: float, m0_t: float, dv_ms: float) -> float:
    """m_prop = m0 * (1 - exp(-dv / (Isp g0)))."""
    return m0_t * (1 - math.exp(-dv_ms / (isp_s * G0)))


def payload_for_dv(isp_s: float, dry_t: float, prop_t: float, dv_ms: float) -> float:
    """Max payload a single stage (dry + full tanks) can push through dv. Negative => infeasible."""
    R = math.exp(dv_ms / (isp_s * G0))
    # (dry + prop + P) / (dry + P) = R  =>  P = (dry + prop - R*dry) / (R - 1)
    return (dry_t + prop_t - R * dry_t) / (R - 1)


def v_circ_ms(mu_km3: float, r_km: float) -> float:
    return math.sqrt(mu_km3 / r_km) * 1000.0


def oberth_dv_ms(v_inf_ms: float, mu_km3: float, r_p_km: float) -> float:
    """dv = sqrt(v_inf^2 + v_esc^2) - v_circ from a circular parking orbit of radius r_p."""
    vc = v_circ_ms(mu_km3, r_p_km)
    return math.sqrt(v_inf_ms ** 2 + 2 * vc ** 2) - vc


def plane_change_dv_ms(v_ms: float, dinc_deg: float) -> float:
    return 2 * v_ms * math.sin(math.radians(abs(dinc_deg)) / 2)


def hohmann_dv_ms(mu_km3: float, r1_km: float, r2_km: float, dinc_deg: float = 0.0) -> dict:
    """Two-burn Hohmann with the plane change done at the slower (higher) burn, combined vectorially."""
    v1 = v_circ_ms(mu_km3, r1_km)
    v2 = v_circ_ms(mu_km3, r2_km)
    at = 0.5 * (r1_km + r2_km)
    vp = math.sqrt(mu_km3 * (2 / r1_km - 1 / at)) * 1000
    va = math.sqrt(mu_km3 * (2 / r2_km - 1 / at)) * 1000
    hi_first = r1_km > r2_km
    di = math.radians(dinc_deg)
    if hi_first:  # descending: plane change on first burn (at r1, the high one)
        b1 = math.sqrt(v1 ** 2 + vp ** 2 - 2 * v1 * vp * math.cos(di))
        b2 = abs(v2 - va)
    else:
        b1 = abs(vp - v1)
        b2 = math.sqrt(va ** 2 + v2 ** 2 - 2 * va * v2 * math.cos(di))
    tof_h = math.pi * math.sqrt(at ** 3 / mu_km3) / 3600
    return {"dv1_ms": b1, "dv2_ms": b2, "dv_total_ms": b1 + b2, "tof_hours": tof_h}


def earth_ascent_dv_estimate(alt_km: float, lat_deg: float, az_deg: float, inc_target_deg: float | None = None,
                             losses_ms: float = 1650.0) -> dict:
    """Surface -> circular orbit estimate: v_circ + gravity/drag/steering losses - rotational assist
    + plane change to the target shell. `losses_ms` ~1.5-1.9 km/s for Earth; calibrate it from your
    team's flight_playback delta_v_expended_ms."""
    R = BODIES["earth"]["R_km"]
    vc = v_circ_ms(MU_KM3["earth"], R + alt_km)
    v_rot = EARTH_ROT_SURFACE_MS * math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    inc = math.degrees(math.acos(max(-1, min(1, math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))))))
    dv_plane = plane_change_dv_ms(vc, inc - inc_target_deg) if inc_target_deg is not None else 0.0
    return {"v_circ_ms": vc, "losses_ms": losses_ms, "v_rot_ms": v_rot, "inc_achieved_deg": inc,
            "dv_plane_ms": dv_plane, "dv_total_ms": vc + losses_ms - v_rot + dv_plane}


def shell_to_shell_dv(from_node: str, to_node: str) -> dict:
    _, a1, i1 = EARTH_SHELLS[from_node]
    _, a2, i2 = EARTH_SHELLS[to_node]
    return hohmann_dv_ms(MU_KM3["earth"], a1, a2, i2 - i1)


def light_lag_ticks(light_time_s: float) -> int:
    """Round-trip command lag in ticks: ceil(2 * light_time_s / 31104)."""
    return math.ceil(2 * light_time_s / 31_104.0)
