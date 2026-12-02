"""What hangs on the Amiga (amigentd 1.7.0, STUCK): file systems that leave
requests waiting, file calls amigentd let go of, busy command channels, and
requesters the Amiga put up. Turned into plain words for amiga_stuck."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# DOS packet types a file system gets (dos/dosextens.h)
ACTIONS = {
    5: "Die", 7: "CurrentVolume", 8: "Lock", 15: "UnLock", 16: "Delete", 17: "Rename", 19: "DupLock",
    20: "WaitForChar", 21: "SetProtection", 22: "CreateDir", 23: "Examine", 24: "ExNext",
    25: "DiskInfo", 26: "Info", 27: "Flush", 28: "SetComment", 29: "ParentDir", 31: "Inhibit",
    34: "SetDate", 82: "Read", 87: "Write", 994: "ScreenMode", 1004: "Open (update)",
    1005: "Open (read)", 1006: "Open (new)", 1007: "Close", 1008: "Seek", 1020: "Format",
    1021: "MakeLink", 1022: "SetFileSize", 1023: "WriteProtect", 1024: "ReadLink",
    1026: "OpenFromLock", 1027: "IsFileSystem", 1028: "ChangeMode", 1030: "DupLockFromFH",
    1031: "ParentOfFH", 1033: "ExAll", 1034: "ExamineFH", 2008: "LockRecord",
    2009: "UnLockRecord", 4097: "StartNotify", 4098: "EndNotify",
}

COMMANDS = {21: "EXEC", 22: "READ", 23: "WRITE", 24: "DIR", 25: "STAT", 26: "DELETE", 27: "RENAME",
            28: "MAKEDIR", 29: "CHECKSUM", 30: "SYSINFO", 31: "VOLUMES", 33: "WAIT", 35: "TREE",
            38: "LOADED", 40: "TASKS", 45: "CPU", 46: "DRAG", 55: "FLIGHT", 56: "STUCK"}

# Titles of the requesters AmigaDOS and Intuition put up, in the languages AmigaOS ships
REQUESTER_TITLES = ("system request", "systemanfrage", "requête système", "requete systeme",
                    "richiesta di sistema", "petición del sistema", "systeemverzoek",
                    "workbench request", "workbench-anfrage", "systemförfrågan")
REQUESTER_TEXT = re.compile(r"insert|einlegen|volume|datenträger|not a dos disk|keine dos|"
                            r"write.protected|schreibgeschützt|disk.*error|fehler", re.I)


@dataclass
class Handler:
    device: str
    port: int
    task: int
    task_name: str
    state: str
    pri: int
    sigwait: int
    queued: int
    stuck_ms: int
    packets: list[dict] = field(default_factory=list)


@dataclass
class Stuck:
    now_ms: int = 0
    file_wait: int = 0
    hung: int = 0
    busy_channels: int = 0
    spare_in_use: bool = False
    channels: list[dict] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    handlers: list[Handler] = field(default_factory=list)


def _int(text: str, base: int = 10) -> int:
    try:
        return int(text, base)
    except ValueError:
        return 0


def parse(lines: list[str]) -> Stuck:
    out = Stuck()
    by_name: dict[str, Handler] = {}
    for line in lines:
        p = line.split("\t")
        if p[0] == "N" and len(p) >= 6:
            out.now_ms, out.file_wait, out.hung, out.busy_channels = (_int(x) for x in p[1:5])
            out.spare_in_use = p[5] == "1"
        elif p[0] == "C" and len(p) >= 6:
            out.channels.append({"slot": _int(p[1]), "busy": p[2] == "1", "ms": _int(p[3]),
                                 "command": COMMANDS.get(_int(p[4]), str(p[4])), "spare": p[5] == "1"})
        elif p[0] == "F" and len(p) >= 6:
            out.files.append({"slot": _int(p[1]), "state": p[2], "ms": _int(p[3]),
                              "helper": _int(p[4], 16), "what": p[5]})
        elif p[0] == "H" and len(p) >= 10:
            h = Handler(p[1], _int(p[2], 16), _int(p[3], 16), p[4], p[5], _int(p[6]), _int(p[7], 16),
                        _int(p[8]), _int(p[9]))
            out.handlers.append(h)
            by_name[h.device] = h
        elif p[0] == "P" and len(p) >= 9 and p[1] in by_name:
            by_name[p[1]].packets.append({"type": _int(p[3]), "args": [_int(x, 16) for x in p[4:7]],
                                          "waiter": _int(p[7], 16), "waiter_name": p[8]})
    return out


def requesters(screen_lines: list[str]) -> list[dict]:
    """Windows from TEXT that look like a requester AmigaDOS or Intuition put up."""
    found, current = [], None
    for line in screen_lines:
        p = line.split("\t")
        if p[0] == "W" and len(p) >= 8:
            title = p[7].strip()
            current = None
            if title.lower() in REQUESTER_TITLES:
                current = {"window": p[1], "title": title, "text": []}
                found.append(current)
        elif p[0] == "L" and len(p) >= 7 and current is not None:
            current["text"].append(p[6].strip())
    for r in found:
        r["dos"] = any(REQUESTER_TEXT.search(t) for t in r["text"])
    return found


def _secs(ms: int) -> str:
    s = ms // 1000
    return f"{s} s" if s < 120 else f"{s // 60} min {s % 60} s"


def _packet(pk: dict) -> str:
    action = ACTIONS.get(pk["type"], f"request {pk['type']}")
    who = pk["waiter_name"] if pk["waiter_name"] != "-" else "nobody known"
    return f"{action} for {who} (${pk['waiter']:08X})"


HANG_MS = 15000


def describe(st: Stuck, reqs: list[dict] | None = None) -> str:
    out = []
    hung_handlers = [h for h in st.handlers if h.stuck_ms >= HANG_MS]
    slow = [h for h in st.handlers if 0 < h.stuck_ms < HANG_MS]
    for h in hung_handlers:
        task = f"task {h.task_name} ${h.task:08X}, priority {h.pri}, {h.state}" if h.task else "no task"
        out.append(f"File system {h.device}: has left a request untouched for {_secs(h.stuck_ms)}; "
                   f"{h.queued} waiting ({task}, waits for signals ${h.sigwait:08X}).")
        for pk in h.packets:
            out.append(f"  waiting: {_packet(pk)}")
        waiters = sorted({pk["waiter_name"] for pk in h.packets if pk["waiter_name"] not in ("-", "")})
        out.append("  What can be done: give it what it wants (the disk, an answer to its requester); "
                   + (f"programs that wait for it ({', '.join(waiters)}) can get Ctrl-C with "
                      "amiga_task(name, signal='C'), but they only notice once the file system answers; "
                      if waiters else "")
                   + f"amiga_task('{h.task_name}', priority=...) if a busy task starves it; leave it if "
                   "a slow disk is still working; amiga_restart when nothing helps.")
    for f in st.files:
        if f["state"] == "hung":
            out.append(f"amigentd: {f['what']} has had no answer for {_secs(f['ms'])}; the command got "
                       f"'timeout' and its helper (${f['helper']:08X}) waits for the call alone. Files on "
                       "that volume fail at once until it returns.")
    for r in reqs or []:
        text = " / ".join(t for t in r["text"] if t)
        out.append(f"Requester on the screen: \"{r['title']}\": {text or '(no text recorded)'}. "
                   "Answer it with amiga_click_text('<button text>') or amiga_ui_click.")
    long_busy = [c for c in st.channels if c["busy"] and c["ms"] >= 60000 and c["command"] != "STUCK"]
    for c in long_busy:
        out.append(f"Command channel {c['slot']} has worked on {c['command']} for {_secs(c['ms'])}.")
    if st.spare_in_use:
        out.append("All four command channels were busy: this answer came through the spare one.")
    if not out:
        out.append("Nothing hangs: no file system leaves a request waiting, no file call of amigentd "
                   "ran out of time" + (", no requester is open." if reqs is not None else "."))
        if slow:
            out.append("Busy right now: " + ", ".join(f"{h.device} ({h.queued} waiting, {_secs(h.stuck_ms)})"
                                                       for h in slow) + ".")
    out.append(f"(file calls get {st.file_wait} s before amigentd lets go)" if st.file_wait
               else "(amigentd runs file calls without a time limit: FILEWAIT 0)")
    return "\n".join(out)


def status_line(info: dict) -> str:
    """One line for amiga_status when SYSINFO says something hangs; '' otherwise."""
    try:
        n = int(info.get("hung", "0"))
    except ValueError:
        return ""
    if n <= 0:
        return ""
    what = info.get("hung_what", "")
    secs = info.get("hung_secs", "")
    oldest = f"; the oldest: {what} for {secs} s" if what else ""
    return f"{n} thing(s) hang on the Amiga{oldest}. amiga_stuck tells more."
