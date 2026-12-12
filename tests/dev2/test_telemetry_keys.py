"""Flight programs must not read telemetry keys the live server does not send (issue #54, gate 3).

The stand run at tick 2903 failed at T+0 with KeyError: 'body_mu_m3_s2' and cost $2,000: the live server
(SKILL.md v18.3) has no such key, although the v18.4 documents we downloaded list it and it worked this morning.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import lint_vm, sim_ascent, sim_landing

ROOT = Path(__file__).resolve().parents[2]
FLIGHT = ROOT / "flight_sw"
ASCENTS = [("ascent_v2.py", None, 12.5), ("ascent_v3.py", None, 11.95), ("ascent_h3s_v1.py", "heavy3s", 8.0)]


def _vehicle(name):
    return sim_ascent.heavy_3s() if name == "heavy3s" else None


def test_live_layout_is_the_default_and_has_no_mu():
    seen = {}

    def spy(telem, mem):
        seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_ascent.fly(spy, az=-20.0, t_max=1.0)
    assert "body_mu_m3_s2" not in seen
    assert seen["body_g_ms2"] == pytest.approx(9.80665) and seen["gravity_ms2"] == seen["body_g_ms2"]
    assert seen["local_g_ms2"] == pytest.approx(9.80665, rel=1e-3)
    assert set(seen) <= lint_vm.LIVE_TELEM_KEYS, sorted(set(seen) - lint_vm.LIVE_TELEM_KEYS)


def test_documented_layout_still_sends_mu():
    seen = {}

    def spy(telem, mem):
        seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_ascent.fly(spy, az=-20.0, t_max=1.0, telem_layout="v18.4")
    assert seen["body_mu_m3_s2"] == pytest.approx(sim_ascent.MU)


def test_landing_sim_sends_only_live_keys():
    seen = {}

    def spy(telem, mem):
        seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_landing.fly(spy, t_max=1.0)
    assert set(seen) <= lint_vm.LIVE_TELEM_KEYS, sorted(set(seen) - lint_vm.LIVE_TELEM_KEYS)


@pytest.mark.parametrize("script, vehicle, payload", ASCENTS)
@pytest.mark.parametrize("layout", ["live", "v18.4"])
def test_ascent_programs_reach_orbit_on_both_telemetry_layouts(script, vehicle, payload, layout):
    res = sim_ascent.fly(sim_ascent.load_step(FLIGHT / script), az=-20.0, payload=payload, vehicle=_vehicle(vehicle),
                         t_max=2500.0, telem_layout=layout)
    assert res["outcome"] == "orbit_achieved", {k: res.get(k) for k in ("outcome", "t", "peri_km", "apo_km")}
    assert res["peri_km"] >= 150.0


@pytest.mark.parametrize("script", ["ascent_v1.py", "ascent_v2.py", "ascent_v3.py", "ascent_h3s_v1.py"])
def test_ascent_programs_survive_telemetry_without_any_gravity_key(script):
    """No body_mu_m3_s2, no body_g_ms2, no gravity_ms2, no local_g_ms2: the script must still return a command."""
    seen = {}

    def spy(telem, mem):
        seen.update(telem)
        return {"throttle": 0.0, "pitch_deg": 90.0}

    sim_ascent.fly(spy, az=-20.0, t_max=1.0)
    for key in ("body_mu_m3_s2", "body_g_ms2", "gravity_ms2", "local_g_ms2"):
        seen.pop(key, None)
    cmd = sim_ascent.load_step(FLIGHT / script)(seen, {})
    assert 0.0 <= cmd["throttle"] <= 1.0 and -90.0 <= cmd["pitch_deg"] <= 90.0


def test_lint_rejects_a_hard_read_of_a_key_the_live_server_lacks(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text('def step(telem, mem):\n    mu = telem["body_mu_m3_s2"]\n    return {"throttle": 0.0, "pitch_deg": 0.0}\n')
    errors, _ = lint_vm.lint_vm_report(bad, "step")
    assert any("body_mu_m3_s2" in e for e in errors)
    ok = tmp_path / "ok.py"
    ok.write_text('def step(telem, mem):\n    mu = telem.get("body_mu_m3_s2", 0.0)\n    r = telem["r_m"]\n'
                  '    return {"throttle": 0.0, "pitch_deg": 0.0}\n')
    errors, warnings = lint_vm.lint_vm_report(ok, "step")
    assert errors == []
    assert any("body_mu_m3_s2" in w for w in warnings)


def test_every_flight_program_reads_only_live_keys():
    for path in sorted(FLIGHT.glob("*.py")):
        if "site" in path.name:
            continue
        assert lint_vm.lint_vm_source(path, "step") == [], path.name
