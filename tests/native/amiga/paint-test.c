/* paint-test ROWS COLS: paints a window the way Amigram does (#93). Every cell
 * of a grid goes into one off-screen bitmap with a RectFill, a Text and a grid
 * line; one ClipBlit then copies the bitmap into the window, so nothing
 * flickers. Each cell reads like "C3.2=17": column letter, row 3, column 2,
 * paint 17. Every paint writes a new number into every cell.
 *
 *   Ctrl-F  paint once more
 *   Ctrl-E  paint without a pause until the next Ctrl-E
 *   Ctrl-C  quit (or the close gadget)
 *   a key   shows "key <char> after paint <n>" in the window's last row
 *
 * After each paint "paint <n> ms <t> cells <k>" is added to RAM:paint-test.log
 * (DateStamp, 20 ms steps). The log goes through dos.library: the C library's
 * stdio checks for Ctrl-C itself and would leave the window open.
 * Build: vc +aos68k -c99 -O2 -cpu=68000 -o paint-test paint-test.c -lamiga */
#include <exec/types.h>
#include <intuition/intuition.h>
#include <graphics/gfx.h>
#include <graphics/rastport.h>
#include <dos/dos.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/intuition.h>
#include <proto/graphics.h>
#include <stdlib.h>
#include <string.h>

struct IntuitionBase *IntuitionBase;
struct GfxBase *GfxBase;

static LONG rows, cols, pitch, width, inner_w, inner_h, painted;
static struct RastPort off;
static struct Window *win;

static void label(char *s, LONG r, LONG c, LONG p)
{
    char tmp[16];
    LONG n = 0, v, k;

    s[n++] = (char)('A' + c % 26);
    for (k = 0; k < 3; k++) {  /* row, column, paint */
        v = k == 0 ? r : k == 1 ? c : p;
        LONG i = 0;
        do tmp[i++] = (char)('0' + v % 10); while ((v /= 10));
        while (i)
            s[n++] = tmp[--i];
        if (k < 2)
            s[n++] = k == 0 ? '.' : '=';
    }
    s[n] = 0;
}

static LONG ms_now(void)
{
    struct DateStamp d;

    DateStamp(&d);
    return (d.ds_Minute * 60 * 50 + d.ds_Tick) * 20;
}

static void log_line(LONG p, LONG ms)
{
    char line[80], num[16];
    LONG n = 0, vals[3], k, v, i;
    const char *words[3] = {"paint ", " ms ", " cells "};
    BPTR f;

    vals[0] = p, vals[1] = ms, vals[2] = rows * cols;
    for (k = 0; k < 3; k++) {
        for (i = 0; words[k][i]; i++)
            line[n++] = words[k][i];
        v = vals[k];
        i = 0;
        do num[i++] = (char)('0' + v % 10); while ((v /= 10));
        while (i)
            line[n++] = num[--i];
    }
    line[n++] = '\n';
    if (!(f = Open("RAM:paint-test.log", MODE_READWRITE)))
        return;
    Seek(f, 0, OFFSET_END);
    Write(f, line, n);
    Close(f);
}

static void paint(void)
{
    char s[24];
    LONG r, c, t0 = ms_now();
    struct TextFont *f = off.Font;

    painted++;
    SetAPen(&off, 0);
    RectFill(&off, 0, 0, inner_w - 1, inner_h - 1);
    for (r = 0; r < rows; r++)
        for (c = 0; c < cols; c++) {
            LONG x = 4 + c * width, y = 4 + r * pitch;
            label(s, r, c, painted);
            SetAPen(&off, 0);
            RectFill(&off, x, y, x + width - 3, y + pitch - 2);
            SetAPen(&off, 1);
            Move(&off, x + 1, y + 1 + f->tf_Baseline);
            Text(&off, (STRPTR)s, strlen(s));
            SetAPen(&off, 2);
            RectFill(&off, x, y + pitch - 1, x + width - 3, y + pitch - 1);  /* a grid line */
        }
    ClipBlit(&off, 0, 0, win->RPort, win->BorderLeft, win->BorderTop, inner_w, inner_h, 0xc0);
    log_line(painted, ms_now() - t0);
}

static void key(UWORD code)
{
    char s[48] = "key ", num[12];
    LONG n = 4, v = painted, i = 0;
    struct RastPort *rp = win->RPort;
    LONG y = win->BorderTop + inner_h + 2;

    s[n++] = (char)code;
    strcpy(s + n, " after paint ");
    n += 13;
    do num[i++] = (char)('0' + v % 10); while ((v /= 10));
    while (i)
        s[n++] = num[--i];
    SetAPen(rp, 0);
    RectFill(rp, win->BorderLeft, y, win->BorderLeft + inner_w - 1, y + rp->Font->tf_YSize);
    SetAPen(rp, 1);
    Move(rp, win->BorderLeft + 4, y + rp->Font->tf_Baseline);
    Text(rp, (STRPTR)s, n);
}

int main(int argc, char **argv)
{
    struct Screen *scr;
    struct BitMap *bm;
    struct IntuiMessage *im;
    BOOL running = TRUE, flowing = FALSE;
    ULONG sigs, port;

    if (argc < 3) {
        Printf("paint-test ROWS COLS\n");
        return 10;
    }
    rows = atol(argv[1]);
    cols = atol(argv[2]);
    IntuitionBase = (struct IntuitionBase *)OpenLibrary("intuition.library", 39);
    GfxBase = (struct GfxBase *)OpenLibrary("graphics.library", 39);
    if (!IntuitionBase || !GfxBase)
        return 20;
    if (!(scr = LockPubScreen(NULL)))
        return 20;
    InitRastPort(&off);
    SetFont(&off, scr->RastPort.Font);
    pitch = off.Font->tf_YSize + 3;
    width = TextLength(&off, (STRPTR)"Z99.99=99999", 12) + 8;
    inner_w = 8 + cols * width;
    inner_h = 8 + rows * pitch;
    win = OpenWindowTags(NULL, WA_Title, (ULONG)"paint-test", WA_InnerWidth, inner_w,
                         WA_InnerHeight, inner_h + pitch + 4, WA_DragBar, TRUE,
                         WA_CloseGadget, TRUE, WA_DepthGadget, TRUE, WA_Activate, TRUE,
                         WA_PubScreen, (ULONG)scr, WA_IDCMP, IDCMP_CLOSEWINDOW | IDCMP_VANILLAKEY,
                         TAG_END);
    UnlockPubScreen(NULL, scr);
    if (!win) {
        Printf("no window for %ld x %ld cells\n", rows, cols);
        return 10;
    }
    if (win->Width - win->BorderLeft - win->BorderRight < inner_w ||
        win->Height - win->BorderTop - win->BorderBottom < inner_h + pitch + 4) {
        /* Intuition made it smaller: cells or the key line would be cut off */
        BPTR f;
        CloseWindow(win);
        if ((f = Open("RAM:paint-test.log", MODE_NEWFILE))) {
            FPuts(f, (STRPTR)"too big: the window does not fit on the screen\n");
            Close(f);
        }
        Printf("%ld x %ld cells do not fit on the screen\n", rows, cols);
        return 10;
    }
    bm = AllocBitMap(inner_w, inner_h, GetBitMapAttr(win->RPort->BitMap, BMA_DEPTH), BMF_CLEAR,
                     win->RPort->BitMap);  /* a friend: the same format on RTG and chipset */
    if (!bm) {
        CloseWindow(win);
        return 20;
    }
    off.BitMap = bm;
    port = 1UL << win->UserPort->mp_SigBit;
    DeleteFile("RAM:paint-test.log");
    Printf("paint-test: %ld cells, Ctrl-F paints, Ctrl-E keeps painting, Ctrl-C quits\n", rows * cols);
    paint();
    while (running) {
        sigs = flowing ? SetSignal(0, SIGBREAKF_CTRL_C | SIGBREAKF_CTRL_E | SIGBREAKF_CTRL_F | port)
                       : Wait(SIGBREAKF_CTRL_C | SIGBREAKF_CTRL_E | SIGBREAKF_CTRL_F | port);
        if (sigs & SIGBREAKF_CTRL_C)
            running = FALSE;
        if (sigs & SIGBREAKF_CTRL_E)
            flowing = !flowing;
        while ((im = (struct IntuiMessage *)GetMsg(win->UserPort))) {
            if (im->Class == IDCMP_CLOSEWINDOW)
                running = FALSE;
            else if (im->Class == IDCMP_VANILLAKEY)
                key(im->Code);
            ReplyMsg((struct Message *)im);
        }
        if (running && (flowing || (sigs & SIGBREAKF_CTRL_F)))
            paint();
    }
    WaitBlit();
    CloseWindow(win);
    FreeBitMap(bm);
    CloseLibrary((struct Library *)GfxBase);
    CloseLibrary((struct Library *)IntuitionBase);
    return 0;
}
