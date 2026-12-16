"""amigentd's direct look at a graphics card screen, built for the PC with gcc
and run on random pixels in every format cybergraphics names, against a plain
conversion pixel by pixel: cur and the DIFF marks have to be right after every
look, also when looks the old way, failed locks and another byte order come
in between."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_frames_c import cut

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = """#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef int32_t LONG;
typedef uint32_t ULONG;
typedef uint8_t UBYTE;
typedef int16_t BOOL;
typedef void *APTR;
#define TRUE 1
#define FALSE 0
#define MEMF_ANY 0
#define MEMF_LARGEST 0
#define MEMF_CLEAR 1
#define TAG_DONE 0
#define CYBRMATTR_BPPIX 0x80000002
struct TagItem { ULONG ti_Tag; uintptr_t ti_Data; };
struct BitMap { int x; };
struct Screen { struct { struct BitMap *BitMap; } RastPort; };
static void *AllocVec(ULONG n, ULONG f) { return f & MEMF_CLEAR ? calloc(n, 1) : malloc(n); }
static ULONG AvailMem(ULONG f) { return 1UL << 30; }
#define FreeVec(p) free(p)
static struct { BOOL live; ULONG ms; UBYTE *cur; } zz;
static UBYTE *ref, *cur, *valid, *rgb, *want;
static LONG ref_w, ref_h, cols, rows, pix, wanted;
static ULONG *stamp, tick_khz;
static ULONG now_ms(void);
static ULONG tick(void);
static BOOL os4_here(void);
static BOOL is_rtg(struct Screen *scr);
static ULONG GetCyberMapAttr(struct BitMap *bm, ULONG attr);
static APTR LockBitMapTagList(APTR bm, struct TagItem *t);
static void UnLockBitMap(APTR lock);
static void read_rgb(struct Screen *scr, LONG x0, LONG y0, LONG w, LONG h, UBYTE *out);
static BOOL differs(LONG x, LONG y, LONG tw, LONG th);
"""
DEFINES = ["TILE", "RGB_TILES", "DIFF", "TC_RETRY_MS", "Q7", "Q3", "rgb332"]
PARTS = ["to332", "to332_at", "islot", "from332", "from332_init", "tables_init", "rgb_to_332", "rgb_split"]


def direct_section(code: str) -> str:
    """The section as it is, with the two pointers that are 32 bit only on an Amiga made wide."""
    part = code[code.index("/* ---- graphics card screens, read directly"):code.index("/* ---- ZZ9000 ---")]
    for old, new in (("ULONG base = 0, bpr = 0,", "uintptr_t base = 0; ULONG bpr = 0,"),
                     ("((ULONG)raw_line_mem + 15) & ~15UL", "((uintptr_t)raw_line_mem + 15) & ~(uintptr_t)15")):
        assert part.count(old) == 1, old
        part = part.replace(old, new)
    return re.sub(r"\(ULONG\)&", "(uintptr_t)&", part)


@pytest.fixture(scope="module")
def direct(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    folder = tmp_path_factory.mktemp("direct")
    src = folder / "direct.c"
    src.write_text(PRELUDE + "\n".join(cut(code, n) for n in DEFINES) + "\n\n" +
                   "\n\n".join(cut(code, n) for n in PARTS) + "\n" + direct_section(code) +
                   "\n\n" + cut(code, "differs") + "\n\n" + cut(code, "read_tiles") + "\n" +
                   (ROOT / "tests/c/direct_main.c").read_text(), encoding="latin-1")
    exe = folder / "direct"
    flags = ["-O1", "-w", "-fno-strict-aliasing"]
    probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-o", str(folder / "probe"), "-"],
                           input="int main(void){return 0;}", capture_output=True, text=True)
    if probe.returncode == 0:
        flags += ["-fsanitize=address,undefined", "-fno-sanitize=alignment", "-fno-sanitize-recover=undefined"]
    done = subprocess.run(["gcc", *flags, "-o", str(exe), str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


@pytest.mark.parametrize("pix", [1, 3])
@pytest.mark.parametrize("fmt", range(1, 14))
def test_every_format_matches_a_plain_conversion(direct, fmt, pix):
    env = {**os.environ, "ASAN_OPTIONS": "detect_leaks=0"}
    for seed, (w, h, extra) in enumerate([(320, 200, 0), (203, 130, 6), (64, 64, 32), (1366, 70, 8)]):
        done = subprocess.run([str(direct), str(seed + 1), str(w), str(h), str(fmt), str(pix), str(extra)],
                              capture_output=True, text=True, env=env)
        assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
        found = re.match(r"ok direct=(\d+) locks=(\d+)", done.stdout)
        assert int(found[1]) > 75, "hardly a look went the direct way"
