"""A graph built from the committed filings, once per test run."""

from __future__ import annotations

import functools
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@functools.cache
def path() -> Path:
    holder = tempfile.TemporaryDirectory(prefix="real-graph-")
    path._holder = holder  # removed when the test process exits
    data = Path(holder.name)
    done = subprocess.run(
        [sys.executable, "-m", "sandbox_engine", "--reset", "--db", str(data / "graph.db")],
        cwd=ROOT, env={**os.environ, "FINGRAPH_DATA_DIR": str(data)}, capture_output=True, text=True)
    if done.returncode:
        raise AssertionError(done.stdout[-2000:] + done.stderr[-2000:])
    return data / "graph.db"
