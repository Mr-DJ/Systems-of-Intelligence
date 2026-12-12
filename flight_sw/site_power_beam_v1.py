# Power-beaming satellite autonomy (Python-subset VM, step_site).
#
# Lint:    python tools/lint_vm.py flight_sw/site_power_beam_v1.py step_site
# Upload:  upload_site_autonomy {"name": "site_power_beam_v1", "source": <this file>}
# Bind:    bind_site_autonomy {"assembly_id": <PowerSat asm id>, "program_id": "site_power_beam_v1"}
#
# For a PowerSat: frame_orbital + solar_power_transmitter (+ radiator, + battery_bank). The rules make a
# site program mandatory on power-beaming assemblies (doc_flight-vm.txt line 11). Runs once per tick.
#
# What it does, in order:
#   * beams to power_beam_target_node "earth" (unverified, see the PR) at full duty when the bus is in band and the battery is healthy;
#   * thermal: full duty up to 320 K, ramps down to 0.2 at 345 K, 0 above 345 K (v18.3 thermal throttle
#     starts at 345 K, runaway damage above 395 K); heater below 250 K (freeze damage below 218 K,
#     battery derates below 238 K);
#   * power: in eclipse (no solar generation) with a low battery it throttles, so the bus never browns out;
#   * hazards: evade_conjunction when in_conjunction, auto_repair when health drops, power-cycle a latch-up.
# Every telemetry key is read with a default because the live server (v18.3) and our docs (v18.4) differ.
# A missing temperature or battery reading never turns the heater or the beam to full.

def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    beam_target = "earth"  # UNVERIFIED: no doc says which target node is valid for a transmitter
    cmd = {"enabled": True, "power_beam_target_node": beam_target, "heater_kw": 0.0}
    duty = 1.0

    # Thermal (bus_temp_k). Missing: hold half duty, no heater.
    t = num(telem, "bus_temp_k", -1.0)
    if t < 0.0:
        duty = 0.5
    elif t > 345.0:
        duty = 0.0
        cmd["coolant_loop"] = "dual"
    elif t > 320.0:
        duty = 1.0 - 0.8 * (t - 320.0) / 25.0
        cmd["coolant_loop"] = "dual"
    elif t < 250.0:
        cmd["heater_kw"] = clamp((255.0 - t) * 2.0, 0.0, 40.0)

    # Power. battery_pct may come as 0..1 or 0..100; missing counts as half full.
    batt = num(telem, "battery_pct", 0.5)
    if batt > 1.5:
        batt = batt / 100.0
    sunlit = num(telem, "solar_gen_kw", 0.0) > 1.0 or num(telem, "solar_flux", 0.0) > 0.05
    if not sunlit:
        if batt < 0.25:
            duty = 0.0
        elif batt < 0.5:
            duty = min(duty, 0.4)
    elif batt < 0.15:
        duty = min(duty, 0.5)
    if num(telem, "last_power_ratio", 1.0) < 0.9:
        duty = min(duty, 0.6)
    cmd["duty_cycle"] = clamp(duty, 0.0, 1.0)

    # Hazards.
    if num(telem, "in_conjunction", False) == True:
        cmd["evade_conjunction"] = True
    health = num(telem, "health", 1.0)
    if health > 1.5:
        health = health / 100.0
    if health < 0.9:
        cmd["auto_repair"] = True
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
    if num(telem, "edac_seu_count", 0) > 8:
        cmd["edac_scrub"] = True
    return cmd
