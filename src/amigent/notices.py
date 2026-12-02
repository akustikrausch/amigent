"""Notices: when something ends or goes wrong, told by Amigent itself (#78).

Any Amigent process may post one: the MCP server when a job or a copy ends or
the AI agent calls amiga_notify, the remote desktop when an Amiga restarts, a
disk runs full or a guru turns up, an update when it is done. A notice is one
JSON line in notices.jsonl in the settings folder, so every open page of every
process sees it. The pages turn it into the system's own notification, once the
user allowed that in the browser.

What is told, when and how loud is set per Amiga in notices.json: the kinds,
a quiet time (no system notification meanwhile, the list still has it), silent
or with sound, and whether amigentd shows it in a small window on the Amiga
itself. That window is off unless the user turns it on.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time

from . import paths

KINDS = ("job", "copy", "update", "restart", "disk", "guru", "memory", "offline", "agent")
# Off by default: a network hiccup is not worth a sound, low memory comes and goes.
QUIET_KINDS = ("memory", "offline")
KEEP = 200  # lines in notices.jsonl; older ones go when it grows past twice that
DUPLICATE_SECONDS = 120  # the same thing from two processes, or twice in a row, is told once
TEXT_MAX = 200
# amiga_notify: the agent may tell this much and no more, per Amiga
AGENT_LIMITS = ((60, 3), (3600, 30))  # (seconds, notices) windows
_lock = threading.Lock()


def _notices_file():
    return paths.FOLDER / "notices.jsonl"


def _settings_file():
    return paths.FOLDER / "notices.json"


def defaults() -> dict:
    return {"kinds": {k: k not in QUIET_KINDS for k in KINDS}, "quiet_from": "", "quiet_to": "",
            "silent": False, "amiga": False}


def _all_settings() -> dict:
    try:
        value = json.loads(_settings_file().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def settings(machine: str) -> dict:
    """One Amiga's settings, with the defaults for whatever it has not set."""
    out = defaults()
    saved = _all_settings().get(str(machine)) or {}
    if isinstance(saved.get("kinds"), dict):
        out["kinds"].update({k: bool(v) for k, v in saved["kinds"].items() if k in KINDS})
    for key in ("quiet_from", "quiet_to"):
        if _clock(saved.get(key)) is not None:
            out[key] = saved[key]
    for key in ("silent", "amiga"):
        if key in saved:
            out[key] = bool(saved[key])
    return out


def _clock(value) -> int | None:
    """'22:30' -> minutes after midnight; None for anything else ('' is no quiet time)."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def change(machine: str, values: dict) -> dict:
    """Store what the page sent for one Amiga; unknown keys and bad times are refused."""
    if not isinstance(values, dict):
        raise ValueError("Expected an object.")
    current = settings(machine)
    if "kinds" in values:
        if not isinstance(values["kinds"], dict) or any(k not in KINDS for k in values["kinds"]):
            raise ValueError("Unknown kind of notice.")
        current["kinds"].update({k: bool(v) for k, v in values["kinds"].items()})
    for key in ("quiet_from", "quiet_to"):
        if key in values:
            text = str(values[key] or "").strip()
            if text and _clock(text) is None:
                raise ValueError("A quiet time is written as hours:minutes, such as 22:00.")
            current[key] = text
    for key in ("silent", "amiga"):
        if key in values:
            current[key] = bool(values[key])
    with _lock:
        everything = _all_settings()
        everything[str(machine)] = current
        _settings_file().parent.mkdir(parents=True, exist_ok=True)
        _settings_file().write_text(json.dumps(everything, indent=1), encoding="utf-8")
    return current


def quiet(setting: dict, when: float | None = None) -> bool:
    """Whether the PC's local time is inside this Amiga's quiet time (which may pass midnight)."""
    start, end = _clock(setting.get("quiet_from")), _clock(setting.get("quiet_to"))
    if start is None or end is None or start == end:
        return False
    t = time.localtime(time.time() if when is None else when)
    now = t.tm_hour * 60 + t.tm_min
    return start <= now < end if start < end else now >= start or now < end


def clean(text: str) -> str:
    """One short line: no control characters, no runaway length."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    return text[:TEXT_MAX - 1] + "…" if len(text) > TEXT_MAX else text


def _read() -> list[dict]:
    try:
        lines = _notices_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue  # half a line from a process that was writing just then
        if isinstance(value, dict) and isinstance(value.get("id"), int):
            out.append(value)
    return out


def post(machine: str, kind: str, text: str, name: str = "", now: float | None = None) -> dict | None:
    """Add a notice; None when the same was said a moment ago or the text is empty."""
    if kind not in KINDS:
        raise ValueError(f"unknown kind of notice: {kind}")
    text = clean(text)
    if not text:
        return None
    now = time.time() if now is None else now
    with _lock:
        known = _read()
        for old in reversed(known[-50:]):
            if now - old.get("at", 0) > DUPLICATE_SECONDS:
                break
            if old.get("machine") == str(machine) and old.get("kind") == kind and old.get("text") == text:
                return None
        last = max((n["id"] for n in known), default=0)
        notice = {"id": max(last + 1, time.time_ns() // 1000), "at": now, "machine": str(machine),
                  "name": clean(name) or str(machine), "kind": kind, "text": text}
        path = _notices_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if len(known) >= 2 * KEEP:  # trim now and then, not at every line
                keep = known[-(KEEP - 1):] + [notice]
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text("".join(json.dumps(n) + "\n" for n in keep), encoding="utf-8")
                os.replace(tmp, path)
            else:
                with path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(notice) + "\n")
        except OSError:
            return None  # a notice is a courtesy: never the reason a tool fails
    return notice


def wanted(notice: dict, when: float | None = None) -> dict:
    """The notice as a page gets it: notify (a system notification) and silent, from the settings."""
    setting = settings(notice.get("machine", ""))
    told = setting["kinds"].get(notice.get("kind"), False) and not quiet(setting, when)
    return {**notice, "notify": bool(told), "silent": setting["silent"]}


def since(after: int | None = None, most: int = 50) -> dict:
    """For a page: notices newer than after (the latest few when after is None), and the newest id."""
    known = _read()
    last = known[-1]["id"] if known else 0
    fresh = known[-20:] if after is None else [n for n in known if n["id"] > after][-most:]
    from .dashboard import prefs  # whether the user turned the system's notifications on
    return {"notices": [wanted(n) for n in fresh], "last": last, "enabled": prefs()["notify"]}


def agent_allowed(machine: str, now: float | None = None) -> float:
    """0 when amiga_notify may tell now, else the seconds until it may again."""
    now = time.time() if now is None else now
    told = [n["at"] for n in _read() if n.get("machine") == str(machine) and n.get("kind") == "agent"]
    wait = 0.0
    for window, most in AGENT_LIMITS:
        inside = sorted(at for at in told if now - at < window)
        if len(inside) >= most:
            wait = max(wait, inside[-most] + window - now)
    return wait


def for_amiga(notice: dict | None) -> str:
    """The line for amigentd's window, or '' when this notice should not go there."""
    if not notice or notice.get("kind") in ("offline", "restart"):
        return ""
    setting = settings(notice["machine"])
    if not setting["amiga"] or not setting["kinds"].get(notice["kind"]) or quiet(setting):
        return ""
    return notice["text"]


def send_to_amiga(ctl, notice: dict | None) -> bool:
    """Show the notice on the Amiga when its settings want that and amigentd can (NOTICE)."""
    text = for_amiga(notice)
    if not text:
        return False
    try:
        if ctl.sysinfo().get("notice") != "1":
            return False
        ctl.notice(text)
        return True
    except Exception:  # noqa: BLE001 - the Amiga may be gone; the PC side already has it
        return False
