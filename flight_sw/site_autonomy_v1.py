# Off-Earth site autonomy controller (Python-subset VM, step_site).
#
# Lint:     python3 tools/lint_vm.py flight_sw/site_autonomy_v1.py step_site
# Dry-run:  python3 tools/sim_site.py is for power-beaming satellites; this program is the general one and sheds
#           load on a low battery and for an inbound CME, which a beaming satellite should not do.
# Upload:   upload_site_autonomy {"name":"site_v1","source":...}
#
# Bound to every off-Earth mining/refining/fabrication/relay assembly and to parked stages. Runs once per tick
# at zero light-time lag. Order of the reflexes, from the organizers' site cookbook and from what killed our
# craft on the day (issues #72 and #54):
#   1 a latch-up: power-cycle the avionics with duty 0 (latched commands otherwise run at full draw)
#   2 debris: evade when collision_risk_pct is over 1.2 or a conjunction is flagged
#   3 radiation: park for a flare or a CME within 2 ticks (cme_eta_ticks is -1 when none is inbound)
#   4 thermal: hold the bus in 245..335 K; no load at or above 345 K (runaway damage starts at 395 K)
#   5 coolant: leave a leaking loop and never go back onto it
#   6 power: shed load as the battery drains
# Every reading goes through num(): a missing or null value counts as its default. A program that raises leaves
# its last commands latched. `enabled` is sent on every tick, because False latches on the server.
# No docstring on purpose: the live compiler rejects triple-quoted strings.


def num(telem, key, default):
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def step_site(telem, mem):
    cmd = {"enabled": True, "auto_repair": True, "heater_kw": 0.0, "coolant_loop": "dual"}

    # 6. Power: shed industrial duty cycle as the battery drains. battery_pct may arrive as 0..1 or 0..100.
    battery = num(telem, "battery_pct", 1.0)
    if battery > 1.5:
        battery = battery / 100.0
    duty = 1.0
    if battery < 0.30:
        duty = 0.0
    elif battery < 0.60:
        duty = 0.5

    # 4. Thermal: heat well before the bus freezes (damage below 218 K, batteries derate below 238 K), and take
    # the load off before the server's 345 K throttle point.
    bus = num(telem, "bus_temp_k", 290.0)
    if bus < 245.0:
        cmd["heater_kw"] = clamp((250.0 - bus) * 2.0, 0.0, 40.0)
    if bus >= 345.0:
        duty = 0.0
    elif bus > 335.0:
        duty = min(duty, 1.0 - (bus - 335.0) / 10.0)

    # 5. Coolant: a loop is bad below 215 kPa or when it drops more than 5 kPa in a tick; latched in mem.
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

    # Cryogenic propellant: run the cryocooler while LH2 is aboard, but not in a brownout or on a hot bus.
    if num(telem, "fuel_lh2_t", 0.0) > 0.0 and battery >= 0.30 and bus < 340.0:
        cmd["cryocooler_kw"] = 20.0
        cmd["purge_valve_open"] = False

    # Dust: sweep the arrays when the coat builds up.
    if num(telem, "solar_dust_coat", 0.0) > 0.15:
        cmd["eds_dust_sweep_kw"] = 10.0

    # 3. Radiation: park the site during a flare or with a CME within 2 ticks. -1 means none inbound.
    eta = num(telem, "cme_eta_ticks", -1.0)
    if num(telem, "flare_active", False) == True or (eta >= 0.0 and eta <= 2.0):
        duty = 0.0
        cmd["enabled"] = False
    if num(telem, "edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True

    # 2. Debris.
    if num(telem, "in_conjunction", False) == True or num(telem, "collision_risk_pct", 0.0) > 1.2:
        cmd["evade_conjunction"] = True

    # 1. Latch-up last, so it wins.
    if num(telem, "sel_latched", False) == True:
        cmd["avionics_power_cycle"] = True
        duty = 0.0

    cmd["duty_cycle"] = clamp(duty, 0.0, 1.0)
    return cmd
