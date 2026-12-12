"""Gate 2 for Heavy-3S (issue #54): flight_sw/ascent_h3s_v1.py reaches orbit in the local sim with enough
Stage 3 propellant left for the transfer, and behaves safely if the server ignores the second stage_sep."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tools import lint_vm, sim_ascent  # noqa: E402

SCRIPT = ROOT / "flight_sw" / "ascent_h3s_v1.py"
DV_NEEDED_MS = 5400.0  # top of the 4.9-5.4 km/s band for EML-4 / gateway (#54)


def _fly(step=None, **kw):
    kw.setdefault("az", -20.0)
    return sim_ascent.fly(step or sim_ascent.load_step(SCRIPT), vehicle=sim_ascent.heavy_3s(), **kw)


def test_vm_lint_passes():
    errors, _warnings = lint_vm.lint_vm_report(SCRIPT, "step")
    assert errors == []


def test_heavy3s_masses_match_the_blueprint_receipt():
    veh = sim_ascent.VEHICLES["heavy3s"]()
    dry = sum(s["dry"] for s in veh["stages"]) + veh["fairing_t"] + veh["bus_t"]
    assert dry == pytest.approx(93.7, abs=0.05)  # receipt: dry=93.7t
    assert sum(s["prop"] for s in veh["stages"]) == pytest.approx(1070.0)  # receipt: prop=1070.0t


def test_mk1_is_still_the_default_vehicle():
    assert sim_ascent.VEHICLES["mk1"]() is None  # fly(vehicle=None) is the Mk-I
    step = sim_ascent.load_step(ROOT / "flight_sw" / "ascent_v2.py")
    plain = sim_ascent.fly(step, az=-20.0, payload=12.5, seed=3)
    zero_disp = sim_ascent.fly(sim_ascent.load_step(ROOT / "flight_sw" / "ascent_v2.py"), az=-20.0, payload=12.5,
                               seed=3, stage_disp=0.0)
    assert plain["outcome"] == "orbit_achieved" and plain["stage"] == 1
    assert plain["s2_fuel_left"] == zero_disp["s2_fuel_left"]  # stage_disp=0 changes nothing


@pytest.mark.parametrize("wind", [0.0, 25.0])
def test_8t_reaches_orbit_with_transfer_dv_under_stage_dispersion(wind):
    for seed in range(6):
        res = _fly(payload=8.0, seed=seed, live_shear=wind, stage_disp=0.03)
        assert res["outcome"] == "orbit_achieved", res
        assert res["stage"] == 2
        assert res["peri_km"] >= 145.0 and res["ecc"] < 0.22
        assert res["dv_left_ms"] > DV_NEEDED_MS
        assert res["peak_q"] < 52_000.0


def test_three_stage_events_in_order():
    res = _fly(payload=8.0)
    seps = [e for e in res["events"] if "stage sep" in e]
    assert len(seps) == 2 and " S1 " in seps[0] and " S2 " in seps[1]


def test_ignored_second_stage_sep_cuts_off_instead_of_flying_on():
    base = sim_ascent.load_step(SCRIPT)
    mem_seen = {}

    def server_ignores_second_sep(telem, mem):
        cmd = base(telem, mem)
        mem_seen.update(mem)
        if telem["stage_idx"] == 1 and cmd.get("stage_sep"):
            cmd = dict(cmd, stage_sep=False)
        return cmd

    res = _fly(server_ignores_second_sep, payload=8.0)
    assert res["outcome"] == "seco_outside_envelope"  # a clean engine cutoff, not a script error or a hang
    assert res["stage"] == 1
    assert mem_seen.get("sep_failed") == 1
