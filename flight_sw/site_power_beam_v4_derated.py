# v4_derated = v4 with duty capped at 0.25, for a satellite too damaged to repair (GC11-S2, tick 6240).
# v4 = v3 + cold-soak rule: below 250 K stow the coolant loop and heat harder (up to 100 kW).
# Site program for a power-beaming satellite (Python-subset VM, step_site).
#
# Lint:     python3 tools/lint_vm.py flight_sw/site_power_beam_v4.py step_site
# Dry-run:  python3 tools/sim_site.py flight_sw/site_power_beam_v4.py
# Upload:   upload_site_autonomy {"name": "site_power_beam_v4", "source": <this file>}
# Bind:     bind_site_autonomy {"assembly_id": <asm-* id from telemetry>, "program_id": <edge-* id>}
#
# This is site_power_beam_v2 (reviewed in #112) plus one rule: take the load off for a solar flare or a CME
# within 2 ticks, as the organizers' site cookbook asks. Outside a storm it returns exactly what v2 returns
# (tests/dev2/test_site_power_beam_v3.py compares the two). What the flights showed (issue #54):
#   * PowerSat-1 earned with no program and no beam target, so this program sets no power_beam_target_node.
#   * Two programs read cme_eta_ticks = -1 ("none inbound") as a storm and kept the beam off for 47 ticks.
#     Here a CME counts only when 0 <= eta <= 2, and the beam is back on the first tick after the storm.
#   * `enabled` is sent as True on every tick, because False latches on the server. The storm shed is
#     duty_cycle 0, never enabled False.
#   * PowerSat-1 and a parked stage burned out near 405 K. No load at or above 345 K.
# No docstring on purpose: the live compiler rejects triple-quoted strings.

def num(telem, key, default):
    # A reading that is missing or null counts as the default. A null compared with a number would raise, and
    # a program that raises leaves its last commands latched at full draw.
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    t = num(telem, "bus_temp_k", 290.0)
    cmd = {"enabled": True, "coolant_loop": "dual", "auto_repair": True, "heater_kw": 0.0}
    duty = 1.0
    # thermal: full duty up to 335 K (the top of the cookbook's 245..335 K band), then down to 0 at 345 K, where
    # the server starts throttling anyway; heat below 245 K. PowerSat-1 warmed 0.28 K per tick for most of its
    # life but 2 to 9 K per tick at the end (346 K at tick 4380, 405 K at 4394), so the cut cannot wait.
    if t >= 345.0:
        duty = 0.0
    elif t > 335.0:
        duty = 1.0 - (t - 335.0) / 10.0
    if t < 245.0:
        cmd["heater_kw"] = clamp((260.0 - t) * 5.0, 0.0, 100.0)
    # coolant: leave a leaking loop and never go back onto it
    la = num(telem, "loop_a_kpa", 250.0)
    lb = num(telem, "loop_b_kpa", 250.0)
    if la < 215.0 or mem.get("pa", la) - la > 5.0:
        mem["a_bad"] = True
    if lb < 215.0 or mem.get("pb", lb) - lb > 5.0:
        mem["b_bad"] = True
    mem["pa"] = la
    mem["pb"] = lb
    a_bad = mem.get("a_bad", False)
    b_bad = mem.get("b_bad", False)
    if a_bad and not b_bad:
        cmd["coolant_loop"] = "loop_b"
    elif b_bad and not a_bad:
        cmd["coolant_loop"] = "loop_a"
    elif a_bad and b_bad:
        cmd["coolant_loop"] = "loop_a" if la >= lb else "loop_b"
        duty = min(duty, 0.6)
    # radiation and debris
    eta = num(telem, "cme_eta_ticks", -1.0)
    if num(telem, "flare_active", False) == True or (eta >= 0.0 and eta <= 2.0):
        duty = 0.0
    if num(telem, "edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
        duty = 0.0
    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True
    # cold soak (live at tick 5279: GeoSats C, E, F stuck near 241.7 K with both loops running): the server asks
    # to stow the coolant loop and heat. Stow below 250 K; the leak rule above still picks the loop when warm.
    if t < 250.0:
        cmd["coolant_loop"] = "stowed"
    cmd["duty_cycle"] = clamp(min(duty, 0.25), 0.0, 1.0)  # derated: health below 40%, no avionics to repair
    return cmd
