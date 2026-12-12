"""Ingestor checks: idempotent persistence plus a live end-to-end run.

The end-to-end test starts the real `ground_segment.ingestor` module as a
subprocess against the in-process mock server, then terminates it and inspects
the SQLite file. This exercises Dev 1's code without modifying it.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from ground_segment.ingestor import open_db, persist_packet
from mock.mock_server import MockWorld, running

ROOT = Path(__file__).resolve().parents[1]


def _packet(seq: int = 1, tick: int = 1) -> dict:
    return {"seq": seq, "tick": tick, "kind": "telemetry_pulse", "data": {"cash": 1.0}}


def test_persist_is_idempotent(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    pkt = _packet()
    persist_packet(conn, 0, pkt)
    persist_packet(conn, 0, pkt)
    count = conn.execute("SELECT COUNT(*) FROM stream_packets").fetchone()[0]
    assert count == 1
    epoch, last_seq = conn.execute(
        "SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1"
    ).fetchone()
    assert (epoch, last_seq) == (0, 1)


def test_same_seq_in_new_epoch_is_kept(tmp_path):
    conn = open_db(str(tmp_path / "g.db"))
    persist_packet(conn, 0, _packet())
    persist_packet(conn, 1, _packet())
    assert conn.execute("SELECT COUNT(*) FROM stream_packets").fetchone()[0] == 2


def test_ingestor_records_live_stream(tmp_path):
    world = MockWorld(prefill=3)
    db = tmp_path / "ground_segment.db"
    env = {
        **os.environ,
        "SPACERACE_API_URL": "",
        "SPACERACE_API_TOKEN": "sr-test",
        "DB_PATH": str(db),
    }
    with running(world, tick_ms=10) as srv:
        env["SPACERACE_API_URL"] = srv.url
        proc = subprocess.Popen(
            [sys.executable, "-m", "ground_segment.ingestor"],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.time() + 20.0
            while time.time() < deadline:
                if proc.poll() is not None:
                    raise AssertionError(f"ingestor exited: {proc.stdout.read()}")
                if db.exists():
                    try:
                        conn = sqlite3.connect(db, timeout=2.0)
                        n = conn.execute("SELECT COUNT(*) FROM stream_packets").fetchone()[0]
                        conn.close()
                        if n >= 8:
                            break
                    except sqlite3.Error:
                        pass
                time.sleep(0.1)
            else:
                raise AssertionError("ingestor never wrote 8 packets")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    conn = sqlite3.connect(db)
    counts = dict(conn.execute("SELECT kind, COUNT(*) FROM stream_packets GROUP BY kind"))
    assert counts.get("telemetry_pulse", 0) >= 8
    epoch, last_seq = conn.execute(
        "SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1"
    ).fetchone()
    assert epoch == 0
    assert last_seq >= 8
