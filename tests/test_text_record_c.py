"""#93 and #41: the text amigentd records from the graphics calls, built for the
PC with gcc and driven the way a program paints.

A paint like Amigram's: one off-screen bitmap, a RectFill and a Text per cell,
then one ClipBlit into the window. Every paint writes new values; after each
one the window's text must hold exactly the newest value of every cell, never
an older one (#41). The work is counted in list steps (each ->next taken), a
measure that does not depend on the PC's speed: it must stay about the same
per call however many runs the bitmap already holds (#93), where the old store
walked them all on every call. No time limit in milliseconds is checked."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_frames_c import cut

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
/* pointers travel in ULONG registers, and long is too small for one on Windows */
typedef intptr_t LONG; typedef uintptr_t ULONG; typedef short WORD; typedef unsigned short UWORD;
typedef unsigned char UBYTE; typedef void *APTR; typedef short BOOL; typedef char *STRPTR;
#define TRUE 1
#define FALSE 0
#define FPF_PROPORTIONAL 0x20
#define COMPLEMENT 2
#define MEMF_PUBLIC 1
#define MEMF_CLEAR 0x10000
#define MEMF_ANY 0
struct Rectangle { WORD MinX, MinY, MaxX, MaxY; };
struct BitMap { int dummy[10]; };
struct TextFont { UBYTE tf_Flags; UWORD tf_XSize, tf_YSize, tf_Baseline; };
struct Window;
struct RastPort;
struct Layer { struct Layer *front, *back; struct Rectangle bounds; WORD Scroll_X, Scroll_Y;
               struct Window *Window; struct RastPort *rp; };
struct RastPort { struct Layer *Layer; struct BitMap *BitMap; struct TextFont *Font;
                  WORD cp_x, cp_y, TxSpacing; UBYTE DrawMode; };
struct Window { struct Layer *WLayer; struct RastPort *BorderRPort; WORD LeftEdge, TopEdge, Width, Height; };
static unsigned long steps;
#define STEP(p) (steps++, (p))
static void Forbid(void) {}
static void Permit(void) {}
static void CopyMem(const void *s, void *d, ULONG n) { memcpy(d, s, n); }
static WORD TextLength(struct RastPort *rp, STRPTR s, LONG n) { (void)rp; (void)s; return (WORD)(n * 7); }
static void *AllocVec(ULONG n, ULONG f) { (void)f; return calloc(1, n); }
static void FreeVec(void *p) { free(p); }
"""

MAIN = r"""
static struct Window win;
static struct Layer wlayer;
static struct RastPort wrp, brp, lrp;
static struct BitMap bm, bm2;
static struct Layer blayer;  /* a drawing buffer with a layer of its own */
static struct TextFont fixed = {0, 8, 8, 6}, prop = {FPF_PROPORTIONAL, 7, 9, 7};
static struct row rows[8192];

static void store(LONG size)
{
    LONG i;
#ifdef HAVE_TX_START
    tx_start(size);
    return;
#endif
    tx_pool = AllocVec(size * sizeof(struct tx), MEMF_PUBLIC | MEMF_CLEAR);
    tx_size = size;
    for (i = 0; i < size; i++) {
        tx_pool[i].next = tx_free;
        tx_free = &tx_pool[i];
    }
}

static void text(struct RastPort *rp, int x, int y, const char *s)
{
    ULONG r[16] = {0};
    rp->cp_x = x;
    rp->cp_y = y + rp->Font->tf_Baseline;
    r[0] = strlen(s);
    r[8] = (ULONG)s;
    r[9] = (ULONG)rp;
    h_text(r);
}

static void fill(struct RastPort *rp, int x0, int y0, int x1, int y1)
{
    ULONG r[16] = {0};
    r[0] = x0, r[1] = y0, r[2] = x1, r[3] = y1;
    r[9] = (ULONG)rp;
    h_rectfill(r);
}

static void blit(struct RastPort *src, int sx, int sy, struct RastPort *dst, int dx, int dy, int w, int h)
{
    ULONG r[16] = {0};
    r[0] = sx, r[1] = sy, r[2] = dx, r[3] = dy, r[4] = w, r[5] = h, r[6] = 0xc0;
    r[8] = (ULONG)src;
    r[9] = (ULONG)dst;
    h_clipblit(r);
}

static void scroll(struct RastPort *rp, int dx, int dy, int x0, int y0, int x1, int y1)
{
    ULONG r[16] = {0};
    r[0] = dx, r[1] = dy, r[2] = x0, r[3] = y0, r[4] = x1, r[5] = y1;
    r[9] = (ULONG)rp;
    h_scroll(r);
}

static void freebm(struct BitMap *b)
{
    ULONG r[16] = {0};
    r[8] = (ULONG)b;
    h_freebm(r);
}

static void setrast(struct RastPort *rp)
{
    ULONG r[16] = {0};
    r[9] = (ULONG)rp;
    h_setrast(r);
}

static void label(char *out, int paint, int row, int col)
{
    sprintf(out, "%c%d.%d=%d", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[col % 26], row, col, paint);
}

/* The window's text: every cell's label exactly once, all from this paint. */
static int check(int paint, int rows_n, int cols, int *missing, int *stale)
{
    LONG n = tx_collect(&win, rows, 8192), i, r, c;
    static char seen[200][40];
    char want[64];
    int bad = 0;
    memset(seen, 0, sizeof(seen));
    *missing = *stale = 0;
    for (i = 0; i < n; i++) {
        int pr, pc, pp;
        char head;
        char s[64];
        memcpy(s, rows[i].s, rows[i].len);
        s[rows[i].len] = 0;
        if (sscanf(s, "%c%d.%d=%d", &head, &pr, &pc, &pp) != 4) {
            bad++;
            continue;
        }
        if (pp != paint)
            (*stale)++;
        else if (pr < 200 && pc < 40)
            seen[pr][pc]++;
    }
    for (r = 0; r < rows_n; r++)
        for (c = 0; c < cols; c++) {
            label(want, paint, r, c);
            if (seen[r][c] != 1)
                (*missing)++;
        }
    return bad;
}

/* One paint of the whole window, Amigram style: background, cells, a grid,
 * one blit. Returns the steps it took per drawing call. */
static double paint(struct RastPort *rp, int p, int rows_n, int cols, int whole)
{
    char s[64];
    int r, c;
    unsigned long before = steps, calls = 0;
    if (whole) {
        fill(rp, 0, 0, 639, 979);
        calls++;
    }
    for (r = 0; r < rows_n; r++)
        for (c = 0; c < cols; c++) {
            int x = 4 + c * 78, y = 4 + r * 11;
            label(s, p, r, c);
            fill(rp, x, y, x + 75, y + 9);
            rp->Font = (c & 1) ? &prop : &fixed;
            text(rp, x + 1, y + 1, s);
            fill(rp, x, y + 10, x + 75, y + 10);  /* a grid line: under half a run, the text stays */
            calls += 3;
        }
    blit(rp, 0, 0, &wrp, 0, 0, 640, 980);
    calls++;
    return (double)(steps - before) / calls;
}

int main(int argc, char **argv)
{
    int mode = atoi(argv[1]), size = atoi(argv[2]), rows_n = atoi(argv[3]), cols = atoi(argv[4]);
    int paints = atoi(argv[5]), p, missing, stale, bad;
    double per;
    struct RastPort *off;

    win.WLayer = &wlayer;
    win.LeftEdge = 10, win.TopEdge = 20, win.Width = 660, win.Height = 1000;
    wlayer.Window = &win;
    wlayer.bounds.MinX = 10, wlayer.bounds.MinY = 20, wlayer.bounds.MaxX = 669, wlayer.bounds.MaxY = 1019;
    wrp.Layer = &wlayer;
    wrp.BitMap = &bm2;
    wrp.Font = &fixed;
    brp.BitMap = &bm;      /* no layer: plain off-screen */
    brp.Font = &fixed;
    blayer.rp = &lrp;      /* a layer alone in its Layer_Info, scrolled */
    blayer.bounds.MinX = 0, blayer.bounds.MinY = 0;
    lrp.Layer = &blayer;
    lrp.BitMap = &bm;
    lrp.Font = &fixed;
    store(size);
    off = mode == 1 ? &lrp : &brp;
    for (p = 1; p <= paints; p++) {
        per = paint(off, p, rows_n, cols, p == 1 || (p % 3) == 0);
        bad = check(p, rows_n, cols, &missing, &stale);
        printf("paint %d per_call %.1f missing %d stale %d bad %d used %d\n", p, per, missing,
               stale, bad, (int)tx_used);
    }
    {  /* blits from bitmaps without text leave the window alone; freeing one is quick */
        struct BitMap glyphs;
        struct RastPort grp = {0};
        unsigned long before;
        grp.BitMap = &glyphs;
        before = steps;
        blit(&grp, 0, 0, &wrp, 600, 470, 8, 8);
        freebm(&glyphs);
        printf("foreign steps %lu\n", steps - before);
        bad = check(paints, rows_n, cols, &missing, &stale);
        printf("after foreign missing %d stale %d\n", missing, stale);
    }
    {  /* a blit of a part with no text clears what the window had there */
        fill(off, 4, 4, 4 + 75, 4 + 9);
        blit(off, 0, 0, &wrp, 0, 0, 82, 14);
        bad = check(paints, rows_n, cols, &missing, &stale);
        printf("cleared cell missing %d stale %d\n", missing, stale);
    }
    if (mode == 2) {  /* the window scrolls by one cell row and the rest moves along */
        char s[64];
        int miss = 0;
        LONG n, i, r, c;
        scroll(&wrp, 0, 11, 0, 0, 639, 979);
        n = tx_collect(&win, rows, 8192);
        for (r = 1; r < rows_n; r++)
            for (c = 0; c < cols; c++) {
                int found = 0;
                label(s, paints, r, c);
                for (i = 0; i < n; i++)
                    if (rows[i].len == (LONG)strlen(s) && !memcmp(rows[i].s, s, rows[i].len) &&
                        rows[i].y == 20 + 4 + (r - 1) * 11 + 1)
                        found = 1;
                miss += !found;
            }
        printf("scrolled missing %d\n", miss);
    }
    setrast(off);
    freebm(&bm);
    printf("end off %d\n", (int)tx_off);
    return 0;
}
"""


def program(code: str) -> str:
    """The text store of amigentd.c with its hooks, and the collector."""
    start = code.index("#define TX_LEN")
    end = code.index("/* ---- debug output")
    store = code[start:end]
    rstart = code.index("struct row {")
    rend = code.index("/* Gadget labels as rows")
    collect = code[rstart:rend]
    tx_old = "static BOOL tx_is_old(struct Window *w) { (void)w; return FALSE; }\n"
    body = store + collect
    if "static BOOL tx_start(" in code:  # from #93 on the store sets itself up
        body += cut(code, "tx_start") + "\n#define HAVE_TX_START\n"
    body = re.sub(r"(\(\*\w+\)|\b\w+)->next\b", r"STEP(\1)->next", body)
    return PRELUDE + body + tx_old + MAIN


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    d = tmp_path_factory.mktemp("text")
    src = d / "text.c"
    src.write_text(program(SOURCE.read_text()))
    exe = d / "text"
    flags = ["-O1", "-g", "-Wno-pointer-to-int-cast", "-Wno-int-to-pointer-cast"]
    # MinGW comes without the sanitizers' libraries
    probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-o", str(d / "probe"), "-"],
                           input="int main(void){return 0;}", capture_output=True, text=True)
    if probe.returncode == 0:
        flags += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    done = subprocess.run(["gcc", *flags, "-o", str(exe), str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])

    def go(mode, size, rows_n, cols, paints):
        out = subprocess.run([str(exe), str(mode), str(size), str(rows_n), str(cols), str(paints)],
                             capture_output=True, text=True, check=True).stdout
        return out

    return go


def paints(out):
    return [dict(zip(("paint", "per_call", "missing", "stale", "bad", "used"),
                     (float(x) for x in m)))
            for m in re.findall(r"paint (\d+) per_call ([\d.]+) missing (\d+) stale (\d+) bad (\d+) used (\d+)", out)]


@pytest.mark.parametrize("mode", [0, 1])
def test_every_cell_shows_its_newest_value(run, mode):
    out = run(mode, 4096, 40, 8, 6)
    for p in paints(out):
        assert p["missing"] == 0 and p["stale"] == 0 and p["bad"] == 0, out


def test_small_store_never_shows_an_old_value(run):
    """A store of 1024 runs keeps at most 256 off-screen ones: cells drawn
    earlier go, but none is ever shown with an older value."""
    out = run(0, 1024, 40, 8, 4)
    for p in paints(out):
        assert p["stale"] == 0 and p["bad"] == 0, out


def test_work_per_call_does_not_grow_with_the_bitmap(run):
    """#93: 80 or 640 labels in one bitmap, the steps per drawing call stay
    within a small factor; the old store took about eight times as many."""
    small = paints(run(0, 4096, 10, 8, 3))[-1]["per_call"]
    big = paints(run(0, 4096, 80, 8, 3))[-1]["per_call"]
    assert big < 3 * small + 20, (small, big)


def test_scroll_blits_and_freeing(run):
    out = run(2, 4096, 40, 8, 3)
    assert "scrolled missing 0" in out, out
    assert "after foreign missing 0 stale 0" in out, out
    assert "cleared cell missing 1 stale 0" in out, out
    assert int(re.search(r"foreign steps (\d+)", out).group(1)) < 200, out
    assert "end off 0" in out, out
