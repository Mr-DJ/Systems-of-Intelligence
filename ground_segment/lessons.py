"""Lessons loop: recorded outcomes -> deterministic lessons -> `decisions` -> the strategist's prompt.

Reads only our own DB (action_receipts, event packets in stream_packets, flight_logs). No network, no LLM.
Every number in a lesson is copied from the recorded text or columns; nothing is estimated (#82).
The strategist reads `recent()`; plain code (the governor) still approves every action.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

ACTOR = "lessons"
PERI_RULE_KM = 145.0
PERI_MARGIN_KM = 10.0


@dataclass(frozen=True)
class Lesson:
    kind: str
    ref: str    # stable dedup key, e.g. lesson:insufficient_propellant:leo_return:lox
    tick: int | None
    fact: str
    rule: str = ""  # empty = fact-only (an outcome we have no tested rule for yet)

    def line(self) -> str:
        return self.fact + (f" -> rule: {self.rule}" if self.rule else "")


def _one_line(text, n: int = 220) -> str:
    return " ".join(str(text or "").split())[:n]


def _short_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"[\d.]+", "#", text.lower()).encode()).hexdigest()[:10]


def _node(text: str) -> str | None:
    m = re.search(r"\bat (?:node )?([a-z][a-z0-9_]*_[a-z0-9_]+)", text)
    return m.group(1) if m else None


def _asm(text: str) -> str | None:
    m = re.search(r"\b(asm[-_][A-Za-z0-9_-]+)", text)
    return m.group(1) if m else None


# ------------------------------------------------------------------ refused action receipts
def lesson_from_refusal(tick, reason: str) -> Lesson:
    reason = _one_line(reason)
    low = reason.lower()
    fact = f"tick {tick}: action refused: {reason}"
    m = re.search(r"insufficient (\w+) at ([a-z0-9_]+)", low)
    if m:
        prop, node = m.group(1), m.group(2)
        return Lesson("insufficient_propellant", f"lesson:insufficient_propellant:{node}:{prop}", tick, fact,
                      f"after an ascent, check fuel_{prop}_t before any orbital leg (refuel at {node} first)")
    if "no owned earth pad" in low or "max_auto_pad_fee" in low:
        return Lesson("pad_fee", "lesson:pad_fee:earth", tick, fact,
                      "raise max_auto_pad_fee_usd above the pad's fee, or launch from a pad we own")
    if "vacuum-shipyard only" in low or "vacuum shipyard only" in low:
        bp = re.search(r"\b(bp[-_][a-z0-9_-]+|[a-z0-9_]+_mk[-_]?[a-z0-9]+)", low)
        key = bp.group(1) if bp else _short_hash(reason)
        return Lesson("vacuum_shipyard_only", f"lesson:vacuum_shipyard_only:{key}", tick, fact,
                      "this blueprint can only be built at a vacuum shipyard: do not order it on Earth")
    return Lesson("refusal", f"lesson:refusal:{_short_hash(reason)}", tick, fact)


# ------------------------------------------------------------------ event packets
WARN_SEVERITIES = {"warning", "critical", "error", "alert", "fatal"}


def lesson_from_event(tick, data: dict) -> Lesson | None:
    if not isinstance(data, dict):
        return None
    cat = _one_line(data.get("category"), 60)
    msg = _one_line(data.get("message"))
    text = f"{cat} {msg}"
    low, up = text.lower(), text.upper()
    where = _node(msg) or _asm(msg) or "unknown"
    fact = f"tick {tick}: {cat or 'event'}: {msg}"
    if "KESSLER" in up or "DEGRADED BELOW 40% HEALTH" in up:
        return Lesson("collision", f"lesson:collision:{where}", tick, fact,
                      f"avoid parking at {where} while collision_risk_pct is high")
    if "THERMAL RUNAWAY" in up or cat.lower() == "thermal_runaway":
        return Lesson("thermal_runaway", f"lesson:thermal_runaway:{where}", tick, fact,
                      f"before parking hardware at {where}, check bus_temp_k and heat rejection; cut duty early")
    if "subsystem_fault" in low or "TELEMETRY ANOMALY" in up:
        if "coolant_loop" in low and "leak" in low:
            return Lesson("coolant_leak", f"lesson:coolant_leak:{where}", tick, fact,
                          "on a coolant_loop leak, isolate the loop at once")
        if "thermal_bus" in low:
            return Lesson("thermal_bus_fault", f"lesson:thermal_bus_fault:{where}", tick, fact,
                          "on a thermal_bus fault, throttle duty until the bus recovers")
        return Lesson("subsystem_fault", f"lesson:subsystem_fault:{_short_hash(text)}", tick, fact)
    if str(data.get("severity", "")).lower() in WARN_SEVERITIES:
        return Lesson("event", f"lesson:event:{_short_hash(text)}", tick, fact)
    return None


# ------------------------------------------------------------------ flight logs
def lesson_from_flight(row) -> Lesson:
    fid, tick, phase, outcome = row["flight_id"], row["tick"], row["phase"], row["outcome"]
    peri = row["achieved_periapsis_m"]
    fact = f"tick {tick}: flight {fid} ({phase}) outcome {outcome}"
    if peri is not None:
        peri_km = peri / 1000.0
        fact += f", periapsis {peri_km:.1f} km"
        if abs(peri_km - PERI_RULE_KM) < PERI_MARGIN_KM:
            return Lesson("periapsis_margin", f"lesson:periapsis_margin:{fid}", tick, fact,
                          f"periapsis {peri_km:.1f} km is within {PERI_MARGIN_KM:.0f} km of the "
                          f"{PERI_RULE_KM:.0f} km rule: aim higher before flying this program again")
    diag = _one_line(row["diagnostic"], 120)
    if diag:
        fact += f" ({diag})"
    return Lesson("flight", f"lesson:flight:{fid}", tick, fact)


# ------------------------------------------------------------------ DB pass
def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def extract(conn, since_seq: int = 0) -> list[Lesson]:
    """Turn recorded outcomes with seq > since_seq (receipts, events) and all flight logs into lessons.
    Deterministic; malformed rows are skipped, never raised."""
    t = _tables(conn)
    out: list[Lesson] = []
    if "action_receipts" in t:
        for r in conn.execute("SELECT tick, summary, payload_json FROM action_receipts "
                              "WHERE ok = 0 AND seq > ? ORDER BY tick, seq", (since_seq,)):
            reason = r[1]
            if not reason:
                try:
                    p = json.loads(r[2] or "{}")
                    reason = (p.get("error") or p.get("reason") or p.get("message")) if isinstance(p, dict) else None
                except (ValueError, TypeError):
                    reason = None
            if reason:
                out.append(lesson_from_refusal(r[0], str(reason)))
    if "stream_packets" in t:
        for r in conn.execute("SELECT tick, payload_json FROM stream_packets WHERE kind = 'event' AND seq > ? "
                              "ORDER BY tick, seq", (since_seq,)):
            try:
                data = json.loads(r[1])
            except (ValueError, TypeError):
                continue
            les = lesson_from_event(r[0], data)
            if les:
                out.append(les)
    if "flight_logs" in t:
        prev = conn.row_factory
        conn.row_factory = None
        try:
            cols = ("flight_id", "tick", "phase", "outcome", "diagnostic", "achieved_periapsis_m")
            for r in conn.execute(f"SELECT {', '.join(cols)} FROM flight_logs ORDER BY tick, flight_id"):
                out.append(lesson_from_flight(dict(zip(cols, r))))
        finally:
            conn.row_factory = prev
    return out


def record(conn, lessons: list[Lesson]) -> int:
    """Insert new lessons into `decisions` (actor='lessons', kind='lesson', ref=dedup key). Idempotent.
    Returns the number inserted."""
    have = {r[0] for r in conn.execute("SELECT ref FROM decisions WHERE actor = ? AND kind = 'lesson'", (ACTOR,))}
    n = 0
    for les in lessons:
        if les.ref in have:
            continue
        conn.execute("INSERT INTO decisions (tick, actor, kind, ref, message) VALUES (?,?,'lesson',?,?)",
                     (les.tick, ACTOR, les.ref, les.line()[:1000]))
        have.add(les.ref)
        n += 1
    conn.commit()
    return n


def recent(conn, limit: int = 12) -> list[str]:
    """Latest distinct lessons, newest first, one short line each (for the strategist's prompt)."""
    rows = conn.execute("SELECT message, MAX(id) AS last_id FROM decisions WHERE actor = ? AND kind = 'lesson' "
                        "GROUP BY message ORDER BY last_id DESC LIMIT ?", (ACTOR, limit))
    return [_one_line(r[0], 300) for r in rows]
