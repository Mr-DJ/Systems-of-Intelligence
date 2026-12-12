"""strategist.reach_view: what the current rocket can carry, from astro.py's calibrated reach model (PR #52)."""
import pytest

from ground_segment import astro, strategist

CATALOG = {"earth_spaceports": [{"id": "earth_andoya", "lat_deg": 69.294, "min_azimuth_deg": -20.0,
                                 "max_azimuth_deg": 95.0}], "nodes": []}
ROWS = [{"shell": "sso_polar", "dv_need_ms": 327.0, "max_payload_t": 13.5, "via": None},
        {"shell": "meo_ring", "dv_need_ms": 5277.0, "max_payload_t": 0.0, "via": "sso_polar"}]


@pytest.fixture
def fake_astro(monkeypatch):
    for name in ("shell_collision_risk", "shell_planes"):
        monkeypatch.setattr(astro, name, lambda catalog: {}, raising=False)
    monkeypatch.setattr(astro, "orbit_dv_left_ms", lambda *a, **k: 0.0, raising=False)
    monkeypatch.setattr(astro, "reach_table", lambda *a, **k: [dict(r) for r in ROWS], raising=False)


def test_reach_view_marks_shells_that_cannot_take_a_station(fake_astro):
    view = strategist.reach_view(CATALOG, "earth_andoya")
    assert view["shells"]["sso_polar"]["carries_a_station"] is True
    assert view["shells"]["meo_ring"] == {"dv_needed_after_parking_ms": 5277, "max_payload_t": 0.0,
                                          "via": "sso_polar", "carries_a_station": False}
    assert view["unreachable_with_a_station"] == ["meo_ring"]


def test_reach_view_is_none_without_the_spaceport_or_the_model(fake_astro, monkeypatch):
    assert strategist.reach_view(CATALOG, "earth_nowhere") is None
    assert strategist.reach_view(CATALOG, None) is None
    monkeypatch.delattr(astro, "orbit_dv_left_ms")
    assert strategist.reach_view(CATALOG, "earth_andoya") is None


def test_reach_view_survives_a_model_error(fake_astro, monkeypatch):
    def boom(*a, **k):
        raise ValueError("bad catalog")
    monkeypatch.setattr(astro, "reach_table", boom)
    assert strategist.reach_view(CATALOG, "earth_andoya") is None


def test_status_line_names_unreachable_shells():
    s = {"have_telemetry": True, "tick": 10, "cash": 1.0, "cash_change_per_tick": 0.0, "window_ticks": 5,
         "revenue_per_tick": 0.0, "assemblies": [], "home_weather": "clear", "remaining_ticks": 100,
         "reach": {"vehicle": "Starter Lifter Mk-I", "min_station_t": 6.8,
                   "unreachable_with_a_station": ["geo_ring", "meo_ring"]}}
    assert "cannot carry a station (>= 6.8 t) to: geo_ring, meo_ring" in strategist.deterministic_read(s)
