"""Replays fake stream packets through the ingestor's persist step.

Catches lost or duplicated telemetry: the server keeps only 16 ticks, so anything
the recorder drops or mis-cursors is gone for good.
"""
import json

import pytest

from ground_segment.ingestor import persist_packet


def pkt(seq, tick=None, kind="telemetry_pulse", data=None):
    return {"seq": seq, "tick": seq if tick is None else tick, "kind": kind, "data": data or {"cash": 1}}


def packets(db):
    return db.execute("SELECT stream_epoch, seq, kind FROM stream_packets ORDER BY stream_epoch, seq").fetchall()


def cursor(db):
    return db.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()


def test_in_order_packets_are_stored_and_cursor_advances(db):
    for s in range(1, 6):
        persist_packet(db, 7, pkt(s))
    assert [r[1] for r in packets(db)] == [1, 2, 3, 4, 5]
    assert cursor(db) == (7, 5)


def test_duplicate_packet_is_stored_once(db):
    persist_packet(db, 1, pkt(1))
    persist_packet(db, 1, pkt(1, data={"cash": 999}))  # resend after reconnect
    rows = db.execute("SELECT payload_json FROM stream_packets").fetchall()
    assert len(rows) == 1
    assert json.loads(rows[0][0]) == {"cash": 1}  # first copy wins


def test_backfill_overlapping_live_stream_has_no_duplicates(db):
    for s in (1, 2, 3):
        persist_packet(db, 1, pkt(s))
    for s in (2, 3, 4, 5):  # stream_lagged backfill overlaps what we already have
        persist_packet(db, 1, pkt(s))
    assert [r[1] for r in packets(db)] == [1, 2, 3, 4, 5]
    assert cursor(db) == (1, 5)


def test_same_seq_in_new_epoch_is_a_different_packet(db):
    persist_packet(db, 1, pkt(1))
    persist_packet(db, 2, pkt(1))  # server restarted: seq numbering starts again
    assert packets(db) == [(1, 1, "telemetry_pulse"), (2, 1, "telemetry_pulse")]
    assert cursor(db) == (2, 1)


def test_packet_and_cursor_share_one_transaction(db):
    """If storing the packet fails, the cursor must not move past it."""
    persist_packet(db, 1, pkt(1))
    with pytest.raises(Exception):
        persist_packet(db, 1, {"seq": 2, "tick": 2, "kind": "flight_playback", "data": {"outcome": "x"}})  # no id
    assert cursor(db) == (1, 1)
    assert [r[1] for r in packets(db)] == [1]


@pytest.mark.xfail(strict=True, reason="BUG for Dev 1: persist_packet sets the cursor to the packet's seq even "
                   "when it is older than the cursor, so a late duplicate moves the cursor backwards.")
def test_late_old_packet_does_not_move_cursor_backwards(db):
    for s in (1, 2, 3, 4, 5):
        persist_packet(db, 1, pkt(s))
    persist_packet(db, 1, pkt(3))  # duplicate arrives late
    assert cursor(db) == (1, 5)


@pytest.mark.xfail(strict=True, reason="BUG for Dev 1: one malformed flight_playback (no 'id') raises, the "
                   "reconnect resumes before it and hits it again, so the recorder stalls on it forever.")
def test_malformed_derived_packet_does_not_block_the_stream(db):
    persist_packet(db, 1, {"seq": 1, "tick": 1, "kind": "flight_playback", "data": {"outcome": "x"}})
    persist_packet(db, 1, pkt(2))
    assert [r[1] for r in packets(db)] == [1, 2]


def test_flight_playback_fills_flight_logs(db):
    data = {"id": "f-1", "assembly_id": "a-1", "phase": "ascent", "outcome": "success",
            "diagnostic": "", "achieved_apoapsis_m": 210000.0, "achieved_periapsis_m": 160000.0}
    persist_packet(db, 1, pkt(1, kind="flight_playback", data=data))
    row = db.execute("SELECT flight_id, outcome, achieved_periapsis_m FROM flight_logs").fetchone()
    assert row == ("f-1", "success", 160000.0)


def test_recon_geoscan_fills_cells(db):
    data = {"body_id": "moon", "cells": [
        {"lat_deg": 1.0, "lon_deg": 2.0, "scanned_tick": 10, "grades": {"ice": 0.3}},
        {"lat_deg": 1.5, "lon_deg": 2.0, "scanned_tick": 10, "grades": {}},
    ]}
    persist_packet(db, 1, pkt(1, kind="recon_geoscan", data=data))
    assert db.execute("SELECT count(*) FROM geoscan_cells WHERE body_id='moon'").fetchone()[0] == 2


def test_every_known_packet_kind_is_stored(db):
    kinds = ["telemetry_pulse", "action_receipt", "command_queued", "recon_geoscan", "assay_discovery",
             "flight_playback", "order_fill", "event", "dm_received"]
    data_for = {"recon_geoscan": {"cells": []}, "flight_playback": {"id": "f"}}
    for i, k in enumerate(kinds, 1):
        persist_packet(db, 1, pkt(i, kind=k, data=data_for.get(k, {"x": 1})))
    assert sorted(r[2] for r in packets(db)) == sorted(kinds)
