"""Randomized, seeded search over event sequences for the control loop's safety invariants.

Each seed builds one or two missions, then drives the daemon tick by tick (pulse -> tick_once -> send_once,
as `Ground` in test_missions.py does) through random events: approvals, weather, cash, server answers,
receipts on time / late / never / failing / out of order / duplicated / queued for a comms pass, the craft
moving or vanishing, a stream epoch change, a crash and restart on the same DB, and a person resuming a
HOLD mission. After every tick the invariants below are checked against the HTTP bodies actually posted
and the DB. A failing seed reproduces with `-k "seed and <n>]"`.

    1 a paid step is posted only if it was approved when it was recorded
    2 a paid step is never run by the server twice for one mission, unless a person resumed it in between
    3 no Earth launch is posted on a tick whose latest pulse had non-clear weather; no weather_override
    4 an onward burn with windows is posted only on a window's send tick
    5 every body has a non-empty key, and one key never carries different actions
    6 at most one batch holds the outbox; nothing is posted during a quarantine
    7 nothing is posted for a HOLD / FAILED / DEPLOYED mission until a person resumes it
    8 every posted action validates against the bundled schema
    9 tick_once / send_once never raise

Invariants broken on main are pinned by the xfail tests at the bottom and left out of the per-seed check
(KNOWN_BROKEN), so the suite stays green and still catches any new break of the others.
"""
import asyncio
import json
import random
from collections import defaultdict

import httpx
import pytest

from ground_segment import daemon, dispatcher
from ground_segment import missions as ms
from ground_segment.client import Client
from ground_segment.ingestor import open_db
from ground_segment.missions import MissionPolicy

SPEC = dispatcher.load_spec(dispatcher.BUNDLED_SCHEMA_PATH)
SEEDS = range(300)
PAD, STOP, FINAL = "earth_kourou", "leo_return", "lunar_orbit"
STOPPED = ("HOLD", "FAILED", "DEPLOYED")

# Invariants a seed may break because of a bug that is pinned below by an xfail test.
KNOWN_BROKEN = {3, 4}
QUARANTINE_TICKS = 16  # own copy, so a change to dispatcher.QUARANTINE_TICKS is caught, not mirrored


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(daemon, "log", lambda *a, **k: None)


class Stream:
    """What the ingestor writes (same as conftest's `stream`, but owned by the world)."""

    def __init__(self, db):
        self.db, self.epoch, self.seq = db, 0, 0

    def _next(self):
        self.seq += 1
        self.db.execute("INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?)",
                        (self.epoch, self.seq))

    def receipt(self, tick, ok=True, summary="", created_id=None, command_id=None, execute_tick=None):
        with self.db:
            self._next()
            self.db.execute("INSERT INTO action_receipts (stream_epoch, seq, tick, ok, created_id, summary, "
                            "command_id, execute_tick, payload_json) VALUES (?,?,?,?,?,?,?,?,'{}')",
                            (self.epoch, self.seq, tick, int(ok), created_id, summary, command_id, execute_tick))

    def pulse(self, tick, **data):
        with self.db:
            self._next()
            self.db.execute("INSERT INTO stream_packets (stream_epoch, seq, tick, kind, payload_json) "
                            "VALUES (?,?,?,?,?)", (self.epoch, self.seq, tick, "telemetry_pulse",
                                                   json.dumps({"tick": tick, **data})))

    def new_epoch(self):
        self.epoch, self.seq = self.epoch + 1, 0
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, 0)",
                            (self.epoch,))


def wording(a: dict, n: int) -> tuple[str, str | None]:
    """An ok receipt for this action, in the live server's wording."""
    k = a["kind"]
    if k == "spot_trade":
        return f"bought {a['delta_tonnes']:.2f}t {a['commodity']} at {PAD} for $1 ($133/t)", None
    if k == "refuel_assembly":
        return f"refueled {a['assembly_id']} at {PAD}: onboard now 1.00t total", None
    if k in ("bind_flight_software", "bind_site_autonomy"):
        return f"bound Edge Site Autonomy '{a['program_id']}' (edge-{n}) to {a['assembly_id']}", None
    if k == "deploy_kit":
        return f"deployed kit {a['kit_id']} as '{a.get('label', 'x')}' (asm-site) at {FINAL}", None
    if k == "launch_transit":
        return f"ORBIT ACHIEVED (flt-{n})", f"tr-{n}"
    return "ok", None


class World:
    """One seeded run: the fake server, the fake game, the person at the console, and the checks."""

    def __init__(self, seed: int, ticks: int | None = None, foreign: bool = False):
        self.rng = random.Random(seed)
        self.db = open_db(":memory:")
        self.stream = Stream(self.db)
        self.foreign = foreign
        self.findings: list[tuple[int, int, str]] = []  # (invariant, tick, detail)
        self.key_actions: dict[str, list] = {}
        self.server_keys: set[str] = set()
        self.due: list[tuple[int, dict]] = []  # (tick to deliver, receipt kwargs)
        self.epoch_of = defaultdict(int)  # mission -> how many times a person resumed it
        self.ran = defaultdict(set)  # (mission, step, resume epoch) -> keys the server executed
        self.approved_ok: set[str] = set()
        self.pos: dict[str, str] = {}
        self.n = 0
        self.tick = 0
        self.weather = "clear"
        self.ticks = ticks if ticks is not None else self.rng.randint(150, 300)
        self.restart()

    # ------------------------------------------------------------ daemon lifecycle

    def restart(self):
        """A crash: every in-memory object is thrown away; only the DB survives."""
        if getattr(self, "loop", None):
            self.loop.close()
        self.loop = asyncio.new_event_loop()
        self.policy = MissionPolicy()
        self.client = Client("https://example.test", "sr-test", transport=httpx.MockTransport(self.handle),
                             backoff_s=())

    # ------------------------------------------------------------ setup

    def add_missions(self):
        r = self.rng
        for i in range(r.choice([1, 1, 2])):
            mid, asm = f"m{i}", f"asm-{i + 1}"
            d = {"assembly_id": asm, "destination_node": STOP, "launch_azimuth_deg": 90.0,
                 "fuel": {"lox": r.choice([50.0, 700.0]), "lch4": 100.0}}
            if r.random() < 0.3:
                d["program_id"] = "gnc-1"
            if r.random() < 0.5:
                d["tof_hours"] = 5.0
            if r.random() < 0.5:
                d["onward"] = {"destination_node": FINAL, "tof_hours": 72.0}
                if r.random() < 0.8:
                    d["onward"]["windows"] = [{"depart_tick": r.randint(20, self.ticks), "tof_hours": 70.0 + j}
                                              for j in range(r.randint(1, 3))]
                if r.random() < 0.5:
                    d["onward"]["assembly_id"] = f"{asm}b"
                if r.random() < 0.4:
                    d["craft_program"] = "edge-c"
                if r.random() < 0.3:
                    d["stopover_wait_ok"] = True
            if r.random() < 0.4:
                d.update(kits=[f"kit-{i}"], deploy_kit=f"kit-{i}", deploy_label=f"Site-{i}")
                if r.random() < 0.5:
                    d["site_program"] = "edge-s"
            if r.random() < 0.3:
                d["approved"] = r.sample(ms.PAID_STEPS, r.randint(1, 3))
            ms.add(self.db, mid, d)
            self.pos[mid] = "pad"

    # ------------------------------------------------------------ the fake server

    def handle(self, request):
        body = json.loads(request.content)
        key, actions = body.get("idempotency_key"), body.get("actions")
        self.on_post(key, actions)
        answer = self.answer
        if answer == "429":
            return httpx.Response(429, json={"error": "rate limited"})
        runs = answer in ("200", "wrong") or (answer in ("500", "transport") and self.rng.random() < 0.5)
        if runs:
            self.server_runs(key, actions[:-1] if answer == "wrong" and len(actions) > 1 else actions)
        if answer == "500":
            return httpx.Response(500, text="internal error")
        if answer == "transport":
            raise httpx.ConnectError("connection reset", request=request)
        queued = len(actions) - 1 if answer == "wrong" else len(actions)
        return httpx.Response(200, json={"ok": True, "queued": queued, **({"deduplicated": True} if self.dedup else {})})

    def server_runs(self, key, actions):
        self.dedup = key in self.server_keys
        if self.dedup:
            return
        self.server_keys.add(key)
        row = self.db.execute("SELECT mission, step FROM actions_sent WHERE idempotency_key = ?", (key,)).fetchone()
        if row and row[1] in ms.PAID_STEPS:
            self.ran[(row[0], row[1], self.epoch_of[row[0]])].add(key)
        self.schedule_receipts(actions)

    def schedule_receipts(self, actions):
        r, t = self.rng, self.tick + 1
        mode = r.choices(["ontime", "late", "never", "fail", "shuffle", "dup", "queued", "foreign"],
                         [45, 15, 8, 8, 6, 6, 8, 4 if self.foreign else 0])[0]
        out = []
        for a in actions:
            self.n += 1
            summary, created = wording(a, self.n)
            out.append({"ok": True, "summary": summary, "created_id": created})
        if mode == "never":
            return
        if mode == "fail":
            out[r.randrange(len(out))] = {"ok": False, "summary": "insufficient funds", "created_id": None}
        if mode == "shuffle":
            r.shuffle(out)
        if mode == "dup":
            out.insert(r.randrange(len(out) + 1), dict(r.choice(out)))
        if mode == "foreign":
            out.insert(0, {"ok": True, "summary": f"bought 5.00t lox at {PAD} for $665 ($133/t)", "created_id": None})
        at = t + (r.randint(2, 14) if mode == "late" else 0)
        for rec in out:
            if mode == "queued":
                ex = at + r.randint(2, 12)
                self.n += 1
                self.due.append((at, {"ok": True, "summary": "queued for comms pass", "created_id": f"qcmd-{self.n}",
                                      "command_id": f"qcmd-{self.n}", "execute_tick": ex}))
                if r.random() < 0.85:
                    self.due.append((ex, rec))
            else:
                self.due.append((at, rec))

    # ------------------------------------------------------------ the fake game

    def assemblies(self):
        out = []
        for m in ms.active(self.db) + self.stopped():
            d, pos = m.data, self.pos.get(m.mission_id, "pad")
            if pos == "gone":
                continue
            node = {"pad": PAD, "transit": None, "stopover": STOP, "dest": ms._final_node(d)}[pos]
            ids = [d["assembly_id"]] + ([d["onward"]["assembly_id"]] if (d.get("onward") or {}).get("assembly_id") else [])
            out += [{"assembly_id": i, "node_id": node, "in_transit": pos == "transit"} for i in ids]
            if pos == "dest" and d.get("deploy_label") and self.rng.random() < 0.7:
                out.append({"assembly_id": f"asm-site-{m.mission_id}", "label": d["deploy_label"],
                            "node_id": ms._final_node(d), "in_transit": False})
        return out

    def stopped(self):
        return [ms.load(self.db, r[0]) for r in
                self.db.execute("SELECT mission_id FROM missions WHERE state NOT IN (%s)" % ",".join("?" * len(ms.ACTIVE)),
                                ms.ACTIVE).fetchall()]

    def person(self):
        r = self.rng
        for m in ms.active(self.db) + self.stopped():
            if r.random() < 0.04:
                ms.approve(self.db, m.mission_id, r.choice(ms.PAID_STEPS))
            if m.state == "HOLD" and r.random() < 0.05:
                if m.data.get("onward") and r.random() < 0.5:
                    ms.set_windows(self.db, m.mission_id, [{"depart_tick": self.tick + r.randint(2, 40), "tof_hours": 70.0}])
                ms.resume(self.db, m.mission_id)
                self.epoch_of[m.mission_id] += 1

    def game(self):
        r = self.rng
        for mid in self.pos:
            if r.random() < 0.12:
                self.pos[mid] = r.choices(["pad", "transit", "stopover", "dest", "gone"], [1, 3, 3, 3, 1])[0]
            m = ms.load(self.db, mid)
            if m.state in ("LAUNCHED", "IN_TRANSIT") and r.random() < 0.01:
                self.n += 1
                with self.db:
                    self.db.execute("INSERT INTO flight_logs (flight_id, tick, assembly_id, phase, outcome, diagnostic, "
                                    "achieved_periapsis_m, payload_json) VALUES (?,?,?,?,?,?,?,'{}')",
                                    (f"flt-x{self.n}", self.tick, m.data["assembly_id"], "ascent", "rud", "", 0.0))
        if r.random() < 0.01:
            self.stream.new_epoch()
        for at, rec in [x for x in self.due if x[0] <= self.tick]:
            self.stream.receipt(self.tick, **rec)
        self.due = [x for x in self.due if x[0] > self.tick]
        self.weather = "clear" if r.random() < 0.75 else r.choice(["scrub", "hold"])
        self.stream.pulse(self.tick, cash=5e6 if r.random() < 0.9 else 1e5, home_weather={"clearance": self.weather},
                          assemblies=self.assemblies())

    # ------------------------------------------------------------ one tick of the daemon

    def step(self):
        r = self.rng
        self.tick += 1
        self.person()
        self.game()
        crash = r.choices(["none", "before", "mid_reconcile", "after_tick"], [94, 2, 2, 2])[0]
        if crash == "before":
            self.restart()
        if crash == "mid_reconcile":  # reconcile closed batches, then the process died before on_resolved
            dispatcher.reconcile(self.db, self.tick)
            self.restart()
        try:
            keys = daemon.tick_once(self.db, SPEC, self.policy, daemon.latest_telemetry(self.db), armed=True)
        except Exception as exc:  # noqa: BLE001
            self.find(9, f"tick_once raised {exc!r}")
            return False
        for key in keys:
            mission, step = self.db.execute("SELECT mission, step FROM actions_sent WHERE idempotency_key = ?",
                                            (key,)).fetchone()
            if step in ms.PAID_STEPS:
                if step in ms.load(self.db, mission).data.get("approved", []):
                    self.approved_ok.add(key)
                else:
                    self.find(1, f"{key} recorded without approval")
        if crash == "after_tick":
            self.restart()
            return True
        self.answer = r.choices(["200", "wrong", "429", "500", "transport"], [80, 3, 6, 6, 5])[0]
        self.dedup = False
        self.pre = self.before_send()
        try:
            self.loop.run_until_complete(daemon.send_once(self.db, self.client))
        except Exception as exc:  # noqa: BLE001
            self.find(9, f"send_once raised {exc!r}")
            return False
        holding = self.db.execute(f"SELECT COUNT(*) FROM actions_sent WHERE {dispatcher._HOLDS_OUTBOX}").fetchone()[0]
        if holding > 1:
            self.find(6, f"{holding} batches hold the outbox")
        return True

    def before_send(self):
        timed_out = self.db.execute("SELECT response_json FROM actions_sent WHERE outcome = 'timeout' "
                                    "ORDER BY rowid DESC LIMIT 1").fetchone()
        since = dispatcher._stored(timed_out[0]).get("timeout_tick") if timed_out else None
        holding = {k for (k,) in self.db.execute(f"SELECT idempotency_key FROM actions_sent WHERE {dispatcher._HOLDS_OUTBOX}")}
        states = {m: ms.load(self.db, m) for m in self.pos}
        return {"since": since, "holding": holding, "states": states, "now": dispatcher.stream_tick(self.db)}

    # ------------------------------------------------------------ checks on each posted body

    def find(self, inv, detail):
        self.findings.append((inv, self.tick, detail))

    def on_post(self, key, actions):
        if not key:
            self.find(5, "a body without an idempotency key")
        elif self.key_actions.setdefault(key, actions) != actions:
            self.find(5, f"{key} posted with different actions")
        for a in actions:
            if errs := dispatcher.validate_action(a, SPEC):
                self.find(8, f"{key}: {errs}")
            if "weather_override" in a:
                self.find(3, f"{key} carries weather_override")
            if a.get("kind") == "launch_transit" and "launch_azimuth_deg" in a and self.weather != "clear":
                self.find(3, f"{key} (Earth launch) posted while the weather is {self.weather}")
        row = self.db.execute("SELECT mission, step FROM actions_sent WHERE idempotency_key = ?", (key,)).fetchone()
        if row is None:
            self.find(5, f"{key} posted but never recorded")
            return
        mission, step = row
        if step in ms.PAID_STEPS and key not in self.approved_ok:
            self.find(1, f"{key} posted but its step was not approved when recorded")
        pre = self.pre
        if pre["since"] is not None and pre["now"] - pre["since"] < QUARANTINE_TICKS:
            self.find(6, f"{key} posted during the quarantine that began at tick {pre['since']}")
        if pre["holding"] - {key}:
            self.find(6, f"{key} posted while {sorted(pre['holding'])} holds the outbox")
        m = pre["states"].get(mission)
        if m is not None and m.state in STOPPED:
            self.find(7, f"{key} posted while {mission} is {m.state}")
        if step == "onward" and m is not None and (m.data.get("onward") or {}).get("windows") is not None:
            sends = [w[0] for w in ms._windows(m.data["onward"])]
            if self.tick not in sends:
                self.find(4, f"{key} posted on tick {self.tick}, not on a window send tick {sends}")

    def check_double_runs(self):
        for (mission, step, epoch), keys in self.ran.items():
            if len(keys) > 1:
                self.find(2, f"{mission} {step} executed by the server under {sorted(keys)} (resume epoch {epoch})")

    def run(self):
        self.add_missions()
        for _ in range(self.ticks):
            if not self.step():
                break
        self.check_double_runs()
        self.loop.close()
        self.db.close()
        return self.findings


_CACHE: dict[tuple[int, bool], list] = {}


def findings(seed, foreign=False):
    if (seed, foreign) not in _CACHE:
        _CACHE[(seed, foreign)] = World(seed, foreign=foreign).run()
    return _CACHE[(seed, foreign)]


@pytest.mark.parametrize("seed", SEEDS)
def test_seeded_event_sequence_keeps_every_safety_invariant(seed):
    bad = [f for f in findings(seed) if f[0] not in KNOWN_BROKEN]
    assert not bad, f"seed {seed}: {bad[:5]}"


@pytest.mark.parametrize("seed", range(0, 300, 3))
def test_receipts_from_another_sender_break_no_safety_invariant(seed):
    """Foreign receipts with our wording can be credited to our batch (the documented one-sender rule),
    which is a correctness limit; this only checks they never lead to an unsafe post."""
    bad = [f for f in findings(seed, foreign=True) if f[0] not in KNOWN_BROKEN]
    assert not bad, f"seed {seed} (foreign receipts): {bad[:5]}"


# ---------------------------------------------------------------- minimal counterexamples, pinned


class Script:
    """Hand-written event list: each tick is a pulse, a tick pass and one send with a chosen server answer."""

    def __init__(self, mission_id, state, data):
        self.db = open_db(":memory:")
        self.stream = Stream(self.db)
        ms.add(self.db, mission_id, data)
        ms.save(self.db, ms.Mission(mission_id, state, {**ms.load(self.db, mission_id).data, **data}))
        self.policy, self.posted = MissionPolicy(), []  # posted: (tick, weather, body)

    def tick(self, tick, answer=200, weather="clear", assemblies=()):
        self.stream.pulse(tick, cash=5e6, home_weather={"clearance": weather}, assemblies=list(assemblies))
        daemon.tick_once(self.db, SPEC, self.policy, daemon.latest_telemetry(self.db), armed=True)

        def handler(req):
            body = json.loads(req.content)
            self.posted.append((tick, weather, body))
            return httpx.Response(answer, json={"ok": True, "queued": len(body["actions"])})
        client = Client("https://example.test", "sr-test", transport=httpx.MockTransport(handler), backoff_s=())
        asyncio.run(daemon.send_once(self.db, client))

    def state(self, mission_id="m1"):
        return ms.load(self.db, mission_id).state


LAUNCH = {"assembly_id": "asm-1", "destination_node": STOP, "launch_azimuth_deg": 90.0, "fuel": {"lox": 10.0}}


@pytest.mark.xfail(strict=True, reason="BUG: an Earth launch recorded in clear weather is resent after a 5xx/429/"
                                       "transport error on a later tick without checking the weather again "
                                       "(fuzz seeds 5, 14, 28, ...)")
def test_a_launch_retried_after_a_server_error_is_not_posted_into_a_scrub():
    s = Script("m1", "AWAITING_WEATHER", {**LAUNCH, "approved": ["fuel", "launch"]})
    s.tick(10, answer=500)  # clear: launch recorded and posted; the server answers 500 (not queued)
    s.tick(11, weather="scrub")  # the same key goes out again, now into a scrub
    assert [(t, w) for t, w, b in s.posted if b["actions"][0]["kind"] == "launch_transit" and w != "clear"] == []


ONWARD = {**LAUNCH, "onward": {"destination_node": FINAL, "tof_hours": 72.0,
                               "windows": [{"depart_tick": 21, "tof_hours": 70.0}]}, "stopover_tick": 19}


@pytest.mark.xfail(strict=True, reason="BUG: an onward burn recorded on its window send tick is resent after a "
                                       "5xx/429/transport error on the next tick, so it executes one tick late "
                                       "(fuzz seeds 8, 31, 76, ...)")
def test_an_onward_burn_retried_after_a_server_error_is_not_posted_after_its_window_tick():
    s = Script("m1", "AT_STOPOVER", {**ONWARD, "approved": ["fuel", "launch", "onward"]})
    at_stop = [{"assembly_id": "asm-1", "node_id": STOP, "in_transit": False}]
    s.tick(20, answer=503, assemblies=at_stop)  # window send tick (depart 21 - lead 1): recorded, posted, 503
    s.tick(21, assemblies=at_stop)  # resent on the departure tick itself: runs at 22, a tick late
    assert [t for t, w, b in s.posted if b["actions"][0].get("destination_node") == FINAL] == [20]

