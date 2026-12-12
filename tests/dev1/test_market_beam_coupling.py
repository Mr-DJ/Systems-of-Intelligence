"""Transmitters sell into beamed_energy only from Earth orbital shells (live SKILL.md v18.3).
Run: .venv/bin/python -m pytest tests/dev1 -q"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ground_segment import market as M  # noqa: E402


@pytest.mark.parametrize("node", ["eml4_shipyard", "eml2_halo", "lunar_gateway", "llo_depot", "sel1_sentinel",
                                  "low_mars_orbit", "earth"])
def test_a_transmitter_outside_the_earth_shells_sells_nothing(node):
    assert M.transmitter_mwh(node) == 0.0
    assert M.transmitter_mwh(node, units=4) == 0.0


@pytest.mark.parametrize("node,coupling", [("geo_ring", 1.00), ("meo_ring", 0.88), ("sso_polar", 0.88),
                                           ("leo_return", 0.62), ("leo_equatorial", 0.62), ("leo_freeflyer", 0.62)])
def test_earth_shells_keep_their_documented_coupling(node, coupling):
    expected = (420.0 - M.TRANSMITTER_DRAW_KW) / 1000.0 * M.SIM_HOURS_PER_TICK * coupling * M.sunlit_duty(node)
    assert M.transmitter_mwh(node) == pytest.approx(expected)
    assert M.transmitter_mwh(node) > 0.0
