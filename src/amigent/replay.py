"""The watchdog's recordings (blackbox.py) as a timeline for the remote desktop (1.9.0).

Read only, from this PC's disk: the Amiga is not asked and nothing leaves the PC.
Everything here is either in the recording or follows from its pictures. What a
recording does not say comes back as unknown, never as a guess: a recording made
before 1.9.0 has no clicks, no change of control and no reason for a gap.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import blackbox

ID = re.compile(r"\d{8}-\d{6}")
PICTURE = re.compile(r"\d{2,3}-(\d{2})(\d{2})(\d{2})\.jpg")
MOST = 30  # recordings the page offers
KINDS = {"", "-", "H", "A", "P", "S"}


def _number(value) -> float | None:
    good = isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1e11
    return float(value) if good else None


def _iso(text) -> float | None:
    try:
        return time.mktime(time.strptime(str(text), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def _info(where: Path) -> dict | None:
    """info.json, or None when it is missing or damaged."""
    try:
        value = json.loads((where / "info.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _moments(where: Path, info: dict) -> tuple[float | None, float | None]:
    """(last answer, noticed). A folder is named after the moment the hang was noticed."""
    noticed = _number(info.get("noticed_at")) or _iso(info.get("noticed"))
    if noticed is None:
        try:
            noticed = time.mktime(time.strptime(where.name, "%Y%m%d-%H%M%S"))
        except (ValueError, OverflowError):
            pass
    last = _number(info.get("last_answer_at")) or _iso(info.get("last_answer"))
    return last, noticed


def _names(where: Path, info: dict) -> list[str]:
    listed = info.get("pictures")
    if isinstance(listed, list):
        return [n for n in listed if isinstance(n, str) and PICTURE.fullmatch(n)]
    return sorted((p.name for p in where.glob("*.jpg") if PICTURE.fullmatch(p.name)),
                  key=lambda n: int(n.split("-")[0]))


def _clock_time(name: str, before: float | None) -> float | None:
    """A picture's time from its name (a clock without a date), as the last such moment up to before."""
    if before is None:
        return None
    h, m, s = (int(x) for x in PICTURE.fullmatch(name).groups())
    day = list(time.localtime(before + 1))
    for back in (0, 1):
        at = time.mktime((day[0], day[1], day[2] - back, h, m, s, 0, 0, -1))
        if at <= before + 1:
            return at
    return None


def _place(host, ident: str) -> Path:
    where = blackbox.folder(str(host)) / ident
    if not ID.fullmatch(ident) or not where.is_dir():
        raise ValueError("no such recording")
    return where


def recordings(host) -> list[dict]:
    """The machine's recordings, newest first."""
    base = blackbox.folder(str(host))
    if not base.is_dir():
        return []
    out = []
    for where in sorted((p for p in base.iterdir() if p.is_dir() and ID.fullmatch(p.name)), reverse=True)[:MOST]:
        info = _info(where)
        last, noticed = _moments(where, info or {})
        out.append({"id": where.name, "last_answer": last, "noticed": noticed,
                    "back": _number((info or {}).get("back_at")) or _iso((info or {}).get("back")),
                    "pictures": len(_names(where, info or {})), "details": info is not None})
    return out


def _misses(info: dict) -> list[tuple[float, bool]]:
    """Looks that brought no picture: when, and whether the Amiga answered at all."""
    found = info.get("misses")
    return [(at, m[1] is True) for m in (found if isinstance(found, list) else [])
            if isinstance(m, list) and len(m) == 2 and (at := _number(m[0]))]


def _gaps(frames: list[dict], last: float | None, info: dict) -> list[dict]:
    """Where pictures are missing: much longer than usual between two of them."""
    steps = sorted(b["at"] - a["at"] for a, b in zip(frames, frames[1:]))
    every = _number(info.get("every")) or 0.0
    observed = max(every, steps[len(steps) // 2] if steps else 0.0, 1.0)
    misses = _misses(info)
    ends = [f["at"] for f in frames]
    if last and ends and last > ends[-1]:
        ends.append(last)
    out = []
    for a, b in zip(ends, ends[1:]):
        inside = [answered for at, answered in misses if a < at < b]
        # With few pictures the gap itself can set the median. Recorded misses
        # give us independent evidence, so use the watchdog cadence for those.
        usual = max(every, 1.0) if inside and every else observed
        if b - a <= max(2.5 * usual, usual + 3):
            continue
        why = "unknown" if not inside else "no_picture" if all(inside) else "no_answer"
        out.append({"from": a, "to": b, "why": why})
    return out


def _last_change(where: Path, frames: list[dict]) -> dict:
    """The last time two pictures in a row differ. The watchdog packs every picture the
    same way, so the same picture gives the same bytes."""
    seen = [f for f in frames if not f["missing"]]
    if len(seen) < 2:
        return {"state": "unknown"}
    later = (where / seen[-1]["name"]).read_bytes()
    for a, b in zip(reversed(seen[:-1]), reversed(seen[1:])):
        earlier = (where / a["name"]).read_bytes()
        if earlier != later:
            return {"state": "known", "after": a["at"], "at": b["at"]}
        later = earlier
    return {"state": "none", "since": seen[0]["at"]}


def _clicks(events: dict) -> dict:
    if not isinstance(events.get("clicks"), list):
        return {"state": "unrecorded"}
    found = [{"at": at, "confirmed": c.get("confirmed") is True} for c in events["clicks"]
             if isinstance(c, dict) and (at := _number(c.get("at")))]
    return {"state": "known", "items": found} if found else {"state": "none", "since": _number(events.get("since"))}


def _control(events: dict) -> dict:
    if not isinstance(events.get("control"), list):
        return {"state": "unrecorded"}
    if events.get("control_known") is not True:
        return {"state": "unknown"}
    found = []
    for c in events["control"]:
        if isinstance(c, dict) and (at := _number(c.get("at"))) and c.get("from") in KINDS and c.get("to") in KINDS - {""}:
            found.append({"at": at, "after": min(at, _number(c.get("after")) or at), "from": c["from"], "to": c["to"]})
    return {"state": "known", "items": found} if found else {"state": "none", "since": _number(events.get("since"))}


def load(host, ident: str) -> dict:
    """One recording: pictures with their times, gaps, and what is known about the end."""
    where = _place(host, ident)
    info = _info(where)
    details = info is not None
    info = info or {}
    last, noticed = _moments(where, info)
    names, times = _names(where, info), info.get("times")
    exact = isinstance(times, list) and len(times) == len(names) and all(_number(t) for t in times)
    frames, undated = [], 0
    for i, name in enumerate(names):
        at = float(times[i]) if exact else _clock_time(name, last or noticed)
        if at is None or (frames and at < frames[-1]["at"]):
            undated += 1  # a picture whose place in time is not certain is counted, not shown
            continue
        frames.append({"name": name, "at": at, "missing": not (where / name).is_file()})
    events = info.get("events") if isinstance(info.get("events"), dict) else {}
    asked = [at for at, answered in _misses(info) if not answered and last and at > last]
    return {"id": where.name, "details": details, "exact": exact, "undated": undated, "frames": frames,
            "gaps": _gaps(frames, last, info), "change": _last_change(where, frames),
            "clicks": _clicks(events), "control": _control(events),
            "silence": {"last_answer": last, "asked": min(asked, default=None), "noticed": noticed,
                        "back": _number(info.get("back_at")) or _iso(info.get("back"))}}


def picture(host, ident: str, name: str) -> bytes:
    where = _place(host, ident)
    if not PICTURE.fullmatch(name):
        raise ValueError("no such picture")
    path = where / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("no such picture")
    return path.read_bytes()
