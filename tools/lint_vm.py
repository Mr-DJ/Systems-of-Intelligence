"""Checks onboard scripts against the Space Race Python-subset VM rules before paying for a test-stand run.

Usage: .venv/bin/python tools/lint_vm.py flight_sw/ascent_v1.py step
       .venv/bin/python tools/lint_vm.py flight_sw/site_fdir_v1.py step_site
Based on the event cookbook (cookbooks/local-rk4-hitl-pipeline), with a few extra checks.
"""
import ast
import sys
from pathlib import Path

FORBIDDEN_NODES = (ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global, ast.Nonlocal,
                   ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom, ast.AsyncFunctionDef,
                   ast.Await, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp, ast.Raise)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)
MAX_BYTES = 24_576


def lint_vm_source(path: Path, entry: str) -> list[str]:
    src = path.read_text()
    errs = []
    size = len(src.encode("utf-8"))
    if size > MAX_BYTES:
        errs.append(f"Source is {size} B; the limit is {MAX_BYTES} B")
    tree = ast.parse(src, filename=str(path))
    if not any(isinstance(n, ast.FunctionDef) and n.name == entry for n in tree.body):
        errs.append(f"Missing top-level entry point: def {entry}(telem, mem):")
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        if isinstance(node, FORBIDDEN_NODES):
            errs.append(f"Line {line}: {type(node).__name__} is not supported by the VM")
        elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
            errs.append(f"Line {line}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"Line {line}: augmented {type(node.op).__name__} (//=, %=, **=) not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"Line {line}: only 'import math' is allowed")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"Line {line}: 'from ... import' not allowed; use 'import math'")
    return errs


if __name__ == "__main__":
    p = Path(sys.argv[1])
    entry = sys.argv[2] if len(sys.argv) > 2 else "step"
    issues = lint_vm_source(p, entry)
    for msg in issues:
        print("VM LINT ERROR:", msg)
    if issues:
        sys.exit(1)
    print(f"OK: {p} passes Space Race Python-subset VM checks")
