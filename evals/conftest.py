"""Shared fixtures for the eval suite. Run: .venv/bin/python -m pytest evals -q"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from ground_segment.ingestor import open_db  # noqa: E402


@pytest.fixture
def db():
    """Fresh in-memory DB with the production schema (ground_segment/schema.sql)."""
    conn = open_db(":memory:")
    yield conn
    conn.close()


@pytest.fixture
def root() -> Path:
    return ROOT
