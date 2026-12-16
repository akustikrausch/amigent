"""FRAME_WAIT in amigentd (protocol 8), built for the PC with gcc and run on a
clock of its own: the wait ends on a change, on input, on a pause or after a
second, its answer comes before the answers to the input, a round that input
cuts short goes on in the next frame, and a quiet screen leaves the Amiga its
time."""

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
typedef int16_t WORD;
typedef uint16_t UWORD;
typedef uint8_t UBYTE;
typedef int16_t BOOL;
typedef void *APTR;
#define TRUE 1
#define FALSE 0
#undef FD_ZERO
#undef FD_SET
#undef FD_CLR
#undef FD_ISSET
typedef struct { int set; } afd_set;
#define fd_set afd_set
#define FD_ZERO(s) ((s)->set = 0)
#define FD_SET(f, s) ((s)->set = 1)
#define FD_CLR(f, s) ((s)->set = 0)
#define FD_ISSET(f, s) (arrived() >= 0 || closed)
struct atv { long tv_secs, tv_micro; };
#define timeval atv
#define SIGBREAKF_CTRL_C 4096
#define EWOULDBLOCK 35
#define Errno() EWOULDBLOCK
#define SIGBREAKF_CTRL_E 16384
#define SetSignal(a, b) ((void)0)
#define Signal(task, bit) (probing = 1)
static int probing;
static LONG cpu_free = 0, reader = 1;  /* signal 0 */
#define LockIBase(x) 0
#define UnlockIBase(x) ((void)(x))
#define ObtainSemaphore(s) ((void)0)
#define ReleaseSemaphore(s) ((void)0)
#define CMD_MOVE 3
#define CMD_PING 6
#define is_input(c) ((c) == CMD_MOVE)
struct BitMap { int x; };
struct Screen { WORD MouseX, MouseY, Width, Height; struct { struct BitMap *BitMap; } RastPort; };
static struct { BOOL live; } zz;
static UBYTE *ref, *valid, *pref, *pvalid;
static BOOL raw_live = TRUE;
static LONG prows, ref_w, ref_h, cols, rows, pw, ph, pcols, pdepth, client;
static struct BitMap *pbm;
static struct Screen *seen;
static APTR view_was;
static ULONG *stamp, tick_khz, idle_ticks, input_ms, client_id, owner, powner, cconn, pconn, conn_serial;
static ULONG net_in;
static BOOL lossy_ok, planar_poor, quit, waited, authed = TRUE;
static UBYTE shown_as, pflags, in_cmd[10], acks[64];
static void be16(UBYTE *p, UWORD v) { p[0] = v >> 8, p[1] = v; }
static BOOL put(const void *data, LONG n);
static BOOL flush(void);
static LONG in_have, nacks, frame_tiles;
static int closed;
static int arrived(void);
static LONG recv(LONG fd, UBYTE *buf, LONG n, LONG flags);
static UBYTE do_input(const UBYTE *c);
static ULONG now_ms(void);
static ULONG tick(void);
static LONG pause_left(void);
static struct Screen *pictured(void), *front(ULONG *lock);
static BOOL planar_ok(struct Screen *s), planar_palette(struct Screen *s, LONG *n), zz_sync(struct Screen *s, BOOL f);
static ULONG bm_depth(struct BitMap *bm), rexx_signal(void), cx_signal(void);
static void read_tiles(struct Screen *s, LONG ty, LONG tx0, LONG tx1);
static void scan_changes(struct BitMap *bm, LONG ty, LONG tx0, LONG tx1, LONG first, LONG step);
static BOOL same_332(LONG px, LONG py, LONG tw, LONG th), newcomers(fd_set *r);
static void rexx_messages(void), cx_messages(void);
static LONG watch(fd_set *r, LONG top);
static LONG WaitSelect(LONG n, fd_set *r, void *w, void *e, struct atv *tv, ULONG *sigs);
static BOOL frame_planar(BOOL force, BOOL ext, LONG x, LONG y, LONG w, LONG h);
"""


@pytest.fixture(scope="module")
def waits(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    folder = tmp_path_factory.mktemp("wait")
    src = folder / "wait.c"
    section = code[code.index("/* ---- waiting for a change ---"):code.index("static BOOL info(void)\n{")]
    src.write_text(PRELUDE + "\n".join(cut(code, n) for n in ("TILE", "DIFF", "LOSSY", "LOOK_ROWS")) + "\n" +
                   cut(code, "sneak_input") + "\n" + cut(code, "due") + "\n" + section +
                   (ROOT / "tests/c/wait_main.c").read_text(), encoding="latin-1")
    exe = folder / "wait"
    done = subprocess.run(["gcc", "-O1", "-w", "-fno-strict-aliasing", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])

    def run(*script):
        done = subprocess.run([str(exe)], input="\n".join(script) + "\n", capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr[-3000:]
        frames = [dict(zip(("asked", "answered", "tiles", "ok", "acks", "queued", "busy"), map(float, m)))
                  for m in re.findall(r"^frame (\S+) (\S+) (\d+) ok=(\d) acks=(\d+) queued=(\d) busy=(\S+)",
                                      done.stdout, re.M)]
        rest = [line for line in done.stdout.splitlines() if not line.startswith("frame")]
        return frames, [list(map(int, line.split())) for line in rest]

    return run


RTG = "screen 30 17 80 0"  # 1920x1080, all of it in 40 ms
CHIP = "screen 10 4 2000 1"  # 640x256 planes on a slow machine, 80 ms
ALL = "0 0 0 0"


@pytest.mark.parametrize("screen", [RTG, CHIP])
def test_a_change_ends_the_wait_and_comes_alone(waits, screen):
    for at in (3, 150, 777 if screen == RTG else 500):
        (frame,), _ = waits(screen, "pointer 600 30", f"tile {at} 2 3", f"frame 0 {ALL}")
        assert frame["tiles"] == 1 and frame["ok"]
        # a rest (long ones: nobody touched anything yet) and a whole round later at most
        assert at <= frame["answered"] < at + (400 if screen == RTG else 1000)


def test_a_change_before_the_request_is_answered_at_once(waits):
    (frame,), _ = waits(RTG, "pointer 1000 1000", "tile 0 29 0", f"frame 5 {ALL}")
    assert frame["tiles"] == 1 and frame["answered"] < 5 + 20


def test_someone_at_the_mouse_sees_changes_soon(waits):
    """With input just before, a round of the whole screen is never further than a rest away."""
    for x, y in ((3, 3), (29, 16), (15, 8)):
        frames, _ = waits(RTG, "input 5", f"tile 120 {x} {y}", f"frame 0 {ALL}", f"frame 6 {ALL}")
        assert [f["tiles"] for f in frames] == [0, 1]
        assert frames[1]["answered"] < 120 + 120


@pytest.mark.parametrize("screen", [RTG, CHIP])
def test_nothing_new_is_an_empty_frame_after_a_second(waits, screen):
    (frame,), _ = waits(screen, f"frame 0 {ALL}")
    assert frame["tiles"] == 0 and frame["ok"]
    assert 1000 <= frame["answered"] < 1100


@pytest.mark.parametrize("screen", [RTG, CHIP])
def test_input_ends_the_wait_and_its_answer_comes_after_the_frame(waits, screen):
    (frame,), _ = waits(screen, "input 300", f"frame 0 {ALL}")
    assert frame["tiles"] == 0 and frame["acks"] == 1 and not frame["queued"]
    assert 300 <= frame["answered"] < 330


def test_another_command_ends_the_wait_and_waits_its_turn(waits):
    (frame,), _ = waits(RTG, "other 300", f"frame 0 {ALL}")
    assert frame["acks"] == 0 and frame["queued"] and 300 <= frame["answered"] < 315


def test_input_at_once_still_looks_a_little(waits):
    frames, looks = waits(RTG, "input 0", "pointer 200 200", f"frame 1 {ALL}", "looks")
    assert frames[0]["acks"] == 1
    around = [looks[0][ty * 30 + tx] for ty in (2, 3, 4) for tx in (2, 3, 4)]
    assert all(around) and sum(1 for n in looks[0] if n) > 30


def test_constant_mouse_movement_does_not_hide_the_far_end(waits):
    """A MOVE every 8 ms cuts every wait short; the round goes on all the same."""
    moves = [f"input {t}" for t in range(0, 1000, 8)]
    asks = [f"frame {t} {ALL}" for t in range(0, 600, 4)]
    frames, looks = waits(RTG, "pointer 5 5", *moves, "tile 100 29 16", *asks, "looks")
    assert min(looks[0]) >= 2
    news = [f for f in frames if f["tiles"]]
    assert len(news) == 1 and news[0]["answered"] < 100 + 200
    assert sum(f["acks"] for f in frames) >= 70


def test_a_window_comes_in_one_piece(waits):
    tiles = [f"tile 50 {x} {y}" for x in range(4, 12) for y in range(2, 12)]
    frames, _ = waits(RTG, "pointer 1900 1000", *tiles, f"frame 0 {ALL}")
    assert frames[0]["tiles"] == 80
    frames, _ = waits(RTG, "pointer 300 300", *tiles, f"frame 0 {ALL}")
    assert frames[0]["tiles"] == 80


def test_only_the_region_is_looked_at(waits):
    frames, looks = waits(RTG, "pointer 1900 1000", "tile 50 20 10", "tile 200 3 3", "frame 0 128 128 192 192", "looks")
    assert frames[0]["tiles"] == 1 and frames[0]["answered"] >= 200
    assert {i for i, n in enumerate(looks[0]) if n} == {ty * 30 + tx for ty in (2, 3, 4) for tx in (2, 3, 4)}


@pytest.mark.parametrize("screen", [RTG, CHIP])
def test_another_screen_in_front_is_news(waits, screen):
    (frame,), _ = waits(screen, "front 300", f"frame 0 {ALL}")
    assert frame["tiles"] > 1 and frame["answered"] < 300 + 350


def test_a_new_palette_is_news_on_a_planar_screen(waits):
    frames, _ = waits(CHIP, "palette 200", f"frame 0 {ALL}", f"frame 0 {ALL}")
    assert frames[0]["tiles"] == 0 and 200 <= frames[0]["answered"] < 650  # the palette goes with it
    assert frames[1]["answered"] - frames[1]["asked"] >= 1000


def test_a_pause_answers_empty(waits):
    (frame,), _ = waits(RTG, "pause 200", "tile 190 29 16", "idle", f"frame 0 {ALL}")
    assert frame["tiles"] == 0 and frame["answered"] < 700 and frame["ok"]


@pytest.mark.parametrize("what", ["newcomer", "closed"])
def test_a_newcomer_or_a_closed_line_ends_it(waits, what):
    (frame,), _ = waits(RTG, f"{what} 200", f"frame 0 {ALL}")
    assert not frame["ok"] and frame["answered"] < 260


@pytest.mark.parametrize("screen,most", [(RTG, 0.12), (CHIP, 0.2), ("screen 13 10 4000 0", 0.17)])
def test_a_quiet_screen_costs_little(waits, screen, most):
    """Nothing for a minute: about a tenth of the time, an eighth where a look takes long."""
    frames, _ = waits(screen, "idle", *[f"frame 0 {ALL}"] * 8)
    assert sum(f["busy"] for f in frames[1:]) / 7 < most


@pytest.mark.parametrize("free", ["", "free"])
def test_clocks_and_a_cursor_keep_nothing_busy(waits, free):
    tiles = [f"tile {t} 29 16" for t in range(0, 20000, 1000)] + [f"tile {t} 5 5" for t in range(0, 20000, 400)]
    frames, _ = waits(RTG, "idle", *([free] if free else []), *tiles, *[f"frame 0 {ALL}"] * 50)
    spent = sum(f["busy"] * (f["answered"] - f["asked"]) for f in frames)
    assert spent / frames[-1]["answered"] < 0.15
    assert all(f["tiles"] in (1, 2) for f in frames)


def test_a_screen_that_never_rests_leaves_half_the_time(waits):
    tiles = [f"tile {t} {x} {y}" for t in range(0, 3000, 20) for x in range(5, 15) for y in range(3, 9)]
    frames, _ = waits(RTG, *tiles, *[f"frame 0 {ALL}"] * 30)
    spent = sum(f["busy"] * (f["answered"] - f["asked"]) for f in frames)
    assert spent / frames[-1]["answered"] < 0.6
    assert len([f for f in frames if f["tiles"]]) == 30


def test_with_a_free_cpu_someone_at_the_mouse_waits_less(waits):
    """Nobody else wants the CPU: a rest ends early, but not on a screen nobody works with."""
    for x, y in ((3, 3), (29, 16), (15, 8)):
        frames, _ = waits(RTG, "free", "input 5", f"tile 120 {x} {y}", f"frame 0 {ALL}", f"frame 6 {ALL}")
        assert frames[1]["tiles"] == 1 and frames[1]["answered"] < 120 + 65
    frames, _ = waits(RTG, "free", "idle", *[f"frame 0 {ALL}"] * 8)
    assert sum(f["busy"] for f in frames[1:]) / 7 < 0.12


def test_a_free_cpu_does_not_free_a_slow_bus(waits):
    tiles = [f"tile {t} 12 9" for t in range(0, 3000, 700)]
    frames, _ = waits("screen 13 10 4000 0", "free", "input 1", *tiles, *[f"frame 0 {ALL}"] * 12)
    late = [f for f in frames if 1000 < f["asked"] < 3000]
    spent = sum(f["busy"] * (f["answered"] - f["asked"]) for f in late)
    assert spent / sum(f["answered"] - f["asked"] for f in late) < 0.45
