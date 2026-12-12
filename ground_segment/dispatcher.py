"""Action batches: validate locally, key deterministically, record in the DB before sending.

The outbox: `enqueue()` writes the batch to `actions_sent` with `http_status` NULL. The daemon's sender
posts rows in that state, so a crash between "decided" and "sent" resends the same idempotency key and
the server deduplicates it. HTTP 200 only means queued; `reconcile()` decides the outcome from the
`action_receipts` table (filled by the ingestor).

Receipts carry no idempotency key, so they are matched by order: the first N receipts after the stream
cursor recorded when the batch was first sent. That is only sound with one batch outstanding at a time,
which `next_to_send()` enforces, and only while this daemon is the ONLY sender on the team token: a
console click, an MCP `submit_actions` or a second daemon produces receipts that would be credited to
our batch. Stop every other sender before arming (TEAM_PLAN one-sender rule).

A store-and-forward receipt (`command_id` set) only says the command was queued for a comms pass. The
batch stays open until its `execute_tick` has passed, and its `created_id` (a qcmd-* command id, not an
assembly id) is never passed on.

Nothing here touches the network.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "spacerace-docs" / "schema.json"

MAX_ACTIONS = 64
MAX_SPOT_TRADE_T = 500.0
MAX_SOURCE_BYTES = 24_576
RECEIPT_TIMEOUT_TICKS = 8
_KEY_PART = re.compile(r"^[A-Za-z0-9_.\-]+$")
_ENUM_TYPES = {"Commodity": "commodities", "FlightPhase": "flight_phases", "ModuleKind": "modules",
               "PropellantType": "propellants"}


class BatchRejected(ValueError):
    """The batch would be rejected by the server (or breaks a local cap). Nothing was recorded."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class Batch:
    key: str
    mission: str
    step: str
    tick: int
    actions: tuple[dict, ...]


@dataclass(frozen=True)
class Resolved:
    key: str
    mission: str
    step: str
    outcome: str  # done | failed | timeout
    receipts: tuple[dict, ...]


def load_spec(path: Path | str = SCHEMA_PATH) -> dict:
    """Read the server's schema.json into {"actions": {kind: {"required", "fields"}}, "enums": {...}}."""
    raw = json.loads(Path(path).read_text())
    actions = {a["kind"]: {"required": [f for f in a["required"] if f != "kind"], "fields": dict(a["fields"])}
               for a in raw["actions"]}
    return {"actions": actions, "enums": raw.get("enums", {})}


def _type_error(value, type_str: str, enums: dict) -> str | None:
    base = type_str.split(" (", 1)[0].strip().rstrip("?")
    if base.startswith("Option<"):
        base = base[len("Option<"):-1]
    is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
    if base == "f64":
        return None if is_num else "must be a number"
    if base in ("u64", "u8", "usize"):
        return None if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else "must be an integer >= 0"
    if base == "bool":
        return None if isinstance(value, bool) else "must be true or false"
    if base.startswith("Vec<"):
        return None if isinstance(value, list) else "must be a list"
    if base.startswith("BTreeMap<"):
        return None if isinstance(value, dict) else "must be an object"
    allowed = enums.get(_ENUM_TYPES.get(base, "")) or (base.split("|") if "|" in base else None)
    if allowed:
        return None if value in allowed else f"must be one of {sorted(allowed)}"
    if base == "string" or base.endswith("Id"):
        return None if isinstance(value, str) else "must be a string"
    return None  # nested specs (StageSpec, P2pTerms, ...): the server checks those


def validate_action(action: dict, spec: dict) -> list[str]:
    """Why the server would reject this action; an empty list means it matches the schema."""
    kind = action.get("kind")
    shape = spec["actions"].get(kind)
    if shape is None:
        return [f"unknown action kind {kind!r}"]
    errors = [f"{kind}: missing required field {f!r}" for f in shape["required"] if f not in action]
    for name, value in action.items():
        if name == "kind":
            continue
        if name not in shape["fields"]:
            errors.append(f"{kind}: unknown field {name!r}")
            continue
        problem = _type_error(value, shape["fields"][name], spec["enums"])
        if problem:
            errors.append(f"{kind}.{name} {problem}")
    if kind == "spot_trade" and not errors and abs(action["delta_tonnes"]) > MAX_SPOT_TRADE_T:
        errors.append(f"spot_trade.delta_tonnes exceeds {MAX_SPOT_TRADE_T} t; split the order")
    if "source" in action and isinstance(action["source"], str) and len(action["source"].encode()) > MAX_SOURCE_BYTES:
        errors.append(f"{kind}.source is larger than {MAX_SOURCE_BYTES} bytes")
    return errors


def idempotency_key(mission: str, step: str, tick: int) -> str:
    """`mission:step:tick`. The same mission step at the same tick always gives the same key."""
    for part in (mission, step):
        if not _KEY_PART.match(part or ""):
            raise ValueError(f"key part {part!r} must be letters, digits, '_', '-' or '.'")
    if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
        raise ValueError(f"tick {tick!r} must be a non-negative integer")
    return f"{mission}:{step}:{tick}"


def build_batch(mission: str, step: str, tick: int, actions: list[dict], spec: dict) -> Batch:
    errors: list[str] = []
    if not 1 <= len(actions) <= MAX_ACTIONS:
        errors.append(f"a batch needs 1..{MAX_ACTIONS} actions, got {len(actions)}")
    for i, action in enumerate(actions):
        errors += [f"action[{i}] {e}" for e in validate_action(action, spec)]
    if errors:
        raise BatchRejected(errors)
    return Batch(idempotency_key(mission, step, tick), mission, step, tick, tuple(dict(a) for a in actions))


# ---------------------------------------------------------------- outbox (actions_sent)

def enqueue(conn: sqlite3.Connection, batch: Batch) -> bool:
    """Record the intent to send. False if this key is already recorded (nothing changes)."""
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO actions_sent (idempotency_key, mission, step, tick, n_actions, actions_json) "
            "VALUES (?,?,?,?,?,?)",
            (batch.key, batch.mission, batch.step, batch.tick, len(batch.actions),
             json.dumps(list(batch.actions), sort_keys=True)),
        )
    return cur.rowcount == 1


def _stream_cursor(conn: sqlite3.Connection) -> tuple[int, int]:
    """(stream_epoch, last_seq) as last written by the ingestor."""
    row = conn.execute("SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1").fetchone()
    return (int(row[0]), int(row[1])) if row else (0, 0)


def _stream_tick(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT MAX(tick) FROM stream_packets").fetchone()
    return row[0] if row else None


def next_to_send(conn: sqlite3.Connection) -> dict | None:
    """The oldest unsent batch, or None while an earlier batch still waits for its receipts."""
    if conn.execute("SELECT 1 FROM actions_sent WHERE http_status = 200 AND outcome IS NULL").fetchone():
        return None
    row = conn.execute(
        "SELECT rowid, idempotency_key, actions_json, after_seq FROM actions_sent "
        "WHERE http_status IS NULL AND outcome IS NULL ORDER BY rowid LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    if row[3] is None:  # first attempt: receipts can only arrive after this point in the stream
        with conn:
            conn.execute("UPDATE actions_sent SET after_seq = ? WHERE rowid = ?", (_stream_cursor(conn)[1], row[0]))
    return {"key": row[1], "actions": json.loads(row[2])}


def mark_sent(conn: sqlite3.Connection, key: str, http_status: int, response) -> None:
    """Record the server's answer. 200 = queued (await receipts); any other status = failed for good.

    The tick at which the answer arrived is stored with it: the receipt timeout runs from the send,
    not from the decision, because a batch can wait behind another one or behind retries.
    """
    outcome = None if http_status == 200 else "failed"
    stored = json.dumps({"sent_tick": _stream_tick(conn), "response": response}, default=str)[:4000]
    with conn:
        conn.execute("UPDATE actions_sent SET http_status = ?, response_json = ?, outcome = ? WHERE idempotency_key = ?",
                     (http_status, stored, outcome, key))


def _sent_tick(response_json: str | None, fallback: int) -> int:
    try:
        tick = json.loads(response_json or "{}").get("sent_tick")
    except (ValueError, AttributeError):
        tick = None
    return fallback if tick is None else int(tick)


def reconcile(conn: sqlite3.Connection, current_tick: int, timeout_ticks: int = RECEIPT_TIMEOUT_TICKS) -> list[Resolved]:
    """Close queued batches from their receipts. Returns the batches resolved by this call."""
    resolved = []
    epoch = _stream_cursor(conn)[0]
    rows = conn.execute(
        "SELECT idempotency_key, mission, step, tick, after_seq, n_actions, response_json FROM actions_sent "
        "WHERE http_status = 200 AND outcome IS NULL ORDER BY rowid"
    ).fetchall()
    for key, mission, step, tick, after_seq, n, response_json in rows:
        receipts = [
            # A queued command's created_id is a qcmd-* id, not the thing it will create: don't pass it on.
            {"seq": r[0], "tick": r[1], "ok": bool(r[2]), "created_id": None if r[5] else r[3], "summary": r[4],
             "command_id": r[5], "queued": bool(r[5]), "execute_tick": r[6]}
            for r in conn.execute(
                "SELECT seq, tick, ok, created_id, summary, command_id, execute_tick FROM action_receipts "
                "WHERE stream_epoch = ? AND seq > ? ORDER BY seq LIMIT ?", (epoch, after_seq or 0, n))
        ]
        if len(receipts) == n:
            if not all(r["ok"] for r in receipts):
                outcome = "failed"
            else:
                runs_at = [r["execute_tick"] or r["tick"] for r in receipts if r["queued"]]
                if runs_at and current_tick <= max(runs_at):
                    continue  # queued for a comms pass: not executed yet
                outcome = "done"
        elif current_tick - _sent_tick(response_json, tick) >= timeout_ticks:
            outcome = "timeout"
        else:
            continue
        with conn:
            conn.execute("UPDATE actions_sent SET outcome = ? WHERE idempotency_key = ?", (outcome, key))
        resolved.append(Resolved(key, mission, step, outcome, tuple(receipts)))
    return resolved
