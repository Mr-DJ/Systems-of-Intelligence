# Dev 4: Strategy & astro

**You own:** `ground_segment/astro.py`, `ground_segment/lambert.py`, `ground_segment/strategist.py`, `ground_segment/market.py`.
**Already written:** `astro.py` (`evaluate_earth_azimuth`, `SHELL_INC`, Kepler solver and position).
**The supervisor already expects:** `ground_segment/strategist.py` exposing `run()` (blocking).

## Checklist

- [ ] **10:30 Azimuth.** As soon as Dev 1 posts the home spaceport: compute the launch azimuth into the target shell with `astro.py`, check it is inside the spaceport corridor, post the number to Dev 2 and Dev 3, and write it in the TEAM_PLAN Decisions log.
- [ ] **11:00 Money plan.** From `catalog.json` and `GET /v1/market/macro` (free): compare power beaming, compute, mining, transport. For each, cost to set up, revenue per tick, ticks to pay back before 4:30. Write the choice and the numbers in the Decisions log by **11:45**.
- [ ] **11:45 `lambert.py`.** Lambert solver giving `tof_hours` for LEO → the target orbit (GEO/SSO, or the Moon). Check against `PHYSICS_SPEC.md`. Unit-test with a known transfer (Hohmann LEO → GEO ≈ 5.3 h).
- [ ] **1:00 `strategist.py`.** Every 30–60 s and on events (crash, RFP, new scan): read our DB, ask Claude (`claude-fable-5-2`, key from `.env`) for decisions, write them to a `directives` table (ask Dev 1 to add it). Log each decision and its reasoning to the DB; judges will read it. Must survive the API being down.
- [ ] **2:00 `market.py`.** Tariffs, RFP bids, peer deals, if they raise NEV. Directives only; the daemon executes.
- [ ] **2:30 Story.** NEV trend, leaderboard rank, three best decisions for the judges.

## Hand-offs

- **From Dev 1:** spaceport details, the `directives` and `decisions` tables.
- **To Dev 2:** azimuth, target altitude and inclination.
- **To Dev 3:** azimuth, `tof_hours`, the `directives` row format (agree it with Dev 3 before 1:00).

## Kickoff prompt (paste into Claude Code)

```text
I am Dev 4 (strategy & astro) on the Space Race team. Read CLAUDE.md, CLAUDE.local.md, tasks/dev4-strategy.md, SPACE_RACE_NOTES.md and ground_segment/astro.py.
If spacerace-docs/ exists, read PHYSICS_SPEC.md, catalog.json and the market parts of openapi.json.
First job: compute the launch azimuth for our home spaceport into the target shell and check it against the corridor. Second: build a cost/revenue table of the money options in catalog.json and recommend one, showing the numbers.
Use the free market endpoints only. Never call /v1/company/state or any paid endpoint.
```
