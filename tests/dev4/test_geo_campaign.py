"""GEO campaign runner (ground_segment/geo_campaign.py) against a fake server. No network.

Run: .venv/bin/python -m pytest tests/dev4/test_geo_campaign.py -q
"""
from __future__ import annotations

import asyncio
import json

import pytest

from ground_segment import dispatcher
from ground_segment import geo_campaign as gc

PAID = ("build_assembly", "spot_trade", "refuel_assembly", "draw_credit")


class Crash(Exception):
    pass


class FakeServer:
    """Executes a posted batch on the next tick, like the game: results (ok, summary, created_id, tick) show up
    in /v1/company/events for 16 ticks. Dedupes by idempotency key. Compact telemetry is counted."""

    def __init__(self, cash=2_000_000.0, tick=1000):
        self.tick, self.cash = tick, cash
        self.seen: set[str] = set()
        self.queue: list[tuple[str, list]] = []
        self.results: list[dict] = []
        self.executed: list[dict] = []
        self.posted_keys: list[str] = []
        self.posted_actions: list[dict] = []
        self.telemetry_ticks: list[int] = []
        self.assemblies: dict = {}
        self.kits: dict = {}
        self.inv: dict = {}
        self.next_id = 50000
        self.launch_script: list[str] = []   # "scrub", "need:lox:0.04", "ok"
        self.probe_ok = lambda rnd, kits, mode, tof: mode == "lambert" and tof == 7.2
        self.probe_refusal = None             # callable(rnd) -> summary, overrides the shortfall
        self.probe_round = 0
        self.eta_ticks = 3
        self.deploy_refusals = 0
        self.crash_on_post: tuple[int, str] | None = None  # (n-th post, "before"|"after")
        self.posts = 0
        self.refuse_commodities: set[str] = set()   # spot_trade buys of these are refused

    # ---- client API
    async def whoami(self):
        return 200, {"tick": self.tick, "cash_usd": self.cash, "net_economic_value": 0.0}

    async def post_actions(self, key, actions):
        self.posts += 1
        if self.crash_on_post and self.crash_on_post[0] == self.posts and self.crash_on_post[1] == "before":
            raise Crash("died before the POST reached the server")
        self.posted_keys.append(key)
        self.posted_actions.extend(json.loads(json.dumps(actions)))
        if key in self.seen:
            body = {"queued": 0, "deduplicated": True}
        else:
            self.seen.add(key)
            self.queue.append((key, json.loads(json.dumps(actions))))
            body = {"queued": len(actions), "deduplicated": False}
        if self.crash_on_post and self.crash_on_post[0] == self.posts and self.crash_on_post[1] == "after":
            raise Crash("died after the POST, before saving")
        return 200, body

    async def _send(self, method, path, params=None, **kw):
        if path == "/v1/company/events":
            since = max(int(params["since_tick"]), self.tick - 16)
            return 200, {"action_results": [r for r in self.results if r["tick"] >= since]}
        if path == "/v1/company/telemetry":
            self.telemetry_ticks.append(self.tick)
            return 200, {"assemblies": json.loads(json.dumps(self.assemblies)),
                         "payload_kits": json.loads(json.dumps(self.kits)),
                         "inventories": json.loads(json.dumps(self.inv))}
        raise AssertionError(path)

    # ---- world
    def advance(self, n=1):
        for _ in range(n):
            self.tick += 1
            for a in self.assemblies.values():
                if a.get("arrive_tick") is not None and self.tick >= a["arrive_tick"]:
                    a["in_transit"], a["node_id"], a["arrive_tick"] = False, a.pop("dest"), None
                    for k in self.kits.values():
                        if k.get("on") == a["id"]:
                            k["node_id"] = a["node_id"]
            batch, self.queue = self.queue, []
            for key, actions in batch:
                departed = False
                kinds = [a["kind"] for a in actions]
                if kinds and all(k == "launch_transit" for k in kinds) and actions[0].get("tof_hours"):
                    self.probe_round += 1
                for a in actions:
                    ok, summary, cid = self.execute(a, departed)
                    if a["kind"] == "launch_transit" and ok and a.get("tof_hours"):
                        departed = True
                    if ok:
                        self.executed.append(a)
                    self.results.append({"ok": ok, "summary": summary, "created_id": cid, "tick": self.tick})

    def _new(self, prefix):
        self.next_id += 1
        return f"{prefix}-{self.next_id}"

    def execute(self, a, departed):
        k = a["kind"]
        if k == "build_assembly":
            if a.get("packed"):
                i = self._new("kit")
                self.kits[i] = {"label": a["label"], "node_id": a["node_id"], "blueprint_id": a["blueprint_id"]}
                self.cash -= 146_000
            else:
                i = self._new("asm")
                self.assemblies[i] = {"id": i, "label": a["label"], "node_id": a["node_id"], "health": 1.0,
                                      "in_transit": False}
                self.cash -= 500_000
            return True, f"built {a['label']} ({i})", i
        if k == "spot_trade":
            if a["commodity"] in self.refuse_commodities:
                return False, f"spot_trade refused: no {a['commodity']} offered at {a['node_id']}", None
            node = self.inv.setdefault(a["node_id"], {})
            node[a["commodity"]] = node.get(a["commodity"], 0.0) + a["delta_tonnes"]
            self.cash -= 200 * a["delta_tonnes"]
            return True, f"bought {a['delta_tonnes']:.2f}t {a['commodity']} at {a['node_id']} for $1", None
        if k == "refuel_assembly":
            return True, f"refueled {a['assembly_id']} at earth_alcantara: onboard now 1070.00t total", None
        if k in ("bind_flight_software", "bind_site_autonomy"):
            return True, f"bound program '{a['program_id']}' to {a['assembly_id']}", None
        if k == "draw_credit":
            self.cash += a["amount"]
            return True, f"drew ${a['amount']:.0f} of credit", None
        if k == "scrap_assembly":
            self.assemblies.pop(a["assembly_id"], None)
            return True, f"scrapped {a['assembly_id']}", None
        if k == "deploy_kit":
            if self.deploy_refusals > 0:
                self.deploy_refusals -= 1
                return False, "kit not at a node yet", None
            kit = self.kits.pop(a["kit_id"])
            i = self._new("asm")
            self.assemblies[i] = {"id": i, "label": a["label"], "node_id": kit["node_id"], "health": 1.0,
                                  "in_transit": False}
            return True, f"deployed kit {a['kit_id']} as '{a['label']}' ({i}) at {kit['node_id']}", i
        if k == "launch_transit":
            asm = self.assemblies[a["assembly_id"]]
            if a.get("tof_hours") is None:  # surface launch
                step = self.launch_script.pop(0) if self.launch_script else "ok"
                if step == "scrub":
                    return False, "launch scrubbed: weather at earth_alcantara is scrub; holding on pad", None
                if step.startswith("need:"):
                    _, c, t = step.split(":")
                    return False, f"insufficient {c} at 'earth_alcantara': need {t}t", None
                if step != "ok":
                    return False, step, None
                for c, t in (a.get("cargo") or {}).items():  # the cargo leaves the pad with the rocket
                    pad = self.inv.setdefault("earth_alcantara", {})
                    if pad.get(c, 0.0) < t:
                        return False, f"insufficient {c} at 'earth_alcantara': need {t}t", None
                    pad[c] -= t
                self._move(asm, a, 1)
                return True, f"ORBIT ACHIEVED (flt-1) {asm['label']} -> leo_equatorial, fuel rem 81.2 t", None
            if departed or asm["in_transit"]:
                return False, f"{a['assembly_id']} is already in transit", None
            if self.probe_refusal:
                return False, self.probe_refusal(self.probe_round), None
            if self.probe_ok(self.probe_round, a.get("kits") or [], a["transfer_mode"], a["tof_hours"]):
                self._move(asm, a, self.eta_ticks)
                return True, (f"Lambert departure {a['assembly_id']} -> geo_ring dv 3671 m/s, "
                              f"ETA T{self.tick + self.eta_ticks}"), None
            return False, "insufficient lox at 'leo_equatorial': need 12.5t", None
        raise AssertionError(k)

    def _move(self, asm, a, ticks):
        asm.update(in_transit=True, dest=a["destination_node"], arrive_tick=self.tick + ticks)
        for kid in a.get("kits") or []:
            self.kits[kid]["on"] = asm["id"]
            self.kits[kid]["node_id"] = None


def cfg_for(tmp_path, **kw):
    base = dict(armed=True, kits_per_mission=2, state_path=str(tmp_path / "state.json"), max_missions=1)
    base.update(kw)
    return gc.Config(**base)


def drive(fake, cfg, steps=200, until=None, runner=None, logs=None):
    """Step the runner once per tick. Restarts the runner (fresh from the state file) after a Crash."""
    logs = logs if logs is not None else []
    runner = runner or gc.Runner(fake, cfg, log=logs.append)

    async def go():
        nonlocal runner
        for _ in range(steps):
            try:
                await runner.step()
            except Crash:
                runner = gc.Runner(fake, cfg, log=logs.append)  # the process restarts
            if until and until(runner.state):
                return
            fake.advance()
    asyncio.run(go())
    return runner


def phases(state):
    return [m["phase"] for m in state["missions"]]


def kinds(fake):
    return [a["kind"] for a in fake.executed]


def paid(fake):
    return [json.dumps(a, sort_keys=True) for a in fake.executed if a["kind"] in PAID] + \
        [a["assembly_id"] for a in fake.executed if a["kind"] == "launch_transit"]


# ------------------------------------------------------------------ happy path

def test_happy_path_two_kits_exact_actions(tmp_path):
    fake = FakeServer()
    cfg = cfg_for(tmp_path)
    r = drive(fake, cfg)
    m = r.state["missions"][0]
    assert phases(r.state) == ["DONE"], m
    rocket = m["rocket_id"]
    k1, k2 = m["kit_ids"]["GC5-K1"], m["kit_ids"]["GC5-K2"]
    ex = fake.executed
    assert [a["kind"] for a in ex[:3]] == ["build_assembly"] * 3
    assert ex[0] == {"kind": "build_assembly", "blueprint_id": "bp-42842", "node_id": "earth_alcantara",
                     "label": "GC5-R"}
    assert ex[1] == {"kind": "build_assembly", "blueprint_id": "bp-41578", "node_id": "earth_alcantara",
                     "packed": True, "label": "GC5-K1"}
    assert ex[3:7] == [
        {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "lox", "delta_tonnes": 500.0},
        {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "lox", "delta_tonnes": 367.4},
        {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "lch4", "delta_tonnes": 143.5},
        {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "lh2", "delta_tonnes": 60.56}]
    assert ex[7] == {"kind": "refuel_assembly", "assembly_id": rocket, "lox_tonnes": 866.9, "lch4_tonnes": 143.0,
                     "lh2_tonnes": 60.06}
    assert ex[8] == {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "avionics", "delta_tonnes": 2.0}
    ex = ex[:8] + ex[9:]  # the rest as before the spares, with the cargo on both transits
    assert ex[8:10] == [
        {"kind": "bind_flight_software", "assembly_id": rocket, "phase": "ascent", "program_id": "gnc-47501"},
        {"kind": "bind_site_autonomy", "assembly_id": rocket, "program_id": "edge-43311"}]
    assert ex[10] == {"kind": "launch_transit", "assembly_id": rocket, "destination_node": "leo_equatorial",
                      "launch_azimuth_deg": 90.0, "kits": [k1, k2], "cargo": {"avionics": 2.0}}
    assert "weather_override" not in ex[10]
    assert ex[11] == {"kind": "launch_transit", "assembly_id": rocket, "destination_node": "geo_ring",
                      "tof_hours": 7.2, "transfer_mode": "lambert", "kits": [k1, k2],
                      "cargo": {"avionics": 2.0}}
    s1, s2 = m["sats"]["GC5-S1"], m["sats"]["GC5-S2"]
    assert ex[12:] == [
        {"kind": "deploy_kit", "kit_id": k1, "label": "GC5-S1"}, {"kind": "deploy_kit", "kit_id": k2, "label": "GC5-S2"},
        {"kind": "bind_site_autonomy", "assembly_id": s1, "program_id": "edge-45218"},
        {"kind": "bind_site_autonomy", "assembly_id": s2, "program_id": "edge-45218"},
        {"kind": "scrap_assembly", "assembly_id": rocket}]
    keys = list(dict.fromkeys(fake.posted_keys))
    assert keys == ["geoc5:build:0", "geoc5:fuel:0", "geoc5:spares:0", "geoc5:bind:0", "geoc5:launch:0", "geoc5:probe:0",
                    "geoc5:deploy:0", "geoc5:finalize:0"]
    assert len(fake.posted_keys) == len(keys)  # nothing re-posted
    assert len(fake.telemetry_ticks) == 1      # one look for labels/inventory before building
    on_disk = json.loads((tmp_path / "state.json").read_text())
    assert on_disk["missions"][0]["phase"] == "DONE" and on_disk["pending"] is None
    assert on_disk["missions"][0]["cargo_t"] == 2.0


def test_every_emitted_action_validates_against_the_bundled_schema(tmp_path):
    spec = dispatcher.load_spec(dispatcher.BUNDLED_SCHEMA_PATH)
    fake = FakeServer()
    fake.launch_script = ["scrub", "need:lox:0.04", "ok"]
    fake.deploy_refusals = 1
    cfg = cfg_for(tmp_path, max_credit_usd=500_000.0, mission_budget_usd=2_400_000.0)
    r = drive(fake, cfg)
    assert phases(r.state) == ["DONE"]
    sent = fake.posted_actions
    assert {"draw_credit", "spot_trade", "launch_transit", "deploy_kit"} <= {a["kind"] for a in sent}
    for a in sent:
        assert dispatcher.validate_action(a, spec) == [], a


# ------------------------------------------------------------------ restarts

def _happy_reference(tmp_path):
    fake = FakeServer()
    drive(fake, cfg_for(tmp_path / "ref"))
    return fake


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("nth", range(1, 9))
def test_crash_around_every_post_resumes_without_duplicates(tmp_path, nth, when):
    ref = _happy_reference(tmp_path)
    fake = FakeServer()
    fake.crash_on_post = (nth, when)
    r = drive(fake, cfg_for(tmp_path))
    assert phases(r.state) == ["DONE"]
    assert paid(fake) == paid(ref)
    assert sorted(set(fake.posted_keys)) == sorted(set(ref.posted_keys))  # same keys: a re-post is deduplicated
    assert kinds(fake) == kinds(ref)


@pytest.mark.parametrize("nth", range(1, 9))
def test_long_outage_after_post_recovers_from_telemetry(tmp_path, nth):
    """The process dies right after a POST and stays down 30 ticks: the results have left the 16-tick feed.
    The outcome is recovered from telemetry (labels, position); no paid action runs twice."""
    ref = _happy_reference(tmp_path)
    fake = FakeServer()
    fake.crash_on_post = (nth, "after")
    orig = fake.post_actions

    async def post(key, actions):
        try:
            return await orig(key, actions)
        except Crash:
            fake.advance(30)
            raise
    fake.post_actions = post
    r = drive(fake, cfg_for(tmp_path), steps=300)
    assert phases(r.state) == ["DONE"], r.state["missions"][0]
    assert paid(fake) == paid(ref)
    gaps = [b - a for a, b in zip(fake.telemetry_ticks, fake.telemetry_ticks[1:])]
    assert all(g >= gc.TELEMETRY_MIN_GAP_TICKS for g in gaps), fake.telemetry_ticks


def test_state_file_lost_adopts_existing_assets_by_label(tmp_path):
    fake = FakeServer()
    cfg = cfg_for(tmp_path)
    drive(fake, cfg, until=lambda s: s["missions"] and s["missions"][0]["phase"] == "BUILT")
    built = [a for a in fake.executed if a["kind"] == "build_assembly"]
    (tmp_path / "state.json").unlink()
    fake.seen.clear()  # worst case: the server no longer remembers the keys either
    fake.advance(10)
    r = drive(fake, cfg)
    assert phases(r.state) == ["DONE"]
    assert [a for a in fake.executed if a["kind"] == "build_assembly"] == built


# ------------------------------------------------------------------ refusals

def test_launch_fuel_shortfall_buys_the_named_commodity_and_retries(tmp_path):
    fake = FakeServer()
    fake.launch_script = ["need:lox:0.04", "ok"]
    r = drive(fake, cfg_for(tmp_path))
    assert phases(r.state) == ["DONE"]
    i = next(i for i, k in enumerate(fake.posted_keys) if k.startswith("geoc5:topup"))
    assert fake.posted_keys[i - 1:i + 2] == ["geoc5:launch:0", "geoc5:topup:0", "geoc5:launch:1"]
    topups = [a for a in fake.executed if a["kind"] == "spot_trade"][-1]
    assert topups == {"kind": "spot_trade", "node_id": "earth_alcantara", "commodity": "lox", "delta_tonnes": 1.04}


def test_weather_scrub_retries_on_later_ticks(tmp_path):
    fake = FakeServer()
    fake.launch_script = ["scrub", "scrub", "ok"]
    r = drive(fake, cfg_for(tmp_path))
    assert phases(r.state) == ["DONE"]
    assert [k for k in fake.posted_keys if ":launch:" in k] == ["geoc5:launch:0", "geoc5:launch:1", "geoc5:launch:2"]
    assert r.state["missions"][0]["scrubs"] == 2


def test_unexpected_launch_refusal_fails_the_mission(tmp_path):
    fake = FakeServer()
    fake.launch_script = ["pad occupied by someone else"]
    r = drive(fake, cfg_for(tmp_path))
    m = r.state["missions"][0]
    assert m["phase"] == "FAILED" and "pad occupied" in m["fail_reason"]


def test_probe_rounds_then_one_kit_left_at_the_stopover(tmp_path):
    fake = FakeServer()
    fake.probe_ok = lambda rnd, kits, mode, tof: len(kits) == 1 and mode == "lambert" and tof == 7.2
    logs = []
    r = drive(fake, cfg_for(tmp_path, cargo_avionics_t=0.0), logs=logs)  # no cargo to drop first
    m = r.state["missions"][0]
    assert m["phase"] == "DONE"
    k1, k2 = m["kit_ids"]["GC5-K1"], m["kit_ids"]["GC5-K2"]
    probes = [k for k in dict.fromkeys(fake.posted_keys) if ":probe:" in k]
    assert len(probes) == 7  # 6 rounds with both kits, the 7th with one
    assert r.state["stranded"] == [{"kit_id": k2, "node_id": "leo_equatorial", "from_mission": 5,
                                    "tick": r.state["stranded"][0]["tick"]}]
    assert m["carry"] == [k1] and list(m["sats"]) == ["GC5-S1"]
    assert any(e["event"] == "kit_left_at_stopover" for e in logs)


def test_a_later_mission_picks_up_the_stranded_kit(tmp_path):
    fake = FakeServer()
    fake.probe_ok = lambda rnd, kits, mode, tof: rnd > 7 and mode == "lambert" and tof == 7.2
    cfg = cfg_for(tmp_path, max_missions=2, cargo_avionics_t=0.0)
    r = drive(fake, cfg, steps=400)
    m5, m6 = r.state["missions"]
    assert [m5["phase"], m6["phase"]] == ["DONE", "DONE"]
    stranded = m5["kit_ids"]["GC5-K2"]
    assert stranded in m6["picked_up"] and stranded in m6["carry"]
    assert r.state["stranded"] == []
    assert len(m6["sats"]) == 3


def test_health_too_low_fails_and_strands_the_kits(tmp_path):
    fake = FakeServer()
    fake.probe_refusal = lambda rnd: "assembly health too low (<25%) for transit"
    r = drive(fake, cfg_for(tmp_path))
    m = r.state["missions"][0]
    assert m["phase"] == "FAILED" and "health" in m["fail_reason"]
    assert {x["kit_id"] for x in r.state["stranded"]} == set(m["kit_ids"].values())
    assert r.state["consecutive_failed"] == 1 and not r.state["halted"]


def test_two_consecutive_failures_halt_the_campaign(tmp_path):
    fake = FakeServer()
    fake.launch_script = ["pad on fire", "pad on fire"]
    logs = []
    r = drive(fake, cfg_for(tmp_path, max_missions=3, kits_per_mission=1), logs=logs)
    assert phases(r.state) == ["FAILED", "FAILED"]
    assert r.state["halted"]
    assert any(e["event"] == "CAMPAIGN_HALTED" and e["level"] == "CRITICAL" for e in logs)
    n = len(fake.posted_keys)
    drive(fake, cfg_for(tmp_path, max_missions=3, kits_per_mission=1), steps=20)
    assert len(fake.posted_keys) == n


def test_deploy_refusal_is_retried(tmp_path):
    fake = FakeServer()
    fake.deploy_refusals = 2
    r = drive(fake, cfg_for(tmp_path, kits_per_mission=1))
    assert phases(r.state) == ["DONE"]
    assert [k for k in fake.posted_keys if ":deploy:" in k] == ["geoc5:deploy:0", "geoc5:deploy:1", "geoc5:deploy:2"]


# ------------------------------------------------------------------ repair spares (avionics cargo)

def _transits(fake):
    return [a for a in fake.posted_actions if a["kind"] == "launch_transit"]


def test_spares_buy_refused_still_launches_without_cargo(tmp_path):
    fake = FakeServer()
    fake.refuse_commodities = {"avionics"}
    logs = []
    r = drive(fake, cfg_for(tmp_path), logs=logs)
    m = r.state["missions"][0]
    assert phases(r.state) == ["DONE"] and m["cargo_t"] == 0.0
    assert "geoc5:spares:0" in fake.posted_keys and "geoc5:launch:0" in fake.posted_keys
    assert all("cargo" not in a for a in _transits(fake))
    assert any(e["event"] == "spares_refused" for e in logs)


def test_spares_off_posts_no_buy(tmp_path):
    fake = FakeServer()
    r = drive(fake, cfg_for(tmp_path, cargo_avionics_t=0.0))
    assert phases(r.state) == ["DONE"]
    assert not any(":spares:" in k for k in fake.posted_keys)
    assert all("cargo" not in a for a in _transits(fake))


def test_spares_only_on_the_first_cargo_missions(tmp_path):
    fake = FakeServer(cash=50_000_000.0)
    r = drive(fake, cfg_for(tmp_path, max_missions=3, kits_per_mission=1, cargo_missions=2), steps=600)
    assert phases(r.state) == ["DONE"] * 3
    assert [m["cargo_t"] for m in r.state["missions"]] == [2.0, 2.0, 0.0]
    buys = [a for a in fake.executed if a["kind"] == "spot_trade" and a["commodity"] == "avionics"]
    assert len(buys) == 2


def test_spares_skipped_when_destination_already_stocked(tmp_path):
    fake = FakeServer()
    fake.inv["geo_ring"] = {"avionics": 5.0}
    r = drive(fake, cfg_for(tmp_path))
    assert phases(r.state) == ["DONE"] and r.state["missions"][0]["cargo_t"] == 0.0
    assert not any(":spares:" in k for k in fake.posted_keys)


def test_spares_skipped_when_cash_is_short(tmp_path):
    fake = FakeServer(cash=1_080_000.0)  # ~74k left after build + fuel: under reserve + 2 t x 36k
    r = drive(fake, cfg_for(tmp_path, mission_budget_usd=1_000_000.0))
    assert phases(r.state) == ["DONE"] and r.state["missions"][0]["cargo_t"] == 0.0
    assert not any(":spares:" in k for k in fake.posted_keys)


def test_launch_refused_for_cargo_drops_it_and_launches(tmp_path):
    fake = FakeServer()
    fake.launch_script = ["need:avionics:2.0", "ok"]
    r = drive(fake, cfg_for(tmp_path))
    m = r.state["missions"][0]
    assert phases(r.state) == ["DONE"] and m["cargo_t"] == 0.0
    t = _transits(fake)
    assert t[0]["cargo"] == {"avionics": 2.0} and "cargo" not in t[1]
    assert not any(":topup:" in k for k in fake.posted_keys)


def test_probe_drops_cargo_before_a_kit(tmp_path):
    fake = FakeServer()
    fake.probe_ok = lambda rnd, kits, mode, tof: rnd > 6 and mode == "lambert" and tof == 7.2
    r = drive(fake, cfg_for(tmp_path))
    m = r.state["missions"][0]
    assert phases(r.state) == ["DONE"] and m["cargo_t"] == 0.0
    assert r.state["stranded"] == [] and len(m["carry"]) == 2


# ------------------------------------------------------------------ gates, budget, credit

def test_last_start_tick_respected(tmp_path):
    fake = FakeServer(tick=6401)
    r = drive(fake, cfg_for(tmp_path, last_start_tick=6400), steps=20)
    assert fake.posted_keys == [] and fake.telemetry_ticks == []
    assert all(not m["started"] for m in r.state["missions"])


def test_max_missions_respected(tmp_path):
    fake = FakeServer(cash=50_000_000.0)
    r = drive(fake, cfg_for(tmp_path, max_missions=2, kits_per_mission=1), steps=400)
    assert phases(r.state) == ["DONE", "DONE"]
    assert len([a for a in fake.executed if a["kind"] == "build_assembly"]) == 4


def test_cash_short_without_credit_posts_nothing(tmp_path):
    fake = FakeServer(cash=900_000.0)
    logs = []
    drive(fake, cfg_for(tmp_path), steps=20, logs=logs)
    assert fake.posted_keys == [] and fake.telemetry_ticks == []


def test_credit_drawn_up_to_the_cap_to_reach_the_budget(tmp_path):
    fake = FakeServer(cash=900_000.0)
    r = drive(fake, cfg_for(tmp_path, max_credit_usd=100_000.0))
    assert fake.executed[0] == {"kind": "draw_credit", "amount": 70_000.0}
    assert r.state["credit_drawn_usd"] == 70_000.0
    assert phases(r.state) == ["DONE"]


def test_credit_cap_too_small_draws_nothing(tmp_path):
    fake = FakeServer(cash=900_000.0)
    drive(fake, cfg_for(tmp_path, max_credit_usd=50_000.0), steps=20)
    assert fake.posted_keys == []


def test_core_is_pure_and_waits_for_a_new_tick():
    cfg = gc.Config(armed=True)
    st = gc.new_state()
    snap = {"tick": 100, "cash_usd": 2e6}
    st2, d = gc.next_actions(st, snap, cfg)
    assert d.kind == "telemetry" and st == gc.new_state()
    st2["last_result_tick"] = 100
    assert gc.next_actions(st2, snap, cfg)[1].reason == "waiting for the next tick"


# ------------------------------------------------------------------ unarmed

def test_unarmed_service_posts_nothing(monkeypatch, capsys):
    for k in list(__import__("os").environ):
        if k.startswith("GEO_CAMPAIGN_"):
            monkeypatch.delenv(k)

    def boom(*a, **kw):
        raise AssertionError("unarmed service must not build a client")
    monkeypatch.setattr("ground_segment.client.Client.from_env", boom)
    monkeypatch.setattr(gc, "UNARMED_LOG_EVERY_S", 0.01)

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(gc.run(), timeout=0.1)
    asyncio.run(go())
    assert '"event": "unarmed"' in capsys.readouterr().out


def test_config_from_env():
    cfg = gc.Config.from_env({"GEO_CAMPAIGN_ARMED": "1", "GEO_CAMPAIGN_KITS_PER_MISSION": "3",
                              "GEO_CAMPAIGN_FUEL_JSON": '{"lox": 500, "lch4": 100}',
                              "GEO_CAMPAIGN_ROCKET_BP": "bp-1", "GEO_CAMPAIGN_MAX_CREDIT_USD": "250000"})
    assert cfg.armed and cfg.kits_per_mission == 3 and cfg.fuel == {"lox": 500.0, "lch4": 100.0}
    assert cfg.rocket_bp == "bp-1" and cfg.max_credit_usd == 250_000.0
    assert cfg.cargo_avionics_t == 2.0 and cfg.cargo_missions == 2 and cfg.cargo_avionics_min_geo_t == 4.0
    c2 = gc.Config.from_env({"GEO_CAMPAIGN_CARGO_AVIONICS_T": "3.5", "GEO_CAMPAIGN_CARGO_MISSIONS": "4"})
    assert c2.cargo_avionics_t == 3.5 and c2.cargo_missions == 4
    with pytest.raises(ValueError):
        gc.Config.from_env({"GEO_CAMPAIGN_CARGO_AVIONICS_T": "-1"})
    assert not gc.Config.from_env({"GEO_CAMPAIGN_ARMED": "yes"}).armed
    with pytest.raises(ValueError):
        gc.Config.from_env({"GEO_CAMPAIGN_FUEL_JSON": '{"kerosene": 5}'})


def test_status_summary_reads_the_state_file(tmp_path):
    fake = FakeServer()
    cfg = cfg_for(tmp_path)
    drive(fake, cfg)
    out = gc.status_summary(cfg.state_path)
    assert out["missions"][0]["phase"] == "DONE"
    assert gc.status_summary(str(tmp_path / "missing.json"))["state"] is None
