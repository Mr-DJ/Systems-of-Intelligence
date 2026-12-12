"""Launching from a spaceport other than home (#54: SPAXZ's public pad at earth_alcantara).

A mission with `spaceport_id` moves the vehicle there (paid, approved "transfer" step), buys fuel at that
spaceport's market, does not gate on the home sky, and launches only with the vehicle at that spaceport.
A mission without it behaves exactly as before."""
from __future__ import annotations

import pytest

from ground_segment import dispatcher
from ground_segment import missions as ms
from ground_segment.missions import Mission, launch_no_go, next_step, on_batch

HOME, SITE = "earth_andoya", "earth_alcantara"
BASE = {"assembly_id": "asm-1", "destination_node": "leo_freeflyer", "launch_azimuth_deg": 61.5,
        "fuel": {"lox": 400.0, "lch4": 100.0}}


def mission(state="PLANNED", **data):
    return Mission("m1", state, {**BASE, **data})


def vehicle(node=HOME, in_transit=False, aid="asm-1"):
    return {"assembly_id": aid, "node_id": node, "in_transit": in_transit, "health": 1.0}


def snap(*assemblies, weather="clear", cash=5_000_000.0, tick=100):
    return {"tick": tick, "cash": cash, "home_spaceport_id": HOME, "home_weather": {"clearance": weather},
            "assemblies": list(assemblies)}


# ---------------------------------------------------------------- home launches are unchanged

def test_without_spaceport_id_fuel_is_bought_at_home_as_before():
    step = next_step(mission(approved=["fuel"]), snap(vehicle()))
    assert step.name == "fuel"
    assert {a["node_id"] for a in step.actions if a["kind"] == "spot_trade"} == {"earth"}


def test_without_spaceport_id_launch_still_waits_for_home_weather():
    m = mission("AWAITING_WEATHER", approved=["launch"])
    assert next_step(m, snap(vehicle(), weather="scrub")) is None
    assert next_step(m, snap(vehicle())).name == "launch"


def test_spaceport_id_equal_to_home_keeps_the_home_weather_gate():
    m = mission("AWAITING_WEATHER", approved=["launch"], spaceport_id=HOME)
    assert next_step(m, snap(vehicle(), weather="scrub")) is None


# ---------------------------------------------------------------- moving the vehicle

def test_transfer_waits_for_its_own_approval():
    m = mission(spaceport_id=SITE, approved=["fuel", "launch"])
    assert next_step(m, snap(vehicle())) is None


def test_approved_transfer_moves_the_vehicle_and_extra_assemblies_from_where_they_are():
    m = mission(spaceport_id=SITE, approved=["transfer"], transfer_also=["asm-2"])
    step = next_step(m, snap(vehicle(), vehicle(aid="asm-2")))
    assert step.name == "transfer"
    assert step.actions == [
        {"kind": "earth_surface_transfer", "assembly_id": "asm-1", "from_spaceport": HOME, "to_spaceport": SITE},
        {"kind": "earth_surface_transfer", "assembly_id": "asm-2", "from_spaceport": HOME, "to_spaceport": SITE}]


def test_transfer_respects_the_cash_floor():
    m = mission(spaceport_id=SITE, approved=["transfer"])
    assert next_step(m, snap(vehicle(), cash=100.0)) is None


def test_after_the_transfer_is_sent_nothing_goes_until_the_vehicle_arrives():
    m = on_batch(mission(spaceport_id=SITE, approved=["transfer", "fuel"]), "transfer", "done")
    assert m.state == "PLANNED" and m.data["transfer_sent"]
    assert next_step(m, snap(vehicle(in_transit=True))) is None
    assert next_step(m, snap(vehicle(node=HOME))) is None


def test_a_failed_transfer_holds_and_resume_asks_for_transfer_again(tmp_path):
    from ground_segment.ingestor import open_db
    conn = open_db(str(tmp_path / "m.db"))
    ms.add(conn, "m1", {**BASE, "spaceport_id": SITE, "approved": ["transfer", "fuel"]})
    held = on_batch(ms.load(conn, "m1"), "transfer", "failed", ({"ok": False, "summary": "no route"},))
    assert held.state == "HOLD" and held.data["hold_reason"].startswith("transfer failed")
    ms.save(conn, held)
    back = ms.resume(conn, "m1")
    assert back.state == "PLANNED"
    assert "transfer" not in back.data["approved"] and "fuel" in back.data["approved"]


# ---------------------------------------------------------------- fuel and launch at the site

def test_fuel_is_bought_at_the_launch_site_market_once_the_vehicle_is_there():
    m = mission(spaceport_id=SITE, approved=["transfer", "fuel"], transfer_sent=True)
    step = next_step(m, snap(vehicle(node=SITE)))
    assert step.name == "fuel"
    assert {a["node_id"] for a in step.actions if a["kind"] == "spot_trade"} == {SITE}


def test_away_launch_does_not_wait_on_the_home_sky_and_never_overrides_weather():
    m = mission("AWAITING_WEATHER", approved=["launch"], spaceport_id=SITE)
    step = next_step(m, snap(vehicle(node=SITE), weather="scrub"))
    assert step.name == "launch"
    assert "weather_override" not in step.actions[0]


def test_launch_gate_refuses_a_vehicle_that_is_not_at_the_launch_site():
    m = mission("AWAITING_WEATHER", approved=["launch"], spaceport_id=SITE, launch_gate="waived")
    assert any("not at the launch site" in r for r in launch_no_go(m, snap(vehicle(node=HOME)), {}))
    assert launch_no_go(m, snap(vehicle(node=SITE)), {}) == []


def test_transfer_is_a_paid_step_that_can_be_approved():
    assert "transfer" in ms.PAID_STEPS


def test_transfer_action_matches_the_live_schema():
    if not dispatcher.SCHEMA_PATH.exists() and not dispatcher.BUNDLED_SCHEMA_PATH.exists():
        pytest.skip("no schema")
    spec = dispatcher.load_spec()
    step = next_step(mission(spaceport_id=SITE, approved=["transfer"]), snap(vehicle()))
    assert dispatcher.validate_action(step.actions[0], spec) == []
