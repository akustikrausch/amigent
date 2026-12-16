"""Client for amigentd: screen tiles and input. See docs/PROTOCOL.md."""

from __future__ import annotations

from .roster import identity

import os
import random
import select
import socket
import ssl
import struct
import time
import zlib
from collections import deque

from PIL import Image

from . import pack, safety, tls, trail, turns
from .planar import HAM, HAS_PALETTE, Chunky, Planes, PlanarError, Truecolour
from .planar import header as planar_header
from .secret import KeyStoreError, load_key

CMD_INFO, CMD_FRAME, CMD_MOVE, CMD_BUTTON, CMD_RAWKEY, CMD_PING, CMD_CHAR = range(1, 8)
CMD_PUT, CMD_RUN, CMD_SETUP_END = 8, 9, 10
CMD_SCREENS, CMD_SCREEN_FRONT, CMD_FRAME_RGB, CMD_MOVE_REL, CMD_UITREE, CMD_MENUS = range(11, 17)
CMD_AUTH, CMD_CLIENT, CMD_PAUSE = 17, 18, 19
CMD_WINDOW_BOX = 59  # amigentd 1.8.0: move or size a window by so much, in one step
WINDOW_PERSON = 2  # WINDOW_BOX arg bit: a person at the remote desktop did it
HARDWARE_BUTTONS = 8  # BUTTON arg bit: through the mouse port's pins (amigentd 1.8.0)
HARDWARE_MOVE = 8  # MOVE_REL arg bit: through the mouse port's counters (amigentd 1.8.0)
HARDWARE_MOVE_MAX = 4096  # counts a way; amigentd moves 64 a frame, so about a second at most
AIM = 1  # SCREEN_FRONT arg, when SCREENS carries DISPLAY_KNOWN: FRAME_RGB reads that screen
# SCREENS flags from 1.5.0: what the display shows. See "screens" in PROTOCOL.md.
CHIP_SHOWN, IN_VIEW, FOREIGN_VIEW, DISPLAY_KNOWN = 16, 32, 0x4000, 0x8000
VIEW_PICTURED = 0x1000  # amigentd 1.8.0: the picture is the program's own view
MODES_KNOWN = 0x2000  # SCREENS arg 1 (1.6.0): mode ID and name follow each title
PAUSE_PROTOCOL = 4  # INFO tells the seconds of screen pause left, PAUSE sets them
PLANAR_PROTOCOL = 4  # all daemons from here understand FRAME arg bits 2 and 4
RGB_AREA = 512 * 512  # FRAME_RGB answers regions of up to this many pixels
FRAME_PLANAR = 2 | 4  # FRAME arg bits: planes or chunky tiles, all methods; PROTOCOL.md "planar"
FRAME_FULL_COLOUR = 32  # with FRAME_PLANAR, amigentd 1.8.0: graphics card screens in full colour (format 3)
FRAME_LOSSY = 64  # with it: a tile of many colours may come as RGB332 for now, exact in a later frame
COLOURS = ("auto", "full", "fast")  # full colour, busy tiles as RGB332; always exact; RGB332 only
FRAME_WAIT = 128  # with FRAME_PLANAR, protocol 8: nothing changed yet? Answer when something does
FRAME_LIGHT = 8 | 16  # both, protocol 8: one quick way to pack a tile, not the smallest of several
FRAME_DEFLATE = {1: 8, 2: 16}  # FRAME arg bits, protocol 5: tiles may come deflated (fast, best)
DEFLATED = 32  # tile method bit: the data are a raw deflate stream of what the other bits say
PACK_PROTOCOL = 5
FULL_COLOUR_PROTOCOL = 7  # amigentd 1.8.0: FRAME_FULL_COLOUR, format 3
WAIT_PROTOCOL = 8  # FRAME_WAIT

RAWKEYS = {
    "space": 0x40, "backspace": 0x41, "tab": 0x42, "enter": 0x43, "return": 0x44,
    "esc": 0x45, "escape": 0x45, "delete": 0x46, "up": 0x4C, "down": 0x4D,
    "right": 0x4E, "left": 0x4F, "help": 0x5F,
    "ctrl": 0x63, "lamiga": 0x66, "ramiga": 0x67,
    **{f"f{i}": 0x50 + i - 1 for i in range(1, 11)},
}
QUALIFIERS = {
    "shift": 0x01, "ctrl": 0x08, "alt": 0x10, "lamiga": 0x40, "ramiga": 0x80,
}


def reset_chord() -> list[dict]:
    """Ctrl, then Left Amiga, then Right Amiga, each left down.

    Together those keys are the Amiga's reset. There is no key-up: the
    machine goes away while they are held. The qualifier on each key is
    every chord key already down, as a real keyboard reports it.
    """
    qualifier = 0
    ops = []
    for name in ("ctrl", "lamiga", "ramiga"):
        qualifier |= QUALIFIERS[name]
        ops.append({"t": "key", "code": RAWKEYS[name], "down": True, "q": qualifier})
    return ops


BUTTONS = {"left": 1, "right": 2, "middle": 4}

_LUT = {
    "r": bytes((v & 7) * 255 // 7 for v in range(256)),
    "g": bytes((v >> 3 & 7) * 255 // 7 for v in range(256)),
    "b": bytes((v >> 6 & 3) * 255 // 3 for v in range(256)),
}
# RGB332 as a palette: the picture stays one byte a pixel, like the chip RAM it came from
PALETTE = bytes(c for v in range(256) for c in (_LUT["r"][v], _LUT["g"][v], _LUT["b"][v]))
_BYTE = [bytes((v,)) for v in range(256)]


DRAG_STEP = 8  # px per relative step: small enough that mouse acceleration stays out

class AmigentdError(Exception):
    pass


class AmigentdRefused(AmigentdError):
    """amigentd answered, but said no: the link is fine, so nothing is retried."""


def _is_raw(data: bytes, size: int) -> bool:
    return len(data) == size and size != 0


def tile_fits(data: bytes, w: int, h: int) -> bool:
    """Does the tile unpack to exactly w*h pixels? Checked without unpacking."""
    size = w * h
    return _is_raw(data, size) or sum(data[0::2]) + len(data) // 2 == size


def unpack_tile(data: bytes, w: int, h: int) -> bytes:
    """A tile's RGB332 pixels, row by row; runs are blown up in one join, no byte loop."""
    size = w * h
    if not _is_raw(data, size):
        data = b"".join([_BYTE[c] * (n + 1) for n, c in zip(data[0::2], data[1::2])])
    if len(data) != size:
        raise AmigentdError(f"tile decoded to {len(data)} bytes, expected {size}")
    return data


def _tile_image(data: bytes, w: int, h: int) -> Image.Image:
    return Image.frombytes("P", (w, h), unpack_tile(data, w, h))


def decode_tile(data: bytes, w: int, h: int) -> Image.Image:
    image = _tile_image(data, w, h)
    image.putpalette(PALETTE)
    return image.convert("RGB")


def unpack_rgb(data: bytes, pixels: int) -> bytes:
    """FRAME_RGB arg 1: runs of (count-1, r, g, b), or raw RGB when that was shorter."""
    if len(data) == pixels * 3:
        return data
    out = bytearray()
    for i in range(0, len(data) - 3, 4):
        out += data[i + 1:i + 4] * (data[i] + 1)
    if len(out) != pixels * 3:
        raise AmigentdError(f"colour region decoded to {len(out)} bytes, expected {pixels * 3}")
    return bytes(out)


class Amigentd:
    def __init__(self, host: str, port: int = 6801, timeout: float = 30.0,
                 key: str | None = None, clock=None):
        self.host = identity(host)
        self.key = key
        self.clock = clock  # pause accounting only; None keeps time.monotonic
        self.client_id = random.getrandbits(32)  # lets amigentd tell us if others took frames
        self.changes = deque(maxlen=4096)  # (time, x, y, w, h) of tiles received, by anyone
        self.received = 0  # frame bytes off the wire, for the KB/s on the page
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self.width = 0
        self.height = 0
        self._frame: Chunky | Truecolour | None = None  # chunky picture: RGB332 rows (PALETTE) or full colour
        self._planes: Planes | None = None  # planar picture, when amigentd sends bitplanes
        self._rendered: Image.Image | None = None  # the planes as RGB, until the next tile
        self.planar = False  # amigentd takes FRAME arg 2|4: found out on connect
        colour = os.environ.get("AMIGENT_COLOUR", "").strip().lower()
        self.colour = colour if colour in COLOURS else "full"  # graphics card screens, see COLOURS
        self.full_colour = None  # whether the last chunky frame came in full colour; None: none yet
        self._missing: set = set()  # tiles the picture still lacks, by origin
        self._unpainted: dict = {}  # tiles received but not yet painted: paid for on look only
        self._buttons = 0
        self._hw_buttons = 0  # held through the mouse port's pins (amigentd 1.8.0)
        self._last_used = 0.0
        self.protocol = 0
        self.policy: pack.Policy | None = None
        self.flags = 0
        self.paused_until = 0.0  # monotonic end of the screen pause, as INFO last told
        self.pictures = 0  # counts pictures begun: a tile of an earlier one is not news
        self._pause_for = 0  # whole seconds last heard, not a sum folded into the clock
        self._pause_heard = 0.0
        self.listeners: list = []  # called as listener("size", (w, h)) or ("tiles", [...])

    def connect(self) -> None:
        self.close()
        if safety.read_only():  # this link carries mouse, keys, RUN and PUT
            raise AmigentdError("AMIGENT_READ_ONLY is set; the screen connection was not opened")
        try:
            self._sock = tls.connect(self.host, self.port, 5)  # TLS when a certificate is pinned
            self._sock.settimeout(self.timeout)
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            hello = self._exact(8)
            if hello[:4] != b"AMGT":
                raise AmigentdError(f"unexpected greeting {hello!r}")
            self.protocol, self.flags = struct.unpack(">HH", hello[4:8])
            if refused := tls.plain_closed(self.flags, hasattr(self._sock, "version")):
                raise AmigentdError(refused)
            if safety.require_tls() and not isinstance(self._sock, ssl.SSLSocket):
                raise AmigentdError("AMIGENT_REQUIRE_TLS is set and this line is not TLS; "
                                    "no key was sent")
            if self.flags & 1:  # bit 0: a key is required, bit 1: TLS on the next port
                self._authenticate()
            if self.protocol >= 2:
                self._send(CMD_CLIENT, 0, self.client_id >> 16, self.client_id & 0xFFFF)
                if self._exact(1) != b"\0":
                    self.drop_picture()  # frames went to someone else meanwhile
            if self.protocol >= turns.HANDS_PROTOCOL:
                self._hands(turns.NAME)  # so a turn this agent took covers its mouse and keys
            self.planar = self.protocol >= PLANAR_PROTOCOL
            size = self._probe_planar() if self.protocol == 3 else self._info()
        except OSError as e:
            self.close()
            raise AmigentdError(f"amigentd at {self.host}:{self.port} not answering: {e}") from e
        except AmigentdError:
            self.close()
            raise
        self._apply_size(*size)

    def _authenticate(self) -> None:
        if self.key is None:
            try:
                self.key = load_key(self.host)  # read late: setup may have created it meanwhile
            except KeyStoreError as e:
                raise AmigentdError(str(e)) from None
        if not self.key:
            raise AmigentdError("amigentd wants a key: run amigent-setup, or set AMIGENT_KEY")
        raw = self.key.encode()
        self._send(CMD_AUTH, 0, len(raw))
        assert self._sock
        self._sock.sendall(raw)
        if self._exact(1) != b"\0":
            raise AmigentdError("amigentd refused the key; AMIGENT_KEY or the key in ~/.config/amigent/ "
                                "must match S:amigent.key on the Amiga")

    def _info(self) -> tuple[int, int]:
        self._send(CMD_INFO)
        return self._note_info(self._exact(8))

    def _note_info(self, raw: bytes) -> tuple[int, int]:
        """INFO: the size, and from protocol 4 the seconds of screen pause left."""
        width, height, _, left = struct.unpack(">HHHH", raw)
        if self.protocol >= PAUSE_PROTOCOL:
            self.note_pause(left)
        return width, height

    def _pause_now(self) -> float:
        return time.monotonic() if self.clock is None else self.clock()

    def note_pause(self, seconds: int) -> None:
        """Remember a pause as whole seconds from now.

        The wire carries an integer. Adding it to the clock and ceiling the
        gap can come out one second high: ``(2.002 + 30) - 2.002`` is just
        over 30, and ``(8.002 + 120) - 8.002`` is just over 120.
        """
        self._pause_for = seconds if seconds else 0
        self._pause_heard = self._pause_now()
        self.paused_until = self._pause_heard + self._pause_for if self._pause_for else 0.0

    def pause_left(self, ask: bool = True) -> int:
        """Seconds the Amiga's screen pause still runs: asked anew, or as last heard."""
        if ask:
            if not self._sock:
                self._retry(lambda: None)
            if self.protocol >= PAUSE_PROTOCOL:
                self._apply_size(*self._retry(self._info))
        if not self._pause_for:
            return 0
        elapsed = max(0.0, self._pause_now() - self._pause_heard)
        return max(0, self._pause_for - int(elapsed))

    def pause(self, seconds: int) -> int:
        """Pause the screen for seconds (0 ends it) over this connection; seconds left after."""
        self._need(PAUSE_PROTOCOL)
        self._ok(CMD_PAUSE, 0, max(0, min(int(seconds), 0xFFFF)))
        return self.pause_left()

    def _probe_planar(self) -> tuple[int, int]:
        """Protocol 3 straddled planar support; ask for an empty frame, then INFO.

        An amigentd from before planar ignores the bits and answers a classic
        empty frame, u32 0; a newer one puts a format byte first. INFO's tile
        size (64) tells the two apart without a guess, and the size comes free.
        """
        self._send(CMD_FRAME, FRAME_PLANAR, 0x7FFF, 0x7FFF, 1, 1)  # off screen: no tiles
        self._send(CMD_INFO)
        first = self._exact(1)
        if first in (b"\1", b"\2"):
            self.planar = True
            self._drive(self._format_reply(first[0], lambda tile: None))
            return self._note_info(self._exact(8))
        head = first + self._exact(11)
        if head[9] == 64 and head[8] == 0:  # u32 0, then INFO: the old kind
            self.planar = False
            return self._note_info(head[4:12])
        self.planar = True  # format 0, u32 0, INFO: planar, but a screen planes can't show
        return self._note_info(head[5:12] + self._exact(1))  # INFO's last byte

    def _apply_size(self, width: int, height: int) -> None:
        if (width, height) != (self.width, self.height):
            self.drop_picture()
            self.width, self.height = width, height
            self._notify("size", (width, height))

    # the picture: chunky (formats 0 and 2) or planes (format 1). Classic tiles
    # wait in _unpainted and are unpacked only when someone looks.

    def drop_picture(self) -> None:
        self.pictures += 1
        self._frame = None
        self._planes = None
        self._rendered = None
        self._missing = set()
        self._unpainted = {}

    def has_picture(self) -> bool:
        return self._frame is not None or self._planes is not None

    def _start_picture(self, kind=Chunky) -> None:
        self._frame = kind(self.width, self.height)
        self._missing = self._all_tiles()
        self._unpainted = {}

    def _chunky(self, kind=Chunky):
        """The chunky picture, up to date: planes out if they were in, late tiles painted.

        kind: Chunky for RGB332, Truecolour for full colour. amigentd starts over
        with every tile when it changes between the two, and so does the picture."""
        if self._planes is not None:
            self.drop_picture()  # planes out, chunky in: another screen came to the front
        if self._frame is not None and type(self._frame) is not kind:
            self.drop_picture()
        if self._frame is None:
            self._start_picture(kind)
        for x, y, w, h, data in self._unpainted.values():
            self._frame.paint(x, y, w, h, unpack_tile(data, w, h))
        self._unpainted = {}
        return self._frame

    def _all_tiles(self) -> set:
        return {(x, y) for y in range(0, self.height, 64) for x in range(0, self.width, 64)}

    def missing_tiles(self) -> set:
        """Tile origins the picture lacks; all of them before the first frame."""
        return self._missing if self.has_picture() else self._all_tiles()

    def _take_tiles(self, tiles: list) -> None:
        """Tiles of the last reply: classic ones wait unpainted, the others are in already."""
        repaint = self._planes is not None and self._planes.repaint
        if not tiles and not repaint:
            return
        if self._planes is not None:
            self._rendered = None
            self._planes.repaint = False
        elif self._frame is None:
            self._start_picture()
        full = isinstance(self._frame, Truecolour)
        for tile in tiles:
            if self._planes is None and not full:
                self._unpainted[tile[:2]] = tile  # RGB332, packed or raw: unpack_tile takes both
            self._missing.discard(tile[:2])
        now = time.monotonic()
        self.changes.extend((now, t[0], t[1], t[2], t[3]) for t in tiles)
        if full:  # listeners get regions to repaint, as for planes
            self._notify("planar", [t[:4] for t in tiles])
        elif self._planes is None:
            self._notify("tiles", tiles)
        else:  # listeners get regions to repaint; pixels() turns them into RGB
            rects = [(0, 0, self.width, self.height)] if repaint else [t[:4] for t in tiles]
            if self._planes.flags & HAM and not repaint:  # HAM colours run on to the right edge
                rects = [(0, y, self.width, h) for y, h in sorted({(t[1], t[3]) for t in tiles})]
            self._notify("planar", rects)

    def pixels(self, x: int, y: int, w: int, h: int) -> bytes:
        """RGB of a region of the picture, three bytes a pixel."""
        if self._planes is not None:
            return self._planes.image(x, y, w, h).tobytes()
        if isinstance(self._frame, Truecolour):
            return self._frame.image(x, y, w, h).tobytes()
        return self._paint().crop((x, y, x + w, y + h)).convert("RGB").tobytes()

    def colour_state(self) -> dict:
        """How the picture comes, for the viewer's status bar: kind "planes" (a
        chipset screen, always exact), "full" with the share of tiles still
        rough in per cent, "rgb332" with why ("chosen", "memory": amigentd had
        no room for full colour, "old": an amigentd before 1.8.0), or ""."""
        if self._planes is not None:
            return {"kind": "planes"}
        if isinstance(self._frame, Truecolour):
            total = len(self._all_tiles()) or 1
            return {"kind": "full", "rough": min(100, round(100 * len(self._frame.rough) / total))}
        if self._frame is not None:
            why = "chosen" if self.colour == "fast" else "memory" if self.protocol >= FULL_COLOUR_PROTOCOL else "old"
            return {"kind": "rgb332", "why": why}
        return {"kind": ""}

    def _paint(self) -> Image.Image | None:
        if self._planes is not None:
            if self._rendered is None:
                self._rendered = self._planes.image()
            return self._rendered
        if self._frame is None:
            return None
        if isinstance(self._frame, Truecolour):
            return self._frame.image()
        return self._chunky().image(PALETTE)

    def _frame_reply(self, take, planar: bool = False, packed: bool | None = None, timing=None):
        """Parser for one FRAME answer: yields bytes wanted, gets them sent in.

        take(tile) gets each tile the moment it is complete, as RGB332 for the
        chunky formats. Returns the tile count, the bytes and the seconds from
        header to last byte. With planar the format byte says what follows.
        packed: whether the frame was asked for packed, for the policy to time;
        timing: (since, now), two clocks: when the Amiga could start on the frame
        and when its bytes came. The Amiga may pack a small frame whole before
        it sends the header, so the header is no start.
        """
        kind = (yield 1)[0] if planar else 0
        return (yield from self._format_reply(kind, take, packed, timing))

    def _format_reply(self, kind: int, take, packed: bool | None = None, timing=None):
        if kind == 1:
            return (yield from self._planar_reply(take, packed, timing))
        if kind in (2, 3):
            return (yield from self._chunky_reply(take, packed, timing, kind))
        if kind != 0:
            raise AmigentdError(f"unknown frame format {kind}")
        if self._planes is not None:
            self.drop_picture()  # planes out, chunky in: another screen came to the front
        count = struct.unpack(">I", (yield 4))[0]
        start, size = time.perf_counter(), 4
        for _ in range(count):
            x, y, w, h, n = struct.unpack(">HHHHI", (yield 12))
            data = yield n
            if not tile_fits(data, w, h):
                raise AmigentdError(f"tile at {x},{y} does not unpack to {w}x{h}")
            size += 12 + n
            take((x, y, w, h, data))
        self.received += size
        return count, size, time.perf_counter() - start

    def _tiles_into(self, surface, take, size: int, packed: bool | None = None, timing=None):
        """The tile list of format 1 and 2: each one through the pipeline at once,
        its partners are the picture as it was before this frame."""
        surface.begin_frame()
        start = time.perf_counter()
        since = timing[0]() if timing else None
        count = struct.unpack(">I", (yield 4))[0]
        size += 4
        raw = size  # as it would have come unpacked
        for _ in range(count):
            x, y, w, h, method, n = struct.unpack(">HHHHBI", (yield 13))
            data = yield n
            if method & DEFLATED:
                try:
                    data = zlib.decompress(data, -15)
                except zlib.error as e:
                    raise AmigentdError(f"tile at {x},{y}: bad packed data ({e})") from e
                method &= ~DEFLATED
            try:
                surface.apply(x, y, w, h, method, data)
            except PlanarError as e:
                raise AmigentdError(str(e)) from e
            size += 13 + n
            raw += 13 + len(data)
            take((x, y, w, h, surface.tile(x, y, w, h) if type(surface) is Chunky else data))
        self.received += size
        elapsed = time.perf_counter() - start
        if self.policy and packed is not None and since is not None:
            self.policy.note_frame(raw, timing[1]() - since, packed)
        return count, size, elapsed

    def _planar_reply(self, take, packed: bool | None = None, timing=None):
        """Format 1: the planes, maybe a palette, then tiles."""
        depth, flags, width, height = planar_header((yield 7))
        size = 8
        if (width, height) != (self.width, self.height):
            self._apply_size(width, height)
        if self._planes is None or not self._planes.fits(depth, width, height):
            self.drop_picture()
            self._planes = Planes(depth, width, height)
            self._missing = self._all_tiles()
        planes = self._planes
        planes.repaint = planes.repaint or (flags ^ planes.flags) & ~HAS_PALETTE != 0
        planes.flags = flags
        if flags & HAS_PALETTE:
            count = struct.unpack(">H", (yield 2))[0]
            fresh = self._missing == self._all_tiles()  # nothing on the page yet: nothing to recolour
            if planes.set_palette((yield 3 * count)) and not fresh:
                planes.repaint = True
            size += 2 + 3 * count
        return (yield from self._tiles_into(planes, take, size, packed, timing))

    def _chunky_reply(self, take, packed: bool | None = None, timing=None, kind: int = 2):
        """Format 2: RGB332 tiles for graphics cards, sharing the classic picture;
        format 3: the same in full colour."""
        _, _, _, width, height = struct.unpack(">BBBHH", (yield 7))
        if (width, height) != (self.width, self.height):
            self._apply_size(width, height)
        self.full_colour = kind == 3
        surface = self._chunky(Truecolour if kind == 3 else Chunky)
        return (yield from self._tiles_into(surface, take, 8, packed, timing))

    def _screens_reply(self):
        found = []
        for _ in range(struct.unpack(">H", (yield 2))[0]):
            handle, w, h, depth, flags, size = struct.unpack(">IHHHHH", (yield 14))
            found.append({"handle": handle, "width": w, "height": h, "depth": depth,
                          "front": bool(flags & 1), "workbench": bool(flags & 2),
                          "rtg": bool(flags & 4), "ham": bool(flags & 8),
                          # None: an amigentd before 1.5.0 doesn't say what is on display
                          "display": bool(flags & DISPLAY_KNOWN),
                          "chip_shown": bool(flags & CHIP_SHOWN) if flags & DISPLAY_KNOWN else None,
                          "in_view": bool(flags & IN_VIEW) if flags & DISPLAY_KNOWN else None,
                          "foreign_view": bool(flags & FOREIGN_VIEW) if flags & DISPLAY_KNOWN else None,
                          "view_pictured": bool(flags & VIEW_PICTURED),
                          "title": (yield size).decode("iso-8859-1") if size else ""})
            if flags & MODES_KNOWN:
                mode, n = struct.unpack(">IB", (yield 5))
                found[-1].update(mode=mode, mode_name=(yield n).decode("iso-8859-1") if n else "")
        return found

    def _drive(self, parser):
        """Feed a reply parser straight from the socket."""
        try:
            need = next(parser)
            while True:
                need = parser.send(self._exact(need))
        except StopIteration as done:
            return done.value

    def _notify(self, event: str, payload) -> None:
        for listener in self.listeners:
            try:
                listener(event, payload)
            except Exception:
                pass  # a broken viewer must not break the client

    def check_size(self) -> None:
        """Ask for the front screen's size again; a new size starts a fresh picture."""
        self._apply_size(*self._retry(self._info))

    def close(self) -> None:
        if self._sock:
            self._sock.close()
        self._sock = None

    def _exact(self, n: int) -> bytes:
        assert self._sock
        data = bytearray()
        while len(data) < n:
            chunk = self._sock.recv(min(n - len(data), 65536))
            if not chunk:
                raise AmigentdError("connection closed by amigentd")
            data += chunk
        return bytes(data)

    def _send(self, cmd: int, arg: int = 0, a: int = 0, b: int = 0, c: int = 0, d: int = 0) -> None:
        assert self._sock
        self._sock.sendall(struct.pack(">BBHHHH", cmd, arg, a, b, c, d))

    def _retry(self, fn):
        """Run fn, reconnecting once: the service may have dropped an idle link."""
        if not self._sock:
            self.connect()
        try:
            result = fn()
        except AmigentdRefused:
            raise
        except (OSError, AmigentdError, AssertionError):
            if self.protocol < 2 and time.monotonic() - self._last_used < 100:
                # Old amigentd: not the idle timeout, so another client took over
                # and may have received tiles our picture is missing.
                self.drop_picture()
            self.connect()
            result = fn()
        self._last_used = time.monotonic()
        return result

    def _hands(self, arg: int = turns.ASK) -> turns.Report:
        """HANDS on this connection (amigentd 1.8.0): name it, or ask whose turn it is."""
        raw = turns.payload()
        self._send(turns.HANDS, arg, len(raw))
        assert self._sock
        self._sock.sendall(raw)
        size = struct.unpack(">I", self._exact(4))[0]
        return turns.parse(self._exact(size).decode("latin-1").splitlines())

    def _refused(self) -> turns.TurnRefused:
        """Mouse and keys answered 3: ask amigentd why, in words."""
        transient = False
        try:
            report = self._hands(turns.ASK)
            text = report.message or "busy: not this connection's turn"
            # Free again by the time we asked: the person's moment is over, so try again.
            transient = not report.message and report.state in ("free", "turn")
        except (OSError, AmigentdError):
            text = "busy: not this connection's turn"
        err = turns.TurnRefused(text, turns.REFUSED)
        err.transient = transient
        return err

    def _ok(self, *args) -> None:
        def call():
            self._send(*args)
            answer = self._exact(1)
            if answer == bytes([turns.REFUSED]) and self.protocol >= turns.HANDS_PROTOCOL:
                raise self._refused()
            if answer != b"\0":
                raise AmigentdRefused(f"command {args[0]} refused")

        turns.patient(lambda: self._retry(call))  # the person at the Amiga goes first

    def ping(self) -> None:
        self._ok(CMD_PING)

    def _once(self, fn):
        """For requests that must not be repeated: a broken link closes the socket."""
        if not self._sock:
            self.connect()
        try:
            return fn()
        except (OSError, AmigentdError):
            self.close()  # a late reply must not be taken for the next command's
            raise

    def put(self, path: str, data: bytes) -> None:
        """Store a file; needs amigentd started with SETUP."""
        raw = path.encode("iso-8859-1")

        def call():
            self._send(CMD_PUT, 0, len(raw), 0, len(data) >> 16, len(data) & 0xFFFF)
            self._sock.sendall(raw + data)
            return self._exact(1)

        if self._once(call) != b"\0":
            raise AmigentdRefused(f"could not write {path}")

    def run(self, command: str) -> int:
        """Run a command line and return its code; needs SETUP."""
        raw = command.encode("iso-8859-1")

        def call():
            self._send(CMD_RUN, 0, len(raw))
            self._sock.sendall(raw)
            return self._exact(1)[0]

        return self._once(call)

    def end_setup(self) -> None:
        self._ok(CMD_SETUP_END)

    def poll(self, x: int = 0, y: int = 0, w: int | None = None, h: int | None = None) -> int:
        """Fetch the changed tiles of a region into the picture; returns how many.

        Listeners get the tiles as (x, y, w, h, data) with data as sent.
        """

        def call():
            region = (x, y, w or self.width, h or self.height)
            force = not self.has_picture() or bool(self._missing)
            if force:
                self.drop_picture()
                region = (0, 0, self.width, self.height)  # a new picture needs everything
            tiles: list = []
            try:
                arg = self.frame_arg(force)
                asked = time.perf_counter()  # nothing else in flight: the Amiga starts now
                self._send(CMD_FRAME, arg, *region)
                timing = (lambda: asked, time.perf_counter)
                self._drive(self._frame_reply(tiles.append, self.planar, self.frame_packed(arg), timing))
            except (OSError, AmigentdError):
                self.drop_picture()  # the service has moved on, ours is incomplete
                raise
            self._take_tiles(tiles)
            return len(tiles)

        return self._retry(call)

    def can_wait(self) -> bool:
        """Does this amigentd hold a frame until something changed (FRAME_WAIT)?"""
        return self.planar and self.protocol >= WAIT_PROTOCOL

    def frame_arg(self, force: bool, busy: bool = False, light: bool = False) -> int:
        """busy: the person at the remote desktop is at work, so in colour "auto"
        a tile of many colours may come as RGB332 now and exact later. light: the line
        is fast, so packing changes hard would cost the Amiga more than it saves."""
        arg = int(force) | (FRAME_PLANAR if self.planar else 0)
        if self.planar and self.colour != "fast":
            arg |= FRAME_FULL_COLOUR | (FRAME_LOSSY if busy and self.colour == "auto" else 0)
        if self.planar and self.protocol >= PACK_PROTOCOL:
            if light and not force:
                return arg | (FRAME_LIGHT if self.protocol >= WAIT_PROTOCOL else 0)
            arg |= FRAME_DEFLATE.get(self.packing().frame_level(), 0)
        return arg

    def frame_packed(self, arg: int) -> bool | None:
        """Whether a frame asked with arg comes packed; None when packing is not in play."""
        if not (self.planar and self.protocol >= PACK_PROTOCOL) or arg & FRAME_LIGHT == FRAME_LIGHT:
            return None
        return any(arg & bit for bit in FRAME_DEFLATE.values())

    def packing(self) -> pack.Policy:
        """The Amiga's packing policy, shared with the command channel that learns its rates."""
        if self.policy is None:
            self.policy = pack.policy_for(self.host)
        return self.policy

    def capture(self, x: int = 0, y: int = 0, w: int | None = None,
                h: int | None = None) -> Image.Image:
        """Return a region, transferring only tiles changed since the last call."""
        self._retry(lambda: self._apply_size(*self._info()))  # the front screen may have changed
        if not self.has_picture() or self._missing:
            self.poll()
        else:
            self.poll(x, y, w, h)  # tiles elsewhere wait in amigentd for later
        w, h = w or self.width - x, h or self.height - y
        if self._planes is not None:
            return self._planes.image(x, y, w, h)
        return self._paint().crop((x, y, x + w, y + h)).convert("RGB")

    def snapshot(self) -> Image.Image | None:
        """The picture as of the last poll, without asking the Amiga; black where tiles are due."""
        return self._paint()

    def move(self, x: int, y: int) -> None:
        """Put the pointer at x, y; points off the screen go to its nearest edge
        (a window partly outside the screen gives such coordinates)."""
        x, y = int(x), int(y)
        w, h = self.width, self.height  # of the last picture: another screen may be in front now
        if w and h and (x >= w or y >= h) and self.protocol >= 2:
            try:
                front = next((s for s in self.screens() if s["front"]), None)
                if front:
                    w, h = front["width"], front["height"]
            except (AmigentdError, OSError):
                pass
        hi_x = w - 1 if w else 0xFFFF
        hi_y = h - 1 if h else 0xFFFF
        self._ok(CMD_MOVE, 0, max(0, min(x, hi_x)), max(0, min(y, hi_y)))

    def button(self, name: str, down: bool, hardware: bool = False) -> None:
        mask = BUTTONS[name]
        if hardware:
            self.hardware_buttons(self._hw_buttons | mask if down else self._hw_buttons & ~mask)
            return
        self.set_buttons(self._buttons | mask if down else self._buttons & ~mask)

    def set_buttons(self, mask: int) -> None:
        before, self._buttons = self._buttons, mask & 7
        self._press(self._buttons & ~before, self._buttons)

    def hardware_buttons(self, mask: int) -> None:
        """Left and right through the mouse port's own pins (amigentd 1.8.0), for
        programs that read the hardware: ProTracker, games, demos."""
        if not self._sock:
            self.connect()
        if self.protocol < turns.HANDS_PROTOCOL:
            raise AmigentdError("clicks through the mouse port need amigentd 1.8.0; run amigent-setup --update")
        before, self._hw_buttons = self._hw_buttons, mask & 3
        self._press(self._hw_buttons & ~before, self._hw_buttons | HARDWARE_BUTTONS)

    def _press(self, pressed: int, arg: int) -> None:
        """Send a button state; a press is noted for the replay (trail.py), a release is not."""
        if not pressed:
            self._ok(CMD_BUTTON, arg)
            return
        log = trail.of(self.host)
        entry = log.press()
        try:
            self._ok(CMD_BUTTON, arg)
        except (turns.TurnRefused, AmigentdRefused):
            log.drop(entry)
            raise
        log.confirm(entry, now=True)

    def rawkey(self, code: int, down: bool, qualifier: int = 0) -> None:
        self._ok(CMD_RAWKEY, int(down), code & 0x7F, qualifier)

    def char(self, ch: str, qualifier: int = 0) -> bool:
        """Type one character through the Amiga's keymap; False if it has no key for it."""
        if ord(ch) >= 256:
            return False
        try:
            self._ok(CMD_CHAR, 0, ord(ch), qualifier)
        except AmigentdRefused:
            return False
        return True  # a turn refused raises turns.TurnRefused

    def click(self, x: int, y: int, button: str = "left", double: bool = False,
              hardware: bool = False) -> None:
        self.move(x, y)
        time.sleep(0.05)
        hold = 0.08 if hardware else 0.05  # the pins are read once a frame
        for _ in range(2 if double else 1):
            self.button(button, True, hardware)
            time.sleep(hold)
            self.button(button, False, hardware)
            time.sleep(hold)

    def drag(self, x1: int, y1: int, x2: int, y2: int, button: str = "left",
             relative: bool | None = None) -> None:
        """relative=True: the way there only as mouse movement in small steps, for
        programs that follow the mouse themselves (ProTracker 4 moves its window only so).
        relative=False: one jump of the pointer, as before 1.3.0.
        None (default): mouse movement, then a jump to the exact end if the pointer
        isn't there. A single jump (IECLASS_NEWPOINTERPOS) puts the pointer at the end
        but window drag bars and size gadgets on OS 3.2 stay put: they follow mouse
        movement (RAWMOUSE) with the button held, as menus and icons need not."""
        if relative is None:
            if not self._sock:
                self._retry(lambda: None)  # connect: the protocol decides
            if self.protocol < 2:
                relative = False  # no mouse deltas before protocol 2
        dx, dy = x2 - x1, y2 - y1
        if relative is not False:
            dx, dy = self.calibrate_walk(x1, y1, dx, dy)
        self.move(x1, y1)
        time.sleep(0.05)
        self.button(button, True)
        try:
            time.sleep(0.1)
            if relative is False:
                self.move(x2, y2)
            else:
                self.walk_relative(dx, dy)
                time.sleep(0.05)
                at = self.pointer()
                if relative is None and (at is None or abs(at[0] - x2) > 1 or abs(at[1] - y2) > 1):
                    self.move(x2, y2)  # icons and menus go by where the pointer is
            time.sleep(0.05)
        finally:
            self.button(button, False)  # letting go is always allowed, also when a move was refused

    def calibrate_walk(self, x: int, y: int, dx: int, dy: int, rounds: int = 3) -> tuple[int, int]:
        """The distance to walk so that the pointer really covers dx, dy.

        Mouse acceleration depends on the step size and isn't the same across and
        down, so no fixed factor fits. Walk the way with the button up from the start,
        see where the pointer got, scale, try again. While a drag bar or size gadget
        is held, Intuition's pointer position can't be trusted for a correction; the
        same steps without the button cover the same distance. Unchanged when the
        pointer position can't be read (amigentd before 1.3.0)."""
        want_x, want_y = dx, dy
        if self.pointer() is None:
            return want_x, want_y
        for _ in range(rounds):
            self.move(x, y)
            time.sleep(0.05)
            start = self.pointer()
            if start is None:
                return want_x, want_y
            self.walk_relative(dx, dy)
            time.sleep(0.05)
            end = self.pointer()
            if end is None:
                return want_x, want_y
            got_x, got_y = end[0] - start[0], end[1] - start[1]
            if abs(got_x - want_x) <= 1 and abs(got_y - want_y) <= 1:
                break
            if got_x and want_x:
                dx = round(dx * want_x / got_x)
            elif want_x and not got_x:
                dx = want_x  # stuck at an edge: keep it plain
            if got_y and want_y:
                dy = round(dy * want_y / got_y)
            elif want_y and not got_y:
                dy = want_y
        return dx, dy

    # protocol 2: screens, true colour, relative mouse, the GUI as data

    def _need(self, version: int) -> None:
        if not self._sock:
            self._retry(lambda: None)  # connect, once more if another client cut in
        if self.protocol < version:
            raise AmigentdError(f"amigentd on the Amiga speaks protocol {self.protocol}, this needs "
                                f"{version}; run amigent-setup --update")

    def _text(self, cmd: int, a: int = 0, b: int = 0, arg: int = 0) -> list[list[str]]:
        def call():
            self._send(cmd, arg, a, b)
            size = struct.unpack(">I", self._exact(4))[0]
            return self._exact(size).decode("iso-8859-1")

        self._need(2)
        return [line.split("\t") for line in self._retry(call).splitlines() if line]

    def screens(self) -> list[dict]:
        """All Intuition screens, front to back."""
        def call():
            self._send(CMD_SCREENS, 1)  # 1: with the modes; older amigentd ignores it
            return self._drive(self._screens_reply())

        self._need(2)
        return self._retry(call)

    def screen_to_front(self, handle: int) -> bool:
        self._need(2)

        def call():
            self._send(CMD_SCREEN_FRONT, 0, handle >> 16 & 0xFFFF, handle & 0xFFFF)
            answer = self._exact(1)
            if answer == bytes([turns.REFUSED]) and self.protocol >= turns.HANDS_PROTOCOL:
                raise self._refused()
            return answer == b"\0"

        return turns.patient(lambda: self._retry(call))

    def capture_screen(self, screen: dict, region: tuple | None = None) -> Image.Image:
        """The whole of a screen from screens(), in front or not, in full colour.

        Needs an amigentd that can aim FRAME_RGB (DISPLAY_KNOWN in SCREENS; an older
        one would take the aim for SCREEN_FRONT and bring the screen forward).
        FRAME_RGB reads that screen's bitmap; the front picture and its tiles stay."""
        if not screen.get("display"):
            raise AmigentdError("amigentd on the Amiga can only picture the front screen; "
                                "run amigent-setup --update, or bring it to the front with "
                                "amiga_screen_front")
        try:
            box = region or (0, 0, screen["width"], screen["height"])
            return self.capture_rgb(*box, aim=screen["handle"])
        finally:
            try:
                self._ok(CMD_SCREEN_FRONT, AIM, 0, 0)
            except (AmigentdError, OSError):
                pass  # a new connection starts aimed at the front anyway

    def capture_rgb(self, x: int, y: int, w: int, h: int, aim: int = 0) -> Image.Image:
        """A region in full colour, fetched packed in pieces of at most RGB_AREA pixels.

        aim: a screen handle; each piece aims at it first, so a new connection
        on the way can't hand back the front screen instead."""
        if w < 1 or h < 1 or x < 0 or y < 0 or x + w > 0xFFFF or y + h > 0xFFFF:
            raise AmigentdError(f"no such region: {w}x{h} at ({x},{y}); width and height must be "
                                "at least 1, x and y at least 0")
        self._need(2)
        picture = Image.new("RGB", (w, h))
        piece_w = min(w, RGB_AREA)
        piece_h = max(1, RGB_AREA // piece_w)
        for top in range(0, h, piece_h):
            for left in range(0, w, piece_w):
                pw, ph = min(piece_w, w - left), min(piece_h, h - top)

                def call():
                    if aim:
                        self._send(CMD_SCREEN_FRONT, AIM, aim >> 16 & 0xFFFF, aim & 0xFFFF)
                        if self._exact(1) != b"\0":
                            raise AmigentdRefused("that screen has just closed")
                    self._send(CMD_FRAME_RGB, 1, x + left, y + top, pw, ph)
                    gw, gh, size = struct.unpack(">HHI", self._exact(8))
                    return gw, gh, self._exact(size)

                gw, gh, data = self._retry(call)
                if gw and gh:
                    picture.paste(Image.frombytes("RGB", (gw, gh), unpack_rgb(data, gw * gh)),
                                  (left, top))
        return picture

    def pointer(self) -> tuple[int, int] | None:
        """Where Intuition has the pointer on the front screen, or None from an
        amigentd before 1.3.0."""
        for f in self._text(CMD_UITREE, arg=1):
            if f[0] == "S" and len(f) >= 8:
                return int(f[6]), int(f[7])
        return None

    def mickeys_per_pixel(self) -> tuple[float, float]:
        """Mouse counts per screen pixel. Intuition counts chipset screens in hires
        interlace units: lores takes two across, a screen without interlace two down,
        superhires half. Graphics card screens count one to one."""
        if not self.planar or not self.width or not self.height:
            return 1.0, 1.0
        fx = 2.0 if self.width <= 400 else 0.5 if self.width >= 1000 else 1.0
        fy = 2.0 if self.height < 360 else 1.0
        return fx, fy

    def walk_relative(self, dx: int, dy: int) -> None:
        """A distance in screen pixels as mouse movement in small steps."""
        fx, fy = self.mickeys_per_pixel()
        dx, dy = round(dx * fx), round(dy * fy)
        steps = max(1, -(-max(abs(dx), abs(dy)) // DRAG_STEP))
        done_x = done_y = 0
        for i in range(1, steps + 1):
            sx, sy = dx * i // steps - done_x, dy * i // steps - done_y
            self.move_relative(sx, sy)
            done_x, done_y = done_x + sx, done_y + sy
            time.sleep(0.03)

    def settle_pointer(self, x: int, y: int, rounds: int = 6) -> tuple[int, int] | None:
        """Correct mouse acceleration: read where the pointer is and walk the rest.
        Returns where it ended, or None when amigentd can't tell."""
        at = None
        for _ in range(rounds):
            time.sleep(0.05)
            at = self.pointer()
            if at is None or (abs(at[0] - x) <= 1 and abs(at[1] - y) <= 1):
                return at
            self.walk_relative(x - at[0], y - at[1])
        return at

    def move_relative(self, dx: int, dy: int, hardware: bool = False) -> None:
        """Mouse movement as deltas, for programs that ignore where the pointer is put.

        hardware=True (amigentd 1.8.0) moves the mouse port's own counters, for
        programs that read them (JOY0DAT): steps of 4 counts, one a frame."""
        self._need(2)
        if hardware:
            if self.protocol < turns.HANDS_PROTOCOL:
                raise AmigentdError("mouse moves through the mouse port need amigentd 1.8.0; "
                                    "run amigent-setup --update")
            if not (-HARDWARE_MOVE_MAX <= dx <= HARDWARE_MOVE_MAX and -HARDWARE_MOVE_MAX <= dy <= HARDWARE_MOVE_MAX):
                raise AmigentdError(f"a move through the mouse port is at most {HARDWARE_MOVE_MAX} counts a way")
        self._ok(CMD_MOVE_REL, HARDWARE_MOVE if hardware else 0, dx & 0xFFFF, dy & 0xFFFF)

    def window_layout(self, handle: int = 0) -> list[dict]:
        """The screen, its windows front to back with their size limits, and only
        their system gadgets: what a remote desktop needs to drag windows itself
        (amigentd 1.8.0; older ones give no limits and no gadgets)."""
        return self._tree(handle, 6)

    def window_box(self, window: str | int, dx: int, dy: int, size: bool = False,
                   person: bool = False) -> None:
        """Move a window by dx, dy, or with size=True make it that much wider and
        taller, in one step: as a drag of its drag bar or size gadget would,
        kept on the screen and within the window's limits (amigentd 1.8.0)."""
        handle = int(window, 16) if isinstance(window, str) else int(window)
        self._need(FULL_COLOUR_PROTOCOL)
        arg = (1 if size else 0) | (WINDOW_PERSON if person else 0)
        self._ok(CMD_WINDOW_BOX, arg, handle >> 16 & 0xFFFF, handle & 0xFFFF, dx & 0xFFFF, dy & 0xFFFF)

    def windows(self, handle: int = 0) -> list[dict]:
        """The screen and its windows, front to back, without the gadgets. owner is the
        address of the task a window belongs to, 0 when not known (amigentd before 1.7.0,
        which sends the gadgets too)."""
        return [i for i in self._tree(handle, 2) if i["kind"] != "gadget"]

    def ui_tree(self, handle: int = 0) -> list[dict]:
        """A screen (the front one by default), its windows and their gadgets, with
        screen coordinates. amigentd before 1.3.0, or a handle that has gone, answers
        with the front screen: the screen item's handle tells."""
        return self._tree(handle)

    def _tree(self, handle: int, arg: int = 0) -> list[dict]:
        items = []
        for f in self._text(CMD_UITREE, handle >> 16, handle & 0xFFFF, arg=arg):
            if f[0] == "S" and len(f) >= 5:
                # from amigentd 1.3.0 a sixth field: m a menu is open, h windows are held back
                hold = f[5][:1] if len(f) >= 6 else ""
                items.append({"kind": "screen", "handle": int(f[1], 16), "width": int(f[2]),
                              "height": int(f[3]), "title": f[4],
                              "held": {"m": "menu", "h": "held"}.get(hold, "")})
                if len(f) >= 8:  # from amigentd 1.3.0: where Intuition has the pointer
                    items[-1]["mouse"] = (int(f[6]), int(f[7]))
            elif f[0] == "W" and len(f) >= 8:
                items.append({"kind": "window", "id": f[1], "x": int(f[2]), "y": int(f[3]),
                              "w": int(f[4]), "h": int(f[5]), "active": "a" in f[6],
                              "title": f[7], "owner": int(f[8], 16) if len(f) >= 9 else 0})
                if len(f) >= 13:  # from amigentd 1.8.0 with arg 6: the size limits
                    items[-1]["min"] = (int(f[9]), int(f[10]))
                    items[-1]["max"] = (int(f[11]), int(f[12]))
            elif f[0] == "G" and len(f) >= 10:
                items.append({"kind": "gadget", "window": f[1], "id": f[2], "x": int(f[3]),
                              "y": int(f[4]), "w": int(f[5]), "h": int(f[6]), "type": f[7],
                              "disabled": "d" in f[8], "selected": "s" in f[8], "label": f[9]})
        return items

    def held(self) -> str:
        """What holds Intuition up: "menu" (one is open), "held" (new windows wait, as
        behind a popup left open) or "" for nothing, or for an amigentd before 1.3.0."""
        return next((i["held"] for i in self.ui_tree() if i["kind"] == "screen"), "")

    def right_held(self) -> bool:
        """Is the right button down because this client pressed it?"""
        return bool(self._buttons & 2)

    def menus(self) -> list[dict]:
        """Menu strip of the active window with the boxes where titles and items appear."""
        items = []
        for f in self._text(CMD_MENUS):
            kind = {"M": "menu", "I": "item", "U": "sub"}.get(f[0])
            if not kind:
                continue
            index = {"M": 2, "I": 3, "U": 4}[f[0]]
            if len(f) < index + (6 if kind == "menu" else 7):
                continue
            path = [int(v) for v in f[1:index]]
            x, y, w, h = (int(v) for v in f[index:index + 4])
            flags = f[index + 4]
            entry = {"kind": kind, "path": path, "x": x, "y": y, "w": w, "h": h,
                     "enabled": "e" in flags, "checked": "c" in flags}
            if kind == "menu":
                entry["text"] = f[index + 5]
            else:
                entry["key"], entry["text"] = f[index + 5], f[index + 6]
            items.append(entry)
        return items

    def changed_since(self, since: float, x: int = 0, y: int = 0, w: int | None = None,
                      h: int | None = None) -> int:
        """Tiles received after since that touch the region, whoever asked for them."""
        right, bottom = x + (w or self.width), y + (h or self.height)
        return sum(1 for t, tx, ty, tw, th in list(self.changes)
                   if t > since and tx < right and tx + tw > x and ty < bottom and ty + th > y)

    def type_text(self, text: str) -> None:
        """Type text; the keystrokes go out in batches and are answered together."""
        commands = []
        for ch in text:
            if ch == "\n":
                code = RAWKEYS["return"]
                commands += [(CMD_RAWKEY, 1, code, 0), (CMD_RAWKEY, 0, code, 0)]
            elif ord(ch) < 256:
                commands.append((CMD_CHAR, 0, ord(ch), 0))
        start = 0
        patience = time.monotonic() + turns.PERSON_PATIENCE
        while start < len(commands):
            batch = commands[start:start + 64]

            def call():
                self._sock.sendall(b"".join(struct.pack(">BBHHHH", c, a, x, y, 0, 0)
                                            for c, a, x, y in batch))
                answers = self._exact(len(batch))  # characters the keymap lacks just answer 1
                if turns.REFUSED in answers and self.protocol >= turns.HANDS_PROTOCOL:
                    done = answers.index(turns.REFUSED)
                    err = self._refused()
                    err.done = done
                    raise err
                return len(batch)

            try:
                start += self._retry(call)
            except turns.TurnRefused as e:  # the person came in halfway: wait, then go on from there
                start += getattr(e, "done", 0)
                if not e.passing() or time.monotonic() > patience:
                    typed = sum(1 for c, a, *_ in commands[:start] if c == CMD_CHAR or a == 0)
                    raise turns.TurnRefused(f"{e}. {typed} of {len(text)} characters were typed; "
                                            f"type only the rest", e.code) from None
                turns.sleep(min(max(e.wait_hint(), 1.0), 5.0))

    def press(self, combo: str) -> None:
        """Press a combination such as 'lamiga+n', 'return' or 'shift+f1'."""
        *mods, key = combo.lower().split("+")
        qualifier = 0
        for mod in mods:
            qualifier |= QUALIFIERS[mod]
        if key in RAWKEYS:
            self.rawkey(RAWKEYS[key], True, qualifier)
            self.rawkey(RAWKEYS[key], False, qualifier)
        else:
            self.char(key, qualifier)


class Pipeline:
    """Commands out back to back, answers read in order as they trickle in.

    amigentd serves one command after the other and answers in that order, so a
    queue of reply parsers, one per command sent, is all the bookkeeping there
    is. No round trip per command: on a plipbox that's the difference between
    a mouse and a slideshow. The socket stays non-blocking while the pipeline
    lives; close() hands it back as it was.
    """

    def __init__(self, screen: Amigentd, on_tiles=None):
        self.screen = screen
        self.sock = screen._sock
        self.on_tiles = on_tiles
        self.out = bytearray()
        self.inbuf = bytearray()
        self.waiting: deque = deque()  # [parser, bytes wanted, kind]
        self.frames = self.inputs = self.moves = 0
        self.waits = 0  # frames among them asked with FRAME_WAIT
        self.last_wait = 0  # what asked was right after the newest of them
        self.asked = 0  # commands sent, to tell whether one came after another
        self.held_buttons = 0
        self.heard = time.monotonic()
        # perf_counter of the last bytes read, and of the read that ended the last
        # answer: the Amiga works through requests in order, so the next one can't
        # have started before that answer was out
        self.got_at = self.done_at = time.perf_counter()
        self.service = 0.0  # seconds the frame that just ended took, its turn in the queue left out
        self.at_work = 0.0  # the same without the round trip, as far as that was not filled by others
        self.rtt = 0.0  # seconds, set by whoever knows
        self._tiles: list = []
        self.sock.settimeout(0.0)

    def close(self) -> None:
        if self.sock is self.screen._sock:
            self.sock.settimeout(self.screen.timeout)

    def busy(self) -> bool:
        return bool(self.waiting or self.out)

    @property
    def waiting_on(self) -> bool:
        """Is a waiting frame the last thing asked, so that nothing has ended it yet?"""
        return self.waits > 0 and self.asked == self.last_wait

    def prompt(self) -> bool:
        """Will a command sent now be answered at once? A waiting frame gives way to it."""
        return not self.out and len(self.waiting) == self.waits

    def _ask(self, kind: str, parser, cmd: int, arg: int = 0, a: int = 0, b: int = 0, c: int = 0,
             d: int = 0) -> None:
        self.out += struct.pack(">BBHHHH", cmd, arg, a, b, c, d)
        self.waiting.append([parser, next(parser), kind])
        self.asked += 1
        if kind == "frame":
            self.frames += 1
        elif kind != "other":
            self.inputs += 1
            self.moves += kind == "move"

    def command(self, cmd: int, arg: int = 0, x: int = 0, y: int = 0, on_reply=None,
                person: bool = False) -> None:
        """Input and other one-byte answers; on_reply(ok, seconds) once it's back.

        person: a person at the remote desktop did this. amigentd 1.8.0 lets a
        person always act, and holds the agents back a moment after (see turns)."""
        sent = time.perf_counter()
        log = entry = None
        if cmd == CMD_BUTTON:  # the page sends the whole mask: a new bit is a press
            held, self.held_buttons = self.held_buttons, arg & 7
            if self.held_buttons & ~held:
                log = trail.of(self.screen.host)
                entry = log.press()

        def parse():
            ok = (yield 1) == b"\0"
            if entry:
                (log.confirm if ok else log.drop)(entry)
            if on_reply:
                on_reply(ok, time.perf_counter() - sent)

        self._ask("move" if cmd in (CMD_MOVE, CMD_MOVE_REL) else "input", parse(), cmd, arg, x, y, 0,
                  turns.INPUT_PERSON if person else 0)

    def info(self) -> None:
        def parse():
            self.screen._apply_size(*self.screen._note_info((yield 8)))

        self._ask("other", parse(), CMD_INFO)

    def screens(self, done) -> None:
        def parse():
            done((yield from self.screen._screens_reply()))

        self._ask("other", parse(), CMD_SCREENS, 1)

    def window_layout(self, done) -> None:
        """UITREE with arg 6: windows, their limits and system gadgets, as text."""
        def parse():
            size = struct.unpack(">I", (yield 4))[0]
            text = (yield size).decode("iso-8859-1") if size else ""
            done([line.split("\t") for line in text.splitlines() if line])

        self._ask("other", parse(), CMD_UITREE, 6)

    def window_box(self, handle: int, dx: int, dy: int, size: bool, on_reply=None) -> None:
        """WINDOW_BOX as a person's input: one drag of a window, done at once."""
        sent = time.perf_counter()

        def parse():
            ok = (yield 1) == b"\0"
            if on_reply:
                on_reply(ok, time.perf_counter() - sent)

        self._ask("input", parse(), CMD_WINDOW_BOX, (1 if size else 0) | WINDOW_PERSON,
                  handle >> 16 & 0xFFFF, handle & 0xFFFF, dx & 0xFFFF, dy & 0xFFFF)

    def frame(self, x: int, y: int, w: int, h: int, force: bool = False, on_done=None,
              busy: bool = False, wait: bool = False, light: bool = False) -> None:
        """Ask for a region; tiles reach the picture as each one lands.

        wait: amigentd answers when something in it changed, at the latest after a
        second, or as soon as any command follows (protocol 8). One at a time, but the
        next may go out right behind such a command: that one has ended the wait."""
        arg = self.screen.frame_arg(force, busy, light)
        packed = self.screen.frame_packed(arg)
        if wait:
            assert not force and not self.waiting_on and self.screen.can_wait()
            arg |= FRAME_WAIT
            packed = None  # how long it took says nothing about packing
            self.waits += 1
        asked = time.perf_counter()
        timing = (lambda: max(asked, self.done_at), lambda: self.got_at)

        def parse():
            result = yield from self.screen._frame_reply(self._landed, self.screen.planar, packed, timing)
            if wait:
                self.waits -= 1
            self.service = self.got_at - max(asked, self.done_at)
            self.at_work = max(0.0, self.got_at - max(asked + self.rtt, self.done_at))
            if on_done:
                on_done(*result)

        self._ask("frame", parse(), CMD_FRAME, arg, x, y, w, h)
        if wait:
            self.last_wait = self.asked

    def _landed(self, tile) -> None:
        self._tiles.append(tile)  # the list is swapped per round, so no bound .append

    def pump(self, timeout: float, bell=None) -> None:
        """One round: write what fits, read what came, hand out what's complete."""
        sock = self.sock
        pending = getattr(sock, "pending", None)  # TLS keeps decrypted bytes select can't see
        if self.out:
            self._write()
        if pending and pending():
            readable = [sock]
        else:
            watch = [sock] + ([bell] if bell is not None else [])
            readable, writable, _ = select.select(watch, [sock] if self.out else [], [], timeout)
            if writable:
                self._write()
        if sock in readable:
            try:
                data = sock.recv(65536)
            except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                data = None
            if data == b"":
                raise AmigentdError("connection closed by amigentd")
            if data:
                self.heard = time.monotonic()
                self.got_at = time.perf_counter()
                self.inbuf += data
                self._parse()
        if self.waiting and time.monotonic() - self.heard > self.screen.timeout:
            raise AmigentdError("amigentd stopped answering")
        if self._tiles:
            tiles, self._tiles = self._tiles, []
            if self.on_tiles:  # first: it may want to know which tiles are news
                show = self.on_tiles(tiles)  # and may keep some back for a moment
                tiles = tiles if show is None else show
            self.screen._take_tiles(tiles)
        elif self.screen._planes is not None and self.screen._planes.repaint:
            self.screen._take_tiles([])  # a new palette and nothing else

    def _write(self) -> None:
        try:
            sent = self.sock.send(self.out)
        except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            return
        del self.out[:sent]

    def _parse(self) -> None:
        buf = self.inbuf
        at = 0
        while self.waiting:
            entry = self.waiting[0]
            need = entry[1]
            if len(buf) - at < need:
                break
            chunk = bytes(buf[at:at + need])
            at += need
            try:
                entry[1] = entry[0].send(chunk)
            except StopIteration:
                self.done_at = self.got_at
                self.waiting.popleft()
                kind = entry[2]
                if kind == "frame":
                    self.frames -= 1
                elif kind != "other":
                    self.inputs -= 1
                    self.moves -= kind == "move"
        del buf[:at]
