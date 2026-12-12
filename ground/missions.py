"""Deterministic seed mission: Starter Lifter to orbit carrying a Compute Station kit.

Runs as a durable workflow. Each state proposes one batch (through the governor),
and advances only when the executor marks that proposal done from verified
action_receipts, or (for arrival) when telemetry_pulse shows the vehicle at the
destination. Works with the Claude agents down.
"""
from __future__ import annotations

import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ASM = "asm_starter_lifter_1"
HOME = "earth_andoya"
DEST = "sso_polar"
# Andoya (69.29 N) corridor [-20, 95] deg; cos(i)=cos(lat)sin(az): az=-20 -> i=96.9 deg,
# 0.7 deg from sso_polar's 97.6 deg (~90 m/s plane change).
AZIMUTH = -20.0
FLIGHT_SW = ROOT / "ground" / "flight" / "ascent_v1.py"
PROGRAM_NAME = "ascent_v1"
SITE_SW = ROOT / "ground" / "flight" / "site_compute_v2.py"
SITE_NAME = "compute_v2"  # v2 adds coolant-leak loop isolation FDIR
LOAD = {"lox": 0.78 * 410 + 0.857 * 110, "lch4": 0.22 * 410, "lh2": 0.143 * 110}
BUY = {"lox": 416.0, "lch4": 91.0, "lh2": 16.5}
STATION_NAME = "Compute Station Mk-I"
STATION_FRAME = "frame_orbital"
STATION_MODULES = ["compute_cluster", "solar_array", "solar_array", "solar_array", "battery_bank", "radiator",
                   "radiator"]
KIT_LABEL = "compute-kit-1"
STATION_LABEL = "Compute-Station-1"
WF = "mission-orbit-first-1"


class OrbitFirstMission:
    """States: software -> site_sw -> blueprint -> build_kit -> buy -> fuel -> await_weather -> flying
    -> deploy -> bind_site -> operate (or halt)."""

    def __init__(self, db, durable, dlog, weather_fn, paused_fn):
        self.db, self.durable, self.dlog = db, durable, dlog
        self.weather, self.paused = weather_fn, paused_fn
        self.wf = WF
        self.n = 1
        self.state, self.data = durable.start(WF, "orbit_first", "software", {"attempt": 1})
        self._last_hold = 0.0

    @property
    def asm(self):
        return ASM

    def ids(self):
        return self.data.setdefault("ids", {})

    def steps(self):
        a = self.data.get("attempt", 1)
        kit = self.ids().get("build_kit") or KIT_LABEL
        st = self.ids().get("deploy") or STATION_LABEL
        return {
            "software": ("Upload ascent guidance ascent_v1 and bind it to the Starter Lifter. Validated in our local "
                         "RK4 twin and on the paid HITL stand: 199x205 km orbit, max-Q 26.6 kPa, also qualified "
                         "with 12.5 t payload.",
                         lambda: [{"kind": "upload_flight_software", "name": PROGRAM_NAME, "phase": "ascent",
                                   "source": FLIGHT_SW.read_text()},
                                  {"kind": "bind_flight_software", "assembly_id": ASM, "phase": "ascent",
                                   "program_id": PROGRAM_NAME}], f"m1-sw-{PROGRAM_NAME}", "site_sw"),
            "site_sw": ("Upload compute-station edge autonomy (keeps 180 kWe cluster in its 218-335 K window, "
                        "guards battery, handles SEL/SEU faults). step_site is mandatory for orbital compute.",
                        lambda: [{"kind": "upload_site_autonomy", "name": SITE_NAME, "source": SITE_SW.read_text()}],
                        f"m1-site-{SITE_NAME}", "blueprint"),
            "blueprint": ("Register 'Compute Station Mk-I' (11.95 t, ~$185k): 4.5 PFLOP cluster + 3x120 kW solar + "
                          "850 kWh battery + 2x180 kW radiators. Orbital compute sells at ~$620/PFLOP-tick, so "
                          "payback is well under 100 ticks; it fits the lifter's 13.5 t cargo bay.",
                          lambda: [{"kind": "register_blueprint", "name": STATION_NAME, "frame": STATION_FRAME,
                                    "modules": STATION_MODULES}], "m1-bp-compute-1", "build_kit"),
            "build_kit": ("Build the station as a packed PayloadKit at Andoya so it rides the very first launch "
                          "(no second rocket needed).",
                          lambda: [{"kind": "build_assembly",
                                    "blueprint_id": self.ids().get("blueprint", STATION_NAME), "node_id": HOME,
                                    "packed": True, "label": KIT_LABEL}], "m1-kit-1", "buy"),
            "buy": ("Buy launch propellant at home (Andoya prop price x0.84): lox 416 t, lch4 91 t, lh2 16.5 t "
                    "(~$65k). No RP-1: our stages are methalox/hydrolox.",
                    lambda: [{"kind": "spot_trade", "node_id": "earth", "commodity": k, "delta_tonnes": v}
                             for k, v in BUY.items()], "m1-buy-1", "fuel"),
            "fuel": ("Load tanks: S1 410 t methalox + S2 110 t hydrolox.",
                     lambda: [{"kind": "refuel_assembly", "assembly_id": ASM, "lox_tonnes": round(LOAD["lox"], 2),
                               "lch4_tonnes": round(LOAD["lch4"], 2), "lh2_tonnes": round(LOAD["lh2"], 2)}],
                     f"m1-fuel-{a}", "await_weather"),
            "await_weather": (f"Launch {ASM} -> {DEST} at azimuth {AZIMUTH} deg with the compute kit, weather is GO.",
                              self.launch_actions, f"m1-launch-{a}", "flying"),
            "deploy": (f"Unpack the compute kit at {DEST}.",
                       lambda: [{"kind": "deploy_kit", "kit_id": kit, "label": STATION_LABEL}], "m1-deploy-1",
                       "bind_site"),
            "bind_site": ("Bind edge autonomy to the station and enable compute at full duty.",
                          lambda: [{"kind": "bind_site_autonomy", "assembly_id": st, "program_id": SITE_NAME},
                                   {"kind": "set_policy", "assembly_id": st, "enabled": True, "duty_cycle": 1.0}],
                          "m1-bind-1", "operate"),
        }

    def launch_actions(self):
        if self.paused():
            return None
        w = self.weather()
        if w.get("clearance") == "clear" and (w.get("wind_shear_ms") or 0) < 30:
            return [{"kind": "launch_transit", "assembly_id": ASM, "destination_node": DEST,
                     "launch_azimuth_deg": AZIMUTH, "kits": [self.ids().get("build_kit") or KIT_LABEL]}]
        if time.time() - self._last_hold > 30:
            self._last_hold = time.time()
            self.dlog("mission", "NOTE", f"launch HOLD: Andoya weather {w.get('clearance')}, wind "
                                         f"{w.get('wind_shear_ms', 0):.1f} m/s, next clear in "
                                         f"{w.get('next_clear_eta_ticks')} ticks")
        return None

    def goto(self, to, evidence):
        self.dlog("mission", "PHASE", f"{self.state} -> {to}: {evidence}")
        self.data = self.durable.transition(self.wf, to, evidence, self.data)
        self.state = to

    def tick(self, assembly_fn):
        table = self.steps()
        if self.state in table:
            pid = self.data.get("proposal")
            if pid:
                p = self.db.proposal(pid)
                if p["status"] == "done":
                    import json
                    res = json.loads(p["result"] or "[]")
                    cid = next((r["created_id"] for r in reversed(res) if r.get("created_id")), None)
                    if cid:
                        self.ids()[self.state] = cid
                    if self.state == "blueprint":
                        bps = self.db.kv_get("blueprints", {})
                        spec = {"frame": STATION_FRAME, "modules": STATION_MODULES}
                        bps[STATION_NAME] = spec
                        if cid:
                            bps[cid] = spec
                            bps["_id"] = cid
                        self.db.kv_set("blueprints", bps)
                    self.data.pop("proposal", None)
                    self.data["attempt"] = 1
                    self.goto(table[self.state][3], f"proposal #{pid} confirmed by receipt"
                              + (f", created {cid}" if cid else ""))
                elif p["status"] in ("rejected", "failed"):
                    self.data.pop("proposal", None)
                    self.data["attempt"] = self.data.get("attempt", 1) + 1
                    if self.state in ("buy", "build_kit", "build_lifter", "software", "blueprint") or self.data["attempt"] > 6:
                        self.goto("halt", f"proposal #{pid} {p['status']}: {p['verdict'] or p['result']}")
                    else:
                        self.dlog("mission", "NOTE", f"proposal #{pid} {p['status']}; will retry "
                                                     f"(attempt {self.data['attempt']})")
                        self.durable.transition(self.wf, self.state, f"retry after #{pid} {p['status']}", self.data)
                return
            why, build, key, _ = table[self.state]
            actions = build()
            if not actions:
                return
            if self.state == "blueprint":  # let the governor price the kit build that follows
                bps = self.db.kv_get("blueprints", {})
                bps[STATION_NAME] = {"frame": STATION_FRAME, "modules": STATION_MODULES}
                self.db.kv_set("blueprints", bps)
            src = f"mission:compute-{self.n}"
            pid, new = self.db.propose(src, f"{self.wf}/{self.state}", why, actions, key,
                                       mission=self.wf, step=self.state)
            if new:
                self.dlog(src, "PROPOSE", why, pid)
            self.data["proposal"] = pid
            self.durable.transition(self.wf, self.state, f"proposed #{pid}", self.data)
        elif self.state == "flying":
            a = assembly_fn(self.asm)
            if a and not a.get("in_transit") and a.get("node_id") == DEST:
                self.goto("deploy", f"telemetry_pulse shows {self.asm} at {DEST}")


class ComputeCampaign(OrbitFirstMission):
    """Repeatable campaign n>=2: buy a new Starter Lifter, build another Compute Station kit,
    fly it to sso_polar and switch it on. Reuses uploaded programs and the registered blueprint."""

    def __init__(self, n, db, durable, dlog, weather_fn, paused_fn):
        self.n = n
        self.wf = f"mission-compute-{n}"
        self.db, self.durable, self.dlog = db, durable, dlog
        self.weather, self.paused = weather_fn, paused_fn
        self.state, self.data = durable.start(self.wf, "compute_campaign", "build_lifter", {"attempt": 1})
        self._last_hold = 0.0

    @property
    def asm(self):
        return self.ids().get("build_lifter")

    def steps(self):
        n, a = self.n, self.data.get("attempt", 1)
        asm = self.asm
        kit = self.ids().get("build_kit") or f"compute-kit-{n}"
        st = self.ids().get("deploy") or f"Compute-Station-{n}"
        bp = (self.db.kv_get("blueprints", {}).get("_id") or STATION_NAME)
        return {
            "build_lifter": (f"Campaign {n}: buy Starter Lifter #{n} at Andoya (~$190k). Station #1 earns "
                             f"~$2.8k/tick, so each extra lifter+station (~$460k all-in) pays back in ~170 ticks.",
                             lambda: [{"kind": "build_assembly", "blueprint_id": "bp_starter_lifter_mk1",
                                       "node_id": HOME, "label": f"Lifter-{n}"}], f"c{n}-lifter", "bind_sw"),
            "bind_sw": ("Bind qualified ascent_v1 guidance to the new lifter.",
                        lambda: [{"kind": "bind_flight_software", "assembly_id": asm, "phase": "ascent",
                                  "program_id": PROGRAM_NAME}], f"c{n}-bind-sw", "build_kit"),
            "build_kit": (f"Build Compute Station kit #{n} (packed, ~$176k).",
                          lambda: [{"kind": "build_assembly", "blueprint_id": bp, "node_id": HOME, "packed": True,
                                    "label": f"compute-kit-{n}"}], f"c{n}-kit", "buy"),
            "buy": ("Buy one launch load of methalox/hydrolox propellant (~$92k).",
                    lambda: [{"kind": "spot_trade", "node_id": "earth", "commodity": k, "delta_tonnes": v}
                             for k, v in BUY.items()], f"c{n}-buy", "fuel"),
            "fuel": ("Load tanks: S1 410 t methalox + S2 110 t hydrolox.",
                     lambda: [{"kind": "refuel_assembly", "assembly_id": asm, "lox_tonnes": round(LOAD["lox"], 2),
                               "lch4_tonnes": round(LOAD["lch4"], 2), "lh2_tonnes": round(LOAD["lh2"], 2)}],
                     f"c{n}-fuel-{a}", "await_weather"),
            "await_weather": (f"Launch Lifter-{n} -> {DEST} at azimuth {AZIMUTH} deg with kit #{n}; weather GO.",
                              self.launch_actions, f"c{n}-launch-{a}", "flying"),
            "deploy": (f"Unpack compute kit #{n} at {DEST}.",
                       lambda: [{"kind": "deploy_kit", "kit_id": kit, "label": f"Compute-Station-{n}"}],
                       f"c{n}-deploy", "bind_site"),
            "bind_site": (f"Bind {SITE_NAME} edge autonomy to Compute-Station-{n} and run compute at full duty.",
                          lambda: [{"kind": "bind_site_autonomy", "assembly_id": st, "program_id": SITE_NAME},
                                   {"kind": "set_policy", "assembly_id": st, "enabled": True, "duty_cycle": 1.0},
                                   # the spent lifter stays in orbit and counts toward NEV: give it thermal FDIR too
                                   {"kind": "bind_site_autonomy", "assembly_id": asm, "program_id": SITE_NAME}],
                          f"c{n}-bind-site", "operate"),
        }

    def launch_actions(self):
        if self.paused():
            return None
        w = self.weather()
        if w.get("clearance") == "clear" and (w.get("wind_shear_ms") or 0) < 30:
            return [{"kind": "launch_transit", "assembly_id": self.asm, "destination_node": DEST,
                     "launch_azimuth_deg": AZIMUTH, "kits": [self.ids().get("build_kit") or f"compute-kit-{self.n}"]}]
        if time.time() - self._last_hold > 30:
            self._last_hold = time.time()
            self.dlog(f"mission:compute-{self.n}", "NOTE", f"launch HOLD: Andoya weather {w.get('clearance')}, "
                      f"wind {w.get('wind_shear_ms', 0):.1f} m/s, next clear in {w.get('next_clear_eta_ticks')} ticks")
        return None
