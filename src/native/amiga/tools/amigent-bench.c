/*
 * amigent-bench: how fast this Amiga is, in real units. amiga_benchmark copies
 * it to T: and runs it as a job; it works on its own from a Shell too.
 *
 *   amigent-bench [PARTS <list>] [FOLDER <dir>] [MS <n>] [RUNS <n>] [RAW]
 *
 * PARTS is a comma list of cpu, fpu, chip, fast, disk, gfx, rtg (default:
 * all of them). FOLDER is where the disk part writes its temporary file
 * amigent-bench.tmp (default T:); the file is deleted afterwards. MS is how
 * long one run of a part should take, in milliseconds (default 1500, 200 to
 * 10000). RUNS is how often each part is repeated (default 3, 1 to 9); the
 * spread between the runs is reported. RAW also reads the partition behind
 * FOLDER through its device with CMD_READ, read only, from its first block;
 * amiga_benchmark passes it only when asked and when the Amiga allows raw
 * reads. Past 4 GB it reads with NSCMD_TD_READ64 or TD_READ64 where the
 * device has them, else it skips the raw read. Ctrl-C stops it and removes
 * the temporary file.
 *
 * Every part calibrates itself first: the work is grown until one run takes
 * about MS. Times come from the E-clock (timer.device ReadEClock).
 *
 * Output, one tab separated line each (numbers are decimal and unsigned):
 *   BENCH <format> <build cpu>
 *   SYSTEM <cpu> <fpu> <exec version> <graphics version> <chipset> <chip free> <fast free>
 *   CACHE <known 0/1> <cacr bits hex> <instruction 0/1> <data 0/1> <copyback 0/1>
 *   SCREEN <rtg 0/1> <mode id hex> <width> <height> <depth> <pixel ns> <fetch load>
 *   TIMER <E-clock Hz>
 *   DEF <part> <text>                    what one unit of work is
 *   R <part> <unit> <median> <min> <max> <runs> <work per run> <ms per run>
 *   SKIP <part> <reason>
 *   INFO <part> <text>
 *   VOLUME <name> <device> <unit> <max transfer> <mask hex> <buffer mem type> <free bytes> <block size>
 *   WARN <kind> <text>
 *   DONE <seconds> | BREAK
 * Rates are per second: B/s for memory, disk and graphics, loops/s for the CPU
 * and FPU loops (the DEF line says how many operations one loop holds).
 *
 * Build (vbcc, OS 2.04 and up), one program for 68000 and up and a 68020 one:
 *   vc +aos68k -c99 -O2 -cpu=68000 -o amigent-bench src/native/amiga/tools/amigent-bench.c -lamiga
 *   vc +aos68k -c99 -O2 -cpu=68020 -o amigent-bench.020 src/native/amiga/tools/amigent-bench.c -lamiga
 * The FPU loop is written in assembler and only runs when AttnFlags shows an
 * FPU, so both builds start on a 68000.
 *
 * The part between "pure" and "end of pure" uses no OS call; the PC tests
 * build it with gcc (tests/test_bench_c.py).
 *
 * MIT licence, see LICENSE.
 */

#ifndef BENCH_HOST
#include <exec/types.h>
#include <exec/memory.h>
#include <exec/execbase.h>
#include <exec/io.h>
#include <dos/dos.h>
#include <dos/dosextens.h>
#include <dos/filehandler.h>
#include <devices/timer.h>
#include <devices/trackdisk.h>
#include <devices/newstyle.h>
#include <graphics/gfx.h>
#include <graphics/gfxbase.h>
#include <graphics/displayinfo.h>
#include <graphics/rastport.h>
#include <intuition/intuition.h>
#include <intuition/intuitionbase.h>
#include <intuition/screens.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/graphics.h>
#include <proto/intuition.h>
#include <proto/timer.h>

const char version[] = "$VER: amigent-bench 1.0 (02.12.2026)";
#endif

/* ---- pure: calibration, statistics, warnings, text. No OS calls. */

#define BENCH_FORMAT 1
#define BENCH_FAIL 0xFFFFFFFFUL  /* a run that could not be done (or Ctrl-C) */
#define BENCH_MAX_RUNS 9

/* One run of a part: do n units of work, give back the microseconds it took. */
typedef ULONG (*bench_fn)(void *ctx, ULONG n);

/* Work per second from work done in us microseconds; saturates at 2^32-1. */
static ULONG bench_rate(ULONG work, ULONG us)
{
    unsigned long long r;

    if (!us)
        us = 1;
    r = (unsigned long long)work * 1000000ULL / us;
    return r > 0xFFFFFFFFULL ? 0xFFFFFFFFUL : (ULONG)r;
}

/* n scaled so that a run of it takes about target_us, from a run of n that took us. */
static ULONG bench_scale(ULONG n, ULONG us, ULONG target_us, ULONG max_n)
{
    unsigned long long m;

    if (!us)
        m = (unsigned long long)n * 16;
    else
        m = ((unsigned long long)n * target_us + us / 2) / us;
    if (m < 1)
        m = 1;
    if (m > max_n)
        m = max_n;
    return (ULONG)m;
}

/* The work per run that takes about target_us: start with n, grow it while a
 * run is short (eight times while under a sixteenth, else to scale), at most
 * max_n. 0 when a run failed. *took gets the time of the last trial run. */
static ULONG bench_calibrate(bench_fn f, void *ctx, ULONG n, ULONG max_n, ULONG target_us, ULONG *took)
{
    ULONG us = 0;
    int tries;

    if (n < 1)
        n = 1;
    if (n > max_n)
        n = max_n;
    for (tries = 0; tries < 24; tries++) {
        us = f(ctx, n);
        if (us == BENCH_FAIL)
            return 0;
        if (us >= target_us / 2 || n >= max_n)
            break;
        if (us < target_us / 16) {
            n = n > max_n / 8 ? max_n : n * 8;
        } else {
            n = bench_scale(n, us, target_us, max_n);
        }
    }
    if (took)
        *took = us;
    if (us < target_us / 2 && n >= max_n)
        return n;  /* as much as allowed; a shorter run then */
    return bench_scale(n, us, target_us, max_n);
}

struct bench_stats {
    ULONG median, min, max;
    ULONG spread_permille;  /* (max - min) per thousand of the median */
};

static void bench_sort(ULONG *v, int n)
{
    int i, j;
    ULONG x;

    for (i = 1; i < n; i++) {
        x = v[i];
        for (j = i; j > 0 && v[j - 1] > x; j--)
            v[j] = v[j - 1];
        v[j] = x;
    }
}

static void bench_statistics(const ULONG *rates, int n, struct bench_stats *s)
{
    ULONG v[BENCH_MAX_RUNS];
    int i;

    s->median = s->min = s->max = s->spread_permille = 0;
    if (n < 1)
        return;
    if (n > BENCH_MAX_RUNS)
        n = BENCH_MAX_RUNS;
    for (i = 0; i < n; i++)
        v[i] = rates[i];
    bench_sort(v, n);
    s->min = v[0];
    s->max = v[n - 1];
    s->median = n & 1 ? v[n / 2] : (ULONG)(((unsigned long long)v[n / 2 - 1] + v[n / 2]) / 2);
    if (s->median)
        s->spread_permille = (ULONG)((unsigned long long)(s->max - s->min) * 1000 / s->median);
}

/* What the machine is like while it measures. */
struct bench_facts {
    int cpu;            /* 68000, 68010, 68020, 68030, 68040, 68060, 68080 */
    int caches_known;   /* CacheControl was asked (exec 37 and up) */
    ULONG cacr;         /* CACRF_ bits from CacheControl(0, 0) */
    int rtg;            /* front screen is on a graphics card */
    int depth;          /* front screen's planes, chipset screens */
    int pixel_ns;       /* nanoseconds per pixel: 140 lores, 70 hires, 35 super hires */
    int aga;
};

#define BENCH_CACHE_I 0x00000001UL   /* CACRF_EnableI */
#define BENCH_CACHE_D 0x00000100UL   /* CACRF_EnableD */
#define BENCH_COPYBACK 0x80000000UL  /* CACRF_CopyBack */

#define BENCH_W_ICACHE 1
#define BENCH_W_DCACHE 2
#define BENCH_W_DMA_HEAVY 4
#define BENCH_W_DMA_SOME 8

/* Bitplane fetches of the front screen in lores plane units: depth times
 * 140 ns over the pixel time. On OCS/ECS up to 4 take only the odd bus cycles,
 * the CPU's even ones stay free; from 8 on every cycle of the line goes to the
 * display. 0 on a graphics card. */
static int bench_fetch_load(const struct bench_facts *f)
{
    int speed;

    if (f->rtg || f->depth <= 0)
        return 0;
    speed = f->pixel_ns > 0 ? f->pixel_ns : 140;
    return (int)((long)f->depth * 140 / speed);
}

/* BENCH_W_ bits for what makes the numbers unreliable or low. AGA fetches
 * up to four times the data per cycle (FMODE), which a program cannot read
 * back, so the same load counts half there. */
static int bench_warnings(const struct bench_facts *f)
{
    int w = 0, load = bench_fetch_load(f);

    if (f->aga)
        load /= 2;
    if (f->caches_known && f->cpu >= 68020 && !(f->cacr & BENCH_CACHE_I))
        w |= BENCH_W_ICACHE;
    if (f->caches_known && f->cpu >= 68030 && !(f->cacr & BENCH_CACHE_D))
        w |= BENCH_W_DCACHE;
    if (load >= 8)
        w |= BENCH_W_DMA_HEAVY;
    else if (load > 4)
        w |= BENCH_W_DMA_SOME;
    return w;
}

/* A line under construction. */
struct bench_line {
    char text[200];
    int len;
};

static void bl_start(struct bench_line *b)
{
    b->len = 0;
    b->text[0] = 0;
}

static void bl_str(struct bench_line *b, const char *s)
{
    while (s && *s && b->len < (int)sizeof(b->text) - 2) {
        char c = *s++;
        b->text[b->len++] = c == '\t' || c == '\n' ? ' ' : c;
    }
    b->text[b->len] = 0;
}

static void bl_tab(struct bench_line *b)
{
    if (b->len < (int)sizeof(b->text) - 2)
        b->text[b->len++] = '\t';
    b->text[b->len] = 0;
}

static void bl_ulong(struct bench_line *b, ULONG v)
{
    char d[12];
    int n = 0;

    do {
        d[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n && b->len < (int)sizeof(b->text) - 2)
        b->text[b->len++] = d[--n];
    b->text[b->len] = 0;
}

static void bl_hex(struct bench_line *b, ULONG v)
{
    int i;

    for (i = 28; i >= 0 && b->len < (int)sizeof(b->text) - 2; i -= 4)
        b->text[b->len++] = "0123456789abcdef"[(v >> i) & 15];
    b->text[b->len] = 0;
}

static void bl_end(struct bench_line *b)
{
    b->text[b->len++] = '\n';
    b->text[b->len] = 0;
}

/* R <part> <unit> <median> <min> <max> <runs> <work per run> <ms per run> */
static void bench_result_line(struct bench_line *b, const char *part, const char *unit,
                              const struct bench_stats *s, int runs, ULONG work, ULONG us)
{
    bl_start(b);
    bl_str(b, "R");
    bl_tab(b);
    bl_str(b, part);
    bl_tab(b);
    bl_str(b, unit);
    bl_tab(b);
    bl_ulong(b, s->median);
    bl_tab(b);
    bl_ulong(b, s->min);
    bl_tab(b);
    bl_ulong(b, s->max);
    bl_tab(b);
    bl_ulong(b, (ULONG)runs);
    bl_tab(b);
    bl_ulong(b, work);
    bl_tab(b);
    bl_ulong(b, (us + 500) / 1000);
    bl_end(b);
}

/* The fixed integer loop; its result depends on every step so nothing can
 * be left out. One loop is 16 operations, counted in the source: */
#define BENCH_INT_OPS 16
static ULONG bench_int_loop(ULONG n, ULONG a)
{
    ULONG b = 0x9E3779B9UL, c = 7;

    while (n--) {                       /* compare and branch: 1 */
        a += b;                         /* 2 */
        b ^= a;                         /* 3 */
        a = (a << 3) | (a >> 29);       /* 4, 5, 6 */
        b -= c;                         /* 7 */
        c += a & 0xff;                  /* 8, 9 */
        a ^= b >> 5;                    /* 10, 11 */
        b += (ULONG)((UWORD)a * (UWORD)c); /* 12 (16 x 16 multiply), 13 */
        if (a & 1)                      /* 14 test, 15 branch */
            c++;                        /* 16 (half of the time) */
    }
    return a ^ b ^ c;
}

/* ---- end of pure */

#ifndef BENCH_HOST

struct IntuitionBase *IntuitionBase;
struct GfxBase *GfxBase;
struct Device *TimerBase;
struct Library *CyberGfxBase;

/* cybergraphics.library, from its public include (P96 offers it too) */
#define CYBRMATR_DEPTH 0x80000007UL
#define CYBRMATR_ISCYBERGFX 0x80000008UL
#define RECTFMT_ARGB 2
#define RECTFMT_LUT8 3
BOOL __IsCyberModeID(__reg("a6") void *, __reg("d0") ULONG id) = "\tjsr\t-54(a6)";
ULONG __GetCyberMapAttr(__reg("a6") void *, __reg("a0") struct BitMap *bm, __reg("d0") ULONG tag) = "\tjsr\t-96(a6)";
ULONG __ReadPixelArray(__reg("a6") void *, __reg("a0") APTR dst, __reg("d0") UWORD dx, __reg("d1") UWORD dy,
                       __reg("d2") UWORD mod, __reg("a1") struct RastPort *rp, __reg("d3") UWORD sx,
                       __reg("d4") UWORD sy, __reg("d5") UWORD w, __reg("d6") UWORD h,
                       __reg("d7") UBYTE fmt) = "\tjsr\t-120(a6)";
ULONG __WritePixelArray(__reg("a6") void *, __reg("a0") APTR src, __reg("d0") UWORD sx, __reg("d1") UWORD sy,
                        __reg("d2") UWORD mod, __reg("a1") struct RastPort *rp, __reg("d3") UWORD dx,
                        __reg("d4") UWORD dy, __reg("d5") UWORD w, __reg("d6") UWORD h,
                        __reg("d7") UBYTE fmt) = "\tjsr\t-126(a6)";

/* The FPU loop: four FPU operations a turn, n turns. Only called when
 * AttnFlags shows an FPU; the 68040 and 68060 do all four in hardware.
 * The assembler goes back to the build's CPU afterwards, so it picks no
 * 68020 branch forms in the 68000 build. */
#ifdef __M68020
#define BENCH_MACHINE "\tmachine\t68020\n"
#else
#define BENCH_MACHINE "\tmachine\t68000\n"
#endif
ULONG bench_fpu_asm(__reg("d0") ULONG n) =
    "\tmachine\t68020\n"
    "\tfpu\t1\n"
    "\tfmove.l\t#3,fp1\n"
    "\tfmove.l\t#1,fp0\n"
    ".bfpu:\n"
    "\tfadd.x\tfp1,fp0\n"
    "\tfmul.x\tfp1,fp0\n"
    "\tfsub.x\tfp1,fp0\n"
    "\tfdiv.x\tfp1,fp0\n"
    "\tsubq.l\t#1,d0\n"
    "\tbne.b\t.bfpu\n"
    "\tfmove.l\tfp0,d0\n"
    BENCH_MACHINE;

#define AFF_060 (1 << 7)
#define AFF_080 (1 << 10)

static struct EClockVal ev;
static ULONG eclock_hz;
static ULONG sink;  /* results of the loops end here, so they count */
static ULONG target_us = 1500000;
static int runs = 3;
static BOOL broken;

static unsigned long long now_ticks(void)
{
    ReadEClock(&ev);
    return ((unsigned long long)ev.ev_hi << 32) | ev.ev_lo;
}

static ULONG since(unsigned long long t0)
{
    unsigned long long d = now_ticks() - t0;

    d = d * 1000000ULL / eclock_hz;
    return d >= BENCH_FAIL ? BENCH_FAIL - 1 : (ULONG)d;
}

static BOOL check_break(void)
{
    if (!broken && (SetSignal(0, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C))
        broken = TRUE;
    return broken;
}

static void out(struct bench_line *b)
{
    PutStr((STRPTR)b->text);
}

static void line2(const char *kind, const char *part, const char *text)
{
    struct bench_line b;

    bl_start(&b);
    bl_str(&b, kind);
    bl_tab(&b);
    bl_str(&b, part);
    if (text) {
        bl_tab(&b);
        bl_str(&b, text);
    }
    bl_end(&b);
    out(&b);
}

/* Calibrate, run RUNS times, print R. FALSE when it could not be done. */
static BOOL measure(const char *part, const char *unit, bench_fn f, void *ctx, ULONG start,
                    ULONG max_n, ULONG work_per_n)
{
    ULONG n, took, us, rates[BENCH_MAX_RUNS], total = 0;
    struct bench_stats s;
    struct bench_line b;
    int i;

    if (check_break())
        return FALSE;
    if (work_per_n && max_n > 0x7FFFFFFFUL / work_per_n)
        max_n = 0x7FFFFFFFUL / work_per_n;  /* the work of a run fits 31 bits */
    n = bench_calibrate(f, ctx, start, max_n, target_us, &took);
    if (!n) {
        if (!broken)
            line2("SKIP", part, "a run failed");
        return FALSE;
    }
    for (i = 0; i < runs; i++) {
        if (check_break())
            return FALSE;
        us = f(ctx, n);
        if (us == BENCH_FAIL) {
            if (!broken)
                line2("SKIP", part, "a run failed");
            return FALSE;
        }
        total += us / runs;
        rates[i] = bench_rate(n * work_per_n, us);
    }
    bench_statistics(rates, runs, &s);
    bench_result_line(&b, part, unit, &s, runs, n * work_per_n, total);
    out(&b);
    return TRUE;
}

/* ---- CPU and FPU */

static ULONG run_int(void *ctx, ULONG n)
{
    unsigned long long t0 = now_ticks();

    sink ^= bench_int_loop(n, sink + 1);
    return since(t0);
}

static ULONG run_fpu(void *ctx, ULONG n)
{
    unsigned long long t0 = now_ticks();

    sink ^= bench_fpu_asm(n);
    return since(t0);
}

/* ---- memory */

struct membuf {
    ULONG *p;
    ULONG size;  /* bytes, a multiple of 64 */
};

static ULONG run_read(void *ctx, ULONG n)
{
    struct membuf *m = ctx;
    unsigned long long t0 = now_ticks();
    ULONG s = 0, i, words = m->size / 4;
    volatile ULONG *p;

    while (n--) {
        p = m->p;
        for (i = 0; i < words; i += 8, p += 8)
            s += p[0] + p[1] + p[2] + p[3] + p[4] + p[5] + p[6] + p[7];
    }
    sink ^= s;
    return since(t0);
}

static ULONG run_write(void *ctx, ULONG n)
{
    struct membuf *m = ctx;
    unsigned long long t0 = now_ticks();
    ULONG i, words = m->size / 4, v = n;
    volatile ULONG *p;

    while (n--) {
        p = m->p;
        for (i = 0; i < words; i += 8, p += 8) {
            p[0] = v; p[1] = v; p[2] = v; p[3] = v;
            p[4] = v; p[5] = v; p[6] = v; p[7] = v;
        }
    }
    return since(t0);
}

static ULONG run_copy(void *ctx, ULONG n)
{
    struct membuf *m = ctx;
    unsigned long long t0 = now_ticks();
    ULONG half = m->size / 2;

    while (n--)
        CopyMem(m->p, (UBYTE *)m->p + half, half);
    return since(t0);
}

static void memory_part(const char *kind, ULONG type, ULONG first)
{
    struct membuf m;
    char name[16];
    ULONG size;
    struct bench_line b;
    int k;

    m.p = NULL;
    for (size = first; size >= 16384; size /= 2) {
        if (AvailMem(type | MEMF_LARGEST) >= size + 65536 && (m.p = AllocMem(size, type)) != NULL)
            break;
    }
    if (!m.p) {
        line2("SKIP", kind, type & MEMF_FAST ? "no Fast RAM free" : "not enough Chip RAM free");
        return;
    }
    m.size = size;
    bl_start(&b);
    bl_str(&b, "buffer ");
    bl_ulong(&b, size);
    bl_str(&b, " bytes at $");
    bl_hex(&b, (ULONG)m.p);
    line2("INFO", kind, b.text);
    for (k = 0; k < 3 && !broken; k++) {
        static const char *what[] = {"_read", "_write", "_copy"};
        int i, j;

        for (i = 0; kind[i] && i < 8; i++)
            name[i] = kind[i];
        for (j = 0; what[k][j]; j++)
            name[i++] = what[k][j];
        name[i] = 0;
        if (k == 0)
            measure(name, "B/s", run_read, &m, 4, 0x7FFFFFFFUL / size, size);
        else if (k == 1)
            measure(name, "B/s", run_write, &m, 4, 0x7FFFFFFFUL / size, size);
        else
            measure(name, "B/s", run_copy, &m, 4, 0x7FFFFFFFUL / (size / 2), size / 2);
    }
    FreeMem(m.p, size);
}

/* ---- disk, through the file system */

#define CHUNK 65536UL

struct diskctx {
    char path[256];
    UBYTE *buf;
    ULONG chunks;  /* the file's size, for reading */
};

static ULONG run_disk_write(void *ctx, ULONG n)
{
    struct diskctx *d = ctx;
    unsigned long long t0 = now_ticks();
    BPTR fh = Open((STRPTR)d->path, MODE_NEWFILE);
    ULONG i;

    if (!fh)
        return BENCH_FAIL;
    for (i = 0; i < n; i++) {
        if (Write(fh, d->buf, CHUNK) != (LONG)CHUNK || check_break()) {
            Close(fh);
            return BENCH_FAIL;
        }
    }
    Close(fh);
    d->chunks = n;
    return since(t0);
}

static ULONG run_disk_read(void *ctx, ULONG n)
{
    struct diskctx *d = ctx;
    unsigned long long t0 = now_ticks();
    ULONG i, k;
    BPTR fh;

    for (k = 0; k < n; k++) {
        if (!(fh = Open((STRPTR)d->path, MODE_OLDFILE)))
            return BENCH_FAIL;
        for (i = 0; i < d->chunks; i++) {
            if (Read(fh, d->buf, CHUNK) != (LONG)CHUNK || check_break()) {
                Close(fh);
                return BENCH_FAIL;
            }
        }
        Close(fh);
    }
    return since(t0);
}

/* ---- disk, raw: CMD_READ from the partition's first block, read only */

struct rawctx {
    struct IOStdReq *io;
    UBYTE *buf;
    ULONG chunk;
    UWORD cmd;                       /* CMD_READ, TD_READ64 or NSCMD_TD_READ64 */
    unsigned long long start, limit; /* bytes; limit: how far reads may go */
};

/* One read at byte offset at; the 64-bit commands take its high half in io_Actual. */
static BOOL raw_read(struct rawctx *r, unsigned long long at, ULONG length)
{
    r->io->io_Command = r->cmd;
    r->io->io_Data = r->buf;
    r->io->io_Length = length;
    r->io->io_Offset = (ULONG)at;
    r->io->io_Actual = r->cmd == CMD_READ ? 0 : (ULONG)(at >> 32);
    return !DoIO((struct IORequest *)r->io) && r->io->io_Actual == length;
}

static ULONG run_raw(void *ctx, ULONG n)
{
    struct rawctx *r = ctx;
    unsigned long long t0 = now_ticks(), at = r->start;
    ULONG i;

    for (i = 0; i < n; i++) {
        if (at + r->chunk > r->limit)
            at = r->start;  /* round again from the start */
        if (!raw_read(r, at, r->chunk) || check_break())
            return BENCH_FAIL;
        at += r->chunk;
    }
    return since(t0);
}

/* NSCMD_TD_READ64 when the device lists it (New Style Device), else TD_READ64
 * when a one-block read with it works (TD64), else 0. */
static UWORD read64_command(struct rawctx *r, ULONG block)
{
    struct NSDeviceQueryResult q;
    UWORD *cmd;

    q.nsdqr_DevQueryFormat = 0;
    q.nsdqr_SizeAvailable = 0;
    q.nsdqr_SupportedCommands = NULL;
    r->io->io_Command = NSCMD_DEVICEQUERY;
    r->io->io_Data = &q;
    r->io->io_Length = sizeof(q);
    r->io->io_Actual = 0;
    if (!DoIO((struct IORequest *)r->io) && r->io->io_Actual >= 16 && q.nsdqr_SizeAvailable >= 16
        && q.nsdqr_DeviceType == NSDEVTYPE_TRACKDISK && q.nsdqr_SupportedCommands) {
        for (cmd = (UWORD *)q.nsdqr_SupportedCommands; *cmd; cmd++)
            if (*cmd == NSCMD_TD_READ64)
                return NSCMD_TD_READ64;
    }
    r->cmd = TD_READ64;
    if (raw_read(r, r->start, block))
        return TD_READ64;
    return 0;
}

struct volinfo {
    char name[64], device[64];
    ULONG unit, flags, maxtransfer, mask, memtype, blocksize;
    unsigned long long start, size;  /* the partition, bytes */
    BOOL has_device;
    unsigned long long free;
};

static void bstr_copy(char *to, BPTR b, int size)
{
    UBYTE *s = (UBYTE *)BADDR(b);
    int n, i;

    to[0] = 0;
    if (!s || !TypeOfMem(s))
        return;
    n = s[0];
    if (n > size - 1)
        n = size - 1;
    for (i = 0; i < n; i++)
        to[i] = (char)s[i + 1];
    to[n] = 0;
}

/* The volume behind lock: name, free space, and from the DOS device entry its
 * device, unit and DosEnvec. RAM: and handlers without a device have none. */
static void volume_info(BPTR lock, struct volinfo *v)
{
    struct InfoData *id = AllocMem(sizeof(struct InfoData), MEMF_PUBLIC | MEMF_CLEAR);
    struct FileLock *fl = (struct FileLock *)BADDR(lock);
    struct DosList *dl;
    char path[256];
    int i;

    for (i = 0; i < (int)sizeof(*v); i++)
        ((char *)v)[i] = 0;
    if (NameFromLock(lock, (STRPTR)path, sizeof(path))) {
        for (i = 0; path[i] && path[i] != ':' && i < (int)sizeof(v->name) - 1; i++)
            v->name[i] = path[i];
        v->name[i] = 0;
    }
    if (id && Info(lock, id)) {
        v->blocksize = id->id_BytesPerBlock;
        v->free = (unsigned long long)(id->id_NumBlocks - id->id_NumBlocksUsed) * id->id_BytesPerBlock;
    }
    if (id)
        FreeMem(id, sizeof(struct InfoData));
    dl = LockDosList(LDF_DEVICES | LDF_READ);
    while ((dl = NextDosEntry(dl, LDF_DEVICES)) != NULL) {
        struct FileSysStartupMsg *fssm;
        struct DosEnvec *de;

        if (dl->dol_Task != fl->fl_Task)
            continue;
        fssm = (struct FileSysStartupMsg *)BADDR(dl->dol_misc.dol_handler.dol_Startup);
        if ((ULONG)fssm < 1024 || ((ULONG)fssm & 3) || !TypeOfMem(fssm))
            break;
        de = (struct DosEnvec *)BADDR(fssm->fssm_Environ);
        if (!de || !TypeOfMem(de) || de->de_TableSize < DE_BLKSPERTRACK)
            break;
        bstr_copy(v->device, fssm->fssm_Device, sizeof(v->device));
        if (!v->device[0])
            break;
        v->has_device = TRUE;
        v->unit = fssm->fssm_Unit;
        v->flags = fssm->fssm_Flags;
        v->maxtransfer = de->de_TableSize >= DE_MAXTRANSFER ? de->de_MaxTransfer : 0;
        v->mask = de->de_TableSize >= DE_MASK ? de->de_Mask : 0xFFFFFFFFUL;
        v->memtype = de->de_TableSize >= DE_MEMBUFTYPE ? de->de_BufMemType : MEMF_PUBLIC;
        {
            unsigned long long block = (unsigned long long)de->de_SizeBlock * 4;
            unsigned long long track = block * de->de_Surfaces * de->de_BlocksPerTrack;
            unsigned long long start = track * de->de_LowCyl;
            unsigned long long size = track * (de->de_HighCyl - de->de_LowCyl + 1);

            v->start = start;
            v->size = size;
        }
        break;
    }
    UnLockDosList(LDF_DEVICES | LDF_READ);
}

static void raw_part(struct volinfo *v)
{
    struct MsgPort *port;
    struct rawctx r;
    ULONG chunk = 131072, block = v->blocksize ? v->blocksize : 512;
    BOOL wide;

    if (!v->has_device) {
        line2("SKIP", "disk_raw", "the folder's volume has no device to read from");
        return;
    }
    if (v->maxtransfer && chunk > v->maxtransfer)
        chunk = v->maxtransfer;
    chunk -= chunk % block;
    if (chunk < block)
        chunk = block;
    r.chunk = chunk;
    r.start = v->start;
    r.limit = v->start + (v->size > 64 * 1048576ULL ? 64 * 1048576ULL : v->size);
    wide = r.limit > 0xFFFFFFFFULL;  /* past 4 GB: CMD_READ cannot address it */
    if (r.limit < r.start + chunk) {
        line2("SKIP", "disk_raw", "the partition is too small");
        return;
    }
    if (!(r.buf = AllocMem(chunk, (v->memtype ? v->memtype : MEMF_PUBLIC) | MEMF_PUBLIC))) {
        line2("SKIP", "disk_raw", "no memory for the buffer");
        return;
    }
    if ((ULONG)r.buf & ~v->mask) {
        FreeMem(r.buf, chunk);
        line2("SKIP", "disk_raw", "the buffer lies outside the device's Mask");
        return;
    }
    port = CreateMsgPort();
    r.io = port ? (struct IOStdReq *)CreateIORequest(port, sizeof(struct IOStdReq)) : NULL;
    if (r.io && !OpenDevice((STRPTR)v->device, v->unit, (struct IORequest *)r.io, v->flags)) {
        struct bench_line b;

        r.cmd = CMD_READ;
        if (wide)
            r.cmd = read64_command(&r, block);
        if (!r.cmd) {
            line2("SKIP", "disk_raw", "the partition lies beyond 4 GB and the device knows no 64-bit "
                                      "reads (NSCMD_TD_READ64 or TD_READ64)");
        } else {
            bl_start(&b);
            bl_str(&b, r.cmd == CMD_READ ? "CMD_READ" : r.cmd == TD_READ64 ? "TD_READ64" : "NSCMD_TD_READ64");
            bl_str(&b, " of ");
            bl_ulong(&b, chunk);
            bl_str(&b, " bytes a request from the partition's start, read only");
            line2("INFO", "disk_raw", b.text);
            measure("disk_raw", "B/s", run_raw, &r, 4, (ULONG)((r.limit - r.start) / chunk) * 4, chunk);
        }
        CloseDevice((struct IORequest *)r.io);
    } else {
        line2("SKIP", "disk_raw", "the device did not open");
    }
    if (r.io)
        DeleteIORequest((struct IORequest *)r.io);
    if (port)
        DeleteMsgPort(port);
    FreeMem(r.buf, chunk);
}

static void disk_part(const char *folder, BOOL raw)
{
    struct diskctx d;
    struct volinfo v;
    struct bench_line b;
    BPTR lock = Lock((STRPTR)folder, ACCESS_READ);
    ULONG max_chunks, i;
    int n;

    if (!lock) {
        line2("SKIP", "disk", "the folder is not there");
        return;
    }
    volume_info(lock, &v);
    UnLock(lock);
    bl_start(&b);
    bl_str(&b, "VOLUME");
    bl_tab(&b);
    bl_str(&b, v.name);
    bl_tab(&b);
    bl_str(&b, v.has_device ? v.device : "-");
    bl_tab(&b);
    bl_ulong(&b, v.unit);
    bl_tab(&b);
    bl_ulong(&b, v.maxtransfer);
    bl_tab(&b);
    bl_hex(&b, v.mask);
    bl_tab(&b);
    bl_ulong(&b, v.memtype);
    bl_tab(&b);
    bl_ulong(&b, v.free > 0xFFFFFFFFULL ? 0xFFFFFFFFUL : (ULONG)v.free);
    bl_tab(&b);
    bl_ulong(&b, v.blocksize);
    bl_end(&b);
    out(&b);

    n = 0;
    for (i = 0; folder[i] && n < 200; i++)
        d.path[n++] = folder[i];
    if (n && d.path[n - 1] != ':' && d.path[n - 1] != '/')
        d.path[n++] = '/';
    for (i = 0; "amigent-bench.tmp"[i]; i++)
        d.path[n++] = "amigent-bench.tmp"[i];
    d.path[n] = 0;
    max_chunks = v.free > 2 * 1048576ULL ? (ULONG)((v.free - 1048576ULL) / CHUNK) : 0;
    if (max_chunks > 1024)
        max_chunks = 1024;  /* 64 MB */
    if (max_chunks < 8) {
        line2("SKIP", "disk", "less than 1.5 MB free in the folder");
    } else if (!(d.buf = AllocMem(CHUNK, MEMF_PUBLIC))) {
        line2("SKIP", "disk", "no memory for the buffer");
    } else {
        for (i = 0; i < CHUNK; i++)
            d.buf[i] = (UBYTE)(i * 7);
        d.chunks = 0;
        if (measure("disk_write", "B/s", run_disk_write, &d, 4, max_chunks, CHUNK) && d.chunks) {
            bl_start(&b);
            bl_str(&b, "file of ");
            bl_ulong(&b, d.chunks * CHUNK);
            bl_str(&b, " bytes in Read/Write calls of 65536 bytes");
            line2("INFO", "disk", b.text);
            measure("disk_read", "B/s", run_disk_read, &d, 1, 16, d.chunks * CHUNK);
        }
        FreeMem(d.buf, CHUNK);
        DeleteFile((STRPTR)d.path);
    }
    if (raw && !broken)
        raw_part(&v);
}

/* ---- graphics */

struct blitctx {
    struct BitMap *src, *dst;
    UWORD w, h;
};

static ULONG run_blit(void *ctx, ULONG n)
{
    struct blitctx *c = ctx;
    unsigned long long t0 = now_ticks();

    while (n--)
        BltBitMap(c->src, 0, 0, c->dst, 0, 0, c->w, c->h, 0xC0, 0xFF, NULL);
    WaitBlit();
    return since(t0);
}

/* A bitmap of its own: AllocBitMap from graphics 39 on (with friend: on a
 * card where the friend is), else planes from AllocRaster in Chip RAM. */
static struct BitMap *new_bitmap(UWORD w, UWORD h, UWORD depth, struct BitMap *friend)
{
    struct BitMap *bm;
    int i;

    if (GfxBase->LibNode.lib_Version >= 39)
        return AllocBitMap(w, h, depth, 0, friend);
    if (depth > 8 || !(bm = AllocMem(sizeof(struct BitMap), MEMF_PUBLIC | MEMF_CLEAR)))
        return NULL;
    InitBitMap(bm, depth, w, h);
    for (i = 0; i < depth; i++) {
        if (!(bm->Planes[i] = AllocRaster(w, h))) {
            while (--i >= 0)
                FreeRaster(bm->Planes[i], w, h);
            FreeMem(bm, sizeof(struct BitMap));
            return NULL;
        }
    }
    return bm;
}

static void free_bitmap(struct BitMap *bm, UWORD w, UWORD h)
{
    int i;

    if (!bm)
        return;
    WaitBlit();
    if (GfxBase->LibNode.lib_Version >= 39) {
        FreeBitMap(bm);
        return;
    }
    for (i = 0; i < bm->Depth; i++)
        FreeRaster(bm->Planes[i], w, h);
    FreeMem(bm, sizeof(struct BitMap));
}

static ULONG depth_of(struct BitMap *bm)
{
    return GfxBase->LibNode.lib_Version >= 39 ? GetBitMapAttr(bm, BMA_DEPTH) : bm->Depth;
}

struct pixctx {
    APTR buf;
    struct RastPort *rp;
    UWORD w, h, mod;
    UBYTE fmt;
    BOOL write;
};

static ULONG run_pixels(void *ctx, ULONG n)
{
    struct pixctx *c = ctx;
    unsigned long long t0 = now_ticks();

    while (n--) {
        if (c->write)
            __WritePixelArray(CyberGfxBase, c->buf, 0, 0, c->mod, c->rp, 0, 0, c->w, c->h, c->fmt);
        else
            __ReadPixelArray(CyberGfxBase, c->buf, 0, 0, c->mod, c->rp, 0, 0, c->w, c->h, c->fmt);
    }
    return since(t0);
}

static void gfx_part(BOOL want_gfx, BOOL want_rtg)
{
    struct Screen *scr = LockPubScreen(NULL);
    struct blitctx c;
    struct BitMap *scrbm, *copy = NULL;
    BOOL card = FALSE;
    ULONG depth;
    UWORD w, h;

    if (!scr) {
        line2("SKIP", "gfx", "no public screen");
        return;
    }
    scrbm = scr->RastPort.BitMap;
    card = CyberGfxBase && __GetCyberMapAttr(CyberGfxBase, scrbm, CYBRMATR_ISCYBERGFX);
    depth = card ? __GetCyberMapAttr(CyberGfxBase, scrbm, CYBRMATR_DEPTH) : depth_of(scrbm);
    w = scr->Width < 640 ? scr->Width : 640;
    h = scr->Height < 480 ? scr->Height : 480;

    if (want_gfx) {
        /* the blitter on two planar Chip RAM bitmaps of 640 x 256 x 4 */
        c.w = 640;
        c.h = 256;
        c.src = new_bitmap(c.w, c.h, 4, NULL);
        c.dst = c.src ? new_bitmap(c.w, c.h, 4, NULL) : NULL;
        if (c.src && c.dst) {
            line2("DEF", "gfx_blit", "BltBitMap of 640 x 256 x 4 planes between two Chip RAM bitmaps");
            measure("gfx_blit", "B/s", run_blit, &c, 4, 100000, 640 / 8 * 256 * 4);
        } else {
            line2("SKIP", "gfx_blit", "not enough Chip RAM for two bitmaps");
        }
        free_bitmap(c.dst, c.w, c.h);
        free_bitmap(c.src, c.w, c.h);
        if (!broken) {
            /* the Workbench screen into a hidden bitmap like it, read only for the screen */
            if (!card && depth > 8)
                depth = 8;
            copy = new_bitmap(w, h, (UWORD)depth, GfxBase->LibNode.lib_Version >= 39 ? scrbm : NULL);
            if (copy) {
                c.src = scrbm;
                c.dst = copy;
                c.w = w;
                c.h = h;
                line2("DEF", "gfx_screen_copy", card ? "BltBitMap from the Workbench screen to a hidden bitmap on the graphics card"
                                                      : "BltBitMap from the Workbench screen to a hidden Chip RAM bitmap");
                measure("gfx_screen_copy", "B/s", run_blit, &c, 4, 100000,
                        card ? (ULONG)w * h * ((depth + 7) / 8) : (ULONG)(w / 8) * h * depth);
            } else {
                line2("SKIP", "gfx_screen_copy", "no memory for a bitmap like the screen");
            }
        }
    }
    if (want_rtg && !broken) {
        if (!CyberGfxBase) {
            line2("SKIP", "rtg", "no cybergraphics.library (no graphics card software)");
        } else if (!card) {
            line2("SKIP", "rtg", "the Workbench screen is not on a graphics card");
        } else {
            struct pixctx p;
            struct RastPort rp;
            ULONG bpp = depth <= 8 ? 1 : 4, size;

            if (!copy)
                copy = new_bitmap(w, h, (UWORD)depth, scrbm);
            p.w = w;
            p.h = h;
            p.mod = (UWORD)(w * bpp);
            p.fmt = bpp == 1 ? RECTFMT_LUT8 : RECTFMT_ARGB;
            size = (ULONG)w * h * bpp;
            p.buf = AllocMem(size, MEMF_PUBLIC | MEMF_CLEAR);
            if (!p.buf || !copy) {
                line2("SKIP", "rtg", "no memory for the pixel buffer");
            } else {
                line2("DEF", "rtg_write", bpp == 1 ? "WritePixelArray, 8-bit pixels from memory to a hidden bitmap on the card"
                                                   : "WritePixelArray, 32-bit ARGB pixels from memory to a hidden bitmap on the card");
                InitRastPort(&rp);
                rp.BitMap = copy;
                p.rp = &rp;
                p.write = TRUE;
                measure("rtg_write", "B/s", run_pixels, &p, 2, 100000, size);
                line2("DEF", "rtg_read", "ReadPixelArray from the Workbench screen into memory, read only");
                p.rp = &scr->RastPort;
                p.write = FALSE;
                if (!broken)
                    measure("rtg_read", "B/s", run_pixels, &p, 2, 100000, size);
            }
            if (p.buf)
                FreeMem(p.buf, size);
        }
    }
    if (copy)
        free_bitmap(copy, w, h);
    UnlockPubScreen(NULL, scr);
}

/* ---- what the machine is like */

static int cpu_of(UWORD attn)
{
    if (attn & AFF_080) return 68080;
    if (attn & AFF_060) return 68060;
    if (attn & AFF_68040) return 68040;
    if (attn & AFF_68030) return 68030;
    if (attn & AFF_68020) return 68020;
    if (attn & AFF_68010) return 68010;
    return 68000;
}

static const char *fpu_of(UWORD attn)
{
    if (attn & AFF_FPU40) return "internal";
    if (attn & AFF_68882) return "68882";
    if (attn & AFF_68881) return "68881";
    return "none";
}

static void front_screen(struct bench_facts *f, ULONG *mode, UWORD *w, UWORD *h)
{
    ULONG lock = LockIBase(0);
    struct Screen *s = IntuitionBase->FirstScreen;
    struct DisplayInfo di;

    *mode = 0;
    *w = *h = 0;
    if (s) {
        *mode = GetVPModeID(&s->ViewPort);
        *w = s->Width;
        *h = s->Height;
        f->depth = s->RastPort.BitMap ? s->RastPort.BitMap->Depth : 0;
    }
    UnlockIBase(lock);
    f->rtg = *mode != 0xFFFFFFFFUL && CyberGfxBase && __IsCyberModeID(CyberGfxBase, *mode);
    if (!f->rtg && *mode != 0xFFFFFFFFUL
        && GetDisplayInfoData(NULL, (UBYTE *)&di, sizeof(di), DTAG_DISP, *mode))
        f->pixel_ns = di.PixelSpeed;
}

/* word as a whole word in the space separated list */
static BOOL want_word(const char *list, const char *word)
{
    int i, j;

    for (i = 0; list[i]; i++) {
        if (i && list[i - 1] != ' ')
            continue;
        for (j = 0; word[j] && list[i + j] == word[j]; j++)
            ;
        if (!word[j] && (list[i + j] == 0 || list[i + j] == ' '))
            return TRUE;
    }
    return FALSE;
}

int main(void)
{
    LONG opts[5] = {0, 0, 0, 0, 0};
    struct RDArgs *rd = ReadArgs("PARTS/K,FOLDER/K,MS/N,RUNS/N,RAW/S", opts, NULL);
    char parts[80], folder[200];
    struct MsgPort *tport;
    struct timerequest *treq;
    struct bench_facts f;
    struct bench_line b;
    unsigned long long t0;
    UWORD attn = SysBase->AttnFlags, sw, sh;
    ULONG mode, chip, fast;
    BOOL raw;
    int i, w;

    if (!rd) {
        PutStr("ERROR\tusage: amigent-bench [PARTS <list>] [FOLDER <dir>] [MS <n>] [RUNS <n>] [RAW]\n");
        return RETURN_ERROR;
    }
    for (i = 0; i < (int)sizeof(parts) - 1 && opts[0] && ((char *)opts[0])[i]; i++)
        parts[i] = ((char *)opts[0])[i] | 0x20;
    parts[i] = 0;
    if (!opts[0]) {
        const char *all = "cpu,fpu,chip,fast,disk,gfx,rtg";
        for (i = 0; all[i]; i++)
            parts[i] = all[i];
        parts[i] = 0;
    }
    folder[0] = 'T';
    folder[1] = ':';
    folder[2] = 0;
    for (i = 0; i < (int)sizeof(folder) - 1 && opts[1] && ((char *)opts[1])[i]; i++)
        folder[i] = ((char *)opts[1])[i];
    if (opts[1])
        folder[i] = 0;
    if (opts[2]) {
        LONG ms = *(LONG *)opts[2];
        target_us = (ULONG)(ms < 200 ? 200 : ms > 10000 ? 10000 : ms) * 1000;
    }
    if (opts[3]) {
        LONG n = *(LONG *)opts[3];
        runs = n < 1 ? 1 : n > BENCH_MAX_RUNS ? BENCH_MAX_RUNS : (int)n;
    }
    raw = opts[4] != 0;
    FreeArgs(rd);

    IntuitionBase = (struct IntuitionBase *)OpenLibrary("intuition.library", 37);
    GfxBase = (struct GfxBase *)OpenLibrary("graphics.library", 37);
    CyberGfxBase = OpenLibrary("cybergraphics.library", 40);
    tport = CreateMsgPort();
    treq = tport ? (struct timerequest *)CreateIORequest(tport, sizeof(struct timerequest)) : NULL;
    if (!IntuitionBase || !GfxBase || !treq || OpenDevice(TIMERNAME, UNIT_MICROHZ, (struct IORequest *)treq, 0)) {
        PutStr("ERROR\tneeds OS 2.04 (intuition, graphics 37) and timer.device\n");
        if (treq)
            DeleteIORequest((struct IORequest *)treq);
        if (tport)
            DeleteMsgPort(tport);
        if (CyberGfxBase)
            CloseLibrary(CyberGfxBase);
        if (GfxBase)
            CloseLibrary((struct Library *)GfxBase);
        if (IntuitionBase)
            CloseLibrary((struct Library *)IntuitionBase);
        return RETURN_FAIL;
    }
    TimerBase = treq->tr_node.io_Device;
    eclock_hz = ReadEClock(&ev);
    t0 = now_ticks();

    for (i = 0; i < (int)sizeof(f); i++)
        ((char *)&f)[i] = 0;
    f.cpu = cpu_of(attn);
    f.aga = (GfxBase->ChipRevBits0 & GFXF_AA_ALICE) != 0;
    if (SysBase->LibNode.lib_Version >= 37 && f.cpu >= 68020) {
        f.caches_known = 1;
        f.cacr = CacheControl(0, 0);
    }
    front_screen(&f, &mode, &sw, &sh);
    chip = AvailMem(MEMF_CHIP);
    fast = AvailMem(MEMF_FAST);

    bl_start(&b);
    bl_str(&b, "BENCH");
    bl_tab(&b);
    bl_ulong(&b, BENCH_FORMAT);
    bl_tab(&b);
#ifdef __M68020
    bl_str(&b, "68020");
#else
    bl_str(&b, "68000");
#endif
    bl_end(&b);
    out(&b);
    bl_start(&b);
    bl_str(&b, "SYSTEM");
    bl_tab(&b);
    bl_ulong(&b, (ULONG)f.cpu);
    bl_tab(&b);
    bl_str(&b, fpu_of(attn));
    bl_tab(&b);
    bl_ulong(&b, SysBase->LibNode.lib_Version);
    bl_str(&b, ".");
    bl_ulong(&b, SysBase->LibNode.lib_Revision);
    bl_tab(&b);
    bl_ulong(&b, GfxBase->LibNode.lib_Version);
    bl_tab(&b);
    bl_str(&b, f.aga ? "AGA" : (GfxBase->ChipRevBits0 & GFXF_HR_DENISE) ? "ECS" : "OCS");
    bl_tab(&b);
    bl_ulong(&b, chip);
    bl_tab(&b);
    bl_ulong(&b, fast);
    bl_end(&b);
    out(&b);
    bl_start(&b);
    bl_str(&b, "CACHE");
    bl_tab(&b);
    bl_ulong(&b, (ULONG)f.caches_known);
    bl_tab(&b);
    bl_hex(&b, f.cacr);
    bl_tab(&b);
    bl_ulong(&b, (f.cacr & BENCH_CACHE_I) != 0);
    bl_tab(&b);
    bl_ulong(&b, (f.cacr & BENCH_CACHE_D) != 0);
    bl_tab(&b);
    bl_ulong(&b, (f.cacr & BENCH_COPYBACK) != 0);
    bl_end(&b);
    out(&b);
    bl_start(&b);
    bl_str(&b, "SCREEN");
    bl_tab(&b);
    bl_ulong(&b, (ULONG)f.rtg);
    bl_tab(&b);
    bl_hex(&b, mode);
    bl_tab(&b);
    bl_ulong(&b, sw);
    bl_tab(&b);
    bl_ulong(&b, sh);
    bl_tab(&b);
    bl_ulong(&b, (ULONG)f.depth);
    bl_tab(&b);
    bl_ulong(&b, (ULONG)f.pixel_ns);
    bl_tab(&b);
    bl_ulong(&b, (ULONG)bench_fetch_load(&f));
    bl_end(&b);
    out(&b);
    bl_start(&b);
    bl_str(&b, "TIMER");
    bl_tab(&b);
    bl_ulong(&b, eclock_hz);
    bl_end(&b);
    out(&b);

    w = bench_warnings(&f);
    if (w & BENCH_W_ICACHE)
        line2("WARN", "cache", "the instruction cache is off: everything runs slower than it can");
    if (w & BENCH_W_DCACHE)
        line2("WARN", "cache", "the data cache is off: memory reads are slower than they can be");
    if (w & BENCH_W_DMA_HEAVY)
        line2("WARN", "dma", "the front screen's bitplanes take every Chip RAM cycle on their lines: "
                             "Chip RAM, blitter and a CPU without Fast RAM measure low");
    if (w & BENCH_W_DMA_SOME)
        line2("WARN", "dma", "the front screen's bitplanes take some Chip RAM cycles: "
                             "Chip RAM and blitter measure a little low");

    for (i = 0; parts[i]; i++)
        if (parts[i] == ',')
            parts[i] = ' ';
#define WANT(word) (want_word(parts, word))
    {
        if (WANT("cpu") && !broken) {
            line2("DEF", "cpu_int", "loops/s of a fixed C loop of 16 integer operations "
                                    "(add, sub, xor, and, or, shifts, 16x16 multiply, test and branch)");
            measure("cpu_int", "loops/s", run_int, NULL, 1000, 0x7FFFFFFFUL, 1);
        }
        if (WANT("fpu") && !broken) {
            if (attn & (AFF_68881 | AFF_68882 | AFF_FPU40)) {
                line2("DEF", "fpu", "loops/s of 4 FPU operations (fadd, fmul, fsub, fdiv on extended precision)");
                measure("fpu", "loops/s", run_fpu, NULL, 1000, 0x7FFFFFFFUL, 1);
            } else {
                line2("SKIP", "fpu", "no FPU");
            }
        }
        if (WANT("chip") && !broken)
            memory_part("chip", MEMF_CHIP, 131072);
        if (WANT("fast") && !broken)
            memory_part("fast", MEMF_FAST, 1048576);
        if (WANT("disk") && !broken)
            disk_part(folder, raw);
        if ((WANT("gfx") || WANT("rtg")) && !broken)
            gfx_part(WANT("gfx"), WANT("rtg"));
    }

    if (broken) {
        PutStr("BREAK\n");
    } else {
        bl_start(&b);
        bl_str(&b, "DONE");
        bl_tab(&b);
        bl_ulong(&b, since(t0) / 1000000);
        bl_end(&b);
        out(&b);
    }
    CloseDevice((struct IORequest *)treq);
    DeleteIORequest((struct IORequest *)treq);
    DeleteMsgPort(tport);
    if (CyberGfxBase)
        CloseLibrary(CyberGfxBase);
    CloseLibrary((struct Library *)GfxBase);
    CloseLibrary((struct Library *)IntuitionBase);
    return broken ? RETURN_WARN : RETURN_OK;
}

#endif /* BENCH_HOST */
