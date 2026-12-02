"""amigentd's flight recorder (1.7.0, FLIGHT) in plain words, and the copy this
PC keeps of the snapshots it read, for an Amiga that does not come back."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from . import paths

FINE, LOAD, HOG, STARVE, MEMDROP, GAP, STUCK, START = 1, 2, 4, 8, 16, 32, 64, 128
ODD = HOG | STARVE | MEMDROP | GAP | STUCK
EPOCH = datetime(1978, 1, 1)
KEEP = 400  # snapshots this PC keeps per Amiga


def _int(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        return 0


def _snap(p: list[str]) -> dict | None:
    if len(p) < 18:
        return None
    keys = ("seq", "ms", "clock", "flags", "samples", "tick", "idle", "gap", "chip", "fast", "largest",
            "requests")
    s = {k: _int(v) for k, v in zip(keys, p[1:13])}
    s.update(front=p[13], active=p[14], last=p[15], devices=p[16], stuck=p[17], tasks=[])
    return s


def _task(p: list[str]) -> dict | None:
    if len(p) < 9:
        return None
    try:
        return {"seq": _int(p[1]), "task": int(p[2], 16), "pri": _int(p[3]), "got": _int(p[4]),
                "wanted": _int(p[5]), "state": p[6], "sigwait": int(p[7], 16), "name": p[8]}
    except ValueError:
        return None


def _lines_into(lines: list[list[str]], snaps: list[dict]) -> None:
    by_seq = {}
    for p in lines:
        if p[0] == "S" and (s := _snap(p)):
            snaps.append(s)
            by_seq[s["seq"]] = s
        elif p[0] == "T" and (t := _task(p)) and t["seq"] in by_seq:
            by_seq[t.pop("seq")]["tasks"].append(t)


def parse(lines: list[str]) -> dict:
    """{'head': X fields, 'snaps': [...], 'before': [...], 'before_written': clock or 0}."""
    out = {"head": {}, "snaps": [], "before": [], "before_written": 0}
    now, before = [], []
    for line in lines:
        p = line.split("\t")
        if p[0] == "X" and len(p) >= 9:
            out["head"] = {"ms": _int(p[1]), "clock": _int(p[2]), "seconds": _int(p[3]), "tick": _int(p[4]),
                           "fine": p[5] == "1", "seq": _int(p[6]), "file": p[7], "save_minutes": _int(p[8])}
        elif p[0] == "B" and len(p) >= 2:
            if p[1] == "R" and len(p) >= 3:
                out["before_written"] = _int(p[2])
            else:
                before.append(p[1:])
        else:
            now.append(p)
    _lines_into(now, out["snaps"])
    _lines_into(before, out["before"])
    return out


def when(clock: int) -> datetime:
    return EPOCH + timedelta(seconds=clock)


def _hm(clock: int) -> str:
    return when(clock).strftime("%H:%M:%S")


def _mb(n: int) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n // 1024} KB"


def _pct(n: int, of: int) -> int:
    return round(100 * n / of) if of else 0


def moment(s: dict) -> str:
    """What was odd about one snapshot, in words; '' for a calm one."""
    parts = []
    n = s["samples"] or 1
    if s["flags"] & (HOG | LOAD):
        for t in s["tasks"]:
            if t["got"] and _pct(t["got"], n) >= 90:
                parts.append(f"{t['name']} at priority {t['pri']} ran {'without waiting' if t['pri'] > 0 and _pct(t['got'], n) >= 95 else 'nearly all the time'} "
                             f"({_pct(t['got'], n)} %)")
    if s["flags"] & STARVE:
        for t in s["tasks"]:
            if not t["got"] and t["wanted"]:
                parts.append(f"{t['name']} at {t['pri']} got no time though ready {_pct(t['wanted'], n)} % of it")
    if s["flags"] & MEMDROP:
        parts.append(f"free memory fell to {_mb(s['chip'] + s['fast'])}")
    if s["flags"] & GAP:
        gap = "over a minute" if s["gap"] >= 65535 else f"{s['gap'] / 1000:.1f} s"
        parts.append(f"nothing at priority 30 got the CPU for {gap} (interrupts or multitasking were off, "
                     "a task above 30 ran, or a program took over the machine)")
    if s["flags"] & STUCK:
        name, _, secs = s["stuck"].rpartition(" ")[0].rpartition(" ")
        parts.append(f"file system {name} had left a request untouched for {secs} s" if name and secs.isdigit()
                     else f"file system {s['stuck']} left a request untouched")
    return "; ".join(parts)


def summary(s: dict) -> str:
    """One snapshot in full."""
    n = s["samples"] or 1
    busy = ", ".join(f"{t['name']} {_pct(t['got'], n)} % (pri {t['pri']}"
                     + (", waits" if t["state"] == "w" else ", gone" if t["state"] == "g" else "") + ")"
                     for t in s["tasks"] if t["got"]) or "none"
    out = [f"idle {_pct(s['idle'], n)} %; busiest: {busy}",
           f"free {_mb(s['chip'])} chip, {_mb(s['fast'])} fast (largest block {_mb(s['largest'])})"]
    if s["front"] or s["active"]:
        out.append(f"front screen \"{s['front']}\", active window \"{s['active']}\"")
    if s["requests"] or s["last"]:
        out.append(f"{s['requests']} request(s) to amigentd, the last: {s['last'] or '-'}")
    if s["devices"]:
        out.append(f"devices open: {s['devices']}")
    return "; ".join(out)


def _story(snaps: list[dict], minutes: int) -> list[str]:
    if not snaps:
        return ["no snapshots"]
    last = snaps[-1]
    recent = [s for s in snaps if s["clock"] >= last["clock"] - minutes * 60]
    out = [f"{len(recent)} snapshot(s) from {_hm(recent[0]['clock'])} to {_hm(last['clock'])} "
           f"(Amiga clock, {when(last['clock']).strftime('%Y-%m-%d')})."]
    odd = [(s, m) for s in recent if (m := moment(s))]
    if odd:
        out.append("Odd moments:")
        prev = None
        for s, m in odd:
            if m != prev:
                out.append(f"  {_hm(s['clock'])}  {m}")
            prev = m
    calm = [s for s in recent if not moment(s)]
    if calm:
        idle = sum(_pct(s["idle"], s["samples"] or 1) for s in calm) // len(calm)
        out.append(f"Calm windows: {len(calm)}, idle {idle} % on average.")
    out.append(f"Last, at {_hm(last['clock'])}: {summary(last)}")
    return out


def describe(data: dict, minutes: int = 10) -> str:
    head = data["head"]
    out = []
    if head and not head.get("seconds"):
        out.append("The flight recorder is off on this Amiga (amigentd FLIGHT 0).")
    elif head:
        out.append(f"Flight recorder: a snapshot every {head['seconds']} s, every 2 s after something odd"
                   + (" (finely right now)" if head.get("fine") else "")
                   + f"; a copy goes to {head['file']}"
                   + (f" every {head['save_minutes']} min and after odd moments." if head['save_minutes']
                      else " after odd moments."))
    out += _story(data["snaps"], minutes)
    if data["before"]:
        written = data.get("before_written")
        out.append("")
        out.append("Before amigentd started (its saved copy"
                   + (f", written {when(written).strftime('%Y-%m-%d %H:%M:%S')}" if written else "") + "):")
        out += ["  " + line for line in _story(data["before"], minutes)]
        if not moment(data["before"][-1]):
            out.append("  The last saved snapshot was calm: what ended it came after, or too fast to be seen.")
    return "\n".join(out)


# ---- the copy on this PC


def _file(amiga: str) -> Path:
    return paths.FOLDER / "flight" / f"{paths.safe(amiga or 'amiga')}.jsonl"


def stored(amiga: str) -> list[dict]:
    try:
        lines = _file(amiga).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def store(amiga: str, snaps: list[dict]) -> int:
    """Keep what was read; the same snapshot (number and clock) only once. Returns how many were new."""
    have = stored(amiga)
    keys = {(s.get("seq"), s.get("clock")) for s in have}
    new = [s for s in snaps if (s["seq"], s["clock"]) not in keys]
    if not new:
        return 0
    keep = (have + new)[-KEEP:]
    path = _file(amiga)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(s) + "\n" for s in keep), encoding="utf-8")
    tmp.replace(path)
    return len(new)


def newest_seq(amiga: str, head: dict) -> int:
    """The newest number this PC has from the amigentd run that answers now, 0 for none."""
    if not head:
        return 0
    start = head["clock"] - head["ms"] // 1000
    best = 0
    for s in stored(amiga):
        if abs((s["clock"] - s["ms"] // 1000) - start) <= 5 and s["seq"] <= head.get("seq", 0):
            best = max(best, s["seq"])
    return best


def before_the_freeze(machine: str) -> str:
    """For the problem report (#77): what the flight recorder showed last, from this PC's copy."""
    from . import machines
    kept = stored(machines.identity(machine) or machine or "amiga")
    if not kept:
        return "no flight recorder snapshots on this PC (amigentd 1.7.0 and amiga_status or amiga_flight fill them)"
    return describe({"head": {}, "snaps": kept, "before": []}, 10)


def _hook() -> None:
    from . import report
    report.add_section("Before the freeze", before_the_freeze)


_hook()
