"""amigentd's frame_planar(), built for the PC with gcc and run on bitplanes in memory,
against the PC's decoder in planar.py. After every frame the PC must hold exactly what
amigentd thinks it holds (pref), or the next difference goes wrong; and once the screen
is still, that must be the screen, also when only a fourth of the rows is looked at."""

import os
import random
import shutil
import struct
import subprocess

import pytest
from test_frames_c import ROOT, SOURCE, cut

from amigent.planar import Planes

PRELUDE = """#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef int32_t LONG;
typedef uint32_t ULONG;
typedef int16_t WORD;
typedef uint16_t UWORD;
typedef uint8_t UBYTE;
typedef int16_t BOOL;
typedef UBYTE *PLANEPTR;
#define TRUE 1
#define FALSE 0
#define TILE 64
#define MEMF_ANY 0
#define MEMF_CLEAR 0
#define AllocVec(n, f) calloc(1, n)
#define FreeVec(p) free(p)
#define LockIBase(x) 0
#define UnlockIBase(x) ((void)(x))
#define ObtainSemaphore(s) ((void)0)
#define ReleaseSemaphore(s) ((void)0)
#define Signal(t, s) ((void)0)
#define SIGBREAKF_CTRL_F 0
#define HAM_KEY 0x800
#define EXTRAHALFBRITE_KEY 0x80
#define GetVPModeID(vp) 0
#define bm_depth(bm) ((bm)->Depth)
struct BitMap { UWORD BytesPerRow; UBYTE Depth; PLANEPTR Planes[8]; };
struct Screen { WORD MouseX, MouseY, Width, Height; int ViewPort; struct { struct BitMap *BitMap; } RastPort; };
static struct Screen the_screen;
static struct Screen *pictured(void) { return &the_screen; }
static BOOL planar_ok(struct Screen *s) { return TRUE; }
static struct { BOOL shown; void *scr; } zz;
static LONG wanted, frame_tiles, frame_level, out_len, pcolours = -1;
static ULONG client_id, powner, pconn, conn_serial, prgb[768];
static BOOL waited, planar_poor, frame_light;
static UBYTE shown_as, pflags, ppal[768], tile_buf[13];
static struct BitMap *pbm;
static ULONG penc_mem[2][4096], ptile_mem[2048], pwork_mem[2048], pold_mem[2048];
#define penc(i) ((UBYTE *)penc_mem[i])
#define ptile ((UBYTE *)ptile_mem)
#define pwork ((UBYTE *)pwork_mem)
#define pold ((UBYTE *)pold_mem)
static UBYTE *pref, *pcur, *pvalid, *porder, *plo, *phi;
static LONG pw, ph, pbpr, pdepth, pcols, prows, pplane;
static BOOL put(const void *data, LONG len);
static BOOL flush(void);
static BOOL sneak_input(void);
static BOOL frame_chunky(BOOL force, LONG x, LONG y, LONG w, LONG h) { return FALSE; }
static BOOL frame_locked(BOOL force, LONG x, LONG y, LONG w, LONG h) { return FALSE; }
static UBYTE *pack_tile(UBYTE *data, LONG *len, LONG *method) { return data; }
static BOOL planar_palette(struct Screen *s, LONG *n) { *n = 1 << pdepth; return pcolours != *n; }
static LONG cmp_longs(const ULONG *a, const ULONG *b, LONG n)
{
    LONG i;
    for (i = 0; i < n; i++)
        if (a[i] != b[i])
            return n - 1 - i;
    return -1;
}
"""
PARTS = ["SEND", "DIFF", "KEPT", "LOOK_ROWS", "SEND_EARLY", "PB_MIN", "SHIFT_MAX", "SHIFT_ROWS", "TIGHT", "be16", "be32",
         "free_planar", "fit_planar", "row_differs", "scan_changes", "copy_rows", "grab_tile", "packbits", "tile_bytes",
         "order_tiles", "xor_rows", "row_xor", "shifted_bytes", "shift_ok", "rows_match", "find_row", "find_dy",
         "xor_pack", "quick_tile", "planar_tile", "frame_planar"]


def c_version(code: str, comment: str) -> str:
    """The part between #else and #endif of an assembler and C pair."""
    at = code.index("#else", code.index(comment))
    return code[at + 5:code.index("#endif", at)]


@pytest.fixture(scope="module")
def planar(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    at = code.index("struct packer {")
    packer = code[at:code.index("};", at) + 2]
    at = code.index("struct scan {")
    before = {"scan_changes": code[at:code.index("};", at) + 2] + c_version(code, "struct scan {"),
              "copy_rows": c_version(code, "/* th rows of two longs."),
              "xor_pack": packer + c_version(code, "struct packer {")}
    folder = tmp_path_factory.mktemp("planar")
    src = folder / "planar.c"
    src.write_text(PRELUDE + "\n\n".join(before.get(n, "") + cut(code, n) for n in PARTS) + "\n" +
                   (ROOT / "tests/c/planar_main.c").read_text(), encoding="latin-1")
    exe = folder / "planar"
    flags = ["-O1", "-w", "-fno-strict-aliasing"]
    probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-o", str(folder / "probe"), "-"],
                           input="int main(void){return 0;}", capture_output=True, text=True)
    if probe.returncode == 0:
        flags += ["-fsanitize=address,undefined", "-fno-sanitize=alignment,shift"]
    done = subprocess.run(["gcc", *flags, "-o", str(exe), str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run(exe, w, h, depth, frames):
    size = (w + 63) // 64 * 8 * h * depth
    data = struct.pack(">HHH", w, h, depth) + b"".join(bytes([flags]) + planes for flags, planes in frames)
    done = subprocess.run([str(exe)], input=data, capture_output=True,
                          env={**os.environ, "ASAN_OPTIONS": "detect_leaks=0"})
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-3000:]
    out, at, replies = done.stdout, 0, []
    for _ in frames:
        broke, n = struct.unpack(">BI", out[at:at + 5])
        at += 1
        replies.append((None if broke else out[at + 4:at + 4 + n], out[at + 4 + n:at + 4 + n + size]))
        at += 4 + n + size
    assert at == len(out)
    return replies


def decode(surface, reply):
    kind, depth, flags, _, w, h = struct.unpack(">BBBBHH", reply[:8])
    assert (kind, depth, w, h) == (1, surface.depth, surface.width, surface.height)
    at = 8
    if flags & 2:
        at += 2 + 3 * struct.unpack(">H", reply[8:10])[0]
    count = struct.unpack(">I", reply[at:at + 4])[0]
    at += 4
    surface.begin_frame()
    methods = []
    for _ in range(count):
        x, y, tw, th, method, n = struct.unpack(">HHHHBI", reply[at:at + 13])
        surface.apply(x, y, tw, th, method, reply[at + 13:at + 13 + n])
        methods.append((method, n))
        at += 13 + n
    assert at == len(reply)
    return methods


class Screen:
    """Bitplanes to draw on."""

    def __init__(self, w, h, depth):
        self.w, self.h, self.depth, self.bpr = w, h, depth, (w + 63) // 64 * 8
        self.planes = [bytearray(self.bpr * h) for _ in range(depth)]

    def box(self, x0, y0, x1, y1, rnd, kind):
        """Byte columns x0..x1: filled, text-like or noise."""
        for p, plane in enumerate(self.planes):
            fill = rnd.choice((0, 0xFF))
            for y in range(y0, min(y1, self.h)):
                for x in range(x0, min(x1, (self.w + 7) // 8)):
                    plane[y * self.bpr + x] = (
                        fill if kind == "fill" else rnd.randrange(256) if kind == "noise"
                        else rnd.choice((0x3C, 0x66, 0x18, 0)) if p == 0 and y % 8 < 7 else 0)

    def scroll(self, x0, y0, x1, y1, dy):
        for plane in self.planes:
            old = bytes(plane)
            for y in range(y0, min(y1, self.h)):
                for x in range(x0, min(x1, self.bpr)):
                    plane[y * self.bpr + x] = old[(y + dy) * self.bpr + x] if y0 <= y + dy < min(y1, self.h) else 0

    def data(self):
        return b"".join(self.planes)


def held(surface):
    """The client's planes with the rows padded to whole tiles, as amigentd keeps them."""
    bpr = (surface.width + 63) // 64 * 8
    return b"".join(bytes(plane[y * surface.stride:(y + 1) * surface.stride]).ljust(bpr, b"\0")
                    for plane in surface.planes for y in range(surface.height))


def session(rnd, screen, steps):
    screen.box(2, 10, 30, 100, rnd, "text")
    yield
    for _ in range(steps):
        what = rnd.randrange(6)
        x, y = rnd.randrange(screen.w // 8), rnd.randrange(screen.h)
        if what == 0:
            screen.box(x, y, x + 1, y + 7, rnd, "text")  # a letter
        elif what == 1:
            screen.box(2, 10, 30, 100, rnd, "text")
        elif what == 2:
            screen.scroll(2, 10, 30, 100, rnd.choice((8, 16, 40, -8)))
        elif what == 3:
            screen.box(x, y, x + 12, y + 70, rnd, "fill")  # a window
        elif what == 4:
            screen.box(x, y, x + 9, y + 30, rnd, "noise")
        else:
            screen.box(0, y, screen.w // 8, y + 1, rnd, "noise")  # one lone row
        yield


@pytest.mark.parametrize("w,h,depth", [(640, 256, 2), (320, 200, 5), (720, 283, 3), (64, 64, 1), (640, 512, 4)])
@pytest.mark.parametrize("flag", [0, 2])
def test_the_pc_holds_what_amigentd_thinks_and_ends_up_with_the_screen(planar, w, h, depth, flag):
    rnd = random.Random(w * h + depth + flag)
    screen = Screen(w, h, depth)
    frames = [(flag, screen.data()) for _ in session(rnd, screen, 40)]
    frames += [(flag, screen.data())] * 4  # still: all four looks of a waiting client
    surface, seen = Planes(depth, w, h), set()
    for reply, pref in run(planar, w, h, depth, frames):
        seen |= {m for m, _ in decode(surface, reply)}
        assert held(surface) == pref
    assert held(surface) == screen.data()
    if w >= 320:
        assert {2, 1 | 4} <= seen  # differences, rows against rows
        assert 2 | 8 in seen  # and a scroll was seen as one


def test_every_frame_without_a_wait_is_the_screen(planar):
    rnd = random.Random(4)
    screen = Screen(640, 256, 2)
    frames = [(0, screen.data()) for _ in session(rnd, screen, 30)]
    surface = Planes(2, 640, 256)
    for (_, want), (reply, _) in zip(frames, run(planar, 640, 256, 2, frames)):
        decode(surface, reply)
        assert held(surface) == want


def test_a_frame_cut_short_starts_over(planar):
    rnd = random.Random(8)
    screen = Screen(640, 256, 2)
    frames = []
    for i, _ in enumerate(session(rnd, screen, 30)):
        frames.append((4 if i % 5 == 4 else i % 2 * 2, screen.data()))
    surface, cut_short = Planes(2, 640, 256), False
    for reply, pref in run(planar, 640, 256, 2, frames):
        if reply is None:
            surface, cut_short = Planes(2, 640, 256), True  # a new client, with nothing
            continue
        if cut_short:
            assert struct.unpack(">I", reply[8 + 2 + 12:8 + 2 + 12 + 4])[0] == 40  # every tile
            cut_short = False
        decode(surface, reply)
        assert held(surface) == pref
    assert surface.planes


def test_a_letter_and_a_scroll_are_small(planar):
    rnd = random.Random(1)
    screen = Screen(640, 256, 2)
    screen.box(20, 40, 60, 200, rnd, "text")
    frames = [(0, screen.data())]
    screen.box(30, 80, 31, 87, rnd, "text")
    frames.append((0, screen.data()))
    screen.scroll(20, 40, 60, 200, 8)
    frames.append((0, screen.data()))
    _, letter, scroll = run(planar, 640, 256, 2, frames)
    assert len(letter[0]) < 130
    assert len(scroll[0]) < 4000
