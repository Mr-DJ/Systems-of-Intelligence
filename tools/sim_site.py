"""Dry-run a step_site program on fixed telemetry rows before it is bound to a satellite ($0).

  .venv/bin/python tools/sim_site.py flight_sw/site_power_beam_v2.py

Why: PowerSat-1 (issue #54) earned $267 per tick with no program. Two programs bound to it switched the beam
off for 47 ticks: one read cme_eta_ticks = -1 ("none inbound") as a storm, and another cut the duty cycle on a
reading the live server did not send. Each scenario below is one of those rows, or a hazard the program must
still act on. The program runs with only the VM's builtins, so a name the VM lacks fails here too.

This is not a physics sim and it is not the $750 autonomy stand: it checks the commands a program returns for
given readings, nothing about what the server then does with them. It never calls the Space Race API.
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import lint_vm  # noqa: E402

# Return keys and ranges from the live SKILL.md section 6.3 ("Return Actuator Keys").
RANGES = {"duty_cycle": (0.0, 1.5), "heater_kw": (0.0, 150.0), "cryocooler_kw": (0.0, 120.0), "repair_kw": (0.0, 1e9),
          "drill_rpm": (-120.0, 180.0), "bakeout_kw": (0.0, 50.0), "eds_dust_sweep_kw": (0.0, 25.0),
          "priority": (1, 5)}
BOOLS = {"enabled", "auto_repair", "purge_valve_open", "gimbal_dither", "edac_scrub", "avionics_power_cycle",
         "evade_conjunction"}
OTHER = {"recipe", "extract_target", "power_beam_target_node", "coolant_loop", "vent"}
COMMAND_KEYS = set(RANGES) | BOOLS | OTHER
COOLANT = {0, 1, 2, 3, "stowed", "loop_a", "loop_b", "dual"}

# PowerSat-1 while it was earning (ticks 4191-4194 on issue #54), in sunlight with both loops healthy.
HEALTHY = {"tick": 4192, "node_id": "leo_freeflyer", "in_transit": False, "bus_temp_k": 291.0, "battery_pct": 0.9,
           "solar_gen_kw": 400.0, "solar_flux": 1.0, "last_power_ratio": 1.0, "last_thermal_ratio": 1.0,
           "loop_a_kpa": 250.0, "loop_b_kpa": 250.0, "health": 0.99, "collision_risk_pct": 0.5,
           "in_conjunction": False, "flare_active": False, "cme_eta_ticks": -1.0, "edac_seu_count": 0,
           "sel_latched": False, "has_active_fault": False}


def _vm_builtins() -> dict:
    b = {name: getattr(math, name) for name in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot",
                                                  "exp", "log", "log10", "floor", "ceil", "radians", "degrees",
                                                  "isnan", "isinf", "fabs", "pow")}
    b.update(abs=abs, round=round, min=min, max=max, sum=sum, len=len, int=int, float=float, bool=bool, range=range,
             clamp=lambda x, lo, hi: max(lo, min(hi, x)))
    return b


def load_site(path):
    ns = {"__builtins__": _vm_builtins()}
    exec(compile(Path(path).read_text(), str(path), "exec"), ns)  # noqa: S102 - our own site program, local only
    return ns["step_site"]


def command_problems(cmd) -> list[str]:
    """What breaks the step_site output contract in this command."""
    if not isinstance(cmd, dict):
        return [f"returned {type(cmd).__name__}, not a dict"]
    out = [f"unknown command key {k!r}" for k in cmd if k not in COMMAND_KEYS]
    for k, (lo, hi) in RANGES.items():
        if k in cmd:
            v = cmd[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or math.isnan(v) or not lo <= v <= hi:
                out.append(f"{k}={v!r} outside {lo}..{hi}")
    for k in BOOLS:
        if k in cmd and not isinstance(cmd[k], bool):
            out.append(f"{k}={cmd[k]!r} is not a bool")
    if "coolant_loop" in cmd and cmd["coolant_loop"] not in COOLANT:
        out.append(f"coolant_loop={cmd['coolant_loop']!r} is not a valid loop")
    return out


def _beam_on(cmd) -> list[str]:
    out = []
    if cmd.get("enabled", True) != True:  # noqa: E712
        out.append("enabled is not True (False latches on the server)")
    if cmd.get("duty_cycle", 1.0) < 1.0:
        out.append(f"duty_cycle {cmd.get('duty_cycle')} < 1.0: beam cut with nothing wrong")
    if "power_beam_target_node" in cmd:
        out.append("sets power_beam_target_node: no document gives a valid value, and the satellite beamed with none")
    return out


def _want(key, value):
    return lambda cmd: [] if cmd.get(key) == value else [f"{key} is {cmd.get(key)!r}, expected {value!r}"]


# (name, list of telemetry rows fed in order with one mem, checks on the LAST command)
SCENARIOS = [
    ("healthy, sunlit", [HEALTHY], _beam_on),
    ("every key missing", [{}], _beam_on),
    ("every reading null", [{k: None for k in HEALTHY}], _beam_on),
    ("no CME inbound (cme_eta_ticks = -1)", [dict(HEALTHY, cme_eta_ticks=-1.0)], _beam_on),
    ("eclipse, battery 20%", [dict(HEALTHY, solar_gen_kw=0.0, solar_flux=0.0, battery_pct=0.2)], _beam_on),
    ("battery reported as a percentage (90)", [dict(HEALTHY, battery_pct=90.0)], _beam_on),
    ("collision risk 66%", [dict(HEALTHY, collision_risk_pct=66.0)],
     lambda cmd: _beam_on(cmd) + _want("evade_conjunction", True)(cmd)),
    ("Loop-A leaking (150 kPa)", [dict(HEALTHY, loop_a_kpa=150.0)], _want("coolant_loop", "loop_b")),
    ("Loop-A reading recovers after a leak", [dict(HEALTHY, loop_a_kpa=150.0), HEALTHY],
     _want("coolant_loop", "loop_b")),
    ("bus at 400 K", [dict(HEALTHY, bus_temp_k=400.0)],
     lambda cmd: [] if cmd.get("duty_cycle", 1.0) == 0.0 else ["duty_cycle not 0 above the runaway temperature"]),
    ("latch-up", [dict(HEALTHY, sel_latched=True)], _want("avionics_power_cycle", True)),
    ("worn (health 0.6)", [dict(HEALTHY, health=0.6)], lambda cmd: _beam_on(cmd) + _want("auto_repair", True)(cmd)),
]


def dry_run(path) -> list[dict]:
    """One dict per scenario: name, ok, detail (what was wrong, or the command returned)."""
    rows = []
    lint_errors = lint_vm.lint_vm_source(Path(path), "step_site")
    rows.append(dict(name="VM lint", ok=not lint_errors, detail="; ".join(lint_errors) or "OK"))
    for name, telems, check in SCENARIOS:
        try:
            step = load_site(path)
            mem, cmd = {}, None
            for telem in telems:
                cmd = step(dict(telem), mem)
            problems = command_problems(cmd) + (check(cmd) if isinstance(cmd, dict) else [])
            rows.append(dict(name=name, ok=not problems, detail="; ".join(problems) or str(cmd)))
        except Exception as exc:  # noqa: BLE001 - on the server a runtime error latches the last commands at full draw
            rows.append(dict(name=name, ok=False, detail=f"raised {type(exc).__name__}: {exc}"))
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Dry-run a power-beaming step_site program before a bind ($0).")
    ap.add_argument("script")
    a = ap.parse_args(argv)
    rows = dry_run(a.script)
    for r in rows:
        print(f"{'ok  ' if r['ok'] else 'FAIL'} {r['name']:<40} {r['detail'][:150]}")
    ok = all(r["ok"] for r in rows)
    print("GO to bind (commands only; the server's response is not modelled)" if ok else "NO-GO: fix before binding")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
