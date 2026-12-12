"""Ground Segment main process (two-speed architecture, fast side).

  game stream -> Ingestor -> SQLite (state, proposals, missions, workflows, decisions)
  proposers   -> deterministic missions (this process) + Claude agents (ground/agents/strategist.py)
  Governor    -> approves/rejects every proposal with a stored reason
  Executor    -> 1 s fast loop: sends approved proposals, confirms via action_receipt
  Decision log-> logs/decisions.log + `decisions` table (for the judges)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ground.client import Client  # noqa: E402
from ground.db import DB  # noqa: E402
from ground.decisions import DecisionLog  # noqa: E402
from ground.durable import Durable  # noqa: E402
from ground.executor import Executor  # noqa: E402
from ground.governor import CASH_FLOOR_USD, Governor  # noqa: E402
from ground.ingestor import Ingestor  # noqa: E402
from ground.missions import STATION_FRAME, STATION_MODULES, STATION_NAME, ComputeCampaign, OrbitFirstMission  # noqa: E402

LOGS = ROOT / "logs"
LOGS.mkdir(exist_ok=True)
fmt = logging.Formatter("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
root = logging.getLogger()
root.setLevel(logging.INFO)
for h in (logging.FileHandler(LOGS / "mission.log"), logging.StreamHandler(sys.stdout)):
    h.setFormatter(fmt)
    root.addHandler(h)
log = logging.getLogger("ground")

MAX_STATIONS = int(os.environ.get("MAX_STATIONS", "8"))
CAMPAIGN_CASH_NEEDED = 650_000  # start another station campaign only with this much above the floor


class Ground:
    def __init__(self):
        self.c = Client()
        self.db = DB()
        self.who = {}
        self.last_who = 0.0
        self.last_status = 0.0
        self.paused_cache = (0.0, True)
        self.dlog = DecisionLog(self.db, lambda: (self.db.latest_pulse() or {}).get("tick"))
        self.durable = Durable(self.db)
        cat_path = ROOT / "data" / "catalog.json"
        if not cat_path.exists():
            cat_path.write_text(json.dumps(self.c.catalog()))
        catalog = json.loads(cat_path.read_text())
        starter = (self.db.kv_get("starter_bp") or self._starter_bp())
        self.gov = Governor(self.db, catalog, starter, self.cash)
        self.exe = Executor(self.c, self.db, self.dlog)
        self._seed()
        self.missions = [OrbitFirstMission(self.db, self.durable, self.dlog, self.weather, self.paused)]
        for n in range(2, int(self.db.kv_get("campaigns", 1)) + 1):
            self.missions.append(ComputeCampaign(n, self.db, self.durable, self.dlog, self.weather, self.paused))

    def _starter_bp(self):
        p = Path("/private/tmp/claude-501/s/761247050743/scratchpad/telem.json")
        bp = json.loads(p.read_text())["blueprints"]["bp_starter_lifter_mk1"] if p.exists() else None
        if bp:
            self.db.kv_set("starter_bp", bp)
        return bp

    def _seed(self):
        """Adopt the results of mission 1, which flew under the earlier single-daemon build."""
        if self.db.kv_get("seeded_v2"):
            return
        spec = {"frame": STATION_FRAME, "modules": STATION_MODULES}
        self.db.kv_set("blueprints", {STATION_NAME: spec, "bp-36941": spec, "_id": "bp-36941"})
        old = self.db.kv_get("state", {})
        if old.get("phase") == "operate":
            self.durable.start("mission-orbit-first-1", "orbit_first", "operate",
                               {"attempt": 1, "ids": {"blueprint": "bp-36941", "build_kit": "kit-36943",
                                                      "deploy": "asm-36949", "await_weather": "trn-36948"}})
            self.dlog("ground", "NOTE", "adopted mission 1 (orbit reached tick 7, Compute-Station-1 asm-36949 "
                                        "operating at sso_polar) into the durable workflow store")
        self.db.kv_set("seeded_v2", True)

    # ---------------- shared state helpers ----------------
    def cash(self):
        p = self.db.latest_pulse()
        return p.get("cash") if p else self.who.get("cash_usd")

    def weather(self):
        p = self.db.latest_pulse()
        if p and p.get("home_weather"):
            return p["home_weather"]
        return (self.who.get("home_spaceport") or {}).get("weather") or {}

    def paused(self):
        t, v = self.paused_cache
        if time.time() - t > 5:
            try:
                v = bool(self.c.health().get("paused"))
            except Exception:
                v = True
            self.paused_cache = (time.time(), v)
        return v

    def assembly(self, asm_id):
        p = self.db.latest_pulse() or {}
        for a in p.get("assemblies", []):
            if a.get("assembly_id") == asm_id:
                return a
        return None

    # ---------------- loops ----------------
    def govern(self):
        for p in self.db.proposals("pending", 20):
            ok, why = self.gov.review(p)
            self.db.update_proposal(p["id"], status="approved" if ok else "rejected", verdict=why)
            self.dlog("governor", "VERDICT", ("APPROVE " if ok else "REJECT ") + f"{p['title']} ({p['source']}): {why}",
                      p["id"])

    def schedule_campaigns(self):
        active = [m for m in self.missions if m.state not in ("operate", "halt")]
        if any(m.state == "halt" for m in self.missions[1:]):
            return  # a halted campaign needs review before any new spend
        if active or len(self.missions) >= MAX_STATIONS or self.paused():
            return
        cash = self.cash() or 0
        if cash < CASH_FLOOR_USD + CAMPAIGN_CASH_NEEDED:
            return
        n = len(self.missions) + 1
        self.db.kv_set("campaigns", n)
        self.dlog("ground", "NOTE", f"starting campaign {n}: cash ${cash:,.0f} covers another lifter + compute "
                                    f"station (~$460k) above the ${CASH_FLOOR_USD:,.0f} floor")
        self.missions.append(ComputeCampaign(n, self.db, self.durable, self.dlog, self.weather, self.paused))

    def status(self):
        now = time.time()
        if now - self.last_who > 15:
            self.last_who = now
            try:
                self.who = self.c.whoami()
            except Exception as e:
                log.warning("whoami failed: %s", e)
        if now - self.last_status > 30:
            self.last_status = now
            p = self.db.latest_pulse() or {}
            st = {
                "tick": p.get("tick"), "cash": p.get("cash"), "nev": self.who.get("net_economic_value"),
                "compute_revenue": p.get("orbital_compute_revenue_usd"),
                "beamed_revenue": p.get("beamed_power_revenue_usd"),
                "missions": {m.wf: m.state for m in self.missions},
                "assemblies": [(a.get("label"), a.get("node_id"), a.get("link_tier"), a.get("bus_temp_k"),
                                a.get("has_fault")) for a in p.get("assemblies", [])],
            }
            (LOGS / "status.json").write_text(json.dumps(st, indent=1))
            log.info("STATUS tick=%s cash=$%s NEV=$%s compute_rev=$%s missions=%s", st["tick"],
                     f"{st['cash'] or 0:,.0f}", f"{st['nev'] or 0:,.0f}", f"{st['compute_revenue'] or 0:,.0f}",
                     st["missions"])

    def on_packet(self, p):
        k, d = p.get("kind"), p.get("data") or {}
        if k == "flight_playback":
            self.dlog("stream", "NOTE", f"FLIGHT {d.get('id')} {d.get('assembly_label')} {d.get('from_node')}->"
                                        f"{d.get('to_node')} {d.get('outcome')}: {d.get('diagnostic')}")
        elif k == "event":
            log.info("EVENT [%s/%s] %s", d.get("severity"), d.get("category"), d.get("message"))
        elif k == "dm_received":
            log.info("DM from %s topic=%s: %s", d.get("sender_id"), d.get("topic"), d.get("body"))

    def tick(self):
        self.status()
        self.govern()
        self.exe.tick()
        for m in self.missions:
            m.tick(self.assembly)
        self.schedule_campaigns()


def single_instance_lock():
    """Refuse to start a second daemon on the same token (duplicate orders / receipt mixups)."""
    import fcntl
    f = open(ROOT / "data" / "daemon.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another ground daemon is already running on this machine; refusing to start")
    f.write(str(os.getpid()))
    f.flush()
    return f


async def main():
    _lock = single_instance_lock()  # noqa: F841
    g = Ground()
    ing = Ingestor(g.c, g.db, on_packet=g.on_packet)
    g.dlog("ground", "NOTE", f"Ground Segment v2 up: missions={ {m.wf: m.state for m in g.missions} }, "
                             f"stream cursor epoch={ing.epoch} seq={ing.last_seq}")
    asyncio.create_task(ing.run_forever())
    while True:
        try:
            await asyncio.to_thread(g.tick)
        except Exception:
            log.exception("fast loop error")
        await asyncio.sleep(1.0)


if __name__ == "__main__":
    asyncio.run(main())
