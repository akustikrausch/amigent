"""What the transfer fault tests cover, as a table (#73).

Usage: python scripts/fault_coverage.py [--runs N] [--seed S] [pytest options]

Runs tests/test_file_faults_c.py and tests/test_file_faults_pc.py with
AMIGENT_FAULT_LOG set, then prints per layer, operation and fault how many
cases ran and how they ended. --runs sets AMIGENT_FUZZ_RUNS for a longer
random run (default: what CI runs), --seed AMIGENT_FUZZ_SEED. Needs gcc for
the daemon's half; without it that half is skipped and the table says so.
Exit code: pytest's.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ["tests/test_file_faults_c.py", "tests/test_file_faults_pc.py"]


def table(rows: list[dict]) -> str:
    cases: dict[tuple, Counter] = defaultdict(Counter)
    points: dict[tuple, set] = defaultdict(set)
    for r in rows:
        key = (r["layer"], r["op"], r["fault"])
        cases[key][r["outcome"]] += 1
        points[key].add(r["point"])
    head = ("layer", "operation", "fault", "cases", "points", "how they ended")
    lines = [head]
    for key in sorted(cases):
        ended = ", ".join(f"{n} {what}" for what, n in cases[key].most_common())
        lines.append((*key, str(sum(cases[key].values())), str(len(points[key])), ended))
    widths = [max(len(line[i]) for line in lines) for i in range(len(head) - 1)]
    out = []
    for i, line in enumerate(lines):
        out.append("  ".join(cell.ljust(w) for cell, w in zip(line, widths)) + "  " + line[-1])
        if i == 0:
            out.append("  ".join("-" * w for w in widths) + "  " + "-" * 14)
    layers = Counter(r["layer"] for r in rows)
    out.append("")
    out.append(f"{len(rows)} checked cases: " + ", ".join(f"{n} {layer}" for layer, n in sorted(layers.items())))
    if "amigentd" not in layers:
        out.append("no amigentd cases: is gcc installed?")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, help="random cases per fuzzer (AMIGENT_FUZZ_RUNS)")
    ap.add_argument("--seed", type=int, help="fuzzer seed (AMIGENT_FUZZ_SEED)")
    args, rest = ap.parse_known_args()
    with tempfile.TemporaryDirectory() as folder:
        log = Path(folder) / "faults.jsonl"
        env = dict(os.environ, AMIGENT_FAULT_LOG=str(log))
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), env.get("PYTHONPATH")]))
        if args.runs:
            env["AMIGENT_FUZZ_RUNS"] = str(args.runs)
        if args.seed is not None:
            env["AMIGENT_FUZZ_SEED"] = str(args.seed)
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", *TESTS, *rest], cwd=ROOT, env=env)
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    print()
    print(table(rows))
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
