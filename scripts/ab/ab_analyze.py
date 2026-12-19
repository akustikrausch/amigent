"""Figures from abcap captures and abscene logs, as one table.

    python3 scripts/ab/ab_analyze.py run-a.csv run-b.csv [--baseline base.log] [--synthetic]

For run-a.csv an abscene log run-a.log next to it is read when it is there.
A run counts as synthetic when --synthetic is given or its name contains
"synthetic" or "selftest"; else as hardware. See scripts/ab/README.md.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path

# The colour patch abscene draws (abscene.c, abcap.cs).
PATCH = [0x123456, 0x89ABCD, 0xFEDCBA, 0x010203, 0xFDFCFB, 0x7F807F, 0x0F1E2D, 0x3C4B5A,
         0x69788F, 0xA5B4C3, 0xD2E1F0, 0xFF0102, 0x01FF02, 0x0201FF, 0x808182, 0xC0C1C2]

LIMITS = [
    "Captures are what Windows shows: changes come at the display's refresh at most "
    "(about 16.7 ms at 60 Hz), so a gap or a latency is known to that much.",
    "Input to picture covers the whole way: the client, the network both ways, the Amiga and the screen.",
    "How old a shown counter is cannot be told without one clock for PC and Amiga; it is not reported.",
    "Traffic is the whole PC network adapter, other programs included.",
    "Idle CPU taken: the abscene meter at priority -5 against a run with no client.",
]


def percentile(values: list[float], p: float) -> float:
    """Nearest rank; nan for none."""
    if not values:
        return math.nan
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def median(values: list[float]) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    n = len(ordered)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def read_rows(path) -> list[dict]:
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def _num(text: str, default=None):
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def parse_log(text: str) -> dict:
    """abscene's log: header fields, per-second lines and totals."""
    out: dict = {"per_second": []}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("abscene ") or line.startswith("total "):
            for part in line.split()[1:]:
                key, _, value = part.partition("=")
                out[key] = value
        elif line and not line.startswith("#"):
            parts = line.split()
            if len(parts) == 4 and all(p.isdigit() for p in parts):
                out["per_second"].append(tuple(int(p) for p in parts))
    return out


def colour_error(seen: str) -> tuple[int, int]:
    """(patches exactly right, largest channel error) for a patch row's info."""
    exact, worst = 0, 0
    for want, got in zip(PATCH, seen.split()):
        try:
            g = int(got, 16)
        except ValueError:
            worst = 255
            continue
        err = max(abs((want >> s & 255) - (g >> s & 255)) for s in (16, 8, 0))
        exact += err == 0
        worst = max(worst, err)
    return exact, worst


def analyze(rows: list[dict], log: dict | None = None, baseline_meter: float | None = None) -> dict:
    """The figures of one run."""
    times = [_num(r["t_ms"], 0.0) for r in rows]
    start = next((t for r, t in zip(rows, times) if r["kind"] == "start"), times[0] if times else 0.0)
    end = next((t for r, t in zip(rows, times) if r["kind"] == "end"), times[-1] if times else 0.0)
    seconds = max(1e-9, (end - start) / 1000)
    res: dict = {"seconds": seconds}

    caps = [(t, r) for r, t in zip(rows, times) if r["kind"] == "cap"]
    res["invalid_captures"] = sum(1 for _, r in caps if r["valid"] != "1")

    # picture changes: a valid counter other than the last valid one
    changes, last, shown, ticks = [], None, 0, 0
    for t, r in caps:
        if r["valid"] != "1":
            continue
        c = int(r["counter"])
        if last is not None and c != last:
            changes.append(t)
            step = (c - last) % 65536
            ticks += step
            shown += 1
        last = c
    gaps = [b - a for a, b in zip(changes, changes[1:])]
    res["updates_per_s"] = len(changes) / seconds
    res["gap_median_ms"] = median(gaps)
    res["gap_p95_ms"] = percentile(gaps, 95)
    res["gap_max_ms"] = max(gaps) if gaps else math.nan
    res["skipped_ticks_pct"] = 100 * (ticks - shown) / ticks if ticks else math.nan

    # input to picture: key i is seen when the press count reaches what it should be
    # and the response block shows the matching colour
    keys = [t for r, t in zip(rows, times) if r["kind"] == "key"]
    seen_presses: list[tuple[float, int, str]] = []  # time, count past 255, colour
    base = count = last_p = None
    first_key = keys[0] if keys else math.inf
    for t, r in caps:
        p = int(r["presses"]) if r["presses"] not in ("", "-1") else None
        if p is None:
            continue
        count = p if count is None else count + (p - last_p) % 256
        last_p = p
        if t < first_key:
            base = count
        seen_presses.append((t, count, r["response"]))
    latencies, missed = [], 0
    for i, k in enumerate(keys):
        want = (base if base is not None else 0) + i + 1
        hit = next((t for t, n, colour in seen_presses
                    if t >= k and n >= want and colour == ("B" if n % 2 else "R")), None)
        if hit is None:
            missed += 1
        else:
            latencies.append(hit - k)
    res["keys"] = len(keys)
    res["key_median_ms"] = median(latencies)
    res["key_p95_ms"] = percentile(latencies, 95)
    res["key_max_ms"] = max(latencies) if latencies else math.nan
    res["keys_missed"] = missed

    # drag: each move to the first capture with the strip that far along
    downs = [t for r, t in zip(rows, times) if r["kind"] == "down"]
    moves = [(t, int(r["info"])) for r, t in zip(rows, times) if r["kind"] == "move" and r["info"]]
    res["drag_median_ms"] = res["drag_p95_ms"] = res["drop_ms"] = math.nan
    res["drag_missed"] = 0
    if downs and moves:
        before = [int(r["strip_x"]) for t, r in caps if t <= downs[0] and r["strip_x"] not in ("", "-1")]
        if before:
            x0 = before[-1]
            positions = [(t, int(r["strip_x"]) - x0) for t, r in caps if r["strip_x"] not in ("", "-1")]
            lat = []
            for mt, off in moves:
                hit = next((t for t, o in positions if t >= mt and o == off), None)
                if hit is None:
                    res["drag_missed"] += 1
                else:
                    lat.append(hit - mt)
            res["drag_median_ms"] = median(lat)
            res["drag_p95_ms"] = percentile(lat, 95)
            ups = [t for r, t in zip(rows, times) if r["kind"] == "up"]
            if ups:
                final = moves[-1][1]
                hit = next((t for t, o in positions if t >= ups[0] and o == final), None)
                res["drop_ms"] = hit - ups[0] if hit is not None else math.nan

    firsts = [(r, t) for r, t in zip(rows, times) if r["kind"] == "first"]
    if firsts:  # abcap first: one row, the time from the client's start to abscene on screen
        res["first_ms"] = firsts[0][1]
        res["first_step_ms"] = _num(firsts[0][0].get("step_ms") or firsts[0][0].get("counter"))
    patches = [r["info"] for r in rows if r["kind"] == "patch"]
    if patches:
        res["colour_exact"], res["colour_max_err"] = min((colour_error(p) for p in patches),
                                                         key=lambda e: (e[0], -e[1]))
    nets = [(t, _num(r["info"])) for r, t in zip(rows, times) if r["kind"] == "net" and _num(r["info"]) is not None]
    if len(nets) >= 2 and nets[-1][0] > nets[0][0]:
        res["traffic_kbs"] = (nets[-1][1] - nets[0][1]) / (nets[-1][0] - nets[0][0])  # bytes/ms = KB/s
    if log:
        ticks = sum(s[1] for s in log["per_second"])
        late = sum(s[2] for s in log["per_second"])
        res["amiga_late_pct"] = 100 * late / ticks if ticks else math.nan
        meter = _num(log.get("meter_per_s"))
        res["meter_per_s"] = meter
        if meter is not None and baseline_meter:
            res["idle_taken_pct"] = 100 * (baseline_meter - meter) / baseline_meter
    return res


COLUMNS = [
    ("first picture ms", "first_ms", "{:.0f}"),
    ("first: one look ms", "first_step_ms", "{:.0f}"),
    ("updates/s", "updates_per_s", "{:.1f}"),
    ("gap median ms", "gap_median_ms", "{:.0f}"),
    ("gap p95 ms", "gap_p95_ms", "{:.0f}"),
    ("gap max ms", "gap_max_ms", "{:.0f}"),
    ("ticks not shown %", "skipped_ticks_pct", "{:.0f}"),
    ("torn captures", "invalid_captures", "{:d}"),
    ("key median ms", "key_median_ms", "{:.0f}"),
    ("key p95 ms", "key_p95_ms", "{:.0f}"),
    ("keys missed", "keys_missed", "{:d}"),
    ("drag median ms", "drag_median_ms", "{:.0f}"),
    ("drag p95 ms", "drag_p95_ms", "{:.0f}"),
    ("drop ms", "drop_ms", "{:.0f}"),
    ("colours exact /16", "colour_exact", "{:d}"),
    ("colour max error", "colour_max_err", "{:d}"),
    ("traffic KB/s", "traffic_kbs", "{:.0f}"),
    ("Amiga ticks late %", "amiga_late_pct", "{:.1f}"),
    ("idle CPU taken %", "idle_taken_pct", "{:.0f}"),
]


def fmt(value, pattern: str) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "–"
    return pattern.format(int(value) if pattern == "{:d}" else value)


def table(results: list[tuple[str, str, dict]]) -> str:
    """Markdown: one column per run, one row per figure, then the limits."""
    head = "| | " + " | ".join(name for name, _, _ in results) + " |"
    lines = [head, "|---" * (len(results) + 1) + "|",
             "| source | " + " | ".join(src for _, src, _ in results) + " |"]
    for label, key, pattern in COLUMNS:
        if all(res.get(key) is None for _, _, res in results):
            continue
        lines.append(f"| {label} | " + " | ".join(fmt(res.get(key), pattern) for _, _, res in results) + " |")
    lines.append("")
    lines += [f"- {limit}" for limit in LIMITS]
    return "\n".join(lines)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("runs", nargs="+")
    p.add_argument("--baseline", help="abscene log of a run with no client")
    p.add_argument("--synthetic", action="store_true")
    a = p.parse_args(argv)
    baseline = None
    if a.baseline:
        baseline = _num(parse_log(Path(a.baseline).read_text()).get("meter_per_s"))
    results = []
    for run in a.runs:
        path = Path(run)
        logpath = path.with_suffix(".log")
        log = parse_log(logpath.read_text()) if logpath.exists() else None
        synthetic = a.synthetic or "synthetic" in path.name or "selftest" in path.name
        results.append((path.stem, "synthetic" if synthetic else "hardware",
                        analyze(read_rows(path), log, baseline)))
    sys.stdout.write(table(results) + "\n")


if __name__ == "__main__":
    main()
