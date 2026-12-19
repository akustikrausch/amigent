"""The viewer's screen loop: input goes out at once, tiles come in as they trickle.

amigentd answers strictly in order, one command after the other. So the PC
keeps the line full instead of asking and waiting: commands go out back to
back on one Pipeline, input is written the moment it arrives, and frames are
asked for in pieces small enough that input never queues behind a fat one on
the Amiga either. Right after input the pieces around the pointer and the text
cursor go first; the rest of the screen follows when it is due.

How soon that is follows what the line and the Amiga can do, measured as it
runs (Planner.quick). Over a thin line or from a slow machine the screen is
swept twice a second while someone works. On a LAN the next sweep starts about
when the last one is through, regions that keep changing are looked at in
between, and a window that opens elsewhere is kept back for the moment it takes
to have all of it.

An amigentd of protocol 8 can hold a frame until something changes (FRAME_WAIT).
Then one such frame over the whole screen takes the place of the sweeps and the
pauses: the picture comes the moment the Amiga sees a change. Anything sent ends
the wait, so input is never late, and the next one goes out with the answer.
Over a thin line it covers the whole screen only while that brings little;
otherwise a fat answer would hold up what the next key shows.
"""

from __future__ import annotations

import socket
import threading
import time
from collections import Counter, deque

from .amigentd import (CMD_BUTTON, CMD_CHAR, CMD_MOVE, CMD_MOVE_REL, CMD_RAWKEY, CMD_SCREEN_FRONT,
                       FULL_COLOUR_PROTOCOL, PAUSE_PROTOCOL, QUALIFIERS, RAWKEYS, Pipeline)
from .planar import Chunky

TILE = 64
REPEAT = 0x0200  # IEQUALIFIER_REPEAT
WHEEL_UP, WHEEL_DOWN = 0x7A, 0x7B  # NewMouse convention
ACTIVE = 2.0  # seconds after input that count as "someone is driving"
PAUSE_LOOK = 5.0  # s: while the Amiga pauses its screen, an INFO this often sees it end early
SWEEP_ACTIVE = 0.5  # thin line or slow Amiga: full screen at most this often while driving
FOLLOW_UP = 0.3  # a second look at the focus, for programs that take their time
QUICK_LINK = 150_000  # bytes/s from which a whole screen comes soon enough to ask all the time
LIGHT_LINK = 250_000  # from here on changes come packed lightly: the Amiga's time counts for more
LEAN_TILE, PACK_TIME = 400, 0.003  # tiles smaller and quicker than this (bytes, s) kept the Amiga busy, not the line
QUICK_LOOK = 0.0015  # s to look at a tile: an Amiga slower than this keeps the gentle pace
QUICK_DUTY = 0.7  # share of the Amiga's time sweeps may take while someone drives a quick one
QUICK_FOLLOW_UP = 0.05  # FOLLOW_UP there, and the pointer's neighbourhood at most this often
LOOK_PIECE = 0.02  # s a look may take in one go there: input waits behind it
MOVE_EVERY = 0.04, 0.08  # on a quick Amiga, on a slow one: s between pointer moves while a frame waits: each one interrupts its look
HOT_KEEP = 0.6  # s a tile that changed is looked at again and again, between the sweeps
HOT_EVERY = 0.05, 0.1  # s between those looks, while someone drives and otherwise
HOT_DUTY = 0.2  # and their share of the Amiga's time
HOT_BOXES = 3
NEWS_AFTER = 0.5  # a tile still for this long that changes is the start of something: a window
NEWS_REACH = 2  # so the tiles this far around it are looked at next, until nothing new turns up
NEWS_LOOK = 0.04  # s such a look may take
NEWS_HOLD = 0.2  # s the first part waits at most for the rest
HOLD = 0.5, 2.0  # s a waiting frame may keep the screen's lock, while idle and while driving
LET_GO = 0.06  # the lock is free this long then: others knock every 50 ms on Windows
EMPTY_FRAME = 12  # bytes of a frame with no tiles; a palette makes it longer
INFO_EVERY = 1.0  # s between questions for the front screen and a pause, with waiting frames
IDLE_STEPS = (0.1, 0.15, 0.25, 0.35, 0.45)  # pause after quiet sweeps; under amigentd's 0.5 s read-ahead
DOZE_AFTER, DOZE = 15.0, 1.0  # nobody touched anything for long: let the Amiga breathe
DUTY = 0.5, 0.25  # share of the Amiga's time a sweep may take while awake, while dozing
FOCUS_KEEP = 10.0  # a tile that answered a key stays interesting this long
FOCUS_HALF_LIFE = 2.0  # seconds: old answers count half, the cursor moves on
SHARED_GRACE = 20.0  # s the screen may stay taken by another client before we say offline
FOCUS_BOXES = 2
ANIMATED_KEEP = 30.0  # a tile that moved by itself is suspect this long after its last move
ANIMATED_EVERY = 1.0  # while someone drives, the screen's own demo gets the leftovers
QUIET_HANDS = 3.0  # a change this long after any input is nobody's doing
BUDGET = 0.25  # seconds of wire a piece of screen may cost while someone drives
SLOW_BUS_PIECE = 48  # tiles a request may cover on a Zorro II card: each read crosses the bus
SLOW_BUS_DUTY = 0.25, 0.1  # DUTY there: a quiet look costs the Amiga a full read of the card
LOOKS_IN_FLIGHT = 0.12  # s the Amiga may have to look for all of them, and the round trip on top
WAIT_ALONE = 0.6  # s of wire a whole chipset screen may take for that
WAITS_IN_FLIGHT = 3  # the last one waits, those before were ended by input behind them
FRAMES_IN_FLIGHT = 2  # always allowed, however big they may be
MAX_FRAMES_IN_FLIGHT = 16  # cheap ones fill the round trip up to here
INPUTS_IN_FLIGHT = 64  # a long paste must not bury the frames behind it
FAST_LINK = 400_000  # bytes/s: full colour costs no wait on a line this fast, so "auto" stays exact


# ---------------------------------------------------------------- input

class InputQueue:
    """Input from the pages, squeezed for a thin wire.

    The newest pointer position wins, relative moves and wheel clicks add up,
    and a held key never piles up repeats: one queued press is plenty, and
    letting go throws the queued repeats away. No runaway cursor after the key
    is up, the copper list stays short.
    """

    def __init__(self):
        self._ops: deque = deque()
        self._lock = threading.Lock()

    def put(self, op: dict) -> None:
        kind = op.get("t")
        with self._lock:
            last = self._ops[-1] if self._ops else {}
            if kind == "move" and last.get("t") == "move":
                self._ops[-1] = op
            elif kind == "rel" and last.get("t") == "rel":
                last["dx"] = int(last["dx"]) + int(op.get("dx", 0))
                last["dy"] = int(last["dy"]) + int(op.get("dy", 0))
            elif kind == "wheel" and last.get("t") == "wheel" and (int(last["dy"]) < 0) == (int(op.get("dy", 0)) < 0):
                last["dy"] = int(last["dy"]) + int(op.get("dy", 0))
            elif op.get("repeat") and any(press_of(o) == press_of(op) for o in self._ops):
                pass  # still one waiting: the Amiga hasn't even seen that one
            else:
                if kind == "key" and not op.get("down"):
                    self._ops = deque(o for o in self._ops
                                      if not (o.get("repeat") and press_of(o) == ("key", op.get("code"))))
                self._ops.append(op)

    def take(self, hold_moves: bool = False) -> list[dict]:
        """Everything queued, in order; stops at a move while one is still on its way."""
        out = []
        with self._lock:
            while self._ops:
                if hold_moves and self._ops[0].get("t") in ("move", "rel"):
                    break
                op = self._ops.popleft()
                out.append(op)
                hold_moves = hold_moves or op.get("t") in ("move", "rel")
        return out

    def __len__(self) -> int:
        return len(self._ops)

    def only_moves(self) -> bool:
        """Nothing but pointer moves queued: a click or a key behind one must not wait."""
        with self._lock:
            return all(op.get("t") in ("move", "rel") for op in self._ops)


def press_of(op: dict):
    """What a key press presses, so repeats of it can be told apart; None for anything else."""
    kind = op.get("t")
    if kind == "key" and op.get("down"):
        return ("key", op.get("code"))
    if kind == "char":
        return ("char", op.get("c"))
    return None


def commands(op: dict, width: int, height: int) -> list[tuple]:
    """amigentd commands for one op from the page, as (cmd, arg, x, y); 'info' asks the size."""
    kind = op.get("t")
    if kind == "move":
        return [(CMD_MOVE, 0, max(0, min(int(op["x"]), width - 1)), max(0, min(int(op["y"]), height - 1)))]
    if kind == "buttons":
        return [(CMD_BUTTON, int(op["mask"]) & 7, 0, 0)]
    if kind == "key":
        q = int(op.get("q", 0)) | (REPEAT if op.get("repeat") else 0)
        return [(CMD_RAWKEY, int(bool(op["down"])), int(op["code"]) & 0x7F, q & 0xFFFF)]
    if kind == "char":
        c = str(op["c"])[:1]
        return [(CMD_CHAR, 0, ord(c), int(op.get("q", 0)) & 0xFFFF)] if c and ord(c) < 256 else []
    if kind == "text":
        out = []
        for ch in str(op["s"])[:20000].replace("\r\n", "\n"):
            if ch == "\n":
                out += [(CMD_RAWKEY, 1, RAWKEYS["return"], 0), (CMD_RAWKEY, 0, RAWKEYS["return"], 0)]
            elif ord(ch) < 256:
                out.append((CMD_CHAR, 0, ord(ch), 0))
        return out
    if kind == "combo":
        *mods, key = str(op["k"]).lower().split("+")
        q = 0
        for mod in mods:
            q |= QUALIFIERS[mod]
        if key in RAWKEYS:
            return [(CMD_RAWKEY, 1, RAWKEYS[key], q), (CMD_RAWKEY, 0, RAWKEYS[key], q)]
        return [(CMD_CHAR, 0, ord(key), q)] if len(key) == 1 and ord(key) < 256 else []
    if kind == "rel":
        dx = max(-32768, min(32767, int(op["dx"])))
        dy = max(-32768, min(32767, int(op["dy"])))
        return [(CMD_MOVE_REL, 0, dx & 0xFFFF, dy & 0xFFFF)]
    if kind == "screen":
        handle = int(op["handle"])
        return [(CMD_SCREEN_FRONT, 0, handle >> 16 & 0xFFFF, handle & 0xFFFF), "info"]
    if kind == "wheel":
        code = WHEEL_UP if int(op["dy"]) < 0 else WHEEL_DOWN
        return [(CMD_RAWKEY, d, code, 0) for _ in range(min(abs(int(op["dy"])), 5)) for d in (1, 0)]
    return []


# ---------------------------------------------------------------- where to look

def chunks(width: int, height: int, max_tiles: int, rows=None) -> list[tuple]:
    """The screen as (x, y, w, h) pieces of at most max_tiles tiles, top to bottom.

    rows limits it to those tile rows; a piece never spans a row left out.
    """
    cols, nrows = -(-width // TILE), -(-height // TILE)
    wanted = [ty for ty in range(nrows) if rows is None or ty in rows]
    out = []
    if cols >= max_tiles:
        for ty in wanted:
            for tx in range(0, cols, max_tiles):
                out.append((tx * TILE, ty * TILE, min(max_tiles * TILE, width - tx * TILE),
                            min(TILE, height - ty * TILE)))
        return out
    per = max(1, max_tiles // cols)
    run: list = []
    for ty in wanted + [None]:
        if run and (ty is None or ty != run[-1] + 1 or len(run) == per):
            out.append((0, run[0] * TILE, width, min(len(run) * TILE, height - run[0] * TILE)))
            run = []
        if ty is not None:
            run.append(ty)
    return out


def _box(width, height, tx0, ty0, tx1, ty1) -> tuple:
    """Tiles tx0..tx1, ty0..ty1 clipped to the screen, as pixels."""
    cols, rows = -(-width // TILE), -(-height // TILE)
    tx0, ty0 = max(0, tx0), max(0, ty0)
    tx1, ty1 = min(cols - 1, tx1), min(rows - 1, ty1)
    return (tx0 * TILE, ty0 * TILE, (tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE)


def _inside(a, b) -> bool:
    """Is box a within box b?"""
    return b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] and a[1] + a[3] <= b[1] + b[3]


def _boxes(tiles, width: int, height: int) -> list[tuple]:
    """Tiles (by origin) as boxes in pixels, one around each group that hangs together."""
    left, out = set(tiles), []
    while left:
        todo = [left.pop()]
        group = list(todo)
        while todo:
            x, y = todo.pop()
            near = [t for t in ((x + dx, y + dy) for dx in (-TILE, 0, TILE) for dy in (-TILE, 0, TILE)) if t in left]
            left.difference_update(near)
            todo += near
            group += near
        xs, ys = [x // TILE for x, _ in group], [y // TILE for _, y in group]
        out.append(_box(width, height, min(xs), min(ys), max(xs), max(ys)))
    return out


def _count(box) -> int:
    """Tiles in a box of pixels."""
    return -(-box[2] // TILE) * -(-box[3] // TILE)


class Planner:
    """Decides which bit of screen to ask for next.

    Remembers where the action is: the pointer, and the tiles that changed
    right after a key (the text cursor, wherever the program keeps it).
    """

    def __init__(self):
        self.pointer = (0, 0)
        self.last_input = 0.0
        self.last_key = 0.0
        self.last_act = -1e9  # the last input other than a pointer move
        self.focus: dict = {}  # (x, y) of a tile -> (score, when it last answered a key)
        self.animated: dict = {}  # tiles that change on their own: clocks, logs, demos
        self.seen: dict = {}  # tile -> when it last came in changed
        self.again: dict = {}  # tile -> changes since the first one after a key; looking often finds an echo in parts
        self.keys: deque = deque(maxlen=64)  # when keys went out
        self.animated_polled = 0.0
        self.avg_tile = 800.0  # bytes per tile on the wire, smoothed
        self.raw_tile = 0  # bytes of a tile that won't pack, on a graphics card's 256 colour screen
        self.rate = 20000.0  # bytes per second the wire managed, smoothed
        self.look = 0.0005  # seconds the Amiga needs to look at one tile, smoothed
        self.moved: dict = {}  # tile -> when it last changed, the first picture left out
        self._trust = 0.5  # weight of the next measurement: the first one counts for more than a guess
        self._looks = [0, 0.0]  # tiles looked at and the seconds that took
        self._chain = [0, 0.0, 0]  # bytes, seconds and tiles of frames behind each other, see note_service
        self.slow_bus = False  # the screen sits on a Zorro II graphics card (graphics.Info.slow_bus)

    def note_input(self, op: dict, now: float) -> None:
        self.last_input = now
        kind = op.get("t")
        if kind not in ("move", "rel"):
            self.last_act = now  # a key, a click, a wheel: something the person waits to see
        if kind == "move":
            self.pointer = (int(op.get("x", 0)), int(op.get("y", 0)))
        elif kind in ("key", "char", "text", "combo"):
            self.last_key = now
            self.keys.append(now)

    def _key_between(self, start: float, end: float) -> bool:
        return any(start < k <= end for k in self.keys)

    def note_tiles(self, tiles, now: float, first=frozenset()) -> None:
        """Tiles just in; those in first complete the picture and say nothing about change."""
        for x, y, w, h, data in tiles:
            t = (x, y)
            before, self.seen[t] = self.seen.get(t), now
            if before is None or self._key_between(before, now):
                self.again.pop(t, None)
            else:
                self.again[t] = self.again.get(t, 0) + 1
            if t in first:
                continue
            self.moved[t] = now
            if (now - self.last_input > QUIET_HANDS or now - self.animated.get(t, -1e9) < ANIMATED_KEEP
                    or (self.again.get(t, 0) >= (3 if self.quick else 1) and now - self.last_key < 1.5)):
                self.animated[t] = now  # moved without us, or again and again for one key: not our cursor
                self.focus.pop(t, None)
            elif now - self.last_key < 1.5 and not self._near_pointer(x, y):
                score, at = self.focus.get(t, (0.0, now))
                self.focus[t] = (score * 0.5 ** ((now - at) / FOCUS_HALF_LIFE) + 1, now)

    def note_rate(self, nbytes: int, seconds: float, count: int = 1) -> None:
        if count:  # as packed, not as unpacked
            old = 0.9 ** count
            self.avg_tile = self.avg_tile * old + nbytes / count * (1 - old)
        if nbytes >= 2048 and seconds > 0.02:
            if nbytes < self.rate * seconds and nbytes < LEAN_TILE * count and seconds < PACK_TIME * count:
                return  # near empty tiles: that was the Amiga packing, not the line
            self.rate = self.rate * 0.7 + (nbytes / seconds) * 0.3

    def note_service(self, nbytes: int, seconds: float, tiles: int, count: int, at_work: float,
                     now: float) -> None:
        """One frame's bytes and the seconds it was the Amiga's and the line's turn;
        at_work is the same without the round trip.

        On a fast line a frame comes in one gulp and says nothing about the rate by
        itself. Several in a row do: what they brought in that time is the least the
        line can do, so it only ever raises the rate. Near empty tiles that come as
        fast as the Amiga packs them say the line had time to spare: then try more,
        up to a quick line; the first full tiles put that right if it was too much."""
        chain = self._chain
        chain[0] += nbytes
        chain[1] += seconds
        chain[2] += count
        if chain[0] >= 8192 and chain[1] >= 0.02:
            if chain[0] / chain[1] > QUICK_LINK:  # thin ones show it themselves, and better low than high
                self.rate = max(self.rate, (self.rate + chain[0] / chain[1]) / 2)
            chain[:] = [0, 0.0, 0]
        elif chain[2] >= 16 and chain[0] < LEAN_TILE * chain[2] and chain[1] < PACK_TIME * chain[2]:
            self.rate = max(self.rate, min(self.rate * 1.5, QUICK_LINK * 1.2))
            chain[:] = [0, 0.0, 0]
        if count * 8 <= tiles:  # mostly looking, hardly packing
            self._looks[0] += tiles
            self._looks[1] += at_work - nbytes / self.rate
        if self._looks[0] >= 32:  # a few tiles alone would measure the line's jitter
            look = max(0.0, self._looks[1]) / self._looks[0]
            self._looks[:] = [0, 0.0]
            if look > self.look or now - self.last_input < 0.25:  # else answered from its read-ahead
                self.look += (look - self.look) * self._trust
                self._trust = 0.2

    @property
    def quick(self) -> bool:
        """A line and an Amiga that can keep up with asking all the time."""
        return self.rate >= QUICK_LINK and self.look <= QUICK_LOOK and not self.slow_bus

    @property
    def light(self) -> bool:
        """Is the line fast enough to spare the Amiga the search for the smallest tile?"""
        return self.quick and self.rate >= LIGHT_LINK

    def news(self, tile, now: float) -> bool:
        """Did this tile lie still until now, away from the pointer? Asked before note_tiles."""
        return now - self.moved.get(tile, -1e9) > NEWS_AFTER and not self._near_pointer(*tile)

    def hot(self, width: int, height: int, now: float) -> list[tuple]:
        """Boxes round what changed a moment ago, as far as a look at them is cheap."""
        self.moved = {t: at for t, at in self.moved.items() if now - at < 2 * HOT_KEEP}
        fresh = [t for t, at in self.moved.items() if now - at < HOT_KEEP and t[0] < width and t[1] < height]
        out, left = [], LOOK_PIECE / max(self.look, 1e-5)
        for box in sorted(_boxes(fresh, width, height), key=_count)[:HOT_BOXES]:
            if _count(box) <= left:
                out.append(box)
                left -= _count(box)
        return out

    def _near_pointer(self, x, y) -> bool:
        px, py = self.pointer
        return abs(x // TILE - px // TILE) <= 1 and abs(y // TILE - py // TILE) <= 1

    def active(self, now: float) -> bool:
        return now - self.last_input < ACTIVE

    def priority(self, width: int, height: int, now: float) -> list[tuple]:
        """The pointer's neighbourhood and the text cursor's, smallest first."""
        if not width or not height:
            return []
        px, py = self.pointer
        out = [_box(width, height, px // TILE - 1, py // TILE - 1, px // TILE + 1, py // TILE + 1)]
        self.focus = {t: v for t, v in self.focus.items() if now - v[1] < FOCUS_KEEP}
        # the tiles that answered most keys lately, two in case a demo fooled us once;
        # the cursor walks right and down from there
        for fx, fy in sorted(self.focus, key=lambda t: -self._focus_score(t, now))[:FOCUS_BOXES]:
            box = _box(width, height, fx // TILE - 1, fy // TILE, fx // TILE + 1, fy // TILE + 1)
            if not any(_inside(box, b) for b in out):
                out.append(box)
        return out

    def _focus_score(self, t, now: float) -> float:
        score, at = self.focus[t]
        return score * 0.5 ** ((now - at) / FOCUS_HALF_LIFE)

    def sweep_rows(self, height: int, now: float) -> set | None:
        """Tile rows for the next sweep: while someone drives, animated rows only now and then."""
        if self.quick or not self.active(now) or now - self.animated_polled >= ANIMATED_EVERY:
            self.animated_polled = now
            return None
        busy = {y // TILE for (x, y), at in self.animated.items() if now - at < ANIMATED_KEEP}
        return {ty for ty in range(-(-height // TILE)) if ty not in busy}

    def tile_bytes(self, missing: bool = False) -> float:
        """What to reckon with per tile. On a thin line the worst while the screen is in
        use: small pieces, so what a key shows gets between them."""
        return self.avg_tile if missing or self.quick else max(self.avg_tile, self.raw_tile)

    def piece_tiles(self, active: bool, quiet: bool, missing: bool = False) -> int:
        """How many tiles one request may cover: everything while the screen is quiet."""
        if quiet and not active:
            return SLOW_BUS_PIECE if self.slow_bus else 1 << 16
        size = max(2, int(self.rate * BUDGET / max(self.tile_bytes(missing), 64)))
        if self.quick:
            size = min(size, max(8, int(LOOK_PIECE / max(self.look, 1e-5))))
        return min(size, SLOW_BUS_PIECE) if self.slow_bus else size


# ---------------------------------------------------------------- the loop

class Feed:
    """Owns the screen connection while it works: one thread, one pipeline."""

    def __init__(self, screen, lock, inputs: InputQueue, planner: Planner | None = None,
                 watching=lambda: True, on_online=lambda online, reason: None,
                 on_screens=lambda found: None,
                 alive=lambda: False, on_windows=lambda lines: None):
        self.screen = screen
        self.lock = lock
        self.inputs = inputs
        self.planner = planner or Planner()
        self.watching = watching
        self.on_online = on_online
        self.on_screens = on_screens
        self.on_windows = on_windows  # the window layout, for dragging windows as an outline
        self.alive = alive  # the Amiga answers on another line, so the screen was taken
        self.wake = threading.Event()
        self._bell_r, self._bell_w = socket.socketpair()
        self._bell_r.setblocking(False)
        self._bell_w.setblocking(False)
        self.want_screens = False
        self.want_windows = False
        self.rtt = 0.0  # ms, smoothed, from input answers that had nothing queued ahead
        self.online = None
        self.broke_in_frame = False
        self._reset()

    def _reset(self) -> None:
        self.pipe: Pipeline | None = None
        self.sweep: deque = deque()  # pieces of the full screen still to ask for
        self.urgent: deque = deque()  # pieces around the pointer and cursor
        self.backlog: deque = deque()  # input commands not yet written
        self.next_sweep = 0.0
        self.follow_up = 0.0
        self.quiet = 0
        self.found = 0  # tiles found in the running sweep
        self.sweep_started = 0.0
        self.sweep_took = 0.0  # seconds the last quiet sweep needed, round trip and all
        self.in_flight = 0.0  # bytes the sweep frames on their way are expected to bring
        self.looking = 0  # tiles the frames on their way cover, waiting ones left out
        self.piece_bytes: dict = {}  # region -> what it brought last time
        self.sweeps = 0
        self.brought = 0  # bytes of the running sweep
        self.expect = float("inf")  # bytes the last look at the whole screen brought
        self.next_hot = 0.0
        self.looked_near = 0.0  # when the pointer's neighbourhood was last asked for
        self.last_move = 0.0
        self.last_info = 0.0
        self.held: dict = {}  # tiles kept back until a window is there whole, by origin
        self.held_since = 0.0
        self.held_grew = False  # more of it came since the last look around
        self.hunting = False  # that look is on its way
        self.held_picture = 0
        self.since = 0.0  # when this burst began: others want the lock too
        self.wait_mark = None  # (commands sent, when, colour bits) as of the waiting frame
        self.wait_at_once = False  # it goes out right behind a click or a key
        self.cut = False  # something went out to end it
        self.wait_box = None  # what the next one covers, when one is due
        self.near_from = 0.0  # no waiting frame near the pointer before this
        self.empties = 0  # waits in a row that ended at once, for nothing
        self.early = False  # it ended by itself: ask INFO what happened
        self.keys_out: Counter = Counter()

    def ring(self) -> None:
        """Input arrived: wake the loop, wherever it waits."""
        self.wake.set()
        try:
            self._bell_w.send(b"!")
        except OSError:
            pass  # bell full: it's ringing anyway

    def _silence(self) -> None:
        try:
            while self._bell_r.recv(512):
                pass
        except OSError:
            pass

    # what's due

    def _due(self, now: float) -> bool:
        return bool(len(self.inputs) or self.backlog or self.urgent or self.sweep
                    or self.want_screens or self.want_windows or now >= self.next_sweep
                    or (self.follow_up and now >= self.follow_up) or self._hot_due() <= now)

    def _hot_due(self) -> float:
        if not self.planner.quick or not self.planner.moved or self.screen.can_wait():
            return float("inf")  # a waiting frame sees what moves by itself, and keeps to its share
        return self.next_hot

    def run(self) -> None:
        retried, shared_since = False, 0.0
        while True:
            if not self.watching():
                self.wake.wait(1)
                self.wake.clear()
                continue
            now = time.monotonic()
            if not self._due(now):
                wait = min(self.next_sweep, self._hot_due()) - now
                if self.follow_up:
                    wait = min(wait, self.follow_up - now)
                self.wake.wait(max(0.0, wait))
                self.wake.clear()
                continue
            try:
                with self.lock():
                    self._burst()
                retried, shared_since = False, 0.0
                self._set_online(True)
            except Exception as e:  # noqa: BLE001 - the loop must survive anything
                self._broken()
                if self.online and not retried:
                    retried = True  # someone may just have taken the screen for a moment
                    continue
                # Another screen client (an AI agent at work) wins every connect; while the
                # Amiga answers on the command line it is there, so wait and come back.
                now = time.monotonic()
                if self.online and (not shared_since or now - shared_since < SHARED_GRACE) \
                        and self.alive():
                    shared_since = shared_since or now
                    retried = False
                    self.wake.wait(1)
                    self.wake.clear()
                    continue
                shared_since = 0.0
                self._set_online(False, str(e) or type(e).__name__)
                self.wake.wait(2)
                self.wake.clear()

    def _set_online(self, online: bool, reason: str = "") -> None:
        if online != self.online:
            self.online = online
            self.on_online(online, reason)

    def _broken(self) -> None:
        with self.lock():
            if self.broke_in_frame:
                self.screen.drop_picture()  # half a frame: amigentd counts it as ours
            self.broke_in_frame = False
            self.screen.close()
        self._reset()

    # one burst: owns the connection until nothing is left in flight

    def _burst(self) -> None:
        if not self.screen._sock:
            self.screen.connect()
            start = time.perf_counter()
            self.screen.ping()  # one round trip to size the pipeline by
            self.rtt = (time.perf_counter() - start) * 1000
        self.pipe = Pipeline(self.screen, on_tiles=self._tiles)
        self.since = time.monotonic()
        try:
            while True:
                self._silence()  # before looking: a ring after this wakes the pump
                now = time.monotonic()
                self.pipe.rtt = self.rtt / 1000
                self._feed_inputs(now)
                self._plan(now)
                self._feed_frames()
                self._show_held(now)
                if not self.pipe.busy() and not self.backlog and not self.urgent and not self.sweep:
                    break
                self.pipe.pump(self._nap(now), self._bell_r)
        finally:
            self.broke_in_frame = self.pipe.frames > 0
            if not self.broke_in_frame:
                self._show_held()
            self.held = {}
            self.pipe.close()
            self.pipe = None

    def _nap(self, now: float) -> float:
        """How long the pump may sleep when nothing comes in; now: when this round began."""
        if not self.planner.quick and self.pipe.frames > self.pipe.waits:
            return 1.0  # a thin line is full already: the next answer is soon enough to add to it
        due = [now + 1.0, self.next_sweep, self._hot_due()]
        if self.follow_up:
            due.append(self.follow_up)
        if self.held:
            due.append(self._held_until())
        if len(self.inputs):
            due.append(self.last_move + self._move_every())
        if self.pipe.waits and not self.cut:
            due.append(self.since + HOLD[0])
        if self.near_from:
            due.append(self.near_from)
        # something overdue waits for an answer, not for the clock
        return max(0.0, min((at for at in due if at > now), default=now + 1.0) - time.monotonic())

    def _hold_moves(self, now: float) -> bool:
        """The newest position wins, so one move at a time is enough; but a click never waits."""
        if not self.inputs.only_moves():
            return False
        return self.pipe.moves > 0 or (self._wait_alone()
                                       and now - self.last_move < self._move_every())

    def _feed_inputs(self, now: float) -> None:
        pipe = self.pipe
        ops = self.inputs.take(hold_moves=self._hold_moves(now)) if len(self.inputs) else []
        w, h = self.screen.width or 1, self.screen.height or 1
        for op in ops:
            if op.get("t") == "window_box":
                self._window_box(op)
                continue
            try:
                cmds = commands(op, w, h)
            except (KeyError, ValueError, TypeError):
                continue  # malformed message from the page
            press = press_of(op)
            if op.get("repeat") and self.keys_out[press]:
                continue  # the last press of this key is still on its way: no pile-up
            self.planner.note_input(op, now)
            if op.get("t") in ("move", "rel"):
                self.last_move = now
            self.backlog.extend((cmd, press) for cmd in cmds)
        if ops:
            self.quiet = 0
            quick = self.planner.quick or self._wait_alone()
            if quick:
                self._look_quick(ops, now)
                if self.next_hot - now < HOT_EVERY[0] / 2:
                    self.next_hot = now  # the wait ends here anyway: one interruption for both
            else:
                self.urgent.clear()
                self.urgent.extend(self.planner.priority(self.screen.width, self.screen.height, now))
                self.follow_up = now + FOLLOW_UP
            # typing somewhere we haven't seen yet: look everywhere now, else soon
            soon = QUICK_FOLLOW_UP if quick else SWEEP_ACTIVE
            if self.planner.last_key == now and not self.planner.focus or quick and self.screen.can_wait():
                soon = 0.0
            self.next_sweep = min(self.next_sweep, now + soon)
        while self.backlog and pipe.inputs < INPUTS_IN_FLIGHT:
            cmd, press = self.backlog.popleft()
            if cmd == "info":
                pipe.info()
                continue
            self.keys_out[press] += 1
            alone = pipe.prompt()
            pipe.command(*cmd, on_reply=lambda ok, took, press=press, alone=alone: self._answered(press, took, alone),
                             person=True)

    def _look_quick(self, ops, now: float) -> None:
        """What to look at right behind this input, on a fast line.

        A click or a key: the pointer's neighbourhood and the text cursor's, and again when
        the program had a moment to answer. A move needs the pointer's only."""
        moves = all(op.get("t") in ("move", "rel") for op in ops)
        if self.screen.can_wait():
            # The next waiting frame starts at the pointer and the rest follows. Behind a
            # click or a key it goes out at once; behind a move, 25 a second, that would
            # take the Amiga's time from the program, so there it follows the answer.
            self.wait_at_once = self.wait_at_once or not moves
            # A waiting frame looks near the pointer first. On a fast link give
            # a known text cursor elsewhere one small head start after typing.
            if self.planner.quick and self.planner.last_key == now and not self.urgent:
                boxes = self.planner.priority(self.screen.width, self.screen.height, now)
                self.urgent.extend(boxes[1:2])
            return
        if not (moves and now - self.looked_near < QUICK_FOLLOW_UP):
            self._urge(now, keys=not moves)
        self.follow_up = self.follow_up or now + QUICK_FOLLOW_UP

    def _urge(self, now: float, keys: bool = True) -> None:
        boxes = self.planner.priority(self.screen.width, self.screen.height, now)
        self.looked_near = now
        boxes = boxes if keys else boxes[:1]
        self.urgent.clear()
        self.urgent.extend(boxes)

    def _window_box(self, op: dict) -> None:
        """A window the person dragged as an outline: one move or size, at once."""
        try:
            handle = int(str(op["id"]), 16)
            dx = max(-32768, min(32767, int(op["dx"])))
            dy = max(-32768, min(32767, int(op["dy"])))
        except (KeyError, ValueError, TypeError):
            return  # malformed message from the page
        if self.screen.protocol < FULL_COLOUR_PROTOCOL or not (dx or dy):
            return
        self.planner.note_input({"t": "move", "x": op.get("x", 0), "y": op.get("y", 0)}, time.monotonic())
        self.pipe.window_box(handle, dx, dy, op.get("part") == "size")

    def _answered(self, press, took: float, alone: bool) -> None:
        self.keys_out[press] -= 1
        if alone:
            self.rtt = self.rtt * 0.8 + took * 200  # ms, smoothed

    def _plan(self, now: float) -> None:
        w, h = self.screen.width, self.screen.height
        if self.follow_up and now >= self.follow_up:
            self.follow_up = 0.0
            if self.planner.quick and not self.screen.can_wait():
                self._urge(now)
            elif not self.urgent:
                self.urgent.extend(self.planner.priority(w, h, now))
        if self.want_screens:
            self.want_screens = False
            self.pipe.screens(self.on_screens)
        if self.want_windows:
            self.want_windows = False
            if self.screen.protocol >= FULL_COLOUR_PROTOCOL:
                self.pipe.window_layout(self.on_windows)
        paused = self.screen.paused_until > now
        if self.planner.quick and not (paused or self.screen.missing_tiles() or self.screen.can_wait()):
            self._plan_hot(now)
        else:
            self.next_hot = max(self.next_hot, now + HOT_EVERY[0])
        if self.pipe.waits:
            self._mind_wait(now)
        if self.sweep:
            return
        if not paused and self._wait_for_all(now):
            may = self.pipe.waits < WAITS_IN_FLIGHT if self.wait_at_once else not self.pipe.waits
            if may and not self.pipe.waiting_on and now >= self.next_sweep:
                self.wait_box = (0, 0, w, h)
            return
        if self.pipe.frames > self.pipe.waits:
            return
        if now < self.next_sweep:
            if not paused:
                self._wait_near(now)
            return
        left = self.screen.paused_until - now
        if left > 0:  # paused on the Amiga: frames come back empty, so don't ask for any
            self.urgent.clear()
            self._info(now)  # 18 bytes that notice an early end
            self.next_sweep = now + min(left, PAUSE_LOOK)
            return
        self.sweeps += 1
        self.next_sweep = float("inf")  # until this sweep is through
        if self.sweeps % 10 == 1 or self.screen.protocol >= PAUSE_PROTOCOL:
            self._info(now)  # another screen may have come to the front, or a pause begun
        missing = self.screen.missing_tiles()
        active = self.planner.active(now)
        self.planner.raw_tile = TILE * TILE if self.screen.planar and isinstance(self.screen._frame, Chunky) else 0
        size = self.planner.piece_tiles(active, self.quiet > 0 and not missing, bool(missing))
        pieces = [p + (False,) for p in chunks(w, h, size, self.planner.sweep_rows(h, now))]
        if missing:
            pieces = [p[:4] + (True,) for p in self._missing_pieces(missing, size)]
        self.found = self.brought = 0
        self.sweep_started = now
        if not pieces:  # all of it animated and not due: nothing to ask, the sweep is over
            self._sweep_done()
        self.sweep.extend(pieces)

    def _info(self, now: float) -> None:
        self.last_info = now
        self.early = False
        self.pipe.info()

    def _plan_hot(self, now: float) -> None:
        """Between the sweeps, or the looks of a waiting frame: what changes all the time."""
        if now < self.next_hot or self.urgent or self.pipe.frames > self.pipe.waits + 2:
            return
        boxes = self.planner.hot(self.screen.width, self.screen.height, now)
        every = HOT_EVERY[not self.planner.active(now)]
        self.next_hot = now + max(every, sum(map(_count, boxes)) * self.planner.look / HOT_DUTY)
        self.urgent.extend(boxes)

    # waiting frames (protocol 8)

    def _wait_alone(self) -> bool:
        """Does one waiting frame over the whole screen carry the picture, whatever happens?

        On a quick line and Amiga, and for a chipset screen whenever even all of it is
        through soon: a slow Amiga then compares and packs at its own pace, instead of
        being asked for the same corner again and again."""
        if not self.screen.can_wait():
            return False
        if self.planner.quick:
            return True
        now = time.monotonic()
        if (now - self.planner.last_act < ACTIVE
                and any(now - at < ANIMATED_KEEP for at in self.planner.animated.values())):
            # Someone types or clicks while something moves by itself: over a thin line its
            # tiles would go out in every answer ahead of what the input changed. The sweeps
            # leave those rows for later (sweep_rows), as 1.8.0 did. A pointer that only
            # moves keeps the whole-screen wait, so the animation goes on meanwhile.
            return False
        whole = -(-self.screen.width // TILE) * -(-self.screen.height // TILE)
        return (self.screen._planes is not None and bool(whole)
                and whole * self.planner.avg_tile <= self.planner.rate * WAIT_ALONE)

    def _move_every(self) -> float:
        return MOVE_EVERY[not self.planner.quick]

    def _wait_for_all(self, now: float) -> bool:
        """May one waiting frame cover the whole screen? Over a thin line its answer
        must not be fat, and while someone works nobody knows what it will bring."""
        if not self.screen.can_wait() or self.screen.missing_tiles():
            return False
        if self._wait_alone():
            return True
        if self.planner.active(now):
            return False
        rough = getattr(self.screen._frame, "rough", ())  # they come again, exact this time
        return self.expect + len(rough) * 2 * self.planner.avg_tile <= self.planner.rate * BUDGET

    def _wait_near(self, now: float) -> None:
        """Thin line, between two sweeps: wait for what the last input changes, where it
        most likely shows. Small enough that the next key is not held up by it. An Amiga
        that looks slowly keeps its time for the sweeps, or both would come later."""
        if (not self.screen.can_wait() or self.planner.quick or self.planner.look > QUICK_LOOK
                or self.pipe.waits or self.urgent or self._wait_alone()
                or now < self.near_from or not self.planner.active(now) or self.screen.missing_tiles()):
            return
        boxes = self.planner.priority(self.screen.width, self.screen.height, now)
        if boxes:
            typed = self.planner.last_key == self.planner.last_input
            self.wait_box = boxes[1] if typed and len(boxes) > 1 else boxes[0]

    def _wait(self, now: float, box) -> None:
        if self.early or now - self.last_info >= INFO_EVERY:
            self._info(now)
        self.cut = self.wait_at_once = False
        busy = self.busy(now)
        whole = box == (0, 0, self.screen.width, self.screen.height)
        if whole:
            self.next_sweep = float("inf")  # until it is answered
        self.pipe.frame(*box, busy=busy, light=self.planner.light, wait=True,
                        on_done=lambda *r: self._wait_done(whole, mark, *r))
        mark = self.wait_mark = self.pipe.asked, now, (busy, self.screen.colour)

    def _mind_wait(self, now: float) -> None:
        """End a waiting frame that is in somebody's way: the colour was changed, or
        others have wanted the lock for long enough."""
        if self.cut or not self.pipe.waiting_on:
            return
        _, _, (busy, colour) = self.wait_mark
        if colour != self.screen.colour or (busy and not self.busy(now)) or (
                now - self.since >= HOLD[0] and not self.planner.active(now)):
            if colour != self.screen.colour:
                self.expect = float("inf")  # every tile comes again
            self.cut = True
            self._info(now)

    def _wait_done(self, whole: bool, mark, count: int, nbytes: int, seconds: float) -> None:
        now = time.monotonic()
        sent, asked, _ = mark
        self.planner.note_rate(nbytes, seconds, count)
        self.quiet = 0 if count else self.quiet + 1
        if whole:
            self.expect = nbytes
            self.next_sweep = now
            if not self._wait_alone():  # a thin line breathes between two pictures
                breath = min(IDLE_STEPS[0], nbytes / self.planner.rate) if count else 0.0
                self.next_sweep += SWEEP_ACTIVE if self.planner.active(now) else breath
        else:
            # one answer to an input at once; what goes on moving there is the sweeps' work
            self.near_from = now + max(FOLLOW_UP, nbytes / self.planner.rate) if count else 0.0
        if now - self.since >= HOLD[self.planner.active(now)] and not len(self.inputs):
            self.next_sweep = max(self.next_sweep, now + LET_GO)  # leave the line and the lock for a moment
            self.next_hot = max(self.next_hot, now + LET_GO)
        if count or nbytes > EMPTY_FRAME or self.pipe.asked != sent or now - asked >= 0.9:
            self.empties = 0
            return
        # nothing found, no palette either, nothing sent, and not a second gone: a pause
        # or another screen. INFO tells; and never ask in a tight circle.
        self.early = True
        self.empties += 1
        later = now + min(0.5, QUICK_FOLLOW_UP * 2 ** min(self.empties, 8))
        if whole:
            self.next_sweep = max(self.next_sweep, later)
        else:
            self.near_from = max(later, now + FOLLOW_UP)

    # tiles kept back until a window is whole

    def _held_until(self) -> float:
        return self.held_since + (NEWS_HOLD if self.held_grew or self.hunting else 0.0)

    def _hunt(self) -> None:
        """Part of something new came in: look around it at once, that is where the rest is."""
        if not self.held or not self.held_grew or self.hunting or self.held_picture != self.screen.pictures:
            return
        w, h = self.screen.width, self.screen.height
        x, y, bw, bh = max(_boxes(self.held, w, h), key=_count)
        left, top = x // TILE, y // TILE
        right, bottom = left + bw // TILE - 1, top + bh // TILE - 1
        self.held_grew = False
        for reach in range(NEWS_REACH, 0, -1):
            box = _box(w, h, left - reach, top - reach, right + reach, bottom + reach)
            if _count(box) * self.planner.look <= NEWS_LOOK:
                self.hunting = True
                self.pipe.frame(*box, busy=self.busy(time.monotonic()), light=self.planner.light,
                                on_done=self._timed(self._hunted, box))
                return

    def _hunted(self, count: int, nbytes: int, seconds: float) -> None:
        self.hunting = False
        self._frame_done(count, nbytes, seconds)

    def _show_held(self, now: float | None = None) -> None:
        if not self.held or (now is not None and now < self._held_until()):
            return
        tiles, self.held = list(self.held.values()), {}
        self.held_grew = False
        if self.held_picture == self.screen.pictures:
            self.screen._take_tiles(tiles)

    def _missing_pieces(self, missing, size) -> list[tuple]:
        """Pieces of a picture still to come, the pointer's corner first."""
        pieces = [p for p in chunks(self.screen.width, self.screen.height, size)
                  if any(p[0] <= x < p[0] + p[2] and p[1] <= y < p[1] + p[3] for x, y in missing)]
        py = self.planner.pointer[1]
        return sorted(pieces, key=lambda p: not (p[1] <= py < p[1] + p[3]))

    def busy(self, now: float) -> bool:
        """Colour "auto": may tiles of many colours come as RGB332 for now? While
        someone works the screen, or the picture is still coming, over a line
        too slow for full colour to keep up. The next quiet sweep makes them exact."""
        if self.planner.rate >= FAST_LINK:
            return False
        return self.planner.active(now) or bool(self.screen.missing_tiles())

    def _feed_frames(self) -> None:
        pipe = self.pipe
        now = time.monotonic()
        if self.screen.paused_until > now:
            self.urgent.clear()  # nothing to see: input goes through, pictures wait
        self._hunt()
        busy = self.busy(now)
        while self.urgent and pipe.frames < FRAMES_IN_FLIGHT + 2:
            x, y, w, h = self.urgent.popleft()
            missing = self.screen.missing_tiles()
            force = any(x <= tx < x + w and y <= ty < y + h for tx, ty in missing)
            pipe.frame(x, y, w, h, force=force, busy=busy, light=self.planner.light,
                       on_done=self._timed(self._frame_done, (x, y, w, h)))
        if self.wait_box and not self.pipe.waiting_on:  # last in line: what comes behind it ends it
            self._wait(now, self.wait_box)
        self.wait_box = None
        while self.sweep and self._room(self.sweep[0]):
            piece = self.sweep.popleft()
            guess = self._guess(piece)
            self.in_flight += guess
            last = not self.sweep
            done = lambda *r, p=piece, g=guess, last=last: self._piece_done(p, g, last, *r)  # noqa: E731
            pipe.frame(*piece[:4], force=piece[4], busy=busy, light=self.planner.light,
                       on_done=self._timed(done, piece))

    def _timed(self, done, box):
        """done, and the planner hears how long the frame took the Amiga and the line."""
        tiles = _count(box)
        self.looking += tiles

        def call(count, nbytes, seconds):
            self.looking -= tiles
            self.planner.note_service(nbytes, self.pipe.service, tiles, count, self.pipe.at_work,
                                      time.monotonic())
            done(count, nbytes, seconds)
        return call

    def _guess(self, piece) -> float:
        tiles = _count(piece)
        return self.piece_bytes.get(piece[:4], tiles * self.planner.tile_bytes(piece[4]) * (1 if piece[4] else 0.3))

    def _room(self, piece) -> bool:
        """Fill the round trip with frames, but never more than input should wait behind."""
        frames = self.pipe.frames
        # cheap for the line perhaps, but input waits while the Amiga looks
        looks = (self.looking + _count(piece)) * self.planner.look
        if self.planner.quick and not piece[4] and self.looking and looks > LOOK_PIECE + self.rtt / 1000:
            return False
        if frames < FRAMES_IN_FLIGHT:
            return True
        if looks > LOOKS_IN_FLIGHT + self.rtt / 1000:
            return False
        window = self.planner.rate * (BUDGET + self.rtt / 1000)
        return frames < MAX_FRAMES_IN_FLIGHT and self.in_flight + self._guess(piece) <= window

    def _frame_done(self, count: int, nbytes: int, seconds: float) -> None:
        self.found += count
        self.planner.note_rate(nbytes, seconds, count)

    def _piece_done(self, piece, guess, last, count, nbytes, seconds) -> None:
        self.in_flight -= guess
        self.brought += nbytes
        self.piece_bytes[piece[:4]] = nbytes
        self._frame_done(count, nbytes, seconds)
        if last:
            self._sweep_done()

    def _sweep_done(self) -> None:
        now = time.monotonic()
        self.expect = self.brought
        took = now - self.sweep_started
        if self.found or self.screen.missing_tiles():
            self.quiet = 0
        else:
            self.quiet += 1
            self.sweep_took = took
        self.next_sweep = now + self._pause(now, took)

    def _pause(self, now: float, took: float = SWEEP_ACTIVE) -> float:
        """Breather after a sweep: short while things happen, longer the quieter it gets.

        A quiet sweep still costs a slow Amiga a full read of its screen (and
        amigentd reads it once more ahead), so the pause also keeps our share of
        its time under DUTY: a 7 MHz box has better things to do than draw for us.
        """
        if self.screen.missing_tiles():
            return 0.0
        if self.planner.active(now):
            if self.planner.quick:  # no sooner than the line can take it, no later than ever
                return min(SWEEP_ACTIVE, max(0.01, took * (1 / QUICK_DUTY - 1)))
            return SWEEP_ACTIVE
        if self.found:
            return IDLE_STEPS[0]
        step = IDLE_STEPS[min(self.quiet, len(IDLE_STEPS)) - 1]
        duties = SLOW_BUS_DUTY if self.planner.slow_bus else DUTY
        duty = duties[0]
        if now - self.planner.last_input > DOZE_AFTER and self.quiet > len(IDLE_STEPS):
            step, duty = DOZE, duties[1]
        return max(step, self.sweep_took * (1 / duty - 1))

    def _tiles(self, tiles) -> list | None:
        """Tiles just in. On a fast line the first signs of a window away from the pointer
        are kept back, so it shows up whole; returns what to show now."""
        now = time.monotonic()
        missing = self.screen.missing_tiles()
        if self.held and self.held_picture != self.screen.pictures:
            self.held = {}
        show = []
        # an amigentd that waits for changes reads round them itself and sends a window whole
        if self.planner.quick and not missing and not self.screen.can_wait():
            for tile in tiles:
                t = tile[:2]
                if t in self.held or self.planner.news(t, now):
                    if not self.held:
                        self.held_since, self.held_picture = now, self.screen.pictures
                    self.held_grew = self.held_grew or t not in self.held
                    self.held[t] = tile
                else:
                    show.append(tile)
        else:
            show = None
            for tile in tiles:
                self.held.pop(tile[:2], None)
        self.planner.note_tiles(tiles, now, missing)
        return show
