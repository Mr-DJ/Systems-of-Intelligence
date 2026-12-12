"""lambert route finder (launch site x first stop x beaming shell). No network: synthetic spaceports, risks and
transfer windows; one small Ephemeris check for best_transfers."""
import json
import math

import pytest

from ground_segment import astro, lambert

ANDOYA = {"id": "earth_andoya", "lat_deg": 69.294, "lon_deg": 16.02, "min_azimuth_deg": -20.0,
          "max_azimuth_deg": 95.0, "manufacturing_cost_mult": 0.95, "propellant_cost_mult": 0.84}
EQUATOR = {"id": "earth_eq", "lat_deg": 0.0, "lon_deg": 16.02, "min_azimuth_deg": 30.0, "max_azimuth_deg": 120.0,
           "manufacturing_cost_mult": 0.95, "propellant_cost_mult": 0.84}
RISK = {"sso_polar": 100.0, "leo_equatorial": 100.0, "leo_return": 38.0, "leo_freeflyer": 10.0,
        "meo_ring": 62.0, "geo_ring": 4.0}


@pytest.fixture
def cat():
    return {"tick": 3000, "earth_spaceports": [ANDOYA, EQUATOR],
            "nodes": [{"id": k, "collision_risk_pct": v} for k, v in RISK.items()]}


def _win(dv):
    return lambert.Window(3010, 5.0, 3010.6, dv, 0.0, False, True, None, None)


def _transfers(geo_from_freeflyer=4460.0):
    out = {(s, d): _win(5000.0) for s in astro.LAUNCH_SHELLS for d in lambert.BEAM_SHELLS}
    out[("sso_polar", "geo_ring")] = _win(6089.0)  # live best, tick 3065
    out[("leo_freeflyer", "geo_ring")] = _win(geo_from_freeflyer)
    out[("leo_return", "geo_ring")] = None  # no window
    for s in ("leo_return", "leo_freeflyer"):
        out[(s, s)] = _win(0.0)
    return out


def test_dv_table_interpolates_and_extrapolates():
    assert lambert.dv_left_ms(6.8) == 6330.0
    assert lambert.dv_left_ms(7.8) == pytest.approx(6330.0 - 280.0 / 1.2)
    assert lambert.dv_left_ms(9.8) == 5640.0
    assert lambert.dv_left_ms(5.6) == pytest.approx(6330.0 + 280.0)  # linear off the low end
    assert lambert.parse_dv_table("8:6.05,6.8:6.33") == ((6.8, 6330.0), (8.0, 6050.0))


def test_route_pairs_add_the_stop_itself_only_below_50pct():
    pairs = lambert.route_pairs(RISK)
    assert ("leo_freeflyer", "leo_freeflyer") in pairs and ("leo_return", "leo_return") in pairs
    assert ("sso_polar", "sso_polar") not in pairs and ("leo_equatorial", "leo_equatorial") not in pairs
    assert len(pairs) == 4 * 2 + 2


def test_launch_sites_home_rent_new_pad(cat):
    rfps = {"public_utilities": [
        {"assembly_id": "asm-1", "node_id": "earth_eq", "tariff": {"public_access": True, "launch_fee_usd": 40000.0}},
        {"assembly_id": "asm-2", "node_id": "leo_return", "tariff": {"public_access": True}},  # orbital: ignored
        {"assembly_id": "asm-3", "node_id": "earth_eq", "tariff": {"public_access": False, "launch_fee_usd": 1.0}},
    ]}
    sites = lambert.launch_sites(cat, rfps, "earth_andoya")
    assert [(s["site"], s["option"]) for s in sites] == [
        ("earth_andoya", "home"), ("earth_eq", "rent"), ("earth_eq", "new_pad")]
    assert sites[1]["fee_usd"] == 40000.0 and sites[1]["assembly_id"] == "asm-1"
    assert sites[2]["fee_usd"] == 650_000.0 and sites[2]["wait_ticks"] == 12
    with pytest.raises(ValueError):
        lambert.launch_sites(cat, None, "earth_nowhere")


def test_relocation_rail_vs_build_there():
    far = dict(EQUATOR, lat_deg=-69.294)
    r = lambert.relocation_cost(ANDOYA, far, 10.0)
    km = astro.great_circle_km(69.294, 16.02, -69.294, 16.02)
    assert km == pytest.approx(2 * 69.294 * math.pi / 180 * 6371.0)
    assert r["rail_usd"] == pytest.approx(0.08 * km * (lambert.HEAVY3S_DRY_T + 10.0))
    assert r["build_delta_usd"] == pytest.approx(0.0) and r["how"] == "build there"  # same multipliers
    pricey = dict(far, manufacturing_cost_mult=1.9, propellant_cost_mult=1.68)
    r2 = lambert.relocation_cost(ANDOYA, pricey, 10.0)
    assert r2["how"] == "rail" and r2["prop_delta_usd"] == pytest.approx(lambert.HEAVY3S_PROP_USD)
    assert lambert.relocation_cost(ANDOYA, ANDOYA, 10.0)["usd"] == 0.0


def test_first_stops_use_the_physics_plane_change():
    stops = {s["stop"]: s for s in lambert.first_stops(ANDOYA)}
    assert set(stops) == set(astro.LAUNCH_SHELLS)
    # Andoya cannot get below 69.3 deg: leo_freeflyer (28.5) pays a ~41 deg ascent plane change.
    ff = stops["leo_freeflyer"]
    v = astro.v_circ_ms(astro.MU_KM3["earth"], astro.SHELL_A_KM["leo_freeflyer"])
    assert ff["dv_to_stop_ms"] > astro.plane_change_dv_ms(v, 40.0)
    assert stops["sso_polar"]["azimuth_deg"] == -20.0 and stops["sso_polar"]["dv_to_stop_ms"] < 400.0
    eq = {s["stop"]: s for s in lambert.first_stops(EQUATOR)}
    assert eq["leo_freeflyer"]["inc_achieved_deg"] == pytest.approx(28.5, abs=0.2)


def test_find_routes_verdicts_and_order(cat):
    sites = lambert.launch_sites(cat, None, "earth_andoya")
    rows = lambert.find_routes(cat, sites, _transfers(), "earth_andoya")
    by = {(r["site"], r["stop"], r["dest"]): r for r in rows}
    # The blocker as reported: Andoya -> sso_polar -> geo_ring at 6.0 km/s is short even for 6.8 t.
    sso_geo = by[("earth_andoya", "sso_polar", "geo_ring")]
    assert sso_geo["verdict"] == "SHORT" and sso_geo["margin_ms"][6.8] < 0
    assert sso_geo["rot_bonus_ms_est"] == pytest.approx(0.0)
    # meo_ring is above 50% now: unsafe whatever the margin; a missing window is reported as such.
    assert by[("earth_andoya", "sso_polar", "meo_ring")]["verdict"] == "UNSAFE DEST"
    assert by[("earth_andoya", "leo_return", "geo_ring")]["verdict"] == "NO WINDOW"
    # Equatorial new pad -> leo_freeflyer -> geo_ring: clean GO, rotation estimate included, extra cost = pad.
    eq = by[("earth_eq", "leo_freeflyer", "geo_ring")]
    assert eq["tier"] == 0 and eq["verdict"] == "GO <= 9.8 t" and eq["option"] == "new_pad"
    assert eq["rot_bonus_ms_est"] > 400.0
    need = eq["dv_to_stop_ms"] + 4460.0
    assert eq["margin_ms"][9.8] == pytest.approx(lambert.dv_left_ms(9.8) + eq["rot_bonus_ms_est"] - need)
    assert eq["extra_usd"] == pytest.approx(650_000.0) and eq["wait_ticks"] == 12
    # Debris first stop is tiered after clean routes even with a larger margin.
    deb = by[("earth_eq", "leo_equatorial", "geo_ring")]
    assert deb["tier"] == 2 and deb["verdict"].endswith("debris stop")
    tiers = [r["tier"] for r in rows]
    assert tiers == sorted(tiers)
    go = [r for r in rows if r["tier"] == 0]
    assert all(a["margin_ms"][6.8] >= b["margin_ms"][6.8] for a, b in zip(go, go[1:]))
    assert lambert.cheapest_go(rows)["site"] == "earth_andoya"  # a home-pad LEO stay costs nothing extra
    assert lambert.cheapest_go([r for r in rows if r["dest"] == "geo_ring"])["site"] == "earth_eq"


def test_thin_margin_and_format(cat):
    sites = [{"site": "earth_eq", "option": "new_pad", "fee_usd": 650_000.0, "wait_ticks": 12, "assembly_id": None}]
    rows = lambert.find_routes(cat, sites, {("leo_freeflyer", "geo_ring"): _win(6400.0)}, "earth_andoya")
    (r,) = rows
    assert 0 <= r["margin_ms"][6.8] < 300 and r["verdict"].startswith("THIN") and r["tier"] == 1
    text = lambert.format_routes(rows)
    assert "earth_eq" in text and "THIN" in text and "mg9.8" in text
    json.dumps(rows, default=str)


def test_best_transfers_staying_put_is_free_and_scans_real_windows():
    el = {"leo_freeflyer": {"a": 6938.0, "e": 0.0, "inc_deg": 28.5, "lon_asc_node_deg": 148.0,
                            "arg_periapsis_deg": 0.0, "mean_anomaly_0_deg": 0.0, "parent": "earth",
                            "period_hours": 1.6, "lat_deg": None},
          "geo_ring": {"a": 42164.0, "e": 0.0, "inc_deg": 0.2, "lon_asc_node_deg": 0.0, "arg_periapsis_deg": 0.0,
                       "mean_anomaly_0_deg": 40.0, "parent": "earth", "period_hours": 23.93, "lat_deg": None}}
    eph = astro.Ephemeris({"tick": 3000, "nodes": [{"id": k, "orbital_elements": v} for k, v in el.items()]},
                          calibrate=False)
    out = lambert.best_transfers(eph, [("leo_freeflyer", "leo_freeflyer"), ("leo_freeflyer", "geo_ring")], 3000, 3)
    assert out[("leo_freeflyer", "leo_freeflyer")].dv_total_ms == 0.0
    w = out[("leo_freeflyer", "geo_ring")]
    assert w is not None and 3000 <= w.depart_tick < 3003 and 3500.0 < w.dv_total_ms < 20_000.0
