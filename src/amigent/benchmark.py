"""amiga_benchmark: what amigent-bench measured, kept per machine, compared and explained.

amigent-bench (src/native/amiga/tools/amigent-bench.c) prints tab separated
lines; this reads them, keeps each run as JSON with its date, the machine's
configuration and what was installed since the run before, names what dropped
after a change, puts machines side by side and says in words what limits.
Numbers stay in their units: MB/s (1 MB = 1048576 bytes), million operations
a second of a fixed loop, no scores.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

PARTS = ("cpu", "fpu", "chip", "fast", "disk", "gfx", "rtg", "net")
AMIGA_PARTS = PARTS[:-1]  # net is measured from the PC
MB = 1048576

# what one loop of the CPU and FPU parts holds, as amigent-bench's DEF lines say
OPS = {"cpu_int": 16, "fpu": 4}

LABELS = {
    "cpu_int": "CPU integer",
    "fpu": "FPU",
    "chip_read": "Chip RAM read",
    "chip_write": "Chip RAM write",
    "chip_copy": "Chip RAM copy",
    "fast_read": "Fast RAM read",
    "fast_write": "Fast RAM write",
    "fast_copy": "Fast RAM copy",
    "disk_write": "disk write (file)",
    "disk_read": "disk read (file)",
    "disk_raw": "disk read (raw)",
    "gfx_blit": "blitter copy",
    "gfx_screen_copy": "screen copy",
    "rtg_write": "card write",
    "rtg_read": "card read",
    "net_down": "network to PC",
    "net_up": "network to Amiga",
    "net_down_packed": "to PC, packed",
    "net_up_packed": "to Amiga, packed",
    "net_rtt": "command round trip",
}
ORDER = list(LABELS)

# a change smaller than this (or than the runs' own spread) is no change
TOLERANCE = 0.10


# ---- reading amigent-bench's output

def parse(text: str) -> dict:
    out = {"build": "", "system": {}, "cache": {}, "screen": {}, "timer": 0, "volume": {},
           "defs": {}, "results": {}, "skipped": {}, "info": {}, "warnings": [], "done": None,
           "broken": False, "error": ""}
    for line in text.splitlines():
        p = line.rstrip("\r").split("\t")
        kind, rest = p[0], p[1:]
        try:
            if kind == "BENCH" and len(rest) >= 2:
                out["format"], out["build"] = int(rest[0]), rest[1]
            elif kind == "SYSTEM" and len(rest) >= 7:
                out["system"] = {"cpu": int(rest[0]), "fpu": rest[1], "exec": rest[2], "graphics": int(rest[3]),
                                 "chipset": rest[4], "chip_free": int(rest[5]), "fast_free": int(rest[6])}
            elif kind == "CACHE" and len(rest) >= 5:
                out["cache"] = {"known": rest[0] == "1", "cacr": rest[1], "instruction": rest[2] == "1",
                                "data": rest[3] == "1", "copyback": rest[4] == "1"}
            elif kind == "SCREEN" and len(rest) >= 7:
                out["screen"] = {"rtg": rest[0] == "1", "mode": rest[1], "width": int(rest[2]),
                                 "height": int(rest[3]), "depth": int(rest[4]), "pixel_ns": int(rest[5]),
                                 "fetch_load": int(rest[6])}
            elif kind == "TIMER" and rest:
                out["timer"] = int(rest[0])
            elif kind == "VOLUME" and len(rest) >= 8:
                out["volume"] = {"name": rest[0], "device": "" if rest[1] == "-" else rest[1],
                                 "unit": int(rest[2]), "max_transfer": int(rest[3]), "mask": rest[4],
                                 "buffer_mem": int(rest[5]), "free": int(rest[6]), "block": int(rest[7])}
            elif kind == "DEF" and len(rest) >= 2:
                out["defs"][rest[0]] = rest[1]
            elif kind == "R" and len(rest) >= 8:
                out["results"][rest[0]] = {"unit": rest[1], "median": int(rest[2]), "min": int(rest[3]),
                                           "max": int(rest[4]), "runs": int(rest[5]), "work": int(rest[6]),
                                           "ms": int(rest[7])}
            elif kind == "SKIP" and len(rest) >= 2:
                out["skipped"][rest[0]] = rest[1]
            elif kind == "INFO" and len(rest) >= 2:
                out["info"].setdefault(rest[0], []).append(rest[1])
            elif kind == "WARN" and len(rest) >= 2:
                out["warnings"].append([rest[0], rest[1]])
            elif kind == "DONE" and rest:
                out["done"] = int(rest[0])
            elif kind == "BREAK":
                out["broken"] = True
            elif kind == "ERROR":
                out["error"] = "\t".join(rest)
        except ValueError:
            continue
    return out


def value(part: str, r: dict) -> tuple[float, str]:
    """The median in the unit people read: MB/s (KB/s for the network), ms, or
    million operations a second."""
    if r["unit"] == "B/s" and part.startswith("net_"):
        return r["median"] / 1024, "KB/s"
    if r["unit"] == "us":
        return r["median"] / 1000, "ms"
    if r["unit"] == "B/s":
        return r["median"] / MB, "MB/s"
    if r["unit"] == "loops/s":
        ops = OPS.get(part, 1)
        return r["median"] * ops / 1e6, "M FPU ops/s" if part == "fpu" else "M int ops/s"
    return float(r["median"]), r["unit"]


def spread(r: dict) -> float:
    """(max - min) / median, as a fraction."""
    return (r["max"] - r["min"]) / r["median"] if r["median"] else 0.0


def fmt(v: float) -> str:
    return f"{v:.0f}" if v >= 1000 else f"{v:.1f}" if v >= 10 else f"{v:.2f}"


# ---- configuration: what the numbers depend on

def configuration(parsed: dict, facts: dict | None = None, emu68: bool | None = None) -> dict:
    """The facts a change of which explains a change of the numbers."""
    s, c, scr, v = parsed.get("system", {}), parsed.get("cache", {}), parsed.get("screen", {}), parsed.get("volume", {})
    cfg = {}
    for key in ("os", "kickstart", "workbench", "processor"):
        if facts and facts.get(key):
            cfg[key] = facts[key]
    if s:
        cfg["cpu"] = str(s.get("cpu", ""))
        cfg["fpu"] = s.get("fpu", "")
        cfg["chipset"] = s.get("chipset", "")
        cfg["exec"] = s.get("exec", "")
        cfg["fast_ram"] = "yes" if s.get("fast_free") else "no"
    if emu68 is not None:
        cfg["emu68"] = "yes" if emu68 else "no"
    if c.get("known"):
        cfg["caches"] = "+".join(n for n, on in (("I", c.get("instruction")), ("D", c.get("data")),
                                                  ("copyback", c.get("copyback"))) if on) or "off"
    if scr:
        cfg["screen"] = (f"{'card' if scr.get('rtg') else 'chipset'} {scr.get('width')}x{scr.get('height')}"
                         f"x{scr.get('depth')} mode {scr.get('mode')}")
    if v:
        cfg["disk"] = f"{v.get('name')} on {v.get('device') or 'no device'} unit {v.get('unit')}, MaxTransfer {v.get('max_transfer')}"
    cfg["build"] = parsed.get("build", "")
    return cfg


def config_changes(before: dict, after: dict) -> list[str]:
    out = []
    for key in sorted(set(before) | set(after)):
        a, b = before.get(key, ""), after.get(key, "")
        if a != b and a and b:
            out.append(f"{key}: {a} -> {b}")
    return out


# ---- keeping runs per machine

def folder_for(root: Path, machine: str) -> Path:
    from . import secret
    return root / secret.safe(machine or "Amiga")


def save(folder: Path, record: dict) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = record["date"].replace("-", "").replace(":", "").replace(" ", "-")
    path = folder / f"{stamp}.json"
    n = 1
    while path.exists():
        n += 1
        path = folder / f"{stamp}-{n}.json"
    path.write_text(json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def history(folder: Path) -> list[dict]:
    """The machine's runs, oldest first."""
    runs = []
    for path in sorted(folder.glob("2*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("results") is not None:
            data["file"] = str(path)
            runs.append(data)
    runs.sort(key=lambda r: r.get("date", ""))
    return runs


def installed_between(records, after: str, until: str) -> list[str]:
    """Names of installations begun after one run and before the next ('YYYY-MM-DD HH:MM:SS')."""
    out = []
    for r in records:
        started = getattr(r, "started", "") or ""
        if started and after < started <= until:
            state = "taken back" if getattr(r, "undone", False) else "" if getattr(r, "done", False) else "not finished"
            out.append(r.name + (f" ({state})" if state else ""))
    return out


def record(parsed: dict, *, date: str, machine: str, name: str, config: dict, installs: list[str],
           idle: float | None, folder: str, raw: bool) -> dict:
    return {"format": 1, "date": date, "machine": machine, "name": name, "build": parsed.get("build", ""),
            "config": config, "installed_since_last": installs, "idle_before": idle, "folder": folder,
            "raw": raw, "results": parsed.get("results", {}), "skipped": parsed.get("skipped", {}),
            "warnings": parsed.get("warnings", []), "defs": parsed.get("defs", {}), "info": parsed.get("info", {}),
            "volume": parsed.get("volume", {}), "screen": parsed.get("screen", {}),
            "system": parsed.get("system", {}), "cache": parsed.get("cache", {})}


# ---- what changed since the run before

def changes(before: dict, after: dict) -> list[dict]:
    """Parts whose median moved more than TOLERANCE and the runs' own spread.

    CPU and FPU loops are only compared between runs of the same build."""
    out = []
    same_build = before.get("build") == after.get("build")
    for part in ORDER:
        a, b = before.get("results", {}).get(part), after.get("results", {}).get(part)
        if not a or not b or not a["median"]:
            continue
        if part in OPS and not same_build:
            continue
        ratio = b["median"] / a["median"]
        if a["unit"] == "us":
            ratio = 1 / ratio if ratio else 0.0  # a longer time is a drop
        tolerance = max(TOLERANCE, spread(a) + spread(b))
        if abs(ratio - 1) > tolerance:
            out.append({"part": part, "ratio": ratio, "before": value(part, a), "after": value(part, b)})
    return out


def describe_changes(before: dict, after: dict) -> list[str]:
    moved = changes(before, after)
    lines = [f"Since the run of {before.get('date', '?')}:"]
    for m in moved:
        (v0, unit), (v1, _) = m["before"], m["after"]
        if unit == "ms":
            word = "got slower" if m["ratio"] < 1 else "got faster"
        else:
            word = "dropped" if m["ratio"] < 1 else "rose"
        lines.append(f"  {LABELS.get(m['part'], m['part'])} {word} {abs(v1 / v0 - 1) * 100:.0f} %: "
                     f"{fmt(v0)} -> {fmt(v1)} {unit}")
    if not moved:
        lines.append("  nothing moved more than the runs' own spread (or 10 %)")
    causes = config_changes(before.get("config", {}), after.get("config", {}))
    installs = after.get("installed_since_last", [])
    if moved:
        if causes or installs:
            lines.append("  what changed meanwhile, the likely causes:")
        else:
            lines.append("  no recorded installation or configuration change explains it; "
                         "something unrecorded changed, or the load differed")
    for c in causes:
        lines.append(f"    changed {c}")
    for name in installs:
        lines.append(f"    installed {name}")
    if before.get("build") != after.get("build"):
        lines.append(f"  (the CPU and FPU loops are not compared: {before.get('build')} build before, "
                     f"{after.get('build')} build now)")
    return lines


# ---- why: the limit in words

def _v(results: dict, part: str) -> float | None:
    r = results.get(part)
    return value(part, r)[0] if r else None


def explain(rec: dict) -> list[str]:
    """What limits this machine, from its own numbers."""
    res, vol, scr = rec.get("results", {}), rec.get("volume", {}), rec.get("screen", {})
    system, skipped = rec.get("system", {}), rec.get("skipped", {})
    out = []
    chip, fast = _v(res, "chip_read"), _v(res, "fast_read")
    if "fast" in skipped or (system and not system.get("fast_free") and fast is None):
        out.append("No Fast RAM: programs, data and the display share Chip RAM with the chipset, "
                   "so Chip RAM is the limit for everything.")
    elif chip and fast:
        ratio = fast / chip
        cpu = system.get("cpu", 0)
        if ratio >= 3:
            out.append(f"Fast RAM reads {ratio:.0f} times faster than Chip RAM ({fmt(fast)} against {fmt(chip)} MB/s): "
                       "anything that has to be in Chip RAM (graphics, sound, programs that ask for it) "
                       "is limited by Chip RAM.")
        elif ratio < 1.3 and cpu >= 68020:
            out.append(f"Fast RAM is hardly faster than Chip RAM ({fmt(fast)} against {fmt(chip)} MB/s): "
                       "it is slow memory (16-bit or behind Zorro II), or the CPU is the limit.")
    if any(k == "dma" for k, _ in rec.get("warnings", [])):
        out.append(f"The front screen ({scr.get('width')}x{scr.get('height')}, {scr.get('depth')} planes) takes "
                   "Chip RAM cycles for its display: Chip RAM and the blitter measure lower than with "
                   "a screen of fewer colours or a lower resolution.")
    blit, ccopy = _v(res, "gfx_blit"), _v(res, "chip_copy")
    if blit and ccopy and ccopy > blit * 1.5:
        out.append(f"The CPU copies Chip RAM faster than the blitter ({fmt(ccopy)} against {fmt(blit)} MB/s).")
    if vol:
        name, device = vol.get("name", ""), vol.get("device", "")
        if not device:
            if "ram" in name.lower():
                out.append(f"The disk folder is on the RAM disk ({name}): the disk numbers are memory speed. "
                           "Name a folder on a real disk to measure it.")
            else:
                out.append(f"The disk folder's volume {name} has no block device (a network or RAM handler): "
                           "its numbers are not a disk's.")
        mt = vol.get("max_transfer", 0)
        if device and 0 < mt < 65536:
            out.append(f"The disk driver caps at MaxTransfer: {mt} bytes a request for {device}, so every "
                       f"64 KB read is split into {-(-65536 // mt)} requests. A larger MaxTransfer in the "
                       "partition's settings helps if the controller takes it.")
    fsr, raw = _v(res, "disk_read"), _v(res, "disk_raw")
    if fsr and raw:
        if raw > fsr * 1.5:
            out.append(f"The file system is the limit: raw reads reach {fmt(raw)} MB/s, reading a file "
                       f"{fmt(fsr)} MB/s (buffers, block size, the file system itself).")
        elif fsr >= raw * 0.8:
            out.append(f"The drive and its driver are the limit: reading a file ({fmt(fsr)} MB/s) nearly "
                       f"reaches raw reads ({fmt(raw)} MB/s).")
    cw = _v(res, "rtg_write")
    mem_w = _v(res, "fast_write") or _v(res, "chip_write")
    if cw and mem_w and cw < mem_w * 0.25:
        out.append(f"Writing to the graphics card is the limit for screen updates: {fmt(cw)} MB/s against "
                   f"{fmt(mem_w)} MB/s to memory; the way to the card's memory (its bus) is narrow.")
    cr = _v(res, "rtg_read")
    if cr and cw and cr < cw * 0.5:
        out.append(f"Reading back from the card is slow ({fmt(cr)} MB/s against {fmt(cw)} writing): programs "
                   "that read the screen feel it.")
    out += _explain_network(res)
    if "fpu" in skipped and skipped["fpu"] == "no FPU":
        out.append("No FPU: floating point runs in software, many times slower.")
    return out


# ---- reports

def _row(part: str, r: dict) -> str:
    v, unit = value(part, r)
    lo, _ = value(part, {**r, "median": r["min"]})
    hi, _ = value(part, {**r, "median": r["max"]})
    return (f"  {LABELS.get(part, part):18} {fmt(v):>8} {unit:12} "
            f"(runs {fmt(lo)}..{fmt(hi)}, spread {spread(r) * 100:.0f} %)")


def report(rec: dict, before: dict | None, kept: bool = True) -> str:
    lines = [f"{rec.get('name') or rec.get('machine')}, {rec['date']}, amigent-bench {rec.get('build')} build"]
    if rec.get("idle_before") is not None:
        lines[0] += f", idle {rec['idle_before']:.0f} % before it started"
    results = rec.get("results", {})
    for part in ORDER:
        if part in results:
            lines.append(_row(part, results[part]))
    for part, why in rec.get("skipped", {}).items():
        lines.append(f"  {LABELS.get(part, part):18} skipped: {why}")
    for part in ("cpu_int", "fpu"):
        if part in results:
            lines.append(f"  ({LABELS[part]}: {rec.get('defs', {}).get(part, '')}; times {OPS[part]} ops a loop. "
                         "The machine code depends on the build, so compare runs of one build.)")
    lines.append("  (MB/s: 1 MB = 1048576 bytes, KB/s: 1024 bytes; spread = (slowest to fastest run) / median)")
    for kind, text in rec.get("warnings", []):
        lines.append(f"Warning ({kind}): {text}")
    why = explain(rec)
    if why:
        lines.append("What limits it:")
        lines += [f"  {w}" for w in why]
    if before:
        lines += describe_changes(before, rec)
    elif kept:
        lines.append("First run kept for this machine; the next one is compared with it.")
    return "\n".join(lines)


def describe_history(runs: list[dict]) -> str:
    if not runs:
        return "no benchmark runs kept for this machine"
    parts = [p for p in ORDER if any(p in r.get("results", {}) for r in runs)]
    lines = []
    for r in runs:
        vals = []
        for p in parts:
            x = r.get("results", {}).get(p)
            if x:
                v, unit = value(p, x)
                vals.append(f"{p} {fmt(v)}")
        extra = f"; installed since: {', '.join(r['installed_since_last'])}" if r.get("installed_since_last") else ""
        lines.append(f"{r['date']} ({r.get('build')}): " + ", ".join(vals) + extra)
    lines.append("(MB/s for memory, disk and graphics; KB/s and ms for the network; million ops/s for cpu_int and fpu)")
    return "\n".join(lines)


def side_by_side(columns: list[tuple[str, dict]]) -> str:
    """Parts in rows, machines (or reference entries) in columns; values in their units.

    A column is (title, {part: (value, unit)})."""
    parts = [p for p in ORDER if any(p in vals for _, vals in columns)]
    parts += sorted({p for _, vals in columns for p in vals} - set(parts))
    width = max([18] + [len(t) + 2 for t, _ in columns])
    head = f"{'':18}" + "".join(f"{t:>{width}}" for t, _ in columns) + "  unit"
    lines = [head]
    for p in parts:
        unit = next((vals[p][1] for _, vals in columns if p in vals), "")
        cells = "".join(f"{fmt(vals[p][0]) if p in vals else '-':>{width}}" for _, vals in columns)
        lines.append(f"{LABELS.get(p, p):18}{cells}  {unit}")
    if len(columns) >= 2:
        base_title, base = columns[0]
        lines.append(f"(first column is {base_title}; ratios:)")
        for title, vals in columns[1:]:
            rel = [f"{p} {vals[p][0] / base[p][0]:.2f}x" for p in parts
                   if p in vals and p in base and base[p][0]]
            lines.append(f"  {title}: " + (", ".join(rel) or "nothing in common"))
    return "\n".join(lines)


def values_of(rec: dict) -> dict:
    return {p: value(p, r) for p, r in rec.get("results", {}).items()}


UNITS = {p: ("M int ops/s" if p == "cpu_int" else "M FPU ops/s" if p == "fpu" else "ms" if p == "net_rtt"
             else "KB/s" if p.startswith("net_") else "MB/s") for p in ORDER}


def reference_values(entry: dict) -> dict:
    """A reference entry: {part: number} in the units this report uses."""
    out = {}
    for p, v in entry.items():
        if isinstance(v, (int, float)):
            out[p] = (float(v), UNITS.get(p, ""))
    return out


def load_reference(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def keep_reference(path: Path, name: str, rec: dict) -> None:
    data = load_reference(path)
    data[name] = {p: round(v, 3) for p, (v, _) in values_of(rec).items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")


# ---- before it starts

def idle_percent(lines: list[str]) -> float | None:
    """Idle share from amigentd's CPU sampling (its N line)."""
    for line in lines:
        p = line.split("\t")
        if p[0] == "N" and len(p) >= 4:
            try:
                samples, idle = int(p[1]), int(p[3])
            except ValueError:
                return None
            return 100.0 * idle / samples if samples else None
    return None


BUSY = 80.0  # idle below this: another program would take the benchmark's time


def check_parts(parts: str) -> str:
    """'cpu, Fast' -> 'cpu,fast'; every word must be a part."""
    words = [w for w in re.split(r"[\s,]+", parts.lower()) if w]
    bad = [w for w in words if w not in PARTS]
    if bad:
        raise ValueError(f"unknown part(s) {', '.join(bad)}; parts are {', '.join(PARTS)}")
    return ",".join(dict.fromkeys(words)) or ",".join(PARTS)


# ---- the network, measured from the PC through amigentd's commands

NET_FILE = "T:amigent-net.tmp"
NET_MIN, NET_MAX = 4096, 4 * MB
RTT_CALLS = 10


def net_payload(size: int) -> bytes:
    """Text that packs about 3:1, like the files people copy; the same for the same size."""
    out, i = bytearray(), 0
    while len(out) < size:
        out += f"{i:06d} amigent line {(i * 7919) % 100003:06d} {'Workbench' if i % 3 else 'Kickstart'}\n".encode()
        i += 1
    return bytes(out[:size])


def _stats(values: list[int], unit: str, work: int, ms: int) -> dict:
    v = sorted(values)
    n = len(v)
    median = v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) // 2
    return {"unit": unit, "median": median, "min": v[0], "max": v[-1], "runs": n, "work": work, "ms": ms}


def measure_network(up, down, rtt, packing, seconds: float = 1.5, runs: int = 3, clock=time.monotonic):
    """Both directions with and without packing, and the round trip of a small command.

    up(data) writes NET_FILE, down() reads it back, rtt() is one small command,
    packing(on) switches packing and says whether this link can pack. Returns
    results and skipped parts in the shape parse() gives."""
    results, skipped = {}, {}
    target = max(0.2, seconds)

    def timed(fn, *args):
        t0 = clock()
        out = fn(*args)
        return max(clock() - t0, 1e-6), out

    for packed in (False, True):
        suffix = "_packed" if packed else ""
        if not packing(packed):
            skipped["net" + suffix] = "this link does not pack (amigentd before protocol 4, or packing off)"
            continue
        size = NET_MIN
        while True:  # the size of one transfer that takes about target
            took, _ = timed(up, net_payload(size))
            if took >= target / 2 or size >= NET_MAX:
                break
            size = min(NET_MAX, max(size * 2, int(size * target / took)))
        size = max(NET_MIN, min(NET_MAX, int(size * target / took)))
        data = net_payload(size)
        ups, downs, total = [], [], 0.0
        for _ in range(runs):
            took, _ = timed(up, data)
            ups.append(round(size / took))
            total += took
            took, got = timed(down)
            if got != data:
                raise ValueError("the test file came back different")
            downs.append(round(size / took))
            total += took
        ms = int(total * 1000 / (2 * runs))
        results["net_up" + suffix] = _stats(ups, "B/s", size, ms)
        results["net_down" + suffix] = _stats(downs, "B/s", size, ms)
    packing(False)
    times = []
    for _ in range(runs):
        t0 = clock()
        for _ in range(RTT_CALLS):
            rtt()
        times.append(round((clock() - t0) * 1e6 / RTT_CALLS))
    results["net_rtt"] = _stats(times, "us", RTT_CALLS, int(sum(times) * RTT_CALLS / 1000 / runs))
    return results, skipped


def _explain_network(res: dict) -> list[str]:
    out = []
    down, up = _v(res, "net_down"), _v(res, "net_up")  # KB/s
    if down and up:
        best = max(down, up) / 1024  # MB/s
        local = next(((p, v) for p in ("disk_read", "fast_read", "chip_read") if (v := _v(res, p))), None)
        if local and best < local[1] * 0.5:
            out.append(f"The network is the limit for files between PC and Amiga: {fmt(down)} KB/s to the PC "
                       f"and {fmt(up)} KB/s to the Amiga, while {LABELS[local[0]]} runs at {fmt(local[1])} MB/s.")
        elif not local:
            out.append(f"The line carries {fmt(down)} KB/s to the PC and {fmt(up)} KB/s to the Amiga.")
    pdown = _v(res, "net_down_packed")
    if down and pdown:
        if pdown >= down * 1.3:
            out.append(f"Packing helps on this line: {fmt(pdown)} against {fmt(down)} KB/s to the PC for text-like data.")
        elif pdown < down * 0.8:
            out.append(f"Packing slows transfers to the PC ({fmt(pdown)} against {fmt(down)} KB/s): the Amiga packs "
                       "slower than the line carries.")
    rtt = _v(res, "net_rtt")
    if rtt and rtt >= 30:
        out.append(f"Each command waits {fmt(rtt)} ms for its answer: many small commands cost more than their data.")
    return out


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")
