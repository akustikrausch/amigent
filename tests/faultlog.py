"""What the fault tests covered, for scripts/fault_coverage.py.

Off unless AMIGENT_FAULT_LOG names a file: then every checked case adds one
JSON line (layer, operation, fault, point, outcome) to it.
"""

from __future__ import annotations

import json
import os
import threading

_lock = threading.Lock()


def record(layer: str, operation: str, fault: str, point: str = "", outcome: str = "ok") -> None:
    path = os.environ.get("AMIGENT_FAULT_LOG")
    if not path:
        return
    line = json.dumps({"layer": layer, "op": operation, "fault": fault, "point": point,
                       "outcome": outcome})
    with _lock, open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def fuzz_runs(default: int) -> int:
    """How many random cases a fuzzer runs: AMIGENT_FUZZ_RUNS for a longer run by hand."""
    try:
        return max(1, int(os.environ.get("AMIGENT_FUZZ_RUNS", default)))
    except ValueError:
        return default


def fuzz_seed(default: int) -> int:
    try:
        return int(os.environ.get("AMIGENT_FUZZ_SEED", default))
    except ValueError:
        return default
