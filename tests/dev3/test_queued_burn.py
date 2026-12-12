"""A queued onward burn that would execute after its window is cancelled; an on-time one is left alone."""
import json

import pytest

from ground_segment import dispatcher
from ground_segment import missions as ms
from ground_segment.missions import Mission, MissionPolicy

from test_missions import BASE, CLEAR, ONWARD, Ground, asm, sent

SPEC = dispatcher.load_spec(dispatcher.BUNDLED_SCHEMA_PATH)
WINDOWS = [{"depart_tick": 2971, "tof_hours": 205.42}, {"depart_tick": 3124, "tof_hours": 194.92}]
HERE = [asm("sso_polar")]


def start(db, stream, windows=WINDOWS):
    ms.save(db, Mission("m1", "AT_STOPOVER", {**BASE, "destination_node": "sso_polar", "approved": ["onward"],
                                              "stopover_tick": 2900, "onward": {**ONWARD, "windows": windows}}))
    g = Ground(db, stream, SPEC)
    g.tick(2970, assemblies=HERE)  # the burn goes on the first window's send tick
    return g


def queue_notice(stream, execute_tick, tick=2971):
    stream.receipt(tick, summary="QUEUED FOR PASS (qcmd-7) launch_transit asm-1", command_id="qcmd-7",
                   execute_tick=execute_tick)


def steps(db):
    return [r[0] for r in sent(db, "SELECT step FROM actions_sent ORDER BY rowid")]


def posted_actions(g):
    return [a for body in g.posted for a in json.loads(body)["actions"]]


def alerts(db):
    return [r[0] for r in db.execute("SELECT message FROM decisions WHERE kind = 'alert'")]


@pytest.fixture(autouse=True)
def every_action_matches_the_schema(request):
    yield
    g = getattr(request.node, "ground", None)
    if g:
        assert [e for a in posted_actions(g) for e in dispatcher.validate_action(a, SPEC)] == []


def test_an_on_time_queued_burn_is_left_alone(db, stream, request):
    g = request.node.ground = start(db, stream)
    queue_notice(stream, execute_tick=2971)
    g.tick(2971, assemblies=HERE)
    g.tick(2972, assemblies=HERE)
    assert steps(db) == ["onward"] and g.state() == "AT_STOPOVER"
    stream.receipt(2971, summary="ORBIT ACHIEVED (trn-1)")  # the execution receipt at execute_tick
    g.tick(2973, assemblies=[asm("sso_polar", in_transit=True)])
    assert g.state() in ("LAUNCHED", "IN_TRANSIT") and steps(db) == ["onward"]


def test_a_late_queued_burn_is_cancelled_once(db, stream, request):
    g = request.node.ground = start(db, stream)
    queue_notice(stream, execute_tick=2972)
    for t in (2971, 2972, 2973):
        g.tick(t, assemblies=HERE)
    assert steps(db) == ["onward", "cancel-onward"]
    assert posted_actions(g)[-1] == {"kind": "cancel_queued_command", "command_id": "qcmd-7"}
    q = ms.load(db, "m1").data["onward_queued"]
    assert (q["command_id"], q["execute_tick"], q["depart_tick"], q["late"]) == ("qcmd-7", 2972, 2971, True)


def test_after_a_cancel_the_next_window_burn_goes_with_its_own_flight_time(db, stream, request):
    g = request.node.ground = start(db, stream)
    queue_notice(stream, execute_tick=2972)
    g.tick(2971, assemblies=HERE)
    stream.receipt(2972, summary="cancelled queued command qcmd-7")
    g.tick(2972, assemblies=HERE)
    m = ms.load(db, "m1")
    assert m.state == "AT_STOPOVER" and not m.data["onward_sent"] and m.data["spent_windows"] == [2971]
    assert "onward" in m.data["approved"]  # already approved by a person; the same burn, a later window
    g.tick(3000, assemblies=HERE)
    assert steps(db) == ["onward", "cancel-onward"]
    g.tick(3123, assemblies=HERE)
    assert steps(db) == ["onward", "cancel-onward", "onward"]
    assert posted_actions(g)[-1]["tof_hours"] == 194.92


def test_the_late_burns_own_receipt_after_a_cancel_does_not_move_the_mission(db, stream, request):
    g = request.node.ground = start(db, stream)
    queue_notice(stream, execute_tick=2972)
    g.tick(2971, assemblies=HERE)
    stream.receipt(2972, summary="cancelled queued command qcmd-7")
    stream.receipt(2972, summary="ORBIT ACHIEVED (trn-1)")
    for t in (2972, 2973, 2990):
        g.tick(t, assemblies=HERE)
    m = ms.load(db, "m1")
    assert m.state == "AT_STOPOVER" and not m.data["onward_sent"] and steps(db) == ["onward", "cancel-onward"]


@pytest.mark.parametrize("answer", ["failed", "unanswered"])
def test_a_cancel_that_fails_or_is_not_answered_holds_with_an_alert_naming_the_tick(db, stream, request, answer):
    g = request.node.ground = start(db, stream)
    queue_notice(stream, execute_tick=2972)
    g.tick(2971, assemblies=HERE)
    if answer == "failed":
        stream.receipt(2972, ok=False, summary="no pending command qcmd-7")
    for t in range(2972, 2972 + dispatcher.RECEIPT_TIMEOUT_TICKS + 1):
        g.tick(t, assemblies=HERE)
    m = ms.load(db, "m1")
    assert m.state == "HOLD" and "may still execute at tick 2972" in m.data["hold_reason"]
    assert any("may still execute at tick 2972" in a for a in alerts(db))
    assert steps(db) == ["onward", "cancel-onward"]


def test_a_cancel_with_no_window_left_ends_in_the_missed_window_hold(db, stream, request):
    g = request.node.ground = start(db, stream, windows=WINDOWS[:1])
    queue_notice(stream, execute_tick=2973)
    g.tick(2971, assemblies=HERE)
    stream.receipt(2972, summary="cancelled queued command qcmd-7")
    g.tick(2972, assemblies=HERE)
    m = ms.load(db, "m1")
    assert m.state == "HOLD" and "window was missed" in m.data["hold_reason"]
    assert steps(db) == ["onward", "cancel-onward"]


@pytest.mark.parametrize("crash", ["after reconcile", "after decide"])
def test_a_restart_between_the_queue_notice_and_the_cancel_still_cancels_once(db, stream, request, crash):
    g = start(db, stream)
    queue_notice(stream, execute_tick=2972)
    stream.pulse(2971, cash=5e6, home_weather=CLEAR, assemblies=HERE)
    dispatcher.reconcile(db, 2971)
    if crash == "after decide":
        MissionPolicy().decide({"tick": 2971, "cash": 5e6, "home_weather": CLEAR, "assemblies": HERE}, db)
    g2 = request.node.ground = Ground(db, stream, SPEC)  # a new daemon, nothing in memory
    g2.posted = g.posted
    for t in (2972, 2973, 2974):
        g2.tick(t, assemblies=HERE)
    assert steps(db) == ["onward", "cancel-onward"]
    assert posted_actions(g2)[-1] == {"kind": "cancel_queued_command", "command_id": "qcmd-7"}


def test_an_immediate_burn_is_not_cancelled(db, stream, request):
    g = request.node.ground = start(db, stream)
    stream.receipt(2971, summary="ORBIT ACHIEVED (trn-1)")
    g.tick(2971, assemblies=[asm("sso_polar", in_transit=True)])
    g.tick(2972, assemblies=[asm("sso_polar", in_transit=True)])
    assert steps(db) == ["onward"] and ms.load(db, "m1").data.get("onward_queued") is None


def test_a_one_leg_mission_with_a_late_queued_batch_is_not_cancelled(db, stream, request):
    ms.save(db, Mission("m1", "AWAITING_WEATHER", {**BASE, "approved": ["launch"], "launch_gate": "waived"}))
    g = request.node.ground = Ground(db, stream, SPEC)
    on_pad = [{"assembly_id": BASE["assembly_id"], "node_id": "earth_andoya", "in_transit": False}]
    g.tick(100, assemblies=on_pad)  # the launch gate wants the vehicle on the pad
    stream.receipt(101, summary="QUEUED FOR PASS (qcmd-9)", command_id="qcmd-9", execute_tick=110)
    for t in (101, 102, 103):
        g.tick(t, assemblies=on_pad)
    assert steps(db) == ["launch"] and g.state() == "AWAITING_WEATHER"
