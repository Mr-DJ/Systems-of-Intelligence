# Dev 2: Flight software

**You own:** `flight_sw/*`, `tools/sim_ascent.py`, `tools/lint_vm.py`, any new `tools/sim_*.py`.
**Already written:** `flight_sw/ascent_v2.py` (190/190 orbits in the local sim), `tools/sim_ascent.py` (0.5 s RK4, dispersions, wind, drag), `tools/lint_vm.py`. `ascent_v1.py` is the cookbook reference; it never reaches orbit in our sim.

## Checklist

- [ ] **10:30 Ground the sim.** When `spacerace-docs/` lands, compare `tools/sim_ascent.py` with `PHYSICS_SPEC.md` and `catalog.json`: atmosphere, drag, nozzle loss, dry mass, fairing/bus mass (currently guessed: 2.0 t and 1.5 t), spaceport lat/elevation. Fix every difference.
- [ ] **10:45 Check the VM contract** in `FLIGHT_VM_SPEC.md`: the step function name and signature, input fields, output keys (`throttle`, `pitch_deg`, staging, fairing). Update `lint_vm.py` and `ascent_v2.py` if they differ.
- [ ] **11:15 Sweep at our spaceport.** `.venv/bin/python tools/sim_ascent.py flight_sw/ascent_v2.py --seeds 50 --lat <lat> --az <az> --elev <m>` with Dev 4's azimuth. Target ≥ 98%.
- [ ] **11:30 One flight-stand run ($2,000).** Only with the team's "go" in chat. Compare the stand result with the sim. Never re-run automatically.
- [ ] **12:00 Hand the script to Dev 3** for the first real launch (file name, the payload mass it was tuned for).
- [ ] **12:30 `booster_landing_v1.py`.** Retrograde pitch `atan2(-v_r, -v_rel_t)`, suicide burn, touchdown ≤ 3.5 m/s, `pitch_deg` set in every phase. Add landing to the sim first (`tools/sim_landing.py`), sweep, then one stand run.
- [ ] **1:45 Whatever the money plan needs** (Dev 4 decides by 11:45): `atmospheric_reentry` or a heavier payload profile. Sim first, then stand.

## Hand-offs

- **From Dev 4:** azimuth and target shell (altitude, inclination).
- **To Dev 3:** qualified script file names and which payload masses they are qualified for.
- **To the Evaluator:** every new script must pass `evals/test_lint.py` and `evals/test_flight_sweeps.py`.

## Kickoff prompt (paste into Claude Code)

```text
I am Dev 2 (flight software) on the Space Race team. Read CLAUDE.md, CLAUDE.local.md, tasks/dev2-flight.md, SPACE_RACE_NOTES.md (especially §12 doc inconsistencies).
If spacerace-docs/ exists, read FLIGHT_VM_SPEC.md and PHYSICS_SPEC.md and list every place where tools/sim_ascent.py, tools/lint_vm.py or flight_sw/ascent_v2.py disagree with them. Don't change code until I've seen the list.
Use /tdd for new flight code. Always run lint_vm.py and a 50-seed sim sweep before suggesting a stand run.
Never call the test stand or launch endpoints yourself; I run paid calls by hand after the team agrees.
```
