"""The engine cutoff must hold on the server's orbit rule, not only on the script's own arithmetic (issue #99).

Heavy-3S stand run, tick 3703 (issue #54): the script cut off at its own perigee of 160 km and the server reported
151.7 km, 6.7 km above the 145 km rule. A script mu about 0.07% below the server's does exactly that.

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import sim_ascent

FLIGHT = Path(__file__).resolve().parents[2] / "flight_sw"
# (script, vehicle, payload t, latitude, azimuth)
CASES = [("ascent_h3s_v1.py", "heavy3s", 11.6, -2.37, 61.5),
         ("ascent_v2.py", None, 11.95, 69.294, -20.0),
         ("ascent_v3.py", None, 11.95, 69.294, -20.0)]


def _fly(script, vehicle, payload, lat, az, step=None, **kw):
    veh = sim_ascent.heavy_3s() if vehicle == "heavy3s" else None
    return sim_ascent.fly(step or sim_ascent.load_step(FLIGHT / script), lat=lat, az=az, payload=payload, vehicle=veh,
                          t_max=2500.0, **kw)


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
@pytest.mark.parametrize("g_scale", [1.0, 0.9993, 0.9986, 1.0007])
def test_cutoff_perigee_follows_the_servers_figure(script, vehicle, payload, lat, az, g_scale):
    """With the server's periapsis_m in the telemetry, a wrong script mu must not move the cutoff."""
    res = _fly(script, vehicle, payload, lat, az, telem_g_scale=g_scale)
    assert res["outcome"] == "orbit_achieved", {k: res.get(k) for k in ("outcome", "t", "peri_km", "apo_km")}
    assert res["peri_km"] >= 160.0, res["peri_km"]
    assert res["missed_cutoff_steps"] <= 30


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_blind_cutoff_with_a_low_mu_is_still_inside_the_rule(script, vehicle, payload, lat, az):
    """No server apsides and every gravity hint 0.14% low (the worst seen today): still at least 147 km."""
    res = _fly(script, vehicle, payload, lat, az, telem_g_scale=0.9986, server_apsides=False)
    assert res["outcome"] == "orbit_achieved"
    assert res["peri_km"] >= 147.0, res["peri_km"]


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_documented_layout_cuts_off_with_margin(script, vehicle, payload, lat, az):
    res = _fly(script, vehicle, payload, lat, az, telem_layout="v18.4")
    assert res["outcome"] == "orbit_achieved" and res["peri_km"] >= 160.0


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_junk_server_apsides_are_ignored(script, vehicle, payload, lat, az):
    """A server figure far from the script's own (here 0) must not block the cutoff."""
    base = sim_ascent.load_step(FLIGHT / script)

    def junk(telem, mem):
        return base(dict(telem, periapsis_m=0.0, apoapsis_m=0.0), mem)

    res = _fly(script, vehicle, payload, lat, az, step=junk)
    assert res["outcome"] == "orbit_achieved" and res["peri_km"] >= 160.0


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_a_wrong_local_gravity_reading_cannot_block_the_cutoff(script, vehicle, payload, lat, az):
    """If local_g_ms2 is not mu / r^2 (here 2.3% high), using it for mu would hide every valid orbit."""
    base = sim_ascent.load_step(FLIGHT / script)

    def odd_local_g(telem, mem):
        return base(dict(telem, local_g_ms2=telem["local_g_ms2"] * 1.023), mem)

    for apsides in (True, False):
        res = _fly(script, vehicle, payload, lat, az, step=odd_local_g, server_apsides=apsides)
        assert res["outcome"] == "orbit_achieved" and res["peri_km"] >= 160.0, (apsides, res["outcome"])


def _server_apsides(transform):
    """Wrap step() so the server's apsides arrive transformed: a different meaning or a biased value."""
    def make(script):
        base = sim_ascent.load_step(FLIGHT / script)

        def wrapped(telem, mem):
            t = dict(telem)
            if "periapsis_m" in t:
                t["periapsis_m"], t["apoapsis_m"] = transform(t["periapsis_m"], t["apoapsis_m"])
            return base(t, mem)
        return wrapped
    return make


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_server_apsides_measured_from_the_body_centre_do_not_block_the_cutoff(script, vehicle, payload, lat, az):
    """If the live keys are radii, not altitudes, they are 6,371 km off: they must be ignored, not adopted."""
    step = _server_apsides(lambda p, a: (p + 6371000.0, a + 6371000.0))(script)
    for seed in (None, 3):
        res = _fly(script, vehicle, payload, lat, az, step=step, telem_g_scale=0.9993, seed=seed,
                   stage_disp=0.05 if seed is not None else 0.0)
        assert res["outcome"] == "orbit_achieved", {k: res.get(k) for k in ("outcome", "t", "peri_km", "apo_km")}
        assert res["peri_km"] >= 150.0


@pytest.mark.parametrize("script, vehicle, payload, lat, az", CASES)
def test_server_apsides_that_read_70_km_high_cannot_bring_the_cutoff_forward(script, vehicle, payload, lat, az):
    """A server figure far above ours must never be the one the cutoff is taken on (true perigee was 101 km)."""
    step = _server_apsides(lambda p, a: (p + 70000.0, a + 70000.0))(script)
    for seed in (None, 3):
        res = _fly(script, vehicle, payload, lat, az, step=step, telem_g_scale=0.9993, seed=seed,
                   stage_disp=0.05 if seed is not None else 0.0)
        assert res["outcome"] == "orbit_achieved", {k: res.get(k) for k in ("outcome", "t", "peri_km", "apo_km")}
        assert res["peri_km"] >= 150.0


def test_heavy3s_gap_case_from_the_red_team_ends_in_orbit():
    """Issue #99: 13 t, +/-7% stage dispersion, azimuth -20, seed 3 ran on to apoapsis 2,606 km with no cutoff."""
    res = _fly("ascent_h3s_v1.py", "heavy3s", 13.0, 69.294, -20.0, seed=3, stage_disp=0.07)
    assert res["outcome"] == "orbit_achieved", {k: res.get(k) for k in ("outcome", "t", "peri_km", "apo_km")}


def test_sim_rejects_a_command_outside_the_ascent_contract():
    res = sim_ascent.fly(lambda telem, mem: {"throttle": 1.0, "pitch_deg": 90.0, "gimbal": 1.0}, az=-20.0, t_max=5.0)
    assert res["outcome"] == "bad_command"
    res = sim_ascent.fly(lambda telem, mem: {"throttle": 1.0, "pitch_deg": 120.0}, az=-20.0, t_max=5.0)
    assert res["outcome"] == "bad_command"
