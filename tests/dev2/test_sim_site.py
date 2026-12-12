"""tools/sim_site.py: dry-run a step_site program on the telemetry rows that broke PowerSat-1 (issue #54).

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

from tools import sim_site

ROOT = Path(__file__).resolve().parents[2]
GOOD = ROOT / "flight_sw" / "site_power_beam_v2.py"

CME_BUG = '''
def step_site(telem, mem):
    cmd = {"enabled": True, "duty_cycle": 1.0}
    eta = telem.get("cme_eta_ticks", 999)
    if eta < 2:
        cmd["duty_cycle"] = 0.0
        cmd["enabled"] = False
    return cmd
'''
ECLIPSE_BUG = '''
def step_site(telem, mem):
    duty = 1.0
    if telem.get("solar_gen_kw", 0.0) <= 1.0:
        duty = 0.0
    return {"enabled": True, "duty_cycle": duty}
'''
HARD_READ = '''
def step_site(telem, mem):
    return {"enabled": True, "duty_cycle": 1.0 if telem["battery_pct"] > 0.3 else 0.0}
'''
BAD_KEY = '''
def step_site(telem, mem):
    return {"enabled": True, "duty_cycle": 1.0, "power_beam_target_node": "earth", "beam_on": True}
'''


def _failed(tmp_path, source):
    p = tmp_path / "prog.py"
    p.write_text(source)
    return {r["name"] for r in sim_site.dry_run(p) if not r["ok"]}


def test_the_reviewed_program_passes_every_scenario():
    rows = sim_site.dry_run(GOOD)
    assert rows and all(r["ok"] for r in rows), [r for r in rows if not r["ok"]]


def test_the_cme_sentinel_bug_is_caught(tmp_path):
    """edge-39459: cme_eta_ticks = -1 means none, `eta < 2` switched the beam off for 47 ticks."""
    assert "no CME inbound (cme_eta_ticks = -1)" in _failed(tmp_path, CME_BUG)


def test_cutting_duty_on_a_missing_solar_reading_is_caught(tmp_path):
    failed = _failed(tmp_path, ECLIPSE_BUG)
    assert "every key missing" in failed and "eclipse, battery 20%" in failed


def test_a_hard_read_that_raises_is_caught(tmp_path):
    assert "every key missing" in _failed(tmp_path, HARD_READ)


def test_unknown_command_keys_and_a_beam_target_are_caught(tmp_path):
    failed = _failed(tmp_path, BAD_KEY)
    assert "healthy, sunlit" in failed
    rows = {r["name"]: r for r in sim_site.dry_run(_write(tmp_path, BAD_KEY))}
    assert "beam_on" in rows["healthy, sunlit"]["detail"] and "power_beam_target_node" in rows["healthy, sunlit"]["detail"]


def _write(tmp_path, source):
    p = tmp_path / "prog2.py"
    p.write_text(source)
    return p


def test_cli_exit_code(tmp_path):
    assert sim_site.main([str(GOOD)]) == 0
    assert sim_site.main([str(_write(tmp_path, CME_BUG))]) == 1
