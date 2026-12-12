"""Execution shim for local (CPython) testing of VM scripts.

The Space Race VM exposes `clamp` and a whitelisted set of builtins. CPython
does not, so load controllers through this module instead of importing them.
"""

from __future__ import annotations

import builtins
import math
from pathlib import Path
from typing import Any, Callable


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def load_entry(path: str | Path, entry: str = "step") -> Callable[..., Any]:
    src = Path(path).read_text(encoding="utf-8")
    namespace: dict[str, Any] = {
        "__builtins__": {**vars(builtins), "clamp": clamp},
        "math": math,
    }
    exec(compile(src, str(path), "exec"), namespace)  # noqa: S102 - local test only
    fn = namespace.get(entry)
    if not callable(fn):
        raise AttributeError(f"{path} does not define {entry}()")
    return fn
