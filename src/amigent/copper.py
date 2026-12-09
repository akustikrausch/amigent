"""A program's own display, rebuilt from its copper list.

Programs that drive the chipset themselves (ProTracker, many games and demos)
write their copper list's address straight into COP1LC: GfxBase->ActiView stays
empty and no Intuition screen holds their picture. COP1LC and the bitplane
pointers cannot be read back, but the copper list itself lies in the program's
chip memory. This finds it in the chip hunks of the running program, plays it
through line by line as the copper does (bitplane pointers, BPLCON0, modulos,
display window and fetch, colour registers, COPJMP to a second list) and reads
the bitplanes it points at. Copper colour changes come out right, sprites do
not appear, and of the horizontal WAIT position only the line counts.

Everything is read with PEEK, so amigentd needs nothing new; reading is all it
does. Which list runs is a good guess, not a certainty: a program with two
lists for double buffering may show the other frame.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

CHIP_END = 0x200000  # chip RAM ends here on every Amiga
END = 0xFFFFFFFE  # the copper's end of list (WAIT for a line that never comes)
MAX_INSTRUCTIONS = 20000
MAX_SCAN = 1 << 20  # bytes of chip hunks searched at most
LINES = 313  # a PAL frame; NTSC ends earlier on its own

BPLCON0, BPLCON3 = 0x100, 0x106
BPL1MOD, BPL2MOD = 0x108, 0x10A
DIWSTRT, DIWSTOP, DDFSTRT, DDFSTOP = 0x8E, 0x90, 0x92, 0x94
COP1LCH, COP1LCL, COP2LCH, COP2LCL, COPJMP1, COPJMP2 = 0x80, 0x82, 0x84, 0x86, 0x88, 0x8A
BPLPT = 0xE0  # BPL1PTH; eight high/low pairs up to 0xFE
COLOR00, COLOR31 = 0x180, 0x1BE


class CopperError(Exception):
    """No copper list found, or one that shows nothing."""


@dataclass
class Found:
    start: int
    score: int  # bitplane pointer and colour moves: the richer list is the display


def _instruction_ok(a: int, b: int) -> bool:
    """A MOVE to a register a display list writes, or a WAIT/SKIP. Data rarely passes."""
    if a & 1:
        return (a, b) != (0xFFFF, 0xFFFF)
    return 0x80 <= a <= 0x1FE


def find_lists(data: bytes, base: int) -> list[Found]:
    """Copper lists in a block of chip memory: a run of instructions that ends in
    END, sets BPLCON0 with planes and at least one bitplane pointer."""
    found = []
    for off in range(0, len(data) - 3, 2):
        if data[off:off + 4] != b"\xff\xff\xff\xfe":
            continue
        o = off
        while o >= 4:
            a, b = struct.unpack_from(">HH", data, o - 4)
            if not _instruction_ok(a, b):
                break
            o -= 4
        planes = colours = 0
        con0 = False
        for i in range(o, off, 4):
            a, b = struct.unpack_from(">HH", data, i)
            if a & 1:
                continue
            if BPLPT <= a <= 0xFE:
                planes += 1
            elif COLOR00 <= a <= COLOR31:
                colours += 1
            elif a == BPLCON0 and b & 0x7010:
                con0 = True
        if con0 and planes and all(f.start != base + o for f in found):
            found.append(Found(base + o, planes * 4 + colours))
    return found


class Chip:
    """Chip RAM through PEEK, in pages, fetched once."""

    PAGE = 4096

    def __init__(self, peek_many):
        self.peek_many = peek_many  # [(address, size)] -> [bytes or Exception]
        self.pages: dict[int, bytes] = {}

    def fetch(self, spans: list[tuple[int, int]]) -> None:
        want = sorted({p for a, n in spans for p in range(a // self.PAGE, (a + n - 1) // self.PAGE + 1)
                       if p not in self.pages and p * self.PAGE < CHIP_END})
        runs: list[list[int]] = []
        for p in want:
            if runs and p == runs[-1][-1] + 1 and len(runs[-1]) < 16:
                runs[-1].append(p)
            else:
                runs.append([p])
        if not runs:
            return
        got = self.peek_many([(r[0] * self.PAGE, len(r) * self.PAGE) for r in runs])
        for r, data in zip(runs, got):
            if isinstance(data, Exception):
                data = bytes(len(r) * self.PAGE)  # outside exec's lists: shows black
            for i, p in enumerate(r):
                self.pages[p] = data[i * self.PAGE:(i + 1) * self.PAGE]

    def read(self, address: int, size: int) -> bytes:
        out = bytearray()
        while size > 0:
            page, off = divmod(address, self.PAGE)
            if address >= CHIP_END:
                out += bytes(size)
                break
            if page not in self.pages:
                self.fetch([(address, size)])
            chunk = self.pages.get(page, bytes(self.PAGE))[off:off + size]
            out += chunk
            address += len(chunk)
            size -= len(chunk)
        return bytes(out)


@dataclass
class State:
    regs: dict[int, int] = field(default_factory=lambda: {DIWSTRT: 0x2C81, DIWSTOP: 0x2CC1,
                                                          DDFSTRT: 0x38, DDFSTOP: 0xD0})
    ptr: list[int] = field(default_factory=lambda: [0] * 8)
    palette: list[int] = field(default_factory=lambda: [0] * 256)

    def move(self, reg: int, value: int) -> None:
        self.regs[reg] = value
        if BPLPT <= reg <= 0xFE:
            plane, low = divmod(reg - BPLPT, 4)
            old = self.ptr[plane]
            self.ptr[plane] = (old & 0xFFFF0000) | value if low else (value << 16) | (old & 0xFFFF)
        elif COLOR00 <= reg <= COLOR31:
            con3 = self.regs.get(BPLCON3, 0)
            index = ((con3 >> 13) & 7) * 32 + (reg - COLOR00) // 2
            r, g, b = (value >> 8) & 15, (value >> 4) & 15, value & 15
            old = self.palette[index]
            if con3 & 0x200:  # AGA LOCT: the low nibbles
                self.palette[index] = (old & 0xF0F0F0) | r << 16 | g << 8 | b
            else:
                self.palette[index] = (r * 17) << 16 | (g * 17) << 8 | b * 17

    @property
    def depth(self) -> int:
        con0 = self.regs.get(BPLCON0, 0)
        return min(8, ((con0 >> 12) & 7) | (8 if con0 & 0x10 else 0))

    @property
    def hires(self) -> bool:
        return bool(self.regs.get(BPLCON0, 0) & 0x8000)

    def fetch_bytes(self) -> int:
        start, stop = self.regs[DDFSTRT] & 0xFC, self.regs[DDFSTOP] & 0xFC
        if stop < start:
            return 0
        words = (stop - start) // 4 + 2 if self.hires else (stop - start) // 8 + 1
        return words * 2

    def window(self) -> tuple[int, int, int]:
        """First line, last line + 1, width in pixels."""
        start, stop = self.regs[DIWSTRT], self.regs[DIWSTOP]
        v0, v1 = start >> 8, stop >> 8
        if v1 < 0x80:
            v1 += 0x100
        h0, h1 = start & 0xFF, (stop & 0xFF) | 0x100
        width = max(0, h1 - h0) * (2 if self.hires else 1)
        return v0, v1, width


def instructions(start: int, chip: Chip):
    """(a, b, address) as the copper runs them, through COPJMP; stops at END."""
    at, cop1, cop2, count = start, start, 0, 0
    while count < MAX_INSTRUCTIONS:
        a, b = struct.unpack(">HH", chip.read(at, 4))
        count += 1
        if (a << 16 | b) == END:
            return
        yield a, b
        at += 4
        if a & 1:
            continue
        if a == COP1LCH:
            cop1 = (b << 16) | (cop1 & 0xFFFF)
        elif a == COP1LCL:
            cop1 = (cop1 & 0xFFFF0000) | b
        elif a == COP2LCH:
            cop2 = (b << 16) | (cop2 & 0xFFFF)
        elif a == COP2LCL:
            cop2 = (cop2 & 0xFFFF0000) | b
        elif a == COPJMP1:
            at = cop1
        elif a == COPJMP2 and cop2:
            at = cop2


def _frame(start: int, chip: Chip):
    """One frame played through: per line, the state's bitplane pointers before
    that line, the line's fetch and the palette. Yields (line, state copy)."""
    state = State()
    run = instructions(start, chip)
    pending = None
    wrap, last_wait = 0, -1
    for line in range(LINES):
        while True:
            if pending is None:
                pending = next(run, None)
                if pending is None:
                    break
            a, b = pending
            if a & 1:
                if b & 1:  # SKIP: treated as done
                    pending = None
                    continue
                v = a >> 8
                if v < last_wait:
                    wrap = 256  # the low byte came round again: past line 255
                last_wait = v
                if v + wrap > line:
                    break
                pending = None
                continue
            state.move(a, b)
            pending = None
        yield line, state


def render(start: int, chip: Chip):
    """The picture of the copper list at start: (width, height, RGB bytes)."""
    # First the list alone, to know which memory the bitplanes need.
    spans, rows = [], []
    width = top = None
    for line, st in _frame(start, chip):
        v0, v1, w = st.window()
        if not (v0 <= line < v1) or not st.depth:
            continue
        n = st.fetch_bytes()
        if width is None:
            width, top = min(w, n * 8), line
        mods = (st.regs.get(BPL1MOD, 0), st.regs.get(BPL2MOD, 0))
        planes = []
        for p in range(st.depth):
            planes.append(st.ptr[p])
            spans.append((st.ptr[p], n))
            mod = mods[p & 1]
            st.ptr[p] = (st.ptr[p] + n + (mod - 0x10000 if mod & 0x8000 else mod)) & 0xFFFFFFFF
        rows.append((planes, n, st.depth, st.regs.get(BPLCON0, 0), list(st.palette)))
    if not rows or not width:
        raise CopperError("the copper list shows no bitplanes")
    chip.fetch(spans)
    out = bytearray()
    for planes, n, depth, con0, palette in rows:
        bits = [int.from_bytes(chip.read(a, n), "big") for a in planes]
        total = n * 8
        ham = con0 & 0x800
        last = palette[0]
        for x in range(width):
            shift = total - 1 - x
            i = 0
            for p in range(depth):
                i |= ((bits[p] >> shift) & 1) << p
            if ham and depth in (5, 6):
                ctrl, data = i >> 4, (i & 15) * 17
                last = palette[i & 15] if ctrl == 0 else (last & 0xFFFF00) | data if ctrl == 1 else \
                    (last & 0x00FFFF) | data << 16 if ctrl == 2 else (last & 0xFF00FF) | data << 8
                c = last
            elif ham and depth >= 7:
                ctrl, data = i >> 6, (i & 63) << 2
                last = palette[i & 63] if ctrl == 0 else (last & 0xFFFF00) | data if ctrl == 1 else \
                    (last & 0x00FFFF) | data << 16 if ctrl == 2 else (last & 0xFF00FF) | data << 8
                c = last
            elif depth == 6 and i >= 32:  # extra half-brite
                c = (palette[i - 32] >> 1) & 0x7F7F7F
            else:
                c = palette[i]
            out += bytes(((c >> 16) & 255, (c >> 8) & 255, c & 255))
    return width, len(rows), bytes(out)


def best_list(hunks, chip: Chip) -> int:
    """The richest copper list in these chip hunks [(start, size)]."""
    found: list[Found] = []
    scanned = 0
    for start, size in hunks:
        if start >= CHIP_END or scanned >= MAX_SCAN:
            continue
        size = min(size, CHIP_END - start, MAX_SCAN - scanned)
        scanned += size
        chip.fetch([(start, size)])
        found += find_lists(chip.read(start, size), start)
    if not found:
        raise CopperError("no copper list in the program's chip memory")
    return max(found, key=lambda f: f.score).start
