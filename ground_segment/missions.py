"""Launch missions as a state machine stored in the `missions` table.

    PLANNED -> FUELED -> AWAITING_WEATHER -> LAUNCHED -> IN_TRANSIT -> ARRIVED -> DEPLOYED
                     with `onward`: ... IN_TRANSIT -> AT_STOPOVER -> LAUNCHED -> IN_TRANSIT -> ARRIVED ...
                                   any failed or timed-out batch -> HOLD   (a person resumes it)
                                   a failed flight               -> FAILED

A mission only moves on what the stream told us: batch outcomes (from `action_receipt` packets) and
`telemetry_pulse` / `flight_playback` data in the DB. State is saved in the same DB, so a restarted
daemon carries on from where it was and never repeats a purchase.

Money and safety rules enforced here:
  * the paid steps ("fuel", "launch", "onward") are sent only after a person approves that step for that
    mission; "onward" can be approved before launch, so the stop at the first node is as short as possible;
  * no fuel purchase below the cash floor;
  * launch only when home weather is `clear`; `weather_override` is never sent;
  * nothing is retried automatically: a failed or unanswered batch parks the mission in HOLD.

Mission data (JSON):
  assembly_id, destination_node, launch_azimuth_deg          required
  fuel        {"lox": t, "lch4": t, "lh2": t}                 tonnes loaded into the tanks
  buy         {"lox": t, ...}                                 tonnes bought first (default: same as fuel)
  program_id  flight program bound for ascent before launch   optional
  kits        ["kit-..."]                                     carried on the launch, optional
  tof_hours, transfer_mode                                    passed to launch_transit when set
  onward      {"destination_node", "tof_hours", "transfer_mode"?, "assembly_id"?, "depart_tick"?,
               "windows"?: [{"depart_tick", "tof_hours"}, ...], "lead_ticks"? (default 1)}
              second leg: `destination_node` above is then a stopover, and this transfer is sent from it.
              craft_program (edge id, optional): bound to the craft at the stopover when the wait for
              depart_tick is 28 ticks or more, so it keeps cool and dodges debris while it waits.
              `assembly_id`: the craft's id after staging, followed from the burn on. `depart_tick` (or
              `windows`): the burn is sent only `lead_ticks` before a departure tick, never late; when every
              window is past the mission goes to HOLD. The launch then also waits for the "onward" approval, unless stopover_wait_ok is true
  deploy_kit, deploy_label, site_program                      unpack a kit at the final node, then bind autonomy
  cash_floor  minimum cash to keep                            default CASH_FLOOR

CLI (never sends anything itself; the armed daemon does):
  python -m ground_segment.missions add <mission_id> '<json>'
  python -m ground_segment.missions approve <mission_id> fuel|launch|onward
  python -m ground_segment.missions resume <mission_id>
  python -m ground_segment.missions windows <mission_id> '[{"depart_tick": N, "tof_hours": H}, ...]'
  python -m ground_segment.missions list
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

from .dispatcher import MAX_SPOT_TRADE_T, QUARANTINE_TICKS, RECEIPT_TIMEOUT_TICKS, Resolved

ROOT = Path(__file__).resolve().parent.parent
CASH_FLOOR = 500_000.0
MISSING_ASSEMBLY_TICKS = 40
# The bind is tried only when the window is this far away: an unanswered bind times out and then
# quarantines the outbox, and all of that must be over before the onward burn is due.
BIND_AT_STOPOVER_MIN_WAIT = RECEIPT_TIMEOUT_TICKS + QUARANTINE_TICKS + 4
STOPOVER_MISSING_TICKS = 5  # a craft gone from telemetry at the stopover was most likely destroyed there
PAID_STEPS = ("fuel", "launch", "onward")
ACTIVE = ("PLANNED", "FUELED", "AWAITING_WEATHER", "LAUNCHED", "IN_TRANSIT", "AT_STOPOVER", "ARRIVED")
GOOD_FLIGHT = ("success", "orbit_achieved")
MIN_PERIAPSIS_M = 145_000  # PHYSICS_SPEC minimum stable periapsis
PROPELLANTS = ("lox", "lch4", "lh2", "rp1", "xenon")


@dataclass(frozen=True)
class Mission:
    mission_id: str
    state: str
    data: dict = field(default_factory=dict)
    attempts: int = 0
    kind: str = "launch"


@dataclass(frozen=True)
class Step:
    """A batch the mission wants sent now."""
    name: str
    actions: list[dict]


def _hold(m: Mission, reason: str) -> Mission:
    return replace(m, state="HOLD", attempts=m.attempts + 1, data={**m.data, "hold_from": m.state, "hold_reason": reason})


def _assembly(snapshot: dict, assembly_id: str) -> dict | None:
    return next((a for a in snapshot.get("assemblies", []) if a.get("assembly_id") == assembly_id), None)


def _craft(snapshot: dict, d: dict) -> dict | None:
    """The vehicle in telemetry. On the way to and at the stopover it may already carry the onward
    leg's assembly id (whether the server renames it before or after the burn is not known)."""
    asm = _assembly(snapshot, _craft_id(d))
    other = (d.get("onward") or {}).get("assembly_id")
    return asm or (_assembly(snapshot, other) if other and not d.get("onward_sent") else None)


def _final_node(d: dict) -> str:
    """Where the mission ends: the onward leg's destination when there is one."""
    return (d.get("onward") or {}).get("destination_node") or d["destination_node"]


def _target_node(d: dict) -> str:
    """The node the craft is flying to now: the stopover until the onward burn has been sent."""
    return _final_node(d) if d.get("onward_sent") else d["destination_node"]


def _craft_id(d: dict) -> str:
    """The assembly the mission follows: the onward leg's own id once that burn is sent, if it names one."""
    return ((d.get("onward") or {}).get("assembly_id") if d.get("onward_sent") else None) or d["assembly_id"]


def _windows(leg: dict) -> list[tuple[int, float]]:
    """The onward leg's departure windows as (tick to send on, tof_hours), earliest first.
    `windows` is a list of {"depart_tick", "tof_hours"}; a single `depart_tick` uses the leg's own
    `tof_hours`. The burn is sent `lead_ticks` (default 1) before the departure tick, because an action
    posted during one tick executes on the next."""
    lead = int(leg.get("lead_ticks", 1))
    if leg.get("windows"):
        found = [(int(w["depart_tick"]) - lead, float(w["tof_hours"])) for w in leg["windows"]]
    elif leg.get("depart_tick") is not None:
        found = [(int(leg["depart_tick"]) - lead, float(leg["tof_hours"]))]
    else:
        found = []
    return sorted(found)


def _next_window(leg: dict, tick: int) -> tuple[int, float] | None:
    return next((w for w in _windows(leg) if w[0] >= tick), None)


def window_missed(m: Mission, tick: int) -> bool:
    """True when a craft at the stopover has departure windows and all of them are past."""
    leg = m.data.get("onward") or {}
    return m.state == "AT_STOPOVER" and bool(_windows(leg)) and _next_window(leg, tick) is None


def _fuel_actions(d: dict) -> list[dict]:
    actions = []
    for commodity, tonnes in d.get("buy", d.get("fuel", {})).items():
        left = float(tonnes)
        while left > 1e-9:  # the server caps one spot_trade at 500 t
            part = min(left, MAX_SPOT_TRADE_T)
            actions.append({"kind": "spot_trade", "node_id": "earth", "commodity": commodity, "delta_tonnes": part})
            left -= part
    refuel = {"kind": "refuel_assembly", "assembly_id": d["assembly_id"]}
    refuel.update({f"{c}_tonnes": float(t) for c, t in d.get("fuel", {}).items() if c in PROPELLANTS and t > 0})
    actions.append(refuel)
    if d.get("program_id"):
        actions.append({"kind": "bind_flight_software", "assembly_id": d["assembly_id"], "phase": "ascent",
                        "program_id": d["program_id"]})
    return actions


def next_step(m: Mission, snapshot: dict) -> Step | None:
    """The batch to send for this mission now, or None if it has to wait."""
    d = m.data
    approved = d.get("approved", [])
    if m.state == "PLANNED":
        if "fuel" in approved and snapshot.get("cash", 0.0) >= d.get("cash_floor", CASH_FLOOR):
            return Step("fuel", _fuel_actions(d))
    elif m.state == "AWAITING_WEATHER":
        clear = (snapshot.get("home_weather") or {}).get("clearance") == "clear"
        # A craft waiting at the stopover for a person is exposed to debris there, so with an onward leg
        # the launch goes only once the onward burn is approved too (or the wait is accepted explicitly).
        onward_ready = not d.get("onward") or "onward" in approved or d.get("stopover_wait_ok")
        if "launch" in approved and clear and onward_ready:
            launch = {"kind": "launch_transit", "assembly_id": d["assembly_id"],
                      "destination_node": d["destination_node"], "launch_azimuth_deg": float(d["launch_azimuth_deg"])}
            if d.get("kits"):
                launch["kits"] = list(d["kits"])
            if d.get("tof_hours") is not None:  # required by the server for orbital and inter-body transfers
                launch["tof_hours"] = float(d["tof_hours"])
            if d.get("transfer_mode"):
                launch["transfer_mode"] = d["transfer_mode"]
            return Step("launch", [launch])
    elif m.state == "AT_STOPOVER":
        leg, tick = d["onward"], snapshot.get("tick", 0)
        timed = bool(_windows(leg))
        window = _next_window(leg, tick)  # (tick to send on, tof_hours), or None when every window is past
        # A craft left waiting with no site program overheats and stops dodging debris (our own stream,
        # #41). If the window is still some ticks away, bind one to the craft first. It is a free action.
        wait = window[0] - tick if window else 0
        if d.get("craft_program") and not d.get("craft_bind") and wait >= BIND_AT_STOPOVER_MIN_WAIT:
            # the same id the onward burn will address
            return Step("bind-craft", [{"kind": "bind_site_autonomy",
                                        "assembly_id": leg.get("assembly_id") or d["assembly_id"],
                                        "program_id": d["craft_program"]}])
        # With a window the burn goes on its tick only: the server solves the transfer at the tick the
        # burn executes, and one tick late costs more than twice the delta-v (#54). A missed window is
        # never sent; MissionPolicy holds the mission instead. Without a window it goes at once.
        if "onward" in approved and (not timed or (window is not None and window[0] == tick)):
            burn = {"kind": "launch_transit", "assembly_id": leg.get("assembly_id") or d["assembly_id"],
                    "destination_node": leg["destination_node"],
                    "tof_hours": window[1] if timed else float(leg["tof_hours"])}
            if leg.get("transfer_mode"):
                burn["transfer_mode"] = leg["transfer_mode"]
            return Step("onward", [burn])
    elif m.state == "ARRIVED" and d.get("deploy_kit"):
        if not d.get("kit_deployed"):
            deploy = {"kind": "deploy_kit", "kit_id": d["deploy_kit"]}
            if d.get("deploy_label"):
                deploy["label"] = d["deploy_label"]
            return Step("deploy", [deploy])
        # Bind autonomy to the real assembly id seen in telemetry, never to an id taken from a receipt
        # (a queued receipt's created_id is a qcmd-* command id).
        site = next((a for a in snapshot.get("assemblies", [])
                     if a.get("label") == d.get("deploy_label") and a.get("node_id") == _final_node(d)), None)
        if d.get("site_program") and site:
            return Step("bind-site", [{"kind": "bind_site_autonomy", "assembly_id": site["assembly_id"],
                                       "program_id": d["site_program"]}])
    return None


def on_batch(m: Mission, step: str, outcome: str, receipts: tuple[dict, ...] = ()) -> Mission:
    """The mission after one of its batches resolved (done | failed | timeout)."""
    if step == "bind-craft":  # never a reason to stop: the onward burn matters more than the bind
        return replace(m, data={**m.data, "craft_bind": outcome})
    if outcome != "done":
        why = "; ".join(r.get("summary") or "" for r in receipts if not r.get("ok")) or "no receipt"
        return _hold(m, f"{step} {outcome}: {why}")
    d = m.data
    if step == "fuel" and m.state == "PLANNED":
        return replace(m, state="FUELED")
    if step == "launch" and m.state == "AWAITING_WEATHER":
        return replace(m, state="LAUNCHED", data={**d, "transit_id": receipts[-1].get("created_id") if receipts else None,
                                                  "launched_tick": receipts[-1].get("tick") if receipts else None})
    if step == "onward" and m.state == "AT_STOPOVER":
        return replace(m, state="LAUNCHED", data={**d, "onward_sent": True,
                                                  "launched_tick": receipts[-1].get("tick") if receipts else None})
    if step == "deploy" and m.state == "ARRIVED":
        d = {**d, "kit_deployed": True}
        return replace(m, state="ARRIVED" if d.get("site_program") else "DEPLOYED", data=d)
    if step == "bind-site" and m.state == "ARRIVED":
        return replace(m, state="DEPLOYED")
    return m


def on_telemetry(m: Mission, snapshot: dict, flight_outcome: str | None = None) -> Mission:
    """The mission after a new telemetry pulse (and the latest flight result since launch, if any)."""
    d = m.data
    if m.state == "FUELED":
        return replace(m, state="AWAITING_WEATHER")
    if m.state in ("LAUNCHED", "IN_TRANSIT"):
        asm = _craft(snapshot, d)
        if asm and not asm.get("in_transit") and asm.get("node_id") == _target_node(d):
            if d.get("onward") and not d.get("onward_sent"):
                return replace(m, state="AT_STOPOVER", data={**d, "stopover_tick": snapshot["tick"]})
            return replace(m, state="ARRIVED")
        if flight_outcome is not None and flight_outcome not in GOOD_FLIGHT:
            return replace(m, state="FAILED", data={**d, "failure": f"flight outcome {flight_outcome}"})
        if asm and asm.get("in_transit"):
            return replace(m, state="IN_TRANSIT")
        if asm is None and snapshot["tick"] - (d.get("launched_tick") or snapshot["tick"]) > MISSING_ASSEMBLY_TICKS:
            return _hold(m, "assembly missing from telemetry after launch")
    if m.state == "AT_STOPOVER":
        gone = _craft(snapshot, d) is None
        if gone and snapshot["tick"] - d.get("stopover_tick", snapshot["tick"]) > STOPOVER_MISSING_TICKS:
            return _hold(m, "assembly missing from telemetry at the stopover")
    if m.state == "ARRIVED" and not d.get("deploy_kit"):
        return replace(m, state="DEPLOYED")
    return m


# ---------------------------------------------------------------- storage

def load(conn: sqlite3.Connection, mission_id: str) -> Mission | None:
    row = conn.execute("SELECT mission_id, state, data_json, attempts, kind FROM missions WHERE mission_id = ?",
                       (mission_id,)).fetchone()
    return Mission(row[0], row[1], json.loads(row[2]), row[3], row[4]) if row else None


def active(conn: sqlite3.Connection) -> list[Mission]:
    marks = ",".join("?" * len(ACTIVE))
    rows = conn.execute(f"SELECT mission_id FROM missions WHERE kind = 'launch' AND state IN ({marks}) "
                        "ORDER BY rowid", ACTIVE).fetchall()
    return [load(conn, r[0]) for r in rows]


def save(conn: sqlite3.Connection, m: Mission, tick: int | None = None) -> None:
    with conn:
        conn.execute(
            "INSERT INTO missions (mission_id, kind, state, data_json, attempts, updated_tick) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(mission_id) DO UPDATE SET state = excluded.state, data_json = excluded.data_json, "
            "attempts = excluded.attempts, updated_tick = excluded.updated_tick, updated_at = CURRENT_TIMESTAMP",
            (m.mission_id, m.kind, m.state, json.dumps(m.data, sort_keys=True), m.attempts, tick))


def add(conn: sqlite3.Connection, mission_id: str, data: dict) -> Mission:
    """Create a PLANNED mission. Adding an existing id changes nothing."""
    missing = [k for k in ("assembly_id", "destination_node", "launch_azimuth_deg") if k not in data]
    if missing:
        raise ValueError(f"mission data is missing {missing}")
    if data.get("site_program") and not (data.get("deploy_kit") and data.get("deploy_label")):
        raise ValueError("site_program needs deploy_kit and deploy_label: autonomy is bound to the assembly "
                         "found in telemetry by that label")
    if "onward" in data and not all(k in (data["onward"] or {}) for k in ("destination_node", "tof_hours")):
        raise ValueError("onward needs destination_node and tof_hours (the server has no transfer solver)")
    existing = load(conn, mission_id)
    if existing:
        return existing
    m = Mission(mission_id, "PLANNED", {**data, "approved": list(data.get("approved", []))})
    save(conn, m)
    return m


def approve(conn: sqlite3.Connection, mission_id: str, step: str) -> Mission:
    if step not in PAID_STEPS:
        raise ValueError(f"step must be one of {PAID_STEPS}")
    m = load(conn, mission_id)
    if m is None:
        raise ValueError(f"no mission {mission_id!r}")
    m = replace(m, data={**m.data, "approved": sorted(set(m.data.get("approved", [])) | {step})})
    save(conn, m)
    return m


def set_windows(conn: sqlite3.Connection, mission_id: str, windows: list[dict]) -> Mission:
    """Replace the onward leg's departure windows (after a replan). Works on a HOLD mission too."""
    m = load(conn, mission_id)
    if m is None or not m.data.get("onward"):
        raise ValueError(f"mission {mission_id!r} has no onward leg")
    if not windows or not all("depart_tick" in w and "tof_hours" in w for w in windows):
        raise ValueError("each window needs depart_tick and tof_hours")
    m = replace(m, data={**m.data, "onward": {**m.data["onward"], "windows": list(windows)}})
    save(conn, m)
    return m


def resume(conn: sqlite3.Connection, mission_id: str) -> Mission:
    """Put a HOLD mission back where it stopped. The step's approval is cleared: a person approves it again."""
    m = load(conn, mission_id)
    if m is None or m.state != "HOLD":
        raise ValueError(f"mission {mission_id!r} is not on HOLD")
    step = {"PLANNED": "fuel", "AWAITING_WEATHER": "launch", "AT_STOPOVER": "onward"}.get(m.data.get("hold_from"))
    data = {k: v for k, v in m.data.items() if k not in ("hold_from", "hold_reason")}
    data["approved"] = [s for s in data.get("approved", []) if s != step]
    m = replace(m, state=m.data.get("hold_from", "PLANNED"), data=data)
    save(conn, m)
    return m


# ---------------------------------------------------------------- daemon policy

class MissionPolicy:
    """Plugs the state machine into the daemon's tick."""

    def decide(self, snapshot: dict, conn: sqlite3.Connection) -> list:
        from .daemon import Intent
        intents = []
        for m in active(conn):
            m = self._catch_up(conn, m, snapshot["tick"])
            if m.state not in ACTIVE:
                continue
            moved = on_telemetry(m, snapshot, self._flight_outcome(conn, m))
            if moved != m:
                save(conn, moved, snapshot["tick"])
                self._warn_if_stuck_at_stopover(conn, m, moved, snapshot["tick"])
            busy = conn.execute("SELECT 1 FROM actions_sent WHERE mission = ? AND outcome IS NULL",
                                (m.mission_id,)).fetchone()
            step = None if busy else next_step(moved, snapshot)
            if not busy and step is None and window_missed(moved, snapshot["tick"]):
                held = _hold(moved, "the onward window was missed; a late burn is not sent. Replan the "
                                    "transfer, set onward.windows, then resume")
                save(conn, held, snapshot["tick"])
                self._warn_if_stuck_at_stopover(conn, moved, held, snapshot["tick"])
                continue
            if step:
                intents.append(Intent(moved.mission_id, step.name, step.actions))
        return intents

    def on_resolved(self, resolved: Resolved, conn: sqlite3.Connection) -> None:
        m = load(conn, resolved.mission)
        if m is None or resolved.key in m.data.get("applied", []):
            return
        before = m
        m = on_batch(m, resolved.step, resolved.outcome, resolved.receipts)
        m = replace(m, data={**m.data, "applied": m.data.get("applied", []) + [resolved.key]})
        tick = resolved.receipts[-1].get("tick") if resolved.receipts else None
        save(conn, m, tick)
        self._warn_if_stuck_at_stopover(conn, before, m, tick)

    @staticmethod
    def _warn_if_stuck_at_stopover(conn: sqlite3.Connection, before: Mission, after: Mission, tick: int | None) -> None:
        if before.state == "AT_STOPOVER" and after.state == "HOLD":
            from .daemon import alert
            from .dispatcher import stream_tick
            alert(conn, tick or stream_tick(conn) or 0, after.mission_id,
                  f"mission {after.mission_id} is on HOLD at the stopover {after.data['destination_node']}: "
                  f"{after.data.get('hold_reason')}. The craft is waiting there until a person resumes it")

    @staticmethod
    def _catch_up(conn: sqlite3.Connection, m: Mission, tick: int) -> Mission:
        """Apply batches that resolved but whose outcome never reached the mission (a crash between
        `reconcile` and `on_resolved`). Without this a done fuel batch would be bought again and a
        failed one retried automatically. Receipts are not kept in `actions_sent`, so they are empty here."""
        applied = m.data.get("applied", [])
        rows = conn.execute("SELECT idempotency_key, step, outcome FROM actions_sent "
                            "WHERE mission = ? AND outcome IS NOT NULL ORDER BY rowid", (m.mission_id,)).fetchall()
        for key, step, outcome in rows:
            if key not in applied:
                before = m
                m = on_batch(m, step, outcome)
                MissionPolicy._warn_if_stuck_at_stopover(conn, before, m, tick)
                applied = applied + [key]
                m = replace(m, data={**m.data, "applied": applied})
                save(conn, m, tick)
        return m

    @staticmethod
    def _flight_outcome(conn: sqlite3.Connection, m: Mission) -> str | None:
        if m.state not in ("LAUNCHED", "IN_TRANSIT") or m.data.get("launched_tick") is None:
            return None
        row = conn.execute("SELECT outcome, achieved_periapsis_m FROM flight_logs WHERE assembly_id = ? "
                           "AND phase = 'ascent' AND tick >= ? ORDER BY tick DESC LIMIT 1",
                           (m.data["assembly_id"], m.data["launched_tick"])).fetchone()
        if row is None:
            return None
        # The docs list no failure strings, so a stable orbit counts as success whatever the wording.
        return GOOD_FLIGHT[0] if (row[1] or 0) >= MIN_PERIAPSIS_M else row[0]


def main(argv: list[str]) -> int:
    from .ingestor import load_env, open_db
    load_env()
    conn = open_db(os.environ.get("DB_PATH", str(ROOT / "ground_segment.db")))
    cmd, args = (argv[0], argv[1:]) if argv else ("list", [])
    if cmd == "add":
        m = add(conn, args[0], json.loads(args[1]))
    elif cmd == "approve":
        m = approve(conn, args[0], args[1])
    elif cmd == "resume":
        m = resume(conn, args[0])
    elif cmd == "windows":
        m = set_windows(conn, args[0], json.loads(args[1]))
    elif cmd == "list":
        for row in conn.execute("SELECT mission_id, state, attempts, data_json FROM missions ORDER BY rowid"):
            print(f"{row[0]}  {row[1]}  attempts={row[2]}  {row[3]}")
        return 0
    else:
        print(__doc__)
        return 2
    print(f"{m.mission_id}  {m.state}  {json.dumps(m.data, sort_keys=True)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
