/* The second half of planar-bench.c, see scripts/planar_bench.py: the parts of
 * amigentd.c above, timed one by one on a chipset screen's worth of text. */

struct Device *TimerBase;
struct GfxBase *GfxBase;
static struct timerequest treq;

static ULONG now(void)
{
    struct EClockVal ev;
    ReadEClock(&ev);
    return ev.ev_lo;
}

static ULONG khz;
static struct BitMap *bm;
static struct RastPort rp;
static BOOL quick;

static void line(LONG y, LONG n)
{
    static const char *words[] = {"Assign >NIL: CLIPS: RAM:Clipboards", "If EXISTS SYS:firstboot",
        "  Delete >NIL: SYS:firstboot QUIET", "EndIf", "Path C: S: Workbench3.1:System ADD", "Copy >NIL: ENVARC: RAM:ENV ALL"};
    const char *s = words[n % 6];
    Move(&rp, 180, y + 6);
    SetAPen(&rp, 1);
    Text(&rp, s, strlen(s));
}

/* Marks, grabs and packs what changed, prints what each step took. */
static void run(const char *name, BOOL ext, BOOL force)
{
    LONG ty, tx, n = 0, i, bytes = 0, dy, m[16];
    ULONG t0, scan, grab, order, find, pack, back;

    for (i = 0; i < 16; i++)
        m[i] = 0;
    WaitBlit();
    Forbid();
    t0 = now();
    for (ty = 0; ty < prows; ty++)
        scan_changes(bm, ty, 0, pcols - 1, 0, 1);
    scan = now() - t0;
    t0 = now();
    for (ty = 0; ty < prows; ty++)
        for (tx = 0; tx < pcols; tx++)
            if (force || (pvalid[ty * pcols + tx] & DIFF)) {
                if (force)
                    plo[ty * pcols + tx] = 0, phi[ty * pcols + tx] = 63;
                grab_tile(bm, tx, ty, plo[ty * pcols + tx], phi[ty * pcols + tx]);
                pvalid[ty * pcols + tx] = (pvalid[ty * pcols + tx] & ~DIFF) | SEND, n++;
            }
    grab = now() - t0;
    t0 = now();
    n = order_tiles(pvalid, pcols, (UWORD *)porder, 0, 0, pcols - 1, prows - 1, 50, 220);
    order = now() - t0;
    t0 = now();
    dy = ext && !force ? find_dy(n) : 0;
    find = now() - t0;
    t0 = now();
    for (i = 0; i < n; i++) {
        LONG t = ((UWORD *)porder)[i], method, b, ttx = t % pcols, tty = t / pcols;
        LONG shift = !force && dy && shift_ok(ttx, tty, 64, dy) ? dy : 0;
        BOOL done = FALSE;
        if (quick)
            bytes += 13 + quick_tile(ttx, tty, 64, plo[t], phi[t], !force, !dy, shift, &method, &b, &done);
        else
            bytes += 13 + planar_tile(ttx, tty, 8, 64, ext, !force, shift, &method, &b);
        if (done)
            pvalid[t] |= KEPT;
        m[method & 15]++;
    }
    pack = now() - t0;
    t0 = now();
    for (i = 0; i < n; i++) {
        LONG t = ((UWORD *)porder)[i], ttx = t % pcols, tty = t / pcols, p, at;
        for (p = 0, at = tty * TILE * pbpr + ttx * 8; p < pdepth && !(pvalid[t] & KEPT); p++, at += ph * pbpr)
            copy_rows(pref + at, pbpr, pcur + at, pbpr, 8, 64);
        pvalid[t] = 1;
    }
    back = now() - t0;
    Permit();
    Printf("%-18s tiles %3ld bytes %6ld dy %3ld | scan %4ld grab %4ld order %3ld find %3ld pack %5ld back %3ld ms | raw %ld pb %ld xor %ld row %ld dy %ld\n",
           (LONG)name, n, bytes, dy, scan * 10 / khz, grab * 10 / khz, order * 10 / khz, find * 10 / khz, pack * 10 / khz, back * 10 / khz,
           m[0], m[1], m[2], m[5], m[10]);
}

static void stages(void)
{
    LONG i, y;

    memset(pref, 0, 2 * 256 * 80);
    memset(pvalid, 0, 40);
    InitRastPort(&rp);
    rp.BitMap = bm;
    SetRast(&rp, 0);
    WaitBlit();
    SetAPen(&rp, 1);
    for (y = 0; y < 256; y += 3)
        for (i = y & 1; i < 600; i += 97)
            RectFill(&rp, i, y, i + 20, y + 1);
    SetAPen(&rp, 2);
    RectFill(&rp, 170, 50, 489, 178);
    SetAPen(&rp, 0);
    RectFill(&rp, 172, 60, 487, 176);
    for (i = 0; i < 14; i++)
        line(60 + 8 * i, i);
    run("whole screen", TRUE, TRUE);
    run("unchanged", TRUE, FALSE);
    Move(&rp, 400, 160), Text(&rp, "x", 1);
    run("one letter", TRUE, FALSE);
    line(60 + 8 * 13, 2);
    run("a line", TRUE, FALSE);
    for (i = 0; i < 3; i++) {
        ScrollRaster(&rp, 0, 8, 172, 60, 487, 171);
        line(60 + 8 * 13, i);
        run("scrolled by one", TRUE, FALSE);
    }
    for (i = 0; i < 5; i++) {
        ScrollRaster(&rp, 0, 8, 172, 60, 487, 171);
        line(60 + 8 * 13, i);
    }
    run("scrolled by five", TRUE, FALSE);
    SetAPen(&rp, 3), RectFill(&rp, 40, 20, 300, 150);
    run("a window opens", TRUE, FALSE);
}

int main(void)
{
    struct MsgPort *port = CreateMsgPort();
    struct EClockVal ev;

    if (!port || !(GfxBase = (struct GfxBase *)OpenLibrary("graphics.library", 39)) ||
        OpenDevice("timer.device", UNIT_ECLOCK, (struct IORequest *)&treq, 0))
        return 20;
    TimerBase = treq.tr_node.io_Device;
    khz = ReadEClock(&ev) / 1000;
    pdepth = 2, pw = 640, ph = 256, pcols = 10, prows = 4, pbpr = 80, pplane = 256 * 80;
    bm = AllocBitMap(640, 256, 2, BMF_CLEAR, NULL);
    pref = AllocVec(2 * 256 * 80, MEMF_ANY | MEMF_CLEAR);
    pcur = AllocVec(2 * 256 * 80, MEMF_ANY | MEMF_CLEAR);
    pvalid = AllocVec(120, MEMF_ANY | MEMF_CLEAR);
    plo = pvalid + 40, phi = plo + 40;
    porder = AllocVec(80, MEMF_ANY);
    if (!bm || !pref || !pcur || !pvalid || !porder)
        return 20;
    stages();
    quick = TRUE;
    Printf("the quick way\n");
    stages();
    FreeVec(pref), FreeVec(pcur), FreeVec(pvalid), FreeVec(porder);
    FreeBitMap(bm);
    CloseDevice((struct IORequest *)&treq);
    CloseLibrary((struct Library *)GfxBase);
    DeleteMsgPort(port);
    return 0;
}
