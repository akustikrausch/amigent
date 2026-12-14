"""What happened on an Amiga just before it stopped answering, for the replay (1.9.0).

Two kinds of events, noted in memory while they happen: that a mouse button was
pressed, and that control changed hands. Only the kind and the time: no position,
no key, no text, no name. Nothing is asked of the Amiga for it. The watchdog
(blackbox.py) writes the last ones next to its pictures when it records a hang.

It covers this process: the AI agent's MCP server and the remote desktop it
opened. A remote desktop started on its own has its own process and is not in it.
"""

from __future__ import annotations

import threading
import time
from collections import deque

KEEP = 20
NOBODY, PAUSED = "-", "H"  # next to the turns' kinds: A agent, P person, S script


class Trail:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.since = clock()
        self.lock = threading.Lock()
        self.presses: deque = deque(maxlen=KEEP)
        self.changes: deque = deque(maxlen=KEEP)
        self.holder: tuple | None = None  # (kind, name) as last told; the name stays in memory
        self.looked = 0.0  # when the Amiga last told who has control

    # ---- the mouse

    def press(self) -> dict:
        """A button press goes out now. Settle it with confirm() or drop()."""
        entry = {"at": self.clock(), "confirmed": False}
        with self.lock:
            self.presses.append(entry)
        return entry

    def confirm(self, entry: dict, now: bool = False) -> None:
        """amigentd took it. now: the answer came at once, so the press was just then,
        also when the person at the Amiga made it wait first."""
        with self.lock:
            entry["confirmed"] = True
            if now:
                entry["at"] = self.clock()

    def drop(self, entry: dict) -> None:
        """amigentd refused it: that click never happened on the Amiga."""
        with self.lock:
            self.presses = deque((p for p in self.presses if p is not entry), maxlen=KEEP)

    # ---- who has control

    def control(self, report) -> None:
        """An answer to HANDS (turns.Report), whoever asked."""
        now = self.clock()
        turn = report.turn
        holder = (PAUSED, "") if report.hands_off else (turn.kind, turn.name) if turn else (NOBODY, "")
        with self.lock:
            if holder != self.holder:
                begun = now - turn.held_for if turn and not report.hands_off else 0.0
                if self.holder is not None or begun:
                    # held_for dates a turn; everything else lies between two answers
                    at = min(now, max(begun, self.looked)) if begun else now
                    self.changes.append({"at": at, "after": at if begun else self.looked,
                                         "from": self.holder[0] if self.holder else "", "to": holder[0]})
                self.holder = holder
            self.looked = now

    def snapshot(self) -> dict:
        """For info.json: the last confirmed click, a later one without an answer, the changes."""
        with self.lock:
            clicks = [dict(p) for p in self.presses]
            changes = [dict(c) for c in self.changes]
            looked = self.looked
        last = [c for c in clicks if c["confirmed"]][-1:]
        if clicks and not clicks[-1]["confirmed"]:
            last.append(clicks[-1])
        return {"since": self.since, "clicks": last, "control": changes, "control_known": looked > 0}


_trails: dict[str, Trail] = {}
_lock = threading.Lock()


def of(host) -> Trail:
    with _lock:
        return _trails.setdefault(str(host), Trail())
