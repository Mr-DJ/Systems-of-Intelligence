import pytest

from ground_segment import dispatcher as d

BUY = {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 414.07}
REFUEL = {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 414.07}


def test_same_mission_step_and_tick_give_the_same_key():
    assert d.idempotency_key("orbit-1", "fuel", 813) == d.idempotency_key("orbit-1", "fuel", 813) == "orbit-1:fuel:813"


@pytest.mark.parametrize("mission,step,tick", [("a:b", "fuel", 1), ("", "fuel", 1), ("m", "fuel", -1), ("m", "fuel", 1.5)])
def test_key_parts_that_could_collide_or_drift_are_refused(mission, step, tick):
    with pytest.raises(ValueError):
        d.idempotency_key(mission, step, tick)


def test_a_valid_batch_is_built_with_its_key(spec):
    batch = d.build_batch("orbit-1", "fuel", 813, [BUY, REFUEL], spec)
    assert batch.key == "orbit-1:fuel:813" and len(batch.actions) == 2


@pytest.mark.parametrize("action,fragment", [
    ({**BUY, "note": "x"}, "unknown field 'note'"),
    ({"kind": "spot_trade", "node_id": "earth", "commodity": "lox"}, "missing required field 'delta_tonnes'"),
    ({"kind": "teleport"}, "unknown action kind"),
    ({**BUY, "delta_tonnes": "414"}, "must be a number"),
    ({**BUY, "delta_tonnes": True}, "must be a number"),
    ({**BUY, "commodity": "unobtainium"}, "must be one of"),
    ({**BUY, "delta_tonnes": 500.5}, "split the order"),
    ({"kind": "launch_transit", "assembly_id": "asm-1", "transfer_mode": "warp"}, "must be one of"),
    ({"kind": "launch_transit", "assembly_id": "asm-1", "weather_override": "no"}, "true or false"),
])
def test_an_action_the_server_would_reject_is_rejected_locally(spec, action, fragment):
    with pytest.raises(d.BatchRejected) as err:
        d.build_batch("m", "s", 1, [BUY, action], spec)
    assert fragment in str(err.value)


@pytest.mark.parametrize("n", [0, 65])
def test_batch_size_must_be_1_to_64(spec, n):
    with pytest.raises(d.BatchRejected):
        d.build_batch("m", "s", 1, [BUY] * n, spec)


def test_oversized_flight_source_is_rejected():
    spec = {"actions": {"upload_flight_software": {"required": ["name", "phase", "source"],
                                                   "fields": {"name": "string", "phase": "FlightPhase", "source": "string"}}},
            "enums": {"flight_phases": ["ascent"]}}
    big = {"kind": "upload_flight_software", "name": "a", "phase": "ascent", "source": "x" * 24_577}
    assert "larger than" in d.validate_action(big, spec)[0]


def test_live_schema_accepts_the_first_orbit_actions():
    if not d.SCHEMA_PATH.exists():
        pytest.skip("spacerace-docs/schema.json not downloaded")
    spec = d.load_spec()
    assert len(spec["actions"]) == 48
    actions = [BUY, {**REFUEL, "lch4_tonnes": 90.2, "lh2_tonnes": 15.73},
               {"kind": "upload_flight_software", "name": "ascent", "phase": "ascent", "source": "def step(telem, mem):\n    return {}\n"},
               {"kind": "bind_flight_software", "assembly_id": "asm-1", "phase": "ascent", "program_id": "ascent"},
               {"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "leo_return", "launch_azimuth_deg": -20.0}]
    assert d.build_batch("orbit-1", "all", 1, actions, spec).key == "orbit-1:all:1"
    assert d.validate_action({**BUY, "idempotency_key": "x"}, spec)


# ---------------------------------------------------------------- outbox

def test_recording_the_same_batch_twice_keeps_one_row(db, spec):
    batch = d.build_batch("orbit-1", "fuel", 813, [BUY, REFUEL], spec)
    assert d.enqueue(db, batch) is True
    assert d.enqueue(db, batch) is False
    assert db.execute("SELECT COUNT(*), MAX(n_actions) FROM actions_sent").fetchone()[:] == (1, 2)


def test_only_one_batch_is_outstanding_at_a_time(db, spec, stream):
    stream.cursor(100)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY, REFUEL], spec))
    d.enqueue(db, d.build_batch("m", "launch", 11, [REFUEL], spec))
    first = d.next_to_send(db)
    assert first["key"] == "m:fuel:10" and first["actions"] == [BUY, REFUEL]
    d.mark_sent(db, "m:fuel:10", 200, {"ok": True, "queued": 2})
    assert d.next_to_send(db) is None  # waits for the first batch's receipts
    stream.receipt(11), stream.receipt(11)
    assert [r.outcome for r in d.reconcile(db, 11)] == ["done"]
    assert d.next_to_send(db)["key"] == "m:launch:11"


def test_receipts_before_the_batch_was_sent_are_not_counted(db, spec, stream):
    stream.receipt(9, summary="someone else's action")
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {})
    assert d.reconcile(db, 11) == []
    stream.receipt(11, summary="Bought 414 t lox")
    (res,) = d.reconcile(db, 11)
    assert res.outcome == "done" and res.receipts[0]["summary"] == "Bought 414 t lox"


def test_a_failed_receipt_fails_the_batch(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY, REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {})
    stream.receipt(11), stream.receipt(11, ok=False, summary="insufficient lox")
    (res,) = d.reconcile(db, 11)
    assert res.outcome == "failed" and (res.mission, res.step) == ("m", "fuel")
    assert d.reconcile(db, 12) == []  # resolved once


def test_missing_receipts_time_out(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY, REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {})
    stream.receipt(11)
    assert d.reconcile(db, 10 + d.RECEIPT_TIMEOUT_TICKS - 1) == []
    (res,) = d.reconcile(db, 10 + d.RECEIPT_TIMEOUT_TICKS)
    assert res.outcome == "timeout" and len(res.receipts) == 1


def test_a_resend_after_restart_keeps_the_original_stream_position(db, spec, stream):
    stream.cursor(100)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)            # first attempt, then the process dies before the answer is stored
    stream.receipt(11)            # the server ran it anyway
    stream.cursor(150)
    assert d.next_to_send(db)["key"] == "m:fuel:10"   # restart: same key goes out again
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 0, "deduplicated": True})
    assert [r.outcome for r in d.reconcile(db, 12)] == ["done"]


def test_a_refused_batch_is_failed_and_does_not_block_the_next(db, spec):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.enqueue(db, d.build_batch("m", "launch", 11, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 400, {"error": "bad request"})
    assert db.execute("SELECT outcome FROM actions_sent WHERE idempotency_key='m:fuel:10'").fetchone()[0] == "failed"
    assert d.next_to_send(db)["key"] == "m:launch:11"


def test_the_timeout_runs_from_the_send_not_from_the_decision(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))   # decided at tick 10
    d.next_to_send(db)
    stream.pulse(30)                                              # held back; the POST lands at tick 30
    d.mark_sent(db, "m:fuel:10", 200, {})
    assert d.reconcile(db, 31) == []
    stream.receipt(31)
    assert [r.outcome for r in d.reconcile(db, 31)] == ["done"]


def test_a_sent_batch_still_times_out_when_no_receipt_comes(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    stream.pulse(30)
    d.mark_sent(db, "m:fuel:10", 200, {})
    assert d.reconcile(db, 30 + d.RECEIPT_TIMEOUT_TICKS - 1) == []
    assert [r.outcome for r in d.reconcile(db, 30 + d.RECEIPT_TIMEOUT_TICKS)] == ["timeout"]


def test_a_store_and_forward_receipt_keeps_the_batch_open_until_it_executes(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "deploy", 10, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:deploy:10", 200, {})
    stream.receipt(11, summary="QUEUED FOR PASS (qcmd-36974)", created_id="qcmd-36974", command_id="qcmd-36974",
                   execute_tick=16)
    assert d.reconcile(db, 17) == []                              # the tick passing is not a result
    assert d.next_to_send(db) is None                             # nothing else goes out meanwhile
    stream.receipt(16, created_id="asm-36975")                    # the execution receipt: no command id
    (res,) = d.reconcile(db, 17)
    assert res.outcome == "done" and res.receipts[0]["queued"] is True
    assert res.receipts[0]["created_id"] == "asm-36975"           # the real id, never the qcmd-* one
    assert res.receipts[0]["command_id"] == "qcmd-36974"


def test_a_queued_command_that_fails_when_it_runs_fails_the_batch(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "deploy", 10, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:deploy:10", 200, {})
    stream.receipt(11, summary="QUEUED FOR PASS (qcmd-1)", created_id="qcmd-1", command_id="qcmd-1", execute_tick=20)
    stream.receipt(20, ok=False, summary="unknown assembly 'asm-1'")
    (res,) = d.reconcile(db, 21)
    assert res.outcome == "failed" and res.receipts[0]["created_id"] is None


def test_a_queued_command_with_no_execution_receipt_ends_as_unknown(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "deploy", 10, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:deploy:10", 200, {})
    stream.receipt(11, summary="QUEUED FOR PASS (qcmd-1)", created_id="qcmd-1", command_id="qcmd-1", execute_tick=20)
    assert d.reconcile(db, 20 + d.RECEIPT_TIMEOUT_TICKS - 1) == []
    assert [r.outcome for r in d.reconcile(db, 20 + d.RECEIPT_TIMEOUT_TICKS)] == ["timeout"]


def test_an_ok_receipt_about_something_else_is_skipped_not_counted(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY, REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 2})
    stream.receipt(11, summary="bought 414.07t lox at earth_andoya for $55071 ($133/t)")
    stream.receipt(11, summary="bought 5.00t lh2 at earth_andoya for $2775 ($555/t)")   # a console click
    assert d.reconcile(db, 11) == []
    stream.receipt(11, summary="refueled asm-1 at earth_andoya: onboard now 414.07t total")
    (res,) = d.reconcile(db, 11)
    assert res.outcome == "done" and "refueled asm-1" in res.receipts[1]["summary"]


def test_a_batch_the_server_only_partly_queued_is_failed_without_waiting(db, spec, stream):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY, REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 0, "deduplicated": False})
    assert db.execute("SELECT outcome FROM actions_sent").fetchone()[0] == "failed"
    stream.receipt(11)
    assert d.reconcile(db, 11) == []


def test_the_committed_schema_copy_is_used_when_the_download_is_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(d, "SCHEMA_PATH", tmp_path / "missing.json")
    spec = d.load_spec()
    assert len(spec["actions"]) == 48 and "lox" in spec["enums"]["commodities"]


def test_receipts_from_an_older_stream_epoch_are_not_matched(db, spec, stream):
    stream.cursor(50)
    stream.receipt(9), stream.receipt(9)                          # epoch 0, seq 51 and 52
    stream.new_epoch()                                            # server restart: seq starts again
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {})
    assert d.reconcile(db, 11) == []
    stream.receipt(11, summary="bought 414.07t lox at earth_andoya (new epoch)")
    (res,) = d.reconcile(db, 11)
    assert "new epoch" in res.receipts[0]["summary"]


def test_an_unsent_batch_that_got_too_old_is_dropped_and_never_sent(db, spec):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    assert d.reconcile(db, 10 + d.STALE_TICKS - 1) == []
    (res,) = d.reconcile(db, 10 + d.STALE_TICKS)
    assert res.outcome == "stale" and d.next_to_send(db) is None


def test_a_batch_whose_send_keeps_failing_is_given_up_as_unknown_not_sent_late(db, spec):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)                       # attempted: it may have reached the server
    assert d.reconcile(db, 10 + d.STALE_TICKS - 1) == []
    assert d.next_to_send(db)["key"] == "m:fuel:10"            # still retried under the same key
    (res,) = d.reconcile(db, 10 + d.STALE_TICKS)
    assert res.outcome == "timeout" and d.next_to_send(db) is None


def test_a_launch_or_onward_batch_is_posted_on_its_decision_tick_or_not_at_all(db, spec, stream):
    for step in d.SAME_TICK_STEPS:
        stream.pulse(10)
        d.enqueue(db, d.build_batch("m", step, 10, [BUY], spec))
        assert d.next_to_send(db)["key"] == f"m:{step}:10"   # posted; say the server answered 503
        assert d.next_to_send(db)["key"] == f"m:{step}:10"   # same tick: the retry is still allowed
        stream.pulse(11)
        assert d.next_to_send(db) is None                    # a tick later: weather / the window may be gone
        (res,) = d.reconcile(db, 11)
        assert res.outcome == "timeout"                      # it may have run: unknown, never resent
        db.execute("DELETE FROM actions_sent"); db.execute("DELETE FROM stream_packets"); db.commit()


def test_a_launch_batch_never_posted_in_its_tick_is_dropped_as_stale(db, spec, stream):
    stream.pulse(11)
    d.enqueue(db, d.build_batch("m", "launch", 10, [BUY], spec))
    assert d.next_to_send(db) is None
    (res,) = d.reconcile(db, 11)
    assert res.outcome == "stale"


def test_after_a_timeout_nothing_is_sent_until_late_receipts_can_no_longer_arrive(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {})
    timeout_tick = 10 + d.RECEIPT_TIMEOUT_TICKS
    stream.pulse(timeout_tick)
    assert [r.outcome for r in d.reconcile(db, timeout_tick)] == ["timeout"]
    d.enqueue(db, d.build_batch("n", "sell", timeout_tick, [BUY], spec))
    assert d.next_to_send(db) is None
    stream.receipt(timeout_tick + 1, summary="late receipt of the timed-out buy")
    stream.pulse(timeout_tick + d.QUARANTINE_TICKS)
    d.enqueue(db, d.build_batch("n", "sell2", timeout_tick + d.QUARANTINE_TICKS, [BUY], spec))
    job = d.next_to_send(db)
    assert job is not None
    d.mark_sent(db, job["key"], 200, {})
    assert d.reconcile(db, timeout_tick + d.QUARANTINE_TICKS) == []   # the late receipt is not credited to it
    assert db.execute("SELECT outcome FROM actions_sent WHERE idempotency_key = ?", (job["key"],)).fetchone()[0] is None


def test_the_same_mission_step_is_not_recorded_twice_while_unresolved(db, spec):
    assert d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec)) is True
    assert d.enqueue(db, d.build_batch("m", "fuel", 11, [BUY], spec)) is False
    assert db.execute("SELECT COUNT(*) FROM actions_sent").fetchone()[0] == 1


def test_null_is_accepted_for_optional_fields_and_company_ids_are_strings():
    spec = {"actions": {"send_comms": {"required": ["topic", "body"], "fields": {
        "topic": "string", "body": "string", "recipient_id": "CompanyId | null (null broadcasts publicly)"}}}, "enums": {}}
    base = {"kind": "send_comms", "topic": "t", "body": "b"}
    assert d.validate_action({**base, "recipient_id": "co-123"}, spec) == []
    assert d.validate_action({**base, "recipient_id": None}, spec) == []
    assert d.validate_action({**base, "recipient_id": 5}, spec)
    assert d.validate_action({**base, "topic": None}, spec)


def test_every_action_kind_in_the_live_schema_has_a_parseable_shape():
    if not d.SCHEMA_PATH.exists():
        pytest.skip("spacerace-docs/schema.json not downloaded")
    spec = d.load_spec()
    assert d.validate_action({"kind": "send_comms", "topic": "t", "body": "b", "recipient_id": "co-1"}, spec) == []
    for kind, shape in spec["actions"].items():
        for name, type_str in shape["fields"].items():
            assert d._type_error(None, type_str, spec["enums"]) != "crash", (kind, name)


def test_a_deduplicated_batch_does_not_claim_a_later_receipt_from_someone_else(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 0, "deduplicated": True})
    stream.receipt(10 + d.DEDUP_RECEIPT_TICKS + 1, summary="console: spot_trade lh2")
    assert d.reconcile(db, 10 + d.DEDUP_RECEIPT_TICKS + 1) == []
    (res,) = d.reconcile(db, 10 + d.RECEIPT_TIMEOUT_TICKS)
    assert res.outcome == "timeout" and res.receipts == ()


def test_a_retry_that_comes_back_deduplicated_still_gets_its_own_receipt(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 0, "deduplicated": True})   # first POST landed, its answer was lost
    stream.receipt(11, summary="Bought 414 t lox")
    assert [r.outcome for r in d.reconcile(db, 11)] == ["done"]


def test_a_receipt_older_than_the_send_is_not_counted_when_the_ingestor_lags(db, spec, stream):
    stream.pulse(20)
    d.enqueue(db, d.build_batch("m", "fuel", 20, [BUY], spec))
    d.next_to_send(db)
    d.mark_sent(db, "m:fuel:20", 200, {"queued": 1})
    stream.receipt(19, summary="someone else's, written late")
    assert d.reconcile(db, 21) == []


def test_a_batch_waiting_for_a_comms_pass_does_not_hold_up_the_next_one(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("a", "deploy", 10, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "a:deploy:10", 200, {"queued": 1})
    stream.receipt(11, summary="QUEUED FOR PASS (qcmd-1)", created_id="qcmd-1", command_id="qcmd-1", execute_tick=400)
    assert d.reconcile(db, 11) == [] and d.outbox_busy(db) is False
    d.enqueue(db, d.build_batch("b", "fuel", 12, [BUY], spec))
    stream.pulse(12)
    assert d.next_to_send(db)["key"] == "b:fuel:12"
    d.mark_sent(db, "b:fuel:12", 200, {"queued": 1})
    stream.receipt(13)
    assert [(r.mission, r.outcome) for r in d.reconcile(db, 13)] == [("b", "done")]
    stream.receipt(400, summary="refueled asm-1 at leo: onboard now 5.00t total", created_id=None)
    assert [(r.mission, r.outcome) for r in d.reconcile(db, 400)] == [("a", "done")]


def test_an_execution_receipt_is_not_handed_to_a_later_batch(db, spec, stream):
    stream.pulse(10)
    d.enqueue(db, d.build_batch("a", "deploy", 10, [REFUEL], spec))
    d.next_to_send(db)
    d.mark_sent(db, "a:deploy:10", 200, {"queued": 1})
    stream.receipt(11, summary="QUEUED FOR PASS (qcmd-1)", created_id="qcmd-1", command_id="qcmd-1", execute_tick=14)
    d.reconcile(db, 11)
    stream.pulse(12)
    d.enqueue(db, d.build_batch("b", "top-up", 12, [REFUEL], spec))   # same wording as batch a's action
    d.next_to_send(db)
    d.mark_sent(db, "b:top-up:12", 200, {"queued": 1})
    stream.receipt(14, summary="refueled asm-1 at leo: onboard now 5.00t total")   # batch a's execution receipt
    assert [(r.mission, r.outcome) for r in d.reconcile(db, 14)] == [("a", "done")]
    assert d.reconcile(db, 15) == []                                              # batch b still waits for its own


def test_an_answer_that_arrives_after_the_batch_was_given_up_does_not_reopen_it(db, spec):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    d.next_to_send(db)
    assert [r.outcome for r in d.reconcile(db, 10 + d.STALE_TICKS)] == ["timeout"]
    d.mark_sent(db, "m:fuel:10", 200, {"queued": 1})          # the POST was still in flight
    assert db.execute("SELECT http_status, outcome FROM actions_sent").fetchone()[:] == (None, "timeout")


def test_two_binds_of_one_program_each_take_the_receipt_naming_their_own_assembly():
    spec = {"actions": {"bind_site_autonomy": {"required": ["assembly_id", "program_id"],
                                               "fields": {"assembly_id": "string", "program_id": "string"}}}, "enums": {}}
    bind_a = {"kind": "bind_site_autonomy", "assembly_id": "asm-1", "program_id": "edge-9"}
    bind_b = {**bind_a, "assembly_id": "asm-2"}
    assert d.validate_action(bind_a, spec) == []
    for_b = {"ok": True, "queued": False, "summary": "bound Edge Site Autonomy 'fdir' (edge-9) to asm-2"}
    assert d._fits(bind_b, for_b) and not d._fits(bind_a, for_b)


def test_an_id_only_matches_whole_not_as_a_prefix():
    bind = {"kind": "bind_site_autonomy", "assembly_id": "asm-3696", "program_id": "edge-9"}
    other = {"ok": True, "queued": False, "summary": "bound Edge Site Autonomy 'fdir' (edge-9) to asm-36968"}
    mine = {"ok": True, "queued": False, "summary": "bound Edge Site Autonomy 'fdir' (edge-9) to asm-3696 at leo"}
    assert not d._fits(bind, other) and d._fits(bind, mine)


def test_a_failure_that_names_someone_elses_assembly_is_not_ours():
    refuel = {"kind": "refuel_assembly", "assembly_id": "asm-1", "lox_tonnes": 5.0}
    assert d._fits(refuel, {"ok": False, "queued": False, "summary": "insufficient lox at earth_andoya"})
    assert d._fits(refuel, {"ok": False, "queued": False, "summary": "unknown assembly 'asm-1'"})
    assert not d._fits(refuel, {"ok": False, "queued": False, "summary": "unknown assembly 'asm-777'"})


def test_a_row_with_broken_stored_json_does_not_crash_the_outbox(db, spec):
    d.enqueue(db, d.build_batch("m", "fuel", 10, [BUY], spec))
    with db:
        db.execute("UPDATE actions_sent SET http_status = 200, response_json = '{\"response\": \"cut off'")
    assert d.outbox_busy(db) is True and d.next_to_send(db) is None


# ---- issue #100: a failed launch must not be closed from someone else's ok receipt

LAUNCH_ACTION = {"kind": "launch_transit", "assembly_id": "asm-1", "destination_node": "leo_parking",
                 "launch_azimuth_deg": 90.0}


def _receipt(seq, ok, summary, tick=101):
    return {"seq": seq, "tick": tick, "ok": ok, "queued": False, "summary": summary, "created_id": None,
            "command_id": None, "execute_tick": None}


def test_a_failed_launch_is_not_closed_as_done_by_another_senders_ok_receipt():
    ours_fail = _receipt(10, False, "launch refused: blueprint bp-3 not certified")
    other_ok = _receipt(11, True, "bought 5.00t lox at earth_andoya for $700", tick=103)
    (got,) = d.match_receipts([LAUNCH_ACTION], [ours_fail, other_ok], 2**62)
    assert got["seq"] == 10 and not got["ok"]


def test_a_launch_never_takes_an_ok_receipt_that_is_plainly_another_kinds():
    for summary in ("bought 5.00t lox at earth_andoya for $700", "refueled asm-9 at earth_andoya: onboard now 5t",
                    "deployed kit kit-2 as 'X' (asm-7) at sso_polar", "bound Edge Site Autonomy 'c' (edge-1) to asm-7"):
        assert d.match_receipts([LAUNCH_ACTION], [_receipt(11, True, summary)], 2**62) == []
    (got,) = d.match_receipts([LAUNCH_ACTION], [_receipt(12, True, "ORBIT ACHIEVED (flt-5)")], 2**62)
    assert got["ok"]


def test_a_purchase_still_skips_a_failure_that_names_someone_elses_assembly():
    buy = {"kind": "spot_trade", "node_id": "earth", "commodity": "lox", "delta_tonnes": 5.0}
    foreign = _receipt(10, False, "refuel refused: asm-999 not at pad")
    mine = _receipt(11, True, "bought 5.00t lox at earth_andoya for $700")
    (got,) = d.match_receipts([buy], [foreign, mine], 2**62)
    assert got["seq"] == 11
