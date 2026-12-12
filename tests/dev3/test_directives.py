import json

from ground_segment import daemon, dispatcher

FREE = {"kind": "cancel_market_order", "order_id": "ord-1"}
SELL = {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": -5.0}
BUY = {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 10.0}
REFUEL = {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 5.0}
LAUNCH = {"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "leo", "launch_azimuth_deg": 90.0}
RICH = {"tick": 10, "cash": 5_000_000.0, "home_weather": {"clearance": "clear"},
        "assemblies": [{"assembly_id": "asm-1", "node_id": "earth_kourou"}]}


def row(actions, **extra):
    return {"id": 1, "created_tick": 5, "actions_json": json.dumps(actions) if not isinstance(actions, str) else actions,
            **extra}


def test_governor_rejects_actions_that_are_not_a_json_list(spec):
    assert daemon.govern(row("not json"), RICH, spec).decision == "reject"
    assert daemon.govern(row({"kind": "x"}), RICH, spec).decision == "reject"


def test_governor_rejects_empty_oversized_or_invalid_batches(spec):
    assert daemon.govern(row([]), RICH, spec).decision == "reject"
    assert daemon.govern(row([FREE] * 65), RICH, spec).decision == "reject"
    bad = daemon.govern(row([{**FREE, "surprise": 1}]), RICH, spec)
    assert bad.decision == "reject" and "unknown field" in bad.reason


def test_governor_rejects_a_weather_override_launch(spec):
    verdict = daemon.govern(row([{**LAUNCH, "weather_override": True}]), RICH, spec)
    assert verdict.decision == "reject" and "weather_override" in verdict.reason


def test_governor_approves_free_actions_on_its_own(spec):
    assert daemon.govern(row([FREE]), RICH, spec).decision == "approve"


def test_governor_sends_anything_that_spends_money_to_a_person(spec):
    for actions in ([BUY], [SELL], [LAUNCH], [REFUEL], [FREE, REFUEL]):
        verdict = daemon.govern(row(actions), RICH, spec)
        assert verdict.decision == "needs_human" and "person must approve" in verdict.reason


def test_governor_denies_unclassified_kinds_by_default(spec):
    spec = {**spec, "actions": {**spec["actions"], "brand_new_action": {"required": [], "fields": {}}}}
    assert daemon.govern(row([{"kind": "brand_new_action"}]), RICH, spec).decision == "needs_human"


def test_governor_sends_a_program_bind_or_delete_to_a_person():
    """Free, but it changes what a craft that is already flying or earning does on its next tick."""
    spec = dispatcher.load_spec()  # the bundled server schema: the fixture spec has only a few kinds
    for action in ({"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program_id": "edge-1"},
                   {"kind": "delete_site_autonomy", "program_id": "edge-1"},
                   {"kind": "bind_flight_software", "assembly_id": "asm-1", "phase": "ascent", "program_id": "gnc-1"},
                   {"kind": "delete_flight_software", "program_id": "gnc-1"}):
        verdict = daemon.govern(row([action]), RICH, spec)
        assert verdict.decision == "needs_human" and "person must approve" in verdict.reason, action


def test_governor_still_approves_an_upload_on_its_own():
    spec = dispatcher.load_spec()
    upload = {"kind": "upload_site_autonomy", "name": "p", "source": "def step_site(telem, mem):\n    return {}\n"}
    assert daemon.govern(row([upload]), RICH, spec).decision == "approve"


def propose(db, actions, created_tick=5):
    with db:
        cur = db.execute("INSERT INTO directives (source, title, reasoning, actions_json, created_tick) "
                         "VALUES ('strategist', 't', 'r', ?, ?)", (json.dumps(actions), created_tick))
    return cur.lastrowid


def status(db, directive_id):
    return db.execute("SELECT status FROM directives WHERE id = ?", (directive_id,)).fetchone()[0]


def governor_log(db):
    return [r[0] for r in db.execute("SELECT message FROM decisions WHERE actor = 'governor' ORDER BY id")]


def test_a_free_directive_is_approved_and_recorded_under_a_key_from_its_creation_tick(db, spec):
    d = propose(db, [FREE], created_tick=5)
    keys = daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), RICH, armed=True)
    assert keys == [f"directive-{d}:run:5"]
    assert status(db, d) == "executing"
    assert db.execute("SELECT tick FROM actions_sent").fetchone()[0] == 10  # receipt timeout counts from now
    assert len(governor_log(db)) == 1


def test_a_paid_directive_waits_for_a_person_and_is_logged_only_once(db, spec):
    d = propose(db, [BUY])
    policy = daemon.DirectivePolicy(spec)
    for tick in (10, 11, 12):
        assert daemon.tick_once(db, spec, policy, {**RICH, "tick": tick}, armed=True) == []
    assert status(db, d) == "pending"
    assert len(governor_log(db)) == 1 and "person must approve" in governor_log(db)[0]


def test_an_invalid_directive_is_rejected_with_its_reason(db, spec):
    d = propose(db, [{**FREE, "surprise": 1}])
    daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), RICH, armed=True)
    assert status(db, d) == "rejected"
    assert "unknown field" in db.execute("SELECT verdict FROM directives").fetchone()[0]
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0


def test_a_human_approved_purchase_is_held_for_cash_then_sent(db, spec):
    d = propose(db, [BUY])
    policy = daemon.DirectivePolicy(spec)
    daemon.tick_once(db, spec, policy, RICH, armed=True)
    with db:
        db.execute("UPDATE directives SET status = 'approved' WHERE id = ?", (d,))
    assert daemon.tick_once(db, spec, policy, {**RICH, "tick": 11, "cash": 1000.0}, armed=True) == []
    assert status(db, d) == "approved"
    assert daemon.tick_once(db, spec, policy, {**RICH, "tick": 13}, armed=True) == [f"directive-{d}:run:5"]
    assert status(db, d) == "executing"
    assert [m.split(":")[0] for m in governor_log(db)] == ["needs a person", "held", "approved by a person"]


def test_an_earth_launch_is_never_sent_from_a_directive_even_when_a_person_approved_it(db, spec):
    # PR #92 review: a directive would skip the launch commit criteria, so every Earth launch is a mission
    d = propose(db, [LAUNCH])
    policy = daemon.DirectivePolicy(spec)
    daemon.tick_once(db, spec, policy, RICH, armed=True)
    with db:
        db.execute("UPDATE directives SET status = 'approved' WHERE id = ?", (d,))
    for tick in (11, 12, 13):
        assert daemon.tick_once(db, spec, policy, {**RICH, "tick": tick}, armed=True) == []
    assert status(db, d) == "approved" and db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0
    assert "mission" in governor_log(db)[-1]


def run_to_receipt(db, spec, stream, ok):
    d = propose(db, [FREE])
    policy = daemon.DirectivePolicy(spec)
    daemon.tick_once(db, spec, policy, RICH, armed=True)
    dispatcher.mark_sent(db, dispatcher.next_to_send(db)["key"], 200, {"queued": 1})
    stream.receipt(11, ok=ok, summary="order cancelled" if ok else "no such order")
    daemon.tick_once(db, spec, policy, {**RICH, "tick": 11}, armed=True)
    return d


def test_a_directive_is_done_when_its_receipts_are_ok(db, spec, stream):
    d = run_to_receipt(db, spec, stream, ok=True)
    assert db.execute("SELECT status, finished_at IS NOT NULL FROM directives WHERE id = ?", (d,)).fetchone()[:] == ("done", 1)


def test_a_failed_directive_keeps_the_reason_and_is_never_resent(db, spec, stream):
    d = run_to_receipt(db, spec, stream, ok=False)
    assert db.execute("SELECT status, verdict FROM directives WHERE id = ?", (d,)).fetchone()[:] == \
        ("failed", "failed: no such order")
    assert daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), {**RICH, "tick": 12}, armed=True) == []
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 1


def test_a_receipt_timeout_fails_the_directive(db, spec, stream):
    d = propose(db, [FREE])
    policy = daemon.DirectivePolicy(spec)
    stream.pulse(10)
    daemon.tick_once(db, spec, policy, RICH, armed=True)
    dispatcher.mark_sent(db, dispatcher.next_to_send(db)["key"], 200, {"queued": 1})
    daemon.tick_once(db, spec, policy, {**RICH, "tick": 10 + dispatcher.RECEIPT_TIMEOUT_TICKS}, armed=True)
    assert status(db, d) == "failed"


def test_after_a_restart_an_executing_directive_is_not_recorded_twice(db, spec):
    d = propose(db, [FREE])
    daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), RICH, armed=True)
    assert daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), {**RICH, "tick": 30}, armed=True) == []
    assert [k[0] for k in db.execute("SELECT idempotency_key FROM actions_sent")] == [f"directive-{d}:run:5"]


def test_a_directive_marked_executing_but_never_recorded_is_recorded_after_a_restart(db, spec):
    d = propose(db, [FREE])
    daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), RICH, armed=False)  # dry run: nothing recorded
    assert status(db, d) == "executing"
    keys = daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), {**RICH, "tick": 30}, armed=True)
    assert keys == [f"directive-{d}:run:5"]


def test_the_default_policy_runs_directives_and_ignores_them_in_missions(db, spec, stream):
    policy = daemon.Policies(daemon.MissionPolicy(), daemon.DirectivePolicy(spec))
    d = propose(db, [FREE])
    daemon.tick_once(db, spec, policy, RICH, armed=True)
    dispatcher.mark_sent(db, dispatcher.next_to_send(db)["key"], 200, {"queued": 1})
    stream.receipt(11, summary="order cancelled")
    daemon.tick_once(db, spec, policy, {**RICH, "tick": 11}, armed=True)
    assert status(db, d) == "done"


def test_a_dry_run_never_moves_an_approved_directive_to_executing(db, spec):
    d = propose(db, [LAUNCH])
    with db:
        db.execute("UPDATE directives SET status = 'approved' WHERE id = ?", (d,))
    policy = daemon.DirectivePolicy(spec, armed=False)
    assert daemon.tick_once(db, spec, policy, RICH, armed=False) == []
    assert status(db, d) == "approved"


def test_a_directive_that_never_reached_the_outbox_is_checked_again_before_it_is_sent(db, spec):
    d = propose(db, [BUY])
    with db:
        db.execute("UPDATE directives SET status = 'executing' WHERE id = ?", (d,))   # left over from an unarmed run
    broke = {**RICH, "tick": 900, "cash": 0.0}
    assert daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), broke, armed=True) == []
    assert status(db, d) == "approved" and db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 0
    assert daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), {**RICH, "tick": 901}, armed=True) == [f"directive-{d}:run:5"]


def test_new_decisions_wait_while_a_batch_is_unresolved(db, spec):
    first, second = propose(db, [FREE]), propose(db, [FREE], created_tick=6)
    policy = daemon.DirectivePolicy(spec)
    assert len(daemon.tick_once(db, spec, policy, RICH, armed=True)) == 2
    third = propose(db, [FREE], created_tick=7)
    assert daemon.tick_once(db, spec, policy, {**RICH, "tick": 11}, armed=True) == []
    assert status(db, third) == "pending"


def test_a_launch_directive_for_a_craft_in_transit_with_no_node_does_not_crash_the_tick(db, spec):
    # Found by the invariant search: an in-transit assembly can report node_id null; hold_reason called
    # .startswith on it, raised, and wedged every tick (missions included) until the craft landed.
    d = propose(db, [LAUNCH])
    with db:
        db.execute("UPDATE directives SET status = 'approved' WHERE id = ?", (d,))
    moving = {**RICH, "tick": 11, "assemblies": [{"assembly_id": "asm-1", "node_id": None, "in_transit": True}]}
    assert daemon.tick_once(db, spec, daemon.DirectivePolicy(spec), moving, armed=True) == []
    assert status(db, d) == "approved"
