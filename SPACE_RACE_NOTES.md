# Space Race: full notes from the hackathon site

Source: https://mntnview-hack.durableintel.com/ (all 17 pages in its sitemap, read 12 Dec 2026).
Full copies of the two longest pages are in `site-docs/` (`protocol.md`, `docs-api-index.md`).
The match server also serves the real spec files (see §2). Treat those as the authority over these notes.

---

## 0. The ten things that matter most

1. **The server forgets after 16 ticks (16 seconds).** Run a WebSocket ingestor writing to your own DB from minute one. Receipts, flight traces, geoscans, DMs and events exist *only* in the stream.
2. **Don't poll `/v1/company/state`.** Free: 2 compact snapshots per 16 ticks, 1 full per 32 ticks. Each extra full pull costs $2.5k–$25k. Use `telemetry_pulse` from the stream, plus `whoami` (free).
3. **The server solves nothing for you.** Every Earth launch needs `launch_azimuth_deg` inside your spaceport's corridor. Every orbital or inter-body transfer needs `tof_hours` (1–200,000). You compute both.
4. **Flight computers start empty, and the engine never cuts itself off.** Orbit only counts if *your* `step()` returns `throttle: 0.0` while periapsis ≥ 145 km, e < 0.22 and apoapsis < 4 × target altitude.
5. **On landings, a missing `pitch_deg` means +90° (straight up), not retrograde.** Set the attitude yourself on every step.
6. **The test stand costs $2,000 per flight run** ($750 for site autonomy). Lint and simulate locally first. Never auto-retry a test-stand POST.
7. **HTTP 200 on `/v1/company/actions` only means "queued".** The real result comes in an `action_receipt` packet. Always send a deterministic `idempotency_key`.
8. **The starter rocket burns methalox (Stage 1) and hydrolox (Stage 2).** Buy LOX, LCH4 and LH2. RP-1 won't fuel it.
9. **Score = NEV (net economic value):** cash, plus appraised off-Earth infrastructure (×1.10 when active), plus fleet value, minus debt. See §9.
10. **The rules expect two loops:** a deterministic 1-second control daemon, plus a slower strategy agent (Claude Fable 5.2) that reads *your* DB. Don't drive the game live through chat or MCP.

---

## 1. Event logistics

- **When / where:** Sat 12 Dec 2026, Microsoft Silicon Valley, 1045 La Avenida St, Mountain View.
- **Teams:** up to 5 people. Solo arrivals get matched at breakfast.
- **Schedule:**
  - 9:30 doors open. Discord drop: team tokens, credit codes, Durable token, Azure vouchers.
  - 10:00 kickoff.
  - **10:30 build starts.** Match server URL and enrolment passcode posted in Discord.
  - 12:30 lunch.
  - **3:00 submissions close.** Judges walk the floor.
  - 4:00 talks.
  - **4:30 six finalists demo** alongside the live 3D broadcast.
  - 5:00 investor panel. 5:15 awards.
- **Win condition:** "the swarm that gets the furthest", with NEV on the leaderboard.
- **Judges:** Buğra Gündüz, Ethan Behrends, Jesse Vincent.
- **Speakers:** Byron Tang (Anthropic), Michael Stewart (Microsoft), Lindell Cumes and Jacob Schoenberg (Durable Intelligence).
- **For floor judging, have these open:** cloud logs, local test runs, onboard flight code, Durable traces, and a read-only `/status` endpoint.
- **Stay online through the 4:30 finals.** Azure `--min-replicas 1`.

### Credits per team ($1,200 total)

| Partner | $ | What it's for |
|---|---|---|
| Anthropic | 500 | Claude Code for building, Claude Fable 5.2 for strategy and crash diagnosis over saved telemetry |
| Durable Intelligence | 500 | Durable workflow API: long-running agent state machines that survive restarts. Token, endpoint and starter repo given at check-in |
| Microsoft Azure | 200 | Host the ingestor, DB, solvers and control loop (Container Apps or a VM) |

### Suggested 4-track split (resources page)

| Track | 10:30–11:30 | 11:30–2:00 | 2:00–3:00 |
|---|---|---|---|
| 1. Infra & Azure | WS ingestor + SQLite WAL/Postgres on Azure | 1 s control loop, weather holds, verified receipt ledger | Check for dropped packets, `/status`, JSON logs |
| 2. Physics & GNC | Local RK4 sim + VM linter; qualify `ascent_v1` to LEO | `booster_landing` (−62% Stage 1 cost), Lambert solver, `step_site()` FDIR | Qualify off-Earth or reentry scripts, tune stages |
| 3. Durable + Claude | Hook Durable workflows + Fable 5.2 to the local DB | Trigger Claude on crash traces, geoscans, RFPs | Decision logs and recovery traces ready for the demo |
| 4. Economy & Strategy | Pick a market angle, map a supply chain | Tariffs, sealed RFP bids, P2P contracts | Grow NEV into the 4:30 broadcast |

---

## 2. Setup steps (Quickstart)

Prerequisites: `curl`, `jq`, Python 3.11+, Claude Code signed in. Optional: Azure CLI, Docker, `websocat`.

```bash
export SPACERACE_API_URL="https://<MATCH_SERVER_FROM_DISCORD>"

# 1. Register (ONE teammate; never auto-retry). Skip this if Discord gives a pre-made sr- token.
curl -fsSL -X POST -H "Content-Type: application/json" \
  -d '{"name":"<Team>","email":"<lead email>","members":["A","B"],"passcode":"<PASSCODE>"}' \
  "$SPACERACE_API_URL/v1/register" | jq .
# -> {company_id, token:"sr-...", home_spaceport_id, starting_cash}

export SPACERACE_API_TOKEN="sr-..."

# 2. Verify ($0)
curl -fsSL -H "Authorization: Bearer $SPACERACE_API_TOKEN" "$SPACERACE_API_URL/v1/company/whoami" | jq .

# 3. Hook the hosted MCP server into Claude Code (for development and inspection only)
claude mcp add --transport http spacerace "$SPACERACE_API_URL/mcp" --header "Authorization: Bearer $SPACERACE_API_TOKEN"
claude mcp list

# 4. Download the real specs + openapi.json + schema.json + .mcp.json into ./spacerace-docs/
curl -fsSL "$SPACERACE_API_URL/sdk/quickstart.sh?token=$SPACERACE_API_TOKEN" | SPACERACE_API_TOKEN="$SPACERACE_API_TOKEN" sh
```

In Claude Code: `/mcp__spacerace__architect_ground_segment language=python storage=sqlite`.

SDK files on the match server: `/sdk/spacerace_client.py` (stdlib keep-alive client with gzip and retries), `/sdk/spacerace_stream_demo.py`, `/sdk/mcp_server.py` (local stdio MCP bridge).

Keep `.mcp.json` and tokens in gitignored files. On Azure, store them as Container App secrets.

---

## 3. World model

- **Clock:** 1 tick per real second = **8.64 simulated hours** (31,104 s). Standard match length is 10,080 ticks, about 10 simulated years. At 1 tick/s that's about 2.8 real hours.
- **Starting state:**
  - $4,000,000 cash, plus a $1.0M venture credit line ($2.5M after first Earth orbit).
  - 0 t propellant.
  - 1 pad and a 150 Mbps dish at your assigned home spaceport (one of 50).
  - A dry **Starter Lifter Mk-I** (`asm_starter_lifter_1`, blueprint `bp_starter_lifter_mk1`) with no software bound.
- **50 Earth spaceports:** real latitudes, azimuth corridors, cost multipliers (`manufacturing_cost_mult`, `propellant_cost_mult`) and weather.
- **Weather:** 18 storm fronts drift across the map. Each site reads `clear`, `caution` or `scrub`.
  - On `scrub`, launches hold on the pad.
  - `weather_override: true` launches anyway, through 1.65× wind shear plus a lightning risk of RUD (rapid unscheduled disassembly).
- **Six Earth orbital shells:**

| node | alt km | a km | inc ° | market hub | role |
|---|---|---|---|---|---|
| `leo_equatorial` | 400 | 6,778 | 2.5 | yes | equatorial sites (Kourou, Alcântara) |
| `leo_return` | 400 | 6,778 | 51.64 | yes | mid-latitude first orbit, zero-g foundries, Earth return |
| `leo_freeflyer` | 560 | 6,938 | 28.5 | no | US coastal azimuths, quiet assembly |
| `sso_polar` | 620 | 6,998 | 97.6 | yes | 88–98% sunlit: compute and beamed power |
| `meo_ring` | 20,200 | 26,578 | 55.0 | yes | 86% sunlit, 0.88 beaming coupling, relays |
| `geo_ring` | 35,786 | 42,164 | 0.2 | yes | 96–99.5% sunlit, 1.00 beaming coupling |

- **Further out:** Moon, Earth–Moon Lagrange points (L1, L2, L4, L5), Sun–Earth L1/L2, Mars, Venus, Mercury, Ceres, Psyche, Vesta, Jupiter's moons, Trojans and near-Earth asteroids.
- **"Land anywhere":** give `target_body` + `target_lat_deg` + `target_lon_deg` and a site `site:<body>:<lat>:<lon>` is created.
- **Economy:** Earth sells raw materials and buys beamed power, orbital compute, zero-g goods and returned metals. Off Earth, every vendor is a player.

---

## 4. Server rules (enforced)

| Rule | What the server does | What you build |
|---|---|---|
| 16-tick stream window | Keeps only 16 ticks in RAM. Snapshots omit geoscans, flights, receipts, DMs | WS ingestor → SQLite WAL or Postgres keyed by `(stream_epoch, seq)` |
| No server-side solvers | Requires explicit `launch_azimuth_deg` / `tof_hours` | Local J2000 propagator, azimuth scanner, Lambert solver from `/v1/catalog` |
| Blank onboard computers | Empty VM, no auto-SECO (engine cutoff), no default retrograde, raw `telem` | Versioned `step()` / `step_site()`, tested on a local 0.5 s RK4 sim |
| Ground-link metering and lag (DSN) | Snapshot quotas; light lag, pass windows and blackouts off Earth | Deterministic 1 s control loop plus a slow strategy agent reading your DB |

The broadcast and admin endpoints (`/v1/broadcast/*`, `/ws/broadcast`, `/v1/admin/*`) return 403 to team tokens. Don't call them.

---

## 5. API: endpoints (22)

Auth on every request: `Authorization: Bearer sr-...` (or `X-API-Key`). Send `Accept-Encoding: gzip`. The optional header `X-Spacerace-Source: daemon|mcp|custom` labels where a request came from.

**Free / public**
- `GET /SKILL.md` (aliases `/llms.txt`). `/docs/{protocol,actions,physics,flight-vm}` (each also with `.md`).
- `GET /v1/openapi.json` (OpenAPI 3.1). `GET /v1/schema` (all 48 actions + enums + VM contract).
- `GET /v1/health`: `{ok, world_id, tick, tick_ms, paused, registration_locked, companies}`.
- `GET /v1/event`: `{starting_cash, sim_hours_per_tick, retention_window_ticks, registration_mode, site_password_enabled}`. If the site password gate is on, use `/v1/gate/*` or `?token=`.
- `POST /v1/register`: passcode enrolment. **Never retry.**
- `GET /v1/catalog`: **cache once.** Contains 50 spaceports, J2000 `nodes`/`orbital_elements`, 27 `modules` (mass, power, heat, cost), `recipes`/`processes`, `economy`, `spot_prices_by_hub`, `macro_economy`.
- `GET /v1/market/macro`: Earth demand curves.
- `GET /v1/market/orderbook?node_id=&commodity=`: resting orders and a 16-tick trade tape.
- `GET /v1/rfps`: sealed-bid RFPs, consortiums, public utilities.
- `GET /v1/p2p/listings`. `GET /v1/comms?since_tick=`. `GET /v1/leaderboard` (Bearer unredacts your own row).
- `POST /mcp`: hosted MCP (14 tools, 7 resources). Development and inspection only.

**Company plane**
- `GET /v1/company/whoami`, $0: `{company_id, name, tick, cash_usd, net_economic_value, …, home_spaceport{lat_deg,min_azimuth_deg,max_azimuth_deg,weather}, stream_latest_seq}`.
- `POST /v1/company/ws-ticket`, $0: `{ticket:"wst-...", expires_in_seconds:60}`. Single-use. Mint one per connect.
- `WS /ws/company/stream?ticket=wst-...&after_seq=N`: the main data plane. Max 32 sockets per team.
- `GET /v1/company/stream?after_seq=N&limit=1..1000`: fills gaps. Returns `{stream_epoch, min_available_seq, latest_seq, buffer_evicted_before_seq, has_more, packets}`.
- `GET /v1/company/events?since_tick=N`, $0: 16-tick catch-up of events, receipts, flights, scans.
- `GET /v1/company/telemetry` (compact) / `?compact=0` / `GET /v1/company/state` (full). **Metered.** Compact overage costs $150–$5,000 a pull; full overage $2,500–$25,000 (up to 90% off with an active `comms_relay`).
- `GET /v1/p2p/contracts`.
- `POST /v1/company/actions`: 1–64 actions per batch, 64 queued per tick.
- `POST /v1/company/test-stand/flight`: $2,000 per run. `POST /v1/company/test-stand/autonomy`: $750 per run. The two share 2 concurrent runs and 16 runs per 10 ticks.

**Retries**
- Safe to retry with 0.35 → 0.8 → 1.6 s backoff on 429/502/503/504: all GETs, `ws-ticket`, and actions *with* an `idempotency_key`.
- **Never retry:** actions without a key, `register`, test stands.

**Status codes**
- 200 = queued.
- 400 = bad payload, unknown field (`deny_unknown_fields`), `compile_error`. Charged $0.
- 401 = bad token or expired ticket.
- 402 = not enough cash for a test stand.
- 403 = broadcast/admin plane.
- 429 = rate limit, test-stand quota or action cap. Respect `Retry-After` / `retry_after_ticks`.
- 503 = test-stand worker timeout. Refunded.

---

## 6. WebSocket stream

**Connect:** mint a ticket, then `wss://host/ws/company/stream?ticket=..&after_seq=<last persisted>`.
- `after_seq=0` on first boot replays the whole 16-tick buffer.
- Leaving `after_seq` out means live packets only.

**First frame is always `hello`** (it has no `seq`): `{company_id, current_tick, home_spaceport_id, stream_epoch, latest_seq, min_available_seq, retention_window_ticks, buffer_evicted_before_seq, buffer_evicted_before_tick}`.
- If `stream_epoch` changed or `latest_seq` < your stored seq, the server reset: record it, set `last_seq = 0`, take one cold snapshot, and replay from 0.
- If `buffer_evicted_before_seq` is not null, data was lost: log the gap, and resync once if needed.

**`stream_lagged`** `{skipped, latest_seq, min_available_seq, hint}`: backfill right away through HTTP `GET /v1/company/stream` (loop while `has_more`) and dedupe on `(epoch, seq)`.

**Reconnect** with backoff 0.5 → 1 → 2 → 5 s, using a fresh ticket each time.

**Envelope:** `{seq, tick, kind, data}`. The nine kinds:

| kind | when | what's in it |
|---|---|---|
| `telemetry_pulse` | every tick | cash, credit_debt, beamed/compute revenue, `home_weather{wind_shear_ms,cloud_cover,lightning_risk,clearance,next_clear_eta_ticks}`, in_transit_count, command_queue_len, `assemblies[]`. Detail depends on link tier: `high_gain_pass` gives full vitals; `low_rate_beacon` gives health_bucket and next_pass_tick; `occluded_blackout` gives status only |
| `action_receipt` | per executed action | `{ok, summary, created_id, tick}`, plus `command_id, target_node, queued_for_pass_tick, execute_tick` if deferred |
| `command_queued` | off-Earth command waiting for a pass | `{command_id, target_node, queued_tick, queued_for_pass_tick, execute_tick}` |
| `recon_geoscan` | scan data flushed down during a high-gain pass | `{body_id, pass_bandwidth_kbps, cells[]{lat,lon,scanned_tick,noise_sigma,grades{},terrain_slope_deg,boulder_hazard,horizon_sun_mask,co2_atm_available}}` |
| `assay_discovery` | survey level goes up | `{node_id, survey_level, direct_survey, revealed_deposits{}, discovered_quirk}` |
| `flight_playback` | flight trace sent down during a pass | `{id, assembly_id, phase, outcome, diagnostic, flight_time_s, peak_q_pa, peak_mach, peak_g_load, peak_heat_wm2, achieved_apoapsis_m/periapsis_m, booster_recovered, booster_touchdown_ms, booster_pad_error_m, delta_v_expended_ms, propellant_used/remaining_t, events[], telemetry[], booster_telemetry[]}` |
| `order_fill` | market clearing | `{id, node_id, commodity, buyer_id, seller_id, price, quantity}` |
| `event` | alerts | `{severity, category (thermal_runaway, rud, fault, rfp award, settlement…), message}` |
| `dm_received` | private message | `{id, sender_id, recipient_id, topic, body}` |

---

## 7. Actions (48)

**Batch format:** `POST /v1/company/actions {"idempotency_key": "...", "actions": [{"kind": "...", ...}]}`.
- Any unknown field rejects the *whole* batch.
- Build keys deterministically from `(mission_id, step, target_tick)`. A repeated key returns `queued: 0, deduplicated: true`.

**Caps**
- 64 actions per batch and 64 per tick.
- `spot_trade` |Δ| ≤ 500 t.
- ≤ 32 resting orders, ≤ 500 t each.
- 512 assemblies, 60 kits, 80 blueprints.
- 48 flight programs, 32 site programs.
- 4 surface launches per tick.
- 24 listings, 16 open proposals, 16 power subscriptions.
- 32 WebSockets.

**Enums**
- **18 commodities:** regolith, water_ice, lox, lh2, rp1, lch4, xenon, metals, silicon, rare_earths, refined_rare, structural_parts, avionics, thorium_isotopes, pgms, zero_g_semiconductors, zblan_fiber, zero_g_biopharma.
- **27 modules:**
  - Frames: static, mobile, orbital, launcher, shipyard*.
  - Power: solar_array, nuclear_core*, battery_bank, radiator, power_beamer.
  - Industry: extractor, processor, fabricator, shipyard_core.
  - Propulsion: thruster, heavy_booster, ntp_thruster*, ion_thruster*, cargo_bay, propellant_tank, heatshield.
  - Other: sensor_suite, comms_relay, landing_pad, mass_driver, compute_cluster, solar_power_transmitter.
  - (* = vacuum only)
- **Flight phases:** ascent, booster_landing, atmospheric_reentry, powered_descent, orbital_docking.
- **Transfer modes:** hohmann (= lambert), fast_burn, low_energy.
- **Service kinds:** haulage, power_supply, refining, survey_intel, commodity_supply, launch_rideshare, depot_fuel, software_license.

### StageSpec (used by `design_parametric_vehicle`)

`{name, propellant, propellant_mass_t, engine_count, thrust_per_engine_kn, nozzle_expansion_ratio, reusable, dry_mass_t (0 = auto)}`

- Propellant mass: Stage 1 ≤ 650 t; Stage 2+ ≤ 320 t; xenon ≤ 240 t.
- Engines: 1–33 (xenon 1–12).
- Thrust per engine: ≤ 5,000 kN. Stage 1 total ≤ 26,000 kN; Stage 2+ total ≤ 12,000 kN; xenon ≤ 50 N.
- Nozzle expansion ratio (ε): 8–120.

**Other specs**
- Fairing: `{diameter_m ≤ 9.5, length_m, mass_t?, max_q_pa? (default 52,000)}`.
- Heatshield: `{diameter_m, ablator_mass_t, lift_to_drag 0–0.65, has_chutes}`.
- A vehicle is automatically vacuum-only if any of these hold: cargo > 80 t, solar > 300 m², radiator > 220 m², shipyard frame, or any nuclear/electric part.

### By domain

- **Blueprints:** `register_blueprint{name,frame,modules}`, `design_parametric_vehicle{name,…}`, `delete_blueprint`.
- **Software:**
  - `upload_flight_software{name,phase,source}` → `gnc-*`. Source ≤ 24,576 B.
  - `bind_flight_software{assembly_id,phase,program_id}`.
  - `upload_site_autonomy{name,source}` → `edge-*`.
  - `bind_site_autonomy` (mandatory for any active off-Earth asset).
  - Matching delete actions.
- **Earth:**
  - `build_earth_pad{spaceport_id, with_ground_dish?}`: $650k pad, 12 ticks to build; dish +$250k.
  - `set_earth_pad_tariff`.
  - `earth_surface_transfer`: 2–10 ticks, $0.08 per tonne-km.
  - `cancel_queued_command`.
- **Manufacturing and lifecycle:**
  - `build_assembly{blueprint_id,node_id,use_local_fabrication?,label?,packed?,insured?}`.
    - Cash builds only work at Earth spaceports.
    - A recovered booster gives −62% on Stage 1's share of the cost.
    - Insurance: +8% premium, pays 45% on RUD.
    - Off-Earth builds need a local fabricator/shipyard plus the materials on site.
  - `deploy_kit`, `repack_assembly`, `scrap_assembly`, `repair_assembly`.
  - `refuel_assembly{assembly_id, lox/lh2/rp1/lch4/xenon_tonnes, from_assembly_id?}`.
  - `transfer_propellant`.
  - `dock_assemblies`: needs bound `orbital_docking` software in orbit.
  - `undock_assembly`, `commission_shipyard_build`.
- **Astrogation:**
  - `launch_transit{assembly_id, destination_node | target_body+lat+lon, launch_azimuth_deg (Earth), tof_hours (orbital), cargo?, kits?, transfer_mode?, entry_fpa_deg?, weather_override?}`.
  - `fire_mass_driver`: ≤ 25 t per module, needs no propellant.
  - `scan_surface_swathe{assembly_id, body_id, center_lat, center_lon, radius_deg 2–25}`: a 5×5 grid.
  - `set_policy{assembly_id, duty_cycle, recipe, extract_target, priority, enabled, power_beam_target_*}`.
- **Markets:**
  - `spot_trade{node_id ("earth" = home), commodity, delta_tonnes}`. Positive buys, negative sells exports.
  - `post_market_order{node_id,commodity,side,limit_price,quantity,ttl_ticks}`. 50 bps fee, clears once per tick at a uniform price.
  - `cancel_market_order`.
  - `draw_credit` (2% fee + 0.00015 per tick interest). `repay_credit`.
  - `submit_rfp_bid{rfp_id, ask_payout}`: 35–100% of the ceiling, 10% bond.
- **P2P, contracts and comms:**
  - `set_utility_tariff`, `buy_depot_fuel`, `subscribe_power_grid`, `set_peering_policy`.
  - `publish_service_listing`, `cancel_listing`.
  - `propose/accept/cancel_p2p_contract` (6 `P2pTerms` types: commodity_delivery, haulage, power_sla, survey_data_transfer, software_license, blueprint_license).
  - `propose_consortium{title, legs[] with share_bps summing to 10,000}`, `claim_consortium_leg`.
  - `set_trusted_peers`, `transfer_cargo`, `transfer_power`.
  - `send_comms{topic, body, recipient_id?}` (no recipient = public broadcast).

---

## 8. Onboard flight computer (Python subset)

**Entry points**
- `def step(telem, mem) -> dict` runs every 0.5 s of a flight.
- `def step_site(telem, mem) -> dict` runs every tick on off-Earth assets.

**Budgets**
- Source ≤ 24,576 B.
- Flight: 4,000 ops per step, 12 M ops per flight, 64 KiB `mem`.
- Site: 2,400 ops per tick, 16 KiB `mem`.
- Recursion ≤ 16. Lists and dicts ≤ 256 items.

**Allowed**
- `import math`, def/return/if/elif/else/while/for/range/break/continue/pass.
- Arithmetic; `+= -= *= /=`; and/or/not/in; ternary.
- float, int, bool, str, None, list, dict (`d.get(k, default)`).
- Builtins: abs, fabs, sqrt, sin, cos, tan, asin, acos, atan, atan2, hypot, exp, log, log10, pow, floor, ceil, round, radians, degrees, **clamp(x, lo, hi)**, min, max, sum, len, int, float, bool, isnan, isinf, range, math.pi/e/tau.

**Not allowed** (each gives 400 `compile_error`, charged $0)
- `is` / `is not` (use `== None` instead).
- lambda, class, try, with, global, nonlocal, del, assert, yield.
- `//=`, `%=`, `**=`.
- Any other import, or any I/O.

**Site runtime errors:** if `step_site` raises, or `sel_latched` is set, the last commands stay latched at full power draw.

### `telem` for flights: raw values only

- **Missing on purpose:** apoapsis, periapsis, TWR, stopping distance, target orbital velocity. You derive them.
- **Kinematics:** phase, body_id, t, alt_m, r_m, body_radius_m, body_mu_m3_s2, body_g_ms2, local_g_ms2, rot_vel_ms, escape_vel_ms, target_alt_m, downrange_m, pad_error_m, v_radial_ms, v_tangential_ms, v_rel_tangential_ms, v_surface_ms, v_air_ms, wind_shear_ms, orbital_speed_ms, speed_ms.
- **Aero and propulsion:** mach, dyn_pressure_pa, max_q_limit_pa, aoa_deg, atm_pressure_pa, heat_flux_wm2 (convective/radiative), ablator_remaining_t, g_load, mass_t, stage_idx, stage_fuel_t, engine_count, single_engine_thrust_kn, min_throttle (0.32), max_thrust_kn, isp_eff_s, nozzle_eps, fairing_attached.
- **Landing and docking:** max_touchdown_speed_ms, chutes_deployed, chute_max_mass_t, terrain_slope_deg, boulder_hazard, anchor_*, rel_x/y_m, rel_vx/vy_ms, range_m, closing_speed_ms, cone_angle_deg, mean_motion_rad_s, max_rcs_accel_ms2, rcs_fuel_t.

### Commands each phase returns

| phase | returns |
|---|---|
| ascent | `throttle` (0 or 0.32–1), `active_engines?`, `pitch_deg` (−90..90; +90 = straight up, 0 = horizontal prograde), `stage_sep?`, `fairing_jettison?` |
| booster_landing | `throttle`, `active_engines?`, `pitch_deg` (−180..180; ±180 = horizontal retrograde). **If omitted it defaults to +90** |
| atmospheric_reentry | `aoa_cmd_deg` (±30), `bank_deg` (±180), `throttle?` |
| powered_descent | `throttle`, `pitch_deg`, `divert_cmd_ms` 0–12, `anchor_grapple` (required below 40 m when g < 0.05) |
| orbital_docking | `thrust_x`, `thrust_y` in −1..1 (Hill frame) |

Retrograde braking pitch (from the troubleshooting section): `pitch_deg = degrees(atan2(-v_r, -v_rel_t))`.

### `step_site` for off-Earth sites

- **Sensors:**
  - Power: solar_flux, battery_pct/kwh, solar_gen_kw, base_draw_kw.
  - Thermal: bus_temp_k, env_temp_k, heat_gen/reject_kw.
  - Cryo: lox/lh2/lch4_ullage_kpa, fuel_*_t.
  - Drill: drill_rpm, drill_bit_temp_k, auger_glaze_mm.
  - Hazards: sel_latched, edac_seu_count, flare_active, cme_eta_ticks (−1 = none), collision_risk_pct, in_conjunction.
  - Condition: health, repair_parts_needed_t, solar_dust_coat.
  - Inventory: `inv_<commodity>` and `dep_<commodity>` (deposits).
- **Actuators:** duty_cycle 0–1.5, enabled, priority, recipe, extract_target, power_beam_target_node, auto_repair, repair_kw, heater_kw 0–150, cryocooler_kw 0–120, coolant_loop (stowed/loop_a/loop_b/dual), drill_rpm, bakeout_kw, purge_valve_open, eds_dust_sweep_kw, gimbal_dither, edac_scrub, avionics_power_cycle, evade_conjunction, vent{commodity: t}.
- **Order to handle problems in:**
  1. `sel_latched`: power-cycle the avionics with duty 0.
  2. Collision risk over 1.2%: evade.
  3. Shed load during a flare, a CME within 2 ticks, or low battery.
  4. Hold the bus at 245–335 K. Below 218 K it freezes; above 395 K it loses 28% health per tick.
  5. Run the cryocooler when ullage passes 225 kPa (it vents at 285).
  6. Clear dust and auger glaze.

### Test stands

**Flight stand** (`POST /v1/company/test-stand/flight`, $2,000)
- Fields: `{blueprint_id, phase, body_node_id?, spaceport_id?, wind_shear_ms?, launch_azimuth_deg?, payload_mass_t?, script | program_id, booster_script?, entry_speed_ms?, entry_fpa_deg?, fuel_fraction?, dispersion_seed?}`.
- Returns `{outcome, achieved_apoapsis_m, achieved_periapsis_m, peak_q_pa, fee_charged_usd}`.
- Standalone `booster_landing` tests start Stage 1 at 62 km altitude, 95 km downrange, v_r = +380 m/s, v_t = v_rot + 1,550 m/s.

**Autonomy stand** (`POST /v1/company/test-stand/autonomy`, $750)
- Fields: `{code | program_id, scenario, ticks 1–72, seed}`.
- Scenarios: lunar_night, cme_storm, cryo_boiloff, silica_glaze, high_heat, kessler_debris, orbital_conjunction.

**Field names differ by endpoint:** upload actions use `source`, the flight stand uses `script`, the autonomy stand uses `code`.

**Billing:** 400s, 402s, 429s and 503s are free. A completed run is charged even if your script crashes.

---

## 9. Physics (exact; use these to build the local copy of the sim)

### Constants
- MU_EARTH = 3.986004418e14 m³/s²; R_earth = 6,371 km; g0 = 9.80665.
- MU_SUN = 1.32712440018e11 km³/s²; MU_MOON = 4,904.87; MU_MARS = 42,828.37 (km³/s²).
- Earth rotates 360° every 23.93447 h, which is 129.6° per tick.

### Launch geometry
- Rotational assist: `v_rot = 465.1·cos(lat)·sin(az)`.
- Inclination you get: `cos(inc) = cos(lat)·sin(az)`.
- Plane-change cost: `dv = 2·v_orb·sin(|Δinc|/2)`.
- Azimuth convention: 0° = North, 90° = East.
- Cookbook check: Cape (28.57°, corridor 35–120°) into `leo_return` gives az 45.0°, v_rot 288.83 m/s, dv_plane 3.95 m/s.

### Orbital mechanics (Kepler / Lambert)
- `M = M0 + 2π·t_h/T_h`, with t_h = tick × 8.64.
- Solve `E − e·sinE = M` with Newton's method.
- Perifocal coordinates, then rotate by (inc, RAAN, argp) through the parent-body frames.
- The server evaluates a 3D patched-conic Lambert transfer for your `(depart, tof_hours)`.
- Escape burn from parking orbit (Oberth): `dv = sqrt(v_inf² + v_esc²) − v_circ`.
- Rocket equation (Tsiolkovsky): `dv = Isp·g0·ln(m0/mf)`.
- Hall-thruster thrust limit: `F_kN = 2·0.65·P_kW/(Isp·g0)`.

### Propellants

| type | Isp vac | tank mass fraction | LOX share | fuel |
|---|---|---|---|---|
| kerolox | 342 | 0.042 | 0.72 | rp1 |
| methalox | 378 | 0.048 | 0.78 | lch4 |
| hydrolox | 455 | 0.075 | 0.857 | lh2 |
| lh2_ntp* | 880 | 0.115 | 0 | lh2 |
| xenon_hall* | 2,900 | 0.110 | 0 | xenon |

\* vacuum only. Igniting one at ambient pressure above 1,000 Pa destroys the engine.

**Stage dry mass:**
- `m_dry = max(0.6, m_prop·tank_frac·(0.82 if vacuum-built) + m_eng + 0.004·(ε−8) + m_reuse + 0.45)`.
- Engine mass: chemical = `max(F/1150, 0.08·N)`; NTP = `3.2 + F/95`; Hall = `0.8 + 0.45·F`.
- Reusable-stage extra: `min(4.5, 0.6 + 0.012·m_prop)`.

### 0.5 s polar 2D RK4 flight model

**State and equations**
- State (r, θ, v_r, v_t), starting from pad (R, 0, 0, v_rot).
- `dv_r/dt = (F_r+D_r)/m − μ/r² + v_t²/r`
- `dv_t/dt = (F_t+D_t)/m − v_r·v_t/r`
- `dθ/dt = v_t/r − v_rot/R`
- Thrust split: `F_r = F·sin(pitch)`, `F_t = F·cos(pitch)`.

**Atmosphere**
- Scale height: H_eff = 1.04·8400 below 12 km, otherwise 0.90·8400.
- Top-of-atmosphere taper: `τ = clamp((110 km − h)/6 km, 0, 1)`.
- Density: `ρ = 1.225·exp(−h/H)·τ`. Pressure follows the same form with 101,325 Pa.
- Temperature: `T = max(190, 288 − 0.0055·min(h, 12 km))`.
- Speed of sound: `a = max(180, sqrt(401.8·T))`.

**Wind**
- Jet stream at 11.5 km peak, 4.2 km width, 26 m/s.
- Live shear profile: `v_wind = ±shear·(0.32 + 0.68·exp(−z²/2))·upper_fade`.

**Air-relative values**
- `v_air_t = v_t − v_rot·r/R − v_wind`. Q = ½ρv².
- Flight-path angle = atan2(v_r, v_air_t) when v_air > 15 m/s.
- Angle of attack = |pitch − fpa| when v_air > 40 m/s.

**Drag**
- Reference area: `A = π·(max(1, D_fairing)/2)²`. Fineness f = clamp(L/D, 1.5, 12).
- `Cd = clamp(0.34/√f, .14, .34) + 0.28·exp(−((M−1.05)/.32)²) + (M>1.25 ? 0.13/√max(.3, M²−.85) : 0)`.
- Without the fairing, Cd ×2.75.
- Booster recovery uses Cd = 1.15 and `A = clamp(6.5 + 0.045·m_prop_s1, 7, 28)`.

**Nozzle and throttle**
- `eps_norm = clamp(ln(ε/8)/ln15, 0, 1)`; `Isp_vac = Isp_base·(0.91 + 0.13·eps_norm)`.
- Back-pressure loss: `loss = clamp(p/101325·(0.045 + 0.0072ε), 0, .72)`; `η = max(.2, 1 − loss)`.
- `F = N·F_vac·η·thrust_disp·clamp(throttle, .32, 1)·active/N`.
- Fuel flow: `ṁ = −F/(Isp_vac·η·g0)`.

**Random variation for test sweeps:** atm_disp ∈ [0.985, 1.015], thrust_disp ∈ [0.99, 1.01], wind_disp ∈ [−1, 1].

### Ways a flight fails or succeeds

**Ascent**
- Destroyed (RUD) if any of these happen:
  - Q > max_q. Default 52 kPa; the starter allows 54 kPa; drops to 14 kPa if the fairing is dropped while still in atmosphere.
  - Q > 5 kPa while Q·sin(AoA) > 0.30·max_q.
  - Unfaired heating > 280 kW/m².
  - Load > 13 g.
- **Orbit counts only when all four hold:** periapsis ≥ 145 km (atmosphere top 110 + 35), e < 0.22, apoapsis < 4 × target altitude, **and** throttle < 0.01 commanded by your script.

**Booster landing**
- Needs: reusable Stage 1, more than 0.1 t of fuel at separation, and a bound program.
- Limits: Q ≤ 72 kPa, ≤ 14.5 g, touchdown ≤ 3.5 m/s.
- Target: back at the pad (RTLS, ≤ 1,500 m pad error) or a downrange droneship (20–680 km).

**Reentry**
- Heating: Sutton-Graves convective `k·sqrt(ρ/R_n)·v³` with R_n = max(.5, .45·D); radiative heating added above 9.5 km/s.
- Ablation starts above 140 kW/m². Burn-through if the ablator runs out while heating is above 220 kW/m².
- Limits: ≤ 14.5 g, touchdown ≤ 8 m/s.
- Parachutes alone: ≤ 14 t on Earth, 0 t on Mars.

**Powered descent:** touchdown ≤ 7.5 m/s (gentler on microgravity bodies), slope ≤ 28°. Divert below 800 m.

**Docking** (Clohessy-Wiltshire): capture within 900 s at ≤ 2.2 m, ≤ 0.45 m/s, inside an 18° cone. RCS acceleration ≤ 0.45 m/s².

### Orbital mechanics from raw `telem`, computed onboard
- Specific energy: `E = ½(v_r² + v_t²) − μ/r`.
- Angular momentum: `h = r·v_t`.
- Eccentricity: `e = sqrt(max(0, 1 + 2E·h²/μ²))`.
- Semi-major axis: `a = −μ/(2E)`.
- `apo = a(1+e) − R`, `peri = a(1−e) − R`.

### Bodies (selection)

| body | g0 (m/s²) | R (km) | atmosphere top (km) | parking orbit (km) | min safe periapsis (km) |
|---|---|---|---|---|---|
| earth | 9.81 | 6,371 | 110 | 220 | 145 |
| moon | 1.625 | 1,737 | 0 | 100 | 45 |
| mars | 3.72 | 3,390 | 115 | 250 | 150 |
| venus | 8.87 | 6,052 | 180 | 300 | 215 |
| ceres | 0.284 | 470 | 0 | 50 | 22.5 |

### Thermal, comms, industry
- **Sunlight fraction per tick:** LEO about 0.66, MEO 0.86, SSO 0.88–0.98, GEO 0.96–0.995. Lunar nights last 14 days.
- **Radiator heat rejection** (Stefan-Boltzmann): `Q = P_cap·louver·(T⁴ − Ts⁴)/9.19e9`.
- **Bus temperature bands:**
  - < 218 K: freeze damage.
  - < 238 K: batteries derate.
  - 238–345 K: nominal.
  - 345–410 K: throttled.
  - > 395 K: −28% health per tick.
- **Cryocoolers** (Carnot): COP = clamp(0.28·T_boil/(T_hot − T_boil), .005, 1.2). Relief valves vent at 285 kPa.
- **Ground passes:** a dish sees ±118° and rotates 129.6° per tick.
  - High-gain bandwidth (Friis): `BW = max(25, dish)·1000/(max(.015, r_AU)²·400)` kbps, ×1.35 with a relay.
  - Low-rate beacon: 8 kbps.
  - Blackout behind the Moon's far side or during solar conjunction, unless a relay is in place.
  - Light lag: ceil(2·lt/31104) ticks.
- **Compute cluster:** 180 kW for 4.5 PFLOPs. Derates above 335 K. Capped by pass bandwidth/1200.
- **Mass driver:** `E_kWh = ½·m·v²/(3.6e6·0.62)`.

---

## 10. Economy and scoring

- **Buying from Earth spot:** price = mid × 1.07 (ask) × exponential AMM impact × regional multiplier. AMM k = 0.00026 for propellants, 0.0052 for xenon, metals and parts.
- **Selling to Earth:** non-exports sell at 0.5× (scrap).
- **Earth export demand:** `P = P_base/(1 + 0.65·Q_world/Q_cap(tick))`, so prices fall as teams flood a market.

| market | base price | Q_cap |
|---|---|---|
| beamed_energy | $480/MWh | 115 → 161 MWh/tick |
| orbital_compute | $620/PFLOP-tick | 90 → 128 |
| zero_g_manufacturing | semis $137.7k/t, ZBLAN $175k/t, biopharma $241.8k/t | 62 → 223 t |
| rare_metals | refined_rare $58.5k/t, thorium $92k/t, PGMs $105k/t | 135 → 432 t |

- Zero-g goods must be physically brought back to Earth through reentry to count as exports.
- **P2P orderbook:** clears once per tick at a uniform price. 0.5% fee. Physical custody is enforced and self-trades are blocked.
- **NEV formula:** cash + escrow + active off-Earth infrastructure ×1.10 (wrecks ×0.05) + fleets, kits, recovered boosters and secondary pads + conservative hub stockpiles − credit debt.
- **Ways to compete** (from The Sim page):
  - LEO services: booster recovery, pad access.
  - Pure trading or licensing flight code.
  - Consortium supply chains, e.g. lunar.
  - GEO/SSO power beaming and orbital compute have the cleanest Earth revenue curves.

---

## 11. Starter Lifter Mk-I (first-orbit vehicle)

| | Propellant | Mass | Engines | Notes |
|---|---|---|---|---|
| Stage 1 | methalox | 410 t (319.8 lox + 90.2 lch4) | 9 × 890 kN = 8,010 kN, ε 16 | reusable (−62% Stage 1 rebuild if recovered) |
| Stage 2 | hydrolox | 110 t (94.27 lox + 15.73 lh2) | 2 × 580 kN = 1,160 kN, ε 78 | |
| Fairing/bus | | 4.8 m × 12.5 m fairing | | max Q 54 kPa, 14 m² solar, 12 m² radiator, 13.5 t to LEO |

### First flight sequence (from the Quickstart)

```json
// batch 1: fuel
{"idempotency_key":"boot-01-fuel-starter","actions":[
 {"kind":"spot_trade","node_id":"earth","commodity":"lox","delta_tonnes":415.0},
 {"kind":"spot_trade","node_id":"earth","commodity":"lch4","delta_tonnes":91.0},
 {"kind":"spot_trade","node_id":"earth","commodity":"lh2","delta_tonnes":16.0},
 {"kind":"refuel_assembly","assembly_id":"asm_starter_lifter_1","lox_tonnes":414.1,"lch4_tonnes":90.2,"lh2_tonnes":15.8}]}
// batch 2: software + launch (azimuth must sit inside your corridor; solve it for your target shell)
{"idempotency_key":"boot-02-launch-leo","actions":[
 {"kind":"upload_flight_software","name":"ascent_v1","phase":"ascent","source":"<tested step() source>"},
 {"kind":"bind_flight_software","assembly_id":"asm_starter_lifter_1","phase":"ascent","program_id":"ascent_v1"},
 {"kind":"launch_transit","assembly_id":"asm_starter_lifter_1","destination_node":"leo_return","launch_azimuth_deg":45.0}]}
```

Then watch for an `action_receipt`, and later `flight_playback` (outcome, diagnostic, apsides).

**Before the real launch:**
- Lint locally.
- Run the local RK4 sim over ~50–100 random-variation seeds.
- Do one $2,000 stand run.
- Check home weather is `clear`.

The cookbook's sample ascent controller:
- pitch 88° below 2 km;
- `88 − 66·frac^0.72` up to 55 km;
- then `clamp(18 − 0.025·v_r, −6, 22)`;
- throttle 0.65 when Q > 0.72·max_q;
- stage separation when Stage 1 fuel ≤ 28 t (leaves reserve for landing);
- fairing jettison above 95 km once Q < 50 Pa;
- SECO when periapsis ≥ 152 km and e < 0.20.

---

## 12. Inconsistencies and gotchas spotted in the docs

- **Refuel numbers:** the Quickstart buys 16 t LH2 but refuels `lh2_tonnes: 15.8`, while tank capacity is 15.73 t. LOX 414.1 is just above 319.8 + 94.27 = 414.07. The server might clamp or reject this. Read the first `action_receipt` carefully, or refuel the exact capacities.
- **Periapsis threshold:** the physics spec says the minimum safe periapsis is 145 km and e < 0.22. The skeleton controller uses 152 km and 0.20 as a safety margin. Fine, but don't cut off below 145.
- **Leaderboard shape:** the protocol spec shows `leaderboard: [{rank, score}]`, while the Docs page example shows `rankings: [{rank, company_id, net_economic_value}]`. Parse defensively, or check `/v1/openapi.json`.
- **Field names on test stands vs uploads:** `script` (flight stand) vs `code` (autonomy stand) vs `source` (upload actions).
- **Off-Earth commands** may sit in `command_queue` until the next high-gain pass. Plan around `queued_for_pass_tick`.
- **Store `(stream_epoch, last_seq)` in the same transaction** as each packet.
- **Only one Azure replica** (`--min-replicas 1 --max-replicas 1`). Two replicas would race on SQLite, and scaling to zero drops the WebSocket.

---

## 13. Recommended repo layout (from the cookbooks)

```
ground_segment/
  ingestor.py        # WS ticket -> stream -> SQLite WAL (schema in cookbook "stream-ingestor")
  astro.py           # azimuth corridor scan; kepler.py J2000 propagation; lambert.py (Izzo/universal variables)
  dispatcher.(py|ts) # idempotent action batches, 0.35/0.8/1.6 s backoff, receipt matching
  daemon.py          # 1 s control loop: weather holds, refuel, launch, orderbook quotes
  strategist.py      # Claude Fable 5.2 every 15–60 s or on events; Durable workflow states
  supervisor.py      # runs all of the above + GET /status on :8080
flight_sw/           # versioned step()/step_site() sources (ascent_v1.py, booster_v1.py, site_fdir_v1.py)
tools/lint_vm.py     # AST linter for the VM subset
tools/local_rk4_ascent.py  # local copy of the sim for dispersion sweeps
schema.sql
Dockerfile           # python:3.12-slim, /data volume, CMD python -m ground_segment.supervisor
```

**Durable workflow states** for each mission: `PLANNED → FUELED → AWAITING_WEATHER → LAUNCHED → IN_TRANSIT → ARRIVED → DEPLOYED`. Advance a state only on a verified stream packet.

**Azure deploy** (from the cookbook):
- `az group create` → `az acr create` → `az acr build -t ground-segment:v1 .` → `az containerapp env create` → `az containerapp create --min-replicas 1 --max-replicas 1 --ingress external --target-port 8080 --secrets ... --env-vars ...=secretref:...`.
- Verify with `curl https://$FQDN/status`, then `az containerapp logs show --follow`.

## 14. Lessons from the live GEO attempt (2026-12-12)

Verified against live receipts and telemetry.

- Earth does not sell `rare_earths`/`refined_rare` ("raw planetary ores or space exports"); silicon is sold.
- `build_assembly` works at any Earth spaceport without owning a pad. Launching from a rival's public pad is automatic but capped by the company's `max_auto_pad_fee` (default $1,800); raise it with `set_peering_policy {max_auto_relay_fee, max_auto_pad_fee}`.
- `refuel_assembly` is capped by total tank capacity (1070.0 t for Heavy-3S). Stoichiometry by mass: methalox 78/22, hydrolox 85.7/14.3.
- Orbital legs REQUIRE `tof_hours`; without it the server priced a wasteful default transfer and refused with "insufficient lox ... need X". Tanks and node inventory are pooled for that check.
- `tof_hours` alone did not fix it. A second GEO burn sent WITH `tof_hours` 6.40 at the tick `python -m ground_segment.lambert leo_equatorial geo_ring` rated best (3,990 m/s) was still refused: "insufficient lox at 'leo_equatorial': need 14.83t" with 58.5 t aboard and 19.6 t payload, i.e. the server priced the leg at ~5.6 km/s. `lambert.py`'s Earth-system dv does NOT match the server and has never been validated on a real orbital leg: do not plan an orbital leg from its numbers or treat its windows as verified.
- A refused `launch_transit` is free and its message reports the propellant shortfall. Probe the server with candidate `tof_hours` / `transfer_mode` values BEFORE launching (it needs a craft at the node, so budget for one).
- Spent upper stages stay live and wreck from thermal runaway within ~250 ticks if nothing manages them; `scrap_assembly` them.
- Off-Earth BOM: one `solar_power_transmitter` (0.40 t rare, 0.45 t semis) or one `compute_cluster` (0.30 / 0.75) builds on Earth; two transmitters (0.80 / 0.90) were refused with "requires Vacuum Orbital Shipyard assembly". Check designs with `market.earth_buildable`.
- Beamed energy coupling x sunlit fraction: LEO 0.62 x ~0.66 vs GEO 1.00 x ~0.97. PowerSat-1T earned $267/tick at `leo_freeflyer` at $209/MWh. Price floor is 25% of base ($120/MWh).
- Collision risk at `leo_freeflyer` went 13% -> 100% within ~700 ticks and killed the satellite in ~200 ticks.
- Anything left in a 100%-collision-risk shell without a bound `step_site` program is destroyed fast. The Heavy-3S upper stage at `leo_equatorial` (76 t of debris) lost 14% health per hit, fell below the 25% transit floor within 11 ticks ("assembly health too low (<25%) for transit") and was shattered at tick 4605, 19 ticks after arrival ("KESSLER ORBITAL COLLISION: uncontrolled H3S-2 shattered"). Packed kits left at the node survived. No insurance payout appeared for the insured rocket.
- So a LEO stopover needs the onward burn already validated and sent on the arrival tick, and a site program with `evade_conjunction` bound to the stage before launch.
- The leaderboard hides other teams' revenue fields (they read 0); they cannot be used to infer who earns.
- `cme_eta_ticks` is -1 when no CME is coming. Test `0 <= eta < N`, never just `eta < N` (`flight_sw/site_powersat_v3.py`).
