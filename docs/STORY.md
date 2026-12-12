# Kevin Swarm (co-36919): the day in one page

Sources: free `whoami` and stream at tick 6144–6161, public `/v1/leaderboard` at tick ~6150, the live log on issue #54, and `git log` (181 commits on 12 Dec).

## Where we stand

| | Morning low | Now (tick 6144, `whoami`) |
|---|---|---|
| NEV | **−$616K** at tick ~5286 (−$672,551, rank 105 of 108, at tick 5057) | **+$645,402** (leaderboard row: $664,890) |
| Leaderboard rank | 105 of 108 | **84 of 128** |
| Cash | $42,913 (tick 4864) | $523,631 (credit debt $2.92M) |
| Beamed power revenue, cumulative | $57,741 (tick 4762) | **$8,658,951**; ~$10.4K per tick over ticks 6129–6161 |
| Off-Earth assets | $94,496 (tick 4314) | $2,662,169 |

NEV turned positive (~$550K) by tick ~5700. Fleet at tick 6158: **19 beaming PowerSats** (GeoSat-A to G, GC7 to GC12, two each) **plus the GeoYard-1 shipyard, all at `geo_ring`**; 17 of the 20 at health ≥ 0.99, none with a fault flag.

## Three best decisions

**1. Pivot from LEO compute and SSO to GEO beamed power.** LEO was a debris field: two stations and two lifters lost at `sso_polar` (ticks 326–350); Compute-Station-3 went from thermal runaway to "KESSLER ORBITAL COLLISION … shattered" in 8 ticks (158→166); 14 Kessler collisions at `leo_freeflyer` in ticks 4468–4497; `sso_polar` read 100% risk with 195 t of debris (tick 4839). `geo_ring` read 3.6–12.8% risk with under 1 t of debris. Beamed power couples at 1.00 at GEO against 0.62 in LEO (SKILL v18.3), and its price rose from $149 to $231/MWh as rivals' LEO supply died (554 → 230 MWh/tick). Beamed revenue went from $57.7K (tick 4762) to $8.66M (tick 6144).

**2. Onboard autonomy driven by live telemetry.** Every satellite runs a `step_site` program checked by the site-survival eval (#115). The stream drove three upgrades in about an hour:
- SEU: the server warned of 8 uncorrected SEUs on GeoSat-A/B (ticks 4941, 4956) under `edge-42049`, which never scrubs. We re-bound all six to `site_power_beam_v2` (`edge-44326`, scrubs at SEU ≥ 1) at tick 5075.
- Storm shed: `site_power_beam_v3` (`edge-44915`, ticks 5273–5275).
- Cold soak: the 37-tick storm shed cold-soaked C, E and F to 241.6 K (damage line 238 K). `site_power_beam_v4` (`edge-45218`) heats below 250 K and warmed them to 293 K. A guardian binds v4 to every new satellite.

Results: debris passes are dodged with 0% damage (e.g. "GC9-S2 evaded 9.7 km/s pass, attitude dodge executed, 0% damage", tick 6129). After the tick-6032 heat pulse, free in-orbit repairs (scrap-stage `structural_parts` at GeoYard-1) brought 11 satellites from 71% to 96% health. At tick 6158 all GeoSats A to G read 1.00.

**3. The autonomous GEO campaign, plus the ascent fix.** `geo_campaign` (dac320f) is a restart-safe mission runner with a payback, price and collision-risk gate (7934558) and no re-post of paid steps. It flew missions 7 to 12 unattended and grew the fleet from 7 to 19 PowerSats. GC8-R reached orbit at a 145.0–145.4 km perigee, right on the 145 km failure line. `ascent_h3h_v2` (`gnc-47501`, 3325baa) cuts off at 182 km: 173 km minimum perigee over 50 sim seeds (151 km for `gnc-39926`), and 183–188 km live.

## Lessons

- **Lox-empty upper stage:** H3S-1 reached LEO with 66.5 t left and 0 t lox, because the shared pool drains in order. The GEO burn needs total propellant (74.74 t accepted for 19.6 t), not a lox ratio.
- **Unpowered craft die at LEO:** H3S-2 flew the same load and was refused the burn. Its stage had no autonomy, took six debris strikes (health 86→15%) and was shattered at tick 4605 with both GeoSat kits aboard. H3S-1 had no site program and hit thermal runaway at 405 K (tick 4240, −$345K of assets). PowerSat-1 was lost at tick 4394.
- **Rules from losses:** bind a site program before launch, scrap stages on arrival, and only buy what passes a stated payback. Each loss became an eval.
- **Cash timing matters:** mission 9 fell $21,135 short when another buyer pushed lox at Alcantara from $219 to $316/t.
