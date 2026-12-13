"""Turns: several AI agents, a remote desktop and the person at the Amiga share one Amiga.

amigentd 1.8.0 (protocol 7) keeps the turns; see docs/PROTOCOL.md, "turns". This
side names each connection, reads the answers and words the refusals for an
agent. Looking never needs a turn: pictures, screen text, reading files and the
task list go on for everybody. Mouse, keys, commands and writing files ask.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from .errors import AmigaError

HANDS = 58
HANDS_PROTOCOL = 7
ASK, NAME, TAKE, GIVE, LEAVE, HANDS_OFF, HANDS_ON = 0, 1, 2, 3, 4, 5, 6
WAIT, OVER = 1, 2  # HANDS flags: wait in line, take over from a lower priority
REFUSED = 3  # the status of "not your turn"
INPUT_PERSON = 1  # h of an input command: a person at the remote desktop did it
AGENT, PERSON, SCRIPT = "A", "P", "S"
NAME_MAX = 40
WHY_MAX = 60
PERSON_PATIENCE = 30.0  # seconds a request waits for the person at the Amiga to let go
KIND_WORDS = {"A": "agent", "P": "person", "S": "script on the Amiga", "-": "unnamed"}

_name = ""
_kind = AGENT
_local = threading.local()


def sleep(seconds: float) -> None:
    """Wait for a turn or for the person. A caller that holds a lock on this PC
    lets it go meanwhile (see letting_go), so other agents can look and the
    remote desktop keeps its picture."""
    hook = getattr(_local, "sleep", None)
    (hook or time.sleep)(seconds)


@contextmanager
def letting_go(release, acquire):
    """While waiting inside the with-block, release() before and acquire() after each sleep."""
    old = getattr(_local, "sleep", None)

    def pause(seconds: float) -> None:
        release()
        try:
            time.sleep(seconds)
        finally:
            acquire()

    _local.sleep = pause
    try:
        yield
    finally:
        _local.sleep = old


def set_identity(name: str = "", kind: str = AGENT) -> None:
    """How this process names its connections. The remote desktop is a person."""
    global _name, _kind
    _name, _kind = name, kind


def identity() -> tuple[str, str]:
    """(name, kind) for HANDS. AMIGENT_NAME wins; else the program, the PC and a number
    of this process, so two agents on one PC are two names."""
    name = os.environ.get("AMIGENT_NAME", "").strip() or _name
    if not name:
        what = "Remote desktop" if _kind == PERSON else "AI agent"
        name = f"{what} on {socket.gethostname().split('.')[0]} ({os.getpid()})"
    clean = " ".join(name.replace("\t", " ").split())
    return clean[:NAME_MAX], _kind


def payload(why: str = "", person: bool = False) -> bytes:
    """name, kind and why for HANDS; person names a remote desktop's own connection."""
    name, kind = identity()
    if person and kind != PERSON:
        kind = PERSON
        if not os.environ.get("AMIGENT_NAME", "").strip():
            name = f"Remote desktop on {socket.gethostname().split('.')[0]}"[:NAME_MAX]
    why = " ".join(why.replace("\t", " ").split())[:WHY_MAX]
    return f"{name}\t{kind}\t{why}".encode("latin-1", "replace")


class TurnRefused(AmigaError):
    """amigentd said it is not this connection's turn (status 3)."""

    @property
    def reason(self) -> str:
        """person, handsoff, busy or taken: the first word of amigentd's text."""
        text = str(self)
        return text.split(":", 1)[0] if ":" in text.split(" ", 1)[0] else "busy"

    def passing(self) -> bool:
        """A refusal that goes away by itself: the person was busy a moment ago."""
        return self.reason == "person" or bool(getattr(self, "transient", False))

    def wait_hint(self) -> float:
        """For "person": the seconds amigentd named, else 0."""
        words = str(self).split()
        for i, word in enumerate(words[:-1]):
            if words[i + 1].rstrip(".") == "s" and word.isdigit():
                return float(word)
        return 0.0


def explain(err: TurnRefused) -> str:
    """amigentd's text plus what an agent should do about it."""
    text = str(err)
    if err.reason == "handsoff":
        return text + ". Wait; amiga_turn(action='status') tells when the agents may go on."
    if err.reason == "person":
        return text + ". The person comes first: wait a moment, then try again."
    if err.reason == "taken":
        return text + ". Check who has control with amiga_turn(action='status') before continuing."
    return text + ". amiga_turn(action='take', wait=True) waits in line for the turn."


@dataclass
class Turn:
    name: str
    kind: str
    priority: int
    seconds_left: int
    held_for: int
    why: str


@dataclass
class Report:
    """The answer to every HANDS."""
    you: str = ""
    state: str = "free"  # turn, line, free or busy
    place: int = 0
    message: str = ""
    turn: Turn | None = None
    line: list[dict] = field(default_factory=list)
    hands_off: bool = False
    person_seconds: int = -1  # since the last own input of a person, -1 never
    presence: int = 0
    hands_key: str = ""

    def lines(self) -> list[str]:
        out = []
        if self.hands_off:
            key = f" ({self.hands_key} on the Amiga)" if self.hands_key else ""
            out.append(f"Hands off: the person at the Amiga asked the agents to wait{key}.")
        if self.turn:
            t = self.turn
            why = f": {t.why}" if t.why else ""
            mine = " (you)" if t.name == self.you else ""
            out.append(f"Turn: {t.name}{mine}, {KIND_WORDS.get(t.kind, t.kind)}, priority {t.priority}, "
                       f"{t.seconds_left} s left, held {t.held_for} s{why}")
        else:
            out.append("Nobody has a turn: whoever is first may act.")
        for entry in sorted(self.line, key=lambda e: e["place"]):
            out.append(f"In line #{entry['place']}: {entry['name']} ({KIND_WORDS.get(entry['kind'], entry['kind'])}, "
                       f"priority {entry['priority']}, waiting {entry['waiting']} s)")
        if 0 <= self.person_seconds < max(self.presence, 1) * 3:
            out.append(f"Someone used the Amiga's mouse or keyboard {self.person_seconds} s ago; "
                       f"agents wait {self.presence} s after that.")
        state = {"turn": "You have the turn.", "line": f"You are #{self.place} in line.",
                 "free": "You may act.", "busy": "You may not act now."}.get(self.state, self.state)
        out.append(f"You are {self.you}: {state}" + (f" {self.message}" if self.message else ""))
        return out


def parse(lines: list[str]) -> Report:
    r = Report()
    for line in lines:
        f = line.split("\t")
        if f[0] == "you" and len(f) >= 5:
            r.you, r.state, r.place, r.message = f[1], f[2], int(f[3] or 0), f[4]
        elif f[0] == "turn" and len(f) >= 7:
            r.turn = Turn(f[1], f[2], int(f[3]), int(f[4]), int(f[5]), f[6])
        elif f[0] == "line" and len(f) >= 6:
            r.line.append({"place": int(f[1]), "name": f[2], "kind": f[3], "priority": int(f[4]),
                           "waiting": int(f[5])})
        elif f[0] == "handsoff" and len(f) >= 2:
            r.hands_off = f[1] == "1"
        elif f[0] == "person" and len(f) >= 3:
            r.person_seconds, r.presence = int(f[1]), int(f[2])
        elif f[0] == "handskey" and len(f) >= 2:
            r.hands_key = f[1]
    return r


def take(channel, seconds: int = 0, priority: int = 50, why: str = "", wait: bool = False,
         take_over: bool = False, timeout: float = 600.0, poll: float = 2.0) -> Report:
    """Take a turn. With wait, stand in line and keep asking until it comes or timeout runs out."""
    flags = (WAIT if wait else 0) | (OVER if take_over else 0)
    end = time.monotonic() + timeout
    while True:
        report = channel.hands(TAKE, priority=priority, seconds=seconds, flags=flags, why=why)
        if report.state == "turn" or not wait or time.monotonic() >= end:
            if wait and report.state != "turn":
                channel.hands(LEAVE)
            return report
        sleep(poll)


def patient(call, patience: float = PERSON_PATIENCE):
    """Run call(); while the person at the Amiga is busy with it, wait and try again."""
    end = time.monotonic() + patience
    while True:
        try:
            return call()
        except TurnRefused as e:
            if not e.passing() or time.monotonic() >= end:
                raise
            sleep(min(max(e.wait_hint(), 1.0), 5.0, max(end - time.monotonic(), 0.1)))
