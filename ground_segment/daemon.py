"""Control loop: one decision pass per game tick, read from our SQLite DB.

Two tasks run side by side so the network never blocks the tick:
  * tick loop  : on each new `telemetry_pulse`, close finished batches from their receipts, ask the
                 policy what to do, validate it against schema.json and record it in `actions_sent`;
  * sender loop: posts recorded batches one at a time (see dispatcher.py for why one at a time).

Safety defaults:
  * dry-run unless CONTROL_ARMED=1: intents are validated and logged, never recorded or sent;
  * a batch that fails local validation is never sent;
  * a restart resends unsent batches under the same idempotency key (`mission:step:tick`).

Run:  .venv/bin/python -m ground_segment.daemon   (or through the supervisor)
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import dispatcher
from .client import RETRY_STATUSES, Client
from .ingestor import load_env, open_db

ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 0.5  # a game tick is 2.5 s; poll the DB faster than that


@dataclass(frozen=True)
class Intent:
    """One mission step the policy wants to run this tick."""
    mission: str
    step: str
    actions: list[dict]


class NoopPolicy:
    """Decides nothing. missions.py supplies the real policy."""

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        return []

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        pass


def log(event: str, **fields) -> None:
    print(json.dumps({"service": "daemon", "event": event, **fields}, default=str), flush=True)


def alert(conn: sqlite3.Connection, tick: int, ref: str, message: str) -> None:
    """An alert goes to the log and to the `decisions` table that the status page and judges read."""
    log("alert", tick=tick, ref=ref, message=message)
    with conn:
        conn.execute("INSERT INTO decisions (tick, actor, kind, ref, message) VALUES (?,?,?,?,?)",
                     (tick, "daemon", "alert", ref, message))


def latest_telemetry(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute(
        "SELECT tick, payload_json FROM stream_packets WHERE kind = 'telemetry_pulse' "
        "ORDER BY stream_epoch DESC, seq DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    snap = json.loads(row[1])
    snap["tick"] = int(row[0])
    return snap


def tick_once(conn: sqlite3.Connection, spec: dict, policy, snapshot: dict, *, armed: bool) -> list[str]:
    """One decision pass. Returns the idempotency keys recorded for sending (empty in dry-run)."""
    tick = snapshot["tick"]
    for res in dispatcher.reconcile(conn, tick):
        log("batch_resolved", key=res.key, outcome=res.outcome,
            receipts=[{"ok": r["ok"], "summary": r["summary"]} for r in res.receipts])
        if res.outcome != "done":
            alert(conn, tick, res.key, f"batch {res.outcome}: " +
                  ("; ".join(r["summary"] or "" for r in res.receipts if not r["ok"]) or "receipts missing"))
        policy.on_resolved(res, conn)

    recorded = []
    for intent in policy.decide(snapshot, conn):
        try:
            batch = dispatcher.build_batch(intent.mission, intent.step, tick, intent.actions, spec)
        except (dispatcher.BatchRejected, ValueError) as exc:
            alert(conn, tick, f"{intent.mission}:{intent.step}", f"batch rejected locally, not sent: {exc}")
            continue
        if not armed:
            log("dry_run", key=batch.key, kinds=[a["kind"] for a in batch.actions])
            continue
        if dispatcher.enqueue(conn, batch):
            log("batch_recorded", key=batch.key, kinds=[a["kind"] for a in batch.actions])
            recorded.append(batch.key)
    return recorded


async def send_once(conn: sqlite3.Connection, client: Client) -> str | None:
    """Post the next recorded batch, if any. Returns its key, or None when nothing was posted."""
    job = dispatcher.next_to_send(conn)
    if job is None:
        return None
    try:
        status, body = await client.post_actions(job["key"], job["actions"])
    except httpx.TransportError as exc:
        log("send_retry_later", key=job["key"], error=type(exc).__name__)
        return None
    if status in RETRY_STATUSES:  # still unsent; the same key goes out again on the next pass
        log("send_retry_later", key=job["key"], http=status)
        return None
    dispatcher.mark_sent(conn, job["key"], status, body)
    log("batch_sent", key=job["key"], http=status, response=body)
    if status != 200:
        alert(conn, 0, job["key"], f"server refused batch: HTTP {status} {json.dumps(body, default=str)[:300]}")
    return job["key"]


async def _tick_loop(conn, spec, policy, armed: bool) -> None:
    last_tick = -1
    while True:
        snap = latest_telemetry(conn)
        if snap is not None and snap["tick"] != last_tick:
            last_tick = snap["tick"]
            tick_once(conn, spec, policy, snap, armed=armed)
        await asyncio.sleep(POLL_SECONDS)


async def _send_loop(conn, client: Client) -> None:
    while True:
        sent = await send_once(conn, client)
        await asyncio.sleep(0.1 if sent else POLL_SECONDS)


async def run(policy=None, *, armed: bool | None = None) -> None:
    load_env()
    if armed is None:
        armed = os.environ.get("CONTROL_ARMED", "0") == "1"
    conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
    spec = dispatcher.load_spec()
    client = Client.from_env()
    log("started", armed=armed, action_kinds=len(spec["actions"]))
    try:
        loops = [_tick_loop(conn, spec, policy or NoopPolicy(), armed)]
        if armed:
            loops.append(_send_loop(conn, client))
        await asyncio.gather(*loops)
    finally:
        await client.aclose()
        conn.close()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
