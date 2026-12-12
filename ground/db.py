"""SQLite persistence for every stream packet (the server only keeps 16 ticks)."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "ground.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS packets (
  stream_epoch INTEGER NOT NULL,
  seq INTEGER NOT NULL,
  tick INTEGER,
  kind TEXT,
  data TEXT,
  received_at REAL DEFAULT (strftime('%s','now')),
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_packets_kind_tick ON packets(kind, tick);
CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK (id = 1), stream_epoch INTEGER, last_seq INTEGER);
CREATE TABLE IF NOT EXISTS stream_gaps (at REAL DEFAULT (strftime('%s','now')), stream_epoch INTEGER, from_seq INTEGER, to_seq INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS flights (id TEXT PRIMARY KEY, tick INTEGER, assembly_id TEXT, phase TEXT, outcome TEXT, diagnostic TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS receipts (stream_epoch INTEGER, seq INTEGER, tick INTEGER, ok INTEGER, summary TEXT, created_id TEXT, data TEXT, PRIMARY KEY (stream_epoch, seq));
CREATE TABLE IF NOT EXISTS pulses (tick INTEGER PRIMARY KEY, cash REAL, credit_debt REAL, clearance TEXT, wind REAL, data TEXT);
CREATE TABLE IF NOT EXISTS hitl_runs (at REAL DEFAULT (strftime('%s','now')), program TEXT, request TEXT, response TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at REAL DEFAULT (strftime('%s','now')),
  source TEXT,            -- 'mission:<name>' (deterministic) or 'agent:<name>' (Claude)
  mission TEXT, step TEXT,
  title TEXT, reasoning TEXT,
  actions TEXT,           -- JSON list of action dicts
  idem_key TEXT UNIQUE,
  status TEXT DEFAULT 'pending',   -- pending|approved|rejected|executing|done|failed
  verdict TEXT,           -- governor reason
  after_seq INTEGER, executed_at REAL, finished_at REAL,
  result TEXT             -- JSON receipts
);
CREATE INDEX IF NOT EXISTS idx_prop_status ON proposals(status, id);
CREATE TABLE IF NOT EXISTS missions (name TEXT PRIMARY KEY, phase TEXT, state TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL DEFAULT (strftime('%s','now')),
  tick INTEGER, actor TEXT, kind TEXT, message TEXT, proposal_id INTEGER);
"""


class DB:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.lock = threading.Lock()

    def cursor(self):
        row = self.conn.execute("SELECT stream_epoch, last_seq FROM cursor WHERE id=1").fetchone()
        return (row[0], row[1]) if row else (None, 0)

    def set_cursor(self, epoch, seq):
        with self.lock:
            self.conn.execute("INSERT INTO cursor(id, stream_epoch, last_seq) VALUES (1, ?, ?) "
                              "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, last_seq=excluded.last_seq",
                              (epoch, seq))

    def log_gap(self, epoch, a, b, note):
        with self.lock:
            self.conn.execute("INSERT INTO stream_gaps(stream_epoch, from_seq, to_seq, note) VALUES (?,?,?,?)",
                              (epoch, a, b, note))

    def store_packet(self, epoch: int, p: dict) -> bool:
        """Idempotent insert keyed by (epoch, seq); advances the cursor atomically. Returns True if new."""
        seq, kind, data, tick = p["seq"], p.get("kind"), p.get("data") or {}, p.get("tick")
        with self.lock:
            c = self.conn
            c.execute("BEGIN")
            try:
                cur = c.execute("INSERT OR IGNORE INTO packets(stream_epoch, seq, tick, kind, data) VALUES (?,?,?,?,?)",
                                (epoch, seq, tick, kind, json.dumps(data)))
                new = cur.rowcount == 1
                if new:
                    if kind == "action_receipt":
                        c.execute("INSERT OR IGNORE INTO receipts VALUES (?,?,?,?,?,?,?)",
                                  (epoch, seq, tick, int(bool(data.get("ok"))), data.get("summary"),
                                   data.get("created_id"), json.dumps(data)))
                    elif kind == "flight_playback":
                        c.execute("INSERT OR REPLACE INTO flights VALUES (?,?,?,?,?,?,?)",
                                  (data.get("id"), tick, data.get("assembly_id"), data.get("phase"),
                                   data.get("outcome"), data.get("diagnostic"), json.dumps(data)))
                    elif kind == "telemetry_pulse":
                        w = data.get("home_weather") or {}
                        c.execute("INSERT OR REPLACE INTO pulses VALUES (?,?,?,?,?,?)",
                                  (data.get("tick", tick), data.get("cash"), data.get("credit_debt"),
                                   w.get("clearance"), w.get("wind_shear_ms"), json.dumps(data)))
                c.execute("INSERT INTO cursor(id, stream_epoch, last_seq) VALUES (1, ?, ?) "
                          "ON CONFLICT(id) DO UPDATE SET stream_epoch=excluded.stream_epoch, "
                          "last_seq=max(cursor.last_seq, excluded.last_seq)", (epoch, seq))
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
        return new

    def kv_get(self, k, default=None):
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(row[0]) if row else default

    def kv_set(self, k, v):
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))

    # ---- proposals ----
    def propose(self, source, title, reasoning, actions, idem_key, mission=None, step=None):
        """Insert a proposal; returns its id (existing id if idem_key already proposed)."""
        with self.lock:
            row = self.conn.execute("SELECT id FROM proposals WHERE idem_key=?", (idem_key,)).fetchone()
            if row:
                return row[0], False
            cur = self.conn.execute(
                "INSERT INTO proposals(source, mission, step, title, reasoning, actions, idem_key) VALUES (?,?,?,?,?,?,?)",
                (source, mission, step, title, reasoning, json.dumps(actions), idem_key))
            return cur.lastrowid, True

    def proposal(self, pid):
        self.conn.row_factory = sqlite3.Row
        try:
            r = self.conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
            return dict(r) if r else None
        finally:
            self.conn.row_factory = None

    def proposals(self, status=None, limit=50):
        self.conn.row_factory = sqlite3.Row
        try:
            if status:
                rows = self.conn.execute("SELECT * FROM proposals WHERE status=? ORDER BY id LIMIT ?", (status, limit))
            else:
                rows = self.conn.execute("SELECT * FROM proposals ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(r) for r in rows.fetchall()]
        finally:
            self.conn.row_factory = None

    def update_proposal(self, pid, **fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.conn.execute(f"UPDATE proposals SET {cols} WHERE id=?", (*fields.values(), pid))

    def decision(self, actor, kind, message, proposal_id=None, tick=None):
        with self.lock:
            self.conn.execute("INSERT INTO decisions(tick, actor, kind, message, proposal_id) VALUES (?,?,?,?,?)",
                              (tick, actor, kind, message, proposal_id))

    def latest_pulse(self):
        row = self.conn.execute("SELECT data FROM pulses ORDER BY tick DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    def receipts_since(self, seq):
        return self.conn.execute("SELECT seq, tick, ok, summary, created_id, data FROM receipts WHERE seq > ? ORDER BY seq",
                                 (seq,)).fetchall()
