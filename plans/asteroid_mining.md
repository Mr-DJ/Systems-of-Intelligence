# Asteroid mining plan: Kevin Swarm (co-36919)

Research only. Nothing here has been executed. Every paid step needs the user's OK in the main session.
Written 12 Dec 2026 at about 11:55 PST (tick ~1290, cash $2.78M, NEV $3.08M).
Sources: `spacerace-docs/` (PHYSICS_SPEC, ACTIONS_REF, schema.json, catalog.json), `SPACE_RACE_NOTES.md`, free `whoami` and `/v1/rfps`.
The transfer numbers come from `plans/asteroid_mining_lambert.py`, a patched-conic Lambert scan of the catalog J2000 elements.

## TL;DR

- **Best target: `nea_kamooalewa`** (quasi-satellite). Its launch window repeats about every 1,000 ticks (~42 min of wall-clock time), and it has the fastest round trip.
  - Outbound from LEO: **4.72 km/s** escape burn plus **0.98 km/s** to match the asteroid. Depart at **tick 2450** with **`tof_hours: 6393.6`** (740 ticks).
  - Return: **1.5 km/s**. Leave at tick ~4010 with `tof_hours: 8121.6`, which puts it home at tick ~4950 (≈ 2:25 PM).
  - Backup window: depart at tick 3460, also `tof_hours: 6393.6`.
- **Second choice: `nea_bennu`.** Its round trip is cheaper (5.9 km/s in total), but the only good window departs at tick ~1780–1800 (≈ 12:14 PM). That is too soon to be ready. The next window is at tick ~2820, needs 6.5 km/s outbound, and gets home too late.
- **What sells:** only the `rare_metals` products returned to Earth by reentry are worth carrying: `refined_rare` $58.5k/t, `thorium_isotopes` $92k/t, `pgms` $105k/t. They are sold with `spot_trade` with negative `delta_tonnes` at `earth`. Water ice and propellant are worth ~$2k/t in orbit, so they are not a business.
  - PGMs need a metallic body (1986 DA or Psyche, 8–16 km/s round trip), so they are out of reach.
  - Realistic product from Kamo'oalewa or Bennu: `refined_rare` (rare_earths → `refine_rare_earths` recipe), and possibly `thorium_isotopes`. Which one depends on deposits that only a survey reveals.
- **Cost vs revenue:** the stack needs **~100 t in LEO**, which is ~8 Starter Lifter flights. Estimated cost is $1.4–2.4M. One return capsule lands ≤ 14 t, so one trip brings back about 5 t of `refined_rare` (~$290k).
- **Recommendation: do not start asteroid mining for today's finals.** It is NEV-negative by roughly $1–2M at 4:30 PM. It also needs four new flight programs (`powered_descent` with grapple, `atmospheric_reentry` at 11.9 km/s, site autonomy, and possibly docking) to work first time. Section 6 lists what would change this.

## 1. Target choice (Lambert from catalog elements)

How the numbers were computed:
- Patched conics, single revolution, prograde.
- Escape burn from a 400 km circular parking orbit: `dv = sqrt(vinf² + 2μ/r) − v_circ`.
- Asteroid capture burn = |v_arrival − v_asteroid|. NEA gravity is negligible.
- On the return, Earth's atmosphere captures the vehicle, so there is no braking burn. Entry v∞ was capped at 7 km/s, which gives an entry speed of ≤ 13.2 km/s.
- Earth's heliocentric orbit is the standard J2000 element set with t = 0 at tick 0. It matches the catalog's Earth position at tick 643 to within 0.1°.
- The catalog's `state_vector` axes are `(x, z, −y)` of the usual Kepler rotation. `ground_segment/astro.py` does not account for that; only position vectors are affected.

Cheapest outbound from LEO (departing between tick 1060 and ~2600):

| target | LEO escape | asteroid capture | total | depart tick | `tof_hours` |
|---|---|---|---|---|---|
| **nea_bennu** | 3.96 | 1.48 | **5.44** | 1800 | 10368.0 |
| **nea_kamooalewa** | 4.72 | 0.98 | **5.70** | 2450 (also 1440, 3460) | 6393.6 |
| nea_didymos | 4.41 | 1.00 | 5.41 | 1890 | 14256.0 (too slow) |
| nea_itokawa | 4.03 | 1.61 | 5.64 | 2550 | 9676.8 |
| nea_apophis | 3.51 | 4.20 | 7.71 | 2400 | 10540.8 |
| nea_ryugu | 4.66 | 3.10 | 7.76 | 1960 | 17798.4 |
| nea_eros | 5.00 | 3.52 | 8.52 | 2150 | 8726.4 |
| nea_1986da (metallic, PGMs) | 5.47 | 2.83 | 8.29 | 1340 | 22377.6 |
| belt_psyche (metallic, PGMs) | 6.21 | 4.28 | 10.49 | 1740 | 14688.0 |

Full round trips that are home before the finals (tick ≈ 7,925):

| target | total Δv | outbound | return | home tick |
|---|---|---|---|---|
| **kamooalewa** | **7.2** | dep 2450, tof 740 | dep 4010, tof 940 (8121.6 h), 1.49 km/s, entry v∞ 4.1 | **4950** |
| kamooalewa (fast) | 8.7 | dep 2450, tof 740 | dep 3230, tof 730 (6307.2 h), 2.96 km/s | 3960 |
| bennu | 5.9 | dep 1775, tof 1240 | dep 5780, tof 1065, 0.48 km/s | 6845 |
| didymos | 6.5 | dep 1875, tof 1590 | dep 4105, tof 1790 | 5895 |
| apophis | 6.5 | dep 4375, tof 1040 | dep 5605, tof 765 | 6370 |
| itokawa | 7.0 | dep 2525, tof 1165 | dep 3755, tof 1590 | 5345 |

Notes:
- Kamo'oalewa wins on schedule: it has repeating windows and a short 740-tick (31 min) cruise.
- Bennu has the lowest Δv but its only window is in about 20 minutes.
- The `tof_hours` in the transfer equals ticks × 8.64. The server evaluates its own Lambert solution at `(depart, tof_hours)`, so launch within a few ticks of the planned departure tick or rerun the scan.
- `launch_transit` departs at the tick when the action executes. Rerun `plans/asteroid_mining_lambert.py` (`leg(EARTH, oe, t0, tof)`) for the actual tick.

## 2. What sells, and where

| product | how it is made | where it sells | price |
|---|---|---|---|
| `refined_rare` | `refine_rare_earths`: 1.6 t rare_earths → 0.48 t refined_rare + 0.3 t metals (processor) | Earth `spot_trade`, `rare_metals` curve | $58.5k/t base, nobody supplying yet (`saturation 0`) |
| `thorium_isotopes` | `enrich_thorium_fuel`: 2.0 t rare_earths + 1.5 t regolith → 0.35 t thorium + 0.4 t metals | Earth `spot_trade`, `rare_metals` curve | $92k/t |
| `pgms` | `carbonyl_pgm_refining` (needs `requires_pgm_deposit`, so metallic bodies only) | Earth | $105k/t (unreachable, see §1) |
| `water_ice` → `lox`/`lh2` | `electrolyze_ice`: 1.8 ice → 1.6 lox + 0.2 lh2 | P2P orderbook at an orbital hub (`leo_return`: lox $1.8k, lh2 $5.9k reference) | ~$2.3k per t of ice. Earth price is $105/t, so water is a fuel business, not a profit business |

How Earth sales work:
- Earth prices follow `P = P_base / (1 + 0.65·Q_world/Q_cap)`, with `Q_cap` ≈ 154 t/tick today. 5–10 t sold at once costs only ~2–4% of the price.
- Only off-Earth-provenance goods that physically come back through reentry get the export price. Anything else sells at 0.5×.
- Rare metals are worth almost nothing in orbit (LEO hub `refined_rare` is $4.4k). They must come back to Earth.

RFPs (free `/v1/rfps`, tick 1023):
- `metallic_nea_thorium_return`: 7 t thorium to Earth, $980k. Bids closed at tick 1160, and delivery is due at tick 9560, after the finals.
- `earth_reentry_rare_sample`: 8 t refined_rare, $680k. Bid deadline tick 380, already passed, 0 bids.
- `hera_apophis_nea_survey` ($380k, 3 bodies surveyed): bid deadline tick 580, passed, 0 bids.
- Watch `/v1/rfps` for these templates coming back. A reopened `earth_reentry_rare_sample` would pay about 2.3× the spot value of the same 8 t.

## 3. Action chain, cost per step, launches

Architecture:
- Leave a **mining outpost** on the asteroid. Active off-Earth infrastructure counts toward NEV at ×1.10.
- Send a separate **return capsule** that brings the product home under a heatshield and parachutes (chutes land ≤ 14 t).
- Both ride to the asteroid on a vacuum **transfer stage** refuelled in LEO.

Costs:
- Module prices are the catalog `import_cost` × 0.95 (Andøya manufacturing).
- **L** is the cost of one Starter Lifter flight to orbit. Propellant at Andøya is about $85k; vehicle rebuild or refurbishment is extra. The main session knows the real figure from the earlier launches. This plan uses **L = $150–300k**.

### Step-by-step

| # | action(s) | details | cash |
|---|---|---|---|
| 0 | Prereqs (free) | Ingestor running (geoscans, `assay_discovery` and `flight_playback` exist only in the stream). Lint and simulate the new flight programs. | $0 |
| 1 | `register_blueprint` **"KS-Miner-Outpost"** | `frame: frame_static`, `modules: [extractor, processor, solar_array, solar_array, radiator, sensor_suite]`. Dry ≈ 13.2 t, 240 kW generated vs ~105 kW drawn, radiator 180 kW vs ~90 kW of heat. | $0 |
| 2 | `design_parametric_vehicle` **"KS-Return-Capsule"** | `frame: frame_orbital`, one hydrolox stage (`propellant_mass_t: 5.0`, 1 engine, 60 kN, ε 80), `heatshield: {diameter_m: 3.5, ablator_mass_t: 0.6, lift_to_drag: 0.3, has_chutes: true}`, `cargo_capacity_t: 8`. ≈ 11 t wet. Return burn 1.5 km/s with Isp ~470 s leaves ≈ 1 t margin; landed mass ≈ 11 t ≤ 14 t chute limit. | $0 |
| 3 | `design_parametric_vehicle` **"KS-NEA-Tug"** | `frame: frame_orbital`, `vacuum_only: true`, one hydrolox stage with `propellant_mass_t: 80`, 1–2 engines, ε 80 (dry ≈ 6.8 t). Needs 5.7 km/s while carrying 24.2 t of kits. | $0 |
| 4 | `build_assembly` ×3, `packed: true` | Outpost kit ≈ $113k (frames + modules). Capsule ≈ $70–90k. Tug ≈ $60–100k (the parametric price is not published; read the receipt). | **≈ $250–300k** |
| 5 | Launch 1: Lifter to `sso_polar` with `kits: [tug, capsule]` | Andøya corridor −20..95°. Use `launch_azimuth_deg` ≈ −11° for 97.6°; leo_return (51.6°) would cost a 17.7° plane change. | L |
| 6 | Launch 2: Lifter to `sso_polar` with `kits: [outpost]` | 13.2 t, just inside the 13.5 t Lifter capacity | L |
| 7 | Launches 3–8: tanker flights to `sso_polar` | Each carries `cargo: {lox: ~11.5, lh2: ~1.9}`. The hub stores only 65 t, so `refuel_assembly` the tug between flights. 6 × ~13 t ≈ 78 t of hydrolox; the propellant itself is ≈ $20k. | **6 L** |
| 8 | `deploy_kit` the tug; `refuel_assembly` to 80 t | | $0 |
| 9 | `launch_transit` tug | `destination_node: nea_kamooalewa`, `tof_hours: 6393.6`, `transfer_mode: lambert`, `kits: [outpost, capsule]`, at tick 2450 ± few. | propellant already paid |
| 10 | Arrival at tick ~3190 | `deploy_kit` the outpost and capsule. If kits only unpack on a surface site, `launch_transit` with `target_body: nea_kamooalewa` + lat/lon and a bound **`powered_descent`** program (`anchor_grapple: true` below 40 m; touchdown ≤ `clamp(0.45·v_esc, 1.2, 4.5)` m/s). | $0 |
| 11 | Survey | Wait for `assay_discovery` (survey level +1 every 6 ticks with a sensor). Optionally `scan_surface_swathe` (`radius_deg` 12) to choose the best 5×5 cell. | $0 (power only) |
| 12 | `upload_site_autonomy` + `bind_site_autonomy` **`site_v1`** | `step_site`: keep the bus at 245–335 K, shed load on flares or CMEs, power-cycle on SEL. Return `{extract_target: "rare_earths", recipe: "refine_rare_earths", duty_cycle: 1.0}`. Switch to `enrich_thorium_fuel` if the assay shows thorium-grade rare_earths plus regolith (thorium pays $92k/t vs $58.5k/t). Lint locally; one autonomy stand run is $750. | $750 |
| 13 | `set_policy` (outpost) | Same extract_target and recipe as a fallback. Recipe yield ramps from 0.38 by +0.155 per step (mastery cap 1.12). | $0 |
| 14 | Mine ~800 ticks (3190 → 4010) | Not the bottleneck: the processor takes 1 t/tick → 0.3 t/tick refined_rare. The limit is what the capsule carries (8 t). Needs rare_earths grade ≳ 1% to fill 5–8 t. | $0 |
| 15 | `transfer_cargo` or load the capsule | Load up to ~5 t of `refined_rare`. | $0 |
| 16 | `launch_transit` capsule | `destination_node: earth_andoya` (or `earth`), `tof_hours: 8121.6` at tick ~4010 (or `6307.2` at tick ~3230 for the fast return), `entry_fpa_deg` ≈ −5 to −6. Bind an **`atmospheric_reentry`** program: entry ≈ 11.9 km/s, so radiative heating applies above 9.5 km/s; limits ≤ 14.5 g, ablator must not run out. | $0 |
| 17 | `spot_trade` at `earth` | `commodity: refined_rare`, `delta_tonnes: −5.0`. | **+≈ $285k** |

### Launches and cash

| item | low (L=$150k) | high (L=$300k) |
|---|---|---|
| Kits (outpost, capsule, tug) | $250k | $300k |
| 8 Lifter flights | $1.20M | $2.40M |
| Test stands (1 autonomy + 2–4 flight runs on the new phases) | $5k | $10k |
| **Spend** | **$1.46M** | **$2.71M** |
| Revenue, trip 1 (5 t refined_rare) | $285k | $285k |
| NEV credit for the outpost left active (1.10 × ~$113k, appraisal rule not verified) | $124k | $124k |
| **Net NEV change by 4:30 PM** | **≈ −$1.05M** | **≈ −$2.3M** |

Later trips reuse the outpost. Each costs one capsule kit (~$80k) plus about 3 flights (capsule, then ~22 t of propellant for its 5.7 km/s outbound), roughly $0.5–1M, for $285k returned (up to $470k at 8 t). **Every trip loses money at Starter Lifter economics.** The only exception is if a re-released `earth_reentry_rare_sample` RFP pays ~$85k/t.

## 4. Wall-clock timeline (2.5 s per tick; tick 1286 = 11:53 PST; 4:30 PM ≈ tick 7925)

| event | tick | clock |
|---|---|---|
| Bennu window (missed) | 1780 | 12:14 |
| **Kamo'oalewa depart** (tug fuelled in SSO, 8 flights done) | 2450 | **12:42** |
| Arrive, land, deploy, survey | 3190–3230 | 13:13–13:15 |
| Fast return departs (2.96 km/s) / standard return (1.49 km/s) | 3230 / 4010 | 13:15 / 13:47 |
| **Capsule home, first sale** | 3960 / 4950 | **13:45 / 14:26** |
| Backup window: depart, then home | 3460 → ~5200–5950 | 13:24 → 15:20–15:50 |

Can revenue arrive before 4:30 PM? **In sim time, yes.** Even the backup window gets home by ~3:50 PM.

**In practice, almost certainly not by the 12:42 window.** Eight launches and three kit builds must happen in the next ~45 minutes (~1,160 ticks). The `powered_descent` (microgravity grapple), `atmospheric_reentry` and `step_site` programs do not exist yet and need test-stand passes.

The backup 13:24 window is the realistic earliest. It still needs ~8 launches (Andøya weather is 0.69 clear) and those three programs working first time.

Expected revenue: ~$58.5k/t refined_rare, or $92k/t if thorium. A trip carries 5–8 t, so **$0.29–0.47M per trip** (up to $0.74M as thorium). That is below the ~$1.5–2.7M first-trip cost.

## 5. Main risks

1. **Economics:** about 100 t in LEO per first trip at 13.5 t per Lifter flight. Even at L = $150k we lose about $1M of NEV by the finals.
2. **Unknown deposits:** the catalog has "strictly zero deposits". Kamo'oalewa and Bennu may have little or no `rare_earths`, and the survey only happens after ~$1.5M is spent. There is no free way to check first.
3. **Three or four new flight programs** with no local simulator: microgravity `powered_descent` (grapple below 40 m, touchdown ≤ ~1.2 m/s), 11.9 km/s `atmospheric_reentry` (radiative heating plus ablator sizing), `step_site` FDIR, and `orbital_docking` if kits cannot ride inside the tug.
4. **Mechanics not covered by the docs:**
   - whether a kit stowed on a tug can be deployed at an asteroid node without landing;
   - whether `launch_transit` from `sso_polar` charges a plane change toward the escape asymptote;
   - how the parametric tug price is computed;
   - whether `refuel_assembly` works from hub inventory delivered as `cargo`;
   - LH2 boil-off of 0.22%/tick (~1.6 t lost over 740 ticks of cruise).
5. **Timing:** each Lambert solution is valid only for its departure tick. Weather scrubs at Andøya (31% not clear) can push the last tanker past the window. The next window is ~1,000 ticks later.
6. **Provenance:** sale at the export price assumes the server tags asteroid-extracted ore as an off-Earth export. If not, it sells at 0.5×.
7. **Comms:** off-Earth commands queue until a `high_gain_pass` (dish ±118°), and Kamo'oalewa is 0.7 AU away. Set the policy and autonomy before departure, or accept delays of up to about a tick per command.

## 6. What would change the recommendation

- **A cheaper path to orbit.** A heavy launcher (frame_launcher max payload 40 t; S1 ≤ 650 t / 26 MN, S2 ≤ 320 t / 12 MN) could carry the stack in 3 flights. With booster landing working (−62% on Stage 1 rebuilds), a trip could approach break-even.
- **Ion propulsion, if the server only checks propellant via Tsiolkovsky.** A `xenon_hall` tug (Isp ~2,900 s) would need only ~6 t of xenon for 5.7 km/s instead of ~74 t of hydrolox, and the whole stack would fit in ~3 flights. The catch is the jet-power cap of 21.9 kW per newton of thrust: 240 kW of solar gives ~11 N. The docs don't say whether the patched-conic transit enforces thrust. Only a paid transit would show it.
- **A reopened rare-return RFP:** `earth_reentry_rare_sample` pays $680k for 8 t. Watch `/v1/rfps` (free).
- **A cheaper refining test (out of scope, provenance unverified):** buy `rare_earths` on Earth ($4.9k/t at ask), refine them in orbit with a `processor`, and reenter the product. 13.5 t of rare_earths gives 4 t of refined_rare: $237k if treated as an export, $118k at the 0.5× scrap rate. The asteroid adds nothing to this test. Try it only if a teammate can confirm how provenance is tagged.

## Appendix: reproduce

```bash
python3 plans/asteroid_mining_lambert.py   # prints the Kamo'oalewa / Bennu legs above
```

`leg(dep_elements, arr_elements, depart_tick, tof_ticks)` returns `(v∞ at departure, v∞ at arrival)` in km/s. `oberth(v∞)` converts that to the LEO escape burn. Use `EARTH` for Earth's elements and `nodes[id]["orbital_elements"]` for any catalog body.
