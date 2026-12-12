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

-- Shared tables for Dev 3 (control loop) and Dev 4 (strategy). Dev 1 owns this file: ask before adding tables.

-- Every action_receipt from the stream, flattened (filled by the ingestor in the same transaction as the packet).
-- Live receipts carry NO idempotency_key: {ok, summary, created_id, tick} and, for store-and-forward,
-- {command_id, execute_tick, queued_for_pass_tick, target_node}. A queued receipt's created_id is a
-- qcmd-* command id, NOT an assembly id. Match receipts to a batch by order: the first N receipts with
-- seq > actions_sent.after_seq.
CREATE TABLE IF NOT EXISTS action_receipts (
    stream_epoch INTEGER NOT NULL, seq INTEGER NOT NULL, tick INTEGER NOT NULL,
    ok INTEGER, created_id TEXT, summary TEXT, command_id TEXT, target_node TEXT, execute_tick INTEGER,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_receipts_seq ON action_receipts (seq);

-- Every batch the daemon sends. HTTP 200 only means queued. after_seq = stream cursor when sent.
CREATE TABLE IF NOT EXISTS actions_sent (
    idempotency_key TEXT PRIMARY KEY, mission TEXT, step TEXT, tick INTEGER, after_seq INTEGER,
    sent_tick INTEGER, stream_epoch INTEGER,  -- stream tick and epoch when first POSTed (receipt matching)
    n_actions INTEGER NOT NULL, actions_json TEXT NOT NULL, http_status INTEGER, response_json TEXT,
    sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, outcome TEXT  -- NULL | done | failed | timeout
);

-- Mission state machine, so a restarted daemon resumes instead of re-buying.
CREATE TABLE IF NOT EXISTS missions (
    mission_id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}', attempts INTEGER NOT NULL DEFAULT 0,
    updated_tick INTEGER, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Strategist -> daemon: proposals only. The daemon's governor approves or rejects each one.
CREATE TABLE IF NOT EXISTS directives (
    id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, title TEXT NOT NULL, reasoning TEXT NOT NULL,
    actions_json TEXT NOT NULL, idempotency_key TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | executing | done | failed
    verdict TEXT, created_tick INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT
);

-- Plain-English decision log for judges: who decided what, and why.
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, tick INTEGER, actor TEXT NOT NULL, kind TEXT NOT NULL,
    ref TEXT, message TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_decisions_id ON decisions (id DESC);

-- Every flight-stand (HITL) run. A stand result comes back as an HTTP response, never as a stream packet,
-- so it is not in flight_logs. Filled by `python -m ground_segment.ingestor stand-run` (ingestor.record_stand_run).
-- source_sha256 ties the result to the exact program text that flew, whatever gnc-* id it was uploaded as.
CREATE TABLE IF NOT EXISTS stand_runs (
    run_id TEXT PRIMARY KEY,            -- the response's flight id when it has one, else stand-<hash of request+response>
    recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, tick INTEGER,
    blueprint_id TEXT, program_id TEXT, source_sha256 TEXT, source_bytes INTEGER, source_path TEXT,
    phase TEXT, spaceport_id TEXT, launch_azimuth_deg REAL, payload_t REAL,
    outcome TEXT NOT NULL, diagnostic TEXT, achieved_apoapsis_m REAL, achieved_periapsis_m REAL,
    propellant_remaining_t REAL, fee_charged_usd REAL,
    request_json TEXT NOT NULL, response_json TEXT NOT NULL  -- response without the per-step telemetry lists
);
CREATE INDEX IF NOT EXISTS idx_stand_runs_source ON stand_runs (source_sha256);

-- Public-data samples (ground_segment/observer.py). Every row comes from a free public GET with no token:
-- what the other teams and the markets are doing, recorded on a timer so trends are measured, not guessed.
CREATE TABLE IF NOT EXISTS market_samples (
    tick INTEGER NOT NULL, sector TEXT NOT NULL, supply REAL, capacity REAL, price REAL, base_price REAL,
    sampled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (tick, sector)
);
-- The public leaderboard masks most columns (cash and revenue read 0 for everyone); these are the ones it shows.
CREATE TABLE IF NOT EXISTS leaderboard_samples (
    tick INTEGER NOT NULL, company_id TEXT NOT NULL, name TEXT, rank INTEGER, nev REAL, off_earth_assets REAL,
    utility_revenue REAL, contracts_completed INTEGER, rfp_wins INTEGER, booster_recoveries INTEGER,
    PRIMARY KEY (tick, company_id)
);
CREATE INDEX IF NOT EXISTS idx_leaderboard_company ON leaderboard_samples (company_id, tick);
CREATE TABLE IF NOT EXISTS shell_risk_samples (
    tick INTEGER NOT NULL, node_id TEXT NOT NULL, collision_risk_pct REAL, orbital_debris_t REAL,
    PRIMARY KEY (tick, node_id)
);
-- Listings and RFPs, stored whole and only when their content changes (sha256 of the payload without its tick).
CREATE TABLE IF NOT EXISTS public_snapshots (
    endpoint TEXT NOT NULL, sha256 TEXT NOT NULL, tick INTEGER, payload_json TEXT NOT NULL,
    sampled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (endpoint, sha256)
);
