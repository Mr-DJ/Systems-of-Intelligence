"""Strategist (Dev 4): reads our DB and the free public market, asks Claude for a strategy read, and writes it
to the `decisions` log for the team and the judges. It never sends game actions.

    .venv/bin/python -m ground_segment.strategist --once     # one pass, prints what it wrote
    (the supervisor starts `run()` automatically)

Every STRATEGIST_INTERVAL_S (default 60 s) it builds a situation from the latest `telemetry_pulse`, recent
action receipts / flights and `/v1/market/macro` ($0, public), plus the market.py forecasts. It asks Claude
(`AGENT_MODEL`, default claude-fable-5-2) at most every STRATEGIST_LLM_EVERY_S (default 600 s), or sooner when
something happens (a new flight log, a failed receipt, a cash drop), but never twice within
STRATEGIST_LLM_MIN_GAP_S (default 180 s). The deterministic summary is logged even when Claude is unavailable,
so the service survives API outages and missing credentials, and any error in a step is logged and retried
on the next interval instead of crashing the service.

Directives: by default the strategist only advises (decisions rows). With STRATEGIST_PROPOSE=1 it also writes
`directives` rows with status 'pending' for the daemon's governor; it never sets any other status. Proposed
actions must be of a kind in PROPOSE_KINDS and pass the dispatcher's schema check, and a directive is keyed on
a hash of its actions, so the same proposal is written once however often Claude repeats it.

Two deterministic watches run every step, with or without Claude, and write `alert` decisions only on change:
- snapshot-fee drain: metered telemetry/state pulls show up only as cash drops (the pulse has no fee counter),
  so tick-to-tick drops that no action receipt explains and that are multiples of one ~$150-$450 charge are
  counted as fees (start / >50% change / stop);
- debris: the public /v1/catalog (fetched at most every 5 min, last good copy kept) gives collision_risk_pct
  per node; alerts when a node holding our assemblies crosses 25/50/90% or a target shell changes band.
  The rules do not say how collision_risk_pct becomes a loss probability, so no survival factor is applied:
  shells at or above 50% are flagged "do not send hardware".

Two more watches feed the snapshot and write decisions only on change (issues #31, #41):
- RFPs: the public /v1/rfps (fetched at most every 5 min, last good copy kept). The snapshot lists RFPs still open
  for bids (bid_deadline_tick in the future) with payout, requirement and deadlines, plus counts of closed ones;
  a new open RFP writes one `alert`. RFP, consortium and utility text is written by other teams and the
  organizers, so only numbers, ids and enumerated fields reach Claude: titles, bids and company names never do.
- Our own directives: the last few strategist directives with the governor's `status` and `verdict` go into the
  snapshot, and a `directive_outcome` decision is written once when one is rejected, done, failed or waiting on
  a person (pending with a "needs a person" verdict).
"""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path

from . import dispatcher, lessons, market

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-fable-5-2"
ACTOR = "strategist"
LLM_MIN_GAP_S = 180.0      # floor between Claude calls, triggers included
# Kinds the strategist may put in a directive. The daemon's governor still decides: free kinds run, anything
# that spends needs a person. Destructive kinds (scrap, delete_*, draw_credit, ...) are never proposed.
PROPOSE_KINDS = ("register_blueprint", "design_parametric_vehicle", "set_policy", "set_earth_pad_tariff",
                 "publish_service_listing", "cancel_listing", "spot_trade", "refuel_assembly", "launch_transit",
                 "deploy_kit", "bind_flight_software", "bind_site_autonomy", "repay_credit")

TARGET_SHELLS = ("sso_polar", "leo_return", "meo_ring", "geo_ring")
RISK_BANDS = (25.0, 50.0, 90.0)                  # collision_risk_pct band edges for alerts
BAND_LABEL = ("<25%", "25-50%", "50-90%", ">=90%")
DO_NOT_SEND_PCT = 50.0                           # no rule turns risk into a loss probability: flag, don't multiply
CATALOG_EVERY_S = 300.0                          # /v1/catalog is ~180 KB: at most one fetch per 5 min
RFPS_EVERY_S = 300.0                             # /v1/rfps: at most one fetch per 5 min
FEE_SINGLE_USD = (150.0, 450.0)                  # one metered pull charge (observed $230-$290, rising slowly)
FEE_MAX_PER_TICK = 8                             # more charges than this in one tick is not a fee
FEE_TOL = 0.08                                   # a drop matches n charges when drop/n is within 8% of the unit
FEE_STOP_TICKS = 32                              # no charge for this long: the drain has stopped
FEE_CHANGE = 0.5                                 # re-alert when the drain per tick moves by more than 50%

SYSTEM_PROMPT = """You are the strategy officer of "our company" in Space Race, a live economic simulation of a \
space company (10,080 ticks; score = Net Economic Value, NEV = cash + 1.10x active off-Earth assets + fleets, kits \
and pads - debt). You get a snapshot of our company, the public market and our own models' forecasts.

Give a short, concrete strategy read for the team: what is happening to our money and why, the biggest risk, and \
the next few moves ranked by expected NEV gain. Use the numbers you are given and say when something is an \
estimate. The team has decided not to spend money or launch until the cause of earlier vehicle losses is fixed; \
respect that, and mark any move that costs money as needing team approval. Never invent action fields: if you \
propose game actions, use only the action kinds named in the snapshot, or leave actions empty.

Two deterministic watches are in the snapshot. `snapshot_fees`: metered pulls of company telemetry/state inferred from tick-to-tick cash drops that no action receipt explains (the pulse has no fee counter). Per /docs/protocol, compact telemetry pulls beyond 2 per 16 ticks cost $150-$5,000 each and full state pulls beyond 1 per 32 ticks cost $2,500-$25,000; the team's recorder uses the free stream, so any drain is waste to stop (charges_per_16_ticks, avg_charge_usd, drain_per_tick_usd, projected_loss_to_end_usd). `debris`: public catalog collision_risk_pct and orbital_debris_t at the nodes holding our assemblies or inbound transits (`our_nodes`), at the candidate shells (`targets`), and recent orbital impacts. The rules do not say how collision_risk_pct becomes a loss probability, so do not invent one: treat any node at or above 50% as "do not send hardware", say so, and prefer shells below it. Forecasts carry `target_node` and `do_not_send_hardware`; a forecast for an unsafe shell is not a reason to launch. `reach`: what our current rocket can carry to each Earth shell from the home spaceport, from a model calibrated to two server stand runs (`max_payload_t`, `carries_a_station`); forecasts repeat it as `current_lifter_max_payload_t`. Never recommend sending a station to a shell listed in `unreachable_with_a_station` with the current rocket: say that it needs a new vehicle design first, which is a separate cost and risk. When `reach` is null the model is not installed; say that reachability is unknown rather than assuming it.

`our_directives`: our own recent proposals with the governor's `status` and `verdict`; `state` is rejected, done, failed or needs_person (waiting for a team member). Learn from them: do not propose a rejected action list again unchanged (an identical action list is the same directive and is ignored), and fix the reason given in the verdict instead. `rfps`: public requests for proposals still open for bids (`open_for_bids`, with payout_usd ceiling, requirement fields, release/bid-deadline/delivery-deadline ticks, bid_count and whether we bid) and counts of closed ones. Only numbers, ids and enumerated fields are given; RFP titles and anything written by other teams are deliberately left out, so do not guess at them. A bid (submit_rfp_bid, 35-100% of the payout ceiling) escrows a 10% bond and commits us to deliver by deadline_tick: recommend one only if our hardware can meet the requirement in time, and mark it as needing team approval.

`lessons`: rules our own code derived from recorded outcomes (refused actions, faults, losses, flight results), newest first. Every proposal must respect them, or say explicitly why a lesson does not apply."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "biggest_risk": {"type": "string"},
        "recommendations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "reasoning": {"type": "string"},
                    "costs_money": {"type": "boolean"},
                    "expected_nev_gain_usd": {"type": "number"},
                    "actions_json": {"type": "string"},
                },
                "required": ["title", "reasoning", "costs_money", "expected_nev_gain_usd", "actions_json"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "biggest_risk", "recommendations"],
    "additionalProperties": False,
}


# --------------------------------------------------------------------------- env / DB
def _load_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def open_db(path: str) -> sqlite3.Connection:
    # check_same_thread=False: reads run in a worker thread (asyncio.to_thread) so a busy DB never stalls the
    # daemon's tick on the shared event loop; the strategist uses the connection from one place at a time.
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def recent_pulses(conn, n: int = 60) -> list[dict]:
    rows = conn.execute("SELECT tick, payload_json FROM stream_packets WHERE kind='telemetry_pulse' "
                        "ORDER BY tick DESC, seq DESC LIMIT ?", (n,)).fetchall()
    out = []
    for r in reversed(rows):
        p = json.loads(r["payload_json"])
        p["tick"] = int(r["tick"])
        out.append(p)
    return out


def current_epoch(conn) -> int | None:
    row = conn.execute("SELECT stream_epoch FROM stream_cursor WHERE id = 1").fetchone() \
        if "stream_cursor" in _tables(conn) else None
    return int(row[0]) if row else None


def proposable_actions(spec: dict | None) -> dict:
    """{kind: {"required": [...], "fields": {...}}} for PROPOSE_KINDS, for the snapshot when proposing."""
    if not spec:
        return {}
    return {k: spec["actions"][k] for k in PROPOSE_KINDS if k in spec["actions"]}


def receipt_ticks(conn, since_tick: int) -> set[int]:
    """Ticks with an action receipt (flattened table or raw stream packets): their cash moves are explained."""
    out = {int(r[0]) for r in conn.execute("SELECT DISTINCT tick FROM stream_packets WHERE kind='action_receipt' "
                                           "AND tick >= ?", (since_tick,))}
    if "action_receipts" in _tables(conn):
        out |= {int(r[0]) for r in conn.execute("SELECT DISTINCT tick FROM action_receipts WHERE tick >= ?",
                                                (since_tick,))}
    return out


def _revenue(p: dict) -> float:
    return (p.get("orbital_compute_revenue_usd") or 0) + (p.get("beamed_power_revenue_usd") or 0)


def _fits(drops: list[float], unit: float) -> list[float]:
    """Per-charge sizes d/n of the drops that are a whole number n (1..FEE_MAX_PER_TICK) of `unit` within FEE_TOL."""
    out = []
    for d in drops:
        n = round(d / unit)
        if 1 <= n <= FEE_MAX_PER_TICK and abs(d / n - unit) <= FEE_TOL * unit:
            out.append(d / n)
    return out


def fee_unit_usd(drops: list[float]) -> float | None:
    """Single-charge size. Every d/k (k = 1..FEE_MAX_PER_TICK) inside FEE_SINGLE_USD is a candidate; keep the
    one that explains the most drops as whole multiples, ties going to the larger unit (fewer charges), then
    return the median per-charge size of the drops it explains. A 4 x $270 drop is $270 x 4, not $360 x 3."""
    lo, hi = FEE_SINGLE_USD
    cands = {d / k for d in drops for k in range(1, FEE_MAX_PER_TICK + 1) if lo <= d / k <= hi}
    if not cands:
        return None
    best = max(cands, key=lambda u: (len(_fits(drops, u)), u))
    units = sorted(_fits(drops, best))
    n = len(units)
    return units[n // 2] if n % 2 else 0.5 * (units[n // 2 - 1] + units[n // 2])


def snapshot_fee_drain(pulses: list[dict], busy_ticks=frozenset(), remaining_ticks: int = 0) -> dict | None:
    """Metered-fee drain from the pulse cash series. Intervals holding an action receipt are skipped; in the
    rest, a cash drop (revenue added back, credit interest taken out) counts as fees when it is a whole number
    of charges of the common size. Returns None with fewer than two pulses."""
    if len(pulses) < 2:
        return None
    drops, span, skipped = [], 0, 0
    for a, b in zip(pulses, pulses[1:]):
        gap = b["tick"] - a["tick"]
        if gap <= 0 or any(a["tick"] < t <= b["tick"] for t in busy_ticks):
            skipped += 1
            continue
        span += gap
        d = (a.get("cash") or 0) - (b.get("cash") or 0) + (_revenue(b) - _revenue(a))
        # Credit interest (0.015%/tick of debt) is a steady cost, not a fee: take it out before matching.
        d -= (a.get("credit_debt") or 0) * market.CREDIT_INTEREST_PER_TICK * gap
        if d > 0.5:
            drops.append((b["tick"], gap, d))
    unit = fee_unit_usd([d for _, _, d in drops])
    charges, fee_usd, other_usd, last = 0, 0.0, 0.0, None
    for t, gap, d in drops:
        n = round(d / unit) if unit else 0
        if 1 <= n <= FEE_MAX_PER_TICK * gap and abs(d / n - unit) <= FEE_TOL * unit:
            charges, fee_usd, last = charges + n, fee_usd + d, t
        else:
            other_usd += d
    per_tick = fee_usd / span if span else 0.0
    active = charges >= 2 and last is not None and pulses[-1]["tick"] - last < FEE_STOP_TICKS
    return {"source": "cash_delta (the pulse has no fee counter)", "window_ticks": span, "charges": charges,
            "charges_per_16_ticks": round(16.0 * charges / span, 2) if span else 0.0,
            "avg_charge_usd": round(fee_usd / charges, 2) if charges else None,
            "drain_per_tick_usd": round(per_tick, 2), "last_charge_tick": last, "active": active,
            "projected_loss_to_end_usd": round(per_tick * remaining_ticks) if active else 0,
            "other_unexplained_drops_usd": round(other_usd, 2), "skipped_receipt_intervals": skipped}


def fee_alert(fee: dict | None, prev: dict | None) -> tuple[str | None, dict | None]:
    """(message or None, new state); state is {"active", "drain"}. Alerts on start, >50% change and stop."""
    if fee is None:
        return None, prev
    rate = fee["drain_per_tick_usd"]
    state = {"active": fee["active"], "drain": rate}
    desc = (f"{fee['charges']} charges in {fee['window_ticks']} ticks ({fee['charges_per_16_ticks']:.1f} per 16 "
            f"ticks) at ~${fee['avg_charge_usd'] or 0:,.0f} each = ${rate:,.0f}/tick, "
            f"~${fee['projected_loss_to_end_usd']:,.0f} by match end if it continues")
    if fee["active"] and not (prev and prev["active"]):
        return (f"snapshot-fee drain started: {desc}. No action receipt explains these drops: someone is pulling "
                f"metered company telemetry/state with our token (the recorder's stream is free)."), state
    if fee["active"] and abs(rate - prev["drain"]) > FEE_CHANGE * max(prev["drain"], 1.0):
        return f"snapshot-fee drain changed: {desc} (was ${prev['drain']:,.0f}/tick).", state
    if not fee["active"] and prev and prev["active"]:
        return f"snapshot-fee drain stopped: no charge since tick {fee['last_charge_tick']}.", state
    return None, (prev if fee["active"] else state)


def risk_band(pct: float) -> int:
    return sum(pct >= b for b in RISK_BANDS)


def node_risk(catalog: dict) -> dict[str, dict]:
    return {n["id"]: {"risk_pct": round(float(n.get("collision_risk_pct") or 0.0), 1),
                      "debris_t": round(float(n.get("orbital_debris_t") or 0.0), 1)}
            for n in catalog.get("nodes") or [] if isinstance(n, dict) and "id" in n}


def inbound_transits(conn, assemblies: list[dict]) -> list[tuple[str, str]]:
    """(label, node) for our assemblies in transit: the destination of our latest launch_transit for it in
    actions_sent, else the node the pulse reports."""
    moving = {a.get("assembly_id"): a for a in assemblies if a.get("in_transit")}
    if not moving:
        return []
    dest: dict = {}
    if "actions_sent" in _tables(conn):
        for r in conn.execute("SELECT actions_json FROM actions_sent WHERE COALESCE(outcome, '') != 'failed' "
                              "ORDER BY tick DESC LIMIT 50"):
            try:
                acts = json.loads(r[0])
            except (TypeError, json.JSONDecodeError):
                continue
            for x in acts if isinstance(acts, list) else []:
                if isinstance(x, dict) and x.get("kind") == "launch_transit" and x.get("destination_node"):
                    dest.setdefault(x.get("assembly_id"), x["destination_node"])
    out = []
    for aid, a in moving.items():
        node = dest.get(aid) or a.get("node_id")
        if node:
            out.append((a.get("label") or aid, node))
    return out


def debris_view(catalog: dict, assemblies: list[dict], inbound: list[tuple[str, str]]) -> dict:
    """Collision risk at our nodes, inbound destinations and the candidate shells, plus recent impacts."""
    risk = node_risk(catalog)

    def row(node: str) -> dict:
        r = risk.get(node)
        if r is None:
            return {"risk_pct": None, "debris_t": None, "band": "unknown", "do_not_send_hardware": None}
        return {**r, "band": BAND_LABEL[risk_band(r["risk_pct"])],
                "do_not_send_hardware": r["risk_pct"] >= DO_NOT_SEND_PCT}
    ours: dict[str, dict] = {}
    for a in assemblies:
        if a.get("node_id") and not a.get("in_transit"):
            ours.setdefault(a["node_id"], {**row(a["node_id"]), "assemblies": [], "inbound": []})[
                "assemblies"].append(a.get("label") or a.get("assembly_id"))
    for label, node in inbound:
        ours.setdefault(node, {**row(node), "assemblies": [], "inbound": []})["inbound"].append(label)
    targets = {n: row(n) for n in TARGET_SHELLS}
    our_ids = {a.get("assembly_id") for a in assemblies if a.get("assembly_id")}
    impacts = catalog.get("recent_impacts") or []
    return {"catalog_tick": catalog.get("tick"), "our_nodes": ours, "targets": targets,
            "unsafe_shells": [n for n, r in targets.items() if r["do_not_send_hardware"]],
            "recent_impacts": len(impacts),
            "recent_impacts_at_our_nodes": sum(1 for i in impacts if i.get("node_id") in ours),
            "recent_impacts_on_our_assemblies": sum(1 for i in impacts if i.get("affected_assembly_id") in our_ids),
            "latest_impacts": [{k: i.get(k) for k in ("tick", "node_id", "kind", "debris_added_t",
                                                      "affected_assembly_id")} for i in impacts[:5]],
            "risk_rule": "not defined in /docs/physics: no survival factor applied; >= 50% means do not send hardware"}


def debris_alerts(view: dict, prev_bands: dict[str, int]) -> tuple[list[tuple[str, int, str]], dict[str, int]]:
    """[(node, band, message)] for band changes at nodes holding our assemblies and at the target shells, and
    the new band map. A node seen for the first time alerts only if it is already at or above 25%."""
    watch = {n: "our " + ", ".join(map(str, r["assemblies"])) for n, r in view["our_nodes"].items() if r["assemblies"]}
    for n in TARGET_SHELLS:
        watch[n] = (watch[n] + "; target shell") if n in watch else "target shell"
    rows = {**view["targets"], **view["our_nodes"]}
    out, bands = [], dict(prev_bands)
    for node, what in watch.items():
        pct = rows[node]["risk_pct"]
        if pct is None:
            continue
        b, old = risk_band(pct), prev_bands.get(node)
        bands[node] = b
        if b == old or (old is None and b == 0):
            continue
        verdict = "do not send hardware" if pct >= DO_NOT_SEND_PCT else "below the 50% do-not-send line"
        was = BAND_LABEL[old] if old is not None else "not seen before"
        out.append((node, b, f"debris: {node} ({what}) collision risk {pct:.0f}%, band {BAND_LABEL[b]} "
                             f"(was {was}), debris {rows[node]['debris_t']:.0f} t; {verdict}."))
    return out, bands


MIN_STATION_T = 6.8  # lightest useful station: one transmitter with radiator and battery (issue #54)


def reach_view(catalog: dict, spaceport_id: str | None) -> dict | None:
    """What the Starter Lifter Mk-I can carry to each Earth shell from our home spaceport, from astro.py's
    reach model calibrated to the stand runs (PR #52). None when that model or the spaceport is missing."""
    from ground_segment import astro
    if not all(hasattr(astro, f) for f in ("reach_table", "shell_collision_risk", "shell_planes", "orbit_dv_left_ms")):
        return None
    sp = {p["id"]: p for p in catalog.get("earth_spaceports") or []}.get(spaceport_id or "")
    if not sp:
        return None
    try:
        rows = astro.reach_table(sp["lat_deg"], sp["min_azimuth_deg"], sp["max_azimuth_deg"],
                                 risk=astro.shell_collision_risk(catalog), planes=astro.shell_planes(catalog))
    except Exception:  # a model error must not stop the status line
        return None
    shells = {r["shell"]: {"dv_needed_after_parking_ms": round(r["dv_need_ms"]), "max_payload_t": round(r["max_payload_t"], 1),
                           "via": r.get("via"), "carries_a_station": r["max_payload_t"] >= MIN_STATION_T}
              for r in rows}
    return {"vehicle": "Starter Lifter Mk-I", "spaceport": sp["id"], "min_station_t": MIN_STATION_T, "shells": shells,
            "unreachable_with_a_station": sorted(n for n, r in shells.items() if not r["carries_a_station"])}


# --------------------------------------------------------------------------- RFPs (public, other teams' text)
_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
RFP_ENUMS = ("kind", "template_id", "auction_mode", "commodity", "target_node")
RFP_NUMBERS = ("release_tick", "bid_deadline_tick", "deadline_tick", "max_winners", "bid_count", "min_kw",
               "min_bandwidth", "quantity", "sustain_ticks", "min_nodes_surveyed")


def _safe_id(v) -> str | None:
    """An id or enum value from public data, only if it looks like one (no spaces, no prose): prompt safety."""
    return v if isinstance(v, str) and _ID_RE.match(v) else None


def _num(v) -> float | int | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def rfp_id(r: dict) -> str:
    """The RFP's id, or a hash label when the id is not id-shaped (so it can still be tracked, never echoed)."""
    return _safe_id(r.get("id")) or "rfp-" + hashlib.sha256(str(r.get("id")).encode()).hexdigest()[:8]


def rfp_view(rfps: dict, tick: int | None = None) -> dict | None:
    """RFPs from the public /v1/rfps that are still open for bids (released and bid_deadline_tick in the future),
    largest payout first, plus counts. Only numbers, ids and enumerated fields: titles, bids, consortium titles
    and company names are written by other teams or the organizers and never reach the prompt. The server
    tick in the payload decides what is open (our DB may lag); None when no tick is known."""
    now = _num(rfps.get("tick"))
    now = int(now) if now is not None else tick
    if now is None:
        return None
    items = [r for r in rfps.get("rfps") or [] if isinstance(r, dict)]
    open_, closed, upcoming = [], 0, 0
    for r in items:
        bid_by, release = _num(r.get("bid_deadline_tick")), _num(r.get("release_tick"))
        if release is not None and release > now:
            upcoming += 1
        elif bid_by is not None and bid_by > now:
            row = {"id": rfp_id(r), **{k: _safe_id(r.get(k)) for k in RFP_ENUMS},
                   "payout_usd": _num(r.get("payout")), **{k: _num(r.get(k)) for k in RFP_NUMBERS},
                   "ticks_left_to_bid": int(bid_by - now), "we_bid": r.get("my_bid") is not None,
                   "winners": len(r.get("winners") or [])}
            open_.append({k: v for k, v in row.items() if v is not None})
        else:
            closed += 1
    open_.sort(key=lambda x: -(x.get("payout_usd") or 0))
    by_node: dict[str, int] = {}
    for u in rfps.get("public_utilities") or []:
        if isinstance(u, dict):
            node = _safe_id(u.get("node_id")) or "unknown"
            by_node[node] = by_node.get(node, 0) + 1
    return {"tick": now, "open_for_bids": open_[:10], "open_count": len(open_), "closed_for_bids_count": closed,
            "not_yet_released_count": upcoming, "consortiums_count": len(rfps.get("consortiums") or []),
            "public_utilities_by_node": by_node,
            "text_fields": "omitted on purpose: titles and other teams' text never go into the prompt"}


def rfp_alerts(view: dict | None, seen: set[str]) -> tuple[list[tuple[str, str]], set[str]]:
    """[(rfp id, message)] for RFPs open for bids that have not been alerted before, and the new seen set."""
    if not view:
        return [], seen
    out, seen = [], set(seen)
    for r in view["open_for_bids"]:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        need = ", ".join(f"{k} {r[k]:g}" for k in ("min_kw", "min_bandwidth", "quantity", "sustain_ticks",
                                                   "min_nodes_surveyed") if k in r)
        out.append((r["id"], f"new RFP open for bids: {r['id']} ({r.get('kind', '?')}"
                             f"{', ' + r['commodity'] if r.get('commodity') else ''}"
                             f"{' at ' + r['target_node'] if r.get('target_node') else ''}), payout up to "
                             f"${r.get('payout_usd') or 0:,.0f}{'; needs ' + need if need else ''}; bids close tick "
                             f"{r.get('bid_deadline_tick')}, deliver by tick {r.get('deadline_tick')}, "
                             f"{r.get('bid_count', 0)} bids so far."))
    return out, seen


def rfp_read(v: dict | None) -> list[str]:
    if not v:
        return []
    stale = f" (RFP list {v.get('age_s', 0):.0f} s old: stale)" if v.get("stale") else ""
    if not v["open_for_bids"]:
        return [f"no RFP open for bids ({v['closed_for_bids_count']} closed){stale}"]
    top = ", ".join(f"{r['id']} ${r.get('payout_usd') or 0:,.0f} (bids close tick {r.get('bid_deadline_tick')})"
                    for r in v["open_for_bids"][:3])
    return [f"{v['open_count']} RFPs open for bids: {top}{stale}"]


# --------------------------------------------------------------------------- our own directives
OUTCOME_STATES = ("rejected", "done", "failed")
OUTCOME_PHRASE = {"rejected": "was rejected by the governor", "done": "is done", "failed": "failed",
                  "needs_person": "is waiting on a person to approve it"}


def directive_state(status: str | None, verdict: str | None) -> str | None:
    """rejected | done | failed | needs_person (pending with a governor 'needs a person' verdict) | None."""
    if status in OUTCOME_STATES:
        return status
    if status == "pending" and (verdict or "").startswith("needs a person"):
        return "needs_person"
    return None


def our_directives(conn, n: int = 8) -> list[dict]:
    """The strategist's own latest directives, newest first, with the governor's status and verdict."""
    out = []
    for r in conn.execute("SELECT id, title, status, verdict, created_tick, actions_json FROM directives "
                          "WHERE source = ? ORDER BY id DESC LIMIT ?", (ACTOR, n)):
        try:
            acts = json.loads(r["actions_json"])
        except (TypeError, ValueError):
            acts = None
        kinds = sorted({a["kind"] for a in acts if isinstance(a, dict) and isinstance(a.get("kind"), str)}) \
            if isinstance(acts, list) else []
        out.append({"id": r["id"], "title": (r["title"] or "")[:120], "kinds": kinds, "status": r["status"],
                    "state": directive_state(r["status"], r["verdict"]), "verdict": (r["verdict"] or "")[:240],
                    "created_tick": r["created_tick"]})
    return out


def directive_alerts(rows: list[dict], seen: dict[int, str]) -> tuple[list[tuple[int, str, str]], dict[int, str]]:
    """[(id, state, message)] for our directives whose outcome state is new, and the new state map."""
    out, seen = [], dict(seen)
    for d in reversed(rows):  # oldest first
        st = d["state"]
        if st is None or seen.get(d["id"]) == st:
            continue
        seen[d["id"]] = st
        out.append((d["id"], st, f"our directive-{d['id']} \"{d['title']}\" ({', '.join(d['kinds']) or 'no actions'}) "
                                 f"{OUTCOME_PHRASE[st]}: {d['verdict'] or 'no verdict'}"))
    return out, seen


def situation(conn, macro: dict | None, samples: list[dict] | None = None, catalog: dict | None = None,
              catalog_meta: dict | None = None, rfps: dict | None = None, rfps_meta: dict | None = None) -> dict:
    """Deterministic snapshot: cash trend, revenue counters, assemblies, recent receipts/flights, market,
    snapshot-fee drain, our own directives and, with a catalog, debris risk (`catalog_meta`: age_s,
    last_fetch_ok), and with an RFP list, the RFPs open for bids (numbers and ids only)."""
    pulses = recent_pulses(conn)
    s: dict = {"have_telemetry": bool(pulses)}
    if pulses:
        last, first = pulses[-1], pulses[0]
        span = max(1, last["tick"] - first["tick"])
        s.update(tick=last["tick"], cash=last.get("cash"), credit_debt=last.get("credit_debt"),
                 cash_change_per_tick=((last.get("cash") or 0) - (first.get("cash") or 0)) / span,
                 window_ticks=span,
                 compute_revenue_total=last.get("orbital_compute_revenue_usd"),
                 beamed_revenue_total=last.get("beamed_power_revenue_usd"),
                 revenue_per_tick=(((last.get("orbital_compute_revenue_usd") or 0)
                                    + (last.get("beamed_power_revenue_usd") or 0))
                                   - ((first.get("orbital_compute_revenue_usd") or 0)
                                      + (first.get("beamed_power_revenue_usd") or 0))) / span,
                 assemblies=[{k: a.get(k) for k in ("label", "blueprint_id", "node_id", "health", "in_transit",
                                                    "power_ratio", "bus_temp_k", "has_fault")}
                             for a in last.get("assemblies") or []],
                 home_weather=(last.get("home_weather") or {}).get("clearance"),
                 remaining_ticks=market.MATCH_TICKS - last["tick"])
        s["snapshot_fees"] = snapshot_fee_drain(pulses, receipt_ticks(conn, first["tick"]), s["remaining_ticks"])
    if catalog:
        raw = (pulses[-1].get("assemblies") or []) if pulses else []
        s["debris"] = {**debris_view(catalog, raw, inbound_transits(conn, raw)), **(catalog_meta or {})}
        s["reach"] = reach_view(catalog, pulses[-1].get("home_spaceport_id") if pulses else None)
    t = _tables(conn)
    if "action_receipts" in t:
        # seq restarts with each stream epoch: read the current epoch only, or old rows hide new receipts.
        epoch = current_epoch(conn)
        rows = (conn.execute("SELECT tick, ok, summary FROM action_receipts WHERE stream_epoch = ? "
                             "ORDER BY seq DESC LIMIT 8", (epoch,)) if epoch is not None else
                conn.execute("SELECT tick, ok, summary FROM action_receipts ORDER BY tick DESC, seq DESC LIMIT 8"))
        s["recent_receipts"] = [dict(tick=r["tick"], ok=r["ok"], summary=(r["summary"] or "")[:200]) for r in rows]
    if "flight_logs" in t:
        s["recent_flights"] = [dict(r) for r in conn.execute(
            "SELECT flight_id, tick, phase, outcome, substr(diagnostic,1,200) AS diagnostic FROM flight_logs "
            "ORDER BY tick DESC LIMIT 5")]
    if "directives" in t:
        s["our_directives"] = our_directives(conn)
    if "decisions" in t:
        s["lessons"] = lessons.recent(conn)
    if rfps:
        v = rfp_view(rfps, s.get("tick"))
        if v is not None:
            s["rfps"] = {**v, **(rfps_meta or {})}
    if macro:
        sectors = market.sectors_of(macro)
        s["market"] = {k: {"world_supply": round(v["tick_world_supply"], 1), "demand_capacity": round(v["demand_capacity"], 1),
                           "price": round(v["clearing_price_usd"], 2), "base_price": v["base_price_usd"]}
                       for k, v in sectors.items()}
        tick = int(macro.get("tick") or s.get("tick") or 0)
        fc = {}
        risk = (s.get("debris") or {}).get("targets") or {}
        # Beamed power is forecast at meo_ring and geo_ring; sso_polar sits at 100% collision risk (#12).
        for sector, out, label, node in (
                ("orbital_compute", market.compute_cluster_pflops(25_000, 300, 0.65), "compute_cluster_leo", "leo_return"),
                ("beamed_energy", market.transmitter_mwh("meo_ring"), "transmitter_meo", "meo_ring"),
                ("beamed_energy", market.transmitter_mwh("geo_ring"), "transmitter_geo", "geo_ring")):
            v = sectors[sector]
            slope = market.supply_slope_per_tick([(r["tick"], r["supply"][sector]) for r in samples or []])
            f = market.revenue_forecast(sector, out, tick, v["tick_world_supply"], v["demand_capacity"], slope,
                                        base=v["base_price_usd"])
            # Revenue assumes the hardware survives. The rules give no formula from collision_risk_pct to a
            # loss probability, so the forecast is flagged rather than discounted.
            fc[label] = {"revenue_to_end_usd": round(f["revenue_usd"]), "price_at_end": round(f["price_at_end"], 2),
                         "rival_supply_growth_per_tick": round(slope, 4), "target_node": node,
                         "collision_risk_pct": (risk.get(node) or {}).get("risk_pct"),
                         "do_not_send_hardware": (risk.get(node) or {}).get("do_not_send_hardware"),
                         "current_lifter_max_payload_t": ((((s.get("reach") or {}).get("shells") or {}).get(node) or {})
                                                          .get("max_payload_t"))}
        s["forecasts"] = fc
    return s


def deterministic_read(s: dict) -> str:
    if not s.get("have_telemetry"):
        return " ".join(["No telemetry_pulse in the DB yet; waiting for the recorder."] + debris_read(s.get("debris"))
                        + rfp_read(s.get("rfps")))
    parts = [f"tick {s['tick']}: cash ${s['cash']:,.0f} ({s['cash_change_per_tick']:+,.0f}/tick over "
             f"{s['window_ticks']} ticks), revenue {s['revenue_per_tick']:+,.0f}/tick, "
             f"{len(s['assemblies'])} assemblies, weather {s['home_weather']}"]
    if s["revenue_per_tick"] <= 0 and s["cash_change_per_tick"] < 0:
        parts.append(f"no income while spending: ~${-s['cash_change_per_tick'] * s['remaining_ticks'] / 1e6:.2f}M "
                     f"more by match end at this rate")
    m = s.get("market") or {}
    if "orbital_compute" in m:
        oc = m["orbital_compute"]
        parts.append(f"compute ${oc['price']:.0f} vs base ${oc['base_price']:.0f} "
                     f"(supply {oc['world_supply']}/{oc['demand_capacity']})")
    fee = s.get("snapshot_fees")
    if fee and fee["active"]:
        parts.append(f"snapshot-fee drain {fee['charges_per_16_ticks']:.1f} charges/16 ticks at "
                     f"~${fee['avg_charge_usd']:,.0f} = ${fee['drain_per_tick_usd']:,.0f}/tick "
                     f"(~${fee['projected_loss_to_end_usd']:,.0f} by match end)")
    parts.extend(debris_read(s.get("debris")))
    reach = s.get("reach")
    if reach and reach["unreachable_with_a_station"]:
        parts.append(f"{reach['vehicle']} cannot carry a station (>= {reach['min_station_t']} t) to: "
                     + ", ".join(reach["unreachable_with_a_station"]))
    parts.extend(rfp_read(s.get("rfps")))
    waiting = [d["id"] for d in s.get("our_directives") or [] if d["state"] == "needs_person"]
    if waiting:
        parts.append("our directives waiting on a person: " + ", ".join(f"directive-{i}" for i in waiting))
    return "; ".join(parts)


def debris_read(d: dict | None) -> list[str]:
    """Plain-language debris parts for the status line: unsafe shells, safe shells, our nodes at risk."""
    if not d:
        return []
    t = d["targets"]

    def fmt(nodes: list[str]) -> str:
        return ", ".join(f"{n} {t[n]['risk_pct']:.0f}%" for n in nodes)
    unsafe = d["unsafe_shells"]
    ok = [n for n in TARGET_SHELLS if t[n]["risk_pct"] is not None and n not in unsafe]
    out = [f"UNSAFE shells (collision risk >= {DO_NOT_SEND_PCT:.0f}%, do not send hardware): {fmt(unsafe)}"
           if unsafe else "no target shell at or above 50% collision risk"]
    if ok:
        out.append(f"shells below 50%: {fmt(ok)}")
    hot = [f"{n} {r['risk_pct']:.0f}% ({', '.join(map(str, r['assemblies'] + r['inbound']))})"
           for n, r in d["our_nodes"].items() if r["risk_pct"] is not None and r["risk_pct"] >= RISK_BANDS[0]]
    if hot:
        out.append("our hardware at debris risk: " + "; ".join(hot))
    if d.get("recent_impacts_on_our_assemblies"):
        out.append(f"{d['recent_impacts_on_our_assemblies']} recent impacts hit our assemblies")
    if d.get("stale"):
        out.append(f"(debris from catalog tick {d.get('catalog_tick')}, {d.get('age_s', 0):.0f} s old: stale)")
    return out


def triggers(s: dict, prev: dict | None) -> list[str]:
    """Reasons to ask Claude now rather than wait for the interval."""
    if not prev or not s.get("have_telemetry") or not prev.get("have_telemetry"):
        return []
    why = []
    pf = {f["flight_id"] for f in prev.get("recent_flights") or []}
    if any(f["flight_id"] not in pf for f in s.get("recent_flights") or []):
        why.append("new flight log")
    prev_r = {(r["tick"], r["summary"]) for r in prev.get("recent_receipts") or []}
    if any(not r["ok"] and (r["tick"], r["summary"]) not in prev_r for r in s.get("recent_receipts") or []):
        why.append("failed action receipt")
    if (prev.get("cash") or 0) - (s.get("cash") or 0) > 50_000:
        why.append("cash dropped by more than $50k")
    if len(s.get("assemblies") or []) != len(prev.get("assemblies") or []):
        why.append("assembly count changed")
    return why


# --------------------------------------------------------------------------- Claude
def have_credentials() -> bool:
    """API key, auth token, an `ant auth login` profile, or workload identity federation (the SDK's order)."""
    env = os.environ
    if env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_PROFILE"):
        return True
    if env.get("ANTHROPIC_FEDERATION_RULE_ID") and (env.get("ANTHROPIC_IDENTITY_TOKEN_FILE")
                                                    or env.get("ANTHROPIC_IDENTITY_TOKEN")):
        return True
    cfg = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "anthropic"
    return cfg.is_dir() and any(cfg.iterdir())


def di_configured() -> bool:
    """The organisers' Durable Intelligence proxy (free credits): all three vars come from `whoami`
    (`scripts/di_env.py` writes them)."""
    env = os.environ
    return bool(env.get("DI_ANTHROPIC_PROXY_URL") and env.get("DI_API_KEY") and env.get("DI_PROJECT"))


class _DIPathRewrite:
    """httpx transport wrapper: the SDK posts to `{base}/v1/messages`, the DI proxy serves `{base}/messages`
    (`{base}/v1/messages` 404s "Unknown proxy endpoint"). Strips the SDK's `/v1` after the proxy prefix."""

    def __init__(self, prefix: str, inner=None):
        import httpx2  # the anthropic SDK's HTTP stack (it rejects plain httpx objects)
        self.prefix = prefix.rstrip("/")
        self.inner = inner if inner is not None else httpx2.AsyncHTTPTransport()

    async def handle_async_request(self, request):
        path = request.url.path
        if path.startswith(self.prefix + "/v1/"):
            request.url = request.url.copy_with(path=self.prefix + path[len(self.prefix) + 3:])
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def make_di_client(transport=None):
    """AsyncAnthropic pointed at the DI proxy (key in x-api-key and Bearer, project in DI-Project).
    `transport` is the inner httpx2 transport (tests pass an httpx2.MockTransport)."""
    import anthropic
    import httpx2
    from urllib.parse import urlsplit
    env = os.environ
    url = env["DI_ANTHROPIC_PROXY_URL"].rstrip("/")
    http = anthropic.DefaultAsyncHttpxClient(transport=_DIPathRewrite(urlsplit(url).path, transport),
                                             timeout=httpx2.Timeout(300.0, connect=10.0))
    key = env["DI_API_KEY"]
    return anthropic.AsyncAnthropic(api_key=key, base_url=url,
                                    default_headers={"DI-Project": env["DI_PROJECT"], "x-api-key": key,
                                                     "Authorization": f"Bearer {key}"},
                                    http_client=http, timeout=300.0, max_retries=1)


def make_client():
    """AsyncAnthropic client, or None when no credentials are configured (deterministic-only mode).
    With the DI proxy configured it goes through the proxy, and `ask_claude` falls back once to the direct
    client (when we also have our own credentials) on a proxy 5xx or connection error."""
    import anthropic
    direct = anthropic.AsyncAnthropic(timeout=300.0, max_retries=2) if have_credentials() else None
    if not di_configured():
        return direct
    client = make_di_client()
    client._direct_fallback = direct
    return client


def _proxy_failed(e: Exception) -> bool:
    import anthropic
    if isinstance(e, anthropic.APIConnectionError):  # includes APITimeoutError
        return True
    return isinstance(e, anthropic.APIStatusError) and e.status_code >= 500


async def ask_claude(client, s: dict, model: str) -> dict:
    """One structured strategy read. Raises on API errors; returns {"refused": ...} on a full-chain refusal.
    A DI-proxy client that fails with a 5xx/connection error is retried once on its direct fallback client."""
    try:
        resp = await _create(client, s, model)
    except Exception as e:  # noqa: BLE001 - re-raised unless it is a proxy failure with a fallback
        direct = getattr(client, "_direct_fallback", None)
        if direct is None or not _proxy_failed(e):
            raise
        resp = await _create(direct, s, model)
    if resp.stop_reason == "refusal":
        cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
        return {"refused": cat or "unknown"}
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("strategy read hit max_tokens")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise RuntimeError(f"no text block (stop_reason {resp.stop_reason})")
    out = json.loads(text)
    out["_model"] = resp.model
    return out


async def _create(client, s: dict, model: str):
    return await client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": "Snapshot (JSON):\n" + json.dumps(s, default=str)}],
    )


# --------------------------------------------------------------------------- writes
def learn(conn) -> int:
    """Record new lessons from recorded outcomes (lessons.py). Never raises: a bad row must not break a step."""
    try:
        return lessons.record(conn, lessons.extract(conn))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"service": "strategist", "event": "lessons_error", "error": f"{type(e).__name__}: {e}"[:300]}),
              flush=True)
        return 0


def log_decision(conn, tick: int | None, kind: str, message: str, ref: str | None = None) -> None:
    conn.execute("INSERT INTO decisions (tick, actor, kind, ref, message) VALUES (?,?,?,?,?)",
                 (tick, ACTOR, kind, ref, message[:4000]))
    conn.commit()


def actions_key(actions: list[dict]) -> str:
    """Idempotency key from the actions themselves: the same proposal at a later tick is the same directive."""
    blob = json.dumps(actions, sort_keys=True, separators=(",", ":"))
    return "strategist:" + hashlib.sha256(blob.encode()).hexdigest()[:16]


def check_actions(actions, spec: dict | None) -> str | None:
    """Why these proposed actions may not become a directive, or None when they may."""
    if spec is None:
        return "no action schema loaded"
    if not isinstance(actions, list) or not 1 <= len(actions) <= dispatcher.MAX_ACTIONS:
        return "actions must be a non-empty list"
    for a in actions:
        if not isinstance(a, dict) or a.get("kind") not in PROPOSE_KINDS:
            return f"kind {a.get('kind') if isinstance(a, dict) else a!r} is not in PROPOSE_KINDS"
        errors = dispatcher.validate_action(a, spec)
        if errors:
            return "; ".join(errors)[:300]
    return None


def write_read(conn, tick: int | None, read: dict, propose: bool, spec: dict | None = None) -> int:
    """Log Claude's read; with `propose`, add pending directives for recommendations whose actions pass
    check_actions (others are logged as rejected proposals). Returns the number of directives written."""
    log_decision(conn, tick, "strategy", f"{read['summary']} | Biggest risk: {read['biggest_risk']}",
                 ref=read.get("_model"))
    n = 0
    for rec in read.get("recommendations", [])[:5]:
        cost = " (costs money: needs team approval)" if rec["costs_money"] else ""
        log_decision(conn, tick, "recommendation",
                     f"{rec['title']}{cost}: {rec['reasoning']} [est. NEV +${rec['expected_nev_gain_usd']:,.0f}]")
        if not propose:
            continue
        try:
            actions = json.loads(rec["actions_json"] or "[]")
        except json.JSONDecodeError:
            actions = None
        if actions == []:
            continue
        problem = check_actions(actions, spec)
        if problem:
            log_decision(conn, tick, "proposal_rejected", f"{rec['title']}: {problem}")
            continue
        key = actions_key(actions)
        cur = conn.execute("INSERT OR IGNORE INTO directives (source, title, reasoning, actions_json, idempotency_key, "
                           "status, created_tick) VALUES (?,?,?,?,?, 'pending', ?)",
                           (ACTOR, rec["title"], rec["reasoning"], json.dumps(actions), key, tick))
        n += cur.rowcount
    conn.commit()
    return n


def restore_last_llm(conn, now: float | None = None) -> float:
    """Wall-clock time of our last completed Claude read, from our own `strategy` / `llm_refused` decisions
    (`created_at` is UTC). A restart then keeps the read cadence instead of buying a fresh call: every redeploy
    restarts the supervisor, and on 12 Dec that was every few minutes. -inf when there is no earlier read."""
    try:
        row = conn.execute("SELECT MAX(created_at) FROM decisions WHERE actor=? AND kind IN ('strategy','llm_refused')",
                           (ACTOR,)).fetchone()
        if not row or not row[0]:
            return -math.inf
        at = float(calendar.timegm(time.strptime(str(row[0])[:19], "%Y-%m-%d %H:%M:%S")))
    except (sqlite3.Error, ValueError):
        return -math.inf
    return min(at, time.time() if now is None else now)  # a clock that went backwards must not block reads


def restore_alert_state(conn) -> tuple[dict | None, dict[str, int]]:
    """Last alert state from our own `alert` decisions (refs snapshot_fee:on:<usd per tick> / snapshot_fee:off
    and debris:<node>:<band>), so a restart does not repeat alerts."""
    fee, bands = None, {}
    try:
        rows = conn.execute("SELECT ref FROM decisions WHERE actor=? AND kind='alert' AND ref IS NOT NULL "
                            "ORDER BY id", (ACTOR,)).fetchall()
    except sqlite3.Error:
        return fee, bands
    for r in rows:
        part = str(r[0]).split(":")
        try:
            if part[0] == "snapshot_fee":
                fee = {"active": part[1] == "on", "drain": float(part[2]) if len(part) > 2 else 0.0}
            elif part[0] == "debris" and len(part) == 3:
                bands[part[1]] = int(part[2])
        except (IndexError, ValueError):
            continue
    return fee, bands


def restore_seen(conn) -> tuple[set[str], dict[int, str]]:
    """RFP ids already alerted (refs rfp:<id>) and the last outcome state logged per directive (refs
    directive:<id>:<state>), from our own decisions, so a restart does not repeat them."""
    rfps, states = set(), {}
    try:
        rows = conn.execute("SELECT ref FROM decisions WHERE actor=? AND kind IN ('alert', 'directive_outcome') "
                            "AND (ref LIKE 'rfp:%' OR ref LIKE 'directive:%') ORDER BY id", (ACTOR,)).fetchall()
    except sqlite3.Error:
        return rfps, states
    for r in rows:
        part = str(r[0]).split(":")
        if part[0] == "rfp" and len(part) == 2:
            rfps.add(part[1])
        elif part[0] == "directive" and len(part) == 3 and part[1].isdigit():
            states[int(part[1])] = part[2]
    return rfps, states


# --------------------------------------------------------------------------- loop
def _load_spec() -> dict | None:
    try:
        return dispatcher.load_spec()
    except (OSError, ValueError, KeyError):
        return None


async def fetch_macro(base_url: str) -> dict | None:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.get(f"{base_url}/v1/market/macro")
            r.raise_for_status()
            return r.json()
    except (httpx.HTTPError, ValueError):
        return None


async def fetch_catalog(base_url: str) -> dict | None:
    """Public /v1/catalog ($0, ~180 KB). None on any network or shape problem."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=30.0) as c:
            r = await c.get(f"{base_url}/v1/catalog")
            r.raise_for_status()
            data = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("nodes"), list) else None


async def fetch_rfps(base_url: str) -> dict | None:
    """Public /v1/rfps ($0, no token sent). None on any network or shape problem: never raises."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.get(f"{base_url}/v1/rfps")
            r.raise_for_status()
            data = r.json()
    except Exception:  # noqa: BLE001 - a network or decode failure must not stop the step
        return None
    return data if isinstance(data, dict) and isinstance(data.get("rfps"), list) else None


class Strategist:
    def __init__(self, conn, client=None, model: str = DEFAULT_MODEL, base_url: str = "",
                 llm_every_s: float = 600.0, propose: bool = False, samples_path: str | None = None,
                 min_gap_s: float = LLM_MIN_GAP_S, spec: dict | None = None):
        self.conn, self.client, self.model, self.base_url = conn, client, model, base_url
        self.llm_every_s, self.propose, self.samples_path = llm_every_s, propose, samples_path
        self.min_gap_s = min(min_gap_s, llm_every_s)
        self.spec = spec if spec is not None else (_load_spec() if propose else None)
        self.prev: dict | None = None
        self.last_llm = -float("inf")
        self.last_status = -float("inf")
        self.llm_down = False
        self.catalog: dict | None = None
        self.catalog_at = self.catalog_tried_at = -math.inf
        self.catalog_ok = True
        self.rfps: dict | None = None
        self.rfps_at = self.rfps_tried_at = -math.inf
        self.rfps_ok = True
        self.fee_state, self.debris_bands = restore_alert_state(conn)
        self.rfps_seen, self.directive_states = restore_seen(conn)

    async def refresh_rfps(self, now: float, rfps: dict | None = None) -> None:
        """Use a given RFP list, or fetch at most every RFPS_EVERY_S; on failure keep the last good one."""
        if rfps is None and self.base_url and now - self.rfps_tried_at >= RFPS_EVERY_S:
            self.rfps_tried_at = now
            rfps = await fetch_rfps(self.base_url)
            self.rfps_ok = rfps is not None
        if rfps is not None:
            self.rfps, self.rfps_at = rfps, now

    def rfps_meta(self, now: float) -> dict:
        age = now - self.rfps_at
        return {"age_s": round(age), "last_fetch_ok": self.rfps_ok,
                "stale": (not self.rfps_ok) or age > 2 * RFPS_EVERY_S}

    async def refresh_catalog(self, now: float, catalog: dict | None = None) -> None:
        """Use a given catalog, or fetch at most every CATALOG_EVERY_S; on failure keep the last good one."""
        if catalog is None and self.base_url and now - self.catalog_tried_at >= CATALOG_EVERY_S:
            self.catalog_tried_at = now
            catalog = await fetch_catalog(self.base_url)
            self.catalog_ok = catalog is not None
        if catalog is not None:
            self.catalog, self.catalog_at = catalog, now

    def catalog_meta(self, now: float) -> dict:
        age = now - self.catalog_at
        return {"age_s": round(age), "last_fetch_ok": self.catalog_ok,
                "stale": (not self.catalog_ok) or age > 2 * CATALOG_EVERY_S}

    def write_alerts(self, s: dict) -> list[str]:
        """Alert decisions for snapshot-fee and debris changes; returns trigger reasons for Claude."""
        tick = s.get("tick") if s.get("tick") is not None else (s.get("debris") or {}).get("catalog_tick")
        why = []
        msg, self.fee_state = fee_alert(s.get("snapshot_fees"), self.fee_state)
        if msg:
            st = self.fee_state
            log_decision(self.conn, tick, "alert", msg,
                         ref=f"snapshot_fee:on:{st['drain']:.2f}" if st["active"] else "snapshot_fee:off")
            why.append("snapshot-fee alert")
        if s.get("debris"):
            alerts, self.debris_bands = debris_alerts(s["debris"], self.debris_bands)
            for node, band, text in alerts:
                log_decision(self.conn, tick, "alert", text, ref=f"debris:{node}:{band}")
            if alerts:
                why.append("debris alert")
        new_rfps, self.rfps_seen = rfp_alerts(s.get("rfps"), self.rfps_seen)
        for rid, text in new_rfps:
            log_decision(self.conn, tick, "alert", text, ref=f"rfp:{rid}")
        if new_rfps:
            why.append("new RFP open for bids")
        outcomes, self.directive_states = directive_alerts(s.get("our_directives") or [], self.directive_states)
        for did, state, text in outcomes:
            log_decision(self.conn, tick, "directive_outcome", text, ref=f"directive:{did}:{state}")
        if outcomes:
            why.append("our directive changed status")
        return why

    async def step(self, now: float | None = None, macro: dict | None = None, catalog: dict | None = None,
                   rfps: dict | None = None) -> dict:
        now = time.time() if now is None else now
        if macro is None and self.base_url:
            macro = await fetch_macro(self.base_url)
        await self.refresh_catalog(now, catalog)
        await self.refresh_rfps(now, rfps)
        samples = market.record_macro_sample(self.samples_path, macro) if (macro and self.samples_path) else []
        await asyncio.to_thread(learn, self.conn)
        s = await asyncio.to_thread(situation, self.conn, macro, samples, self.catalog,
                                    self.catalog_meta(now) if self.catalog else None,
                                    self.rfps, self.rfps_meta(now) if self.rfps else None)
        if self.propose:
            s["proposable_actions"] = proposable_actions(self.spec)
        why = triggers(s, self.prev) + self.write_alerts(s)
        self.prev = s
        tick = s.get("tick")
        result = {"tick": tick, "triggers": why, "llm": False}
        due = now - self.last_llm >= self.llm_every_s
        gap_ok = now - self.last_llm >= self.min_gap_s
        if self.client is None or not s.get("have_telemetry") or not (due or (why and gap_ok)):
            if now - self.last_status >= self.llm_every_s:  # still leave a trace at the cadence, even with no client
                log_decision(self.conn, tick, "status", deterministic_read(s))
                self.last_status = now
            return result
        self.last_llm = self.last_status = now  # set before the call: an error after it never re-buys the call
        import anthropic
        try:
            read = await ask_claude(self.client, s, self.model)
        except (anthropic.APIError, RuntimeError, json.JSONDecodeError, KeyError) as e:
            if not self.llm_down:
                log_decision(self.conn, tick, "llm_unavailable", f"{type(e).__name__}: {str(e)[:300]}; "
                             f"falling back to: {deterministic_read(s)}")
            self.llm_down = True
            return result
        if self.llm_down:
            log_decision(self.conn, tick, "llm_recovered", "Claude reachable again")
        self.llm_down = False
        if "refused" in read:
            log_decision(self.conn, tick, "llm_refused", f"category {read['refused']}; {deterministic_read(s)}")
            return result
        result["llm"] = True
        result["directives"] = write_read(self.conn, tick, read, self.propose, self.spec)
        if why:
            log_decision(self.conn, tick, "trigger", ", ".join(why))
        return result


async def run() -> None:
    """Supervisor entrypoint: runs forever; never raises on API, network or empty-DB conditions."""
    _load_env()
    db = os.environ.get("DB_PATH", str(ROOT / "ground_segment.db"))
    while not Path(db).exists():
        await asyncio.sleep(5)
    conn = open_db(db)
    while not {"stream_packets", "decisions", "directives"} <= _tables(conn):
        await asyncio.sleep(5)
    st = Strategist(conn, make_client(), os.environ.get("AGENT_MODEL", DEFAULT_MODEL),
                    os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/"),
                    float(os.environ.get("STRATEGIST_LLM_EVERY_S", "600")),
                    os.environ.get("STRATEGIST_PROPOSE", "0") == "1",
                    str(Path(db).parent / "macro_samples.jsonl"),
                    float(os.environ.get("STRATEGIST_LLM_MIN_GAP_S", str(LLM_MIN_GAP_S))))
    st.last_llm = restore_last_llm(conn)  # a restart is not a reason to ask Claude again
    wait_s = max(0.0, st.llm_every_s - (time.time() - st.last_llm))
    log_decision(conn, None, "status", f"strategist started (model {st.model}, "
                 f"{'Claude on' if st.client else 'no Claude credentials: deterministic only'}, "
                 f"{'proposing directives' if st.propose else 'advisory only'}"
                 + (f", next scheduled Claude read in about {wait_s:.0f} s" if st.client and wait_s > 0 else "") + ")")
    interval = float(os.environ.get("STRATEGIST_INTERVAL_S", "60"))
    last_error = None
    while True:
        last_error = await run_step(st, last_error)
        await asyncio.sleep(interval)


async def run_step(st: "Strategist", last_error: str | None) -> str | None:
    """One loop step that never raises: a locked DB, a bad macro sample or any other bug is printed, logged to
    `decisions` once per distinct error, and retried next interval with the same Strategist (so `last_llm`
    survives and a failure after a Claude call does not buy another one). Returns the error text or None."""
    try:
        await st.step()
        return None
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - the supervisor would otherwise restart us forever
        err = f"{type(e).__name__}: {str(e)[:300]}"
        print(json.dumps({"service": "strategist", "event": "step_error", "error": err}), flush=True)
        if err != last_error:
            try:
                log_decision(st.conn, (st.prev or {}).get("tick"), "error", f"strategist step failed: {err}")
            except sqlite3.Error:
                pass
        return err


def _main() -> None:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m ground_segment.strategist")
    ap.add_argument("--once", action="store_true", help="one pass with an immediate Claude call, then print the log")
    ap.add_argument("--no-llm", action="store_true", help="deterministic read only (no Claude call)")
    a = ap.parse_args()
    if not a.once:
        asyncio.run(run())
        return
    _load_env()
    db = os.environ.get("DB_PATH", str(ROOT / "ground_segment.db"))
    conn = open_db(db)
    st = Strategist(conn, None if a.no_llm else make_client(), os.environ.get("AGENT_MODEL", DEFAULT_MODEL),
                    os.environ.get("SPACERACE_API_URL", "https://space-race.durableintel.com").rstrip("/"),
                    llm_every_s=0.0, samples_path=str(Path(db).parent / "macro_samples.jsonl"))
    before = conn.execute("SELECT COALESCE(MAX(id), 0) FROM decisions").fetchone()[0]
    print(json.dumps(asyncio.run(st.step())))
    for r in conn.execute("SELECT tick, kind, message FROM decisions WHERE id > ? ORDER BY id", (before,)):
        print(f"[{r['tick']}] {r['kind']}: {r['message']}")


if __name__ == "__main__":
    _main()
