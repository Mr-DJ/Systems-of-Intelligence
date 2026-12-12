CREATE TABLE IF NOT EXISTS stream_cursor (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    stream_epoch  INTEGER NOT NULL DEFAULT 0,
    last_seq      INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stream_packets (
    stream_epoch  INTEGER NOT NULL,
    seq           INTEGER NOT NULL,
    tick          INTEGER NOT NULL,
    kind          TEXT    NOT NULL,
    payload_json  TEXT    NOT NULL,
    received_at   TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_packets_kind_tick ON stream_packets (kind, tick DESC);
CREATE TABLE IF NOT EXISTS stream_gaps (
    stream_epoch INTEGER, from_seq INTEGER, evicted_before_seq INTEGER,
    noted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS geoscan_cells (
    body_id TEXT NOT NULL, lat_deg REAL NOT NULL, lon_deg REAL NOT NULL, scanned_tick INTEGER NOT NULL,
    noise_sigma REAL, grades_json TEXT NOT NULL, terrain_slope_deg REAL, boulder_hazard REAL, horizon_sun_mask REAL,
    PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);
CREATE TABLE IF NOT EXISTS flight_logs (
    flight_id TEXT PRIMARY KEY, tick INTEGER NOT NULL, assembly_id TEXT NOT NULL, phase TEXT NOT NULL,
    outcome TEXT NOT NULL, diagnostic TEXT NOT NULL, achieved_apoapsis_m REAL, achieved_periapsis_m REAL,
    payload_json TEXT NOT NULL
);
