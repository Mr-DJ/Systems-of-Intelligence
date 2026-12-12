"""Dev 4 local checks for astro.py lifter reach (offer to the Evaluator as evals/test_dev4_reach.py)."""
import pytest

from ground_segment import astro as A

ANDOYA = (69.294, -20.0, 95.0)


def test_lifter_dv_falls_with_payload():
    assert A.lifter_dv_ms(0.0) > A.lifter_dv_ms(5.0) > A.lifter_dv_ms(13.5) > 9000


def test_max_payload_inverts_orbit_dv_left():
    for need in (500.0, 1500.0, 3000.0):
        p = A.max_payload_t(need)
        assert A.orbit_dv_left_ms(p) == pytest.approx(need, abs=1.0)
    assert A.max_payload_t(1e6) == 0.0


def test_isp_matches_telemetry_blueprint():
    s1, s2 = A.STARTER_LIFTER_MK1["stages"]
    assert A.isp_vac_s(s1["propellant"], s1["eps"]) == pytest.approx(356.558, abs=0.01)
    assert A.isp_vac_s(s2["propellant"], s2["eps"]) == pytest.approx(463.791, abs=0.01)


def test_equatorial_geo_is_launch_leg_plus_transfer():
    r = A.shell_need_ms(0.0, 90.0, 90.0, "geo_ring")
    assert r["via"] == "leo_equatorial"
    leg = A.launch_leg(0.0, 90.0, 90.0, "leo_equatorial")
    xfer = A.transfer_dv_ms("leo_equatorial", "geo_ring")
    assert r["dv_need_ms"] == pytest.approx(leg["dv_need_ms"] + xfer["dv_total_ms"], rel=1e-9)


def test_high_shells_go_through_a_launch_shell():
    for shell in ("meo_ring", "geo_ring"):
        assert A.shell_need_ms(*ANDOYA, shell)["via"] in A.LAUNCH_SHELLS


def test_andoya_sso_at_corridor_edge_and_geo_out_of_reach():
    rows = {r["shell"]: r for r in A.reach_table(*ANDOYA, payload_t=6.8)}
    assert rows["sso_polar"]["azimuth_deg"] == pytest.approx(-20.0)
    assert rows["sso_polar"]["fits"]
    assert not rows["geo_ring"]["fits"]          # frame_orbital 3.0 t + solar_power_transmitter 3.8 t
