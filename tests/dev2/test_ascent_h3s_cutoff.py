"""flight_sw/ascent_h3s_v1.py must always end in an engine cutoff inside a valid orbit (issue #67).

A weak Stage 3 circularises low: perigee stops rising while apoapsis climbs. Without a cutoff for that case the
script burns Stage 3 dry, and the server has no automatic cutoff.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import sim_ascent

SCRIPT = Path(__file__).resolve().parents[2] / "flight_sw" / "ascent_h3s_v1.py"


def _fly(payload, seed, wind, stage_disp):
    return sim_ascent.fly(sim_ascent.load_step(SCRIPT), az=-20.0, payload=payload, vehicle=sim_ascent.heavy_3s(),
                          t_max=2500.0, seed=seed, live_shear=wind, stage_disp=stage_disp)


def test_weak_stage_3_still_cuts_off_in_a_valid_orbit():
    """Seed 3 at +/-5% draws a weak Stage 3; before the fix it burned Stage 3 dry with the 11.95 t kit."""
    res = _fly(11.95, 3, 0.0, 0.05)
    assert res["outcome"] == "orbit_achieved", {k: res[k] for k in ("outcome", "t", "peri_km", "apo_km")}
    assert res["peri_km"] >= 147.0 and res["ecc"] < 0.2
    assert res["fuel_left"][2] > 20.0


# 13 t is above anything planned (8 t station or the 11.95 t kit); at +/-7% it still loses 2 of 40, so it is
# only gated at +/-5%.
@pytest.mark.parametrize("payload, stage_disp", [(8.0, 0.05), (8.0, 0.07), (9.8, 0.05), (9.8, 0.07),
                                                 (11.95, 0.05), (11.95, 0.07), (13.0, 0.05)])
def test_every_flight_ends_in_orbit_under_stage_dispersion(payload, stage_disp):
    bad = []
    for wind in (0.0, 25.0):
        for seed in range(20):
            res = _fly(payload, seed, wind, stage_disp)
            if res["outcome"] != "orbit_achieved":
                bad.append((seed, wind, res["outcome"]))
    assert bad == []


def test_nominal_cutoff_is_unchanged():
    """The extra cutoff must not fire on a healthy flight: perigee at cutoff stays at or above 160 km."""
    for payload in (8.0, 11.95):
        res = sim_ascent.fly(sim_ascent.load_step(SCRIPT), az=-20.0, payload=payload, vehicle=sim_ascent.heavy_3s(),
                             t_max=2500.0)
        assert res["outcome"] == "orbit_achieved"
        assert res["peri_km"] >= 160.0 and res["apo_km"] < 300.0
