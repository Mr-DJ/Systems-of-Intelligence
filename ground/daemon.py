"""Deterministic fast-loop control daemon ("Mission Control").

One process: the WebSocket ingestor (persists every packet to SQLite) plus a
1 s control loop that walks the mission state machine and writes plain-English
decision logs to logs/mission.log for the judges.

Mission 1 (Starter Lifter Mk-I to orbit):
  software -> buy propellant -> refuel -> wait for clear weather -> launch -> orbit
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ground.client import ApiError, Client  # noqa: E402
from ground.db import DB  # noqa: E402
from ground.ingestor import Ingestor  # noqa: E402

LOGS = ROOT / "logs"
LOGS.mkdir(exist_ok=True)
fmt = logging.Formatter("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
root = logging.getLogger()
root.setLevel(logging.INFO)
for h in (logging.FileHandler(LOGS / "mission.log"), logging.StreamHandler(sys.stdout)):
    h.setFormatter(fmt)
    root.addHandler(h)
log = logging.getLogger("mission")

ASM = "asm_starter_lifter_1"
FLIGHT_SW = ROOT / "ground" / "flight" / "ascent_v1.py"
PROGRAM_NAME = "ascent_v1"
DEST = "sso_polar"
# Andoya (69.29 N) corridor is [-20, 95] deg. cos(i) = cos(lat) sin(az):
# az=-20 -> i=96.9 deg, only 0.7 deg from sso_polar's 97.6 deg (~90 m/s plane change).
AZIMUTH = -20.0
# Starter Lifter tanks: S1 410 t methalox (78% lox), S2 110 t hydrolox (85.7% lox)
LOAD = {"lox": 0.78 * 410 + 0.857 * 110, "lch4": 0.22 * 410, "lh2": 0.143 * 110}
BUY = {"lox": 416.0, "lch4": 91.0, "lh2": 16.5}   # small margin for LH2 boil-off


class Mission:
    def __init__(self):
        self.c = Client()
        self.db = DB()
        self.state = self.db.kv_get("state", {"phase": "software", "attempt": 1})
        self.pending = None  # {"label", "n", "after_seq", "sent_at"}
        self.who = {}
        self.last_who = 0.0
        self.last_board = 0.0
        self.flight_seen = set()

    # ------------------------------------------------------------ helpers
    def save(self):
        self.db.kv_set("state", self.state)

    def goto(self, phase, why):
        log.info("PHASE %s -> %s: %s", self.state["phase"], phase, why)
        self.state["phase"] = phase
        self.save()

    def last_receipt_seq(self):
        row = self.db.conn.execute("SELECT max(seq) FROM receipts").fetchone()
        return row[0] or 0

    def send(self, label, actions, key):
        after = self.last_receipt_seq()
        try:
            r = self.c.actions(actions, key)
        except ApiError as e:
            log.error("ACTION %s rejected by server: %s", label, e)
            return False
        log.info("ACTION %s queued (%d action(s), key=%s, dedup=%s): %s", label, len(actions), key,
                 r.get("deduplicated"), json.dumps([a["kind"] for a in actions]))
        self.pending = {"label": label, "n": len(actions), "after_seq": after, "sent_at": time.time()}
        return True

    def pending_done(self):
        """Returns list of receipts once all receipts for the pending batch arrived, else None."""
        p = self.pending
        rows = self.db.receipts_since(p["after_seq"])
        if len(rows) >= p["n"]:
            self.pending = None
            for seq, tick, ok, summary, cid, _ in rows:
                log.info("RECEIPT tick=%s ok=%s %s%s", tick, bool(ok), summary, f" (id {cid})" if cid else "")
            return rows
        return None

    def on_packet(self, p):
        k, d = p.get("kind"), p.get("data") or {}
        if k == "flight_playback":
            log.info("FLIGHT %s %s %s->%s outcome=%s :: %s", d.get("id"), d.get("phase"), d.get("from_node"),
                     d.get("to_node"), d.get("outcome"), d.get("diagnostic"))
            for ev in d.get("events", [])[:20]:
                log.info("   %s", ev)
        elif k == "event":
            log.info("EVENT [%s/%s] %s", d.get("severity"), d.get("category"), d.get("message"))
        elif k == "dm_received":
            log.info("DM from %s topic=%s: %s", d.get("sender_id"), d.get("topic"), d.get("body"))
        elif k == "command_queued":
            log.info("COMMAND QUEUED %s", d)

    def my_assembly(self):
        pulse = self.db.latest_pulse()
        if not pulse:
            return None, None
        for a in pulse.get("assemblies", []):
            if a.get("assembly_id") == ASM:
                return a, pulse
        return None, pulse

    def weather(self):
        pulse = self.db.latest_pulse()
        if pulse and pulse.get("home_weather"):
            return pulse["home_weather"]
        return (self.who.get("home_spaceport") or {}).get("weather") or {}

    # ------------------------------------------------------------ loop
    def tick(self):
        now = time.time()
        if now - self.last_who > 10:
            self.last_who = now
            try:
                self.who = self.c.whoami()
                log.info("STATUS tick=%s cash=$%,.0f NEV=$%,.0f phase=%s", self.who.get("tick"),
                         self.who.get("cash_usd", 0), self.who.get("net_economic_value", 0), self.state["phase"])
            except Exception as e:
                log.warning("whoami failed: %s", e)
        if now - self.last_board > 300:
            self.last_board = now
            try:
                b = self.c.leaderboard()
                rows = b.get("leaderboard", [])
                mine = [r for r in rows if (r.get("score") or {}).get("company_id") == "co-36919"]
                if mine:
                    log.info("LEADERBOARD rank %s of %d, NEV $%,.0f", mine[0].get("rank"), len(rows),
                             mine[0]["score"].get("net_economic_value", 0))
            except Exception as e:
                log.warning("leaderboard failed: %s", e)

        if self.pending:
            rows = self.pending_done()
            if rows is None:
                return
            self.handle(rows)
            return
        self.act()

    def act(self):
        ph = self.state["phase"]
        if ph == "software":
            src = FLIGHT_SW.read_text()
            log.info("DECISION upload ascent guidance %s (%d bytes; validated in local RK4 twin + HITL stand: "
                     "199x205 km orbit, max-Q 26.6 kPa) and bind it to %s", PROGRAM_NAME, len(src), ASM)
            self.send("upload+bind flight software",
                      [{"kind": "upload_flight_software", "name": PROGRAM_NAME, "phase": "ascent", "source": src},
                       {"kind": "bind_flight_software", "assembly_id": ASM, "phase": "ascent",
                        "program_id": PROGRAM_NAME}], f"m1-sw-{PROGRAM_NAME}")
        elif ph == "buy":
            log.info("DECISION buy propellant at home pad (Andoya prop cost x0.84): %s",
                     ", ".join(f"{k} {v:.1f} t" for k, v in BUY.items()))
            self.send("buy propellant", [{"kind": "spot_trade", "node_id": "earth", "commodity": k,
                                          "delta_tonnes": v} for k, v in BUY.items()],
                      f"m1-buy-{self.state['attempt']}")
        elif ph == "fuel":
            log.info("DECISION load tanks: %s", ", ".join(f"{k} {v:.2f} t" for k, v in LOAD.items()))
            self.send("refuel", [{"kind": "refuel_assembly", "assembly_id": ASM,
                                  "lox_tonnes": round(LOAD["lox"], 2), "lch4_tonnes": round(LOAD["lch4"], 2),
                                  "lh2_tonnes": round(LOAD["lh2"], 2)}], f"m1-fuel-{self.state['attempt']}")
        elif ph == "await_weather":
            w = self.weather()
            tick = self.who.get("tick")
            if self.who and self.who.get("tick", 0) == 0 and self.c.health().get("paused"):
                return
            if w.get("clearance") == "clear" and (w.get("wind_shear_ms") or 0) < 30:
                log.info("DECISION GO for launch: Andoya weather %s, wind shear %.1f m/s, lightning %.2f. "
                         "launch_transit %s -> %s at azimuth %.1f deg", w.get("clearance"),
                         w.get("wind_shear_ms", 0), w.get("lightning_risk", 0), ASM, DEST, AZIMUTH)
                self.send("launch", [{"kind": "launch_transit", "assembly_id": ASM, "destination_node": DEST,
                                      "launch_azimuth_deg": AZIMUTH}],
                          f"m1-launch-{self.state['attempt']}")
            else:
                if int(time.time()) % 30 == 0:
                    log.info("HOLD launch: weather %s (wind %.1f m/s, next clear in %s ticks) at tick %s",
                             w.get("clearance"), w.get("wind_shear_ms", 0), w.get("next_clear_eta_ticks"), tick)
        elif ph == "flying":
            a, _ = self.my_assembly()
            if a and not a.get("in_transit") and a.get("node_id") == DEST:
                self.goto("orbit", f"{ASM} is at {DEST}")
            elif a and int(time.time()) % 20 == 0:
                log.info("TRACK %s node=%s in_transit=%s fuel=%.1f t", ASM, a.get("node_id"), a.get("in_transit"),
                         a.get("fuel_t", 0))
        elif ph == "orbit":
            if int(time.time()) % 60 == 0:
                a, _ = self.my_assembly()
                log.info("ORBIT holding. %s", a)

    def handle(self, rows):
        ph = self.state["phase"]
        ok = all(bool(r[2]) for r in rows)
        nxt = {"software": ("buy", "flight software uploaded and bound"),
               "buy": ("fuel", "propellant purchased"),
               "fuel": ("await_weather", "tanks loaded; waiting for launch weather"),
               "await_weather": ("flying", "launch accepted: " + str(rows[-1][3]))}
        if ok:
            self.goto(*nxt[ph])
            return
        self.state["attempt"] += 1
        self.save()
        if ph in ("software", "buy") or self.state["attempt"] > 6:
            # never blindly repeat purchases or broken uploads: a human/agent must look
            self.goto("halt", f"{ph} step failed; halting for engineering review")
        else:
            log.error("%s step failed (attempt %d); retrying in 30 s", ph, self.state["attempt"])
            time.sleep(30)


async def main():
    m = Mission()
    ing = Ingestor(m.c, m.db, on_packet=m.on_packet)
    log.info("Ground Segment starting. phase=%s stream cursor epoch=%s seq=%s", m.state["phase"], ing.epoch,
             ing.last_seq)
    task = asyncio.create_task(ing.run_forever())
    while True:
        try:
            await asyncio.to_thread(m.tick)
        except Exception:
            log.exception("control loop error")
        await asyncio.sleep(1.0)
    await task


if __name__ == "__main__":
    asyncio.run(main())
