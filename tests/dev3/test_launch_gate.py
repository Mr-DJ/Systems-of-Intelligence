"""Launch commit criteria: a launch goes only on recorded evidence that this configuration has flown."""
import json

import pytest

from ground_segment import missions as ms
from ground_segment.missions import Mission, MissionPolicy, launch_no_go
from test_missions import BASE, CLEAR, Ground, _with_mission_kinds, asm, sent

PAD = "earth_kourou"
QUALIFIED = {"flight_id": "flt-1", "program_id": "gnc-7", "max_payload_t": 20.0}
GOOD = {"flight_id": "flt-1", "phase": "ascent", "outcome": "success", "achieved_periapsis_m": 160_000.0}


@pytest.fixture
def mission_spec(spec):
    return _with_mission_kinds(spec)


def ready(**data):
    return Mission("m1", "AWAITING_WEATHER", {**BASE, "approved": ["launch"], "program_id": "gnc-7",
                                              "qualified": dict(QUALIFIED), **data})


def pad_snap(tick=100, **asm_kw):
    return {"tick": tick, "cash": 5e6, "home_weather": CLEAR, "assemblies": [asm(PAD, **asm_kw)]}


def evidence(flight=GOOD, stream_tick=100):
    return {"flight": flight, "stream_tick": stream_tick}


def flight_row(db, flight_id="flt-1", phase="ascent", outcome="success", peri=160_000.0):
    with db:
        db.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, "
                   "achieved_periapsis_m, payload_json) VALUES (?, 5, 'asm-1', ?, ?, '', ?, '{}')",
                   (flight_id, phase, outcome, peri))


def alerts(db):
    return [r[0] for r in db.execute("SELECT message FROM decisions WHERE kind = 'alert' ORDER BY rowid")]


# ---------------------------------------------------------------- the pure criteria

def test_a_qualified_healthy_vehicle_on_the_pad_with_fresh_telemetry_is_go():
    assert launch_no_go(ready(payload_t=12.0), pad_snap(health=0.99), evidence()) == []


def test_a_flight_that_reached_a_stable_orbit_counts_as_good_whatever_its_outcome_wording():
    flight = {**GOOD, "outcome": "orbit_insertion_nominal"}
    assert launch_no_go(ready(), pad_snap(), evidence(flight)) == []


def test_a_mission_without_qualification_is_no_go():
    m = ready()
    m = ms.replace(m, data={k: v for k, v in m.data.items() if k != "qualified"})
    assert any("not qualified" in r for r in launch_no_go(m, pad_snap(), evidence(None)))


def test_a_qualification_naming_a_flight_not_in_the_logs_is_no_go():
    assert any("flt-1" in r and "flight_logs" in r for r in launch_no_go(ready(), pad_snap(), evidence(None)))


def test_a_qualifying_flight_that_failed_is_no_go():
    flight = {**GOOD, "outcome": "crashed", "achieved_periapsis_m": None}
    assert any("crashed" in r for r in launch_no_go(ready(), pad_snap(), evidence(flight)))


def test_a_qualifying_flight_that_was_not_an_ascent_is_no_go():
    flight = {**GOOD, "phase": "booster_landing"}
    assert any("booster_landing" in r for r in launch_no_go(ready(), pad_snap(), evidence(flight)))


def test_a_different_flight_program_than_the_qualified_one_is_no_go():
    assert any("gnc-8" in r for r in launch_no_go(ready(program_id="gnc-8"), pad_snap(), evidence()))


def test_a_payload_above_the_qualified_envelope_is_no_go():
    assert any("payload" in r for r in launch_no_go(ready(payload_t=25.0), pad_snap(), evidence()))


def test_a_vehicle_missing_from_telemetry_is_no_go():
    snap = {**pad_snap(), "assemblies": []}
    assert any("not in telemetry" in r for r in launch_no_go(ready(), snap, evidence()))


def test_a_vehicle_in_transit_is_no_go():
    assert any("in transit" in r for r in launch_no_go(ready(), pad_snap(in_transit=True), evidence()))


def test_a_vehicle_below_the_health_threshold_is_no_go():
    assert any("health" in r for r in launch_no_go(ready(), pad_snap(health=0.5), evidence()))


def test_stale_telemetry_is_no_go():
    assert any("stale" in r for r in launch_no_go(ready(), pad_snap(tick=100), evidence(stream_tick=103)))
    assert launch_no_go(ready(), pad_snap(tick=100), evidence(stream_tick=102)) == []


def test_a_two_leg_launch_without_the_onward_approval_is_no_go():
    m = ready(onward={"destination_node": "eml4_shipyard", "tof_hours": 96.0})
    assert any("onward" in r for r in launch_no_go(m, pad_snap(), evidence()))


def test_every_reason_is_reported_together():
    reasons = launch_no_go(ready(payload_t=25.0, program_id="gnc-8"), pad_snap(health=0.5),
                           evidence(stream_tick=110))
    assert len(reasons) == 4


def test_a_waiver_skips_only_the_qualification_check():
    m = ready(launch_gate="waived", qualified=None)
    assert launch_no_go(m, pad_snap(), evidence(None)) == []
    assert any("health" in r for r in launch_no_go(m, pad_snap(health=0.1), evidence(None)))


# ---------------------------------------------------------------- qualify (the CLI's function)

def test_qualify_records_the_flight_and_copies_the_program(db):
    ms.add(db, "m1", {**BASE, "program_id": "gnc-7"})
    flight_row(db)
    m = ms.qualify(db, "m1", "flt-1", 20.0)
    assert m.data["qualified"] == QUALIFIED
    assert ms.load(db, "m1").data["qualified"] == QUALIFIED


def test_qualify_refuses_a_flight_that_is_not_in_the_logs(db):
    ms.add(db, "m1", {**BASE, "program_id": "gnc-7"})
    with pytest.raises(ValueError):
        ms.qualify(db, "m1", "flt-404", 20.0)
    assert "qualified" not in ms.load(db, "m1").data


def test_qualify_refuses_a_failed_flight(db):
    ms.add(db, "m1", {**BASE, "program_id": "gnc-7"})
    flight_row(db, outcome="crashed", peri=None)
    with pytest.raises(ValueError):
        ms.qualify(db, "m1", "flt-1", 20.0)


# ---------------------------------------------------------------- through the daemon

def awaiting(db, **data):
    ms.add(db, "m1", {**BASE, "approved": ["launch"], "program_id": "gnc-7", **data})
    ms.save(db, ms.replace(ms.load(db, "m1"), state="AWAITING_WEATHER"))


def test_a_mission_without_evidence_never_launches_until_it_is_qualified(db, stream, mission_spec):
    awaiting(db)
    flight_row(db)
    g = Ground(db, stream, mission_spec)
    for t in range(10, 30):
        assert g.tick(t, assemblies=[asm(PAD)]) == []
    assert sent(db, "SELECT step FROM actions_sent") == []
    assert len(alerts(db)) == 1 and "not qualified" in alerts(db)[0]  # once, not once per tick
    ms.qualify(db, "m1", "flt-1", 20.0)
    assert g.tick(30, assemblies=[asm(PAD)]) == ["m1:launch:30"]
    g.tick(31, assemblies=[asm(PAD)])
    assert sent(db, "SELECT step FROM actions_sent") == [("launch",)]
    assert [a["kind"] for p in g.posted for a in json.loads(p)["actions"]] == ["launch_transit"]


def test_a_new_reason_set_is_alerted_again(db, stream, mission_spec):
    awaiting(db)
    g = Ground(db, stream, mission_spec)
    g.tick(10, assemblies=[asm(PAD)])
    g.tick(11, assemblies=[])
    g.tick(12, assemblies=[])
    assert len(alerts(db)) == 2 and "not in telemetry" in alerts(db)[1]


def test_a_waived_launch_goes_and_says_it_was_waived(db, stream, mission_spec):
    awaiting(db, launch_gate="waived")
    g = Ground(db, stream, mission_spec)
    assert g.tick(10, assemblies=[asm(PAD)]) == ["m1:launch:10"]
    assert len(alerts(db)) == 1 and "waived" in alerts(db)[0]


def test_a_waiver_does_not_launch_a_vehicle_that_is_not_on_the_pad(db, stream, mission_spec):
    awaiting(db, launch_gate="waived")
    g = Ground(db, stream, mission_spec)
    assert g.tick(10, assemblies=[]) == []
    assert sent(db, "SELECT step FROM actions_sent") == []
