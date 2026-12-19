/* abscene: a known picture on the Amiga, for measuring any remote desktop
 * client by the pixels it shows on the PC (scripts/ab/README.md).
 *
 * Geometry, from the strip origin (window border + 4 pixels), blocks of 8x8:
 *   row 0 (y 0..7):   K W K W, 16 bits of the tick counter MSB first, parity, K
 *                     (W = white = 1, K = black = 0; parity block white when the
 *                     counter has an odd number of ones)
 *   row 1 (y 12..19): K W K W, 8 bits of the press count MSB first
 *   response block:   x 184..215, y 0..31, pure red or pure blue, toggled on
 *                     every key press and every left press in the body
 *   colour patch:     y 40..55, 16 patches of 16x16 at x 0, 16, ... 240
 *   body:             from y 64 to the window's inner bottom edge
 *
 * Colour patch values (shared with ab_analyze.py PATCH):
 *   123456 89ABCD FEDCBA 010203 FDFCFB 7F807F 0F1E2D 3C4B5A
 *   69788F A5B4C3 D2E1F0 FF0102 01FF02 0201FF 808182 C0C1C2
 *
 * Build: scripts/ab/build_abscene.sh (vbcc). AmigaOS 3.x, 68020 or better.
 */

#include <exec/exec.h>
#include <dos/dos.h>
#include <dos/dostags.h>
#include <intuition/intuition.h>
#include <intuition/screens.h>
#include <graphics/gfx.h>
#include <graphics/gfxmacros.h>
#include <graphics/rastport.h>
#include <graphics/view.h>
#include <devices/timer.h>
#include <devices/inputevent.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/intuition.h>
#include <proto/graphics.h>
#include <proto/timer.h>
#include <stdio.h>
#include <string.h>

extern struct Library *CyberGfxBase;
#include <inline/cybergraphics_protos.h>
#define CYBRMATTR_DEPTH 0x80000007
#define CYBRMATTR_ISCYBERGFX 0x80000008

struct Library *CyberGfxBase;
struct Device *TimerBase;

#define B 8 /* block size */
#define K 0x000000UL
#define W 0xFFFFFFUL
#define RED 0xFF0000UL
#define BLUE 0x0000FFUL
#define BODY_Y 64
#define MAX_SECONDS 3600

static const ULONG patch[16] = {
    0x123456, 0x89ABCD, 0xFEDCBA, 0x010203, 0xFDFCFB, 0x7F807F, 0x0F1E2D, 0x3C4B5A,
    0x69788F, 0xA5B4C3, 0xD2E1F0, 0xFF0102, 0x01FF02, 0x0201FF, 0x808182, 0xC0C1C2};

static struct Window *win;
static struct RastPort *rp;
static BOOL exact;         /* a cybergraphics screen deeper than 8 bit: ARGB fills */
static LONG pen_k, pen_w, pen_r, pen_b, pen_a, pen_c, pen_p[16];
static struct ColorMap *cm;
static LONG ox, oy;        /* strip origin in the window */
static LONG bx0, by0, bx1, by1;  /* body, inclusive */

static volatile ULONG meter_count;
static volatile BOOL meter_quit;
static struct Task *main_task;
static BYTE meter_sig = -1;

static void fill(LONG x, LONG y, LONG w, LONG h, ULONG rgb, LONG pen)
{
    if (exact)
        FillPixelArray(rp, (UWORD)x, (UWORD)y, (UWORD)w, (UWORD)h, rgb);
    else {
        SetAPen(rp, pen);
        RectFill(rp, x, y, x + w - 1, y + h - 1);
    }
}

static LONG get_pen(ULONG rgb)
{
    ULONG r = (rgb >> 16 & 255) * 0x01010101UL, g = (rgb >> 8 & 255) * 0x01010101UL,
          b = (rgb & 255) * 0x01010101UL;
    return ObtainBestPen(cm, r, g, b, OBP_Precision, PRECISION_IMAGE, TAG_DONE);
}

static void bits(LONG x, LONG y, ULONG value, LONG n)
{
    LONG i;

    for (i = n - 1; i >= 0; i--, x += B) {
        BOOL one = (value >> i) & 1;
        fill(x, y, B, B, one ? W : K, one ? pen_w : pen_k);
    }
}

static void sync(LONG x, LONG y)
{
    bits(x, y, 0x5, 4); /* K W K W */
}

static void draw_counter(ULONG n)
{
    ULONG v = n & 0xFFFF, ones = 0, t;

    for (t = v; t; t >>= 1)
        ones += t & 1;
    bits(ox + 4 * B, oy, v, 16);
    fill(ox + 20 * B, oy, B, B, ones & 1 ? W : K, ones & 1 ? pen_w : pen_k);
}

static void draw_presses(ULONG presses)
{
    fill(ox + 184, oy, 32, 32, presses & 1 ? BLUE : RED, presses & 1 ? pen_b : pen_r);
    bits(ox + 4 * B, oy + 12, presses & 0xFF, 8);
}

static void draw_static(void)
{
    LONG i;

    sync(ox, oy);
    fill(ox + 21 * B, oy, B, B, K, pen_k);
    sync(ox, oy + 12);
    for (i = 0; i < 16; i++)
        fill(ox + 16 * i, oy + 40, 16, 16, patch[i], pen_p[i]);
}

static void draw_high(ULONG n)
{
    LONG x, shift = (n * 4) % 32;

    if (bx1 < bx0 || by1 < by0)
        return;
    fill(bx0, by0, bx1 - bx0 + 1, by1 - by0 + 1, 0x303030UL, pen_a);
    for (x = bx0 - 32 + shift; x <= bx1; x += 32) {
        LONG l = x < bx0 ? bx0 : x, r = x + 15 > bx1 ? bx1 : x + 15;
        if (r >= l)
            fill(l, by0, r - l + 1, by1 - by0 + 1, 0xE0D040UL, pen_c);
    }
}

static void draw_text(ULONG n)
{
    static const char *words[] = {"alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"};
    char line[96];
    LONG fh = rp->TxHeight, len;

    if (by1 - by0 < fh || bx1 <= bx0)
        return;
    ScrollRaster(rp, 0, fh, bx0, by0, bx1, by1);
    len = sprintf(line, "%6lu %s %s %s %s the quick brown fox jumps", (unsigned long)n, words[n & 7],
                  words[(n >> 3) & 7], words[(n >> 1) & 7], words[(n >> 2) & 7]);
    SetAPen(rp, pen_k);
    SetBPen(rp, pen_w);
    Move(rp, bx0, by1 - fh + 1 + rp->TxBaseline);
    Text(rp, line, TextFit(rp, line, len, NULL, NULL, 1, bx1 - bx0, fh));
}

static void meter_main(void)
{
    while (!meter_quit)
        meter_count++;
    Forbid();
    Signal(main_task, 1UL << meter_sig);
}

static void now_us(struct timeval *tv)
{
    GetSysTime(tv);
}

static struct timeval start;

/* Microseconds since start: wraps after 71 minutes, runs last an hour at most. */
static ULONG us_of(const struct timeval *tv)
{
    return (tv->tv_secs - start.tv_secs) * 1000000UL + tv->tv_micro - start.tv_micro;
}

struct second { ULONG ticks, late, meter; };

int main(void)
{
    static const char tmpl[] = "SCENE/K,RATE/K/N,SECONDS/K/N,LEFT/K/N,TOP/K/N,WIDTH/K/N,HEIGHT/K/N,LOG/K";
    LONG args[8] = {0};
    struct RDArgs *rda;
    const char *scene = "static", *logname = "RAM:abscene.log";
    LONG rate, seconds = 60, left = 100, top = 100, width = 640, height = 400;
    struct Screen *scr = NULL;
    struct MsgPort *tport = NULL;
    struct timerequest *treq = NULL;
    struct Process *meter = NULL;
    struct second *sec = NULL;
    struct timeval tv;
    ULONG n = 0, presses = 0, mode = 0, depth = 0, rtg = 0, last_meter = 0, total_late = 0;
    LONG s = 0, nsec, i, rc = RETURN_FAIL;
    BOOL running = TRUE, pending = FALSE, timer_open = FALSE;
    ULONG period, due;
    char kind;
    FILE *log;

    if (!(rda = ReadArgs(tmpl, args, NULL))) {
        PrintFault(IoErr(), "abscene");
        return RETURN_FAIL;
    }
    if (args[0]) scene = (const char *)args[0];
    kind = scene[0] == 't' ? 't' : scene[0] == 'h' ? 'h' : scene[0] == 'p' ? 'p' : scene[0] == 'd' ? 'd' : 's';
    rate = kind == 's' ? 1 : 50;
    if (args[1]) rate = *(LONG *)args[1];
    if (args[2]) seconds = *(LONG *)args[2];
    if (args[3]) left = *(LONG *)args[3];
    if (args[4]) top = *(LONG *)args[4];
    if (args[5]) width = *(LONG *)args[5];
    if (args[6]) height = *(LONG *)args[6];
    if (args[7]) logname = (const char *)args[7];
    if (rate < 1) rate = 1;
    if (rate > 100) rate = 100;
    if (seconds < 1) seconds = 1;
    if (seconds > MAX_SECONDS) seconds = MAX_SECONDS;
    period = 1000000UL / rate;
    nsec = seconds + 2;

    main_task = FindTask(NULL);
    CyberGfxBase = OpenLibrary("cybergraphics.library", 40);
    if (!(sec = AllocVec(nsec * sizeof(*sec), MEMF_ANY | MEMF_CLEAR)) || (meter_sig = AllocSignal(-1)) < 0)
        goto out;
    if (!(tport = CreateMsgPort()) || !(treq = (struct timerequest *)CreateIORequest(tport, sizeof(*treq))))
        goto out;
    if (OpenDevice(TIMERNAME, UNIT_MICROHZ, (struct IORequest *)treq, 0))
        goto out;
    timer_open = TRUE;
    TimerBase = treq->tr_node.io_Device;

    if (!(scr = LockPubScreen(NULL)))
        goto out;
    mode = GetVPModeID(&scr->ViewPort);
    depth = GetBitMapAttr(scr->RastPort.BitMap, BMA_DEPTH);
    if (CyberGfxBase && GetCyberMapAttr(scr->RastPort.BitMap, CYBRMATTR_ISCYBERGFX)) {
        rtg = 1;
        depth = GetCyberMapAttr(scr->RastPort.BitMap, CYBRMATTR_DEPTH);
    }
    exact = rtg && depth > 8;
    cm = scr->ViewPort.ColorMap;
    if (width < 300) width = 300;
    if (height < 120) height = 120;
    win = OpenWindowTags(NULL, WA_PubScreen, (ULONG)scr, WA_Left, left, WA_Top, top,
                         WA_Width, width, WA_Height, height, WA_Title, (ULONG)"abscene",
                         WA_DragBar, TRUE, WA_DepthGadget, TRUE, WA_CloseGadget, TRUE,
                         WA_Activate, TRUE, WA_SmartRefresh, TRUE, WA_RMBTrap, TRUE,
                         WA_IDCMP, IDCMP_CLOSEWINDOW | IDCMP_RAWKEY | IDCMP_MOUSEBUTTONS, TAG_DONE);
    if (!win)
        goto out;
    rp = win->RPort;
    pen_k = get_pen(K), pen_w = get_pen(W), pen_r = get_pen(RED), pen_b = get_pen(BLUE);
    pen_a = get_pen(0x303030UL), pen_c = get_pen(0xE0D040UL);
    for (i = 0; i < 16; i++)
        pen_p[i] = get_pen(patch[i]);
    ox = win->BorderLeft + 4;
    oy = win->BorderTop + 4;
    bx0 = ox, by0 = oy + BODY_Y;
    bx1 = win->Width - win->BorderRight - 5;
    by1 = win->Height - win->BorderBottom - 5;
    fill(win->BorderLeft, win->BorderTop, win->Width - win->BorderLeft - win->BorderRight,
         win->Height - win->BorderTop - win->BorderBottom, W, pen_w);
    draw_static();
    draw_counter(0);
    draw_presses(0);

    meter = CreateNewProcTags(NP_Entry, (ULONG)meter_main, NP_Name, (ULONG)"abscene meter",
                              NP_Priority, -5, NP_StackSize, 4096, TAG_DONE);

    now_us(&start);
    due = 0;
    while (running) {
        ULONG got, wait = SIGBREAKF_CTRL_C | 1UL << win->UserPort->mp_SigBit | 1UL << tport->mp_SigBit;
        struct IntuiMessage *im;
        ULONG at;

        if (!pending) {
            now_us(&tv);
            at = us_of(&tv);
            treq->tr_node.io_Command = TR_ADDREQUEST;
            treq->tr_time.tv_secs = due > at ? (due - at) / 1000000UL : 0;
            treq->tr_time.tv_micro = due > at ? (due - at) % 1000000UL : 1;
            SendIO((struct IORequest *)treq);
            pending = TRUE;
        }
        got = Wait(wait);
        if (got & SIGBREAKF_CTRL_C)
            running = FALSE;
        while ((im = (struct IntuiMessage *)GetMsg(win->UserPort))) {
            ULONG cls = im->Class;
            UWORD code = im->Code, qual = im->Qualifier;
            WORD mx = im->MouseX, my = im->MouseY;
            ReplyMsg((struct Message *)im);
            if (cls == IDCMP_CLOSEWINDOW)
                running = FALSE;
            else if ((cls == IDCMP_RAWKEY && !(code & IECODE_UP_PREFIX) && !(qual & IEQUALIFIER_REPEAT)) ||
                     (cls == IDCMP_MOUSEBUTTONS && code == SELECTDOWN && mx >= bx0 && mx <= bx1 &&
                      my >= by0 && my <= by1))
                draw_presses(++presses);
        }
        if (pending && CheckIO((struct IORequest *)treq)) {
            WaitIO((struct IORequest *)treq);
            pending = FALSE;
            now_us(&tv);
            at = us_of(&tv);
            n++;
            if (kind == 't')
                draw_text(n);
            else if (kind == 'h')
                draw_high(n);
            draw_counter(n);
            s = (LONG)(due / 1000000UL);
            if (s >= nsec) s = nsec - 1;
            sec[s].ticks++;
            if (at > due + period) {
                sec[s].late++;
                total_late++;
            }
            if (n % rate == 0) {
                ULONG m = meter_count;
                sec[s].meter = m - last_meter;
                last_meter = m;
            }
            due += period;
            if (at > due + 2 * period)  /* far behind: count on from now, don't catch up in a burst */
                due = at;
            if (n >= (ULONG)(seconds * rate))
                running = FALSE;
        }
    }
    rc = RETURN_OK;
out:
    if (pending) {
        AbortIO((struct IORequest *)treq);
        WaitIO((struct IORequest *)treq);
    }
    if (meter) {
        SetSignal(0, 1UL << meter_sig);
        meter_quit = TRUE;
        Wait(1UL << meter_sig);
    }
    if (win) {
        if (cm) {
            ReleasePen(cm, pen_k), ReleasePen(cm, pen_w), ReleasePen(cm, pen_r), ReleasePen(cm, pen_b);
            ReleasePen(cm, pen_a), ReleasePen(cm, pen_c);
            for (i = 0; i < 16; i++)
                ReleasePen(cm, pen_p[i]);
        }
        CloseWindow(win);
    }
    if (scr)
        UnlockPubScreen(NULL, scr);
    if (rc == RETURN_OK && (log = fopen(logname, "w"))) {
        ULONG ticks = 0, meter_sum = 0, meter_secs = 0;
        fprintf(log, "abscene scene=%s rate=%ld seconds=%ld mode=%08lx depth=%lu rtg=%lu exact=%d "
                     "window=%ldx%ld+%ld+%ld\n", scene, (long)rate, (long)seconds, (unsigned long)mode,
                (unsigned long)depth, (unsigned long)rtg, exact ? 1 : 0, (long)width, (long)height,
                (long)left, (long)top);
        fprintf(log, "# sec ticks late meter\n");
        for (i = 0; i < nsec; i++) {
            if (!sec[i].ticks && !sec[i].meter)
                continue;
            fprintf(log, "%ld %lu %lu %lu\n", (long)i, (unsigned long)sec[i].ticks, (unsigned long)sec[i].late,
                    (unsigned long)sec[i].meter);
            ticks += sec[i].ticks;
            if (sec[i].meter)
                meter_sum += sec[i].meter, meter_secs++;
        }
        fprintf(log, "total ticks=%lu late=%lu presses=%lu meter_per_s=%lu\n", (unsigned long)ticks,
                (unsigned long)total_late, (unsigned long)presses,
                (unsigned long)(meter_secs ? meter_sum / meter_secs : 0));
        fclose(log);
    }
    if (timer_open)
        CloseDevice((struct IORequest *)treq);
    if (treq)
        DeleteIORequest((struct IORequest *)treq);
    if (tport)
        DeleteMsgPort(tport);
    if (meter_sig >= 0)
        FreeSignal(meter_sig);
    FreeVec(sec);
    if (CyberGfxBase)
        CloseLibrary(CyberGfxBase);
    FreeArgs(rda);
    return rc;
}
