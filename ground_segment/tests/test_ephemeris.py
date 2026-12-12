import json
from pathlib import Path

import pytest

from groundseg.astro.ephemeris import Elements, Ephemeris, from_server_frame, norm, sub, to_server_frame

CATALOG = Path(__file__).resolve().parents[1] / "data" / "catalog.json"


def test_server_frame_roundtrip():
    v = (1.0, 2.0, 3.0)
    assert from_server_frame(to_server_frame(v)) == v


def test_circular_orbit_radius_and_speed():
    el = Elements(a=6778.0, e=0.0, inc_deg=51.64, lon_asc_node_deg=10, arg_periapsis_deg=0,
                  mean_anomaly_0_deg=0, period_hours=1.544, parent="earth")
    r, v = el.state(0.37)
    assert norm(r) == pytest.approx(6778.0)
    assert norm(v) == pytest.approx(2 * 3.141592653589793 * 6778.0 / (1.544 * 3600))


@pytest.mark.skipif(not CATALOG.exists(), reason="run `groundseg --refresh catalog` first")
def test_ephemeris_matches_server_state_vectors():
    cat = json.loads(CATALOG.read_text())
    eph = Ephemeris.from_catalog(cat)
    t_h = cat["sim_hours"]
    nodes = {n["id"]: n for n in cat["nodes"]}

    def err(nid):
        return norm(sub(eph.helio_state(nid, t_h)[0], from_server_frame(nodes[nid]["state_vector"]["pos_km"])))

    for nid in ("mars", "belt_ceres", "nea_bennu", "mercury"):  # sun-parented: exact
        assert err(nid) < 1.0, nid
    for nid in ("leo_return", "geo_ring", "llo_depot", "eml4_shipyard"):  # earth system: fitted Earth orbit
        assert err(nid) < 5_000.0, nid
