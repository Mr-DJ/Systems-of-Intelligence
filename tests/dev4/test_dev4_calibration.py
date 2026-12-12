"""Dev 4: the Mk-I ascent model calibrated to the two server stand runs (GitHub issue #30), the reach table and
kick-stage sizing in astro.py."""
import math

import pytest

from ground_segment import astro as A

ANDOYA = (69.294, -20.0, 95.0)


@pytest.mark.parametrize("payload_t,left_t", A.STAND_RUNS)
def test_stand_runs_reproduced(payload_t, left_t):
    assert A.s2_prop_left_t(payload_t) == pytest.approx(left_t, abs=0.5)
    assert A.s2_prop_left_t(payload_t) == pytest.approx(left_t, abs=0.02)  # two parameters, two points: exact


def test_stand_run_values_are_the_measured_ones():
    assert A.STAND_RUNS == ((0.0, 18.63), (12.5, 7.34))
    assert A.MK1_SECO_DRY_T == pytest.approx(34.05 - 7.34 - 12.5, abs=0.01)
    assert A.MK1_SECO_DRY_T == pytest.approx(32.83 - 18.63, abs=0.02)
    lif = A.STARTER_LIFTER_MK1
    assert lif["stages"][1]["dry_t"] + lif["bus_t"] == pytest.approx(A.MK1_SECO_DRY_T, abs=1e-6)


def test_constants_are_the_fit():
    base, k = A.fit_ascent_losses()
    assert A.ASCENT_LOSS_BASE_MS == pytest.approx(base, abs=0.05)
    assert A.S2_GRAVITY_LOSS_MS2 == pytest.approx(k, abs=1e-3)


def test_calibration_is_physical():
    assert 0.85 < A.S1_ISP_AVG_FACTOR < 1.0           # rules' backpressure, not fitted
    assert 0.0 < A.S2_GRAVITY_LOSS_MS2 < A.G0          # a fraction of g during the S2 burn
    assert 300.0 < A.ASCENT_LOSS_BASE_MS < 2000.0


def test_dv_left_matches_issue_30():
    assert A.orbit_dv_left_ms(0.0) == pytest.approx(3800.0, abs=50.0)
    assert A.orbit_dv_left_ms(9.8) == pytest.approx(1550.0, abs=50.0)
    assert A.orbit_dv_left_ms(12.5) == pytest.approx(1100.0, abs=50.0)
    assert A.orbit_dv_left_ms(9.8) - A.orbit_dv_left_ms(9.8, 620.0) == pytest.approx(230.0, abs=15.0)


def test_dv_left_formula_from_prop_left():
    left = A.s2_prop_left_t(9.8)
    dry = A.MK1_SECO_DRY_T + 9.8
    assert A.orbit_dv_left_ms(9.8) == pytest.approx(A.rocket_dv_ms(463.791, dry + left, dry), abs=1.0)


def test_rotational_assist_adds_dv_and_heavy_payload_misses_orbit():
    assert A.orbit_dv_left_ms(9.8, az_deg=90.0) > A.orbit_dv_left_ms(9.8, az_deg=-20.0)
    assert A.s2_prop_left_t(40.0) == 0.0
    assert A.orbit_dv_left_ms(40.0) < 0.0


def test_plane_angle_includes_node():
    assert A.plane_angle_deg(51.64, 30.0, 55.0, 30.0) == pytest.approx(3.36, abs=1e-6)
    assert A.plane_angle_deg(*A.SHELL_PLANE["sso_polar"], *A.SHELL_PLANE["meo_ring"]) == pytest.approx(52.76, abs=0.05)


def test_transfer_without_plane_change_is_hohmann():
    planes = {**A.SHELL_PLANE, "leo_return": (0.0, 0.0), "geo_ring": (0.0, 0.0)}
    x = A.transfer_dv_ms("leo_return", "geo_ring", planes)
    h = A.hohmann_dv_ms(A.MU_KM3["earth"], A.SHELL_A_KM["leo_return"], A.SHELL_A_KM["geo_ring"])
    assert x["dv_total_ms"] == pytest.approx(h["dv_total_ms"], rel=1e-9)
    tilted = A.transfer_dv_ms("sso_polar", "meo_ring")
    all_at_apogee = A.hohmann_dv_ms(A.MU_KM3["earth"], A.SHELL_A_KM["sso_polar"], A.SHELL_A_KM["meo_ring"],
                                    tilted["plane_angle_deg"])
    assert tilted["dv_total_ms"] <= all_at_apogee["dv_total_ms"]


CATALOG = {"nodes": [
    {"id": "meo_ring", "collision_risk_pct": 1.3, "orbital_elements": {"inc_deg": 55.0, "lon_asc_node_deg": 45.0}},
    {"id": "sso_polar", "collision_risk_pct": 100.0, "orbital_elements": {"inc_deg": 97.6, "lon_asc_node_deg": 78.0}},
    {"id": "moon", "collision_risk_pct": 0.0},
]}


def test_catalog_readers_are_pure():
    assert A.shell_collision_risk(CATALOG) == {"meo_ring": 1.3, "sso_polar": 100.0}
    assert A.shell_planes(CATALOG)["meo_ring"] == (55.0, 45.0)
    assert A.shell_planes(CATALOG)["geo_ring"] == A.SHELL_PLANE["geo_ring"]


def test_reach_table_columns_and_andoya_numbers():
    rows = {r["shell"]: r for r in A.reach_table(*ANDOYA, payload_t=9.8, risk=A.shell_collision_risk(CATALOG))}
    assert set(rows) == set(A.SHELL_A_KM)
    sso, meo = rows["sso_polar"], rows["meo_ring"]
    assert sso["collision_risk_pct"] == 100.0 and meo["collision_risk_pct"] == 1.3
    assert rows["geo_ring"]["collision_risk_pct"] is None
    assert sso["dv_avail_ms"] == pytest.approx(A.orbit_dv_left_ms(9.8), abs=1e-6)
    assert sso["fits"] and sso["max_payload_t"] == A.STARTER_LIFTER_MK1["cargo_capacity_t"]
    assert meo["via"] == "sso_polar" and meo["dv_need_ms"] > 5000.0
    assert meo["via_collision_risk_pct"] == 100.0 and sso["via_collision_risk_pct"] is None
    assert not meo["fits"] and meo["max_payload_t"] == 0.0
    empty = {r["shell"]: r for r in A.reach_table(*ANDOYA)}
    assert "fits" not in empty["sso_polar"]
    assert empty["sso_polar"]["dv_avail_ms"] == pytest.approx(A.orbit_dv_left_ms(0.0), abs=1e-6)


def test_size_stage_uses_rules_floor_and_isp():
    k = A.KICK_HYDROLOX
    s = A.size_stage_for_dv(9.8, 3000.0, k)
    assert s["isp_s"] == pytest.approx(A.isp_vac_s("hydrolox", 120.0))
    assert s["dry_t"] == pytest.approx(A.stage_dry_mass_floor_t("hydrolox", s["prop_t"], 1, 110.0, 120.0,
                                                                False, True), rel=1e-9)
    assert A.payload_for_dv_t(s["isp_s"], s["dry_t"], s["prop_t"], 3000.0) == pytest.approx(9.8, abs=1e-6)
    assert s["feasible"]
    assert not A.size_stage_for_dv(1.0, 40000.0, k)["feasible"]


def test_size_stack_splits_dv():
    st = A.size_stack_for_dv(2.0, 6000.0, [A.KICK_HYDROLOX, A.KICK_HYDROLOX, A.KICK_HYDROLOX])
    assert st["feasible"] and len(st["stages"]) == 3
    dv, top = 0.0, st["gross_t"]
    for s in st["stages"]:
        dv += A.rocket_dv_ms(s["isp_s"], top, top - s["prop_t"])
        top -= s["stage_t"]
    assert top == pytest.approx(2.0, abs=1e-6)
    assert dv == pytest.approx(6000.0, abs=1.0)


def test_kick_stage_cannot_take_a_transmitter_to_meo():
    need = A.shell_need_ms(*ANDOYA, "meo_ring")
    plan = A.kick_stage_plan(9.8, need["dv_need_ms"], az_deg=need["azimuth_deg"])
    assert not plan["fits_cargo"]
    assert plan["gross_t"] > A.STARTER_LIFTER_MK1["cargo_capacity_t"]
    best = A.kick_stage_max_payload_t(need["dv_need_ms"], az_deg=need["azimuth_deg"])
    assert 0.0 < best < 6.8
    ok = A.kick_stage_plan(best, need["dv_need_ms"], az_deg=need["azimuth_deg"])
    assert ok["feasible"] and ok["fits_cargo"]
    assert ok["s2_dv_ms"] + ok["kick_dv_ms"] >= need["dv_need_ms"]
    assert math.isclose(ok["gross_t"], best + ok["stage_t"])
