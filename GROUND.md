# Ground segment: upstream starter + offline additions

Upstream (`ground_segment/`, `flight_sw/`, `tools/`, `scripts/`, `site-docs/`) is
the canonical starter from the team commits. This branch adds the pieces that
can be built and tested **before** the match server exists.

## What was added

| Path | Purpose |
|---|---|
| `mock/mock_server.py` | One-port mock of whoami / ws-ticket / stream (HTTP + WS) / actions / catalog. Lets you run the real ingestor offline. |
| `ground_segment/lambert.py` | Single-revolution Lambert solver -> explicit `tof_hours`. Verified by propagating the solution. |
| `ground_segment/twobody.py` | RK4 two-body propagation used by the Lambert test. |
| `ground_segment/daemon.py` | 1 s control-loop scaffold: reads `telemetry_pulse`, dry-run by default, `tick-<n>-ctl` idempotency keys. |
| `flight_sw/site_autonomy_v1.py` | Conservative `step_site()` FDIR: power shedding, heaters, cryo, CME park, dust sweep. |
| `evals/` | Evaluator suite: VM lint for every flight script, az/Kepler/Lambert checks, idempotent persistence, and a live ingestor run against the mock. |
| `evals/vm_shim.py` | CPython shim exposing the VM's `clamp` builtin for local execution. |
| `tools/fetch_docs.py` | Pre-event mirror of the public ICDs/cookbooks into `spacerace-docs/`. |
| `Makefile`, `pyproject.toml` | `make setup/evals/lint/sim/mock/ingest/daemon`. |

## Quickstart

```bash
make setup     # uv venv (3.11) + deps
make evals     # all checks, offline
make mock      # mock server on 127.0.0.1:8787
make lint      # VM grammar for every flight script
make sim       # local ascent sim (upstream tool)
```

Match day:

```bash
cp .env.example .env
make register NAME="Team Name" MEMBERS="A,B,C"   # once
make connect                                     # MCP + live docs + catalog
make ingest
```

## GEO campaign service (`ground_segment/geo_campaign.py`)

Flies whole GEO missions unattended: build rocket + packed satellite kits at the spaceport, buy fuel and
refuel, bind the ascent program and the stage keep-alive (`flight_sw/site_stage_keepalive_v1.py`, live as
edge-43311), launch to the LEO stopover, probe GEO departures every tick (refusals are free), deploy the kits
at GEO, bind the satellite program, scrap the stage. The supervisor starts it with the other services
(`SERVICE_ENTRYPOINTS`); **it idles and logs `unarmed` unless `GEO_CAMPAIGN_ARMED=1`.** State lives in
`GEO_CAMPAIGN_STATE_PATH` (written atomically after every step) and shows under `geo_campaign` in `/status`.
`python -m ground_segment.geo_campaign status` prints it.

| Variable | Default | Meaning |
|---|---|---|
| `GEO_CAMPAIGN_ARMED` | `0` | `1` lets it spend money; anything else idles |
| `GEO_CAMPAIGN_ROCKET_BP` | `bp-42842` | rocket blueprint (Heavy-3S-22) |
| `GEO_CAMPAIGN_KIT_BP` | `bp-41578` | satellite blueprint, built `packed` |
| `GEO_CAMPAIGN_KITS_PER_MISSION` | `1` | new kits per mission (0: only collect stranded kits) |
| `GEO_CAMPAIGN_FUEL_JSON` | `{"lox": 866.9, "lch4": 143.0, "lh2": 60.06}` | tonnes loaded (must fit total tank capacity) |
| `GEO_CAMPAIGN_SPACEPORT` | `earth_alcantara` | build and launch site |
| `GEO_CAMPAIGN_AZIMUTH` | `90` | launch azimuth, degrees |
| `GEO_CAMPAIGN_STOPOVER` | `leo_equatorial` | first leg |
| `GEO_CAMPAIGN_DESTINATION` | `geo_ring` | second leg |
| `GEO_CAMPAIGN_MISSION_BUDGET_USD` | `950000` | cash above the reserve needed before a mission is started |
| `GEO_CAMPAIGN_CASH_RESERVE_USD` | `20000` | never counted towards the budget |
| `GEO_CAMPAIGN_MAX_CREDIT_USD` | `0` | if > 0, draw credit up to this total debt to reach the budget |
| `GEO_CAMPAIGN_LAST_START_TICK` | `6400` | never start (build) a mission after this tick |
| `GEO_CAMPAIGN_MAX_MISSIONS` | `3` | missions started, in total |
| `GEO_CAMPAIGN_FIRST_MISSION_NO` | `5` | labels `GC5-R`, `GC5-K1`, `GC5-S1`; keys `geoc5:<step>:<attempt>` |
| `GEO_CAMPAIGN_ASCENT_PROGRAM` | `gnc-39926` | bound to the rocket, phase ascent |
| `GEO_CAMPAIGN_KEEPALIVE_PROGRAM` | `edge-43311` | step_site on the rocket (debris at the stopover) |
| `GEO_CAMPAIGN_SATELLITE_PROGRAM` | `edge-42049` | step_site on each satellite |
| `GEO_CAMPAIGN_MAX_PROBE_ROUNDS` | `6` | probe rounds per kit count before one kit is left packed at the stopover |
| `GEO_CAMPAIGN_PICKUP_STRANDED` | `1` | carry kits stranded at the stopover by earlier missions |
| `GEO_CAMPAIGN_CANDIDATES_JSON` | the 14 pairs that worked | `[["lambert", 7.2], ...]` departures probed each tick |
| `GEO_CAMPAIGN_STATE_PATH` | `/data/geo_campaign_state.json` | state file (on the container's `/data` volume) |

To arm on the VM: add the variables to the `.env` next to `docker-compose.yml` and recreate the container
(`docker compose up -d`). To disarm: set `GEO_CAMPAIGN_ARMED=0` and recreate; a mission in flight then stays
where it is and resumes from the state file when re-armed. Two consecutive failed missions halt the campaign
(`halted` in the state; delete the state file's `halted` value, or the file, to resume). Stop every other
sender on the team token while it is armed: receipts carry no key and are matched in order.

## Ownership (see TEAM_PLAN.md)

`ground_segment/ingestor.py`, `schema.sql` -> Dev 1. `flight_sw/*`,
`tools/sim_ascent.py`, `tools/lint_vm.py` -> Dev 2. `ground_segment/daemon.py`,
`client.py`, `dispatcher.py`, `missions.py` -> Dev 3. `ground_segment/astro.py`,
`lambert.py`, `strategist.py`, `market.py` -> Dev 4. `evals/*` -> Evaluator.

The additions here were pre-event prep; move or rename anything that conflicts
with a teammate's implementation.

## Still open

1. **Full ascent sim numbers.** `tools/sim_ascent.py` uses guessed fairing/bus
   masses; Dev 2 replaces them from `catalog.json`.
2. **Multi-rev Lambert.** `lambert.py` handles the single-revolution case.
3. **Booster landing and reentry controllers.** Not implemented upstream yet.
4. **Schema extensions.** `action_receipts` / `telemetry_pulses` projections
   from the earlier scaffold were not merged into Dev 1's schema.
5. **Live sync overwrites docs.** `scripts/connect_spacerace.sh` writes the
   authoritative specs into `spacerace-docs/`, which is local-only
   (`.git/info/exclude`) to avoid dirty-tree churn.
