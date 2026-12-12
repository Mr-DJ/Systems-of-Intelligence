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

A store-and-forward receipt (`command_id` set) only says the command was queued for a comms pass. A
second receipt, with no command id, arrives at `execute_tick` and carries the real `ok` and
`created_id`; the batch closes on that one. A qcmd-* id is never passed on as `created_id`.

Where the wording of a receipt is known, an ok receipt must mention what the action was about
(`_wording`), so a receipt from another sender is skipped instead of counted.

Nothing here touches the network.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "spacerace-docs" / "schema.json"          # live copy, downloaded, not in git
BUNDLED_SCHEMA_PATH = Path(__file__).parent / "action_schema.json"  # committed copy, ships in the container

MAX_ACTIONS = 64
MAX_SPOT_TRADE_T = 500.0
MAX_SOURCE_BYTES = 24_576
RECEIPT_TIMEOUT_TICKS = 8
STALE_TICKS = 8        # an unsent batch older than this is dropped, never sent
# Steps decided from conditions that hold for one tick only (launch weather, the onward burn's window).
# Their batch is posted on the tick it was decided or not at all: a retry on a later tick would launch
# into weather nobody checked, or run the burn after its window.
SAME_TICK_STEPS = ("launch", "onward")
_EXPIRED = ("(? - tick >= ? OR (step IN (%s) AND ? > tick))" % ", ".join("'%s'" % x for x in SAME_TICK_STEPS))
DEDUP_RECEIPT_TICKS = 2  # receipts of an already-queued batch arrive within this many ticks
QUARANTINE_TICKS = 16  # after a timeout, send nothing for one stream-retention window
_KEY_PART = re.compile(r"^[A-Za-z0-9_.\-]+$")
# What a burn's own receipt looks like: "Launched asm-1 -> leo_return (...)" (ICD 5.1), "ORBIT ACHIEVED (flt-...)".
_LAUNCH_RECEIPT = re.compile(r"^\s*(launched\b|orbit achieved\b)", re.IGNORECASE)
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


def load_spec(path: Path | str | None = None) -> dict:
    """Read the server's action schema into {"actions": {kind: {"required", "fields"}}, "enums": {...}, "types": {...}}.

    Uses the downloaded spacerace-docs/schema.json when present, else the copy committed next to this file.
    """
    if path is None:
        path = SCHEMA_PATH if SCHEMA_PATH.exists() else BUNDLED_SCHEMA_PATH
    raw = json.loads(Path(path).read_text())
    actions = {a["kind"]: {"required": [f for f in a["required"] if f != "kind"], "fields": dict(a["fields"])}
               for a in raw["actions"]}
    return {"actions": actions, "enums": raw.get("enums", {}), "types": raw.get("types", {})}


def _struct_error(value, fields: dict, enums: dict, types: dict, all_required: bool = False) -> str | None:
    """First problem inside a nested object (StageSpec, FairingSpec, one P2pTerms variant, ...)."""
    if not isinstance(value, dict):
        return "must be an object"
    for name, inner in value.items():
        if name not in fields:
            return f"has unknown field {name!r}"
        if inner is None and _optional(fields[name]):
            continue
        problem = _type_error(inner, fields[name], enums, types)
        if problem:
            return f"field {name!r} {problem}"
    if all_required:
        for name in fields:
            if name not in value:
                return f"is missing field {name!r}"
    return None


def _type_error(value, type_str: str, enums: dict, types: dict | None = None) -> str | None:
    types = types or {}
    base = type_str.split(" (", 1)[0].replace("| null", "").strip().rstrip("?")
    if base.startswith("Option<"):
        base = base[len("Option<"):-1]
    is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
    if base == "f64":
        return None if is_num else "must be a number"
    if base in ("u64", "u32", "u16", "u8", "usize"):
        return None if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else "must be an integer >= 0"
    if base == "bool":
        return None if isinstance(value, bool) else "must be true or false"
    if base.startswith("Vec<"):
        if not isinstance(value, list):
            return "must be a list"
        inner = base[len("Vec<"):-1]
        if inner in types:  # a list of nested objects: check each one
            for i, item in enumerate(value):
                problem = _type_error(item, inner, enums, types)
                if problem:
                    return f"[{i}] {problem}"
        return None
    if base.startswith("BTreeMap<"):
        if not isinstance(value, dict):
            return "must be an object"
        key_type, _, value_type = base[len("BTreeMap<"):-1].partition(",")
        for k, v in value.items():
            problem = _type_error(k, key_type.strip(), enums, types) or _type_error(v, value_type.strip(), enums, types)
            if problem:
                return f"entry {k!r} {problem}"
        return None
    if base == "P2pTerms" and base in types:  # tagged by `kind`; every field of the variant is required
        if not isinstance(value, dict):
            return "must be an object"
        variant = types[base].get(value.get("kind"))
        if variant is None:
            return f"kind must be one of {sorted(types[base])}"
        return _struct_error(value, variant, enums, types, all_required=True)
    if base in types:
        fields = {k: v for k, v in types[base].items() if isinstance(v, str)}  # numbers there are limits, not fields
        return _struct_error(value, fields, enums, types)
    allowed = enums.get(_ENUM_TYPES.get(base, "")) or ([p.strip() for p in base.split("|")] if "|" in base else None)
    if allowed:
        return None if value in allowed else f"must be one of {sorted(allowed)}"
    if base == "string" or base.endswith("Id"):
        return None if isinstance(value, str) else "must be a string"
    return None  # a literal (a variant's own `kind`) or a type this copy of the schema does not describe


def _optional(type_str: str) -> bool:
    head = type_str.split(" (", 1)[0].strip()
    return head.endswith("?") or head.startswith("Option<") or "| null" in head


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
        if value is None and _optional(shape["fields"][name]) and name not in shape["required"]:
            continue
        problem = _type_error(value, shape["fields"][name], spec["enums"], spec.get("types"))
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
    """Record the intent to send. False (nothing changes) if this key is already recorded, or if the
    same mission step already has a batch that is not resolved: the key contains the tick, so without
    this a policy that decides the same step on two ticks would send it twice."""
    if conn.execute("SELECT 1 FROM actions_sent WHERE mission = ? AND step = ? AND outcome IS NULL",
                    (batch.mission, batch.step)).fetchone():
        return False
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


def stream_tick(conn: sqlite3.Connection) -> int | None:
    row = conn.execute("SELECT MAX(tick) FROM stream_packets").fetchone()
    return row[0] if row else None


# A sent batch that still holds the outbox. One whose actions were all acknowledged and that only waits
# for a comms pass ("accepted") does not: its execution receipts are matched later, by tick and order.
_HOLDS_OUTBOX = ("http_status = 200 AND outcome IS NULL "
                 "AND COALESCE(CASE WHEN json_valid(response_json) THEN json_extract(response_json, '$.accepted') END, 0) = 0")


def next_to_send(conn: sqlite3.Connection) -> dict | None:
    """The oldest unsent batch, or None while an earlier batch still waits for its receipts.

    Also None for QUARANTINE_TICKS after a timeout: the timed-out batch may still have run, and its
    late receipts must not fall into the next batch's window.
    """
    if conn.execute(f"SELECT 1 FROM actions_sent WHERE {_HOLDS_OUTBOX}").fetchone():
        return None
    timed_out = conn.execute("SELECT response_json FROM actions_sent WHERE outcome = 'timeout' "
                             "ORDER BY rowid DESC LIMIT 1").fetchone()
    now = stream_tick(conn)
    if timed_out and now is not None:
        since = _stored(timed_out[0]).get("timeout_tick")
        if since is not None and now - since < QUARANTINE_TICKS:
            return None
    row = conn.execute(
        "SELECT rowid, idempotency_key, actions_json, after_seq, step, tick FROM actions_sent "
        "WHERE http_status IS NULL AND outcome IS NULL ORDER BY rowid LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    if row[4] in SAME_TICK_STEPS and now is not None and now > row[5]:
        return None  # its tick is over: reconcile closes it on the next pass, nothing later jumps ahead of it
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
    if http_status == 200 and isinstance(response, dict) and not response.get("deduplicated"):
        row = conn.execute("SELECT n_actions FROM actions_sent WHERE idempotency_key = ?", (key,)).fetchone()
        queued = response.get("queued")
        if row and isinstance(queued, int) and queued != row[0]:
            outcome = "failed"  # the server did not queue the whole batch: do not wait for receipts
    if len(json.dumps(response, default=str)) > 3000:  # keep response_json valid JSON whatever comes back
        response = str(response)[:3000]
    stored = json.dumps({"sent_tick": stream_tick(conn), "response": response}, default=str)
    with conn:
        # Only an open batch: an answer that lands after reconcile gave the batch up must not reopen it.
        conn.execute("UPDATE actions_sent SET http_status = ?, response_json = ?, outcome = ? "
                     "WHERE idempotency_key = ? AND outcome IS NULL", (http_status, stored, outcome, key))


def _stored(response_json: str | None) -> dict:
    try:
        stored = json.loads(response_json or "{}")
    except ValueError:
        return {}
    return stored if isinstance(stored, dict) else {}


def _wording(action: dict) -> str | None:
    """Regex an ok receipt for this action must match, for the kinds whose wording we have recorded:
         bought 416.00t lox at earth_andoya for $55440 ($133/t)
         refueled asm-36958 at earth_andoya: onboard now 520.00t total (...)
         deployed kit kit-36970 as 'Compute-Station-3' (asm-36975) at sso_polar
         bound Edge Site Autonomy 'compute_v2' (edge-36950) to asm-36968
    None = wording not known (launches report "ORBIT ACHIEVED (flt-...)" with no assembly id)."""
    def any_of(*names):
        found = [re.escape(str(action[n])) for n in names if action.get(n)]
        # (?![\w-]): the id must end there, so asm-3696 does not match a receipt about asm-36968
        return "(" + "|".join(found) + r")(?![\w-])" if found else None
    kind = action.get("kind")
    if kind == "spot_trade" and (what := any_of("commodity")):
        return rf"\b(bought|sold)\b.*\b{what}\b"
    if kind == "refuel_assembly" and (what := any_of("assembly_id")):
        return rf"\brefuel\w*\b.*{what}"
    if kind == "deploy_kit" and (what := any_of("kit_id", "label")):
        return rf"\bdeployed\b.*{what}"
    if kind in ("bind_flight_software", "bind_site_autonomy") and (what := any_of("assembly_id")):
        return rf"\bbound\b.*{what}"  # the assembly, not the program: one program is bound to many assemblies
    return None


# How ok receipts of the kinds in _wording start. An action of any other kind never takes one of these.
_OTHER_KINDS = r"\s*(bought|sold|refuel\w*|deployed|bound)\b"


def _fits(action: dict, receipt: dict) -> bool:
    """Could this receipt be the answer to this action? Failures and queue notices have free wording,
    so those are taken by order."""
    # The cancel of a queued burn must never take that burn's own receipt as its success (PR #94 review).
    if action.get("kind") == "cancel_queued_command" and receipt["ok"] and not receipt["queued"] \
            and _LAUNCH_RECEIPT.search(receipt["summary"] or ""):
        return False
    if receipt["queued"]:
        return True
    if not receipt["ok"]:
        # A failure has free wording, so it is taken by order, unless it names an id that is not ours.
        named = set(re.findall(r"\b(?:asm|kit|gnc|edge|bp)[-_][\w-]+", receipt["summary"] or ""))
        ours = {str(v) for v in action.values() if isinstance(v, str)} | {k for v in action.values()
                                                                        if isinstance(v, list) for k in map(str, v)}
        # Only a kind with recorded wording may skip it and wait for its own receipt. A kind without
        # (a launch) would then take the next ok receipt from anyone and close a failed launch as done.
        return not named or bool(named & ours) or _wording(action) is None
    wording = _wording(action)
    if wording is None:  # no recorded wording: by order, but never a receipt that is plainly another kind's
        return re.match(_OTHER_KINDS, receipt["summary"] or "", re.IGNORECASE) is None
    return re.search(wording, receipt["summary"] or "", re.IGNORECASE) is not None


def match_receipts(actions: list[dict], receipts: list[dict], last_first_tick: int,
                   used: set | None = None) -> list[dict]:
    """Pair actions with receipts, in order. `receipts` are in stream order, after the batch was sent.

    Returns one entry per action matched so far. An entry with "pending": True was queued for a comms
    pass and its execution receipt (same order, tick == execute_tick, no command id) has not arrived.
    """
    used, out = set() if used is None else used, []  # `used`: receipt seqs already owned by other batches
    for r in receipts:
        if len(out) == len(actions):
            break
        action = actions[len(out)]
        if r["seq"] in used or r["tick"] > last_first_tick or not _fits(action, r):
            continue
        used.add(r["seq"])
        if not r["queued"]:
            out.append({**r, "pending": False})
            continue
        ran = next((x for x in receipts if x["seq"] > r["seq"] and x["seq"] not in used and not x["queued"]
                    and x["tick"] == r["execute_tick"] and _fits(action, x)), None)
        if ran is None:
            out.append({**r, "created_id": None, "pending": True})
        else:
            used.add(ran["seq"])
            out.append({**ran, "queued": True, "command_id": r["command_id"], "execute_tick": r["execute_tick"],
                        "pending": False})
    return out


def outbox_busy(conn: sqlite3.Connection) -> bool:
    """True while a recorded batch is unsent or waits for its first receipts. New decisions wait, so
    none goes out late. A batch that is only waiting for a comms pass does not count."""
    return conn.execute("SELECT 1 FROM actions_sent WHERE outcome IS NULL AND (http_status IS NULL OR "
                        "COALESCE(CASE WHEN json_valid(response_json) THEN json_extract(response_json, '$.accepted') END, 0) = 0)").fetchone() is not None


def reconcile(conn: sqlite3.Connection, current_tick: int, timeout_ticks: int = RECEIPT_TIMEOUT_TICKS) -> list[Resolved]:
    """Close batches from their receipts. Returns the batches resolved by this call.

    Outcomes: done | failed | timeout (sent, result unknown: never retry) | stale (too old, never sent).
    """
    resolved = []
    for key, mission, step in conn.execute(
            "SELECT idempotency_key, mission, step FROM actions_sent WHERE http_status IS NULL AND outcome IS NULL "
            f"AND after_seq IS NULL AND {_EXPIRED} ORDER BY rowid", (current_tick, STALE_TICKS, current_tick)).fetchall():
        with conn:
            conn.execute("UPDATE actions_sent SET outcome = 'stale' WHERE idempotency_key = ?", (key,))
        resolved.append(Resolved(key, mission, step, "stale", ()))
    # A batch whose POST kept failing may have reached the server on one of the attempts. Sending it
    # much later would act on old conditions, so stop and report it as unknown.
    for key, mission, step in conn.execute(
            "SELECT idempotency_key, mission, step FROM actions_sent WHERE http_status IS NULL AND outcome IS NULL "
            f"AND after_seq IS NOT NULL AND {_EXPIRED} ORDER BY rowid", (current_tick, STALE_TICKS, current_tick)).fetchall():
        with conn:
            conn.execute("UPDATE actions_sent SET outcome = 'timeout', response_json = ? WHERE idempotency_key = ?",
                         (json.dumps({"timeout_tick": current_tick, "never_answered": True}), key))
        resolved.append(Resolved(key, mission, step, "timeout", ()))
    epoch = _stream_cursor(conn)[0]
    # Receipts already owned by a closed batch (an execution receipt can arrive long after later batches were sent).
    used = {seq for (stored_json,) in conn.execute(
        "SELECT response_json FROM actions_sent WHERE outcome IS NOT NULL ORDER BY rowid DESC LIMIT 200")
        for seq in _stored(stored_json).get("receipt_seqs", [])}
    rows = conn.execute(
        "SELECT idempotency_key, mission, step, tick, after_seq, actions_json, response_json FROM actions_sent "
        "WHERE http_status = 200 AND outcome IS NULL ORDER BY rowid"
    ).fetchall()
    for key, mission, step, tick, after_seq, actions_json, response_json in rows:
        actions = json.loads(actions_json)
        stored = _stored(response_json)
        sent_tick, sent_tick_exact = stored.get("sent_tick"), not stored.get("sent_tick_late")
        if sent_tick is None:  # no stream tick was known at send time: count from the first tick seen since
            sent_tick, sent_tick_exact = current_tick, False
            response_json = json.dumps({**stored, "sent_tick": current_tick, "sent_tick_late": True})
            with conn:
                conn.execute("UPDATE actions_sent SET response_json = ? WHERE idempotency_key = ?", (response_json, key))
        # Actions run at the next tick boundary, which narrows whose receipts these can be:
        #  * a fresh batch cannot have receipts from before it was sent;
        #  * a deduplicated answer means the server already had this key, so its first receipts are
        #    due by now; anything later belongs to someone else.
        deduplicated = isinstance(stored.get("response"), dict) and bool(stored["response"].get("deduplicated"))
        first_tick = sent_tick if sent_tick_exact and not deduplicated else 0
        last_first_tick = sent_tick + DEDUP_RECEIPT_TICKS if deduplicated else 2**62
        candidates = [
            {"seq": r[0], "tick": r[1], "ok": bool(r[2]), "created_id": None if r[5] else r[3], "summary": r[4],
             "command_id": r[5], "queued": bool(r[5]), "execute_tick": r[6],
             "queued_for_pass_tick": _stored(r[7]).get("queued_for_pass_tick") if r[5] else None}
            for r in conn.execute(
                "SELECT seq, tick, ok, created_id, summary, command_id, execute_tick, payload_json FROM action_receipts "
                "WHERE stream_epoch = ? AND seq > ? AND tick >= ? ORDER BY seq LIMIT 2000",
                (epoch, after_seq or 0, first_tick))
        ]
        receipts = match_receipts(actions, candidates, last_first_tick, used)
        waiting = [r for r in receipts if r["pending"]]
        if len(receipts) == len(actions) and waiting and not stored.get("accepted"):
            # "accepted" frees the outbox; "queued" lets a mission see the queue notice (missions.py cancels
            # an onward burn queued to run after its window).
            response_json = json.dumps({**_stored(response_json), "accepted": True, "queued": [
                {"seq": r["seq"], "command_id": r["command_id"], "execute_tick": r["execute_tick"],
                 "queued_for_pass_tick": r.get("queued_for_pass_tick")} for r in waiting]})
            with conn:
                conn.execute("UPDATE actions_sent SET response_json = ? WHERE idempotency_key = ?", (response_json, key))
        if len(receipts) == len(actions) and not waiting:
            outcome = "done" if all(r["ok"] for r in receipts) else "failed"
        elif len(receipts) == len(actions):
            # Queued for a comms pass: wait for the execution receipt, then give up as "unknown".
            if current_tick - max(r["execute_tick"] or r["tick"] for r in waiting) < timeout_ticks:
                continue
            outcome = "timeout"
        elif current_tick - sent_tick >= timeout_ticks:
            outcome = "timeout"
        else:
            continue
        stored = {**_stored(response_json), "receipt_seqs": [r["seq"] for r in receipts]}
        if outcome == "timeout":
            stored["timeout_tick"] = current_tick
        with conn:
            conn.execute("UPDATE actions_sent SET outcome = ?, response_json = ? WHERE idempotency_key = ?",
                         (outcome, json.dumps(stored), key))
        resolved.append(Resolved(key, mission, step, outcome, tuple(receipts)))
    return resolved


def close_cancelled(conn: sqlite3.Connection, key: str, receipt_seqs: list[int]) -> None:
    """Close an accepted batch whose queued command is being cancelled. reconcile stops matching receipts
    to it (the cancel's own receipt could otherwise be taken as its execution receipt), and its queue
    notice stays owned. Outcome 'cancelled'; the mission has already marked it applied."""
    row = conn.execute("SELECT response_json FROM actions_sent WHERE idempotency_key = ? AND outcome IS NULL",
                       (key,)).fetchone()
    if row is None:
        return
    with conn:
        conn.execute("UPDATE actions_sent SET outcome = 'cancelled', response_json = ? WHERE idempotency_key = ?",
                     (json.dumps({**_stored(row[0]), "receipt_seqs": receipt_seqs}), key))
