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
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from . import dispatcher
from .client import RETRY_STATUSES, Client
from .ingestor import load_env, open_db
from .missions import CASH_FLOOR, MissionPolicy

ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 0.5  # a game tick is 2.5 s; poll the DB faster than that


@dataclass(frozen=True)
class Intent:
    """One mission step the policy wants to run this tick."""
    mission: str
    step: str
    actions: list[dict]
    key_tick: int | None = None  # tick for the idempotency key; None = the current tick


# ---------------------------------------------------------------- governor (directives table)

# Action kinds the daemon may run on the strategist's say-so: no cash spent or committed, reversible.
# Anything else (including kinds added to the game later) needs a person to set status='approved'.
FREE_KINDS = {
    "upload_flight_software", "bind_flight_software", "delete_flight_software",
    "upload_site_autonomy", "bind_site_autonomy", "delete_site_autonomy",
    "register_blueprint", "design_parametric_vehicle", "delete_blueprint",
    "set_policy",
    "cancel_listing", "cancel_market_order", "cancel_p2p_proposal", "cancel_queued_command",
    "set_utility_tariff", "set_earth_pad_tariff", "publish_service_listing",
}


@dataclass(frozen=True)
class Verdict:
    decision: str  # approve | reject | needs_human
    reason: str


def _is_free(action: dict) -> bool:
    kind = action.get("kind")
    if kind == "spot_trade":
        return isinstance(action.get("delta_tonnes"), (int, float)) and action["delta_tonnes"] < 0
    if kind == "post_market_order":
        return action.get("side") == "sell"
    if kind in ("transfer_propellant", "transfer_power"):
        return action.get("to_company_id") is None  # within our own fleet
    return kind in FREE_KINDS


def parse_actions(directive: dict) -> list | None:
    try:
        actions = json.loads(directive.get("actions_json") or "")
    except (TypeError, ValueError):
        return None
    return actions if isinstance(actions, list) else None


def govern(directive: dict, snapshot: dict, spec: dict) -> Verdict:
    """Decide what the daemon may do with one strategist proposal. Pure: no DB, no network."""
    actions = parse_actions(directive)
    if actions is None:
        return Verdict("reject", "actions_json is not a JSON list")
    if not 1 <= len(actions) <= dispatcher.MAX_ACTIONS:
        return Verdict("reject", f"a directive needs 1..{dispatcher.MAX_ACTIONS} actions, got {len(actions)}")
    errors = []
    for i, action in enumerate(actions):
        if not isinstance(action, dict):
            errors.append(f"action[{i}] is not an object")
            continue
        errors += [f"action[{i}] {e}" for e in dispatcher.validate_action(action, spec)]
        if action.get("kind") == "launch_transit" and action.get("weather_override") is True:
            errors.append(f"action[{i}] weather_override is never allowed")
    if errors:
        return Verdict("reject", "; ".join(errors))
    paid = sorted({a["kind"] for a in actions if not _is_free(a)})
    if paid:
        return Verdict("needs_human", f"a person must approve (spends money or irreversible: {', '.join(paid)})")
    return Verdict("approve", f"free actions only: {', '.join(sorted({a['kind'] for a in actions}))}")


def hold_reason(actions: list[dict], snapshot: dict) -> str | None:
    """Why an approved paid directive must wait this tick, or None when it may go."""
    if snapshot.get("cash", 0.0) < CASH_FLOOR:
        return f"held: cash {snapshot.get('cash', 0.0):,.0f} below floor {CASH_FLOOR:,.0f}"
    nodes = {a.get("assembly_id"): a.get("node_id", "") for a in snapshot.get("assemblies") or []}
    # An assembly we cannot see is treated as on Earth: holding is the safe side.
    from_earth = any(a.get("kind") == "launch_transit" and nodes.get(a.get("assembly_id"), "earth").startswith("earth")
                     for a in actions)
    clearance = (snapshot.get("home_weather") or {}).get("clearance")
    if from_earth and clearance != "clear":
        return f"held: home weather is {clearance or 'unknown'}, not clear"
    return None


class NoopPolicy:
    """Decides nothing. Useful in tests; run() defaults to missions + directives."""

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        return []

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        pass


class DirectivePolicy:
    """Carries out strategist proposals from the `directives` table, as far as the governor allows.

    pending   -> rejected | executing (free) | pending with a verdict (a person must approve)
    approved  -> executing (a person approved it) | approved with a "held" verdict (cash or weather)
    executing -> done | failed, from the batch receipts (a timeout is a failure; never resent)
    """

    def __init__(self, spec: dict, armed: bool = True):
        self.spec = spec
        self.armed = armed  # dry-run only reports what it would run; it never moves a directive to executing

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        tick, intents = snapshot["tick"], []
        rows = conn.execute("SELECT id, actions_json, status, created_tick FROM directives "
                            "WHERE status IN ('pending', 'approved', 'executing') ORDER BY id").fetchall()
        for did, actions_json, status, created_tick in rows:
            d = {"id": did, "actions_json": actions_json, "created_tick": created_tick}
            intent = Intent(f"directive-{did}", "run", parse_actions(d) or [], created_tick or 0)
            if status == "executing":
                # Restart safety: resend only if the batch never reached the outbox; finish it if it was closed.
                sent = conn.execute("SELECT outcome FROM actions_sent WHERE idempotency_key = ?",
                                    (dispatcher.idempotency_key(intent.mission, "run", intent.key_tick),)).fetchone()
                if sent is None:
                    # Never reached the outbox (crash, or a run that was not armed): check it again first.
                    verdict = govern(d, snapshot, self.spec)
                    if verdict.decision == "reject":
                        self._set(conn, tick, did, "rejected", "reject", f"rejected: {verdict.reason}", finished=True)
                    elif hold := hold_reason(intent.actions, snapshot):
                        self._set(conn, tick, did, "approved", "hold", hold)
                    elif self.armed:
                        intents.append(intent)
                elif sent[0] is not None:
                    self._finish(conn, tick, did, sent[0], f"batch {sent[0]} (closed before a restart)")
                continue
            verdict = govern(d, snapshot, self.spec)
            if verdict.decision == "reject":
                self._set(conn, tick, did, "rejected", "reject", f"rejected: {verdict.reason}", finished=True)
            elif verdict.decision == "needs_human" and status == "pending":
                self._set(conn, tick, did, "pending", "needs_human", f"needs a person: {verdict.reason}")
            elif verdict.decision == "needs_human" and (hold := hold_reason(intent.actions, snapshot)):
                self._set(conn, tick, did, "approved", "hold", hold)
            else:
                who = "approved by a person" if status == "approved" else "approved by the governor"
                if self.armed:
                    self._set(conn, tick, did, "executing", "approve", f"{who}: {verdict.reason}")
                intents.append(intent)
        return intents

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        if not resolved.mission.startswith("directive-"):
            return
        did = int(resolved.mission.removeprefix("directive-"))
        failures = "; ".join(r["summary"] or "" for r in resolved.receipts if not r["ok"])
        if resolved.outcome == "timeout":
            failures = "no receipts before the timeout"
        tick = max((r["tick"] for r in resolved.receipts), default=None)
        self._finish(conn, tick, did, resolved.outcome, failures or "all receipts ok")

    def _finish(self, conn, tick, did, outcome: str, detail: str) -> None:
        status = "done" if outcome == "done" else "failed"
        self._set(conn, tick, did, status, status, f"{status}: {detail}", finished=True)

    @staticmethod
    def _set(conn, tick, did, status: str, kind: str, verdict: str, finished: bool = False) -> None:
        """Move a directive and log it to `decisions`, once: an unchanged verdict writes nothing."""
        old = conn.execute("SELECT status, verdict FROM directives WHERE id = ?", (did,)).fetchone()
        if old is not None and tuple(old) == (status, verdict):
            return
        with conn:
            conn.execute("UPDATE directives SET status = ?, verdict = ?, "
                         "finished_at = CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE finished_at END WHERE id = ?",
                         (status, verdict, finished, did))
            conn.execute("INSERT INTO decisions (tick, actor, kind, ref, message) VALUES (?,?,?,?,?)",
                         (tick, "governor", kind, f"directive-{did}", verdict))
        log("directive", id=did, status=status, verdict=verdict)


class Policies:
    """Runs several policies on the same tick. Each one ignores resolved batches that are not its own."""

    def __init__(self, *policies):
        self.policies = policies

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        return [intent for p in self.policies for intent in p.decide(snapshot, conn)]

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        for p in self.policies:
            p.on_resolved(resolved, conn)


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

    if armed and dispatcher.outbox_busy(conn):
        return []  # one batch at a time: decide again once it is resolved, so nothing goes out late

    recorded = []
    for intent in policy.decide(snapshot, conn):
        try:
            key_tick = tick if intent.key_tick is None else intent.key_tick
            batch = dispatcher.build_batch(intent.mission, intent.step, key_tick, intent.actions, spec)
            batch = replace(batch, tick=tick)  # the receipt timeout counts from now, not from key_tick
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
    # Still unsent; the same key goes out again on the next pass. Any 5xx may already have been
    # queued by the server, so it is never written off as failed (a new key could run it twice).
    if status in RETRY_STATUSES or status >= 500:
        log("send_retry_later", key=job["key"], http=status)
        return None
    dispatcher.mark_sent(conn, job["key"], status, body)
    log("batch_sent", key=job["key"], http=status, response=body)
    now = dispatcher.stream_tick(conn) or 0
    if status != 200:
        alert(conn, now, job["key"], f"server refused batch: HTTP {status} {json.dumps(body, default=str)[:300]}")
    elif isinstance(body, dict) and not body.get("deduplicated") and body.get("queued") != len(job["actions"]):
        alert(conn, now, job["key"], f"server queued {body.get('queued')} of {len(job['actions'])} actions")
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
    client = Client.from_env() if armed else None  # dry-run needs no token and never touches the network
    log("started", armed=armed, action_kinds=len(spec["actions"]))
    loops = [_tick_loop(conn, spec, policy or Policies(MissionPolicy(), DirectivePolicy(spec, armed)), armed)]
    if client:
        loops.append(_send_loop(conn, client))
    tasks = [asyncio.ensure_future(loop) for loop in loops]
    try:
        await asyncio.gather(*tasks)
    finally:  # one loop failing stops the other too; the supervisor restarts run() as a whole
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if client:
            await client.aclose()
        conn.close()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
