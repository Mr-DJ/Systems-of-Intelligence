"""Dev 4 local checks for astro.py lifter reach (offer to the Evaluator as evals/test_dev4_reach.py)."""
import math

import pytest

from ground_segment import astro as A

ANDOYA = (69.294, -20.0, 95.0)


def test_lifter_dv_falls_with_payload():
    assert A.lifter_dv_ms(0.0) > A.lifter_dv_ms(5.0) > A.lifter_dv_ms(13.5) > 9000


def test_max_payload_inverts_lifter_dv():
    for need in (9000.0, 11000.0, 12500.0):
        p = A.max_payload_t(need)
        assert A.lifter_dv_ms(p) == pytest.approx(need, abs=0.5)
    assert A.max_payload_t(1e6) == 0.0


def test_isp_matches_telemetry_blueprint():
    s1, s2 = A.STARTER_LIFTER_MK1["stages"]
    assert A.isp_vac_s(s1["propellant"], s1["eps"]) == pytest.approx(356.558, abs=0.01)
    assert A.isp_vac_s(s2["propellant"], s2["eps"]) == pytest.approx(463.791, abs=0.01)


def test_equatorial_geo_is_parking_plus_hohmann():
    r = A.dv_to_shell_ms(0.0, 90.0, 90.0, "geo_ring", losses_ms=0.0)
    v_park = A.v_circ_ms(A.MU_KM3["earth"], 6371.0 + A.PARKING_ALT_KM)
    xfer = A.hohmann_dv_ms(A.MU_KM3["earth"], 6371.0 + A.PARKING_ALT_KM, A.SHELL_A_KM["geo_ring"], 0.2)
    assert r["dv_ms"] == pytest.approx(v_park - A.V_EQ_EARTH + xfer["dv_total_ms"], rel=1e-9)


def test_high_shells_never_use_direct_formula():
    for shell in ("meo_ring", "geo_ring"):
        assert A.dv_to_shell_ms(*ANDOYA, shell)["route"].startswith("park")


def test_andoya_sso_at_corridor_edge_and_geo_out_of_reach():
    rows = {r["shell"]: r for r in A.reach_table(*ANDOYA, payload_t=6.8)}
    assert rows["sso_polar"]["azimuth_deg"] == pytest.approx(-20.0)
    assert rows["sso_polar"]["fits"]
    assert not rows["geo_ring"]["fits"]          # frame_orbital 3.0 t + solar_power_transmitter 3.8 t
