"""Earth launch azimuth solver.

cos(inc_achieved) = cos(lat) * sin(az); dv_plane = 2 v_orb sin(|inc_achieved - inc_target| / 2);
v_rot = 465.1 cos(lat) sin(az). launch_azimuth_deg must lie inside [min_azimuth_deg, max_azimuth_deg].
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict

from .constants import EARTH_ROT_SURFACE_MS, EARTH_SHELLS, MU_KM3


@dataclass
class AzimuthSolution:
    spaceport_id: str
    target_node: str
    launch_azimuth_deg: float
    inc_achieved_deg: float
    inc_target_deg: float
    dv_plane_ms: float
    v_rot_ms: float
    dv_penalty_ms: float   # plane change minus rotational assist (relative score; lower is better)

    def as_dict(self) -> dict:
        return asdict(self)


def inclination_for(lat_deg: float, az_deg: float) -> float:
    c = math.cos(math.radians(lat_deg)) * math.sin(math.radians(az_deg))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def solve_azimuth(spaceport: dict, target_node: str, inc_target_deg: float | None = None,
                  a_km: float | None = None, step_deg: float = 0.05) -> AzimuthSolution:
    """Choose the in-corridor azimuth minimising (plane-change dv - rotational assist)."""
    if inc_target_deg is None or a_km is None:
        alt, a, inc = EARTH_SHELLS[target_node]
        inc_target_deg = inc if inc_target_deg is None else inc_target_deg
        a_km = a if a_km is None else a_km
    lat = float(spaceport["lat_deg"])
    lo, hi = float(spaceport["min_azimuth_deg"]), float(spaceport["max_azimuth_deg"])
    v_orb = math.sqrt(MU_KM3["earth"] / a_km) * 1000.0
    best = None
    # Analytic candidates first (exact inclination match), then a dense scan for the corridor-limited case.
    cands = []
    c = math.cos(math.radians(inc_target_deg)) / max(1e-9, math.cos(math.radians(lat)))
    if -1.0 <= c <= 1.0:
        a1 = math.degrees(math.asin(c))
        for az in (a1, 180.0 - a1, a1 % 360.0, (180.0 - a1) % 360.0):
            cands.append(az % 360.0)
    n = int(max(1, (hi - lo) / step_deg))
    cands += [lo + (hi - lo) * i / n for i in range(n + 1)]
    for az in cands:
        if not (lo - 1e-9 <= az <= hi + 1e-9):
            continue
        inc = inclination_for(lat, az)
        dv_plane = 2 * v_orb * math.sin(math.radians(abs(inc - inc_target_deg)) / 2)
        v_rot = EARTH_ROT_SURFACE_MS * math.cos(math.radians(lat)) * math.sin(math.radians(az))
        score = dv_plane - v_rot
        if best is None or score < best.dv_penalty_ms - 1e-9:
            best = AzimuthSolution(spaceport["id"], target_node, round(az, 3), inc, inc_target_deg,
                                   dv_plane, v_rot, score)
    if best is None:
        raise ValueError(f"empty azimuth corridor at {spaceport['id']}")
    return best


def rank_targets(spaceport: dict) -> list[AzimuthSolution]:
    """All Earth shells from this spaceport, cheapest first."""
    return sorted((solve_azimuth(spaceport, n) for n in EARTH_SHELLS), key=lambda s: s.dv_penalty_ms)
