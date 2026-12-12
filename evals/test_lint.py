"""Every onboard script must pass the VM linter, and the linter must reject what the VM rejects.

Catches VM compile errors before we pay $2,000 for a flight-stand run.
"""
from pathlib import Path

import pytest

from lint_vm import MAX_BYTES, lint_vm_source

FLIGHT_SW = Path(__file__).resolve().parent.parent / "flight_sw"
SCRIPTS = sorted(FLIGHT_SW.glob("*.py"))


def entry_for(path: Path) -> str:
    # Site/autonomy scripts use step_site; everything else uses step.
    return "step_site" if path.name.startswith("site_") else "step"


def test_there_are_flight_scripts():
    assert SCRIPTS, "flight_sw/ has no scripts"


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_flight_script_passes_vm_lint(path):
    assert lint_vm_source(path, entry_for(path)) == []


GOOD = "import math\n\ndef step(telem, mem):\n    return {'throttle': 1.0, 'pitch_deg': 90.0}\n"

BAD_CASES = {
    "try": "def step(telem, mem):\n    try:\n        x = 1\n    except Exception:\n        x = 2\n    return {}\n",
    "lambda": "def step(telem, mem):\n    f = lambda x: x\n    return {}\n",
    "class": "class A:\n    pass\n\ndef step(telem, mem):\n    return {}\n",
    "with": "def step(telem, mem):\n    with open('x') as f:\n        pass\n    return {}\n",
    "list_comp": "def step(telem, mem):\n    a = [i for i in range(3)]\n    return {}\n",
    "dict_comp": "def step(telem, mem):\n    a = {i: i for i in range(3)}\n    return {}\n",
    "generator": "def step(telem, mem):\n    a = sum(i for i in range(3))\n    return {}\n",
    "is_none": "def step(telem, mem):\n    if mem is None:\n        pass\n    return {}\n",
    "is_not_none": "def step(telem, mem):\n    if mem is not None:\n        pass\n    return {}\n",
    "floordiv_aug": "def step(telem, mem):\n    x = 5\n    x //= 2\n    return {}\n",
    "mod_aug": "def step(telem, mem):\n    x = 5\n    x %= 2\n    return {}\n",
    "pow_aug": "def step(telem, mem):\n    x = 5\n    x **= 2\n    return {}\n",
    "import_os": "import os\n\ndef step(telem, mem):\n    return {}\n",
    "from_import": "from math import sqrt\n\ndef step(telem, mem):\n    return {}\n",
    "raise": "def step(telem, mem):\n    raise ValueError()\n",
    "global": "X = 1\n\ndef step(telem, mem):\n    global X\n    return {}\n",
    "missing_entry": "def go(telem, mem):\n    return {}\n",
}


def write(tmp_path, name, src):
    p = tmp_path / f"{name}.py"
    p.write_text(src)
    return p


def test_minimal_good_script_passes(tmp_path):
    assert lint_vm_source(write(tmp_path, "good", GOOD), "step") == []


@pytest.mark.parametrize("name", sorted(BAD_CASES))
def test_linter_rejects_unsupported_construct(tmp_path, name):
    assert lint_vm_source(write(tmp_path, name, BAD_CASES[name]), "step"), f"{name} should be rejected"


TUPLE_CASES = {
    "tuple_return": "def f(x):\n    return x, x\n\ndef step(telem, mem):\n    return {}\n",
    "tuple_unpack": "def step(telem, mem):\n    a, b = [1, 2]\n    return {}\n",
    "tuple_literal": "def step(telem, mem):\n    mem['p'] = (1, 2)\n    return {}\n",
}


# The live VM has no tuple type: ascent_v2 failed to compile on the server at tick 1051
# ("unexpected token Comma"). Fixed in lint_vm.py by PR #24 (issue #10).
@pytest.mark.parametrize("name", sorted(TUPLE_CASES))
def test_linter_rejects_tuples(tmp_path, name):
    assert lint_vm_source(write(tmp_path, name, TUPLE_CASES[name]), "step")


def test_linter_rejects_oversize_source(tmp_path):
    padding = "# " + "x" * 98 + "\n"
    src = GOOD + padding * (MAX_BYTES // len(padding) + 1)
    errs = lint_vm_source(write(tmp_path, "big", src), "step")
    assert any("limit" in e for e in errs)


def test_source_at_exact_limit_passes(tmp_path):
    src = GOOD + "#" * (MAX_BYTES - len(GOOD.encode()) - 1) + "\n"
    assert len(src.encode()) == MAX_BYTES
    assert lint_vm_source(write(tmp_path, "edge", src), "step") == []
