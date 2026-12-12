"""Off-Earth site autonomy controller (Python-subset VM, step_site).

Lint:    python3 tools/lint_vm.py flight_sw/site_autonomy_v1.py step_site
Upload:  upload_site_autonomy {"name":"site_v1","source":...}

Bound to every off-Earth mining/refining/fabrication/relay assembly. Runs once
per tick at zero light-time lag, so it must survive 14-day lunar nights, CME
storms and LH2 boil-off on its own. This is a conservative starting point from
spacerace-docs/COOKBOOK_site-autonomy-fdir.md; qualify it on the $750 HITL
autonomy stand after local scenario tests.
"""


def step_site(telem, mem):
    cmd = {}

    # Power: shed industrial duty cycle as the battery drains.
    battery = telem["battery_pct"]
    if battery < 0.30:
        cmd["duty_cycle"] = 0.0
    elif battery < 0.60:
        cmd["duty_cycle"] = 0.5
    else:
        cmd["duty_cycle"] = 1.0

    # Thermal: keep the bus alive through eclipse / lunar night.
    bus = telem["bus_temp_k"]
    if bus < 200.0:
        cmd["heater_kw"] = 40.0
    elif bus > 360.0:
        cmd["coolant_loop"] = "dual"
        cmd["heater_kw"] = 0.0
    else:
        cmd["heater_kw"] = 0.0

    # Cryogenic propellant: run the cryocooler whenever LH2 is loaded.
    lh2 = telem.get("fuel_lh2_t", 0.0)
    if lh2 == None:
        lh2 = 0.0
    if lh2 > 0.0:
        cmd["cryocooler_kw"] = 20.0
        cmd["purge_valve_open"] = False

    # Radiation: park the site during a flare / incoming CME.
    flare = telem.get("flare_active", False)
    eta = telem.get("cme_eta_ticks", 999)
    if eta == None:
        eta = 999
    if flare == True or eta < 2:
        cmd["duty_cycle"] = 0.0
        cmd["enabled"] = False

    # Dust: sweep the arrays when the coat builds up.
    dust = telem.get("solar_dust_coat", 0.0)
    if dust != None and dust > 0.15:
        cmd["eds_dust_sweep_kw"] = 10.0

    return cmd
