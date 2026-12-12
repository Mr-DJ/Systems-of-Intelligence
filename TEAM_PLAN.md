# Team plan: 4 developers + 1 evaluator

Goal: an autonomous ground segment that reaches orbit early, recovers boosters, then earns from orbit (power beaming or compute) to grow **NEV**. It must keep running unattended through the 4:30 finals.

Write each person's name next to their role.

| Role | Name | Owns (only this person edits these files) |
|---|---|---|
| **Dev 1: Infra & data** | @ducalpha | `ground_segment/ingestor.py`, `ground_segment/schema.sql`, `ground_segment/supervisor.py`, `Dockerfile`, `docker-compose.yml`, `scripts/azure/*` |
| **Dev 2: Flight software** | @AllenZhaoHang | `flight_sw/*`, `tools/sim_ascent.py`, `tools/lint_vm.py` |
| **Dev 3: Control loop** | @Mr-DJ | `ground_segment/client.py`, `ground_segment/dispatcher.py`, `ground_segment/daemon.py`, `ground_segment/missions.py` |
| **Dev 4: Strategy & astro** | @mw2000 | `ground_segment/astro.py`, `ground_segment/lambert.py`, `ground_segment/strategist.py`, `ground_segment/market.py` |
| **Evaluator** | @SandeepVijayarao | `evals/*`, plus review of every pull request (PR) |

Each person owning their files means no merge conflicts. To change someone else's file, ask them or leave a PR comment.

**Start here:** [tasks/README.md](tasks/README.md). Each role has a task file in `tasks/` with a checklist, hand-offs and a kickoff prompt to paste into Claude Code. Every Claude session reads `CLAUDE.md` (shared rules); each person also creates a gitignored `CLAUDE.local.md` from `CLAUDE.local.md.example` saying which role they are.

---

## Ground rules

- **Branch per task.** Use `dev1/ingestor-backfill`, `dev2/booster-landing` and so on. Never push straight to `main`.
- **Every change goes through a PR. The Evaluator approves before merging.** The one exception is an emergency fix during a live problem: merge it, then the Evaluator reviews afterwards.
- **Secrets only go in `.env`.** Never put tokens in code, commits, Discord screenshots or logs.
- **Paid actions need a second person.** Before any test-stand run ($2,000 flight / $750 site), real launch, or `draw_credit`, post in the team channel. The Evaluator or one other dev must reply "go".
- **One sender per company while `CONTROL_ARMED=1`.** Action receipts carry no idempotency key, so the daemon matches them by order and wording. While the daemon is armed, nobody sends actions any other way: no web console actions, no MCP `submit_actions`, no second daemon. To act by hand, disarm the daemon first.
- **Shared contract.** Everyone reads and writes through the SQLite DB (`ground_segment.db`, tables in `schema.sql`). Dev 1 owns the schema; ask before adding tables.

---

## Dev 1: Infra & data

| When | Deliverable | Done when |
|---|---|---|
| 10:30–11:00 | Register the team (`scripts/register_team.sh`, **once**), share the token privately, run `scripts/connect_spacerace.sh` | `whoami` works; `spacerace-docs/` downloaded; spacerace MCP connected |
| 11:00–11:30 | Run the stream recorder against the live server | `stream_packets` grows every tick; `telemetry_pulse` rows present |
| 11:30–12:30 | Recorder hardening: reconnect test, `stream_gaps` logging, packet counts per kind | Kill the network for 10 s → no lost packets (or a logged gap) |
| 12:30–1:30 | `supervisor.py` (already written) runs ingestor + daemon + strategist and serves `GET /status` on :8080. Wire in `daemon.py` / `strategist.py` as they land | `curl localhost:8080/status` shows `healthy: true` |
| 1:30–2:00 | Azure, lean setup: **one Standard_B2s VM (about $1 for the day) running Docker**, database on the VM's local disk. `az login` → `bash scripts/azure/create_vm.sh` → `bash scripts/azure/deploy.sh`. Every update afterwards: `bash scripts/azure/deploy.sh` | `/status` live at `http://<vm-ip>:8080/status`; laptops can be closed |
| After the event | `bash scripts/azure/destroy_vm.sh` (downloads the DB first, asks before deleting) | VM gone, no more cost |
| 2:30–3:00 | JSON logs, a dashboard or `logs --follow` ready for judges | Demo-ready |

## Dev 2: Flight software

| When | Deliverable | Done when |
|---|---|---|
| 10:30–11:15 | Update `sim_ascent.py` with real numbers from `spacerace-docs/` and `catalog.json` (fairing/bus mass, real spaceport lat/elevation/corridor) | Sim inputs match the catalog |
| 11:15–12:00 | `ascent_v2`: sweep 50+ seeds at **our** spaceport and azimuth; then **one** $2,000 flight-stand run | Stand returns `orbit_achieved`; sim and stand roughly agree |
| 12:00–12:30 | First real launch with Dev 3 | `flight_playback` outcome `success` in the DB |
| 12:30–1:45 | `booster_landing_v1` (retrograde pitch `atan2(-v_r, -v_rel_t)`, suicide burn, touchdown ≤ 3.5 m/s). Add landing physics to the sim | Booster recovered on the stand → next Stage 1 is 62% cheaper |
| 1:45–3:00 | Whatever the money plan needs: `atmospheric_reentry` (to bring goods back) or a heavier custom vehicle via `design_parametric_vehicle` | Qualified on the stand |

## Dev 3: Control loop (1-second daemon)

| When | Deliverable | Done when |
|---|---|---|
| 10:30–11:30 | `client.py` (auth, gzip, retries only for safe calls) + `dispatcher.py` (deterministic `idempotency_key` = `mission:step:tick`, max 64 actions per batch) | Re-sending the same batch returns `deduplicated: true` |
| 11:30–12:15 | Receipt matching: every sent batch is matched to its `action_receipt` in the DB; unmatched after N ticks → alert | Log shows sent → receipt pairs |
| 12:15–12:30 | First-orbit mission script: buy fuel → refuel → upload/bind `ascent_v2` → wait for `clear` weather → launch with Dev 4's azimuth | Launch executed by the daemon, not by hand |
| 12:30–2:00 | `missions.py`: states `PLANNED → FUELED → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT → ARRIVED → DEPLOYED`, advanced **only** on stream packets; Durable API for persistence | Restarting the daemon resumes missions without double-buying |
| 2:00–3:00 | Repeat launches automatically (reuse recovered boosters), safety guards: cash floor, no launch on `scrub`, never auto-retry test stands | Runs unattended for 15 min |

## Dev 4: Strategy & astro

| When | Deliverable | Done when |
|---|---|---|
| 10:30–11:00 | Azimuth for our spaceport into the target shell (`astro.py`), handed to Dev 2 and Dev 3 | Number agreed and written in `missions.py` config |
| 11:00–11:45 | **Pick the money plan** from `catalog.json` + `/v1/market/macro`: cost of a GEO/SSO power-beaming or compute asset vs revenue per tick. Write the decision at the bottom of this file | Team agrees by 11:45 |
| 11:45–1:30 | `lambert.py`: Lambert solver → `tof_hours` for LEO → GEO/SSO (or the Moon). Check against the physics spec | Valid `tof_hours` accepted by `launch_transit` |
| 1:00–2:30 | `strategist.py`: Claude Fable 5.2 every 30–60 s and on events (crash, RFP, scan) reads **our DB**, writes decisions to a `directives` table that the daemon carries out. Log every decision with its reasoning | Decision log shows real choices |
| 2:30–3:00 | Market moves: tariffs, RFP bids, P2P deals if they raise NEV; prepare the NEV story for judges | Leaderboard rank noted |

---

## Evaluator: code quality, safety and "is there a better way?"

You don't own features. You own **trust**: nothing wastes money, nothing breaks the live stream, and nothing merges unchecked.

### 1. Review every PR against this checklist

**Money and safety**
- [ ] No auto-retry on test stands, `register`, or actions without an `idempotency_key`
- [ ] Idempotency keys are deterministic (no timestamps or random values)
- [ ] No polling of `/v1/company/state` or `telemetry?compact=0` (each extra call costs $2.5k–$25k)
- [ ] Cash checks before buying, building or launching; no `draw_credit` without team agreement
- [ ] Launches check weather `clearance == "clear"` and stay inside the azimuth corridor

**Correctness against the spec** (`spacerace-docs/`)
- [ ] Action fields match `schema.json` exactly; an unknown field rejects the whole batch
- [ ] HTTP 200 treated as "queued", with success confirmed from `action_receipt`
- [ ] Flight code: explicit SECO; explicit pitch on landing (no default retrograde); passes `lint_vm.py`
- [ ] Stream code stores `(stream_epoch, seq)` in the same transaction as the packet

**Robustness**
- [ ] Survives disconnects and restarts (cursor resumes, missions resume)
- [ ] Doesn't block the 1 s loop (no slow network or LLM calls inside the daemon tick)
- [ ] No secrets in code, logs or the diff

### 2. Build the eval suite in `evals/`

| When | Eval | What it catches |
|---|---|---|
| 10:30–11:30 | `evals/test_lint.py`: every file in `flight_sw/` passes `lint_vm.py` | VM compile errors before paying |
| 10:30–11:30 | `evals/test_flight_sweeps.py`: each flight script, 50 seeds, our spaceport → must be ≥ 98% success | Fragile guidance |
| 11:30–12:30 | `evals/test_ingestor_replay.py`: feed recorded or fake packets incl. duplicates, `stream_lagged`, epoch reset → DB has no gaps or duplicates | Lost telemetry |
| 11:30–12:30 | `evals/test_dispatcher.py`: same mission step twice → same key; schema check against `schema.json` | Double spending, rejected batches |
| 12:30–2:00 | `evals/test_missions.py`: replay a stream with a crash, a weather scrub, a restart → state machine ends correctly | Stuck or duplicated missions |
| 12:30–2:00 | `evals/cost_audit.py`: reads the DB, totals spend by category (fuel, stands, snapshot fees, builds) and flags anomalies | Cash leaks |
| 2:00–3:00 | Live watch: stream gaps, unmatched receipts, cash trend, leaderboard; report to the team every 15 min | Problems during the live run |

Run everything with one command: `.venv/bin/python -m pytest evals -q`. Make it pass before any merge to `main`.

### 3. Suggest better approaches

For each PR, ask "is there a simpler or cheaper way?" and leave the suggestion as a PR comment with evidence: a sim run, a cost estimate, or a spec quote. Examples to look for:
- A spending step that could be tested free in the local sim first
- Polling that could read the stream instead
- Logic in the 1 s loop that belongs in the slow strategist (or the reverse)
- A market or contract opportunity the team is missing (other teams' listings, RFPs)

---

## Shared timeline

| Time | Milestone |
|---|---|
| 10:30 | Server URL + passcode in Discord → Dev 1 registers and connects |
| 11:45 | Money plan decided (Dev 4) |
| **12:30** | **First orbit** (Dev 2 + Dev 3), credit line goes to $2.5M |
| 1:45 | Booster recovery working |
| 2:15 | Earning from orbit; everything on Azure |
| 2:45 | **Code freeze.** Evaluator runs the full suite; only fixes merge after this |
| 3:00 | Judges: `/status`, logs, flight code, sim sweeps, Claude decision log |
| 4:30 | Finals: system still running on Azure |

## Decisions log

- Money plan, as of 2:21 PM (tick 4,762): **two PowerSat-1T satellites are beaming from `geo_ring`.** The live record is issue #54; every figure below carries its tick.
  - **What is earning:** `GeoSat-A` and `GeoSat-B` (one transmitter each), deployed at `geo_ring` at tick 4,727 and bound to `powersat_site_v3` at tick 4,733. Both read health 0.99 at tick 4,762. Beamed revenue went from $46,507 (tick 4,750) to $55,869 (tick 4,760), about $940 per tick.
  - **How they got there:** three Heavy-3S launches from SPAXZ's public pad at `earth_alcantara`, each on a human's go or instruction recorded on #54.
    - `H3S-1` reached `leo_freeflyer` with one kit (built at tick 4,110). Its burn to GEO was refused for lack of lox, so `PowerSat-1T-a` beamed from there. It earned $23,298 and is no longer in telemetry (tick 4,762).
    - `H3S-2` reached `leo_equatorial` with two kits at tick 4,587. Its GEO burn was refused too, and debris destroyed the stage at tick 4,605. The two packed kits survived.
    - `H3S-3` launched at tick 4,720, picked the kits up and delivered them to `geo_ring` at tick 4,723.
  - **What it cost:** cash is $54,262 (tick 4,762), down from $2.72M (tick 3,350). NEV is $658,249, rank 85 of 106 (tick 4,754).
  - **No further spend is approved.** Issue #114 sets the bar for any new one.
  - **Market (tick 4,754):** `beamed_energy` 558 MWh supplied against a capacity of 137, $131 per MWh. `orbital_compute` 1,123 PFLOP against a capacity of 108, $80. Collision risk: `geo_ring` 10%, `meo_ring` 71%, every LEO shell and `sso_polar` 100%.
  - The `meo_ring` proposal in the table below is **superseded**: `meo_ring` risk rose from about 1% (tick 1,855) to 67% (tick 3,033).
- Home spaceport / azimuth: _(Dev 1 / Dev 4, at 10:45)_

### Money plan table (12:17 PM snapshot, superseded)

Kept as the record of the first comparison. Prices and debris have moved since; see the line above and issue #54.

Live free data at tick 1,855–1,908 (12:17–12:19 PM): `/v1/catalog`, `/v1/market/macro`, `/v1/rfps`, `/v1/p2p/listings`, `/v1/leaderboard`, plus our own stream DB. Revenue is from `ground_segment/market.py`. No paid call was made.

**Where we stand:** cash $2.72M, NEV $3.03M, no debt, nothing earning. On the pad at Andøya, already paid for: Lifter-4 and compute kit 4 (about $0.31M of NEV together). The 4:30 PM finals fall at about tick 7,926, so about 6,000 ticks are left (2.5 s per tick). Match end is tick 10,080.

| Option | New cash to set up | Revenue per tick | Ticks to pay back | Can it earn before 4:30? | Verdict |
|---|---|---|---|---|---|
| **Hold** (do nothing) | $0 | $0 | n/a | n/a. Cash still leaks $33–41/tick (snapshot fees, #12): about −$0.2M by 4:30 | Baseline: NEV about $2.8M at 4:30 |
| **Compute**: kit 4 on Lifter-4 to `sso_polar` | $91k (one fuel load) | $1,240 (4.5 PFLOP, 65% in pass, $424) | 73 for the fuel; about 320 counting the $0.31M of hardware put at risk | Yes, within about 50 ticks. But `sso_polar` is at **100% collision risk** (61 t debris). We lost 2 stations and 2 lifters there at ticks 326–350 | **No**, unless the risk falls |
| **Power beaming, `meo_ring`**, 2 transmitters | $194k PowerSat + $91k fuel + a way to reach MEO (not costed yet) = **$285k plus the ride** | **$2,436** (5.5 MWh at $443) | 117 before the ride; about 195 if the ride costs as much as a new lifter ($189k) | Yes, if a vehicle is qualified. Risk 1.2%. The Mk-I is about 3 km/s short of MEO (#30) | **Recommended** |
| **Power beaming, `geo_ring`**, 2 transmitters | Same as MEO, with a bigger ride: 6.0 km/s from Andøya, or 3.9 km/s from a new equatorial pad (+$650k, +12 ticks) | $3,130 (7.1 MWh at $440) | About 90 before the ride; about 300 with the new pad | Only with the equatorial pad or a much bigger vehicle. Risk 5.5% | Fallback if MEO is out of reach |
| **Mining** (`rare_metals`) | Over $1M (estimate): surface or asteroid site, processor, power, return capsule, a vehicle that can leave LEO | $0 until goods land on Earth. Exports pay $58.5k–$105k/t and world supply is 0 | Not within the day | No. Every RFP is closed to new bids (last bid deadline was tick 1,400) | **No** |
| **Zero-g manufacturing** | Vacuum shipyard core, power, radiators, plus reentry return (not costed) | $52k–$93k margin per batch before launch and return costs | Not within the day | No. Needs `atmospheric_reentry` and a shipyard; the LEO shells are all at 100% risk | **No** |
| **Transport** (rideshare, pad access) | $91k fuel per launch, plus $189k per lifter until booster landing works | At most $128k per launch (13.5 t at the $9,500/t catalog rate); pad access sells for $900–$4,500 per launch | Never without booster recovery | No buyers in sight: 7 rival pad listings, no haulage RFP, and every LEO destination is at 100% risk | **No** |

**Why power beaming at MEO:**
- **Room in the market.** `beamed_energy` is 8% full (10 of 123 MWh per tick, $456/MWh). `orbital_compute` is 68% full ($430).
- **It scales.** 4 transmitters earn about $4.7k per tick and 8 about $9.0k, on our own price impact alone.
- **It is the only safe shell we can aim for.** `sso_polar`, `leo_return`, `leo_equatorial` and `leo_freeflyer` are all at 100% collision risk. `meo_ring` is at 1.2%.
- **Delay is the main cost.** Each tick without the 2-transmitter PowerSat is about $2.4k not earned. Earning from tick 4,000 (about 1:45 PM) gives about $9.6M by 4:30 on the model; from tick 6,000 (about 3:10 PM), about $4.7M.

**Treat the revenue figures as upper bounds:**
- Our two compute stations earned $519k over ticks 9–347, about $1.5k per tick for the pair, against about $2.5k on the same model.
- `market.py` assumes all 420 kW is beamable. The catalog lists `power_beam_efficiency` 0.82, which would cut beaming revenue by 18% if it applies.
- Prices fall as other teams add supply. If world supply triples, 2 transmitters earn about $2.2k per tick.

**For context:** 11 teams that never launched sit at $4.16M NEV, so we are about $1.1M below the do-nothing score. Only one team is above it.

**Open before any spend (the ride to MEO):**
1. Dev 2 / Dev 4: choose the ride. Either a kick stage flown as payload on Lifter-4, or a bigger vehicle from `design_parametric_vehicle`. One unverified idea: a 1-transmitter sat with the catalog ion thruster is about 11.5 t with xenon on paper (9.7 t dry, about 1.8 t xenon for 4.6 km/s at 2,800 s), inside the 12.5 t the stand has flown. Nobody has checked that the blueprint is Earth-buildable or that `launch_transit` accepts a low-thrust transfer.
2. Register the PowerSat blueprint (free) to confirm it is Earth-buildable and to get the real build cost.
3. Recompute this table (`python -m ground_segment.market`) just before the first paid step. Prices and debris change every few hundred ticks.

## Claude Code skills (mattpocock/skills)

The repo enables the `mattpocock-skills` plugin in `.claude/settings.json`. When you open the repo in Claude Code, accept the prompt to install it (or run `claude plugin install mattpocock-skills@claude-plugins-official`). Most useful today:

| Who | Skill | Use it for |
|---|---|---|
| Everyone | `/grill-with-docs` | Before a non-trivial change: Claude asks questions until it understands the task |
| Dev 2, Dev 3 | `/tdd` | Red-green-refactor for flight code, dispatcher and missions |
| Anyone stuck | `/diagnosing-bugs` | Disciplined debugging loop (crash traces, rejected batches) |
| Evaluator | `/code-review` | First pass on every PR, before the manual checklist |
| Anyone opening a PR | `/pr` | Writes the PR |

One person runs `/setup-matt-pocock-skills` once for the repo (issue tracker: GitHub issues on Mr-DJ/Systems-of-Intelligence).
