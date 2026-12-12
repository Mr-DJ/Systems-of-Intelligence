"""flight_sw/ascent_h3h_v2.py: the geo_campaign ascent with more perigee margin than gnc-39926.

Live H3H/GC rockets flown on gnc-39926 (the 160 km SECO_PERI build of ascent_h3s_v1) reached leo_equatorial at
154-157 km and once at 145.0 km, on the server's 145 km line. The sim reproduces that build at 151-155 km when the
script reads mu 0.07% low (telem_g_scale 0.9993, the tick-3703 stand offset) and gets no server apsides. v2 must
keep >= 170 km under that same bias, at Alcantara, on every seed, for a negligible Stage 3 delta-v cost.

  .venv/bin/python -m pytest evals/test_ascent_h3h_v2.py -q
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tools import sim_ascent

ROOT = Path(__file__).resolve().parents[1]
V2 = ROOT / "flight_sw" / "ascent_h3h_v2.py"
V1 = ROOT / "flight_sw" / "ascent_h3s_v1.py"
ALCANTARA = dict(lat=-2.37, az=61.5, elev=50.0)
# worst telemetry case seen live: no server apsides, script mu 0.07% low
BIASED = dict(telem_layout="live", telem_g_scale=0.9993, server_apsides=False)


def _fly(script, payload, seed, stage_disp=0.03, wind=0.0, **kw):
    return sim_ascent.fly(sim_ascent.load_step(script), payload=payload, seed=seed, stage_disp=stage_disp,
                          live_shear=wind, vehicle=sim_ascent.heavy_3s(), t_max=2500.0, **ALCANTARA, **kw)


def test_v2_passes_the_vm_lint():
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "lint_vm.py"), str(V2), "step"],
                         capture_output=True, text=True, cwd=ROOT)
    assert out.returncode == 0, out.stdout + out.stderr
    assert len(V2.read_bytes()) <= 24_576


@pytest.mark.parametrize("payload", [0.0, 11.6, 20.0])
def test_v2_keeps_170_km_perigee_under_the_live_mu_bias(payload):
    res = [_fly(V2, payload, sd, **BIASED) for sd in range(50)]
    bad = [(sd, r["outcome"]) for sd, r in enumerate(res) if r["outcome"] != "orbit_achieved"]
    assert bad == []
    assert min(r["peri_km"] for r in res) >= 170.0
    assert max(r["ecc"] for r in res) < 0.2


@pytest.mark.parametrize("payload", [11.6, 20.0])
def test_v2_perigee_margin_costs_under_20_ms_of_stage_3_dv(payload):
    for sd in range(10):
        dv1 = _fly(V1, payload, sd, **BIASED)["dv_left_ms"]
        dv2 = _fly(V2, payload, sd, **BIASED)["dv_left_ms"]
        assert dv1 - dv2 < 20.0, (sd, dv1, dv2)


@pytest.mark.parametrize("payload, stage_disp", [(11.6, 0.05), (11.6, 0.07), (20.0, 0.05)])
def test_v2_always_ends_in_a_valid_orbit_under_stage_dispersion(payload, stage_disp):
    bad = []
    for wind in (0.0, 25.0):
        for seed in range(20):
            r = _fly(V2, payload, seed, stage_disp=stage_disp, wind=wind, **BIASED)
            if r["outcome"] != "orbit_achieved" or r["peri_km"] < 150.0:
                bad.append((seed, wind, r["outcome"], round(r["peri_km"], 1)))
    assert bad == []
