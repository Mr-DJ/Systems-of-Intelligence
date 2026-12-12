import math

from groundseg.astro import dv
from groundseg.astro.lambert import lambert
from groundseg.astro.launch import inclination_for, solve_azimuth


def test_lambert_matches_hohmann():
    mu = 398600.4418
    th = math.radians(179.0)
    r2 = (42164 * math.cos(th), 42164 * math.sin(th), 0.0)
    at = (6778 + 42164) / 2
    v1, _ = lambert((6778.0, 0.0, 0.0), r2, math.pi * math.sqrt(at ** 3 / mu), mu)
    dv1 = math.hypot(*v1) - math.sqrt(mu / 6778)
    assert abs(dv1 - dv.hohmann_dv_ms(mu, 6778, 42164)["dv1_ms"] / 1000) < 0.05


def test_rocket_equation_roundtrip():
    m_prop = dv.propellant_for_dv(342, 100.0, 3000.0)
    assert abs(dv.rocket_dv(342, 100.0, 100.0 - m_prop) - 3000.0) < 1e-6


def test_azimuth_hits_target_inclination_inside_corridor():
    sp = {"id": "x", "lat_deg": 28.573, "min_azimuth_deg": 35, "max_azimuth_deg": 120}
    s = solve_azimuth(sp, "leo_return")
    assert 35 <= s.launch_azimuth_deg <= 120
    assert abs(inclination_for(28.573, s.launch_azimuth_deg) - 51.64) < 0.05
