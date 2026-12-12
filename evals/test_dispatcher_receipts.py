"""Replay evals for dispatcher receipt matching (issue #33).

Receipts carry no idempotency key, so the dispatcher matches a batch to the first N receipts after the
stream position recorded when it was first sent. These cases come from the Evaluator's review of #29.
The xfails are strict: when Dev 3 fixes a bug the case XPASSes and the marker must be removed.
"""
import json

import pytest

from ground_segment import dispatcher

SPEC = {
    "actions": {
        "spot_trade": {"required": ["node_id", "commodity", "delta_tonnes"],
                       "fields": {"node_id": "string", "commodity": "Commodity", "delta_tonnes": "f64"}},
    },
    "enums": {"commodities": ["lox", "lch4", "lh2"]},
}
BUY = {"kind": "spot_trade", "node_id": "earth_andoya", "commodity": "lox", "delta_tonnes": 10.0}
BUG = "BUG for Dev 3 (issue #33): "


def set_cursor(db, epoch, seq):
    with db:
        db.execute("INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?)", (epoch, seq))


def add_receipt(db, epoch, seq, tick, ok=True, summary="ok"):
    with db:
        db.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, summary, payload_json) "
                   "VALUES (?,?,?,?,?,'{}')", (epoch, seq, tick, int(ok), summary))


def send(db, step, tick, response=None):
    """Decide, record and 'post' one single-action batch; returns its key."""
    batch = dispatcher.build_batch("m1", step, tick, [dict(BUY)], SPEC)
    assert dispatcher.enqueue(db, batch)
    out = dispatcher.next_to_send(db)
    assert out is not None and out["key"] == batch.key
    dispatcher.mark_sent(db, out["key"], 200, response if response is not None else {"queued": 1})
    return out["key"]


def outcome(db, key):
    return db.execute("SELECT outcome FROM actions_sent WHERE idempotency_key = ?", (key,)).fetchone()[0]


def test_batch_closes_from_its_own_receipt(db):
    set_cursor(db, 0, 5)
    key = send(db, "buy", 10)
    assert dispatcher.reconcile(db, current_tick=10) == []
    add_receipt(db, 0, 6, 11)
    resolved = dispatcher.reconcile(db, current_tick=11)
    assert [r.outcome for r in resolved] == ["done"]
    assert outcome(db, key) == "done"


def test_resend_keeps_key_and_body(db):
    set_cursor(db, 0, 5)
    batch = dispatcher.build_batch("m1", "buy", 10, [dict(BUY)], SPEC)
    dispatcher.enqueue(db, batch)
    first = dispatcher.next_to_send(db)
    again = dispatcher.next_to_send(db)  # crash before mark_sent: the same batch goes out again
    assert first["key"] == again["key"] == "m1:buy:10"
    assert json.dumps(first["actions"], sort_keys=True) == json.dumps(again["actions"], sort_keys=True)


@pytest.mark.xfail(strict=True, reason=BUG + "reconcile ignores stream_epoch; an old-epoch receipt with a "
                   "higher seq closes a new batch.")
def test_old_epoch_receipt_does_not_close_new_batch(db):
    add_receipt(db, 0, 900, 300, ok=False, summary="old epoch")
    set_cursor(db, 1, 50)  # server reset: seq restarted in epoch 1
    key = send(db, "buy", 310)
    dispatcher.reconcile(db, current_tick=311)
    assert outcome(db, key) is None


@pytest.mark.xfail(strict=True, reason=BUG + "receipt timeout counts from the decided tick, not the sent tick, "
                   "so a late-sent batch times out at once and its receipt is credited to the next batch.")
def test_timeout_counts_from_send_not_decision(db):
    set_cursor(db, 0, 5)
    key = send(db, "buy", 10)  # decided at tick 10, but only sent now, around tick 500
    dispatcher.reconcile(db, current_tick=501)
    assert outcome(db, key) is None


@pytest.mark.xfail(strict=True, reason=BUG + "a deduplicated / queued=0 answer still waits for N receipts and "
                   "takes someone else's receipt as its own.")
def test_deduplicated_batch_does_not_claim_foreign_receipt(db):
    set_cursor(db, 0, 5)
    send(db, "buy", 10, response={"queued": 0, "deduplicated": True})
    add_receipt(db, 0, 6, 11, summary="console: spot_trade lh2")  # a teammate's console action
    resolved = dispatcher.reconcile(db, current_tick=11)
    assert all(len(r.receipts) == 0 for r in resolved)
