"""Ascent programs must fly whichever telemetry layout the server sends.

A $2,000 stand run of ascent_h3s_v1 ended at T+0 with KeyError 'body_mu_m3_s2' (issue #54). The live server's
v18.3 contract lists body_g_ms2 / gravity_ms2 and body_radius_m but not body_mu_m3_s2, although that key was
served earlier the same day. Each program now reads mu through body_mu(telem), which cannot raise.
"""
from pathlib import Path

import pytest

from tools import sim_ascent

ROOT = Path(__file__).resolve().parents[2]
MU_EARTH = 3.986004418e14
PROGRAMS = ["ascent_v1.py", "ascent_v2.py", "ascent_v3.py", "ascent_h3s_v1.py"]
LAYOUTS = {
    "v18.4 (mu present)": (),
    "v18.3 (no mu)": ("body_mu_m3_s2",),
    "no mu, no body_g_ms2": ("body_mu_m3_s2", "body_g_ms2"),
    "no mu, no gravity keys": ("body_mu_m3_s2", "body_g_ms2", "gravity_ms2"),
    "no mu, no gravity, no radius": ("body_mu_m3_s2", "body_g_ms2", "gravity_ms2", "body_radius_m"),
}


def _without(step, dropped):
    def wrapped(telem, mem):
        return step({k: v for k, v in telem.items() if k not in dropped}, mem)
    return wrapped


def _fly(program, dropped):
    step = _without(sim_ascent.load_step(ROOT / "flight_sw" / program), dropped)
    if program == "ascent_h3s_v1.py":
        return sim_ascent.fly(step, az=-20.0, payload=11.95, vehicle=sim_ascent.heavy_3s(), t_max=2500.0)
    return sim_ascent.fly(step, az=-20.0, payload=12.5)


# flight_sw/ascent_v1.py does not reach orbit in the local sim on main either (rud_unfaired_heating), so for it
# the check is only that a missing key changes nothing; the other three must reach orbit.
REACHES_ORBIT_IN_SIM = {"ascent_v2.py", "ascent_v3.py", "ascent_h3s_v1.py"}


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize("layout", list(LAYOUTS))
def test_ascent_flies_the_same_under_every_telemetry_layout(program, layout):
    res = _fly(program, LAYOUTS[layout])
    assert res["outcome"] != "script_error", f"{program} with {layout} raised"
    if program in REACHES_ORBIT_IN_SIM:
        assert res["outcome"] == "orbit_achieved", f"{program} with {layout}: {res['outcome']}"
    else:
        assert res["outcome"] == _fly(program, ())["outcome"]


@pytest.mark.parametrize("program", PROGRAMS)
def test_no_program_indexes_the_mu_key_directly(program):
    src = (ROOT / "flight_sw" / program).read_text()
    assert 'telem["body_mu_m3_s2"]' not in src and "telem['body_mu_m3_s2']" not in src


def test_body_mu_fallbacks_agree_with_earth():
    ns = {}
    src = (ROOT / "flight_sw" / "ascent_h3s_v1.py").read_text()
    start = src.index("def body_mu(telem):")
    exec(src[start:src.index("\n\n\n", start)], ns)
    body_mu = ns["body_mu"]
    assert body_mu({"body_mu_m3_s2": MU_EARTH}) == MU_EARTH
    assert body_mu({"body_g_ms2": MU_EARTH / 6371000.0 ** 2, "body_radius_m": 6371000.0}) == pytest.approx(MU_EARTH, rel=1e-9)
    assert body_mu({"gravity_ms2": 9.80665, "body_radius_m": 6371000.0}) == pytest.approx(MU_EARTH, rel=0.002)
    assert body_mu({}) == pytest.approx(MU_EARTH, rel=1e-9)
