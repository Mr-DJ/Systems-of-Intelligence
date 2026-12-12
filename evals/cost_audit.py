"""Cost audit: where did the money go, and did anything charge us that should not have?

Run: .venv/bin/python -m evals.cost_audit                 # audit the ground-segment DB (DB_PATH)
     .venv/bin/python -m evals.cost_audit --db other.db   # audit a copied DB
     .venv/bin/python -m evals.cost_audit --live          # audit the server's 32-tick window (free GETs only)

Totals spend by category from action_receipt summaries (amounts like "$108662" are parsed out of the text),
flight-stand fees from stand_runs, and credit interest from credit_debt growth in telemetry_pulse.
Flags:
  SNAPSHOT  any snapshot/state fee (always a bug: something is polling /v1/company/state or telemetry)
  CASH      a cash drop that revenue and receipts do not explain (possible snapshot fee)
  STAND     a stand run with no matching sim (flown source missing/changed, or no local sim for the phase)
  DOUBLE    identical paid actions/receipts within 5 ticks (possible double-send)
  CASHOUT   refusals for insufficient cash/funds

Live mode uses only GET /v1/company/stream and GET /v1/company/whoami (both $0).
It never calls /v1/company/state or /v1/company/telemetry, and it never sends actions.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DOUBLE_WINDOW_TICKS = 5
ORIGINATION_FEE = 0.02  # draw_credit origination fee (ACTIONS_REF 4.6)
CASH_DROP_ALERT_USD = 1000.0  # unexplained per-tick loss worth flagging (snapshots cost $2.5k-$25k)

# Money leaving the company (spend), money coming in, and credit principal moves (not spend).
SPEND = ("spot_buy", "build", "launch", "test_stand", "snapshot_fee", "credit_fee", "repair", "pad_relay_fee",
         "other_paid")
INCOME = ("spot_sell", "credit_draw")
PRINCIPAL = ("credit_repay",)

_RULES = (  # first match wins; patterns run on the lowercased summary
    ("snapshot_fee", r"snapshot|state fee|telemetry fee|full state|state read"),
    ("credit_draw", r"\bdrew\b|\bdraw|credit drawn"),
    ("credit_fee", r"interest|origination"),
    ("credit_repay", r"\brepa(id|y)"),
    ("test_stand", r"test.?stand|qualification|stand run|\bhitl\b"),
    ("repair", r"repair"),
    ("pad_relay_fee", r"pad fee|relay fee|peering fee|launch fee"),
    ("spot_buy", r"\bbought\b|\bbuy\b|purchas"),
    ("spot_sell", r"\bsold\b|\bsell\b"),
    ("launch", r"\blaunch"),
    ("build", r"\bbuilt\b|\bbuild|manufactur|fabricat|commission"),
)
_AMOUNT = re.compile(r"\$\s*(-?[\d,]+(?:\.\d+)?)\s*([kKmM])?(?!\s*[\d,.]*\s*/)")
_INSUFFICIENT = re.compile(r"insufficient (cash|funds)|not enough (cash|funds)", re.I)

PAID_KINDS = {"build_assembly", "build_earth_pad", "launch_transit", "draw_credit", "buy_depot_fuel",
              "commission_shipyard_build", "repair_assembly", "design_parametric_vehicle", "fire_mass_driver"}
SIM_FOR_PHASE = {"ascent": "sim_ascent.py", "landing": "sim_landing.py", "booster_landing": "sim_landing.py",
                 "descent": "sim_landing.py", "site": "sim_site.py", "autonomy": "sim_site.py"}


def parse_amount(summary: str) -> float | None:
    """First dollar amount in a summary that is not a unit price ("for $1330 ($133/t)" -> 1330.0)."""
    for m in _AMOUNT.finditer(summary or ""):
        v = float(m.group(1).replace(",", ""))
        mult = {"k": 1e3, "m": 1e6}.get((m.group(2) or "").lower(), 1.0)
        return v * mult
    return None


def classify(summary: str) -> tuple[str, float | None]:
    s = (summary or "").lower()
    amt = parse_amount(summary)
    for cat, pat in _RULES:
        if re.search(pat, s):
            return cat, amt
    return ("other_paid" if amt else "other"), amt


def is_paid_action(a: dict) -> bool:
    k = a.get("kind", "")
    if k == "spot_trade":
        return (a.get("delta_tonnes") or 0) > 0
    return k in PAID_KINDS or k.startswith("build_")


# ------------------------------------------------------------------ the audit (pure; tests call this)
def audit(receipts: list[dict], pulses: list[dict] | None = None, events: list[dict] | None = None,
          actions_sent: list[dict] | None = None, stand_runs: list[dict] | None = None,
          root: Path = ROOT) -> dict:
    """receipts: {tick, ok, summary}; pulses: telemetry_pulse data {tick, cash, credit_debt, *_revenue_usd};
    events: {tick, message}; actions_sent: {idempotency_key, tick, actions_json}; stand_runs: stand_runs rows."""
    pulses = sorted(pulses or [], key=lambda p: p["tick"])
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    flags: list[tuple[str, str]] = []
    unpriced: list[str] = []
    rcpt_ticks: dict[int, list] = {}

    def add(cat, amt):
        totals[cat] = totals.get(cat, 0.0) + (amt or 0.0)
        counts[cat] = counts.get(cat, 0) + 1

    for r in receipts:
        summary = r.get("summary") or ""
        cat, amt = classify(summary)
        if r.get("ok") in (0, False):
            if _INSUFFICIENT.search(summary):
                flags.append(("CASHOUT", f"tick {r.get('tick')}: refused for lack of cash: {summary[:120]}"))
            continue
        if cat == "snapshot_fee":
            flags.append(("SNAPSHOT", f"tick {r.get('tick')}: snapshot/state fee {_usd(amt)}: {summary[:120]}"))
        if cat in SPEND + INCOME + PRINCIPAL:
            add(cat, amt)
            rcpt_ticks.setdefault(int(r.get("tick") or 0), []).append((cat, amt or 0.0))
            if cat == "credit_draw":  # 2% origination fee: use the stated one, else estimate it
                m = re.search(r"fee[^$]*(\$\s*[\d,.]+\s*[kKmM]?)", summary, re.I)
                add("credit_fee", parse_amount(m.group(1)) if m else ORIGINATION_FEE * (amt or 0.0))
            if amt is None and cat in SPEND:
                unpriced.append(f"tick {r.get('tick')}: {summary[:100]}")

    for e in events or []:
        msg = e.get("message") or ""
        if re.search(_RULES[0][1], msg.lower()) and re.search(r"fee|charge|\$", msg.lower()):
            amt = parse_amount(msg)
            flags.append(("SNAPSHOT", f"tick {e.get('tick')}: event: {msg[:120]}"))
            add("snapshot_fee", amt)

    # Flight-stand fees come back over HTTP, not the stream: they live in stand_runs.
    for s in stand_runs or []:
        add("test_stand", s.get("fee_charged_usd") or 0.0)
        why = _stand_without_sim(s, root)
        if why:
            flags.append(("STAND", f"{s.get('run_id')} ({s.get('phase') or '?'} {s.get('program_id') or ''}): {why}"))

    # Credit interest: credit_debt growth between pulses with no draw/repay receipt in between.
    interest = 0.0
    for a, b in zip(pulses, pulses[1:]):
        if a.get("credit_debt") is None or b.get("credit_debt") is None:
            continue
        d = b["credit_debt"] - a["credit_debt"]
        moved = any(c in ("credit_draw", "credit_repay") for t in range(a["tick"] + 1, b["tick"] + 1)
                    for c, _ in rcpt_ticks.get(t, []))
        if d > 0 and not moved:
            interest += d
    if interest:
        totals["credit_fee"] = totals.get("credit_fee", 0.0) + interest

    # Cash reconciliation, per tick: cash change = revenue change + income - spend (+/- 1 tick receipt slack).
    stand_ticks = {int(s["tick"]) for s in stand_runs or [] if s.get("tick") is not None}
    unexplained = 0.0
    for a, b in zip(pulses, pulses[1:]):
        if b["tick"] - a["tick"] != 1 or a.get("cash") is None or b.get("cash") is None:
            continue
        resid = (b["cash"] - a["cash"]) - (_revenue(b) - _revenue(a))
        nearby = [x for t in (a["tick"], b["tick"], b["tick"] + 1) for x in rcpt_ticks.get(t, [])]
        nearby_stand = bool({a["tick"], b["tick"], b["tick"] + 1} & stand_ticks)
        if nearby or nearby_stand:
            continue
        unexplained += resid
        if resid < -CASH_DROP_ALERT_USD:
            flags.append(("CASH", f"tick {b['tick']}: cash fell {_usd(-resid)} with no receipt, stand run or "
                                  f"revenue to explain it (possible snapshot/state fee)"))

    flags += _double_sends(receipts, actions_sent or [])

    spend = sum(totals.get(c, 0.0) for c in SPEND)
    out = {"totals": totals, "counts": counts, "total_spend": spend, "interest_from_debt": interest,
           "unexplained_cash": unexplained, "unpriced": unpriced, "flags": flags,
           "tick_range": _tick_range(receipts, pulses)}
    if pulses:
        out["cash_start"], out["cash_end"] = pulses[0].get("cash"), pulses[-1].get("cash")
        out["debt_end"] = pulses[-1].get("credit_debt")
    return out


def _revenue(p: dict) -> float:
    return (p.get("beamed_power_revenue_usd") or 0.0) + (p.get("orbital_compute_revenue_usd") or 0.0)


def _tick_range(receipts, pulses):
    ticks = [int(r["tick"]) for r in receipts if r.get("tick") is not None] + [int(p["tick"]) for p in pulses]
    return (min(ticks), max(ticks)) if ticks else None


def _stand_without_sim(s: dict, root: Path) -> str | None:
    phase = (s.get("phase") or "").lower()
    sim = next((v for k, v in SIM_FOR_PHASE.items() if k in phase), None) if phase else None
    if phase and sim is None:
        return f"no local sim covers phase '{phase}'"
    path = s.get("source_path")
    if not path:
        return "no source_path recorded, so the flown program cannot be re-simmed"
    p = Path(path) if Path(path).is_absolute() else root / path
    if not p.exists():
        return f"flown source {path} is not in the repo"
    if s.get("source_sha256") and hashlib.sha256(p.read_bytes()).hexdigest() != s["source_sha256"]:
        return f"{path} changed since the stand run (the flown text was never simmed as-is)"
    if sim and not (root / "tools" / sim).exists():
        return f"tools/{sim} is missing"
    return None


def _double_sends(receipts: list[dict], actions_sent: list[dict]) -> list[tuple[str, str]]:
    flags = []
    seen: dict[str, int] = {}
    for r in sorted(receipts, key=lambda r: r.get("tick") or 0):
        if r.get("ok") in (0, False):
            continue
        cat, amt = classify(r.get("summary") or "")
        if cat not in SPEND or cat == "snapshot_fee":
            continue
        key = re.sub(r"\s+", " ", (r.get("summary") or "").strip().lower())
        t = int(r.get("tick") or 0)
        if key in seen and t - seen[key] <= DOUBLE_WINDOW_TICKS:
            flags.append(("DOUBLE", f"ticks {seen[key]}->{t}: identical paid receipt twice: {r['summary'][:100]}"))
        seen[key] = t
    seen_a: dict[str, tuple[int, str]] = {}
    rows = sorted(actions_sent, key=lambda r: (r.get("tick") or 0))
    for row in rows:
        try:
            actions = json.loads(row.get("actions_json") or "[]")
        except ValueError:
            continue
        t = int(row.get("tick") or 0)
        for a in actions if isinstance(actions, list) else []:
            if not isinstance(a, dict) or not is_paid_action(a):
                continue
            key = json.dumps(a, sort_keys=True)
            prev = seen_a.get(key)
            if prev and prev[1] != row.get("idempotency_key") and t - prev[0] <= DOUBLE_WINDOW_TICKS:
                flags.append(("DOUBLE", f"ticks {prev[0]}->{t}: same paid {a.get('kind')} sent under two keys "
                                        f"({prev[1]}, {row.get('idempotency_key')})"))
            seen_a[key] = (t, row.get("idempotency_key"))
    return flags


# ------------------------------------------------------------------ inputs
def load_db(path: str) -> dict:
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def rows(sql, table):
        return [dict(r) for r in conn.execute(sql)] if table in have else []

    receipts = rows("SELECT tick, ok, summary, created_id FROM action_receipts ORDER BY seq", "action_receipts")
    pulses, events = [], []
    if "stream_packets" in have:
        for kind, tick, payload in conn.execute(
                "SELECT kind, tick, payload_json FROM stream_packets WHERE kind IN ('telemetry_pulse','event') "
                "ORDER BY stream_epoch, seq"):
            d = json.loads(payload)
            d = d.get("data", d) if isinstance(d, dict) else {}
            d.setdefault("tick", tick)
            (pulses if kind == "telemetry_pulse" else events).append(d)
    out = {"receipts": receipts, "pulses": _dedupe_pulses(pulses), "events": events,
           "actions_sent": rows("SELECT idempotency_key, tick, actions_json FROM actions_sent", "actions_sent"),
           "stand_runs": rows("SELECT * FROM stand_runs", "stand_runs")}
    conn.close()
    return out


def _dedupe_pulses(pulses):
    by_tick = {}
    for p in pulses:
        by_tick[int(p["tick"])] = p
    return [by_tick[t] for t in sorted(by_tick)]


def load_live() -> dict:
    import httpx

    from ground_segment.ingestor import load_env
    load_env()
    api = os.environ["SPACERACE_API_URL"].rstrip("/")
    headers = {"Authorization": f"Bearer {os.environ['SPACERACE_API_TOKEN']}"}
    packets, after = [], 0
    with httpx.Client(headers=headers, timeout=20.0) as c:  # free GETs only
        for _ in range(20):
            r = c.get(f"{api}/v1/company/stream", params={"after_seq": after, "limit": 1000})
            r.raise_for_status()
            body = r.json()
            packets += body.get("packets", [])
            if not body.get("has_more") or not body.get("packets"):
                break
            after = body["packets"][-1]["seq"]
        who = c.get(f"{api}/v1/company/whoami")
        who.raise_for_status()
    receipts, pulses, events = [], [], []
    for p in packets:
        d = dict(p.get("data") or {})
        d.setdefault("tick", p.get("tick"))
        if p["kind"] == "action_receipt":
            receipts.append(d)
        elif p["kind"] == "telemetry_pulse":
            pulses.append(d)
        elif p["kind"] == "event":
            events.append(d)
    w = who.json()
    whoami = {k: w.get(k) for k in ("company_id", "tick", "cash_usd", "net_economic_value",
                                    "physical_off_earth_assets_value", "beamed_power_revenue_usd",
                                    "orbital_compute_revenue_usd")}
    return {"receipts": receipts, "pulses": _dedupe_pulses(pulses), "events": events, "whoami": whoami}


# ------------------------------------------------------------------ output
def _usd(v) -> str:
    return "$?" if v is None else f"${v:,.0f}"


def format_report(rep: dict, whoami: dict | None = None, source: str = "") -> str:
    lines = [f"cost audit ({source})" + (f"  ticks {rep['tick_range'][0]}-{rep['tick_range'][1]}"
                                         if rep.get("tick_range") else "  (no data)")]
    if whoami:
        lines.append(f"  whoami tick {whoami.get('tick')}: cash {_usd(whoami.get('cash_usd'))}  "
                     f"NEV {_usd(whoami.get('net_economic_value'))}  "
                     f"off-Earth assets {_usd(whoami.get('physical_off_earth_assets_value'))}  "
                     f"beamed rev {_usd(whoami.get('beamed_power_revenue_usd'))}  "
                     f"compute rev {_usd(whoami.get('orbital_compute_revenue_usd'))}")
    if rep.get("cash_start") is not None:
        lines.append(f"  cash {_usd(rep['cash_start'])} -> {_usd(rep['cash_end'])}   "
                     f"credit debt {_usd(rep.get('debt_end'))}")
    lines.append(f"  {'category':<16}{'n':>5}{'amount':>16}")
    for group, cats in (("spend", SPEND), ("income", INCOME), ("principal", PRINCIPAL)):
        for c in cats:
            if c in rep["totals"] or c in rep["counts"]:
                lines.append(f"  {c:<16}{rep['counts'].get(c, 0):>5}{_usd(rep['totals'].get(c, 0.0)):>16}"
                             + ("   (incl. interest from debt growth)" if c == "credit_fee"
                                and rep["interest_from_debt"] else "")
                             + ("" if group == "spend" else f"   [{group}]"))
    lines.append(f"  {'TOTAL SPEND':<16}{'':>5}{_usd(rep['total_spend']):>16}")
    lines.append(f"  unexplained cash change on quiet ticks: {_usd(rep['unexplained_cash'])}")
    if rep["unpriced"]:
        lines.append(f"  {len(rep['unpriced'])} paid receipt(s) carried no $ amount, e.g. {rep['unpriced'][0]}")
    if rep["flags"]:
        lines.append(f"FLAGS ({len(rep['flags'])}):")
        lines += [f"  [{k}] {msg}" for k, msg in rep["flags"]]
    else:
        lines.append("FLAGS: none")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", help="SQLite path (default: DB_PATH or ground_segment.db)")
    ap.add_argument("--live", action="store_true", help="audit the server's free 32-tick stream window + whoami")
    a = ap.parse_args(argv)
    if a.live:
        data = load_live()
        rep = audit(data["receipts"], data["pulses"], data["events"])
        print(format_report(rep, data["whoami"], "live stream window"))
    else:
        from ground_segment.ingestor import load_env
        load_env()
        path = a.db or os.environ.get("DB_PATH") or str(ROOT / "ground_segment.db")
        data = load_db(path)
        rep = audit(data["receipts"], data["pulses"], data["events"], data["actions_sent"], data["stand_runs"])
        print(format_report(rep, source=f"db {path}"))
    return 1 if any(k in ("SNAPSHOT", "DOUBLE") for k, _ in rep["flags"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
