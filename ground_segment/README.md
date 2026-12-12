# groundseg: Space Race strategy physics and economics

The strategy-side part of our Ground Segment. These are planning tools built from `/docs/physics`, `/docs/actions` and the live public catalog. Flight software and the control daemon are owned by the controls team and are not in this package.

## Setup

```bash
cd ground_segment
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/groundseg --refresh catalog     # public, no token needed
.venv/bin/python -m pytest -q
```

## Tools

| Command | What it answers |
|---|---|
| `groundseg transfer A B [--window N --step S]` | Patched-conic Lambert: the best `tof_hours` and departure/arrival dv. With `--window`, a porkchop search over departure ticks. |
| `groundseg sites <shell>` | Ranks the 50 spaceports by ascent dv (rotational assist plus plane change), weather, and the cost of filling a stage at that hub. |
| `groundseg azimuth <spaceport> [shell]` | The `launch_azimuth_deg` inside the range-safety corridor, plus achieved inclination and plane-change penalty. |
| `groundseg dv shell A B` / `dv ascent ALT LAT AZ INC` / `dv payload ISP DRY PROP DV` | Hohmann with plane change, an ascent dv estimate, and payload through a given dv. |
| `groundseg econ assets` | Live macro curves: revenue per tick, lifetime revenue and payback for compute clusters and power transmitters. |
| `groundseg econ fuel HUB PROPELLANT T` | Propellant bill: stoichiometric split, ask price and exponential AMM impact. |
| `groundseg econ credit AMOUNT TICKS` | Cost of Venture Credit (2% origination plus 0.015% per tick) and the yield needed to break even. |
| `groundseg econ zerog` | Margins per batch for zero-g manufacturing, Earth inputs against export index prices. |
| `groundseg budget mod=N ... --node X` | Power, thermal, battery, mass and cost check for a module list. Use it before registering a blueprint. |
| `groundseg ephem` | Fits the ephemeris and shows residuals against the server's `state_vector`s. |
| `groundseg ingest` | Optional. Persistent WebSocket stream ingestor into SQLite. Needs `SPACERACE_API_TOKEN` in `.env`. |

## Physics notes (checked against the live catalog)

- **Server frame:** `state_vector.pos_km = [x, z, -y]` in ecliptic J2000. Sun-parented nodes reproduce to under 1 km.
- **Hidden parents:**
  - Moon: geocentric with a=384,400 km, e=0.0549, i=5.145°, Ω=125.08°, ω=318.15°, M0=135.27°, P=655.728 h. This is exact.
  - L4/L5: the Moon vector rotated ±60°. This is exact.
  - L1/L2: the Moon vector scaled by a/384,400. L1 is within about 50 km, L2 within about 4,000 km.
  - Earth and Jupiter heliocentric orbits: standard elements with M0 fitted from each catalog pull. Errors are about 1,000 km for Earth and 44,000 km for Jupiter.
- **Earth surface sites:** these use an undocumented rotation phase and are not modelled. Launches use azimuth, not Lambert, so this doesn't affect planning.
- **Assumptions to verify against live receipts** (marked `ASSUMPTION` in the code):
  - AMM impact is integrated as `ask·(e^{kQ}−1)/k`.
  - Credit interest compounds per tick.
  - Demand capacity `Q_cap` grows linearly over the match. Live `demand_capacity` from `/v1/market/macro` is used where it's available.
  - A transmitter beams its full 420 kW generation.
  - The ascent-loss allowance is 1,650 m/s. Calibrate it from `flight_playback.delta_v_expended_ms`.
