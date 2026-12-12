"""Autonomous GEO campaign: build a rocket and packed satellite kits at a spaceport, fuel, launch to a LEO
stopover, probe the onward GEO departure every tick, deploy the satellites at GEO, bind their site program,
scrap the stage. Generalises the scripts that flew the real missions on 2026-12-12 (SPACE_RACE_NOTES §14).

  python -m ground_segment.geo_campaign run      # the loop (the supervisor also starts it as a service)
  python -m ground_segment.geo_campaign status   # print the saved state

It does NOTHING unless GEO_CAMPAIGN_ARMED=1: unarmed, `run()` logs "unarmed" and idles forever.

Environment (all optional):
  GEO_CAMPAIGN_ARMED               "0"        "1" lets it spend money; anything else idles
  GEO_CAMPAIGN_ROCKET_BP           bp-42842   rocket blueprint (Heavy-3S-22)
  GEO_CAMPAIGN_KIT_BP              bp-41578   satellite blueprint, built packed (one kit per satellite)
  GEO_CAMPAIGN_KITS_PER_MISSION    1          new kits built per mission (0 = only pick up stranded kits)
  GEO_CAMPAIGN_FUEL_JSON           {"lox": 866.9, "lch4": 143.0, "lh2": 60.06}  tonnes loaded per mission
  GEO_CAMPAIGN_SPACEPORT           earth_alcantara
  GEO_CAMPAIGN_AZIMUTH             90         launch azimuth, degrees
  GEO_CAMPAIGN_STOPOVER            leo_equatorial
  GEO_CAMPAIGN_DESTINATION         geo_ring
  GEO_CAMPAIGN_MISSION_BUDGET_USD  950000     cash (above the reserve) needed before a mission is started
  GEO_CAMPAIGN_CASH_RESERVE_USD    20000
  GEO_CAMPAIGN_MAX_CREDIT_USD      0          > 0: may draw credit up to this total debt to reach the budget
  GEO_CAMPAIGN_LAST_START_TICK     9000       never START a mission (build) after this tick (the payback gate decides earlier)
  GEO_CAMPAIGN_MAX_MISSIONS        12         missions started by this campaign, in total (payback, risk and price gates still apply)
  GEO_CAMPAIGN_FIRST_MISSION_NO    5          used in labels (GC5-R, GC5-K1, GC5-S1) and keys (geoc5:build:0)
  GEO_CAMPAIGN_ASCENT_PROGRAM      gnc-47501  bound to the rocket, phase ascent (ascent_h3h_v2, 182 km perigee target)
  GEO_CAMPAIGN_KEEPALIVE_PROGRAM   edge-43311 step_site bound to the rocket before launch (debris at LEO)
  GEO_CAMPAIGN_SATELLITE_PROGRAM   edge-45218 step_site bound to every deployed satellite (site_power_beam_v4)
  GEO_CAMPAIGN_MAX_PROBE_ROUNDS    6          probe rounds per kit count before one kit is left at the stopover
  GEO_CAMPAIGN_PICKUP_STRANDED     1          carry kits stranded at the stopover by earlier missions to GEO
Repair spares (off-Earth robotic repair needs 0.78 t structural_parts + 0.15 t avionics at the node):
  GEO_CAMPAIGN_CARGO_AVIONICS_T    2.0        avionics bought at the pad and flown to the destination as
                                              launch_transit `cargo` (0 = off). Optional: a refused buy, a lack
                                              of cash or a launch/probe shortfall drops the cargo, never the launch
  GEO_CAMPAIGN_CARGO_MISSIONS      2          missions (in this state file) that carry spares, at most
  GEO_CAMPAIGN_CARGO_AVIONICS_MIN_GEO_T 4.0   no more spares once telemetry shows this much avionics at the
                                              destination (unknown inventory: only CARGO_MISSIONS applies)
Risk gate, checked before a mission is STARTED (never mid-mission); it fails closed when market data is stale:
  GEO_CAMPAIGN_MIN_PRICE_USD       150        beamed_energy clearing price ($/MWh) below which no mission starts (0 = off)
  GEO_CAMPAIGN_MAX_RISK_PCT        40         destination collision_risk_pct above which no mission starts (100 = off)
  GEO_CAMPAIGN_MAX_PRICE_DROP_PCT  30         no start while the price is this far below its recent peak (0 = off)
  GEO_CAMPAIGN_MIN_PAYBACK_RATIO   1.5        expected revenue to SCORE_TICK / mission budget must reach this (0 = off)
  GEO_CAMPAIGN_SAT_MWH_PER_TICK    3.4        energy one satellite sells per tick at the destination (measured at GEO)
  GEO_CAMPAIGN_SCORE_TICK          7926       tick at which the match is scored
  GEO_CAMPAIGN_REPAY_WHEN_DONE     1          once no further mission can pay back (payback gate, or past
                                              LAST_START_TICK), repay credit from cash above the reserve
  GEO_CAMPAIGN_REPAY_MIN_USD       100000     smallest repayment posted (or the whole remaining debt)
  GEO_CAMPAIGN_REPAIR_BELOW        0.9        between missions, repair_assembly every craft at the destination whose
                                              health is below this (needs a shipyard and parts there; 0 = off)
  GEO_CAMPAIGN_REPAIR_EVERY_TICKS  60         ticks between repair sweeps
  GEO_CAMPAIGN_CANDIDATES_JSON     the 14 [mode, tof_hours] pairs that worked on 2026-12-12
  GEO_CAMPAIGN_STATE_PATH          /data/geo_campaign_state.json

Design: a PURE decision core (`next_actions`, `apply_results`, `recover`) on a JSON state, and a thin async
`Runner` that talks to the server. Restart safety:
  * the state is written atomically (temp file + rename) after every step, and the batch about to be posted
    is saved as `pending` BEFORE the POST (an outbox);
  * idempotency keys are `geoc<no>:<step>:<attempt>`; the attempt counter only moves after a result that is
    known to be a refusal (or, for free steps, an unknown one), so a re-post after a crash is deduplicated;
  * results come from GET /v1/company/events (16-tick catch-up). If they are lost (the service was down too
    long), the batch is re-posted under the same key: `deduplicated: true` means it already ran, and the
    outcome is recovered from compact telemetry by the mission's unique labels;
  * a paid step is never repeated under a new key unless its result was a refusal. Launch shortfalls are
    topped up by exactly what the server says is missing (+1 t).
Steps per mission: build, fuel, spares (optional avionics buy), bind, launch, probe, deploy, finalize.
Missions: PLANNED -> BUILT -> FUELED -> LAUNCHED -> AT_STOPOVER -> DEPARTED -> DEPLOYED -> DONE, or FAILED
with a reason. Two FAILED missions in a row halt the campaign. One mission is active at a time.

Rate limits: whoami once a loop (~1 s), events only while a batch waits for results, compact telemetry at
most once per 10 ticks (it is metered beyond 2 per 16 ticks) and only to recover ids or confirm a position.
Every log line is one JSON object on stdout.
"""
from __future__ import annotations

import asyncio
import copy
import json
import math
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from ground_segment import dispatcher

PHASES = ("PLANNED", "BUILT", "FUELED", "LAUNCHED", "AT_STOPOVER", "DEPARTED", "DEPLOYED", "DONE", "FAILED")
TERMINAL = ("DONE", "FAILED")
DEFAULT_FUEL = {"lox": 866.9, "lch4": 143.0, "lh2": 60.06}
DEFAULT_CANDIDATES = (("hohmann", 5.26), ("lambert", 5.26), ("lambert", 5.0), ("lambert", 5.6), ("lambert", 6.0),
                      ("lambert", 4.6), ("lambert", 6.5), ("lambert", 7.2), ("lambert", 8.0), ("lambert", 4.2),
                      ("lambert", 10.0), ("low_energy", 5.26), ("low_energy", 12.0), ("fast_burn", 4.0))
RESULT_TIMEOUT_TICKS = 12     # results normally arrive 1 tick after the post; the events feed keeps 16 ticks
TELEMETRY_MIN_GAP_TICKS = 10  # compact telemetry is metered beyond 2 per 16 ticks
TELEMETRY_FRESH_TICKS = 20    # telemetry this young is good enough for inventories / adoption
MAX_SCRUBS = 400              # weather holds before a launch is given up (~17 min)
MAX_TOPUPS = 4
MAX_FREE_RETRIES = 8          # bind / deploy / finalize retries (free actions)
MAX_CREDIT_ATTEMPTS = 3
SPOT_SPARE_T = 0.5
AVIONICS_EST_USD_PER_T = 36_000.0  # catalog base price 24,000 $/t, +50% for spot slippage; cash gate only
TOPUP_EXTRA_T = 1.0
UNARMED_LOG_EVERY_S = 600.0

_NEED = re.compile(r"insufficient\s+(\w+)\s+at\s+'?([\w\-]+)'?\s*:\s*need\s+([0-9.]+)\s*t", re.IGNORECASE)
_HEALTH = re.compile(r"health too low", re.IGNORECASE)
_SCRUB = re.compile(r"\bscrub|weather|hold(s|ing)? on (the )?pad", re.IGNORECASE)
_ETA = re.compile(r"ETA\s*T\s*(\d+)", re.IGNORECASE)
_FUEL_REM = re.compile(r"fuel rem\w*\s+([0-9.]+)\s*t", re.IGNORECASE)


# ---------------------------------------------------------------- config

@dataclass
class Config:
    armed: bool = False
    rocket_bp: str = "bp-42842"
    kit_bp: str = "bp-41578"
    kits_per_mission: int = 1
    fuel: dict = field(default_factory=lambda: dict(DEFAULT_FUEL))
    spaceport: str = "earth_alcantara"
    azimuth: float = 90.0
    stopover: str = "leo_equatorial"
    destination: str = "geo_ring"
    mission_budget_usd: float = 950_000.0
    cash_reserve_usd: float = 20_000.0
    max_credit_usd: float = 0.0
    last_start_tick: int = 9000  # aggressive: the MIN_PAYBACK_RATIO gate stops late missions
    max_missions: int = 12  # aggressive: each GEO pair clears 1.5x its budget or is not started
    first_mission_no: int = 5
    ascent_program: str = "gnc-47501"  # ascent_h3h_v2 (3325baa): live perigees were 145-157 km on gnc-39926
    keepalive_program: str = "edge-43311"
    satellite_program: str = "edge-45218"  # site_power_beam_v4: SEU scrub, storm shed, cold soak (#120)
    max_probe_rounds_full: int = 6
    pickup_stranded: bool = True
    cargo_avionics_t: float = 2.0     # repair spares flown to the destination (0 = off)
    cargo_missions: int = 2           # missions that carry spares, at most
    cargo_avionics_min_geo_t: float = 4.0  # stop once the destination is known to hold this much avionics
    min_price_usd: float = 0.0        # the dataclass defaults leave the gate off; from_env turns it on
    max_risk_pct: float = 100.0
    max_price_drop_pct: float = 0.0
    min_payback_ratio: float = 0.0
    sat_mwh_per_tick: float = 3.4
    score_tick: int = 7926
    repay_when_done: bool = False     # from_env turns it on
    repay_min_usd: float = 100_000.0
    repair_below: float = 0.0         # from_env turns it on
    repair_every_ticks: int = 60
    candidates: tuple = DEFAULT_CANDIDATES
    state_path: str = "/data/geo_campaign_state.json"
    loop_s: float = 1.0

    @classmethod
    def from_env(cls, env=None) -> "Config":
        env = os.environ if env is None else env

        def get(name, default, conv=str):
            raw = env.get(f"GEO_CAMPAIGN_{name}")
            if raw is None or str(raw).strip() == "":
                return default
            return conv(str(raw).strip())

        fuel = get("FUEL_JSON", dict(DEFAULT_FUEL), json.loads)
        if not isinstance(fuel, dict) or not fuel or any(k not in ("lox", "lch4", "lh2", "rp1") or
                                                         not isinstance(v, (int, float)) or v < 0
                                                         for k, v in fuel.items()):
            raise ValueError(f"GEO_CAMPAIGN_FUEL_JSON must map lox/lch4/lh2/rp1 to tonnes >= 0, got {fuel!r}")
        cands = get("CANDIDATES_JSON", DEFAULT_CANDIDATES, json.loads)
        cands = tuple((str(m), float(t)) for m, t in cands)
        if not cands:
            raise ValueError("GEO_CAMPAIGN_CANDIDATES_JSON is empty")
        cfg = cls(
            armed=get("ARMED", "0") == "1",
            rocket_bp=get("ROCKET_BP", cls.rocket_bp), kit_bp=get("KIT_BP", cls.kit_bp),
            kits_per_mission=get("KITS_PER_MISSION", cls.kits_per_mission, int),
            fuel={k: float(v) for k, v in fuel.items()},
            spaceport=get("SPACEPORT", cls.spaceport), azimuth=get("AZIMUTH", cls.azimuth, float),
            stopover=get("STOPOVER", cls.stopover), destination=get("DESTINATION", cls.destination),
            mission_budget_usd=get("MISSION_BUDGET_USD", cls.mission_budget_usd, float),
            cash_reserve_usd=get("CASH_RESERVE_USD", cls.cash_reserve_usd, float),
            max_credit_usd=get("MAX_CREDIT_USD", cls.max_credit_usd, float),
            last_start_tick=get("LAST_START_TICK", cls.last_start_tick, int),
            max_missions=get("MAX_MISSIONS", cls.max_missions, int),
            first_mission_no=get("FIRST_MISSION_NO", cls.first_mission_no, int),
            ascent_program=get("ASCENT_PROGRAM", cls.ascent_program),
            keepalive_program=get("KEEPALIVE_PROGRAM", cls.keepalive_program),
            satellite_program=get("SATELLITE_PROGRAM", cls.satellite_program),
            max_probe_rounds_full=get("MAX_PROBE_ROUNDS", cls.max_probe_rounds_full, int),
            pickup_stranded=get("PICKUP_STRANDED", "1") == "1",
            cargo_avionics_t=get("CARGO_AVIONICS_T", cls.cargo_avionics_t, float),
            cargo_missions=get("CARGO_MISSIONS", cls.cargo_missions, int),
            cargo_avionics_min_geo_t=get("CARGO_AVIONICS_MIN_GEO_T", cls.cargo_avionics_min_geo_t, float),
            min_price_usd=get("MIN_PRICE_USD", 150.0, float), max_risk_pct=get("MAX_RISK_PCT", 40.0, float),
            max_price_drop_pct=get("MAX_PRICE_DROP_PCT", 30.0, float),
            min_payback_ratio=get("MIN_PAYBACK_RATIO", 1.5, float),
            sat_mwh_per_tick=get("SAT_MWH_PER_TICK", cls.sat_mwh_per_tick, float),
            score_tick=get("SCORE_TICK", cls.score_tick, int),
            repay_when_done=get("REPAY_WHEN_DONE", "1") == "1",
            repay_min_usd=get("REPAY_MIN_USD", cls.repay_min_usd, float),
            repair_below=get("REPAIR_BELOW", 0.9, float),
            repair_every_ticks=get("REPAIR_EVERY_TICKS", cls.repair_every_ticks, int),
            candidates=cands,
            state_path=get("STATE_PATH", cls.state_path),
        )
        if cfg.kits_per_mission < 0 or cfg.max_missions < 0 or cfg.max_probe_rounds_full < 1:
            raise ValueError("KITS_PER_MISSION/MAX_MISSIONS must be >= 0 and MAX_PROBE_ROUNDS >= 1")
        if cfg.cargo_avionics_t < 0 or cfg.cargo_avionics_t > dispatcher.MAX_SPOT_TRADE_T or cfg.cargo_missions < 0:
            raise ValueError("CARGO_AVIONICS_T must be in [0, 500] t and CARGO_MISSIONS >= 0")
        return cfg


# ---------------------------------------------------------------- state

def new_state() -> dict:
    return {"version": 1, "missions": [], "pending": None, "last_result_tick": -1, "last_telemetry_tick": -10**9,
            "consecutive_failed": 0, "halted": None, "credit_drawn_usd": 0.0, "stranded": []}


def load_state(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        return new_state()
    state = json.loads(p.read_text())
    return {**new_state(), **state}


def save_state(state: dict, path: str) -> None:
    """Atomic: temp file in the same directory, fsync, rename."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({k: v for k, v in state.items() if not k.startswith("_")}, indent=1, sort_keys=True)
    fd, tmp = tempfile.mkstemp(prefix=".geo_campaign.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _emit(state: dict, event: str, **kw) -> None:
    state.setdefault("_events", []).append({"service": "geo_campaign", "event": event, **kw})


def active_mission(state: dict) -> dict | None:
    for m in state["missions"]:
        if m["phase"] not in TERMINAL:
            return m
    return None


def _mission(state: dict, no: int) -> dict:
    return next(m for m in state["missions"] if m["no"] == no)


def _new_mission(no: int, cfg: Config) -> dict:
    return {"no": no, "phase": "PLANNED", "started": False, "attempts": {}, "rocket_label": f"GC{no}-R",
            "kit_labels": [f"GC{no}-K{i}" for i in range(1, cfg.kits_per_mission + 1)], "rocket_id": None,
            "kit_ids": {}, "carry": [], "picked_up": [], "bound": False, "topup": None, "topups": 0, "scrubs": 0,
            "launch_tick": None, "arrive_tick": None, "eta_tick": None, "wait_since": None, "rounds_at_count": 0,
            "sats": {}, "sat_bound": [], "deployed_kits": [], "need_sat_ids": False, "build_tick": None,
            "deploy_tick": None, "spares_done": False, "cargo_t": 0.0, "stopover": cfg.stopover, "scrapped": False, "fail_reason": None, "warnings": [], "history": []}


def _key(m: dict, step: str) -> str:
    return dispatcher.idempotency_key(f"geoc{m['no']}", step, int(m["attempts"].get(step, 0)))


def _bump(m: dict, step: str) -> None:
    m["attempts"][step] = int(m["attempts"].get(step, 0)) + 1


def _phase(state: dict, m: dict, phase: str, tick: int, **why) -> None:
    old = m["phase"]
    m["phase"] = phase
    m["history"].append([tick, phase])
    _emit(state, "phase", mission=m["no"], **{"from": old, "to": phase, "tick": tick}, **why)
    if phase == "FAILED":
        m["fail_reason"] = why.get("reason")
        if old == "AT_STOPOVER":  # the kits sit packed at the node with the stage; a later mission can collect them
            for kit in m.get("carry") or []:
                state["stranded"].append({"kit_id": kit, "node_id": m.get("stopover"), "from_mission": m["no"],
                                          "tick": tick})
            m["carry"] = []
        state["consecutive_failed"] = state.get("consecutive_failed", 0) + 1
        _emit(state, "MISSION_FAILED", level="CRITICAL", mission=m["no"], reason=m["fail_reason"],
              rocket_id=m.get("rocket_id"), kit_ids=m.get("kit_ids"), tick=tick)
        if state["consecutive_failed"] >= 2:
            state["halted"] = f"two consecutive failed missions (last: GC{m['no']}: {m['fail_reason']})"
            _emit(state, "CAMPAIGN_HALTED", level="CRITICAL", reason=state["halted"], tick=tick)
    elif phase == "DONE":
        state["consecutive_failed"] = 0


def _fail(state, m, tick, reason):
    _phase(state, m, "FAILED", tick, reason=reason)


# ---------------------------------------------------------------- decisions

@dataclass
class Decision:
    kind: str                      # post | telemetry | idle
    reason: str = ""
    step: str | None = None
    key: str | None = None
    actions: list | None = None
    mission_no: int | None = None


def _idle(reason):
    return Decision("idle", reason)


def _post(m, step, actions):
    return Decision("post", step=step, key=_key(m, step), actions=actions, mission_no=m["no"])


def _fresh_telemetry(snap: dict, since_tick: int) -> dict | None:
    t = snap.get("telemetry")
    if t is None or snap.get("telemetry_tick") is None or snap["telemetry_tick"] < since_tick:
        return None
    return t


def _items(coll) -> list[tuple[str, dict]]:
    """Compact telemetry gives {id: {...}}; accept a list of objects with an id field too."""
    if isinstance(coll, dict):
        return [(str(k), v) for k, v in coll.items() if isinstance(v, dict)]
    if isinstance(coll, list):
        return [(str(v.get("id") or v.get("assembly_id") or v.get("kit_id")), v) for v in coll if isinstance(v, dict)]
    return []


def _by_label(coll, label: str) -> str | None:
    for ident, item in _items(coll):
        if item.get("label") == label:
            return ident
    return None


def _rocket(tel: dict, m: dict) -> dict | None:
    if not m.get("rocket_id"):
        return None
    return next((item for ident, item in _items(tel.get("assemblies")) if ident == m["rocket_id"]), None)


MARKET_FRESH_TICKS = 40
MARKET_MIN_GAP_TICKS = 12
TRANSIT_TICKS = 12  # build + launch + transfer + deploy, measured ~10 ticks


def gate_enabled(cfg: Config) -> bool:
    return (cfg.min_price_usd > 0 or cfg.max_risk_pct < 100 or cfg.max_price_drop_pct > 0
            or cfg.min_payback_ratio > 0)


def risk_gate(snap: dict, cfg: Config, tick: int) -> str | None:
    """Why a new mission must not start now, or None. `snap["market"]`: {"tick", "price_usd", "risk_pct",
    "peak_price_usd"}. Missing or stale data blocks: money is not spent blind."""
    if not gate_enabled(cfg):
        return None
    mk = snap.get("market")
    if not isinstance(mk, dict) or mk.get("tick") is None or tick - int(mk["tick"]) > MARKET_FRESH_TICKS:
        return "no fresh market data"
    price, risk = mk.get("price_usd"), mk.get("risk_pct")
    if not isinstance(price, (int, float)) or not isinstance(risk, (int, float)):
        return "market data incomplete"
    if cfg.min_price_usd > 0 and price < cfg.min_price_usd:
        return f"price {price:.0f} $/MWh below {cfg.min_price_usd:.0f}"
    if risk > cfg.max_risk_pct:
        return f"collision risk {risk:.1f}% at {cfg.destination} above {cfg.max_risk_pct:.0f}%"
    peak = mk.get("peak_price_usd")
    if cfg.max_price_drop_pct > 0 and isinstance(peak, (int, float)) and peak > 0 \
            and price < peak * (1.0 - cfg.max_price_drop_pct / 100.0):
        return f"price {price:.0f} is more than {cfg.max_price_drop_pct:.0f}% below its recent peak {peak:.0f}"
    if cfg.min_payback_ratio > 0 and cfg.mission_budget_usd > 0:
        ticks_left = cfg.score_tick - tick - TRANSIT_TICKS
        expected = max(0, ticks_left) * cfg.kits_per_mission * cfg.sat_mwh_per_tick * price
        if expected < cfg.min_payback_ratio * cfg.mission_budget_usd:
            return (f"expected revenue {expected:.0f} by tick {cfg.score_tick} is under "
                    f"{cfg.min_payback_ratio:.1f}x the budget")
    return None


def next_actions(state: dict, snap: dict, cfg: Config) -> tuple[dict, Decision]:
    """What to do now. Pure: returns a new state (phase changes that need no post) and a Decision.
    `snap`: {"tick", "cash_usd", optional "credit_debt", "telemetry", "telemetry_tick"}."""
    s = copy.deepcopy(state)
    if s.get("pending"):
        return s, _idle("waiting for results")
    tick = int(snap["tick"])
    if tick <= s["last_result_tick"]:
        return s, _idle("waiting for the next tick")
    for _ in range(6):  # phase changes that need no post fall through to the next phase in the same call
        m = active_mission(s)
        if m is None:
            if s.get("halted"):
                return s, _idle(f"halted: {s['halted']}")
            started = sum(1 for x in s["missions"] if x.get("started"))
            if started >= cfg.max_missions:
                return s, _idle("max missions started")
            if tick > cfg.last_start_tick and not cfg.repay_when_done:
                return s, _idle("past last start tick")
            no = cfg.first_mission_no + len(s["missions"])
            s["missions"].append(_new_mission(no, cfg))
            _emit(s, "mission_planned", mission=no, tick=tick)
            continue
        before = m["phase"]
        d = _PLAN[m["phase"]](s, m, snap, cfg, tick)
        if d is not None:
            return s, d
        if m["phase"] == before:
            return s, _idle("nothing to do")
    return s, _idle("nothing to do")


MAX_REPAY_ATTEMPTS = 80


def _repay(m, snap, cfg):
    """A repay_credit post, or None. Only for a mission that has not started; the debt comes from the public
    leaderboard row (whoami does not carry it), so an unknown debt repays nothing."""
    if not cfg.repay_when_done or m.get("started") or m["attempts"].get("repay", 0) >= MAX_REPAY_ATTEMPTS:
        return None
    debt = (snap.get("market") or {}).get("debt_usd")
    if not isinstance(debt, (int, float)) or debt < 1.0:
        return None
    avail = float(snap.get("cash_usd") or 0.0) - cfg.cash_reserve_usd
    if avail < min(cfg.repay_min_usd, debt):
        return None
    return _post(m, "repay", [{"kind": "repay_credit", "amount": round(min(avail, float(debt)), 2)}])


def _apply_repay(s, m, p, results, tick, cfg):
    _emit(s, "repay", mission=m["no"], tick=tick, ok=bool(results[0].get("ok")), amount=p["actions"][0]["amount"],
          summary=str(results[0].get("summary"))[:200])
    _bump(m, "repay")


REPAIR_BATCH = 14
REPAIR_RETRY_TICKS = 300  # a refused repair (no avionics, say) is not retried every sweep


def _maintain(s, m, snap, cfg, tick):
    """Between missions: repair worn craft at the destination. Free with a shipyard and parts there."""
    if cfg.repair_below <= 0 or m.get("started"):
        return None
    if tick > cfg.last_start_tick or sum(1 for x in s["missions"] if x.get("started")) >= cfg.max_missions:
        return None  # the campaign is over: the daemon's standing orders own repairs from here (tests/dev3)
    if tick - int(s.get("last_repair_tick", -10**9)) < cfg.repair_every_ticks:
        return None
    tel = _fresh_telemetry(snap, tick - TELEMETRY_FRESH_TICKS)
    if tel is None:
        return Decision("telemetry", "fleet health for repairs")
    s["last_repair_tick"] = tick
    skip = s.setdefault("repair_skip", {})
    worn = []
    for ident, a in _items(tel.get("assemblies")):
        h = a.get("health")
        if a.get("node_id") != cfg.destination or a.get("in_transit") or not isinstance(h, (int, float)):
            continue
        if h < cfg.repair_below and tick - int(skip.get(ident, -10**9)) >= REPAIR_RETRY_TICKS:
            worn.append((h, ident))
    if not worn:
        return None
    return _post(m, "repair", [{"kind": "repair_assembly", "assembly_id": ident}
                               for _, ident in sorted(worn)[:REPAIR_BATCH]])


def _apply_repair(s, m, p, results, tick, cfg):
    refused = {}
    for a, r in zip(p["actions"], results):
        if not r.get("ok"):
            s.setdefault("repair_skip", {})[a["assembly_id"]] = tick
            refused[a["assembly_id"]] = str(r.get("summary"))[:160]
    _emit(s, "repair", mission=m["no"], tick=tick, repaired=len(p["actions"]) - len(refused), refused=refused)
    _bump(m, "repair")


def _plan_planned(s, m, snap, cfg, tick):
    if s.get("halted"):
        return _idle(f"halted: {s['halted']}")
    d = _maintain(s, m, snap, cfg, tick)
    if d is not None:
        return d
    if tick > cfg.last_start_tick:
        return _repay(m, snap, cfg) or _idle("past last start tick; mission not started")
    started = sum(1 for x in s["missions"] if x.get("started"))
    if not m["started"] and started >= cfg.max_missions:
        return _idle("max missions started")
    if not m["started"] and (risk_gate(snap, cfg, tick) or "").startswith("expected revenue"):
        # No mission can pay back any more: do not save up for one, repay the credit line instead.
        return _repay(m, snap, cfg) or _idle("no further mission pays back; waiting to repay")
    cash = float(snap.get("cash_usd") or 0.0)
    avail = cash - cfg.cash_reserve_usd
    if not m["started"] and avail < cfg.mission_budget_usd:
        need = cfg.mission_budget_usd - avail
        debt = max(float(snap.get("credit_debt") or 0.0), float(s.get("credit_drawn_usd") or 0.0))
        room = cfg.max_credit_usd - debt
        if cfg.max_credit_usd > 0 and room >= need and m["attempts"].get("credit", 0) < MAX_CREDIT_ATTEMPTS:
            amount = min(room, math.ceil(need / 1000.0) * 1000.0)
            return _post(m, "credit", [{"kind": "draw_credit", "amount": float(amount)}])
        return _idle(f"cash short: have {avail:.0f} above reserve, need {cfg.mission_budget_usd:.0f}")
    if not m["started"]:
        why = risk_gate(snap, cfg, tick)
        if why != s.get("gate_reason"):
            s["gate_reason"] = why
            _emit(s, "risk_gate", mission=m["no"], tick=tick, blocked=why is not None, reason=why,
                  market=snap.get("market"))
        if why is not None:
            if why.startswith("expected revenue"):  # permanent: no later mission can pay back either
                return _repay(m, snap, cfg) or _idle(f"risk gate: {why}")
            return _idle(f"risk gate: {why}")
    # Before building: look for this mission's labels (a crash between POST and save leaves them behind).
    since = m["build_tick"] + 1 if m.get("build_unknown") else tick - TELEMETRY_FRESH_TICKS
    tel = _fresh_telemetry(snap, since)
    if tel is None:
        return Decision("telemetry", "check labels before building")
    _adopt_build(s, m, tel, tick)
    if m["rocket_id"] and all(label in m["kit_ids"] for label in m["kit_labels"]):
        m["started"] = True
        _phase(s, m, "BUILT", tick, adopted=True)
        return None
    if m.get("build_unknown"):
        _fail(s, m, tick, "build outcome unknown and not found in telemetry")
        return None
    acts = []
    if not m["rocket_id"]:
        acts.append({"kind": "build_assembly", "blueprint_id": cfg.rocket_bp, "node_id": cfg.spaceport,
                     "label": m["rocket_label"]})
    for label in m["kit_labels"]:
        if label not in m["kit_ids"]:
            acts.append({"kind": "build_assembly", "blueprint_id": cfg.kit_bp, "node_id": cfg.spaceport,
                         "packed": True, "label": label})
    m["started"] = True
    return _post(m, "build", acts)


def _adopt_build(s, m, tel, tick):
    if not m["rocket_id"]:
        found = _by_label(tel.get("assemblies"), m["rocket_label"])
        if found:
            m["rocket_id"] = found
            _emit(s, "adopted", mission=m["no"], label=m["rocket_label"], id=found, tick=tick)
    for label in m["kit_labels"]:
        if label not in m["kit_ids"]:
            found = _by_label(tel.get("payload_kits"), label)
            if found:
                m["kit_ids"][label] = found
                _emit(s, "adopted", mission=m["no"], label=label, id=found, tick=tick)


def _plan_built(s, m, snap, cfg, tick):
    tel = _fresh_telemetry(snap, tick - TELEMETRY_FRESH_TICKS)
    if tel is None:
        return Decision("telemetry", "node inventory before fuelling")
    inv = (tel.get("inventories") or {}).get(cfg.spaceport) or {}
    acts = []
    for c, want in cfg.fuel.items():
        if want <= 0:
            continue
        buy = math.ceil((want + SPOT_SPARE_T - float(inv.get(c) or 0.0)) * 100) / 100.0
        while buy > 0:
            part = min(buy, dispatcher.MAX_SPOT_TRADE_T)
            acts.append({"kind": "spot_trade", "node_id": cfg.spaceport, "commodity": c, "delta_tonnes": part})
            buy = round(buy - part, 2)
    refuel = {"kind": "refuel_assembly", "assembly_id": m["rocket_id"]}
    refuel.update({f"{c}_tonnes": float(t) for c, t in cfg.fuel.items() if t > 0})
    acts.append(refuel)
    return _post(m, "fuel", acts)


def _cargo(m) -> dict | None:
    t = float(m.get("cargo_t") or 0.0)
    return {"avionics": t} if t > 0 else None


def _plan_spares(s, m, snap, cfg, tick):
    """The optional avionics buy, or None (decided: carry what the pad already holds, or nothing). Never
    blocks the launch: every reason to skip just sets spares_done."""
    want = float(cfg.cargo_avionics_t)
    why = None
    carried = sum(1 for x in s["missions"] if x is not m and float(x.get("cargo_t") or 0.0) > 0)
    tel = _fresh_telemetry(snap, tick - TELEMETRY_FRESH_TICKS)  # no extra (metered) pull for an optional step
    invs = (tel or {}).get("inventories") or {}
    at_dest = (invs.get(cfg.destination) or {}).get("avionics")
    at_pad = float((invs.get(cfg.spaceport) or {}).get("avionics") or 0.0)
    if want <= 0:
        why = "spares off"
    elif carried >= cfg.cargo_missions:
        why = f"{carried} missions already carried spares"
    elif isinstance(at_dest, (int, float)) and at_dest >= cfg.cargo_avionics_min_geo_t:
        why = f"{at_dest:.2f} t avionics already at {cfg.destination}"
    buy = 0.0 if why else max(0.0, math.ceil((want - at_pad) * 100) / 100.0)
    if not why and buy > 0:
        avail = float(snap.get("cash_usd") or 0.0) - cfg.cash_reserve_usd
        if avail < buy * AVIONICS_EST_USD_PER_T:
            why = f"cash short for spares: {avail:.0f} above reserve"
    m["spares_done"] = True
    if why:
        _emit(s, "spares_skipped", mission=m["no"], reason=why, tick=tick)
        return None
    if buy <= 0:
        m["cargo_t"] = want
        _emit(s, "spares_from_pad", mission=m["no"], tonnes=want, tick=tick)
        return None
    m["spares_done"] = False  # set by the result
    m["spares_planned_t"] = want
    return _post(m, "spares", [{"kind": "spot_trade", "node_id": cfg.spaceport, "commodity": "avionics",
                                "delta_tonnes": buy}])


def _plan_fueled(s, m, snap, cfg, tick):
    if not m.get("spares_done", True):
        d = _plan_spares(s, m, snap, cfg, tick)
        if d is not None:
            return d
    if not m["bound"]:
        return _post(m, "bind", [
            {"kind": "bind_flight_software", "assembly_id": m["rocket_id"], "phase": "ascent",
             "program_id": cfg.ascent_program},
            {"kind": "bind_site_autonomy", "assembly_id": m["rocket_id"], "program_id": cfg.keepalive_program}])
    if m["topup"]:
        t, left, acts = m["topup"], float(m["topup"]["tonnes"]), []
        while left > 0:
            part = min(left, dispatcher.MAX_SPOT_TRADE_T)
            acts.append({"kind": "spot_trade", "node_id": cfg.spaceport, "commodity": t["commodity"],
                         "delta_tonnes": part})
            left = round(left - part, 2)
        return _post(m, "topup", acts)
    launch = {"kind": "launch_transit", "assembly_id": m["rocket_id"], "destination_node": cfg.stopover,
              "launch_azimuth_deg": float(cfg.azimuth)}
    kits = [m["kit_ids"][label] for label in m["kit_labels"] if label in m["kit_ids"]]
    if kits:
        launch["kits"] = kits
    if _cargo(m):
        launch["cargo"] = _cargo(m)
    return _post(m, "launch", [launch])


def _plan_launched(s, m, snap, cfg, tick):
    if m["arrive_tick"] is not None:
        if tick < m["arrive_tick"]:
            return _idle("ascending")
        _phase(s, m, "AT_STOPOVER", tick)
        return None
    # Arrival tick unknown (results were lost): confirm the position from telemetry.
    tel = _fresh_telemetry(snap, m["wait_since"] or tick)
    if tel is None:
        return Decision("telemetry", "confirm arrival at the stopover")
    r = _rocket(tel, m)
    if r is None:
        _fail(s, m, tick, "rocket not in telemetry after launch")
        return None
    if r.get("node_id") == cfg.stopover and not r.get("in_transit"):
        _phase(s, m, "AT_STOPOVER", tick, confirmed_by="telemetry")
        return None
    m["wait_since"] = tick
    return _idle("in transit to the stopover")


def _plan_at_stopover(s, m, snap, cfg, tick):
    if not m["carry"] and not m.get("carry_set"):
        m["carry"] = [m["kit_ids"][label] for label in m["kit_labels"] if label in m["kit_ids"]]
        if cfg.pickup_stranded:
            here = [x for x in s["stranded"] if x.get("node_id") == cfg.stopover]
            for x in here:
                m["carry"].append(x["kit_id"])
                m["picked_up"].append(x["kit_id"])
                s["stranded"].remove(x)
                _emit(s, "pickup", mission=m["no"], kit_id=x["kit_id"], tick=tick)
        m["carry_set"] = True
    if not m["carry"]:
        _fail(s, m, tick, "no kits to carry to GEO")
        return None
    acts = [{"kind": "launch_transit", "assembly_id": m["rocket_id"], "destination_node": cfg.destination,
             "tof_hours": float(tof), "transfer_mode": mode, "kits": list(m["carry"])} for mode, tof in cfg.candidates]
    if _cargo(m):
        for a in acts:
            a["cargo"] = _cargo(m)
    return _post(m, "probe", acts)


def _plan_departed(s, m, snap, cfg, tick):
    if m["eta_tick"] is not None:
        if tick < m["eta_tick"] + 1:
            return _idle("coasting to GEO")
    else:
        tel = _fresh_telemetry(snap, m["wait_since"] or tick)
        if tel is None:
            return Decision("telemetry", "confirm arrival at GEO")
        r = _rocket(tel, m)
        if r is None:
            _fail(s, m, tick, "rocket not in telemetry after GEO departure")
            return None
        if not (r.get("node_id") == cfg.destination and not r.get("in_transit")):
            m["wait_since"] = tick
            return _idle("in transit to GEO")
    todo = [k for k in m["carry"] if k not in m["deployed_kits"]]
    if todo and m["attempts"].get("deploy", 0) >= MAX_FREE_RETRIES:
        if not m["deployed_kits"]:
            _fail(s, m, tick, "deploy_kit refused on every attempt")
            return None
        m["warnings"].append(f"kits not deployed: {todo}")
        _emit(s, "deploy_gave_up", level="CRITICAL", mission=m["no"], kits=todo, tick=tick)
        m["carry"] = [k for k in m["carry"] if k in m["deployed_kits"]]
        todo = []
    if todo:
        return _post(m, "deploy", [{"kind": "deploy_kit", "kit_id": k, "label": _sat_label(m, k)} for k in todo])
    if m["need_sat_ids"]:  # deployed, but a receipt carried no created_id: find the satellite by label
        tel = _fresh_telemetry(snap, (m["deploy_tick"] or tick) + 1)
        if tel is None:
            return Decision("telemetry", "satellite ids by label")
        for label, asm in list(m["sats"].items()):
            if asm is None:
                m["sats"][label] = _by_label(tel.get("assemblies"), label)
        m["sat_id_tries"] = m.get("sat_id_tries", 0) + 1
        if not all(m["sats"].values()) and m["sat_id_tries"] < 3:
            m["deploy_tick"] = tick
            return _idle("satellite ids not in telemetry yet")
        missing = [label for label, asm in m["sats"].items() if asm is None]
        if missing:
            m["warnings"].append(f"satellite ids never found, not bound: {missing}")
            _emit(s, "sat_ids_missing", level="CRITICAL", mission=m["no"], labels=missing, tick=tick)
            m["sats"] = {k: v for k, v in m["sats"].items() if v}
        m["need_sat_ids"] = False
    _phase(s, m, "DEPLOYED", tick)
    return None


def _sat_label(m, kit_id):
    return f"GC{m['no']}-S{m['carry'].index(kit_id) + 1}"


def _plan_deployed(s, m, snap, cfg, tick):
    acts = [{"kind": "bind_site_autonomy", "assembly_id": asm, "program_id": cfg.satellite_program}
            for label, asm in m["sats"].items() if asm and asm not in m["sat_bound"]]
    if not m["scrapped"]:
        acts.append({"kind": "scrap_assembly", "assembly_id": m["rocket_id"]})
    if not acts:
        _phase(s, m, "DONE", tick)
        return None
    if m["attempts"].get("finalize", 0) >= MAX_FREE_RETRIES:
        m["warnings"].append(f"gave up finalizing: unbound={[a['assembly_id'] for a in acts]}")
        _emit(s, "finalize_gave_up", level="CRITICAL", mission=m["no"], actions=acts, tick=tick)
        _phase(s, m, "DONE", tick, warnings=m["warnings"])
        return None
    return _post(m, "finalize", acts)


_PLAN = {"PLANNED": _plan_planned, "BUILT": _plan_built, "FUELED": _plan_fueled, "LAUNCHED": _plan_launched,
         "AT_STOPOVER": _plan_at_stopover, "DEPARTED": _plan_departed, "DEPLOYED": _plan_deployed}


# ---------------------------------------------------------------- results

def match_results(actions: list[dict], body, since_tick: int) -> list[dict]:
    """The results of this batch from GET /v1/company/events, in order. Receipts carry no key: they are taken
    in order from tick >= since_tick, skipping comms queue notices and receipts that plainly answer another
    kind of action (dispatcher._fits). Sound only while this runner is the one sender on the token."""
    raw = body.get("action_results", []) if isinstance(body, dict) else []
    out = []
    for r in raw:
        if len(out) == len(actions):
            break
        if not isinstance(r, dict) or int(r.get("tick") or 0) < since_tick:
            continue
        if r.get("command_id") or r.get("queued_for_pass_tick") is not None:
            continue  # store-and-forward notice; the execution receipt follows
        summary = str(r.get("summary") or "")
        if "comms" in summary.lower():
            continue
        if dispatcher._fits(actions[len(out)], {"ok": bool(r.get("ok")), "queued": False, "summary": summary}):
            out.append(r)
    return out


def apply_results(state: dict, results: list[dict], tick: int, cfg: Config) -> dict:
    """Close the pending batch with its results (one per action, in order). Pure."""
    s = copy.deepcopy(state)
    p = s["pending"]
    s["pending"] = None
    s["last_result_tick"] = max([int(tick)] + [int(r.get("tick") or 0) for r in results])
    m = _mission(s, p["mission_no"])
    for a, r in zip(p["actions"], results):
        _emit(s, "result", mission=m["no"], step=p["step"], key=p["key"], action=a["kind"], ok=bool(r.get("ok")),
              summary=str(r.get("summary") or "")[:300], created_id=r.get("created_id"), tick=r.get("tick"))
    _APPLY[p["step"]](s, m, p, results, int(tick), cfg)
    return s


def _apply_credit(s, m, p, results, tick, cfg):
    r = results[0]
    if r.get("ok"):
        s["credit_drawn_usd"] = float(s.get("credit_drawn_usd") or 0.0) + float(p["actions"][0]["amount"])
    _bump(m, "credit")


def _apply_build(s, m, p, results, tick, cfg):
    refused = []
    for a, r in zip(p["actions"], results):
        if not r.get("ok"):
            refused.append(str(r.get("summary")))
            continue
        cid = r.get("created_id")
        if a["label"] == m["rocket_label"]:
            if cid:
                m["rocket_id"] = cid
        elif cid:
            m["kit_ids"][a["label"]] = cid
    if refused:
        _fail(s, m, tick, f"build refused: {refused[0][:200]}")
        return
    if m["rocket_id"] and all(label in m["kit_ids"] for label in m["kit_labels"]):
        _phase(s, m, "BUILT", tick)
    else:
        m["build_unknown"] = True  # ok but no ids: recovered by label from telemetry on the next decision
        m["build_tick"] = tick


def _apply_fuel(s, m, p, results, tick, cfg):
    bad = [str(r.get("summary")) for r in results if not r.get("ok")]
    if bad:
        _fail(s, m, tick, f"fuel step refused: {bad[0][:200]}")
    else:
        _phase(s, m, "FUELED", tick)


def _apply_bind(s, m, p, results, tick, cfg):
    bad = [str(r.get("summary")) for r in results if not r.get("ok")]
    if bad:
        _fail(s, m, tick, f"bind refused: {bad[0][:200]}")
    else:
        m["bound"] = True


def _apply_topup(s, m, p, results, tick, cfg):
    bad = [str(r.get("summary")) for r in results if not r.get("ok")]
    if bad:
        _fail(s, m, tick, f"top-up refused: {bad[0][:200]}")
        return
    m["topup"] = None
    m["topups"] += 1
    _bump(m, "topup")


def _apply_spares(s, m, p, results, tick, cfg):
    m["spares_done"] = True
    if results[0].get("ok"):
        m["cargo_t"] = float(m.get("spares_planned_t") or cfg.cargo_avionics_t)
    else:  # optional: the mission goes on without cargo
        m["cargo_t"] = 0.0
        m["warnings"].append(f"spares buy refused, flying without cargo: {str(results[0].get('summary'))[:120]}")
        _emit(s, "spares_refused", level="WARNING", mission=m["no"], summary=str(results[0].get("summary"))[:200],
              tick=tick)


def _drop_cargo(s, m, tick, why):
    _emit(s, "cargo_dropped", level="WARNING", mission=m["no"], tonnes=m.get("cargo_t"), reason=why[:200], tick=tick)
    m["warnings"].append(f"cargo dropped: {why[:120]}")
    m["cargo_t"] = 0.0


def _apply_launch(s, m, p, results, tick, cfg):
    r = results[0]
    summary = str(r.get("summary") or "")
    if r.get("ok"):
        m["launch_tick"] = int(r.get("tick") or tick)
        rem = _FUEL_REM.search(summary)
        m["fuel_rem_t"] = float(rem.group(1)) if rem else None
        if "orbit achieved" in summary.lower():
            m["arrive_tick"] = m["launch_tick"] + 1
        else:
            m["arrive_tick"] = None
            m["wait_since"] = tick
            m["warnings"].append(f"launch ok without ORBIT ACHIEVED: {summary[:120]}")
        _phase(s, m, "LAUNCHED", tick, summary=summary[:200])
        return
    _bump(m, "launch")
    need = _NEED.search(summary)
    low = summary.lower()
    cargo_issue = (need.group(1).lower() not in cfg.fuel) if need else ("cargo" in low or "avionics" in low)
    if _cargo(m) and cargo_issue:
        _drop_cargo(s, m, tick, summary)  # the spares never block a launch: retry without them
        return
    if need and need.group(2) == cfg.spaceport:
        c, t = need.group(1).lower(), float(need.group(3))
        cap = float(cfg.fuel.get(c, 0.0)) + TOPUP_EXTRA_T
        if m["topups"] >= MAX_TOPUPS or c not in cfg.fuel or t > cap:
            _fail(s, m, tick, f"launch short of {c} ({t} t) and top-up limit reached: {summary[:160]}")
            return
        m["topup"] = {"commodity": c, "tonnes": math.ceil((t + TOPUP_EXTRA_T) * 100) / 100.0}
        _emit(s, "topup_planned", mission=m["no"], **m["topup"], tick=tick)
        return
    if _SCRUB.search(summary):
        m["scrubs"] += 1
        if m["scrubs"] > MAX_SCRUBS:
            _fail(s, m, tick, f"weather: {m['scrubs']} scrubs")
        return
    _fail(s, m, tick, f"launch refused: {summary[:200]}")


def _apply_probe(s, m, p, results, tick, cfg):
    _bump(m, "probe")
    for a, r in zip(p["actions"], results):
        if r.get("ok"):
            summary = str(r.get("summary") or "")
            eta = _ETA.search(summary)
            m["eta_tick"] = int(eta.group(1)) if eta else None
            m["wait_since"] = tick
            m["departure"] = {"mode": a["transfer_mode"], "tof_hours": a["tof_hours"], "summary": summary[:300],
                              "kits": a["kits"]}
            if m["eta_tick"] is None:
                m["warnings"].append("departure without ETA; arrival confirmed by telemetry")
            _phase(s, m, "DEPARTED", tick, mode=a["transfer_mode"], tof_hours=a["tof_hours"], eta=m["eta_tick"])
            return
    summaries = [str(r.get("summary") or "") for r in results]
    if any(_HEALTH.search(x) for x in summaries):
        _fail(s, m, tick, "stage health too low for transit")
        return
    cargo_refusal = next((x for x in summaries if "avionics" in x.lower() or "cargo" in x.lower()), None)
    if _cargo(m) and cargo_refusal:
        _drop_cargo(s, m, tick, cargo_refusal)  # retried without cargo next round; the round does not count
        return
    shortfalls = [float(n.group(3)) for n in (_NEED.search(x) for x in summaries) if n]
    if not shortfalls:
        _fail(s, m, tick, f"probe refused for an unexpected reason: {summaries[0][:200] if summaries else 'none'}")
        return
    m["best_shortfall_t"] = min(shortfalls)
    m["rounds_at_count"] += 1
    if m["rounds_at_count"] >= cfg.max_probe_rounds_full and _cargo(m):
        m["rounds_at_count"] = 0  # lighten by the spares before leaving a (revenue-earning) kit behind
        _drop_cargo(s, m, tick, f"no GEO departure with cargo; best shortfall {m['best_shortfall_t']} t")
        return
    if m["rounds_at_count"] >= cfg.max_probe_rounds_full:
        m["rounds_at_count"] = 0
        dropped = m["carry"].pop()
        s["stranded"].append({"kit_id": dropped, "node_id": cfg.stopover, "from_mission": m["no"], "tick": tick})
        if dropped in m["picked_up"]:
            m["picked_up"].remove(dropped)
        _emit(s, "kit_left_at_stopover", level="WARNING", mission=m["no"], kit_id=dropped, node=cfg.stopover,
              carrying=list(m["carry"]), best_shortfall_t=m["best_shortfall_t"], tick=tick)
        if not m["carry"]:
            _fail(s, m, tick, "no GEO departure cleared even with one kit")


def _apply_deploy(s, m, p, results, tick, cfg):
    for a, r in zip(p["actions"], results):
        if r.get("ok"):
            m["deployed_kits"].append(a["kit_id"])
            cid = r.get("created_id")
            m["sats"][a["label"]] = cid if cid and str(cid).startswith("asm") else None
    if any(v is None for v in m["sats"].values()):
        m["need_sat_ids"] = True
        m["deploy_tick"] = tick
    _bump(m, "deploy")  # refused kits are retried (deploy is free) on a later tick under the next key


def _apply_finalize(s, m, p, results, tick, cfg):
    for a, r in zip(p["actions"], results):
        if not r.get("ok"):
            continue
        if a["kind"] == "scrap_assembly":
            m["scrapped"] = True
        else:
            m["sat_bound"].append(a["assembly_id"])
    _bump(m, "finalize")


_APPLY = {"credit": _apply_credit, "build": _apply_build, "fuel": _apply_fuel, "bind": _apply_bind,
          "topup": _apply_topup, "spares": _apply_spares, "launch": _apply_launch, "probe": _apply_probe,
          "deploy": _apply_deploy, "finalize": _apply_finalize, "repay": lambda *a: _apply_repay(*a),
          "repair": lambda *a: _apply_repair(*a)}


def recover(state: dict, telemetry: dict, tick: int, cfg: Config) -> dict:
    """The pending batch ran (the server deduplicated a re-post) but its results are lost. Work out what
    happened from compact telemetry, by this mission's labels and the rocket's position. Pure."""
    s = copy.deepcopy(state)
    p = s["pending"]
    s["pending"] = None
    s["last_result_tick"] = int(tick)
    m = _mission(s, p["mission_no"])
    step = p["step"]
    _emit(s, "recover", mission=m["no"], step=step, key=p["key"], tick=tick)
    rocket = _rocket(telemetry, m)
    if step == "credit":  # unknown: count it as drawn, so the credit cap stays conservative
        s["credit_drawn_usd"] = float(s.get("credit_drawn_usd") or 0.0) + float(p["actions"][0]["amount"])
        _bump(m, "credit")
    elif step == "build":
        _adopt_build(s, m, telemetry, tick)
        if m["rocket_id"] and all(label in m["kit_ids"] for label in m["kit_labels"]):
            _phase(s, m, "BUILT", tick, recovered=True)
        else:
            _fail(s, m, tick, "build outcome unknown; labels not found in telemetry")
    elif step in ("fuel", "topup"):
        # Not verifiable from compact telemetry. Go on to launch: a launch refusal names exactly what is
        # missing at the pad, and a top-up buys only that (+1 t), so nothing is bought twice.
        m["topup"] = None
        if step == "topup":
            m["topups"] += 1
            _bump(m, "topup")
        m["warnings"].append(f"{step} outcome unknown; relying on launch shortfall messages")
        if m["phase"] == "BUILT":
            _phase(s, m, "FUELED", tick, recovered=True, unverified=True)
    elif step == "spares":
        # Unknown whether it bought: carry the planned amount. A launch refusal naming the cargo drops it.
        m["spares_done"] = True
        m["cargo_t"] = float(m.get("spares_planned_t") or cfg.cargo_avionics_t)
        m["warnings"].append("spares outcome unknown; carrying, dropped if the launch is refused for it")
    elif step in ("bind", "finalize", "repay", "repair"):
        _bump(m, step)  # free (repay: the next one is sized from the live debt): retried under the next key
    elif step == "launch":
        if rocket is None:
            _fail(s, m, tick, "rocket not in telemetry after launch")
        elif rocket.get("node_id") == cfg.spaceport and not rocket.get("in_transit"):
            _bump(m, "launch")  # still on the pad: the launch was refused (weather or fuel); try again
        else:
            m["arrive_tick"] = None
            m["wait_since"] = tick
            if rocket.get("node_id") == cfg.stopover and not rocket.get("in_transit"):
                m["arrive_tick"] = tick
            _phase(s, m, "LAUNCHED", tick, recovered=True)
    elif step == "probe":
        _bump(m, "probe")
        if rocket is None:
            _fail(s, m, tick, "rocket not in telemetry while probing")
        elif rocket.get("in_transit") or rocket.get("node_id") == cfg.destination:
            m["eta_tick"] = None
            m["wait_since"] = tick
            _phase(s, m, "DEPARTED", tick, recovered=True)
    elif step == "deploy":
        _bump(m, "deploy")  # kits whose satellite is not found are deployed again (free) under the next key
        kits_left = {ident for ident, _item in _items(telemetry.get("payload_kits"))}
        for a in p["actions"]:
            found = _by_label(telemetry.get("assemblies"), a["label"])
            if found or a["kit_id"] not in kits_left:
                m["sats"][a["label"]] = found
                if a["kit_id"] not in m["deployed_kits"]:
                    m["deployed_kits"].append(a["kit_id"])
        if any(v is None for v in m["sats"].values()):
            m["need_sat_ids"] = True
            m["deploy_tick"] = tick
    return s


# ---------------------------------------------------------------- runner

def _log(event: dict) -> None:
    print(json.dumps(event, default=str), flush=True)


class Runner:
    """Thin async shell around the core. `client` needs whoami(), post_actions(key, actions) and
    _send("GET", path, params=...) like ground_segment.client.Client."""

    def __init__(self, client, cfg: Config, log=_log):
        self.client, self.cfg, self.log = client, cfg, log
        self.spec = dispatcher.load_spec()
        self.state = load_state(cfg.state_path)
        self.telemetry: dict | None = None
        self.telemetry_tick: int | None = None
        self.market: dict | None = None
        self.prices: list = []  # recent (tick, price) samples, for the peak

    def _flush(self, state: dict) -> None:
        for ev in state.pop("_events", []):
            self.log(ev)
        self.state = state
        save_state(state, self.cfg.state_path)

    async def _whoami(self) -> dict | None:
        st, who = await self.client.whoami()
        if st != 200 or not isinstance(who, dict) or "tick" not in who:
            self.log({"service": "geo_campaign", "event": "whoami_failed", "status": st})
            return None
        return who

    async def _fetch_telemetry(self, tick: int) -> bool:
        if tick - int(self.state.get("last_telemetry_tick", -10**9)) < TELEMETRY_MIN_GAP_TICKS:
            return False
        s = copy.deepcopy(self.state)
        s["last_telemetry_tick"] = tick  # saved before the GET: a crash loop must not pull it every second
        self._flush(s)
        st, body = await self.client._send("GET", "/v1/company/telemetry")
        self.log({"service": "geo_campaign", "event": "telemetry", "status": st, "tick": tick})
        if st != 200 or not isinstance(body, dict):
            return False
        self.telemetry, self.telemetry_tick = body, tick
        return True

    def _snap(self, who: dict) -> dict:
        return {"tick": int(who["tick"]), "cash_usd": who.get("cash_usd"), "credit_debt": who.get("credit_debt"),
                "telemetry": self.telemetry, "telemetry_tick": self.telemetry_tick, "market": self.market}

    async def _refresh_market(self, tick: int) -> None:
        """Public, free reads for the risk gate; only while a mission is waiting to start."""
        m = active_mission(self.state)
        if not gate_enabled(self.cfg) or (m is not None and m.get("started")):
            return
        if self.market and tick - int(self.market["tick"]) < MARKET_MIN_GAP_TICKS:
            return
        try:
            st1, mac = await self.client._send("GET", "/v1/market/macro")
            st2, cat = await self.client._send("GET", "/v1/catalog")
            price = mac["macro_economy"]["sectors"]["beamed_energy"]["clearing_price_usd"]
            risk = next(n["collision_risk_pct"] for n in cat["nodes"]
                        if isinstance(n, dict) and n.get("id") == self.cfg.destination)
        except Exception as exc:  # a failed read leaves the old sample to go stale, which blocks
            self.log({"service": "geo_campaign", "event": "market_failed", "error": repr(exc)[:200], "tick": tick})
            return
        self.prices = [(t, p) for t, p in self.prices if tick - t <= 400] + [(tick, float(price))]
        debt = None
        if self.cfg.repay_when_done:
            try:
                st3, lb = await self.client._send("GET", "/v1/leaderboard")
                me = self.state.get("company_id") or (await self.client.whoami())[1].get("company_id")
                debt = next(float(r["score"].get("credit_debt") or 0.0) for r in lb["leaderboard"]
                            if r["score"].get("company_id") == me)
            except Exception as exc:
                self.log({"service": "geo_campaign", "event": "debt_read_failed", "error": repr(exc)[:200]})
        self.market = {"tick": tick, "price_usd": float(price), "risk_pct": float(risk),
                       "peak_price_usd": max(p for _, p in self.prices), "debt_usd": debt}

    async def _post_pending(self, tick: int) -> None:
        p = self.state["pending"]
        st, body = await self.client.post_actions(p["key"], p["actions"])
        dedup = bool(body.get("deduplicated")) if isinstance(body, dict) else False
        self.log({"service": "geo_campaign", "event": "post", "key": p["key"], "status": st, "deduplicated": dedup,
                  "kinds": [a["kind"] for a in p["actions"]], "n": len(p["actions"]), "tick": tick})
        s = copy.deepcopy(self.state)
        q = s["pending"]
        if st == 200:
            if not dedup:
                q["since_tick"] = tick  # executes now (a crash may have come between saving and posting)
            q["posted"] = True  # deduplicated: it was posted before the crash; results are from since_tick
        elif 400 <= st < 500 and st != 429:
            m = _mission(s, q["mission_no"])
            s["pending"] = None
            _fail(s, m, tick, f"batch {q['key']} rejected with HTTP {st}: {str(body)[:200]}")
        self._flush(s)

    async def _collect(self, tick: int) -> None:
        p = self.state["pending"]
        if p.get("lost"):
            if self.telemetry_tick is None or self.telemetry_tick <= p["since_tick"]:
                if not await self._fetch_telemetry(tick):
                    return
            self._flush(recover(self.state, self.telemetry, tick, self.cfg))
            return
        if tick <= p["since_tick"]:
            return
        st, body = await self.client._send("GET", "/v1/company/events", params={"since_tick": p["since_tick"]})
        res = match_results(p["actions"], body, p["since_tick"]) if st == 200 else []
        if len(res) == len(p["actions"]):
            self._flush(apply_results(self.state, res, tick, self.cfg))
            return
        if tick > p["since_tick"] + RESULT_TIMEOUT_TICKS:
            # Posted (HTTP 200) but its results are gone (the feed keeps 16 ticks). Never re-post: the server's
            # dedup memory is not documented, so a re-post could run a paid step twice. Recover instead.
            s = copy.deepcopy(self.state)
            s["pending"]["lost"] = True
            self.log({"service": "geo_campaign", "event": "results_lost", "key": p["key"], "got": len(res),
                      "want": len(p["actions"]), "tick": tick})
            self._flush(s)

    async def step(self) -> None:
        who = await self._whoami()
        if who is None:
            return
        tick = int(who["tick"])
        p = self.state.get("pending")
        if p:
            if not p["posted"]:
                await self._post_pending(tick)
            else:
                await self._collect(tick)
            return
        await self._refresh_market(tick)
        state, d = next_actions(self.state, self._snap(who), self.cfg)
        if d.kind == "telemetry":
            self._flush(state)
            if not await self._fetch_telemetry(tick):
                return
            state, d = next_actions(self.state, self._snap(who), self.cfg)
        if d.kind != "post":
            self._flush(state)
            return
        errors = [e for a in d.actions for e in dispatcher.validate_action(a, self.spec)]
        if errors or not 1 <= len(d.actions) <= dispatcher.MAX_ACTIONS:
            _fail(state, _mission(state, d.mission_no), tick, f"invalid batch {d.key}: {errors[:3]}")
            self._flush(state)
            return
        state["pending"] = {"key": d.key, "step": d.step, "mission_no": d.mission_no, "actions": d.actions,
                            "since_tick": tick, "posted": False}
        self._flush(state)  # the outbox: saved before the POST
        await self._post_pending(tick)

    async def run_forever(self) -> None:
        self.log({"service": "geo_campaign", "event": "armed", "state_path": self.cfg.state_path,
                  "first_mission_no": self.cfg.first_mission_no, "max_missions": self.cfg.max_missions})
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # a network blip must not kill the loop; the state on disk is consistent
                self.log({"service": "geo_campaign", "event": "error", "error": repr(exc)[:300]})
                await asyncio.sleep(5.0)
            await asyncio.sleep(self.cfg.loop_s)


def status_summary(path: str | None = None) -> dict:
    """Small view of the saved state for /status. Never raises."""
    path = path or os.environ.get("GEO_CAMPAIGN_STATE_PATH", Config.state_path)
    out = {"armed": os.environ.get("GEO_CAMPAIGN_ARMED", "0") == "1"}
    try:
        st = load_state(path) if Path(path).exists() else None
    except Exception as exc:
        return {**out, "error": repr(exc)[:200]}
    if st is None:
        return {**out, "state": None}
    out.update(halted=st.get("halted"), consecutive_failed=st.get("consecutive_failed"),
               pending=(st.get("pending") or {}).get("key"), stranded=st.get("stranded"),
               missions=[{k: m.get(k) for k in ("no", "phase", "rocket_id", "kit_ids", "carry", "cargo_t", "sats", "eta_tick",
                                                "fail_reason", "warnings")} for m in st.get("missions", [])])
    return out


async def run() -> None:
    """Supervisor entry point. Never returns: a returned service shows as exited (unhealthy)."""
    try:
        cfg = Config.from_env()
    except Exception as exc:
        _log({"service": "geo_campaign", "event": "config_error", "level": "CRITICAL", "error": repr(exc)[:300]})
        cfg = None
    if cfg is None or not cfg.armed:
        if cfg is not None:
            _log({"service": "geo_campaign", "event": "unarmed"})
        while True:
            await asyncio.sleep(UNARMED_LOG_EVERY_S)
            _log({"service": "geo_campaign", "event": "unarmed" if cfg else "config_error"})
    from ground_segment.client import Client
    client = Client.from_env()
    try:
        await Runner(client, cfg).run_forever()
    finally:
        await client.aclose()


def main(argv: list[str]) -> int:
    from ground_segment.ingestor import load_env
    load_env()
    cmd = argv[1] if len(argv) > 1 else "run"
    if cmd == "status":
        print(json.dumps(status_summary(), indent=2, default=str))
        return 0
    if cmd == "run":
        asyncio.run(run())
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
