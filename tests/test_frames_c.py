"""amigentd's frame_chunky(), built for the PC with gcc and run on pictures in
memory, against the PC's decoder in planar.py: formats 2 and 3, full colour
with and without RGB332 tiles. After every frame, what the PC decoded must be
exactly what amigentd thinks the client has (ref), or the next XOR goes wrong."""

import os
import random
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from amigent.planar import FROM_332, TO_332, Chunky, Truecolour

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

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
#define TRUE 1
#define FALSE 0
#define TILE 64
#define MEMF_ANY 0
#define AllocVec(n, f) malloc(n)
#define FreeVec(p) free(p)
#define LockIBase(x) 0
#define UnlockIBase(x) ((void)(x))
struct Screen { WORD MouseX, MouseY; };
static struct Screen the_screen;
static struct { struct Screen *FirstScreen; } ibase = {&the_screen}, *IntuitionBase = &ibase;
struct zpack;
static struct zpack *z_new(LONG level, LONG osize) { return NULL; }
static void z_free(struct zpack *z) {}
static LONG z_pack(struct zpack *z, const UBYTE *data, LONG n) { return n; }
static UBYTE *zpack_out(struct zpack *z) { return NULL; }
static LONG zpack_level(struct zpack *z) { return 0; }
static UBYTE *ref, *cur, *valid, *want;
static LONG ref_w, ref_h, cols, rows, wanted, out_len;
static LONG pix = 1, pix_want = 1;
static BOOL lossy_ok;
static BOOL waited;
static LONG frame_tiles;
static uint32_t now_ms(void) { return 0; }
static BOOL ahead(void) { return TRUE; }
static ULONG client_id, owner, cconn, conn_serial;
static LONG frame_level;
static BOOL frame_light;
static struct zpack *frame_z;
static UBYTE tile_buf[13];
static UBYTE *penc_at[2], *ptile_at, *pwork_at, *pold_at;
#define penc(i) penc_at[i]
#define ptile ptile_at
#define pwork pwork_at
#define pold pold_at
static BOOL put(const void *data, LONG len);
static BOOL flush(void);
static BOOL sneak_input(void);
static BOOL grab(BOOL force, LONG x0, LONG y0, LONG x1, LONG y1, LONG *w, LONG *h);
"""
DEFINES = ["SEND", "DIFF", "LOSSY", "SEND_EARLY", "SEND_EARLY_MS", "SHIFT_MAX", "SHIFT_ROWS", "PB_MIN", "PENC_LONGS", "TC_BUF",
           "Q7", "Q3", "IDX_PIXEL"]
PARTS = ["to332", "to332_at", "islot", "from332", "from332_init", "tables_init", "rgb_to_332", "rgb_split",
         "be16", "be32", "packbits", "idx_row1", "idx_row2", "idx_row4", "idx_colours", "idx_rows",
         "index_tile", "ident16", "index_tile3", "planes_to_332", "xor_rows", "differs", "want_region",
         "clear_marks", "order_tiles", "pack_tile", "chunky_bytes", "chunky_shift_ok", "chunky_find_dy",
         "lossy_tile", "chunky_tile", "same_332", "due", "sent", "frame_chunky"]


def cut(code: str, name: str) -> str:
    """A #define, a static variable or a whole static function (not its prototype) of amigentd.c."""
    m = re.search(r"^#define " + name + r"\b(?:.*\\\n)*.*$", code, re.M)
    if m:
        return m.group(0)
    for m in re.finditer(r"^static [^\n;]*\b" + name + r"\b(.*)$", code, re.M):
        if m.group(1).rstrip().endswith(");"):
            continue  # a prototype
        if "(" not in m.group(0).split(name, 1)[1][:1]:  # a variable
            line = m.group(0)
            if line.rstrip().endswith(";"):
                return line
            end = code.index(";", m.start())
            return code[m.start():end + 1]
        at, depth = code.index("{", m.start()), 0
        for end in range(at, len(code)):
            depth += {"{": 1, "}": -1}.get(code[end], 0)
            if not depth:
                return code[m.start():end + 1]
    raise AssertionError(name)


@pytest.fixture(scope="module")
def frames(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    folder = tmp_path_factory.mktemp("frames")
    src = folder / "frames.c"
    src.write_text(PRELUDE + "\n".join(cut(code, n) for n in DEFINES) + "\n\n" +
                   "\n\n".join(cut(code, n) for n in PARTS) + "\n" +
                   (ROOT / "tests/c/frames_main.c").read_text(), encoding="latin-1")
    exe = folder / "frames"
    flags = ["-O1", "-w", "-fno-strict-aliasing"]
    probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-o", str(folder / "probe"), "-"],
                           input="int main(void){return 0;}", capture_output=True, text=True)
    if probe.returncode == 0:
        flags += ["-fsanitize=address,undefined", "-fno-sanitize=alignment"]
    done = subprocess.run(["gcc", *flags, "-o", str(exe), str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run_frames(exe, w, h, pix, frames):
    data = struct.pack(">HHB", w, h, pix) + b"".join(bytes([flags]) + rgb for flags, rgb in frames)
    env = {**os.environ, "ASAN_OPTIONS": "detect_leaks=0"}  # the harness never frees, amigentd does
    done = subprocess.run([str(exe)], input=data, capture_output=True, env=env)
    assert done.returncode == 0, done.stderr.decode(errors="replace")[-3000:]
    out, at, replies = done.stdout, 0, []
    for _ in frames:
        n = struct.unpack(">I", out[at:at + 4])[0]
        reply = out[at + 4:at + 4 + n]
        at += 4 + n
        ref = out[at:at + w * h * pix]
        at += w * h * pix
        replies.append((reply, ref))
    assert at == len(out)
    return replies


def decode(surface, reply, w, h, want_format):
    fmt, bits, _, _, rw, rh, count = struct.unpack(">BBBBHHI", reply[:12])
    assert (fmt, bits, rw, rh) == (want_format, 24 if want_format == 3 else 8, w, h)
    surface.begin_frame()
    at, methods = 12, []
    for _ in range(count):
        x, y, tw, th, method, n = struct.unpack(">HHHHBI", reply[at:at + 13])
        surface.apply(x, y, tw, th, method, reply[at + 13:at + 13 + n])
        methods.append(method)
        at += 13 + n
    assert at == len(reply)
    return methods


def planes(rgb):
    return b"".join(rgb[p::3] for p in range(3))


def lossy(rgb):
    """What a pixel becomes through RGB332 and back."""
    return bytes(FROM_332[p][TO_332[p][v]] for i, v in enumerate(rgb) for p in [i % 3])


# pictures: a desktop of few colours, a gradient, noise, text-like stripes


def desktop(rnd, w, h):
    pens = [(170, 170, 170), (0, 0, 0), (255, 255, 255), (102, 136, 187)]
    out = bytearray(bytes(pens[0]) * (w * h))
    for _ in range(12):
        x0, y0 = rnd.randrange(w), rnd.randrange(h)
        x1, y1 = min(w, x0 + rnd.randrange(4, 90)), min(h, y0 + rnd.randrange(2, 60))
        c = bytes(rnd.choice(pens))
        for y in range(y0, y1):
            out[3 * (y * w + x0):3 * (y * w + x1)] = c * (x1 - x0)
    return out


def paint(out, w, rnd, x0, y0, x1, y1, kind):
    for y in range(y0, y1):
        for x in range(x0, x1):
            if kind == "gradient":
                c = (x * 3 % 256, y * 5 % 256, (x + y) % 256)
            elif kind == "noise":
                c = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
            else:
                c = (0, 0, 0) if (x // 2 + y // 3) % 3 == 0 else (240, 240, 224)
            out[3 * (y * w + x):3 * (y * w + x) + 3] = bytes(c)


def scrolled(rgb, w, h, y0, y1, dy):
    """Rows y0..y1 of the picture moved up by dy, the bottom filled with grey."""
    out = bytearray(rgb)
    row = 3 * w
    for y in range(y0, y1):
        src = y + dy
        out[y * row:(y + 1) * row] = rgb[src * row:(src + 1) * row] if src < y1 else bytes((170,)) * row
    return bytes(out)


def story(rnd, w, h):
    """Frames as a session goes: a first look, small changes, many colours, a scroll."""
    first = desktop(rnd, w, h)
    paint(first, w, rnd, 10, 10, min(w, 90), min(h, 70), "gradient")
    paint(first, w, rnd, w // 2, h // 2, min(w, w // 2 + 40), min(h, h // 2 + 30), "noise")
    paint(first, w, rnd, 0, h - 40, w // 2, h, "text")
    second = bytearray(first)
    paint(second, w, rnd, 5, 5, 25, 15, "text")
    third = bytearray(second)
    paint(third, w, rnd, max(0, w - 70), 0, w, min(h, 60), "noise")
    fourth = scrolled(bytes(third), w, h, 0, h, 7)
    fifth = bytearray(fourth)
    paint(fifth, w, rnd, 100 % w, 60 % h, min(w, 140), min(h, 100), "gradient")
    return [bytes(first), bytes(second), bytes(third), fourth, bytes(fifth)]


@pytest.mark.parametrize("w,h", [(256, 192), (200, 150), (64, 64), (130, 70)])
def test_full_colour_frames_are_exact_and_match_the_reference(frames, w, h):
    rnd = random.Random(w * h)
    pictures = story(rnd, w, h)
    replies = run_frames(frames, w, h, 3, [(0, p) for p in pictures])
    surface = Truecolour(w, h)
    for picture, (reply, ref) in zip(pictures, replies):
        decode(surface, reply, w, h, 3)
        got = b"".join(bytes(p) for p in surface.planes)
        assert got == planes(picture)
        assert got == ref


@pytest.mark.parametrize("pix", [3, 1])
def test_lightly_packed_frames_are_exact_and_only_pack(frames, pix):
    """Both deflate bits (protocol 8): no XOR with the old tile, no scroll, no row XOR."""
    w, h = 200, 150
    pictures = story(random.Random(3), w, h)
    replies = run_frames(frames, w, h, pix, [(4 if i else 0, p) for i, p in enumerate(pictures)])
    surface = (Truecolour if pix == 3 else Chunky)(w, h)
    for i, (picture, (reply, ref)) in enumerate(zip(pictures, replies)):
        methods = decode(surface, reply, w, h, 3 if pix == 3 else 2)
        assert not i or set(methods) <= {0, 1, 1 | 16}
        assert b"".join(bytes(p) for p in surface.planes) == ref
        if pix == 3:
            assert ref == planes(picture)


@pytest.mark.parametrize("w,h", [(256, 192), (200, 150)])
def test_busy_frames_go_as_rgb332_and_the_quiet_one_makes_them_exact(frames, w, h):
    rnd = random.Random(w + h)
    pictures = story(rnd, w, h)
    flags = [2, 2, 2, 2, 2, 0, 2, 0]
    sequence = pictures + [pictures[-1], pictures[-1], pictures[-1]]
    replies = run_frames(frames, w, h, 3, list(zip(flags, sequence)))
    surface = Truecolour(w, h)
    seen_332 = False
    for flag, picture, (reply, ref) in zip(flags, sequence, replies):
        methods = decode(surface, reply, w, h, 3)
        got = b"".join(bytes(p) for p in surface.planes)
        assert got == ref  # what amigentd builds on is what the client has
        if flag & 2:
            seen_332 |= any(m & 64 for m in methods)
            want, near = planes(picture), planes(lossy(picture))
            assert all(g in (a, b) for g, a, b in zip(got, want, near))
        else:
            assert got == planes(picture)
            assert not any(m & 64 for m in methods)
    assert seen_332  # the noise and the gradients went as RGB332 while busy
    # a second quiet frame on an unchanged screen sends nothing
    assert struct.unpack(">I", replies[-1][0][8:12])[0] == 0


def test_a_lossy_tile_that_did_not_change_is_not_sent_again(frames):
    rnd = random.Random(5)
    w, h = 128, 128
    picture = bytearray(desktop(rnd, w, h))
    paint(picture, w, rnd, 0, 0, 64, 64, "noise")
    replies = run_frames(frames, w, h, 3, [(2, bytes(picture))] * 3)
    counts = [struct.unpack(">I", r[8:12])[0] for r, _ in replies]
    assert counts == [4, 0, 0]


def test_rgb332_frames_still_work_as_format_2(frames):
    rnd = random.Random(9)
    w, h = 200, 150
    pictures = story(rnd, w, h)
    replies = run_frames(frames, w, h, 1, [(0, p) for p in pictures])
    surface = Chunky(w, h)
    for picture, (reply, ref) in zip(pictures, replies):
        decode(surface, reply, w, h, 2)
        q = bytes(TO_332[0][r] | TO_332[1][g] | TO_332[2][b]
                  for r, g, b in zip(picture[0::3], picture[1::3], picture[2::3]))
        assert bytes(surface.planes[0]) == q == ref


def test_round_trip_through_rgb332_is_stable():
    """amigentd compares a tile the client has as RGB332 by making both sides
    RGB332; that only holds if RGB332 -> RGB888 -> RGB332 changes nothing."""
    for p in range(3):
        for v in range(256):
            q = TO_332[p][v]
            assert TO_332[p][FROM_332[p][q]] == q
