import pytest

from groundseg.strategy import economics as E
from groundseg.strategy.comms_thermal import high_gain_bandwidth_kbps, zbo_power_kw
from groundseg.twin.vehicle import REFERENCE_LIFTER


def test_macro_price_curve():
    assert E.clearing_price("orbital_compute", 0, 90) == 620
    assert E.clearing_price("orbital_compute", 90, 90) == pytest.approx(620 / 1.65)


def test_spot_cost_converges_to_ask_for_small_orders():
    assert E.spot_buy_cost(100.0, 0.001, "lox") == pytest.approx(0.107, rel=1e-3)


def test_comms_and_cryo():
    assert high_gain_bandwidth_kbps(0.0026) == 500_000.0      # LEO: capped
    assert high_gain_bandwidth_kbps(1.5) == pytest.approx(150_000 / (2.25 * 400))
    assert zbo_power_kw(1.0, "lh2", 300) == pytest.approx(1 / (0.28 * 20.3 / 279.7))


def test_reference_lifter_ideal_dv():
    """Ideal vacuum dv only (no losses): a sanity bound, not proof the vehicle reaches orbit."""
    assert sum(REFERENCE_LIFTER.dv_budget_ms(payload_t=2.0)) > 9_000
