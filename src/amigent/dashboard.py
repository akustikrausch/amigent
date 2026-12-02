"""Your Amigas as a live dashboard: what to ask each Amiga when, and what stands out (#72).

Cards stay cheap. An Amiga nobody looks at gets a greeting every 20 seconds and
a SYSINFO every few minutes, enough to tell a restart, a full disk or a guru.
A card on screen gets SYSINFO every 20 seconds, its volumes every minute, the
CPU load (a short sample) every minute, Emu68's temperature every five, and a
small picture of what changed, at a pace that leaves most of the line free.
While someone uses the Amiga (the pointer moved) or the AI agent works there,
the picture slows down further; the dashboard never competes with them.

Everything here is plain logic on the numbers the Amiga sends, so it is tested
without one; fleet.py does the asking.
"""

from __future__ import annotations

import json
import threading
import time

from . import paths

LOOK_SECONDS = 30  # a card counts as looked at this long after the page last said so
GREET_EVERY = 20
# seconds between two asks: (card on screen, nobody looking); None: only while looked at
EVERY = {"info": (20, 180), "volumes": (60, 600), "load": (60, None), "temp": (300, None)}
PICTURE_EVERY = 10  # at the fastest; a slow line stretches it
LINK_SHARE = 0.15  # the picture may take this share of the line's time
BUSY_FACTOR = 3  # while someone works on the Amiga, everything optional waits this much longer
BUSY_SECONDS = 60  # pointer moved or agent worked this recently: busy
LOAD_SECONDS, LOAD_EVERY_MS = 1, 100  # ten samples: the measurement must not be the load
LOW_FREE = 128 * 1024  # bytes of all memory free, below which an Amiga runs low
LOW_SHARE = 0.03  # or below this share of all its memory
LOW_CHIP = 24 * 1024  # Chip RAM, which pictures and sound need
DISK_SHARE = 0.02  # a volume with less than this share free ran full...
DISK_BYTES = 20 * 2**20  # ...or with less than this (on large ones), when it had more before
HOT_MARGIN = 5000  # millidegrees below the firmware's limit that count as hot
HOT_DEFAULT = 80000
RESTART_SHOWN = 600  # seconds a restart stands out on its card


def _int(info: dict, key: str) -> int | None:
    try:
        return int(str(info[key]).strip())
    except (KeyError, TypeError, ValueError):
        return None


def load_from(lines: list[str]) -> float | None:
    """Percent busy from CPU's N line (samples, ms, idle, ...); None without samples."""
    for line in lines:
        p = line.split("\t")
        if p[0] == "N" and len(p) >= 4:
            try:
                samples, idle = int(p[1]), int(p[3])
            except ValueError:
                return None
            return round(100.0 * (samples - idle) / samples, 1) if samples > 0 else None
    return None


def temperature(lines: list[str]) -> dict | None:
    """Emu68's temperature and throttling from EMU68's key=value lines; None without."""
    info = dict(line.split("=", 1) for line in lines if "=" in line)
    temp = _int(info, "temp")
    if temp is None:
        return None
    out = {"temp": temp, "temp_max": _int(info, "temp_max") or 0}
    try:
        throttled = int(info.get("throttled", ""), 16)
        out["throttled"] = throttled & 0xF
    except ValueError:
        out["throttled"] = 0
    return out


class Card:
    """One Amiga's live state on the dashboard, and the schedule of what to ask it."""

    def __init__(self):
        self.lock = threading.Lock()
        self.asked: dict[str, float] = {}  # kind -> monotonic time of the last ask
        self.info: dict = {}  # the last SYSINFO
        self.info_at = 0.0  # wall clock of that SYSINFO
        self.volumes: list[dict] = []
        self.most_free: dict[str, int] = {}  # per volume: the most it had free while watched
        self.load: float | None = None
        self.temp: dict | None = None
        self.online: bool | None = None
        self.reason = ""
        self.pointer = ""
        self.used_until = 0.0  # monotonic: someone at the Amiga moved the pointer
        self.picture_cost = 0.0  # seconds the last picture took
        self.picture_at: float | None = None
        self.shot = 0  # counts pictures that differ from the one before
        self.problems: list[dict] = []
        self.alert = None  # last_alert as last seen; None before the first look
        self.restarted_at = 0.0  # wall clock when a restart was noticed

    # -------------------------------------------------------------- when to ask

    def due(self, kind: str, now: float, looked: bool, busy: bool) -> bool:
        if kind == "picture":
            if not looked:
                return False
            wait = max(PICTURE_EVERY, self.picture_cost / LINK_SHARE) * (BUSY_FACTOR if busy else 1)
            return self.picture_at is None or now - self.picture_at >= wait
        shown, hidden = EVERY[kind]
        every = shown if looked else hidden
        if every is None:
            return False
        if busy and kind != "info":
            every *= BUSY_FACTOR
        last = self.asked.get(kind)
        return last is None or now - last >= every

    def asking(self, kind: str, now: float) -> None:
        self.asked[kind] = now

    def pictured(self, started: float, now: float, changed: bool) -> None:
        self.picture_cost = max(0.0, now - started)
        self.picture_at = now
        if changed:
            self.shot += 1

    def busy(self, now: float, agent_at: float | None, wall: float) -> bool:
        """Someone is at work on the Amiga: the pointer moved lately, or the agent did something."""
        return now < self.used_until or (agent_at is not None and wall - agent_at < BUSY_SECONDS)

    # -------------------------------------------------------------- what came back

    def reachable(self, online: bool, reason: str = "") -> list[dict]:
        """A greeting's outcome; the events it makes (a machine that stopped answering)."""
        events = []
        if online is False and self.online is True:
            events.append({"kind": "offline", "text": "stopped answering" + (f": {reason}" if reason else "")})
        self.online = online
        self.reason = "" if online else reason
        if not online:
            self.asked.pop("info", None)  # once it is back, look at once: it may have restarted
        self._assess()
        return events

    def took_info(self, info: dict, now_mono: float, wall: float) -> list[dict]:
        """A SYSINFO: restart, guru, low memory; the events among them."""
        events = []
        before = self.info
        up = _int(info, "uptime")
        if before and up is not None:
            then = _int(before, "uptime") or 0
            gone = max(wall - self.info_at, 0)
            if up < then or up + 90 < 0.5 * (then + gone):  # as uptime.notes: slow emulator clocks pass
                events.append({"kind": "restart", "text": f"started again {_duration(up)} ago"})
                self.restarted_at = wall - up
        alert = str(info.get("last_alert") or "").upper()
        if self.alert is not None and alert and alert != self.alert:
            from .alerts import describe
            where = info.get("last_alert_where") or None
            try:
                said = describe(alert, where)
            except ValueError:
                said = ""
            events.append({"kind": "guru", "text": f"guru {alert}" + (f": {said}" if said else "")})
        self.alert = alert
        pointer = str(info.get("pointer") or "")
        if self.pointer and pointer and pointer != self.pointer:
            self.used_until = now_mono + BUSY_SECONDS
        self.pointer = pointer
        was_low = any(p["kind"] == "memory" for p in self.problems)
        self.info, self.info_at = dict(info), wall
        self.online = True
        self._assess()
        low = next((p for p in self.problems if p["kind"] == "memory"), None)
        if low and not was_low:
            events.append({"kind": "memory", "text": low["text"]})
        return events

    def took_volumes(self, volumes: list[dict]) -> list[dict]:
        full_before = {p["volume"] for p in self.problems if p["kind"] == "disk"}
        self.volumes = [{"name": str(v.get("name", "")).rstrip(":"), "free": int(v.get("free", 0)),
                         "size": int(v.get("capacity", v.get("size", 0)))} for v in volumes]
        for v in self.volumes:
            self.most_free[v["name"]] = max(self.most_free.get(v["name"], 0), v["free"])
        self._assess()
        return [{"kind": "disk", "text": p["text"]} for p in self.problems
                if p["kind"] == "disk" and p["volume"] not in full_before]

    def took_load(self, lines: list[str]) -> None:
        self.load = load_from(lines)

    def took_temp(self, lines: list[str]) -> None:
        self.temp = temperature(lines)
        self._assess()

    # -------------------------------------------------------------- what stands out

    def _assess(self) -> None:
        out = []
        if self.online is False:
            out.append({"kind": "offline", "reason": self.reason,
                        "text": "not answering" + (f": {self.reason}" if self.reason else "")})
        info = self.info
        if self.online and self.restarted_at and self.info_at - self.restarted_at < RESTART_SHOWN:
            out.append({"kind": "restart", "at": self.restarted_at, "text": "started again"})
        if self.online and info:
            if self.alert:
                out.append({"kind": "guru", "code": self.alert, "text": f"guru {self.alert} before the last reset"})
            chip, fast = _int(info, "chip_free"), _int(info, "fast_free") or 0
            total = (_int(info, "chip_total") or 0) + (_int(info, "fast_total") or 0)
            free = (chip or 0) + fast
            if total and (free < LOW_FREE or free < LOW_SHARE * total):
                out.append({"kind": "memory", "free": free, "text": f"memory low: {_size(free)} free"})
            elif chip is not None and _int(info, "chip_total") and chip < LOW_CHIP:
                out.append({"kind": "memory", "chip": chip, "free": chip, "text": f"Chip RAM low: {_size(chip)} free"})
        if self.online:
            for v in self.volumes:
                limit = min(DISK_SHARE * v["size"], DISK_BYTES)
                if v["size"] and v["free"] < limit and self.most_free.get(v["name"], 0) > v["free"]:
                    out.append({"kind": "disk", "volume": v["name"], "free": v["free"],
                                "text": f"{v['name']}: full, {_size(v['free'])} free"})
        if self.online and self.temp:
            limit = (self.temp["temp_max"] or HOT_DEFAULT) - HOT_MARGIN
            if self.temp["throttled"] or self.temp["temp"] >= limit:
                out.append({"kind": "hot", "temp": self.temp["temp"], "throttled": bool(self.temp["throttled"]),
                            "text": f"Pi at {self.temp['temp'] / 1000:.0f} °C"
                            + (", throttled" if self.temp["throttled"] else "")})
        self.problems = out

    def row(self, wall: float) -> dict:
        """What the page shows on the card."""
        info = self.info
        up = _int(info, "uptime")
        return {"uptime": up, "uptime_at": self.info_at if up is not None else None,
                "load": self.load, "temp": self.temp["temp"] if self.temp else None,
                "volumes": self.volumes,
                "problems": [dict(p) for p in self.problems
                             if p["kind"] != "restart" or wall - p["at"] < RESTART_SHOWN],
                "shot": self.shot, "used": time.monotonic() < self.used_until}


def _size(n: int) -> str:
    if n >= 2**30:
        return f"{n / 2**30:.1f} GB"
    if n >= 2**20:
        return f"{n / 2**20:.1f} MB"
    return f"{max(n, 0) // 1024} KB"


def _duration(seconds: int) -> str:
    from .uptime import duration
    return duration(seconds)


# ------------------------------------------------------------------ the page's own choices

def _prefs_file():
    return paths.FOLDER / "dashboard.json"


_prefs_lock = threading.Lock()


def prefs() -> dict:
    """The order of the cards, their groups and whether notices are on (kept on the PC:
    the page's address changes from run to run, so the browser cannot keep them)."""
    try:
        value = json.loads(_prefs_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    order = value.get("order") if isinstance(value.get("order"), list) else []
    groups = value.get("groups") if isinstance(value.get("groups"), dict) else {}
    return {"order": [str(x) for x in order][:500],
            "groups": {str(k): str(v)[:40] for k, v in groups.items() if str(v).strip()},
            "notify": bool(value.get("notify"))}


def set_prefs(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("Expected an object.")
    with _prefs_lock:
        current = prefs()
        if "order" in body:
            if not isinstance(body["order"], list):
                raise ValueError("order is a list of Amiga IDs.")
            current["order"] = [str(x) for x in body["order"]][:500]
        if "group" in body:  # {"group": {"id": ..., "name": ...}}: one card's group, '' for none
            change = body["group"]
            if not isinstance(change, dict) or "id" not in change:
                raise ValueError("group needs an id and a name.")
            name = " ".join(str(change.get("name") or "").split())[:40]
            if name:
                current["groups"][str(change["id"])] = name
            else:
                current["groups"].pop(str(change["id"]), None)
        if "notify" in body:
            current["notify"] = bool(body["notify"])
        _prefs_file().parent.mkdir(parents=True, exist_ok=True)
        _prefs_file().write_text(json.dumps(current, indent=1), encoding="utf-8")
    return current
