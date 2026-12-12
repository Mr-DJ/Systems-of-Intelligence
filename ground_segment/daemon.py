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
import math
import os
import sqlite3
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from . import dispatcher
from .client import RETRY_STATUSES, Client
from .ingestor import load_env, open_db
from .missions import CASH_FLOOR, MissionPolicy

ROOT = Path(__file__).resolve().parent.parent
POLL_SECONDS = 0.5  # a game tick is 2.5 s; poll the DB faster than that
STALE_AFTER_S = 4 * 2.5  # a pulse older than 4 ticks means the ingestor stalled; do not decide on it


@dataclass(frozen=True)
class Intent:
    """One mission step the policy wants to run this tick."""
    mission: str
    step: str
    actions: list[dict]
    key_tick: int | None = None  # tick for the idempotency key; None = the current tick


# ---------------------------------------------------------------- governor (directives table)

# Action kinds the daemon may run on the strategist's say-so: they cost nothing, commit nothing and give
# nothing away. Everything else needs a person to set status='approved'. That includes sells, sell orders,
# tariffs, listings and set_policy (a bad price or a power beam aimed at a rival is not reversible), and
# any kind added to the game later.
# Binding or deleting a program is not in the list: it costs nothing, but it changes what a craft that is
# already flying or earning does on its next tick (a wrong site program switches a satellite's income off,
# or lets it overheat). An upload changes nothing until it is bound, so uploads stay free.
FREE_KINDS = {
    "upload_flight_software", "upload_site_autonomy",
    "register_blueprint", "design_parametric_vehicle", "delete_blueprint",
    "cancel_listing", "cancel_market_order", "cancel_p2p_proposal", "cancel_queued_command",
}


@dataclass(frozen=True)
class Verdict:
    decision: str  # approve | reject | needs_human
    reason: str


def _is_free(action: dict) -> bool:
    return action.get("kind") in FREE_KINDS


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
    from_earth = any(a.get("kind") == "launch_transit" and (nodes.get(a.get("assembly_id")) or "earth").startswith("earth")
                     for a in actions)
    if from_earth:  # every Earth launch goes through a mission, where the launch commit criteria apply
        return "held: an Earth launch is not sent from a directive; fly it as a mission (missions add / approve)"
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


# ---------------------------------------------------------------- one sender at a time (the GEO campaign)

def campaign_may_post(tick: int) -> str | None:
    """Why the daemon must send nothing because of the GEO campaign, or None when the campaign cannot post.

    geo_campaign.py reads its results from a feed where receipts carry no key, so a receipt from any other
    sender can be taken as the result of its build or its launch (a second rocket bought, or a flight
    abandoned). While the campaign is armed the daemon therefore stays quiet until the campaign is finished
    for good: no mission in progress, and none can start (halted, all missions used, or past its last start
    tick). Anything that cannot be read counts as "may post".
    """
    if os.environ.get("GEO_CAMPAIGN_ARMED", "0") != "1":
        return None
    try:
        from . import geo_campaign
        cfg = geo_campaign.Config.from_env()
        state = geo_campaign.load_state(cfg.state_path)
        if state.get("pending"):
            return "the GEO campaign is waiting for the results of a batch"
        # A mission that is planned but not yet paid for posts nothing by itself: whether it may start is the
        # same test as for a new one (below). The campaign leaves such a mission PLANNED for ever once it is
        # past its last start tick, so counting it as "in progress" would hold the daemon for ever too.
        if any(m.get("phase") not in geo_campaign.TERMINAL and (m.get("started") or m.get("phase") != "PLANNED")
               for m in state["missions"]):
            return "a GEO campaign mission is in progress"
        started = sum(1 for m in state["missions"] if m.get("started"))
        if state.get("halted") or started >= cfg.max_missions or tick > cfg.last_start_tick:
            return None
        return "the GEO campaign can still start a mission"
    except Exception as exc:  # settings or state that cannot be read: assume it may post
        return f"the GEO campaign's state cannot be read ({type(exc).__name__})"


_campaign_seen: dict[int, str | None] = {}  # per connection, so a change is reported once, not every tick


# ---------------------------------------------------------------- standing orders (off until a person sets them)

# A standing order fires again only once its last batch is certainly over: the receipt timeout, plus the
# quarantine that follows a timeout.
STANDING_EVERY_TICKS = dispatcher.RECEIPT_TIMEOUT_TICKS + dispatcher.QUARANTINE_TICKS


def _env_number(name: str) -> float | None:
    """A non-negative number from the environment; None when it is unset or not a usable number."""
    try:
        value = float(os.environ.get(name, "").strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _number(value) -> float:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if ok else 0.0


class StandingPolicy:
    """Two orders that keep running while nobody is watching. Each is off until a person sets its number in
    the environment: the code chooses no amount and no threshold.

    REPAY_KEEP_CASH_USD=<n>  while there is credit debt and cash is above n, repay min(debt, cash - n).
                             Debt costs 0.015% a tick and counts against NEV; cash sitting idle earns nothing.
    REPAIR_BELOW_HEALTH=<h>  every off-Earth craft that is not in transit and has health under h gets a
                             repair_assembly. Off Earth a repair takes structural_parts at the node and no
                             cash; craft on Earth are left alone, because a pad repair is charged in cash.

    Do not switch these on while another sender is spending the same cash on a flight.
    """

    def __init__(self):
        self._last: dict[str, int] = {}  # step -> tick it last fired, for a dry run (which records nothing)

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        tick, intents = snapshot["tick"], []
        keep, worn_below = _env_number("REPAY_KEEP_CASH_USD"), _env_number("REPAIR_BELOW_HEALTH")
        if keep is not None and self._due(conn, "repay", tick):
            amount = math.floor(min(_number(snapshot.get("credit_debt")), _number(snapshot.get("cash")) - keep))
            if amount >= 1:
                intents.append(self._fire("repay", tick, [{"kind": "repay_credit", "amount": float(amount)}]))
        if worn_below is not None and self._due(conn, "repair", tick):
            worn = [a["assembly_id"] for a in snapshot.get("assemblies") or []
                    if isinstance(a, dict) and isinstance(a.get("assembly_id"), str) and not a.get("in_transit")
                    and isinstance(a.get("node_id"), str) and a["node_id"] and not a["node_id"].startswith("earth")
                    and isinstance(a.get("health"), (int, float)) and not isinstance(a.get("health"), bool)
                    and a["health"] < worn_below]
            if worn:
                intents.append(self._fire("repair", tick, [{"kind": "repair_assembly", "assembly_id": a}
                                                           for a in sorted(worn)[:dispatcher.MAX_ACTIONS]]))
        return intents

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        pass  # a failed batch is already alerted by tick_once; the order simply tries again when it is due

    def _due(self, conn: sqlite3.Connection, step: str, tick: int) -> bool:
        row = conn.execute("SELECT MAX(tick) FROM actions_sent WHERE mission = 'standing' AND step = ?", (step,)).fetchone()
        last = max((t for t in (row[0], self._last.get(step)) if t is not None), default=None)
        return last is None or tick < last or tick - last >= STANDING_EVERY_TICKS  # tick < last: the clock restarted

    def _fire(self, step: str, tick: int, actions: list[dict]) -> Intent:
        self._last[step] = tick
        return Intent("standing", step, actions)


class Policies:
    """Runs several policies on the same tick. Each one ignores resolved batches that are not its own."""

    def __init__(self, *policies):
        self.policies = policies

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list[Intent]:
        return [intent for p in self.policies for intent in p.decide(snapshot, conn)]

    def on_resolved(self, resolved: dispatcher.Resolved, conn: sqlite3.Connection) -> None:
        for p in self.policies:
            p.on_resolved(resolved, conn)


# ---------------------------------------------------------------- pricing from the public board
#
# No price here is chosen by a person or a model. The rule is the "greedy" entrant of the 2017 INFORMS
# dynamic pricing challenge (van de Geer et al., arXiv:1804.03219): match the lowest competitor price.
# In that study's eight-seller market it came second of eight and the learning bandits came last, and
# we have no sales to learn from anyway. The only human input is the floor below which we do not sell.

@dataclass(frozen=True)
class Quote:
    price: float
    matched: dict | None   # the competitor listing whose price was matched (None when the floor decided)
    considered: int        # competitor listings that were comparable
    floor: float


def board_quote(listings: list[dict], *, service_kind: str, own_company_id: str, floor: float,
                nodes: frozenset[str] | set[str] | None = None, max_price: float | None = None) -> Quote | None:
    """The price to post for `service_kind`: the lowest comparable competitor listing, never under `floor`.

    Comparable = same service kind, another company, a positive price, and (when given) a node in `nodes`
    and a price at or under `max_price` (the board mixes per-launch pad fees with per-tonne rides).
    Returns None when no competitor is comparable: with no data there is no price, and nothing is posted.
    """
    rivals = [x for x in listings
              if x.get("service_kind") == service_kind and x.get("company_id") != own_company_id
              and isinstance(x.get("unit_price"), (int, float)) and not isinstance(x.get("unit_price"), bool)
              and x["unit_price"] > 0
              and (nodes is None or x.get("node_id") in nodes)
              and (max_price is None or x["unit_price"] <= max_price)]
    if not rivals:
        return None
    lowest = min(rivals, key=lambda x: (x["unit_price"], str(x.get("id"))))  # the id breaks ties the same way every time
    if lowest["unit_price"] < floor:
        return Quote(float(floor), None, len(rivals), float(floor))
    return Quote(float(lowest["unit_price"]), lowest, len(rivals), float(floor))


def pad_tariff_actions(quote: Quote, spaceport_id: str, description: str) -> list[list[dict]]:
    """Two one-action batches, so a refused tariff does not take the listing with it."""
    return [[{"kind": "set_earth_pad_tariff", "spaceport_id": spaceport_id, "public_access": True,
              "launch_fee_usd": quote.price}],
            [{"kind": "publish_service_listing", "service_kind": "launch_rideshare", "node_id": spaceport_id,
              "unit_price": quote.price, "capacity": 1.0, "description": description}]]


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
        "SELECT tick, payload_json, strftime('%s','now') - strftime('%s', received_at) FROM stream_packets "
        "WHERE kind = 'telemetry_pulse' ORDER BY stream_epoch DESC, seq DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    snap = json.loads(row[1])
    snap["tick"] = int(row[0])
    snap["age_s"] = row[2]  # seconds since the ingestor stored it (received_at is UTC)
    return snap


# ---------------------------------------------------------------- halt switch, stale guard, reject dedup

_halt_seen: dict[int, bool] = {}  # per connection, so a state change is logged once, not every tick


def is_halted(conn: sqlite3.Connection) -> bool:
    """True when the latest halt/resume row in `decisions` is a halt."""
    row = conn.execute("SELECT kind FROM decisions WHERE kind IN ('halt', 'resume') ORDER BY id DESC LIMIT 1").fetchone()
    halted = row is not None and row[0] == "halt"
    if _halt_seen.get(id(conn), False) != halted:
        log("halted" if halted else "resumed")
    _halt_seen[id(conn)] = halted
    return halted


def set_halt(conn: sqlite3.Connection, kind: str, reason: str) -> None:
    with conn:
        conn.execute("INSERT INTO decisions (actor, kind, ref, message) VALUES (?,?,?,?)", ("operator", kind, "halt", reason))


def note_staleness(conn: sqlite3.Connection, snapshot: dict) -> bool:
    """True when the snapshot is too old to act on. One alert when it turns stale, one when it recovers."""
    age = snapshot.get("age_s")
    stale = age is not None and age > STALE_AFTER_S
    row = conn.execute("SELECT ref FROM decisions WHERE kind = 'alert' AND ref IN ('snapshot_stale', 'snapshot_fresh') "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    was_stale = row is not None and row[0] == "snapshot_stale"
    if stale and not was_stale:
        alert(conn, snapshot["tick"], "snapshot_stale", f"telemetry is {age:.0f}s old (limit {STALE_AFTER_S:.0f}s); not deciding")
    elif was_stale and not stale:
        alert(conn, snapshot["tick"], "snapshot_fresh", "telemetry is fresh again; deciding resumes")
    return stale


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

    if is_halted(conn) or note_staleness(conn, snapshot):
        return []  # receipts above are still settled; nothing new is recorded

    busy = campaign_may_post(tick) if armed else None
    if _campaign_seen.get(id(conn)) != busy:
        _campaign_seen[id(conn)] = busy
        if busy:
            alert(conn, tick, "campaign", f"the daemon sends nothing: {busy}")
        else:
            log("campaign_clear")
    if busy:
        return []  # one sender at a time: see campaign_may_post

    if armed and dispatcher.outbox_busy(conn):
        return []  # one batch at a time: decide again once it is resolved, so nothing goes out late

    recorded = []
    for intent in policy.decide(snapshot, conn):
        try:
            key_tick = tick if intent.key_tick is None else intent.key_tick
            batch = dispatcher.build_batch(intent.mission, intent.step, key_tick, intent.actions, spec)
            batch = replace(batch, tick=tick)  # the receipt timeout counts from now, not from key_tick
        except (dispatcher.BatchRejected, ValueError) as exc:
            ref, message = f"{intent.mission}:{intent.step}", f"batch rejected locally, not sent: {exc}"
            last = conn.execute("SELECT message FROM decisions WHERE kind = 'alert' AND ref = ? ORDER BY id DESC LIMIT 1",
                                (ref,)).fetchone()
            if last is None or last[0] != message:  # the policy proposes it again every tick; say it once
                alert(conn, tick, ref, message)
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
    if is_halted(conn):
        return None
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
        if snap is not None and (snap["tick"] != last_tick or note_staleness(conn, snap)):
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
    loops = [_tick_loop(conn, spec, policy or Policies(MissionPolicy(), DirectivePolicy(spec, armed), StandingPolicy()), armed)]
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


async def _quote(argv: list[str]) -> int:
    """`python -m ground_segment.daemon quote <floor_usd> [max_price_usd] [node,node,...]`
    One free GET of the public board; prints the pad fee the rule gives and the actions. Sends nothing."""
    if not argv:
        print("usage: quote <floor_usd> [max_price_usd] [node,node,...]   (the floor is a human decision)")
        return 2
    load_env()
    client = Client.from_env()
    try:
        status, me = await client.whoami()
        status2, board = await client.listings()
    finally:
        await client.aclose()
    if status != 200 or status2 != 200:
        print(json.dumps({"error": "could not read whoami or listings", "status": [status, status2]}))
        return 1
    quote = board_quote(board.get("listings", []), service_kind="launch_rideshare", own_company_id=me["company_id"],
                        floor=float(argv[0]), max_price=float(argv[1]) if len(argv) > 1 else None,
                        nodes=set(argv[2].split(",")) if len(argv) > 2 else None)
    if quote is None:
        print(json.dumps({"tick": board.get("tick"), "quote": None, "why": "no comparable competitor listing"}))
        return 0
    port = me.get("home_spaceport_id")
    print(json.dumps({"tick": board.get("tick"), "price": quote.price, "floor": quote.floor,
                      "considered": quote.considered, "matched": quote.matched,
                      "batches": pad_tariff_actions(quote, port, f"{port} pad access, per launch")}, indent=1))
    return 0


def main(argv: list[str]) -> None:
    if argv[:1] in (["halt"], ["resume"]):
        load_env()
        conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
        set_halt(conn, argv[0], " ".join(argv[1:]) or argv[0])
        print(f"{argv[0]} recorded")
        return
    if argv[:1] == ["quote"]:
        sys.exit(asyncio.run(_quote(argv[1:])))
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
