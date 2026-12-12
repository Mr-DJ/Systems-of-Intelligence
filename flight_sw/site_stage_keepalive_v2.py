# Keep a spent upper stage alive at an orbital node (step_site): evade debris, scrub radiation upsets,
# power-cycle a latch-up. v2 adds cryo ullage control: v1 ran the cryocooler at 0 kW and the tanks
# self-pressurized to 315 kPa (relief vents above 285 kPa). Cooler power scales with the worst ullage.


def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def cryo_kw(telem):
    ull = num(telem, "lox_ullage_kpa", 0.0)
    v = num(telem, "lh2_ullage_kpa", 0.0)
    if v > ull:
        ull = v
    v = num(telem, "lch4_ullage_kpa", 0.0)
    if v > ull:
        ull = v
    if ull > 250.0:
        return clamp((ull - 240.0) * 1.5, 20.0, 120.0)
    aboard = num(telem, "fuel_lox_t", 0.0) + num(telem, "fuel_lh2_t", 0.0) + num(telem, "fuel_lch4_t", 0.0)
    if aboard > 0.0:
        return 10.0
    return 0.0


def step_site(telem, mem):
    cmd = {"enabled": True, "heater_kw": 0.0, "cryocooler_kw": 0.0, "edac_scrub": True, "coolant_loop": "loop_b"}
    cmd["cryocooler_kw"] = cryo_kw(telem)
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True
    if num(telem, "health", 1.0) < 0.95:
        cmd["auto_repair"] = True
    if num(telem, "bus_temp_k", 290.0) < 235.0:
        cmd["heater_kw"] = 10.0
    return cmd
