"""Team database (SQLite, WAL mode).

The ingestor is the only writer of stream tables. Each packet, its derived rows, and the
(stream_epoch, last_seq) cursor are committed in ONE transaction, so a crash can never
leave the cursor ahead of the data or vice versa. Packets are keyed by (stream_epoch, seq)
which makes replays and REST backfills idempotent.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS stream_cursor (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  company_id TEXT,
  stream_epoch INTEGER NOT NULL,
  last_seq INTEGER NOT NULL,
  last_tick INTEGER,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS stream_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,           -- hello | epoch_reset | gap | lagged | backfill | disconnect
  stream_epoch INTEGER,
  detail TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS packets (
  stream_epoch INTEGER NOT NULL,
  seq INTEGER NOT NULL,
  tick INTEGER NOT NULL,
  kind TEXT NOT NULL,
  data TEXT NOT NULL,
  received_at REAL NOT NULL,
  source TEXT NOT NULL,          -- ws | rest
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS packets_kind_tick ON packets(kind, tick);

CREATE TABLE IF NOT EXISTS company_tick (
  tick INTEGER PRIMARY KEY,
  cash REAL, credit_debt REAL,
  beamed_power_revenue_usd REAL, orbital_compute_revenue_usd REAL,
  home_spaceport_id TEXT,
  wind_shear_ms REAL, cloud_cover REAL, lightning_risk REAL,
  clearance TEXT, next_clear_eta_ticks INTEGER,
  in_transit_count INTEGER, command_queue_len INTEGER
);

CREATE TABLE IF NOT EXISTS assembly_tick (
  tick INTEGER NOT NULL,
  assembly_id TEXT NOT NULL,
  label TEXT, blueprint_id TEXT, node_id TEXT, in_transit INTEGER, link_tier TEXT,
  health REAL, battery_kwh REAL, fuel_t REAL, power_ratio REAL, bus_temp_k REAL, has_fault INTEGER,
  alive INTEGER, health_bucket TEXT, power_ok INTEGER, fault_flag INTEGER, next_pass_tick INTEGER,
  raw TEXT NOT NULL,
  PRIMARY KEY (tick, assembly_id)
);

-- Latest known state per assembly. Pass-gated fields only overwrite when present, so a
-- beacon/blackout tick does not erase the last high-gain reading.
CREATE TABLE IF NOT EXISTS assembly_latest (
  assembly_id TEXT PRIMARY KEY,
  tick INTEGER, label TEXT, blueprint_id TEXT, node_id TEXT, in_transit INTEGER, link_tier TEXT,
  health REAL, battery_kwh REAL, fuel_t REAL, power_ratio REAL, bus_temp_k REAL, has_fault INTEGER,
  hg_tick INTEGER, next_pass_tick INTEGER, raw TEXT
);

CREATE TABLE IF NOT EXISTS action_receipts (
  stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER NOT NULL,
  ok INTEGER, summary TEXT, created_id TEXT,
  command_id TEXT, target_node TEXT, queued_for_pass_tick INTEGER, execute_tick INTEGER,
  PRIMARY KEY (stream_epoch, seq)
);

CREATE TABLE IF NOT EXISTS commands (
  command_id TEXT PRIMARY KEY,
  target_node TEXT, queued_tick INTEGER, queued_for_pass_tick INTEGER, execute_tick INTEGER,
  seen_seq INTEGER
);

CREATE TABLE IF NOT EXISTS geoscan_cells (
  body_id TEXT NOT NULL, lat_deg REAL NOT NULL, lon_deg REAL NOT NULL, scanned_tick INTEGER NOT NULL,
  noise_sigma REAL, water_ice REAL, regolith REAL, rare_earths REAL,
  terrain_slope_deg REAL, boulder_hazard REAL, horizon_sun_mask REAL, co2_atm_available INTEGER,
  pass_bandwidth_kbps REAL, raw TEXT NOT NULL,
  PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);

CREATE TABLE IF NOT EXISTS assays (
  tick INTEGER NOT NULL, node_id TEXT NOT NULL, survey_level INTEGER, direct_survey INTEGER,
  revealed_deposits TEXT, discovered_quirk TEXT,
  PRIMARY KEY (node_id, survey_level, tick)
);

CREATE TABLE IF NOT EXISTS flights (
  id TEXT PRIMARY KEY, tick INTEGER, assembly_id TEXT, phase TEXT, outcome TEXT, diagnostic TEXT,
  from_node TEXT, to_node TEXT, body_id TEXT,
  flight_time_s REAL, peak_q_pa REAL, peak_g_load REAL,
  achieved_apoapsis_m REAL, achieved_periapsis_m REAL,
  booster_recovered INTEGER, propellant_remaining_t REAL,
  raw TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_fills (
  id TEXT PRIMARY KEY, tick INTEGER, node_id TEXT, commodity TEXT,
  buyer_id TEXT, seller_id TEXT, price REAL, quantity REAL
);

CREATE TABLE IF NOT EXISTS events (
  stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER,
  severity TEXT, category TEXT, message TEXT,
  PRIMARY KEY (stream_epoch, seq)
);

CREATE TABLE IF NOT EXISTS dms (
  id TEXT PRIMARY KEY, tick INTEGER, sender_id TEXT, recipient_id TEXT, topic TEXT, body TEXT
);

-- Control daemon's durable action log. idempotency_key is deterministic per intent+attempt.
CREATE TABLE IF NOT EXISTS outbox (
  idempotency_key TEXT PRIMARY KEY,
  task TEXT NOT NULL,
  attempt INTEGER NOT NULL,
  tick INTEGER,
  actions TEXT NOT NULL,
  status TEXT NOT NULL,           -- pending | queued | rejected | error
  http_status INTEGER,
  response TEXT,
  created_at REAL NOT NULL,
  sent_at REAL
);

CREATE TABLE IF NOT EXISTS tasks (
  name TEXT PRIMARY KEY,
  state TEXT NOT NULL,            -- todo | sent | done | failed
  attempt INTEGER NOT NULL DEFAULT 0,
  sent_tick INTEGER,
  note TEXT,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
  name TEXT NOT NULL, tick INTEGER NOT NULL, body TEXT NOT NULL, fetched_at REAL NOT NULL,
  PRIMARY KEY (name, tick)
);

CREATE TABLE IF NOT EXISTS fsw_programs (
  name TEXT PRIMARY KEY,           -- e.g. ascent-3f9a1c2b
  role TEXT NOT NULL,              -- ascent | booster_landing | ... | site
  sha256 TEXT NOT NULL,
  source TEXT NOT NULL,
  program_id TEXT,                 -- gnc-* / edge-* once known
  twin_report TEXT,
  hitl_report TEXT,
  created_at REAL NOT NULL
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)  # autocommit; explicit BEGIN
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


class Tx:
    """`with Tx(conn):` -> BEGIN IMMEDIATE ... COMMIT/ROLLBACK."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


# ----------------------------------------------------------------------- cursor
def get_cursor(conn) -> tuple[int | None, int, int | None]:
    row = conn.execute("SELECT stream_epoch, last_seq, last_tick FROM stream_cursor WHERE id=1").fetchone()
    if row is None:
        return None, 0, None
    return row["stream_epoch"], row["last_seq"], row["last_tick"]


def set_cursor(conn, epoch: int, seq: int, tick: int | None, company_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO stream_cursor(id, company_id, stream_epoch, last_seq, last_tick, updated_at) "
        "VALUES (1, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
        "company_id=COALESCE(excluded.company_id, stream_cursor.company_id), stream_epoch=excluded.stream_epoch, "
        "last_seq=excluded.last_seq, last_tick=COALESCE(excluded.last_tick, stream_cursor.last_tick), "
        "updated_at=excluded.updated_at",
        (company_id, epoch, seq, tick, time.time()),
    )


def log_stream(conn, kind: str, epoch: int | None, detail: Any) -> None:
    conn.execute(
        "INSERT INTO stream_log(ts, kind, stream_epoch, detail) VALUES (?,?,?,?)",
        (time.time(), kind, epoch, json.dumps(detail, default=str)),
    )


# ---------------------------------------------------------------------- packets
def store_packet(conn, epoch: int, pkt: dict, source: str) -> bool:
    """Insert one packet + derived rows + advance cursor, atomically. Returns False on duplicate."""
    seq = int(pkt["seq"])
    tick = int(pkt.get("tick") or 0)
    kind = pkt.get("kind", "?")
    data = pkt.get("data") or {}
    with Tx(conn):
        cur = conn.execute(
            "INSERT OR IGNORE INTO packets(stream_epoch, seq, tick, kind, data, received_at, source) VALUES (?,?,?,?,?,?,?)",
            (epoch, seq, tick, kind, json.dumps(data, separators=(",", ":")), time.time(), source),
        )
        if cur.rowcount == 0:
            return False
        _derive(conn, epoch, seq, tick, kind, data)
        _, last_seq, _ = get_cursor(conn)
        if seq > last_seq:
            set_cursor(conn, epoch, seq, tick)
    return True


def _b(v):
    return None if v is None else int(bool(v))


def _derive(conn, epoch: int, seq: int, tick: int, kind: str, d: dict) -> None:
    if kind == "telemetry_pulse":
        w = d.get("home_weather") or {}
        conn.execute(
            "INSERT OR REPLACE INTO company_tick VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                d.get("tick", tick), d.get("cash"), d.get("credit_debt"),
                d.get("beamed_power_revenue_usd"), d.get("orbital_compute_revenue_usd"),
                d.get("home_spaceport_id"), w.get("wind_shear_ms"), w.get("cloud_cover"),
                w.get("lightning_risk"), w.get("clearance"), w.get("next_clear_eta_ticks"),
                d.get("in_transit_count"), d.get("command_queue_len"),
            ),
        )
        for a in d.get("assemblies") or []:
            t = d.get("tick", tick)
            conn.execute(
                "INSERT OR REPLACE INTO assembly_tick VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    t, a.get("assembly_id"), a.get("label"), a.get("blueprint_id"), a.get("node_id"),
                    _b(a.get("in_transit")), a.get("link_tier"), a.get("health"), a.get("battery_kwh"),
                    a.get("fuel_t"), a.get("power_ratio"), a.get("bus_temp_k"), _b(a.get("has_fault")),
                    _b(a.get("alive")), a.get("health_bucket"), _b(a.get("power_ok")), _b(a.get("fault_flag")),
                    a.get("next_pass_tick"), json.dumps(a),
                ),
            )
            hg = a.get("link_tier") == "high_gain_pass"
            conn.execute(
                """INSERT INTO assembly_latest(assembly_id, tick, label, blueprint_id, node_id, in_transit, link_tier,
                     health, battery_kwh, fuel_t, power_ratio, bus_temp_k, has_fault, hg_tick, next_pass_tick, raw)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(assembly_id) DO UPDATE SET
                     tick=excluded.tick, label=COALESCE(excluded.label, label),
                     blueprint_id=COALESCE(excluded.blueprint_id, blueprint_id),
                     node_id=COALESCE(excluded.node_id, node_id), in_transit=excluded.in_transit,
                     link_tier=excluded.link_tier,
                     health=COALESCE(excluded.health, health), battery_kwh=COALESCE(excluded.battery_kwh, battery_kwh),
                     fuel_t=COALESCE(excluded.fuel_t, fuel_t), power_ratio=COALESCE(excluded.power_ratio, power_ratio),
                     bus_temp_k=COALESCE(excluded.bus_temp_k, bus_temp_k), has_fault=COALESCE(excluded.has_fault, has_fault),
                     hg_tick=COALESCE(excluded.hg_tick, hg_tick), next_pass_tick=excluded.next_pass_tick, raw=excluded.raw
                   WHERE excluded.tick >= assembly_latest.tick""",
                (
                    a.get("assembly_id"), t, a.get("label"), a.get("blueprint_id"), a.get("node_id"),
                    _b(a.get("in_transit")), a.get("link_tier"), a.get("health"), a.get("battery_kwh"),
                    a.get("fuel_t"), a.get("power_ratio"), a.get("bus_temp_k"), _b(a.get("has_fault")),
                    t if hg else None, a.get("next_pass_tick"), json.dumps(a),
                ),
            )
    elif kind == "action_receipt":
        conn.execute(
            "INSERT OR IGNORE INTO action_receipts VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                epoch, seq, d.get("tick", tick), _b(d.get("ok")), d.get("summary"), d.get("created_id"),
                d.get("command_id"), d.get("target_node"), d.get("queued_for_pass_tick"), d.get("execute_tick"),
            ),
        )
        if d.get("command_id"):
            _upsert_command(conn, d, seq)
    elif kind == "command_queued":
        _upsert_command(conn, d, seq)
    elif kind == "recon_geoscan":
        for c in d.get("cells") or []:
            g = c.get("grades") or {}
            conn.execute(
                "INSERT OR REPLACE INTO geoscan_cells VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    c.get("body_id", d.get("body_id")), c.get("lat_deg"), c.get("lon_deg"), c.get("scanned_tick", tick),
                    c.get("noise_sigma"), g.get("water_ice"), g.get("regolith"), g.get("rare_earths"),
                    c.get("terrain_slope_deg"), c.get("boulder_hazard"), c.get("horizon_sun_mask"),
                    _b(c.get("co2_atm_available")), d.get("pass_bandwidth_kbps"), json.dumps(c),
                ),
            )
    elif kind == "assay_discovery":
        conn.execute(
            "INSERT OR REPLACE INTO assays VALUES (?,?,?,?,?,?)",
            (tick, d.get("node_id"), d.get("survey_level"), _b(d.get("direct_survey")),
             json.dumps(d.get("revealed_deposits")), d.get("discovered_quirk")),
        )
    elif kind == "flight_playback":
        conn.execute(
            "INSERT OR REPLACE INTO flights VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                d.get("id"), d.get("tick", tick), d.get("assembly_id"), d.get("phase"), d.get("outcome"),
                d.get("diagnostic"), d.get("from_node"), d.get("to_node"), d.get("body_id"), d.get("flight_time_s"),
                d.get("peak_q_pa"), d.get("peak_g_load"), d.get("achieved_apoapsis_m"), d.get("achieved_periapsis_m"),
                _b(d.get("booster_recovered")), d.get("propellant_remaining_t"), json.dumps(d),
            ),
        )
    elif kind == "order_fill":
        conn.execute(
            "INSERT OR REPLACE INTO order_fills VALUES (?,?,?,?,?,?,?,?)",
            (d.get("id"), d.get("tick", tick), d.get("node_id"), d.get("commodity"), d.get("buyer_id"),
             d.get("seller_id"), d.get("price"), d.get("quantity")),
        )
    elif kind == "event":
        conn.execute(
            "INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?)",
            (epoch, seq, d.get("tick", tick), d.get("severity"), d.get("category"), d.get("message")),
        )
    elif kind == "dm_received":
        conn.execute(
            "INSERT OR REPLACE INTO dms VALUES (?,?,?,?,?,?)",
            (d.get("id"), d.get("tick", tick), d.get("sender_id"), d.get("recipient_id"), d.get("topic"), d.get("body")),
        )


def _upsert_command(conn, d: dict, seq: int) -> None:
    conn.execute(
        "INSERT INTO commands VALUES (?,?,?,?,?,?) ON CONFLICT(command_id) DO UPDATE SET "
        "target_node=excluded.target_node, queued_for_pass_tick=excluded.queued_for_pass_tick, "
        "execute_tick=excluded.execute_tick, seen_seq=excluded.seen_seq",
        (d.get("command_id"), d.get("target_node"), d.get("queued_tick", d.get("tick")),
         d.get("queued_for_pass_tick"), d.get("execute_tick"), seq),
    )


# ----------------------------------------------------------------- kv/snapshots
def kv_set(conn, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO kv(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value, default=str), time.time()),
    )


def kv_get(conn, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def save_snapshot(conn, name: str, tick: int, body: Any) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO snapshots(name, tick, body, fetched_at) VALUES (?,?,?,?)",
        (name, tick, json.dumps(body, separators=(",", ":")), time.time()),
    )


def latest_snapshot(conn, name: str) -> tuple[int, Any] | None:
    row = conn.execute("SELECT tick, body FROM snapshots WHERE name=? ORDER BY tick DESC LIMIT 1", (name,)).fetchone()
    return (row["tick"], json.loads(row["body"])) if row else None


def snapshots(conn, name: str) -> Iterable[tuple[int, Any]]:
    for row in conn.execute("SELECT tick, body FROM snapshots WHERE name=? ORDER BY tick", (name,)):
        yield row["tick"], json.loads(row["body"])


def latest_tick(conn) -> int | None:
    row = conn.execute("SELECT MAX(tick) AS t FROM company_tick").fetchone()
    return row["t"] if row and row["t"] is not None else None
