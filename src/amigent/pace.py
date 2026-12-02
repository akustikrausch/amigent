"""Speed limits for copies (#80): the PC paces the wire, the Amiga does nothing extra.

A limit is "full", "polite", a rate in KB/s ("50") or a share of the measured
line ("25%"). It counts what goes over the wire, after packing. The PC sends
its bytes in small pieces and waits between them; for copies from the Amiga
it reads its socket in pieces, so TCP makes amigentd wait. Pauses fall between
requests only: amigentd gives up on a request whose bytes stop for 30 s.

"polite" takes the whole line while nobody needs it. It drops to a quarter of
the line while the screen is in use (the remote desktop shows a changing
picture or someone types, or the agent asks for the screen), and halves that
again each second the answers of the remote desktop stay slow. It speeds up
again a few seconds after the last reason went away.

Every running copy writes a small file into the config folder, so the remote
desktop sees it and can change its limit or pause it, also from another
process. The remote desktop in turn writes when its screen is in use.

AMIGENT_SPEED, or "speed" for an Amiga in amigas.json, sets the limit by hand.
Otherwise copies on lines slower than SLOW_LINE are polite, faster ones full.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths, roster

SLOW_LINE = 2000.0  # KB/s; slower lines get "polite" unless told otherwise
POLITE_SHARE = 0.25  # of the line while the screen is in use
FLOOR_SHARE = 0.05  # polite never goes below this share
RAMP = 1.5  # polite grows by this per second once nothing needs the line
QUIET_AFTER = 3.0  # seconds without a reason to give way before polite speeds up
SCREEN_FRESH = 3.0  # seconds an agent's screen request counts as "in use"
BEAT_FRESH = 5.0  # seconds a remote desktop's note stays valid
TRANSFER_FRESH = 10.0  # seconds after which a copy that stopped reporting is gone
SLOW_FACTOR = 2.0  # an answer this many times slower than usual is slow ...
SLOW_MARGIN = 150.0  # ... and at least this many ms slower
MIN_RATE = 2048.0  # bytes/s: slower would let amigentd's 30 s I/O timeout bite
PIECE = 4096  # paced bytes go in pieces this large
REPORT_EVERY = 0.5  # seconds between reports and looks at the controls
SMALL_COPY = 256 << 10  # agent copies smaller than this are not paced


@dataclass(frozen=True)
class Limit:
    kind: str  # full, polite, kbs, share
    value: float = 0.0

    def text(self) -> str:
        if self.kind == "kbs":
            return f"{self.value:g} KB/s"
        if self.kind == "share":
            return f"{self.value * 100:g}%"
        return self.kind


FULL = Limit("full")
POLITE = Limit("polite")


def parse(text: str | None) -> Limit:
    """'full', 'polite', '50' or '50 KB/s', '25%'."""
    raw = (text or "").strip().lower()
    if raw in ("full", "fast", "off", "none", "max"):
        return FULL
    if raw == "polite":
        return POLITE
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*%", raw):
        share = float(m[1]) / 100
        if not 0 < share <= 1:
            raise ValueError("a share of the line is between 1% and 100%")
        return Limit("share", share)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:kb/s|kbs|k)?", raw):
        kbs = float(m[1])
        if kbs < MIN_RATE / 1024:
            raise ValueError(f"the lowest limit is {MIN_RATE / 1024:g} KB/s")
        return Limit("kbs", kbs)
    raise ValueError("speed is full, polite, a number of KB/s such as 50, or a share such as 25%")


def configured(host: str) -> Limit | None:
    """AMIGENT_SPEED, else "speed" of this Amiga in amigas.json, else None."""
    raw = os.environ.get("AMIGENT_SPEED", "")
    if not raw:
        try:
            entry = roster.find(host)
        except roster.RegistryError:
            entry = None
        raw = str((entry or {}).get("speed") or "")
    if not raw:
        return None
    try:
        return parse(raw)
    except ValueError:
        return None


def default(host: str, line_kbs: float) -> Limit:
    """What a copy gets when the caller says nothing."""
    return configured(host) or (POLITE if line_kbs < SLOW_LINE else FULL)


class Clock:
    """Time for the pacer; tests hand in one that does not really sleep."""

    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)

    def wall(self) -> float:
        return time.time()


# who else needs the line

class Signals:
    """Reasons for a polite copy to give way, per Amiga."""

    def __init__(self):
        self._screen: dict[str, float] = {}  # host -> wall time of the last screen request
        self._base: dict[str, float] = {}  # host -> usual answer time in ms
        self._lock = threading.Lock()

    def note_screen(self, host: str, at: float | None = None) -> None:
        with self._lock:
            self._screen[roster_key(host)] = time.time() if at is None else at

    def reason(self, key: str, board: "Board", wall: float) -> str | None:
        """'slow', 'screen' or None; key as roster_key gives it."""
        with self._lock:
            screen = wall - self._screen.get(key, -1e9) < SCREEN_FRESH
        beat = board.beat(key, wall)
        if beat and beat.get("rtt"):
            rtt = float(beat["rtt"])
            with self._lock:
                base = self._base.get(key)
                # the usual answer time: the lowest seen, creeping up slowly
                base = rtt if base is None else min(rtt, base * 1.01 + 0.5)
                self._base[key] = base
            if rtt > max(base * SLOW_FACTOR, base + SLOW_MARGIN):
                return "slow"
        if screen or (beat and beat.get("active")):
            return "screen"
        return None


def roster_key(host: str) -> str:
    try:
        return roster.identity(host)
    except Exception:  # noqa: BLE001 - a broken registry must not stop a copy
        return str(host)


signals = Signals()


def note_screen(host: str) -> None:
    """The agent asked for the screen: polite copies give way for a moment."""
    signals.note_screen(host)


# what runs, for the remote desktop

class Board:
    """Files in the config folder: running copies, their controls, screen notes."""

    def __init__(self, folder: Path | None = None):
        self._folder = folder
        self._cache: dict[str, tuple[float, dict | None]] = {}

    @property
    def folder(self) -> Path:
        return self._folder or paths.FOLDER / "transfers"

    def _write(self, name: str, data: dict) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            part = self.folder / f"{name}.{os.getpid()}.part"
            part.write_text(json.dumps(data))
            os.replace(part, self.folder / name)
        except OSError:
            pass  # the remote desktop just doesn't see it

    def _read(self, name: str) -> dict | None:
        try:
            value = json.loads((self.folder / name).read_text())
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None

    def _drop(self, name: str) -> None:
        try:
            (self.folder / name).unlink()
        except OSError:
            pass

    # copies

    def publish(self, state: dict) -> None:
        self._write(f"copy-{state['id']}.json", state)

    def remove(self, ident: str) -> None:
        self._drop(f"copy-{ident}.json")
        self._drop(f"control-{ident}.json")

    def transfers(self, host: str, wall: float | None = None) -> list[dict]:
        wall = time.time() if wall is None else wall
        key = roster_key(host)
        out = []
        try:
            names = sorted(p.name for p in self.folder.glob("copy-*.json"))
        except OSError:
            return []
        for name in names:
            state = self._read(name)
            if not state or state.get("host") != key:
                continue
            if wall - float(state.get("at", 0)) > TRANSFER_FRESH:
                self._drop(name)  # its process is gone
                continue
            out.append(state)
        return out

    def control(self, ident: str, limit: str | None = None, paused: bool | None = None) -> dict:
        """Change a running copy: raises ValueError for a limit that is none."""
        if not re.fullmatch(r"[0-9a-f]{8}", ident or ""):
            raise ValueError("no such copy")
        now = self._read(f"control-{ident}.json") or {}
        if limit is not None:
            now["limit"] = parse(limit).text()
        if paused is not None:
            now["paused"] = bool(paused)
        self._write(f"control-{ident}.json", now)
        return now

    def controls(self, ident: str) -> dict:
        return self._read(f"control-{ident}.json") or {}

    # the screen

    def note(self, host: str, active: bool, rtt: float = 0.0, wall: float | None = None) -> None:
        """The remote desktop: is its screen in use, how long do answers take (ms)."""
        key = roster_key(host)
        name = f"screen-{paths.safe(key)}.json"
        note = {"host": key, "active": bool(active), "rtt": round(rtt, 1),
                "at": time.time() if wall is None else wall}
        self._write(name, note)
        self._cache.pop(name, None)  # this process reads its own note at once

    def beat(self, key: str, wall: float) -> dict | None:
        """The remote desktop's last note when it is fresh; read at most twice a second.
        key as roster_key gives it: this runs for every piece of a copy."""
        name = f"screen-{paths.safe(key)}.json"
        seen = self._cache.get(name)
        if seen and wall - seen[0] < REPORT_EVERY:
            note = seen[1]
        else:
            note = self._read(name)
            self._cache[name] = (wall, note)
        if note and wall - float(note.get("at", 0)) < BEAT_FRESH:
            return note
        return None


board = Board()


# the pacer

class Pacer:
    """Paces one copy's wire bytes; reports it and follows the remote desktop's controls."""

    def __init__(self, host: str, limit: Limit, line, *, label: str = "", direction: str = "put",
                 total: int = 0, files: int = 0, clock: Clock | None = None,
                 board_: Board | None = None, signals_: Signals | None = None, pausable: bool = True):
        self.id = secrets.token_hex(4)
        self.host = roster_key(host)
        self.limit = limit
        self._line = line if callable(line) else (lambda: line)
        self.label = label
        self.direction = direction
        self.total = total
        self.files = files
        self.files_done = 0
        self.done = 0  # payload bytes finished
        self.wire = 0  # bytes on the wire so far
        self.paused = False
        self.pausable = pausable  # False: one request only, which a pause cannot split
        self.clock = clock or Clock()
        self.board = board_ or board
        self.signals = signals_ or signals
        self.reason: str | None = None
        self._next = self.clock.now()  # when the next byte may go
        self._polite: float | None = None  # bytes/s while giving way; None: the whole line
        self._quiet_since: float | None = None
        self._grown = self._cut = -1e9
        self._looked = -1e9
        self._seen_control: dict = {}
        self._window: list[tuple[float, int]] = []  # (time, wire bytes) for the shown rate
        self.state = "running"

    # the rate

    def line(self) -> float:
        """The measured line in bytes/s."""
        return max(float(self._line() or 0) * 1024, MIN_RATE)

    def rate(self, now: float | None = None) -> float | None:
        """Bytes/s this copy may use now, None for no limit."""
        now = self.clock.now() if now is None else now
        kind = self.limit.kind
        if kind == "full":
            return None
        if kind == "kbs":
            return max(self.limit.value * 1024, MIN_RATE)
        if kind == "share":
            return max(self.limit.value * self.line(), MIN_RATE)
        return self._polite_rate(now)

    def _polite_rate(self, now: float) -> float | None:
        line = self.line()
        self.reason = self.signals.reason(self.host, self.board, self.clock.wall())
        if self.reason:
            self._quiet_since = None
            if self._polite is None or self._polite > POLITE_SHARE * line:
                self._polite, self._cut = POLITE_SHARE * line, now
            elif self.reason == "slow" and now - self._cut >= 1.0:
                self._polite, self._cut = max(FLOOR_SHARE * line, self._polite / 2), now
        elif self._polite is not None:
            if self._quiet_since is None:
                self._quiet_since = self._grown = now
            elif now - self._quiet_since >= QUIET_AFTER:
                self._polite *= RAMP ** max(0.0, now - max(self._grown, self._quiet_since + QUIET_AFTER))
                self._grown = now
                if self._polite >= line:
                    self._polite = None
        return None if self._polite is None else max(self._polite, MIN_RATE)

    # the wire

    def take(self, n: int) -> None:
        """n bytes go out or came in: wait as long as the limit wants."""
        if n <= 0:
            return
        now = self.clock.now()
        self.wire += n
        self._window.append((now, self.wire))
        self._look(now)
        rate = self.rate(now)
        if rate is None:
            self._next = now
            return
        self._next = max(self._next, now) + n / rate
        wait = self._next - now
        if wait > 0:
            self.clock.sleep(wait)

    def gate(self) -> None:
        """Between requests: wait here while paused."""
        self._look(self.clock.now(), force=True)
        while self.paused:
            self.clock.sleep(REPORT_EVERY)
            self._look(self.clock.now(), force=True)
        self._next = max(self._next, self.clock.now())  # no credit from the pause

    def advance(self, nbytes: int, nfiles: int = 0) -> None:
        """Payload finished: for the progress shown."""
        self.done += nbytes
        self.files_done += nfiles
        self._look(self.clock.now())

    def _look(self, now: float, force: bool = False) -> None:
        if not force and now - self._looked < REPORT_EVERY:
            return
        self._looked = now
        control = self.board.controls(self.id)
        if control != self._seen_control:
            self._seen_control = control
            if "limit" in control:
                try:
                    self.limit = parse(control["limit"])
                    self._polite = None
                except ValueError:
                    pass
            if "paused" in control and self.pausable:
                self.paused = bool(control["paused"])
        self.board.publish(self.describe(now))

    def kbs(self, now: float | None = None) -> float:
        """Wire KB/s over the last two seconds."""
        now = self.clock.now() if now is None else now
        self._window = [w for w in self._window if now - w[0] <= 2.0] or self._window[-1:]
        if len(self._window) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self._window[0], self._window[-1]
        return (b1 - b0) / 1024 / max(t1 - t0, 0.25)

    def describe(self, now: float | None = None) -> dict:
        rate = None if self.paused else self.rate(now)
        return {"id": self.id, "host": self.host, "label": self.label, "direction": self.direction,
                "total": self.total, "done": self.done, "files": self.files,
                "files_done": self.files_done, "wire": self.wire,
                "kbs": round(0.0 if self.paused else self.kbs(now), 1),
                "limit": self.limit.text(), "allowed_kbs": None if rate is None else round(rate / 1024, 1),
                "reason": self.reason, "paused": self.paused, "pausable": self.pausable,
                "state": self.state,
                "pid": os.getpid(), "at": self.clock.wall()}

    def finish(self) -> None:
        self.state = "done"
        self.board.remove(self.id)


def summary(pacer: Pacer | None) -> str:
    """A few words for the end of a copy's message."""
    if pacer is None or pacer.limit.kind == "full":
        return ""
    return f"speed {pacer.limit.text()}"
