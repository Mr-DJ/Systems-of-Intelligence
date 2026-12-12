# Site program for a power-beaming satellite (Python-subset VM, step_site).
#
# Lint:    python3 tools/lint_vm.py flight_sw/site_power_beam_v2.py step_site
# Upload:  upload_site_autonomy {"name": "site_power_beam_v2", "source": <this file>}
# Bind:    bind_site_autonomy {"assembly_id": <asm-* id from telemetry>, "program_id": <edge-* id>}
#
# Written by Dev 1 during the PowerSat-1 flight (issue #54) and reviewed by Dev 2. What the flight showed:
#   * PowerSat-1 earned $267 per tick with no program and no beam target. Two programs that cut the duty cycle
#     for a CME, eclipse or battery reading switched the beam off for 47 ticks. So this program never switches
#     the beam off except to protect the bus (heat, a double coolant leak, a latch-up), and it sets no
#     power_beam_target_node.
#   * `enabled` is sent as True on every tick, because False latches on the server.
#   * The parked upper stage had no program bound and burned out at 405 K. Bind a program to every craft.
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
        cmd["heater_kw"] = clamp((250.0 - t) * 2.0, 0.0, 40.0)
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
    if num(telem, "edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
        duty = 0.0
    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True
    cmd["duty_cycle"] = clamp(duty, 0.0, 1.0)
    return cmd
