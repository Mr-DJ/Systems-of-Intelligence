"""Earth vs orbital-shipyard build check (live facts, 2026-12-12). Run: .venv/bin/python -m pytest tests/dev4 -q"""
import pytest

from ground_segment import market as M

POWERSAT_1T = {"frame_orbital": 1, "solar_power_transmitter": 1, "radiator": 1, "battery_bank": 1}


def test_powersat_1t_built_on_earth(catalog):
    ok, bom = M.earth_buildable(POWERSAT_1T, catalog["modules"])
    assert ok and bom["band"] == "known_good"
    assert bom["fab_rare_t"] == pytest.approx(0.40) and bom["fab_semiconductors_t"] == pytest.approx(0.45)
    assert bom["fab_pgms_t"] == 0.0 and bom["fab_thorium_t"] == 0.0


def test_one_compute_cluster_built_on_earth(catalog):
    ok, bom = M.earth_buildable(["frame_orbital", "compute_cluster", "radiator"], catalog["modules"])
    assert ok and bom["fab_semiconductors_t"] == pytest.approx(0.75)


def test_two_transmitters_refused(catalog):
    """Server: "requires Vacuum Orbital Shipyard assembly"."""
    for design in (dict(POWERSAT_1T, solar_power_transmitter=2),
                   ["frame_orbital", "solar_power_transmitter", "solar_power_transmitter"]):
        ok, bom = M.earth_buildable(design, catalog["modules"])
        assert not ok and bom["band"] == "refused"
        assert bom["fab_rare_t"] == pytest.approx(0.80) and bom["fab_semiconductors_t"] == pytest.approx(0.90)


def test_between_known_good_and_refused_is_not_buildable(catalog):
    """Transmitter + compute: rare 0.70, semis 1.20 - above every known-good total, not both refused ones."""
    ok, bom = M.earth_buildable({"solar_power_transmitter": 1, "compute_cluster": 1}, catalog["modules"])
    assert not ok and bom["band"] == "unverified"


def test_modules_without_bom_fields_count_as_zero(catalog):
    ok, bom = M.earth_buildable({"frame_orbital": 2, "radiator": 3}, catalog["modules"])
    assert ok and all(bom[f] == 0.0 for f in M.OFF_EARTH_BOM)
