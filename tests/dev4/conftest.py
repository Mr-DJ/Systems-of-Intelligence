"""Fixtures for the strategy & astro tests. Run: .venv/bin/python -m pytest tests/dev4 -q"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _module(kind, cost, mass, **kw):
    return {"kind": kind, "import_cost": cost, "mass_t": mass, **kw}


@pytest.fixture
def catalog():
    """A small catalog with the fields market.py reads (values copied from the live catalog)."""
    return {
        "tick": 1800,
        "modules": [
            _module("compute_cluster", 72_000.0, 6.0, power_draw_kw=180.0, heat_gen_kw=180.0,
                    fab_rare_t=0.3, fab_semiconductors_t=0.75, fab_pgms_t=0.0, fab_thorium_t=0.0),
            _module("solar_power_transmitter", 68_000.0, 3.8, power_gen_kw=420.0, power_draw_kw=12.0,
                    heat_gen_kw=68.0, heat_reject_kw=36.0, storage_kwh=60.0, fab_rare_t=0.4, fab_semiconductors_t=0.45,
                    fab_pgms_t=0.0, fab_thorium_t=0.0),
            _module("radiator", 9_000.0, 1.0, power_draw_kw=1.5, heat_reject_kw=180.0),
            _module("battery_bank", 16_000.0, 2.0, heat_gen_kw=2.0, storage_kwh=850.0),
            _module("frame_orbital", 34_000.0, 3.0, is_frame=True),
        ],
        "nodes": [{"id": "meo_ring", "collision_risk_pct": 1.3}, {"id": "geo_ring", "collision_risk_pct": 5.7},
                  {"id": "sso_polar", "collision_risk_pct": 100.0}, {"id": "leo_return", "collision_risk_pct": 100.0}],
        "earth_spaceports": [
            {"id": "earth_andoya", "lat_deg": 69.294, "min_azimuth_deg": -20.0, "max_azimuth_deg": 95.0,
             "base_clear_weather_prob": 0.6, "propellant_cost_mult": 0.84},
            {"id": "earth_alcantara", "lat_deg": -2.3, "min_azimuth_deg": 0.0, "max_azimuth_deg": 120.0,
             "base_clear_weather_prob": 0.7, "propellant_cost_mult": 1.0},
        ],
        "spot_prices_by_hub": {"earth_andoya": {"lox": 117.9, "lch4": 277.2, "lh2": 517.4}},
        "spot_prices_earth": {"lox": 140.4, "lch4": 330.0, "lh2": 616.0},
    }


@pytest.fixture
def macro():
    return {"sectors": {
        "orbital_compute": {"tick_world_supply": 252.0, "demand_capacity": 95.0, "base_price_usd": 620.0},
        "beamed_energy": {"tick_world_supply": 33.5, "demand_capacity": 121.6, "base_price_usd": 480.0},
    }}
