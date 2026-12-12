# Orbital compute station edge autonomy (step_site, runs once per sim tick onboard).
# Goal: keep the 180 kWe compute cluster running at max duty while staying inside
# the 218..335 K junction window and never browning out the bus.

def step_site(telem, mem):
    t = telem.get("bus_temp_k", 290.0)
    batt = telem.get("battery_pct", 1.0)
    if batt > 1.5:
        batt = batt / 100.0
    pr = telem.get("last_power_ratio", 1.0)
    cmd = {"enabled": True, "coolant_loop": "dual", "auto_repair": True, "heater_kw": 0.0}

    duty = mem.get("duty", 1.0)
    # thermal: compute derates linearly above 335 K, runaway damage above 395 K
    if t > 330.0:
        duty = duty - 0.15
    elif t > 320.0:
        duty = duty - 0.05
    elif t < 300.0 and batt > 0.35 and pr > 0.97:
        duty = duty + 0.1
    # power: never drain the battery into a brownout
    if batt < 0.20 or pr < 0.9:
        duty = duty - 0.2
    duty = clamp(duty, 0.2, 1.0)
    mem["duty"] = duty
    cmd["duty_cycle"] = duty

    # freeze protection (< 218 K damages hardware, < 238 K derates battery)
    if t < 245.0:
        cmd["heater_kw"] = clamp((250.0 - t) * 2.0, 0.0, 40.0)

    # coolant FDIR: isolate a leaking loop (latched in mem so we never flip back onto a leak)
    la = telem.get("loop_a_kpa", 250.0)
    lb = telem.get("loop_b_kpa", 250.0)
    pa = mem.get("pa", la)
    pb = mem.get("pb", lb)
    if la < 215.0 or pa - la > 5.0:
        mem["a_bad"] = True
    if lb < 215.0 or pb - lb > 5.0:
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
        duty = clamp(duty, 0.2, 0.6)
        cmd["duty_cycle"] = duty

    # radiation / avionics hygiene
    if telem.get("sel_latched", False):
        cmd["avionics_power_cycle"] = True
    if telem.get("edac_seu_count", 0) > 8:
        cmd["edac_scrub"] = True
    if telem.get("in_conjunction", False):
        cmd["evade_conjunction"] = True
    if telem.get("solar_dust_coat", 0.0) > 0.2:
        cmd["eds_dust_sweep_kw"] = 5.0
    return cmd
