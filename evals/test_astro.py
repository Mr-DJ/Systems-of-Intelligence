from __future__ import annotations

import math

import pytest

from ground_segment import astro, lambert, twobody

MU_EARTH = 3.986004418e14


def test_azimuth_scanner_matches_cookbook_example():
    az, v_rot, dv_plane = astro.evaluate_earth_azimuth(28.57, 35.0, 120.0, 51.64)
    assert 35.0 <= az <= 120.0
    assert v_rot == pytest.approx(288.83, abs=0.05)
    assert dv_plane == pytest.approx(3.95, abs=0.05)


def test_kepler_solver_roundtrip():
    ecc = 0.15
    mean = 1.234
    e_anom = astro.solve_kepler_e(mean, ecc)
    assert e_anom - ecc * math.sin(e_anom) == pytest.approx(
        math.remainder(mean, math.tau), abs=1e-12
    )


def test_kepler_position_circular_radius():
    elem = {
        "semi_major_axis_km": 7000.0,
        "eccentricity": 0.0,
        "mean_anomaly_epoch_deg": 0.0,
        "orbital_period_hours": 1.62,
        "inclination_deg": 0.0,
        "lon_asc_node_deg": 0.0,
        "arg_periapsis_deg": 0.0,
    }
    x, y, z = astro.kepler_position_km(elem, 0)
    assert math.sqrt(x * x + y * y + z * z) == pytest.approx(7000.0, rel=1e-9)


def test_lambert_solution_hits_the_target():
    r1 = (7.0e6, 0.0, 0.0)
    r2 = (0.0, 8.0e6, 0.0)
    tof = 1800.0
    v1, _ = lambert.lambert(MU_EARTH, r1, r2, tof, prograde=True)
    r_final, _ = twobody.propagate_rk4(r1, v1, tof, MU_EARTH, dt_s=5.0)
    assert math.dist(r_final, r2) < 5_000.0
