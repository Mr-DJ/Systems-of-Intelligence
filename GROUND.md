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
