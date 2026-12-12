# Keep a spent upper stage alive at an orbital node (step_site): evade debris, scrub radiation upsets,
# power-cycle a latch-up. No cryocooler: on a stage radiator it overheats the bus.


def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    cmd = {"enabled": True, "heater_kw": 0.0, "cryocooler_kw": 0.0, "edac_scrub": True, "coolant_loop": "loop_b"}
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True
    if num(telem, "health", 1.0) < 0.95:
        cmd["auto_repair"] = True
    if num(telem, "bus_temp_k", 290.0) < 235.0:
        cmd["heater_kw"] = 10.0
    return cmd
