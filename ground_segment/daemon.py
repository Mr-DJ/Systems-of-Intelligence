"""Deterministic 1 s control loop (scaffold).

Dev 3 owns this file per TEAM_PLAN.md. It reads the newest `telemetry_pulse`
from the local SQLite store and submits at most one action batch per tick.

Safety defaults:
  * dry-run unless CONTROL_ARMED=1
  * one deterministic idempotency key per tick: tick-<n>-ctl
  * HTTP 200 means queued; reconcile against action_receipt packets

Run:  .venv/bin/python -m ground_segment.daemon
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from pathlib import Path

import httpx

from .ingestor import load_env, open_db

ROOT = Path(__file__).resolve().parent.parent
TICK_SECONDS = 1.0


class NoopPolicy:
    """Replace `decide` with your mission logic."""

    def decide(self, snapshot: dict) -> list[dict]:
        return []


def latest_telemetry(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT tick, payload_json FROM stream_packets "
        "WHERE kind = 'telemetry_pulse' ORDER BY tick DESC, seq DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    snap = json.loads(row["payload_json"])
    snap["tick"] = int(row["tick"])
    return snap


async def run(policy: NoopPolicy | None = None, *, dry_run: bool | None = None) -> None:
    load_env()
    api = os.environ["SPACERACE_API_URL"].rstrip("/")
    token = os.environ["SPACERACE_API_TOKEN"]
    db_path = os.environ.get("DB_PATH", str(ROOT / "ground_segment.db"))
    if dry_run is None:
        dry_run = os.environ.get("CONTROL_ARMED", "0") != "1"

    conn = open_db(db_path)
    policy = policy or NoopPolicy()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept-Encoding": "gzip",
        "X-Spacerace-Source": "daemon",
    }
    last_tick = -1
    async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
        while True:
            snap = latest_telemetry(conn)
            if snap is not None and snap["tick"] != last_tick:
                last_tick = snap["tick"]
                actions = policy.decide(snap)
                if actions:
                    key = f"tick-{last_tick}-ctl"
                    if dry_run:
                        print(f"[dry-run] {key} -> {json.dumps(actions)[:240]}")
                    else:
                        resp = await client.post(
                            f"{api}/v1/company/actions",
                            json={"actions": actions, "idempotency_key": key},
                        )
                        print(f"[queued] {key} http={resp.status_code}")
            await asyncio.sleep(TICK_SECONDS)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
