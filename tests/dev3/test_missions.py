import asyncio
import json

import httpx
import pytest

from ground_segment import daemon, dispatcher
from ground_segment import missions as ms
from ground_segment.client import Client
from ground_segment.missions import Mission, MissionPolicy, next_step, on_batch, on_telemetry


@pytest.fixture
def mission_spec(spec):
    """The conftest spec plus the other kinds a mission emits (shapes copied from spacerace-docs/schema.json)."""
    return _with_mission_kinds(spec)


def _with_mission_kinds(base):
    return {
        "actions": {
            **base["actions"],
            "launch_transit": {"required": ["assembly_id"],
                               "fields": {**base["actions"]["launch_transit"]["fields"], "kits": "Vec<KitId>?"}},
            "bind_flight_software": {"required": ["assembly_id", "phase", "program_id"],
                                     "fields": {"assembly_id": "string", "phase": "FlightPhase", "program_id": "string"}},
            "deploy_kit": {"required": ["kit_id"], "fields": {"kit_id": "string", "label": "string?"}},
            "bind_site_autonomy": {"required": ["assembly_id", "program_id"],
                                   "fields": {"assembly_id": "string", "program_id": "string"}},
        },
        "enums": {**base["enums"], "flight_phases": ["ascent"]},
    }


BASE = {"assembly_id": "asm-1", "destination_node": "leo_return", "launch_azimuth_deg": 90,
        "fuel": {"lox": 400.0, "lch4": 100.0}}
CLEAR = {"clearance": "clear"}


def mission(state="PLANNED", **data):
    return Mission("m1", state, {**BASE, **data})


def snap(tick=100, cash=5_000_000.0, weather=CLEAR, assemblies=()):
    return {"tick": tick, "cash": cash, "home_weather": weather, "assemblies": list(assemblies)}


def kinds(step):
    return [a["kind"] for a in step.actions]


# ---------------------------------------------------------------- fuel step

def test_fuel_is_not_bought_until_fuel_is_approved():
    assert next_step(mission(), snap()) is None
    assert next_step(mission(approved=["launch"]), snap()) is None


def test_fuel_is_not_bought_below_the_cash_floor():
    assert next_step(mission(approved=["fuel"]), snap(cash=ms.CASH_FLOOR - 1)) is None
    assert next_step(mission(approved=["fuel"], cash_floor=10e6), snap(cash=5e6)) is None


def test_approved_fuel_buys_each_propellant_then_loads_the_tanks():
    step = next_step(mission(approved=["fuel"]), snap())
    assert step.name == "fuel"
    assert step.actions == [
        {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 400.0},
        {"kind": "spot_trade", "node_id": "earth", "commodity": "lch4", "delta_tonnes": 100.0},
        {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 400.0, "lch4_tonnes": 100.0},
    ]


def test_a_purchase_over_500_t_is_split_into_several_spot_trades():
    step = next_step(mission(approved=["fuel"], fuel={"lox": 1200.0}), snap())
    assert [a["delta_tonnes"] for a in step.actions if a["kind"] == "spot_trade"] == [500.0, 500.0, 200.0]
    assert step.actions[-1] == {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 1200.0}


def test_buy_overrides_the_purchase_but_not_the_tank_load():
    step = next_step(mission(approved=["fuel"], buy={"lox": 50.0}), snap())
    assert [(a["commodity"], a["delta_tonnes"]) for a in step.actions if a["kind"] == "spot_trade"] == [("lox", 50.0)]
    assert step.actions[-1]["lox_tonnes"] == 400.0 and step.actions[-1]["lch4_tonnes"] == 100.0


def test_a_program_id_binds_the_ascent_software_in_the_fuel_batch():
    step = next_step(mission(approved=["fuel"], program_id="gnc-7"), snap())
    assert step.actions[-1] == {"kind": "bind_flight_software", "assembly_id": "asm-1", "phase": "ascent",
                                "program_id": "gnc-7"}


# ---------------------------------------------------------------- launch step

def test_launch_waits_for_launch_approval():
    assert next_step(mission("AWAITING_WEATHER", approved=["fuel"]), snap()) is None


@pytest.mark.parametrize("weather", [{"clearance": "caution"}, {"clearance": "scrub"}, None, {}])
def test_launch_waits_unless_home_weather_is_clear(weather):
    assert next_step(mission("AWAITING_WEATHER", approved=["launch"]), snap(weather=weather)) is None


def test_launch_goes_on_clear_weather_and_never_overrides_weather():
    step = next_step(mission("AWAITING_WEATHER", approved=["launch"]), snap())
    assert step.name == "launch"
    assert step.actions == [{"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "leo_return",
                             "launch_azimuth_deg": 90.0}]
    assert "weather_override" not in step.actions[0]


def test_configured_kits_are_carried_on_the_launch():
    step = next_step(mission("AWAITING_WEATHER", approved=["launch"], kits=["kit-a", "kit-b"]), snap())
    assert step.actions[0]["kits"] == ["kit-a", "kit-b"]


# ---------------------------------------------------------------- every emitted action matches the real schema

def every_action_a_mission_can_emit():
    full = mission(approved=["fuel", "launch"], fuel={"lox": 900.0, "lch4": 100.0, "lh2": 10.0},
                   program_id="gnc-7", kits=["kit-a"], deploy_kit="kit-a", deploy_label="Site-1", site_program="edge-1")
    site = {"assembly_id": "asm-9", "label": "Site-1", "node_id": "leo_return", "in_transit": False}
    steps = [next_step(full, snap()),
             next_step(ms.replace(full, state="AWAITING_WEATHER"), snap()),
             next_step(ms.replace(full, state="ARRIVED"), snap()),
             next_step(ms.replace(full, state="ARRIVED", data={**full.data, "kit_deployed": True}), snap(assemblies=[site]))]
    return [a for s in steps for a in s.actions]


def test_every_action_a_mission_emits_matches_the_live_schema():
    if not dispatcher.SCHEMA_PATH.exists():
        pytest.skip("spacerace-docs/schema.json not downloaded")
    spec = dispatcher.load_spec()
    actions = every_action_a_mission_can_emit()
    assert {a["kind"] for a in actions} == {"spot_trade", "refuel_assembly", "bind_flight_software", "launch_transit",
                                            "deploy_kit", "bind_site_autonomy"}
    assert {a["kind"]: dispatcher.validate_action(a, spec) for a in actions} == {a["kind"]: [] for a in actions}


# ---------------------------------------------------------------- batch outcomes, HOLD and resume

@pytest.mark.parametrize("outcome", ["failed", "timeout"])
def test_a_failed_or_unanswered_batch_holds_the_mission(outcome):
    receipts = ({"ok": True, "summary": "Bought"}, {"ok": False, "summary": "insufficient cash"})
    m = on_batch(mission(approved=["fuel"]), "fuel", outcome, receipts if outcome == "failed" else ())
    assert m.state == "HOLD" and m.attempts == 1 and m.data["hold_from"] == "PLANNED"
    assert m.data["hold_reason"] == ("fuel failed: insufficient cash" if outcome == "failed" else "fuel timeout: no receipt")


def test_resume_returns_to_the_earlier_state_and_needs_a_fresh_approval(db):
    ms.add(db, "m1", {**BASE, "approved": ["fuel", "launch"]})
    ms.save(db, on_batch(ms.load(db, "m1"), "fuel", "failed"))
    m = ms.resume(db, "m1")
    assert m.state == "PLANNED" and m.attempts == 1 and m.data["approved"] == ["launch"]
    assert "hold_reason" not in m.data and next_step(m, snap()) is None


def test_resume_refuses_a_mission_that_is_not_on_hold(db):
    ms.add(db, "m1", BASE)
    with pytest.raises(ValueError):
        ms.resume(db, "m1")


def test_a_done_launch_records_the_transit_and_launch_tick():
    m = on_batch(mission("AWAITING_WEATHER"), "launch", "done", ({"ok": True, "tick": 120, "created_id": "tr-9f2a"},))
    assert m.state == "LAUNCHED" and m.data["transit_id"] == "tr-9f2a" and m.data["launched_tick"] == 120


# ---------------------------------------------------------------- telemetry

def asm(node="leo_return", in_transit=False, **kw):
    return {"assembly_id": "asm-1", "node_id": node, "in_transit": in_transit, **kw}


def test_a_fueled_mission_waits_for_weather_on_the_next_pulse():
    assert on_telemetry(mission("FUELED"), snap()).state == "AWAITING_WEATHER"


def test_a_launched_mission_goes_in_transit_then_arrives():
    m = on_telemetry(mission("LAUNCHED", launched_tick=100), snap(101, assemblies=[asm(in_transit=True)]))
    assert m.state == "IN_TRANSIT"
    assert on_telemetry(m, snap(102, assemblies=[asm()])).state in ("ARRIVED", "DEPLOYED")


def test_a_launched_mission_with_a_kit_can_arrive_straight_away():
    m = on_telemetry(mission("LAUNCHED", launched_tick=100, deploy_kit="kit-a"), snap(101, assemblies=[asm()]))
    assert m.state == "ARRIVED"


def test_a_failed_flight_fails_the_mission():
    m = on_telemetry(mission("LAUNCHED", launched_tick=100), snap(101, assemblies=[asm("earth_kourou")]), "rud")
    assert m.state == "FAILED" and "rud" in m.data["failure"]


def test_arrival_wins_over_a_bad_flight_log():
    m = on_telemetry(mission("IN_TRANSIT", launched_tick=100, deploy_kit="kit-a"), snap(101, assemblies=[asm()]), "rud")
    assert m.state == "ARRIVED"


def test_an_assembly_missing_from_telemetry_too_long_holds_the_mission():
    m = mission("LAUNCHED", launched_tick=100)
    assert on_telemetry(m, snap(100 + ms.MISSING_ASSEMBLY_TICKS)).state == "LAUNCHED"
    held = on_telemetry(m, snap(101 + ms.MISSING_ASSEMBLY_TICKS))
    assert held.state == "HOLD" and held.data["hold_from"] == "LAUNCHED"


# ---------------------------------------------------------------- arrival and deploy

def test_an_arrived_mission_without_a_kit_is_deployed():
    assert on_telemetry(mission("ARRIVED"), snap()).state == "DEPLOYED"


def test_an_arrived_kit_is_deployed_then_site_autonomy_is_bound_to_the_assembly_seen_in_telemetry():
    m = mission("ARRIVED", deploy_kit="kit-a", deploy_label="Site-1", site_program="edge-1")
    assert next_step(m, snap()).actions == [{"kind": "deploy_kit", "kit_id": "kit-a", "label": "Site-1"}]
    m = on_batch(m, "deploy", "done", ({"ok": True, "tick": 130, "created_id": "qcmd-1"},))
    assert m.state == "ARRIVED"
    assert next_step(m, snap()) is None  # the site is not in telemetry yet
    site = {"assembly_id": "asm-9", "label": "Site-1", "node_id": "leo_return", "in_transit": False}
    step = next_step(m, snap(assemblies=[site]))
    assert step.actions == [{"kind": "bind_site_autonomy", "assembly_id": "asm-9", "program_id": "edge-1"}]
    assert on_batch(m, "bind-site", "done").state == "DEPLOYED"


def test_a_deployed_kit_without_a_site_program_ends_the_mission():
    m = on_batch(mission("ARRIVED", deploy_kit="kit-a"), "deploy", "done")
    assert m.state == "DEPLOYED"


# ---------------------------------------------------------------- storage

def test_adding_a_mission_twice_keeps_the_first(db):
    ms.add(db, "m1", BASE)
    ms.add(db, "m1", {**BASE, "assembly_id": "asm-2"})
    assert ms.load(db, "m1").data["assembly_id"] == "asm-1"


def test_adding_a_mission_without_required_fields_is_refused(db):
    with pytest.raises(ValueError, match="launch_azimuth_deg"):
        ms.add(db, "m1", {"assembly_id": "asm-1", "destination_node": "leo_return"})
    assert ms.load(db, "m1") is None


def test_only_paid_steps_can_be_approved(db):
    ms.add(db, "m1", BASE)
    with pytest.raises(ValueError):
        ms.approve(db, "m1", "deploy")
    assert ms.approve(db, "m1", "fuel").data["approved"] == ["fuel"]


# ---------------------------------------------------------------- end to end through the daemon

def sent(db, sql):
    return [tuple(r) for r in db.execute(sql)]


def client(handler=None):
    handler = handler or (lambda req: httpx.Response(200, json={"ok": True, "queued": 1}))
    return Client("https://example.test", "sr-secret", transport=httpx.MockTransport(handler), backoff_s=(0, 0, 0))


class Ground:
    """Drives the daemon the way the live loop does: a pulse, a tick pass, a send."""

    def __init__(self, db, stream, spec, policy=None):
        self.spec, self.db, self.stream, self.policy, self.posted = spec, db, stream, policy or MissionPolicy(), []

    def tick(self, tick, **pulse):
        self.stream.pulse(tick, **{"cash": 5e6, "home_weather": CLEAR, "assemblies": [], **pulse})
        keys = daemon.tick_once(self.db, self.spec, self.policy, daemon.latest_telemetry(self.db), armed=True)

        def handler(req):
            self.posted.append(req.read())
            return httpx.Response(200, json={"ok": True, "queued": len(json.loads(self.posted[-1])["actions"])})
        asyncio.run(daemon.send_once(self.db, client(handler)))
        return keys

    def state(self):
        return ms.load(self.db, "m1").state


def test_a_mission_runs_from_planned_to_deployed_on_pulses_and_receipts(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "fuel": {"lox": 10.0}, "kits": ["kit-a"], "deploy_kit": "kit-a",
                      "deploy_label": "Site-1", "site_program": "edge-1", "launch_gate": "waived"})
    g = Ground(db, stream, mission_spec)
    assert g.tick(10) == []  # nothing approved yet
    ms.approve(db, "m1", "fuel")
    ms.approve(db, "m1", "launch")
    assert g.tick(11) == ["m1:fuel:11"]
    stream.receipt(12, summary="bought 10.00t lox at earth_kourou for $1330 ($133/t)")
    stream.receipt(12, summary="refueled asm-1 at earth_kourou: onboard now 10.00t total")
    assert g.tick(12, assemblies=[asm("earth_kourou")]) == ["m1:launch:12"]  # fuel done -> FUELED -> AWAITING_WEATHER -> clear: launch
    assert g.state() == "AWAITING_WEATHER"
    assert g.tick(13) == []  # the launch batch is still waiting for its receipt
    stream.receipt(14, summary="Launched", created_id="tr-1")
    g.tick(14, assemblies=[asm("earth_kourou", in_transit=True)])
    m = ms.load(db, "m1")
    assert m.state == "IN_TRANSIT" and m.data["transit_id"] == "tr-1" and m.data["launched_tick"] == 14
    assert g.tick(16, assemblies=[asm()]) == ["m1:deploy:16"] and g.state() == "ARRIVED"
    stream.receipt(18, summary="deployed kit kit-a as 'Site-1' (asm-9) at leo_return")
    site = {"assembly_id": "asm-9", "label": "Site-1", "node_id": "leo_return", "in_transit": False}
    assert g.tick(18, assemblies=[asm(), site]) == ["m1:bind-site:18"]
    stream.receipt(19, summary="bound Edge Site Autonomy 'edge-1' (edge-36950) to asm-9")
    g.tick(19, assemblies=[asm(), site])
    assert g.state() == "DEPLOYED"
    assert len(g.posted) == 4


def test_a_restarted_daemon_does_not_buy_fuel_again(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["fuel"], "fuel": {"lox": 10.0}})
    g = Ground(db, stream, mission_spec)
    g.tick(10)
    stream.receipt(11)
    stream.receipt(11)
    g.tick(11)
    restarted = Ground(db, stream, mission_spec, MissionPolicy())
    for t in range(12, 20):
        restarted.tick(t, home_weather={"clearance": "scrub"})
    assert sent(db, "SELECT step FROM actions_sent") == [("fuel",)]


def test_a_mission_with_an_unresolved_batch_proposes_nothing_more(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["fuel"], "fuel": {"lox": 10.0}})
    g = Ground(db, stream, mission_spec)
    for t in range(10, 10 + dispatcher.RECEIPT_TIMEOUT_TICKS):
        g.tick(t)
    assert sent(db, "SELECT idempotency_key, outcome FROM actions_sent") == [("m1:fuel:10", None)]


def test_a_batch_that_times_out_holds_the_mission_and_is_not_retried(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["fuel"], "fuel": {"lox": 10.0}})
    g = Ground(db, stream, mission_spec)
    for t in range(10, 12 + dispatcher.RECEIPT_TIMEOUT_TICKS):
        g.tick(t)
    assert g.state() == "HOLD" and "timeout" in ms.load(db, "m1").data["hold_reason"]
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 1


def test_a_batch_the_server_refuses_holds_the_mission_and_is_not_retried(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["fuel"], "fuel": {"lox": 10.0}})
    stream.pulse(10, cash=5e6, home_weather=CLEAR, assemblies=[])
    policy = MissionPolicy()
    daemon.tick_once(db, mission_spec, policy, daemon.latest_telemetry(db), armed=True)
    asyncio.run(daemon.send_once(db, client(lambda req: httpx.Response(400, json={"error": "bad"}))))
    g = Ground(db, stream, mission_spec, policy)
    g.tick(11)
    g.tick(12)
    assert g.state() == "HOLD"
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 1


def test_a_crash_between_reconcile_and_the_mission_update_does_not_buy_again(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["fuel"], "fuel": {"lox": 10.0}})
    Ground(db, stream, mission_spec).tick(10)
    stream.receipt(11)
    stream.receipt(11)
    dispatcher.reconcile(db, 11)  # the batch is closed, then the daemon dies before on_resolved
    g = Ground(db, stream, mission_spec, MissionPolicy())
    g.tick(12)
    g.tick(13, home_weather={"clearance": "scrub"})
    assert g.state() == "AWAITING_WEATHER"
    assert sent(db, "SELECT step FROM actions_sent") == [("fuel",)]


def test_a_weather_scrub_delays_the_launch_until_a_clear_pulse(db, stream, mission_spec):
    ms.add(db, "m1", {**BASE, "approved": ["launch"], "launch_gate": "waived"})
    ms.save(db, ms.replace(ms.load(db, "m1"), state="AWAITING_WEATHER"))
    g = Ground(db, stream, mission_spec)
    pad = [asm("earth_kourou")]
    assert g.tick(10, home_weather={"clearance": "scrub"}, assemblies=pad) == []
    assert g.tick(11, home_weather={"clearance": "caution"}, assemblies=pad) == []
    assert g.tick(12, home_weather=CLEAR, assemblies=pad) == ["m1:launch:12"]


def test_a_transfer_time_is_passed_to_the_launch_when_the_mission_has_one():
    step = next_step(mission("AWAITING_WEATHER", approved=["launch"], tof_hours=120, transfer_mode="hohmann"), snap())
    assert step.actions[0]["tof_hours"] == 120.0 and step.actions[0]["transfer_mode"] == "hohmann"


# ---------------------------------------------------------------- second leg (stopover, then onward)

ONWARD = {"destination_node": "eml4_shipyard", "tof_hours": 96.0, "transfer_mode": "hohmann"}


def two_leg(state, **data):
    return mission(state, destination_node="sso_polar", onward=ONWARD, **data)


def test_a_two_leg_mission_stops_at_the_first_node_instead_of_arriving():
    m = on_telemetry(two_leg("IN_TRANSIT", launched_tick=100), snap(101, assemblies=[asm("sso_polar")]))
    assert m.state == "AT_STOPOVER"


def test_the_onward_burn_waits_for_its_own_approval():
    assert next_step(two_leg("AT_STOPOVER", approved=["fuel", "launch"]), snap()) is None


def test_an_approved_onward_burn_is_a_transfer_with_a_flight_time_and_no_azimuth():
    step = next_step(two_leg("AT_STOPOVER", approved=["onward"]), snap())
    assert step.name == "onward"
    assert step.actions == [{"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "eml4_shipyard",
                             "tof_hours": 96.0, "transfer_mode": "hohmann"}]


def test_the_onward_burn_can_address_another_assembly_id():
    onward = {**ONWARD, "assembly_id": "asm-7"}
    step = next_step(mission("AT_STOPOVER", destination_node="sso_polar", onward=onward, approved=["onward"]), snap())
    assert step.actions[0]["assembly_id"] == "asm-7"


def test_after_the_onward_burn_the_mission_arrives_only_at_the_final_node():
    m = on_batch(two_leg("AT_STOPOVER"), "onward", "done", ({"ok": True, "tick": 140, "created_id": "trn-2"},))
    assert m.state == "LAUNCHED" and m.data["launched_tick"] == 140 and m.data["onward_sent"] is True
    assert on_telemetry(m, snap(141, assemblies=[asm("sso_polar")])).state == "LAUNCHED"  # still at the stopover
    m = on_telemetry(m, snap(142, assemblies=[asm("sso_polar", in_transit=True)]))
    assert m.state == "IN_TRANSIT"
    assert on_telemetry(m, snap(400, assemblies=[asm("eml4_shipyard")])).state in ("ARRIVED", "DEPLOYED")


def test_the_onward_burn_is_sent_once():
    m = on_batch(two_leg("AT_STOPOVER", approved=["onward"]), "onward", "done")
    assert next_step(m, snap(assemblies=[asm("sso_polar")])) is None


def test_a_failed_onward_burn_holds_the_mission_and_resume_needs_a_fresh_approval(db):
    ms.save(db, on_batch(two_leg("AT_STOPOVER", approved=["onward"]), "onward", "failed",
                         ({"ok": False, "summary": "insufficient delta-v"},)))
    held = ms.load(db, "m1")
    assert held.state == "HOLD" and "insufficient delta-v" in held.data["hold_reason"]
    back = ms.resume(db, "m1")
    assert back.state == "AT_STOPOVER" and "onward" not in back.data["approved"]


def test_the_site_program_is_bound_at_the_final_node_of_a_two_leg_mission():
    m = two_leg("ARRIVED", onward_sent=True, deploy_kit="kit-a", deploy_label="Site-1", site_program="edge-1",
                kit_deployed=True)
    stop = {"assembly_id": "asm-8", "label": "Site-1", "node_id": "sso_polar", "in_transit": False}
    final = {"assembly_id": "asm-9", "label": "Site-1", "node_id": "eml4_shipyard", "in_transit": False}
    assert next_step(m, snap(assemblies=[stop])) is None
    assert next_step(m, snap(assemblies=[final])).actions[0]["assembly_id"] == "asm-9"


def test_an_onward_leg_needs_a_destination_and_a_flight_time(db):
    with pytest.raises(ValueError):
        ms.add(db, "m2", {**BASE, "onward": {"destination_node": "eml4_shipyard"}})


def test_onward_can_be_approved_before_launch(db):
    ms.add(db, "m1", {**BASE, "destination_node": "sso_polar", "onward": ONWARD})
    assert "onward" in ms.approve(db, "m1", "onward").data["approved"]


def test_the_onward_burn_matches_the_live_schema():
    spec = dispatcher.load_spec()
    step = next_step(two_leg("AT_STOPOVER", approved=["onward"]), snap())
    assert [e for a in step.actions for e in dispatcher.validate_action(a, spec)] == []


def test_a_two_leg_mission_sends_the_onward_burn_through_the_daemon(db, stream):
    mission_spec = dispatcher.load_spec()  # the full server schema: the conftest copy has no tof_hours
    ms.add(db, "m1", {**BASE, "destination_node": "sso_polar", "onward": ONWARD, "approved": ["onward"]})
    ms.save(db, Mission("m1", "IN_TRANSIT", {**ms.load(db, "m1").data, "launched_tick": 100}))
    ground = Ground(db, stream, mission_spec)
    ground.tick(110, assemblies=[asm("sso_polar")])
    assert ground.state() == "AT_STOPOVER"
    ground.tick(111, assemblies=[asm("sso_polar")])
    assert sent(db, "SELECT step FROM actions_sent") == [("onward",)]  # once, not once per tick
    assert json.loads(ground.posted[0])["actions"] == [
        {"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "eml4_shipyard",
         "tof_hours": 96.0, "transfer_mode": "hohmann"}]


def test_a_two_leg_launch_waits_until_the_onward_burn_is_approved_too():
    assert next_step(two_leg("AWAITING_WEATHER", approved=["launch"]), snap()) is None
    assert next_step(two_leg("AWAITING_WEATHER", approved=["launch", "onward"]), snap()).name == "launch"


def test_a_two_leg_launch_can_accept_waiting_at_the_stopover_explicitly():
    step = next_step(two_leg("AWAITING_WEATHER", approved=["launch"], stopover_wait_ok=True), snap())
    assert step.name == "launch"


def test_a_hold_at_the_stopover_raises_an_alert(db):
    ms.save(db, two_leg("AT_STOPOVER", approved=["onward"]))
    resolved = dispatcher.Resolved("m1:onward:110", "m1", "onward", "timeout", ())
    MissionPolicy().on_resolved(resolved, db)
    assert ms.load(db, "m1").state == "HOLD"
    alerts = [r[0] for r in db.execute("SELECT message FROM decisions WHERE kind = 'alert'")]
    assert any("stopover sso_polar" in a for a in alerts)


# ---------------------------------------------------------------- issue #63

def test_a_second_leg_under_a_new_assembly_id_arrives_at_the_final_node():
    onward = {**ONWARD, "assembly_id": "asm-2"}
    m = on_batch(mission("AT_STOPOVER", destination_node="sso_polar", onward=onward, deploy_kit="kit-a"),
                 "onward", "done", ({"ok": True, "tick": 140},))
    new = {"assembly_id": "asm-2", "node_id": "eml4_shipyard", "in_transit": False}
    assert on_telemetry(m, snap(140 + ms.MISSING_ASSEMBLY_TICKS + 10, assemblies=[new])).state == "ARRIVED"


def test_a_craft_that_vanishes_at_the_stopover_holds_the_mission():
    m = on_telemetry(two_leg("IN_TRANSIT", launched_tick=100), snap(110, assemblies=[asm("sso_polar")]))
    assert m.state == "AT_STOPOVER"
    assert on_telemetry(m, snap(110 + ms.STOPOVER_MISSING_TICKS)).state == "AT_STOPOVER"
    held = on_telemetry(m, snap(111 + ms.STOPOVER_MISSING_TICKS))
    assert held.state == "HOLD" and "stopover" in held.data["hold_reason"]
    assert on_telemetry(m, snap(500, assemblies=[asm("sso_polar")])).state == "AT_STOPOVER"  # still there: no hold


def test_a_craft_lost_at_the_stopover_raises_an_alert_through_the_daemon(db, stream):
    ms.save(db, two_leg("AT_STOPOVER", stopover_tick=110))
    ground = Ground(db, stream, dispatcher.load_spec())
    ground.tick(120)
    assert ground.state() == "HOLD"
    assert any("stopover sso_polar" in r[0] for r in db.execute("SELECT message FROM decisions WHERE kind = 'alert'"))


def test_the_onward_burn_waits_for_its_departure_tick():
    m = mission("AT_STOPOVER", destination_node="sso_polar", onward={**ONWARD, "depart_tick": 2787}, approved=["onward"])
    assert next_step(m, snap(2785)) is None
    assert next_step(m, snap(2786)).name == "onward"  # one tick ahead: it executes on the next tick
    assert "depart_tick" not in next_step(m, snap(2786)).actions[0]
    assert next_step(m, snap(2787)) is None  # late: never sent


# ---------------------------------------------------------------- waiting at the stopover (#41)

def waiting(**data):
    return mission("AT_STOPOVER", destination_node="sso_polar", onward={**ONWARD, "depart_tick": 2787},
                   approved=["onward"], craft_program="edge-1", **data)


def test_a_craft_that_must_wait_at_the_stopover_gets_a_site_program_bound_first():
    step = next_step(waiting(), snap(2700))
    assert step.name == "bind-craft"
    assert step.actions == [{"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program_id": "edge-1"}]
    assert dispatcher.validate_action(step.actions[0], dispatcher.load_spec()) == []


def test_the_bind_is_sent_once_and_then_the_mission_waits_for_the_window():
    m = on_batch(waiting(), "bind-craft", "done")
    assert m.state == "AT_STOPOVER" and next_step(m, snap(2701)) is None
    assert next_step(m, snap(2786)).name == "onward"


def test_a_failed_bind_does_not_hold_the_mission_or_block_the_burn():
    m = on_batch(waiting(), "bind-craft", "failed", ({"ok": False, "summary": "unknown program"},))
    assert m.state == "AT_STOPOVER" and m.data["craft_bind"] == "failed"
    assert next_step(m, snap(2700)) is None
    assert next_step(m, snap(2786)).name == "onward"


@pytest.mark.parametrize("tick", [2786 - ms.BIND_AT_STOPOVER_MIN_WAIT + 1, 2786, 2800])
def test_the_bind_is_skipped_when_the_window_is_open_or_about_to_open(tick):
    step = next_step(waiting(), snap(tick))
    assert step is None or step.name == "onward"


def test_no_bind_is_sent_without_a_craft_program():
    m = mission("AT_STOPOVER", destination_node="sso_polar", onward={**ONWARD, "depart_tick": 2787}, approved=["onward"])
    assert next_step(m, snap(2700)) is None


def test_the_bind_addresses_the_same_assembly_as_the_onward_burn():
    m = mission("AT_STOPOVER", destination_node="sso_polar", approved=["onward"], craft_program="edge-1",
                onward={**ONWARD, "depart_tick": 2787, "assembly_id": "asm-2"})
    assert next_step(m, snap(2700)).actions[0]["assembly_id"] == "asm-2"
    assert next_step(on_batch(m, "bind-craft", "done"), snap(2786)).actions[0]["assembly_id"] == "asm-2"


def _fly_the_wait(db, stream, wait):
    """Armed loop from arrival at tick 1000 to past the window, with no receipt ever arriving."""
    ms.save(db, mission("AT_STOPOVER", destination_node="sso_polar", approved=["onward"], craft_program="edge-1",
                        stopover_tick=1000, onward={**ONWARD, "depart_tick": 1000 + wait}))
    ground = Ground(db, stream, dispatcher.load_spec())
    for tick in range(1000, 1000 + wait + 3):
        ground.tick(tick, assemblies=[asm("sso_polar")])
    return sent(db, "SELECT step, http_status FROM actions_sent ORDER BY rowid")


@pytest.mark.parametrize("wait", [3, 5, 10, ms.BIND_AT_STOPOVER_MIN_WAIT])
def test_a_short_wait_skips_the_bind_so_an_unanswered_one_cannot_block_the_burn(db, stream, wait):
    assert _fly_the_wait(db, stream, wait) == [("onward", 200)]


@pytest.mark.parametrize("wait", [ms.BIND_AT_STOPOVER_MIN_WAIT + 1, 40])
def test_a_bind_that_is_never_answered_still_lets_the_burn_go_at_the_window(db, stream, wait):
    assert _fly_the_wait(db, stream, wait) == [("bind-craft", 200), ("onward", 200)]
    assert ms.load(db, "m1").state == "AT_STOPOVER" and ms.load(db, "m1").data["craft_bind"] == "timeout"


# ---------------------------------------------------------------- departure windows (#54: one tick late is fatal)

WINDOWS = [{"depart_tick": 2971, "tof_hours": 205.42}, {"depart_tick": 3124, "tof_hours": 194.92}]


def windowed(**data):
    return mission("AT_STOPOVER", destination_node="sso_polar", approved=["onward"],
                   onward={**ONWARD, "windows": WINDOWS}, **data)


def test_the_burn_uses_the_flight_time_of_the_window_it_departs_in():
    assert next_step(windowed(), snap(2970)).actions[0]["tof_hours"] == 205.42
    assert next_step(windowed(), snap(3123)).actions[0]["tof_hours"] == 194.92


@pytest.mark.parametrize("tick", [2969, 2971, 2972, 3000, 3122, 3124])
def test_the_burn_is_sent_only_on_a_window_tick(tick):
    assert next_step(windowed(), snap(tick)) is None


def test_the_lead_before_a_window_can_be_set():
    m = mission("AT_STOPOVER", destination_node="sso_polar", approved=["onward"],
                onward={**ONWARD, "windows": WINDOWS, "lead_ticks": 2})
    assert next_step(m, snap(2969)).name == "onward" and next_step(m, snap(2970)) is None


def test_a_mission_past_its_last_window_is_held_with_an_alert_and_no_burn(db, stream):
    ms.save(db, windowed(stopover_tick=3120))
    ground = Ground(db, stream, dispatcher.load_spec())
    ground.tick(3124, assemblies=[asm("sso_polar")])
    held = ms.load(db, "m1")
    assert held.state == "HOLD" and "window was missed" in held.data["hold_reason"]
    assert sent(db, "SELECT step FROM actions_sent") == []
    assert any("stopover sso_polar" in r[0] for r in db.execute("SELECT message FROM decisions WHERE kind = 'alert'"))


def test_a_burn_in_flight_on_the_last_window_is_not_mistaken_for_a_missed_window(db, stream):
    ms.save(db, windowed(stopover_tick=3120))
    ground = Ground(db, stream, dispatcher.load_spec())
    ground.tick(3123, assemblies=[asm("sso_polar")])
    ground.tick(3124, assemblies=[asm("sso_polar")])  # no receipt yet, and no window left
    assert sent(db, "SELECT step, http_status FROM actions_sent") == [("onward", 200)]
    assert ms.load(db, "m1").state == "AT_STOPOVER"


def test_new_windows_can_be_set_on_a_held_mission_and_resumed(db):
    ms.save(db, ms._hold(windowed(), "the onward window was missed"))
    ms.set_windows(db, "m1", [{"depart_tick": 3277, "tof_hours": 201.0}])
    back = ms.resume(db, "m1")
    assert back.state == "AT_STOPOVER" and "onward" not in back.data["approved"]
    ms.approve(db, "m1", "onward")
    assert next_step(ms.load(db, "m1"), snap(3276)).actions[0]["tof_hours"] == 201.0


def test_windows_need_a_tick_and_a_flight_time(db):
    ms.save(db, windowed())
    with pytest.raises(ValueError):
        ms.set_windows(db, "m1", [{"depart_tick": 3277}])


def test_a_craft_already_carrying_the_onward_id_is_seen_arriving_and_waiting_at_the_stopover():
    # issue #100.2: whether the server renames the craft before or after the burn is not known
    onward = {**ONWARD, "assembly_id": "asm-2"}
    renamed = {"assembly_id": "asm-2", "node_id": "sso_polar", "in_transit": False}
    m = on_telemetry(mission("IN_TRANSIT", destination_node="sso_polar", onward=onward, launched_tick=100),
                     snap(100 + ms.MISSING_ASSEMBLY_TICKS + 10, assemblies=[renamed]))
    assert m.state == "AT_STOPOVER"
    assert on_telemetry(m, snap(m.data["stopover_tick"] + ms.STOPOVER_MISSING_TICKS + 5,
                                assemblies=[renamed])).state == "AT_STOPOVER"
