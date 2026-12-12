"""Things the live server rejected or that switched a site off for good (issues #54 and #72).

  .venv/bin/python -m pytest tests/dev2 -q
"""
from __future__ import annotations

from pathlib import Path

from evals.vm_shim import load_entry
from tools import lint_vm

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "flight_sw" / "site_autonomy_v1.py"
HEALTHY = {"battery_pct": 0.9, "bus_temp_k": 290.0, "fuel_lh2_t": 0.0, "flare_active": False, "cme_eta_ticks": -1.0,
           "solar_dust_coat": 0.0}


def test_lint_rejects_triple_quoted_strings(tmp_path):
    """The server answered `compile error: line 1: unterminated string literal` to a module docstring."""
    bad = tmp_path / "bad.py"
    bad.write_text('"""Docstring."""\n\n\ndef step_site(telem, mem):\n    return {}\n')
    assert any("triple-quoted" in e for e in lint_vm.lint_vm_source(bad, "step_site"))
    bad.write_text("def step_site(telem, mem):\n    '''Docstring.'''\n    return {}\n")
    assert any("triple-quoted" in e for e in lint_vm.lint_vm_source(bad, "step_site"))
    ok = tmp_path / "ok.py"
    ok.write_text('# comment\n\n\ndef step_site(telem, mem):\n    return {"coolant_loop": "dual"}\n')
    assert lint_vm.lint_vm_source(ok, "step_site") == []


def test_no_onboard_program_has_a_triple_quoted_string():
    for path in sorted((ROOT / "flight_sw").glob("*.py")):
        entry = "step_site" if "site" in path.name else "step"
        assert lint_vm.lint_vm_source(path, entry) == [], path.name


def test_site_stays_on_when_no_cme_is_inbound():
    """The cookbook says cme_eta_ticks is -1.0 when nothing is inbound; `eta < 2` switched the site off every tick."""
    cmd = load_entry(SITE, "step_site")(dict(HEALTHY), {})
    assert cmd["duty_cycle"] == 1.0
    assert cmd.get("enabled", True) == True  # noqa: E712 - the VM has no `is`


def test_site_parks_for_an_inbound_cme_and_a_flare():
    step_site = load_entry(SITE, "step_site")
    assert step_site(dict(HEALTHY, cme_eta_ticks=1.0), {})["duty_cycle"] == 0.0
    cmd = step_site(dict(HEALTHY, flare_active=True), {})
    assert cmd["duty_cycle"] == 0.0 and cmd["enabled"] == False  # noqa: E712


def test_site_is_enabled_again_once_the_flare_is_over():
    """`enabled: False` latches on the server; v1 never sent `enabled: True` afterwards."""
    step_site = load_entry(SITE, "step_site")
    mem = {}
    step_site(dict(HEALTHY, flare_active=True), mem)
    cmd = step_site(dict(HEALTHY), mem)
    assert cmd["enabled"] == True and cmd["duty_cycle"] == 1.0  # noqa: E712


def test_site_survives_missing_or_null_telemetry():
    """battery_pct / bus_temp_k were bracket reads; a missing key faults the program on the server."""
    step_site = load_entry(SITE, "step_site")
    for telem in ({}, {"battery_pct": None, "bus_temp_k": None}):
        cmd = step_site(dict(telem), {})
        assert cmd["duty_cycle"] == 1.0 and cmd["heater_kw"] == 0.0 and cmd["enabled"] == True  # noqa: E712
