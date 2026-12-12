"""Stream recorder: saves every Space Race stream packet to SQLite before the server's 16-tick buffer drops it.

Based on the event cookbook (cookbooks/stream-ingestor). Run:  .venv/bin/python -m ground_segment.ingestor
Needs SPACERACE_API_URL and SPACERACE_API_TOKEN in the environment (or .env).
"""
import asyncio
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parent.parent

# Live connection state, read by the supervisor's /status page.
STATE = {"connected": False, "last_packet_at": None, "last_error": None, "reconnects": 0}


def load_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def open_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row  # rows index by name and by position
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")  # daemon/strategist read while we write
    conn.executescript((Path(__file__).parent / "schema.sql").read_text())
    migrate(conn)
    return conn


# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS doesn't touch existing DBs, so add
# them in place. Add-only, idempotent and safe while other processes have the DB open.
ADDED_COLUMNS = {
    "actions_sent": [("sent_tick", "INTEGER"), ("stream_epoch", "INTEGER")],
}


def migrate(conn: sqlite3.Connection) -> None:
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                try:
                    with conn:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                except sqlite3.OperationalError as exc:  # another process added it first
                    if "duplicate column" not in str(exc):
                        raise


def persist_packet(conn: sqlite3.Connection, epoch: int, pkt: dict) -> int:
    seq, tick, kind, data = pkt["seq"], pkt["tick"], pkt["kind"], pkt.get("data", {})
    with conn:  # one transaction: packet + derived rows + cursor
        prev = conn.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()
        if prev and prev[0] == epoch and prev[1] and seq > prev[1] + 1:
            # The server's 16-tick buffer moved past us: record the hole instead of hiding it.
            conn.execute("INSERT INTO stream_gaps (stream_epoch, from_seq, evicted_before_seq) VALUES (?,?,?)",
                         (epoch, prev[1], seq))
        conn.execute(
            "INSERT OR IGNORE INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) VALUES (?,?,?,?,?)",
            (epoch, seq, tick, kind, json.dumps(data)),
        )
        # Derived rows go in a savepoint: a malformed packet is still stored and the cursor still moves,
        # so one bad packet can never make the recorder reconnect and replay it forever (issue #11).
        conn.execute("SAVEPOINT derived")
        try:
            _store_derived(conn, epoch, seq, tick, kind, data)
            conn.execute("RELEASE SAVEPOINT derived")
        except Exception as exc:
            conn.execute("ROLLBACK TO SAVEPOINT derived")
            conn.execute("RELEASE SAVEPOINT derived")
            print(f"[ingestor] seq={seq} kind={kind}: stored raw packet only, derived rows skipped ({exc!r})")
        if not prev or prev[0] != epoch or seq > prev[1]:
            conn.execute(
                "INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq, updated_at) VALUES (1,?,?,CURRENT_TIMESTAMP)",
                (epoch, seq),
            )
    if kind in ("action_receipt", "event", "flight_playback"):
        print(f"[{kind}] tick={tick} {json.dumps(data)[:240]}")
    return seq


def _store_derived(conn: sqlite3.Connection, epoch: int, seq: int, tick: int, kind: str, data: dict) -> None:
    if kind == "recon_geoscan":
        for c in data.get("cells", []):
            conn.execute(
                """INSERT OR REPLACE INTO geoscan_cells (body_id, lat_deg, lon_deg, scanned_tick, noise_sigma,
                   grades_json, terrain_slope_deg, boulder_hazard, horizon_sun_mask) VALUES (?,?,?,?,?,?,?,?,?)""",
                (c.get("body_id", data.get("body_id")), c["lat_deg"], c["lon_deg"], c["scanned_tick"],
                 c.get("noise_sigma"), json.dumps(c.get("grades", {})), c.get("terrain_slope_deg"),
                 c.get("boulder_hazard"), c.get("horizon_sun_mask")),
            )
    elif kind == "action_receipt":
        conn.execute(
            """INSERT OR IGNORE INTO action_receipts (stream_epoch, seq, tick, ok, created_id, summary, command_id,
               target_node, execute_tick, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (epoch, seq, data.get("tick", tick), None if data.get("ok") is None else int(bool(data["ok"])),
             data.get("created_id"), data.get("summary"), data.get("command_id"), data.get("target_node"),
             data.get("execute_tick"), json.dumps(data)),
        )
    elif kind == "flight_playback":
        conn.execute(
            """INSERT OR REPLACE INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic,
               achieved_apoapsis_m, achieved_periapsis_m, payload_json) VALUES (?,?,?,?,?,?,?,?,?)""",
            (data["id"], data.get("tick", tick), data.get("assembly_id", ""), data.get("phase", ""),
             data.get("outcome", ""), data.get("diagnostic", ""), data.get("achieved_apoapsis_m"),
             data.get("achieved_periapsis_m"), json.dumps(data)),
        )


# ---------------------------------------------------------------- flight-stand runs
# Large per-step lists in a stand response; dropped from the stored copy (their lengths are kept).
STAND_BULKY_KEYS = ("telemetry", "booster_telemetry")


def source_sha256(source: str | bytes) -> str:
    """sha256 of a program's source exactly as uploaded (text is hashed as UTF-8)."""
    return hashlib.sha256(source.encode() if isinstance(source, str) else source).hexdigest()


def record_stand_run(conn: sqlite3.Connection, request: dict, response: dict, source: str | bytes | None = None, *,
                     program_id: str | None = None, tick: int | None = None, source_path: str | None = None) -> str:
    """Store one flight-stand result and return its run_id. Safe to call twice with the same result.

    Recording a run again fills in what the first call left empty (source hash and size, source path,
    program id, tick) and never overwrites a value already stored. A different source for a run that
    already has a hash is refused with ValueError: one run flew one program.

    `request` is the body sent to POST /v1/company/test-stand/flight and `response` is what came back.
    Pass `source` (the program text that flew) whenever it is known: the hash is what lets the launch gate
    check that the program a mission binds is the one that was qualified.
    """
    slim = {k: v for k, v in response.items() if k not in STAND_BULKY_KEYS}
    slim.update({f"{k}_len": len(response[k]) for k in STAND_BULKY_KEYS if isinstance(response.get(k), list)})
    digest = hashlib.sha256(json.dumps([request, slim], sort_keys=True, default=str).encode()).hexdigest()
    run_id = str(response.get("id") or response.get("flight_id") or f"stand-{digest[:16]}")
    payload = request.get("payload_mass_t", request.get("payload_t"))
    sha = source_sha256(source) if source is not None else None
    size = len(source.encode() if isinstance(source, str) else source) if source is not None else None
    program_id = program_id or request.get("program_id")
    tick = tick if tick is not None else response.get("tick")
    had = conn.execute("SELECT source_sha256 FROM stand_runs WHERE run_id = ?", (run_id,)).fetchone()
    if had and had[0] and sha and had[0] != sha:
        raise ValueError(f"stand run {run_id} is already recorded with source sha256 {had[0][:16]}..., "
                         f"not {sha[:16]}...: refusing to change which program it flew")
    with conn:
        conn.execute(
            """INSERT OR IGNORE INTO stand_runs (run_id, tick, blueprint_id, program_id, source_sha256, source_bytes,
               source_path, phase, spaceport_id, launch_azimuth_deg, payload_t, outcome, diagnostic,
               achieved_apoapsis_m, achieved_periapsis_m, propellant_remaining_t, fee_charged_usd,
               request_json, response_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, tick, request.get("blueprint_id"), program_id, sha, size,
             source_path, response.get("phase", request.get("phase")),
             response.get("spaceport_id", request.get("spaceport_id")),
             response.get("launch_azimuth_deg", request.get("launch_azimuth_deg")),
             0.0 if payload is None else float(payload),
             str(response.get("outcome", "unknown")), response.get("diagnostic"),
             response.get("achieved_apoapsis_m"), response.get("achieved_periapsis_m"),
             response.get("propellant_remaining_t"), response.get("fee_charged_usd"),
             json.dumps(request, sort_keys=True, default=str), json.dumps(slim, sort_keys=True, default=str)),
        )
        if had:  # recorded before: fill the gaps, keep what is there
            conn.execute(
                """UPDATE stand_runs SET source_sha256 = COALESCE(source_sha256, ?), source_bytes = COALESCE(source_bytes, ?),
                   source_path = COALESCE(source_path, ?), program_id = COALESCE(program_id, ?), tick = COALESCE(tick, ?)
                   WHERE run_id = ?""", (sha, size, source_path, program_id, tick, run_id))
    return run_id


def _stand_run_cli(argv: list[str]) -> None:
    """python -m ground_segment.ingestor stand-run --request req.json --response resp.json
           [--source flight_sw/x.py] [--program-id gnc-N] [--tick N] [--db PATH]
    Records one stand result (free: it only writes to the local DB) and prints the stored row."""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m ground_segment.ingestor stand-run")
    ap.add_argument("--request", required=True, help="JSON file: the body sent to the stand")
    ap.add_argument("--response", required=True, help="JSON file: the stand's reply")
    ap.add_argument("--source", help="the program file that flew; its sha256 is stored")
    ap.add_argument("--program-id", help="gnc-* id, when the run used an uploaded program")
    ap.add_argument("--tick", type=int, help="game tick of the run")
    ap.add_argument("--db", default=None, help="default: DB_PATH or ground_segment.db")
    a = ap.parse_args(argv)
    load_env()
    conn = open_db(a.db or os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
    source = Path(a.source).read_bytes() if a.source else None
    run_id = record_stand_run(conn, json.loads(Path(a.request).read_text()), json.loads(Path(a.response).read_text()),
                              source, program_id=a.program_id, tick=a.tick, source_path=a.source)
    row = conn.execute("SELECT run_id, tick, blueprint_id, program_id, source_sha256, source_bytes, spaceport_id, "
                       "launch_azimuth_deg, payload_t, outcome, diagnostic, fee_charged_usd FROM stand_runs "
                       "WHERE run_id = ?", (run_id,)).fetchone()
    print(json.dumps(dict(row), indent=1))


async def backfill_http(client: httpx.AsyncClient, api: str, conn, epoch: int, after_seq: int) -> int:
    cursor = after_seq
    while True:
        r = await client.get(f"{api}/v1/company/stream", params={"after_seq": cursor, "limit": 1000})
        r.raise_for_status()
        page = r.json()
        for pkt in page.get("packets", []):
            cursor = max(cursor, persist_packet(conn, epoch, pkt))
        if not page.get("has_more"):
            return cursor


async def run_ingestor() -> None:
    load_env()
    api = os.environ["SPACERACE_API_URL"].rstrip("/")
    ws_base = api.replace("https://", "wss://").replace("http://", "ws://")
    headers = {"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}", "Accept-Encoding": "gzip",
               "X-Spacerace-Source": "daemon"}
    conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
    row = conn.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()
    epoch, last_seq = (row[0], row[1]) if row else (0, 0)
    backoff = 0.5

    async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
        while True:
            try:
                tkt = (await client.post(f"{api}/v1/company/ws-ticket")).json()["ticket"]
                url = f"{ws_base}/ws/company/stream?ticket={tkt}&after_seq={last_seq}"
                async with websockets.connect(url, ping_interval=20, ping_timeout=20, max_size=None) as ws:
                    backoff = 0.5
                    STATE.update(connected=True, last_error=None)
                    async for raw in ws:
                        STATE["last_packet_at"] = time.time()
                        msg = json.loads(raw)
                        kind = msg.get("kind")
                        if kind == "hello":
                            print(f"[hello] epoch={msg['stream_epoch']} latest_seq={msg['latest_seq']} tick={msg.get('current_tick')}")
                            if msg["stream_epoch"] != epoch or msg["latest_seq"] < last_seq:
                                print("[ingestor] new stream epoch: replaying from 0")
                                epoch, last_seq = msg["stream_epoch"], 0
                                last_seq = await backfill_http(client, api, conn, epoch, 0)
                            elif msg.get("buffer_evicted_before_seq") is not None:
                                with conn:
                                    conn.execute("INSERT INTO stream_gaps (stream_epoch, from_seq, evicted_before_seq) VALUES (?,?,?)",
                                                 (epoch, last_seq, msg["buffer_evicted_before_seq"]))
                                print(f"[warn] packets lost before seq={msg['buffer_evicted_before_seq']}")
                        elif kind == "stream_lagged":
                            last_seq = await backfill_http(client, api, conn, epoch, last_seq)
                        elif "seq" in msg:
                            last_seq = max(last_seq, persist_packet(conn, epoch, msg))
            except Exception as exc:  # reconnect with capped backoff, fresh ticket each time
                STATE.update(connected=False, last_error=repr(exc)[:300], reconnects=STATE["reconnects"] + 1)
                print(f"[ingestor] reconnecting in {backoff:.1f}s ({exc!r})")
                await asyncio.sleep(backoff)
                backoff = min(5.0, backoff * 2.0)


if __name__ == "__main__":
    import sys
    if sys.argv[1:2] == ["stand-run"]:
        _stand_run_cli(sys.argv[2:])
    else:
        asyncio.run(run_ingestor())
