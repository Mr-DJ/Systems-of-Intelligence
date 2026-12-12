"""Records what the public endpoints say about the markets and the other teams, on a timer.

Every call is a free, public GET with no token (PROTOCOL: /v1/market/macro, /v1/leaderboard, /v1/catalog,
/v1/p2p/listings, /v1/rfps), so this can never add to the metered snapshot fees. The supervisor runs `run()`
as a background task. It is not a service: a failed sample is counted and retried, and never affects `healthy`.

  OBSERVER_EVERY_S   seconds between samples (default 60, about 24 ticks; 0 turns it off)

Tables (schema.sql): market_samples, leaderboard_samples, shell_risk_samples, public_snapshots.
Read them with `supply_trend()` below or plain SQL. One-off sample: python -m ground_segment.observer --once
"""
import asyncio
import hashlib
import json
import os
import sqlite3
import time

from ground_segment.ingestor import ROOT, load_env, open_db

DEFAULT_API = "https://space-race.durableintel.com"
SNAPSHOT_ENDPOINTS = {"listings": "/v1/p2p/listings", "rfps": "/v1/rfps"}
# Live state for /status.
STATE = {"samples": 0, "errors": 0, "last_tick": None, "last_error": None, "last_sample_at": None}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def market_rows(payload: dict) -> list[tuple]:
    """(tick, sector, supply, capacity, price, base_price) per sector of a /v1/market/macro payload."""
    tick = payload.get("tick")
    if not isinstance(tick, int):
        return []
    return [(tick, str(name), _num(s.get("tick_world_supply")), _num(s.get("demand_capacity")),
             _num(s.get("clearing_price_usd")), _num(s.get("base_price_usd")))
            for name, s in sorted((payload.get("sectors") or {}).items()) if isinstance(s, dict)]


def leaderboard_rows(payload: dict) -> list[tuple]:
    """One row per team of a /v1/leaderboard payload, keeping only the columns the public board fills in."""
    tick = payload.get("tick")
    if not isinstance(tick, int):
        return []
    rows = []
    for entry in payload.get("leaderboard") or []:
        s = entry.get("score") if isinstance(entry, dict) else None
        if not isinstance(s, dict) or not s.get("company_id"):
            continue
        ints = [int(s[k]) if isinstance(s.get(k), (int, float)) else None
                for k in ("contracts_completed", "rfp_wins", "booster_recovered_count")]
        rows.append((tick, str(s["company_id"]), s.get("name"), entry.get("rank"), _num(s.get("net_economic_value")),
                     _num(s.get("physical_off_earth_assets_value")), _num(s.get("utility_revenue")), *ints))
    return rows


def risk_rows(payload: dict) -> list[tuple]:
    """(tick, node_id, collision_risk_pct, orbital_debris_t) for every /v1/catalog node that reports a risk."""
    tick = payload.get("tick")
    if not isinstance(tick, int):
        return []
    return [(tick, str(n["id"]), _num(n.get("collision_risk_pct")), _num(n.get("orbital_debris_t")))
            for n in payload.get("nodes") or []
            if isinstance(n, dict) and n.get("id") and _num(n.get("collision_risk_pct")) is not None]


def store(conn: sqlite3.Connection, macro: dict | None = None, leaderboard: dict | None = None,
          catalog: dict | None = None, snapshots: dict | None = None) -> dict:
    """Write one sample. Each part is optional; a repeat of the same tick replaces the row. Returns row counts."""
    counts = {}
    with conn:
        if macro:
            rows = market_rows(macro)
            conn.executemany("INSERT OR REPLACE INTO market_samples (tick, sector, supply, capacity, price, base_price) "
                             "VALUES (?,?,?,?,?,?)", rows)
            counts["market"] = len(rows)
        if leaderboard:
            rows = leaderboard_rows(leaderboard)
            conn.executemany("INSERT OR REPLACE INTO leaderboard_samples (tick, company_id, name, rank, nev, "
                             "off_earth_assets, utility_revenue, contracts_completed, rfp_wins, booster_recoveries) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
            counts["leaderboard"] = len(rows)
        if catalog:
            rows = risk_rows(catalog)
            conn.executemany("INSERT OR REPLACE INTO shell_risk_samples (tick, node_id, collision_risk_pct, "
                             "orbital_debris_t) VALUES (?,?,?,?)", rows)
            counts["risk"] = len(rows)
        for name, payload in (snapshots or {}).items():
            if not isinstance(payload, dict):
                continue
            body = {k: v for k, v in payload.items() if k != "tick"}  # the tick alone is not a change
            text = json.dumps(body, sort_keys=True, default=str)
            cur = conn.execute("INSERT OR IGNORE INTO public_snapshots (endpoint, sha256, tick, payload_json) VALUES (?,?,?,?)",
                               (name, hashlib.sha256(text.encode()).hexdigest(), payload.get("tick"), text))
            counts[name] = cur.rowcount
    return counts


def supply_trend(conn: sqlite3.Connection, sector: str, window_ticks: int = 300) -> dict | None:
    """Measured change in a sector over the last `window_ticks` of samples: first and last sample in the
    window, and supply growth per tick between them. None with fewer than two samples."""
    last = conn.execute("SELECT tick, supply, capacity, price FROM market_samples WHERE sector = ? AND supply IS NOT NULL "
                        "ORDER BY tick DESC LIMIT 1", (sector,)).fetchone()
    if last is None:
        return None
    first = conn.execute("SELECT tick, supply, capacity, price FROM market_samples WHERE sector = ? AND supply IS NOT NULL "
                         "AND tick >= ? ORDER BY tick LIMIT 1", (sector, last[0] - window_ticks)).fetchone()
    if first is None or first[0] == last[0]:
        return None
    return {"sector": sector, "from_tick": first[0], "to_tick": last[0], "supply_from": first[1], "supply_to": last[1],
            "capacity": last[2], "price_from": first[3], "price_to": last[3],
            "supply_per_tick": round((last[1] - first[1]) / (last[0] - first[0]), 4)}


def summary(conn: sqlite3.Connection) -> dict:
    """What /status shows: sampler state and the measured trend of each sector."""
    sectors = [r[0] for r in conn.execute("SELECT DISTINCT sector FROM market_samples ORDER BY sector")]
    return {**STATE, "market": {s: supply_trend(conn, s) for s in sectors}}


async def sample_once(client, api: str, conn: sqlite3.Connection) -> dict:
    """Fetch every endpoint once and store what arrived. A failed endpoint is skipped, not fatal."""
    async def get(path: str):
        try:
            r = await client.get(f"{api}{path}")
            r.raise_for_status()
            body = r.json()
            return body if isinstance(body, dict) else None
        except Exception as exc:  # network, HTTP status, bad JSON: count it and carry on
            STATE["errors"] += 1
            STATE["last_error"] = f"{path}: {exc!r}"[:200]
            return None

    macro, board, catalog = await asyncio.gather(get("/v1/market/macro"), get("/v1/leaderboard"), get("/v1/catalog"))
    snaps = dict(zip(SNAPSHOT_ENDPOINTS, await asyncio.gather(*(get(p) for p in SNAPSHOT_ENDPOINTS.values()))))
    counts = store(conn, macro, board, catalog, {k: v for k, v in snaps.items() if v})
    if macro and isinstance(macro.get("tick"), int):
        STATE.update(samples=STATE["samples"] + 1, last_tick=macro["tick"], last_sample_at=time.time())
    return counts


async def run() -> None:
    """Supervisor entrypoint. Returns at once when OBSERVER_EVERY_S is 0; otherwise samples forever."""
    load_env()
    every = float(os.environ.get("OBSERVER_EVERY_S", "60"))
    if every <= 0:
        STATE["last_error"] = "sampling off"
        return
    import httpx
    api = os.environ.get("SPACERACE_API_URL", DEFAULT_API).rstrip("/")
    conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
    try:
        async with httpx.AsyncClient(timeout=30.0, headers={"Accept-Encoding": "gzip"}) as client:  # no token
            while True:
                try:
                    await sample_once(client, api, conn)
                except sqlite3.Error as exc:  # a locked DB: try again next round
                    STATE["errors"] += 1
                    STATE["last_error"] = repr(exc)[:200]
                await asyncio.sleep(every)
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    async def _once() -> None:
        import httpx
        load_env()
        conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
        async with httpx.AsyncClient(timeout=30.0) as client:
            counts = await sample_once(client, os.environ.get("SPACERACE_API_URL", DEFAULT_API).rstrip("/"), conn)
        print(json.dumps({"stored": counts, **summary(conn)}, indent=1, default=str))

    if sys.argv[1:] == ["--once"]:
        asyncio.run(_once())
    else:
        asyncio.run(run())
