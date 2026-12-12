"""Strategist (Dev 4): reads our DB and the free public market, asks Claude for a strategy read, and writes it
to the `decisions` log for the team and the judges. It never sends game actions.

    .venv/bin/python -m ground_segment.strategist --once     # one pass, prints what it wrote
    (the supervisor starts `run()` automatically)

Every STRATEGIST_INTERVAL_S (default 60 s) it builds a situation from the latest `telemetry_pulse`, recent
action receipts / flights and `/v1/market/macro` ($0, public), plus the market.py forecasts. It asks Claude
(`AGENT_MODEL`, default claude-fable-5-2) at most every STRATEGIST_LLM_EVERY_S (default 600 s), or sooner when
something happens (a new flight log, a failed receipt, a cash drop). The deterministic summary is logged even
when Claude is unavailable, so the service survives API outages and a missing ANTHROPIC_API_KEY.

Directives: by default the strategist only advises (decisions rows). With STRATEGIST_PROPOSE=1 it also writes
`directives` rows with status 'pending' for the daemon's governor; it never sets any other status.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from . import market

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "claude-fable-5-2"
ACTOR = "strategist"

SYSTEM_PROMPT = """You are the strategy officer of "our company" in Space Race, a live economic simulation of a \
space company (10,080 ticks; score = Net Economic Value, NEV = cash + 1.10x active off-Earth assets + fleets, kits \
and pads - debt). You get a snapshot of our company, the public market and our own models' forecasts.

Give a short, concrete strategy read for the team: what is happening to our money and why, the biggest risk, and \
the next few moves ranked by expected NEV gain. Use the numbers you are given and say when something is an \
estimate. The team has decided not to spend money or launch until the cause of earlier vehicle losses is fixed; \
respect that, and mark any move that costs money as needing team approval. Never invent action fields: if you \
propose game actions, use only the action kinds named in the snapshot, or leave actions empty."""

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
    conn = sqlite3.connect(path, timeout=10)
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


def situation(conn, macro: dict | None, samples: list[dict] | None = None) -> dict:
    """Deterministic snapshot: cash trend, revenue counters, assemblies, recent receipts/flights, market."""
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
    t = _tables(conn)
    if "action_receipts" in t:
        s["recent_receipts"] = [dict(tick=r["tick"], ok=r["ok"], summary=(r["summary"] or "")[:200]) for r in
                                conn.execute("SELECT tick, ok, summary FROM action_receipts ORDER BY seq DESC LIMIT 8")]
    if "flight_logs" in t:
        s["recent_flights"] = [dict(r) for r in conn.execute(
            "SELECT flight_id, tick, phase, outcome, substr(diagnostic,1,200) AS diagnostic FROM flight_logs "
            "ORDER BY tick DESC LIMIT 5")]
    if macro:
        sectors = market.sectors_of(macro)
        s["market"] = {k: {"world_supply": round(v["tick_world_supply"], 1), "demand_capacity": round(v["demand_capacity"], 1),
                           "price": round(v["clearing_price_usd"], 2), "base_price": v["base_price_usd"]}
                       for k, v in sectors.items()}
        tick = int(macro.get("tick") or s.get("tick") or 0)
        fc = {}
        for sector, out, label in (("orbital_compute", market.compute_cluster_pflops(25_000, 300, 0.65), "compute_cluster_leo"),
                                   ("beamed_energy", market.transmitter_mwh("sso_polar"), "transmitter_sso")):
            v = sectors[sector]
            slope = market.supply_slope_per_tick([(r["tick"], r["supply"][sector]) for r in samples or []])
            f = market.revenue_forecast(sector, out, tick, v["tick_world_supply"], v["demand_capacity"], slope,
                                        base=v["base_price_usd"])
            fc[label] = {"revenue_to_end_usd": round(f["revenue_usd"]), "price_at_end": round(f["price_at_end"], 2),
                         "rival_supply_growth_per_tick": round(slope, 4)}
        s["forecasts"] = fc
    return s


def deterministic_read(s: dict) -> str:
    if not s.get("have_telemetry"):
        return "No telemetry_pulse in the DB yet; waiting for the recorder."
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
    return "; ".join(parts)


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
def make_client():
    """AsyncAnthropic client, or None when no credentials are configured (deterministic-only mode)."""
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return None
    import anthropic
    return anthropic.AsyncAnthropic(timeout=300.0, max_retries=2)


async def ask_claude(client, s: dict, model: str) -> dict:
    """One structured strategy read. Raises on API errors; returns {"refused": ...} on a full-chain refusal."""
    resp = await client.beta.messages.create(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": "Snapshot (JSON):\n" + json.dumps(s, default=str)}],
    )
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


# --------------------------------------------------------------------------- writes
def log_decision(conn, tick: int | None, kind: str, message: str, ref: str | None = None) -> None:
    conn.execute("INSERT INTO decisions (tick, actor, kind, ref, message) VALUES (?,?,?,?,?)",
                 (tick, ACTOR, kind, ref, message[:4000]))
    conn.commit()


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "rec"


def write_read(conn, tick: int | None, read: dict, propose: bool) -> int:
    """Log Claude's read; with `propose`, add pending directives for recommendations that carry valid actions.
    Returns the number of directives written."""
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
            continue
        if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) and "kind" in a for a in actions):
            continue
        key = f"strategist:{_slug(rec['title'])}:{tick}"
        cur = conn.execute("INSERT OR IGNORE INTO directives (source, title, reasoning, actions_json, idempotency_key, "
                           "status, created_tick) VALUES (?,?,?,?,?, 'pending', ?)",
                           (ACTOR, rec["title"], rec["reasoning"], json.dumps(actions), key, tick))
        n += cur.rowcount
    conn.commit()
    return n


# --------------------------------------------------------------------------- loop
async def fetch_macro(base_url: str) -> dict | None:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=20.0) as c:
            r = await c.get(f"{base_url}/v1/market/macro")
            r.raise_for_status()
            return r.json()
    except (httpx.HTTPError, ValueError):
        return None


class Strategist:
    def __init__(self, conn, client=None, model: str = DEFAULT_MODEL, base_url: str = "",
                 llm_every_s: float = 600.0, propose: bool = False, samples_path: str | None = None):
        self.conn, self.client, self.model, self.base_url = conn, client, model, base_url
        self.llm_every_s, self.propose, self.samples_path = llm_every_s, propose, samples_path
        self.prev: dict | None = None
        self.last_llm = 0.0
        self.llm_down = False

    async def step(self, now: float | None = None, macro: dict | None = None) -> dict:
        now = time.time() if now is None else now
        if macro is None and self.base_url:
            macro = await fetch_macro(self.base_url)
        samples = market.record_macro_sample(self.samples_path, macro) if (macro and self.samples_path) else []
        s = situation(self.conn, macro, samples)
        why = triggers(s, self.prev)
        self.prev = s
        tick = s.get("tick")
        result = {"tick": tick, "triggers": why, "llm": False}
        due = now - self.last_llm >= self.llm_every_s
        if self.client is None or not s.get("have_telemetry") or not (due or why):
            if due:  # still leave a trace at the LLM cadence, even with no client
                log_decision(self.conn, tick, "status", deterministic_read(s))
                self.last_llm = now
            return result
        self.last_llm = now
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
        result["directives"] = write_read(self.conn, tick, read, self.propose)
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
                    str(Path(db).parent / "macro_samples.jsonl"))
    log_decision(conn, None, "status", f"strategist started (model {st.model}, "
                 f"{'Claude on' if st.client else 'no Claude credentials: deterministic only'}, "
                 f"{'proposing directives' if st.propose else 'advisory only'})")
    interval = float(os.environ.get("STRATEGIST_INTERVAL_S", "60"))
    while True:
        try:
            await st.step()
        except sqlite3.Error as e:  # DB briefly locked or busy: try again next interval
            print(json.dumps({"service": "strategist", "event": "db_error", "error": repr(e)[:200]}), flush=True)
        await asyncio.sleep(interval)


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
