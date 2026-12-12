"""Standing orders: repay credit and repair worn craft while nobody is watching. Off until a person sets them."""
import pytest

from ground_segment import daemon, dispatcher

SPEC = dispatcher.load_spec()  # the real action list: the reduced fixture spec has neither kind
FLEET = [{"assembly_id": "asm-a", "node_id": "geo_ring", "health": 0.80, "in_transit": False},
         {"assembly_id": "asm-b", "node_id": "geo_ring", "health": 0.95, "in_transit": False},
         {"assembly_id": "asm-c", "node_id": "geo_ring", "health": 0.50, "in_transit": True},
         {"assembly_id": "asm-d", "node_id": "earth_andoya", "health": 0.10, "in_transit": False},
         {"assembly_id": "asm-e", "node_id": "leo_equatorial", "health": 0.85},
         {"assembly_id": "asm-f", "node_id": "geo_ring", "health": None, "in_transit": False},
         {"assembly_id": "asm-g", "health": 0.2}]
SNAP = {"tick": 100, "cash": 900_000.0, "credit_debt": 2_500_000.0, "assemblies": FLEET}
WAIT = daemon.STANDING_EVERY_TICKS


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch):
    monkeypatch.delenv("REPAY_KEEP_CASH_USD", raising=False)
    monkeypatch.delenv("REPAIR_BELOW_HEALTH", raising=False)


def orders(db, snap=SNAP):
    return {i.step: i.actions for i in daemon.StandingPolicy().decide(snap, db)}


def sent(db):
    return db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0]


def test_with_nothing_set_the_standing_orders_do_nothing(db):
    assert daemon.StandingPolicy().decide(SNAP, db) == []


def test_repay_sends_the_cash_above_the_reserve_a_person_set(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    assert orders(db) == {"repay": [{"kind": "repay_credit", "amount": 650_000.0}]}


def test_repay_never_asks_for_more_than_the_debt(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "0")
    assert orders(db, {**SNAP, "credit_debt": 1234.56}) == {"repay": [{"kind": "repay_credit", "amount": 1234.0}]}


@pytest.mark.parametrize("change", [{"credit_debt": 0.0}, {"credit_debt": 0.4}, {"credit_debt": None},
                                    {"cash": 250_000.0}, {"cash": 100.0}, {"cash": None}, {"cash": True}])
def test_repay_does_nothing_without_debt_or_without_cash_above_the_reserve(db, monkeypatch, change):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    assert daemon.StandingPolicy().decide({**SNAP, **change}, db) == []


@pytest.mark.parametrize("raw", ["", "  ", "abc", "-1", "nan", "inf", "-inf"])
def test_a_number_that_cannot_be_used_leaves_both_orders_off(db, monkeypatch, raw):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", raw)
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", raw)
    assert daemon.StandingPolicy().decide(SNAP, db) == []


def test_repair_asks_only_for_worn_craft_that_are_off_earth_and_not_in_transit(db, monkeypatch):
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", "0.9")
    assert orders(db) == {"repair": [{"kind": "repair_assembly", "assembly_id": "asm-a"},
                                     {"kind": "repair_assembly", "assembly_id": "asm-e"}]}


def test_repair_does_nothing_when_no_craft_is_worn_or_the_fleet_is_missing(db, monkeypatch):
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", "0.4")
    assert daemon.StandingPolicy().decide(SNAP, db) == []
    assert daemon.StandingPolicy().decide({"tick": 100, "cash": 1.0}, db) == []
    assert daemon.StandingPolicy().decide({**SNAP, "assemblies": ["junk", None, 3]}, db) == []


def test_both_orders_are_recorded_as_valid_batches_under_deterministic_keys(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", "0.9")
    assert daemon.tick_once(db, SPEC, daemon.StandingPolicy(), SNAP, armed=True) == ["standing:repay:100",
                                                                                      "standing:repair:100"]
    assert sent(db) == 2


def test_an_order_waits_until_its_last_batch_is_over_even_after_a_restart(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    daemon.tick_once(db, SPEC, daemon.StandingPolicy(), SNAP, armed=True)
    restarted = daemon.StandingPolicy()  # no memory of its own: it goes by the outbox
    assert restarted.decide({**SNAP, "tick": 100 + WAIT - 1}, db) == []
    assert [i.step for i in restarted.decide({**SNAP, "tick": 100 + WAIT}, db)] == ["repay"]


def test_one_order_waiting_does_not_hold_the_other_back(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    daemon.tick_once(db, SPEC, daemon.StandingPolicy(), SNAP, armed=True)
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", "0.9")
    assert [i.step for i in daemon.StandingPolicy().decide({**SNAP, "tick": 101}, db)] == ["repair"]


def test_a_dry_run_reports_an_order_once_per_period_and_records_nothing(db, monkeypatch):
    monkeypatch.setenv("REPAIR_BELOW_HEALTH", "0.9")
    policy = daemon.StandingPolicy()
    fired = []
    for tick in range(100, 100 + 2 * WAIT):
        before = dict(policy._last)
        assert daemon.tick_once(db, SPEC, policy, {**SNAP, "tick": tick}, armed=False) == []
        if policy._last != before:
            fired.append(tick)
    assert fired == [100, 100 + WAIT]
    assert sent(db) == 0


def test_a_halt_stops_the_standing_orders(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "0")
    daemon.set_halt(db, "halt", "test")
    assert daemon.tick_once(db, SPEC, daemon.StandingPolicy(), SNAP, armed=True) == []
    assert sent(db) == 0


def test_a_game_clock_that_restarted_does_not_block_an_order(db, monkeypatch):
    monkeypatch.setenv("REPAY_KEEP_CASH_USD", "250000")
    daemon.tick_once(db, SPEC, daemon.StandingPolicy(), SNAP, armed=True)
    assert [i.step for i in daemon.StandingPolicy().decide({**SNAP, "tick": 3}, db)] == ["repay"]


def test_the_daemon_runs_the_standing_orders_by_default():
    import inspect
    assert "StandingPolicy()" in inspect.getsource(daemon.run)
