# PowerSat site autonomy v3 (step_site). Keeps the beam on; every telemetry key read with a default.
# v1/v2 bug: cme_eta_ticks is -1 when no CME is coming, and "eta < 2" read that as imminent, so the beam was
# switched off every tick. Here a CME counts only when 0 <= eta < 2.
# Coolant runs on loop_b: the server reported a Loop-A header leak on asm-41918 at tick 4199.


def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    cmd = {"enabled": True, "duty_cycle": 1.0, "heater_kw": 0.0, "coolant_loop": "loop_b"}

    if num(telem, "sel_latched", False) == True:
        cmd["duty_cycle"] = 0.0
        cmd["avionics_power_cycle"] = True
        return cmd

    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True

    eta = num(telem, "cme_eta_ticks", -1)
    if num(telem, "flare_active", False) == True or (eta >= 0 and eta < 2):
        cmd["duty_cycle"] = 0.0
        cmd["enabled"] = False

    bus = num(telem, "bus_temp_k", 290.0)
    if bus < 245.0:
        cmd["heater_kw"] = 20.0
    elif bus > 360.0:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.2)
    elif bus > 335.0:
        cmd["duty_cycle"] = min(cmd["duty_cycle"], 0.6)

    if num(telem, "health", 1.0) < 0.9:
        cmd["auto_repair"] = True

    if num(telem, "solar_dust_coat", 0.0) > 0.15:
        cmd["eds_dust_sweep_kw"] = 10.0
    return cmd
