/*
 * amigent-monitor: a window that shows, line by line, what the agent does on
 * this Amiga (the tools it calls, the commands, files, clicks and keys that
 * reach amigentd) and next to it the link: data rates with the last minute
 * as a graph, totals, how much the agent did, free memory.
 *
 *   amigent-monitor [LEFT <n>] [TOP <n>] [WIDTH <n>] [HEIGHT <n>]
 *                   [NAME <your name>] [FONT <name>] [SIZE <n>] [NOPISTORM]
 *
 * amigentd sends its lines to the public port "Amigent.monitor" while it is
 * open, and once a second its byte counters; nothing goes out while no monitor
 * runs. The window never takes the input focus, so what the agent types still
 * goes where it should. Esc or the close gadget ends it, C clears the log,
 * P stops or resumes the PiStorm readings (see "PiStorm" below; NOPISTORM
 * starts with them stopped).
 * From Workbench the same come as tool types.
 *
 * OS 2.04 and up, any screen: with 16 colours or more on OS 3 it takes its own
 * shades of green, on a 4 or 8 colour Workbench the screen's pens. The window
 * fits itself to the screen and leaves out what has no room; it can be sized,
 * WIDTH and HEIGHT give the size it opens with. It draws only
 * what changed, five times a second at most. MIT licence, see LICENSE.
 *
 * One build serves every Amiga, so it is built for the 68000:
 *   vc +aos68k -c99 -O2 -cpu=68000 -o amigent-monitor amigent-monitor.c -lamiga
 * (a 68020 build stops a 68000 with an illegal instruction, guru 80000004).
 */

#include <exec/types.h>
#include <exec/memory.h>
#include <exec/ports.h>
#include <dos/dos.h>
#include <intuition/intuition.h>
#include <intuition/screens.h>
#include <graphics/gfx.h>
#include <graphics/gfxbase.h>
#include <graphics/rastport.h>
#include <graphics/text.h>
#include <graphics/view.h>
#include <graphics/regions.h>
#include <graphics/clip.h>
#include <graphics/layers.h>
#include <workbench/startup.h>
#include <workbench/workbench.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/intuition.h>
#include <proto/graphics.h>
#include <proto/layers.h>
#include <proto/diskfont.h>
#include <proto/icon.h>
#include <string.h>
#include <stdlib.h>

const char version[] = "$VER: amigent-monitor 1.9.0 (20.12.2026)";
#define MON_VERSION "1.9.0"  /* the header; the same as in $VER, tests/test_monitor_pistorm.py checks */

struct IntuitionBase *IntuitionBase;
struct GfxBase *GfxBase;
struct Library *DiskfontBase, *IconBase, *LayersBase;

#define AUTHOR "AKUSTIKRAUSCH"
#define MON_PORT "Amigent.monitor"
#define MON_TEXT 160
#define LINES 256  /* kept; more than any window shows */
#define LINE_LEN (MON_TEXT + 32)
#define HISTORY 60  /* seconds in the graphs */
#define TICK 10     /* the window looks five times a second */

struct monmsg {  /* as amigentd sends it */
    struct Message m;
    UBYTE kind;
    UBYTE pad;
    char text[2];
};

struct line {
    UBYTE kind;
    UWORD count;
    char time[9];
    char text[LINE_LEN];
};

static LONG opt_left = -1, opt_top = -1, opt_w = 760, opt_h = 480, opt_size = 8;
static char opt_name[48] = "";  /* who watches: the greeting */
static char opt_font[48] = "topaz.font";
static BOOL opt_nopi;  /* NOPISTORM: no readings from the Pi */

/* ---- pens -------------------------------------------------------------- */

static struct ColorMap *cmap;
static LONG pens[16], npens;
static BOOL own_pens;
static LONG black, panel, dim, mid, green, bright, white, cyan, yellow, red, gray;

static LONG pen(ULONG rgb)
{
    LONG p = ObtainBestPen(cmap, (rgb >> 16 & 255) * 0x01010101UL, (rgb >> 8 & 255) * 0x01010101UL,
                           (rgb & 255) * 0x01010101UL, OBP_Precision, PRECISION_IMAGE, TAG_END);
    if (p >= 0 && npens < 16)
        pens[npens++] = p;
    return p < 0 ? 1 : p;
}

/* Shades of green where there are colours to spare; else the Workbench's own
 * four, which every screen has: black background, white text, blue accents. */
static void get_pens(struct Screen *scr)
{
    struct DrawInfo *di = GetScreenDrawInfo(scr);
    LONG depth = scr->RastPort.BitMap->Depth, fg = 1, bg = 0, hi = 2, fill = 3;

    if (GfxBase->LibNode.lib_Version >= 39 && depth >= 4) {
        own_pens = TRUE;
        black = pen(0x000000);
        panel = pen(0x050F08);
        dim = pen(0x1C5A2A);
        mid = pen(0x2A9A45);
        green = pen(0x33FF66);
        bright = pen(0xA8FFB8);
        white = pen(0xEFFFEF);
        cyan = pen(0x5FE8D0);
        yellow = pen(0xFFE060);
        red = pen(0xFF5050);
        gray = pen(0x6A7A6E);
    } else {
        if (di && di->dri_NumPens > FILLPEN) {
            fg = di->dri_Pens[TEXTPEN];
            bg = di->dri_Pens[BACKGROUNDPEN];
            hi = di->dri_Pens[SHINEPEN];
            fill = di->dri_Pens[FILLPEN];
        }
        /* OS 2/3 Workbench: 0 grey, 1 black, 2 white, 3 blue. The text pen is
         * the dark one; it becomes the background. */
        black = panel = fg;
        white = bright = green = yellow = hi;
        dim = mid = gray = cyan = red = fill;
        if (fill == fg || fill == hi)
            dim = mid = gray = cyan = red = bg;
    }
    if (di)
        FreeScreenDrawInfo(scr, di);
}

/* ---- numbers ----------------------------------------------------------- */

static char *put_dec(char *p, ULONG v)
{
    char tmp[12];
    LONG n = 0;

    do tmp[n++] = '0' + v % 10; while ((v /= 10));
    while (n)
        *p++ = tmp[--n];
    *p = 0;
    return p;
}

/* 812 B, 12.3 KB, 4.56 MB, 1.20 GB */
static void put_bytes(char *p, ULONG v)
{
    static const char *const unit[] = {" KB", " MB", " GB"};
    ULONG whole, frac;
    LONG u = 0;

    if (v < 1024) {
        strcpy(put_dec(p, v), " B");
        return;
    }
    while (v >= 1024UL * 1024 && u < 2) {
        v >>= 10;
        u++;
    }
    whole = v >> 10;
    frac = (v & 1023) * 100 >> 10;
    p = put_dec(p, whole);
    if (whole < 100) {
        *p++ = '.';
        *p++ = '0' + frac / 10;
        if (whole < 10)
            *p++ = '0' + frac % 10;
    }
    strcpy(p, unit[u]);
}

static void put_clock(char *p, ULONG secs)
{
    ULONG m = secs / 60 % 60, s = secs % 60;

    p = put_dec(p, secs / 3600);
    *p++ = ':';
    *p++ = '0' + m / 10;
    *p++ = '0' + m % 10;
    *p++ = ':';
    *p++ = '0' + s / 10;
    *p++ = '0' + s % 10;
    *p = 0;
}

static ULONG seconds_now(void)
{
    struct DateStamp ds;

    DateStamp(&ds);
    return (ULONG)ds.ds_Days * 86400 + ds.ds_Minute * 60 + ds.ds_Tick / TICKS_PER_SECOND;
}

/* ---- what came in ------------------------------------------------------ */

static struct line lines[LINES];
static LONG nlines;  /* ever added; lines[n % LINES] */

static struct {
    ULONG tools, commands, clicks, keys, typed, screens, errors;
    ULONG in, out, last_in, last_out, peak_out;
    UWORD rate_in[HISTORY], rate_out[HISTORY], work[HISTORY];  /* 100 B/s units, requests */
    LONG at;  /* history slot of this second */
    LONG chans;
    BOOL screen, heard;
    ULONG started, link_since, link_seen;
} st;

static void now_text(char *out)
{
    ULONG s = seconds_now() % 86400;

    out[0] = '0' + s / 36000;
    out[1] = '0' + s / 3600 % 10;
    out[2] = ':';
    out[3] = '0' + s / 600 % 6;
    out[4] = '0' + s / 60 % 10;
    out[5] = ':';
    out[6] = '0' + s % 60 / 10;
    out[7] = '0' + s % 10;
    out[8] = 0;
}

static UWORD units(ULONG bytes)
{
    bytes /= 100;
    return bytes > 65535 ? 65535 : (UWORD)bytes;
}

/* "in out channels screen" from amigentd, once a second. */
static void counters(const char *text)
{
    ULONG v[4] = {0, 0, 0, 0}, d_in, d_out;
    LONG i;
    const char *p = text;

    for (i = 0; *p && i < 4; i++) {
        while (*p == ' ')
            p++;
        while (*p >= '0' && *p <= '9')
            v[i] = v[i] * 10 + (*p++ - '0');
    }
    if (!st.heard || v[0] < st.last_in || v[1] < st.last_out) {  /* first, or amigentd started again */
        st.last_in = v[0];
        st.last_out = v[1];
    }
    d_in = v[0] - st.last_in;
    d_out = v[1] - st.last_out;
    st.last_in = v[0];
    st.last_out = v[1];
    st.in += d_in;
    st.out += d_out;
    if (d_out > st.peak_out)
        st.peak_out = d_out;
    st.at = (st.at + 1) % HISTORY;
    st.rate_in[st.at] = units(d_in);
    st.rate_out[st.at] = units(d_out);
    st.work[st.at] = 0;
    st.chans = v[2];
    if (v[2] || v[3]) {
        if (!st.link_since)
            st.link_since = seconds_now();
    } else
        st.link_since = 0;
    st.screen = v[3] != 0;
    st.heard = TRUE;
    st.link_seen = seconds_now();
}

static LONG quiet;  /* ticks left without drawing: amigentd measures (Q) */

static void add_line(UBYTE kind, const char *text)
{
    struct line *last = nlines ? &lines[(nlines - 1) % LINES] : NULL;
    LONG n;

    switch (kind) {
    case 'K': counters(text); return;
    case 'Q': quiet = atol(text) * (50 / TICK); return;  /* seconds; 0 draws again */
    case 'A': st.tools++; break;
    case 'C': st.commands++; break;
    case 'I': if (text[0] == 'k') st.keys++; else st.clicks++; break;
    case 'T': st.typed++; break;
    case 'V': st.screens++; break;
    case 'E': st.errors++; break;
    }
    if (kind != 'S' && st.work[st.at] < 65535)
        st.work[st.at]++;
    if (last && kind == 'T' && last->kind == 'T' && (n = strlen(last->text)) < 64) {
        strncat(last->text, text, LINE_LEN - n - 1);
        now_text(last->time);
        return;
    }
    if (last && kind == last->kind && !strcmp(text, last->text) && last->count < 65000) {
        last->count++;
        now_text(last->time);
        return;
    }
    last = &lines[nlines++ % LINES];
    last->kind = kind;
    last->count = 1;
    now_text(last->time);
    if (kind == 'T') {
        strcpy(last->text, "typed: ");
        strncat(last->text, text, LINE_LEN - 8);
    } else {
        strncpy(last->text, text, LINE_LEN - 1);
        last->text[LINE_LEN - 1] = 0;
    }
}

static const char *tag_of(UBYTE kind)
{
    switch (kind) {
    case 'A': return "AI  >";
    case 'C': return "CMD >";
    case 'I': return "INPT>";
    case 'T': return "KEYS>";
    case 'V': return "SCRN>";
    case 'S': return "LINK>";
    case 'E': return "ERR!>";
    }
    return "    >";
}

static LONG pen_of(UBYTE kind, LONG age)
{
    BOOL old = age > 5, older = age > 18;

    switch (kind) {
    case 'A': return age == 0 ? white : old ? green : bright;
    case 'I':
    case 'T': return older ? mid : cyan;
    case 'V': return older ? dim : mid;
    case 'S': return older ? mid : yellow;
    case 'E': return red;
    }
    return age == 0 ? bright : older ? mid : green;
}

/* ---- drawing ----------------------------------------------------------- */

static struct Window *win;
static struct TextFont *font, *big;
static LONG fw, fh, base;  /* font cell and baseline */
static struct Region *clip;  /* the inner box: nothing lands on the borders */
static BOOL clip_ok;
static LONG cur_w, cur_h;    /* the outer size the layout is for */
static LONG W, H, head_h, log_x, log_y, log_w, log_h, side_x, side_w, side_end, stamp;
static struct BitMap *back_bitmap, old_bitmap;
static struct Layer_Info *back_info;
static struct Layer *back_layer;
static struct RastPort *draw_rp;
static LONG back_w, back_h;
static BOOL dirty;
static struct Rectangle damage;

/* The blitter must be done with the bitmap before it goes: DeleteLayer itself
 * clears the layer's area with the blitter and returns before it is through.
 * Freed too early, the chip memory gets written after it went back to the
 * system and its free list breaks: on a chipset Amiga another task then
 * crashes with an address error a moment later (#41). RTG blits are done when
 * they return, so only chipset machines showed it. */
static void free_backing(void)
{
    LONG i;

    if (back_layer)
        DeleteLayer(0, back_layer);
    if (back_info)
        DisposeLayerInfo(back_info);
    if (back_bitmap)
        WaitBlit();
    if (back_bitmap == &old_bitmap) {
        for (i = 0; i < old_bitmap.Depth; i++)
            if (old_bitmap.Planes[i])
                FreeRaster(old_bitmap.Planes[i], back_w, back_h);
    } else if (back_bitmap)
        FreeBitMap(back_bitmap);
    back_layer = NULL;
    back_info = NULL;
    back_bitmap = NULL;
}

/* OS 3/RTG gets a friend bitmap; OS 2 uses ordinary chip bitplanes. A layer
 * clips text and boxes that extend past a small window's backing bitmap.
 * If memory is tight, keep the original direct drawing path usable. */
static void alloc_backing(void)
{
    LONG i, depth;

    free_backing();
    draw_rp = win->RPort;
    back_w = cur_w;
    back_h = cur_h;
    if (GfxBase->LibNode.lib_Version >= 39) {
        depth = GetBitMapAttr(win->RPort->BitMap, BMA_DEPTH);
        back_bitmap = AllocBitMap(back_w, back_h, depth, BMF_CLEAR,
                                  win->RPort->BitMap);
    } else {
        depth = win->RPort->BitMap->Depth;
        memset(&old_bitmap, 0, sizeof(old_bitmap));
        InitBitMap(&old_bitmap, depth, back_w, back_h);
        back_bitmap = &old_bitmap;
        for (i = 0; i < depth; i++)
            if (!(old_bitmap.Planes[i] = AllocRaster(back_w, back_h)))
                goto failed;
    }
    if (!back_bitmap || !(back_info = NewLayerInfo()))
        goto failed;
    back_layer = CreateUpfrontLayer(back_info, back_bitmap, 0, 0,
                                    back_w - 1, back_h - 1, LAYERSIMPLE, NULL);
    if (!back_layer)
        goto failed;
    draw_rp = back_layer->rp;
    SetFont(draw_rp, font);
    return;

failed:
    free_backing();
}

/* Accumulate changed areas and publish only after the frame is complete.
 * Drawing locks serialize Intuition, but do not hide erase/redraw from the
 * display: only the finished backing bitmap is copied to the window. */
static void damaged(LONG x0, LONG y0, LONG x1, LONG y1)
{
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= W) x1 = W - 1;
    if (y1 >= H) y1 = H - 1;
    if (x1 < x0 || y1 < y0)
        return;
    if (!dirty) {
        damage.MinX = x0;
        damage.MinY = y0;
        damage.MaxX = x1;
        damage.MaxY = y1;
        dirty = TRUE;
    } else {
        if (x0 < damage.MinX) damage.MinX = x0;
        if (y0 < damage.MinY) damage.MinY = y0;
        if (x1 > damage.MaxX) damage.MaxX = x1;
        if (y1 > damage.MaxY) damage.MaxY = y1;
    }
}

static void present(void)
{
    if (dirty && back_bitmap) {
        LONG x = win->BorderLeft + damage.MinX;
        LONG y = win->BorderTop + damage.MinY;

        BltBitMapRastPort(back_bitmap, x, y, win->RPort, x, y,
                         damage.MaxX - damage.MinX + 1,
                         damage.MaxY - damage.MinY + 1, 0xc0);
    }
    dirty = FALSE;
}

static void text_at(LONG x, LONG y, LONG fg, LONG bg, const char *s, LONG n)
{
    struct RastPort *rp = draw_rp;

    SetAPen(rp, fg);
    SetBPen(rp, bg);
    SetDrMd(rp, JAM2);
    Move(rp, win->BorderLeft + x, win->BorderTop + y);
    Text(rp, s, n);
}

static void box(LONG x0, LONG y0, LONG x1, LONG y1, LONG p)
{
    if (x1 < x0 || y1 < y0)
        return;
    SetAPen(draw_rp, p);
    RectFill(draw_rp, win->BorderLeft + x0, win->BorderTop + y0, win->BorderLeft + x1,
             win->BorderTop + y1);
}

static void draw_head(void)
{
    struct RastPort *rp = draw_rp;
    char buf[80];
    LONG n, x, y;

    box(0, 0, W - 1, head_h - 1, black);
    SetFont(rp, big);
    if (big == font)
        SetSoftStyle(rp, FSF_BOLD, FSF_BOLD);
    y = 4 + big->tf_Baseline;
    text_at(8, y, green, black, "AMIGENT", 7);
    SetSoftStyle(rp, 0, FSF_BOLD);
    x = 8 + 7 * big->tf_XSize + 2 * fw;
    SetFont(rp, font);
    text_at(x, y, mid, black, "agent link monitor", 18);
    x += 19 * fw;
    strcpy(buf, "coded by " AUTHOR "  " MON_VERSION);
    n = strlen(buf);
    if (W - 8 - n * fw < x)
        n = strlen(strcpy(buf, AUTHOR));
    if (W - 8 - n * fw >= x)
        text_at(W - 8 - n * fw, y, gray, black, buf, n);
    box(6, head_h - 3, W - 7, head_h - 3, dim);
}

static void draw_log(void)
{
    LONG rows = log_h / fh, cols = log_w / fw, r;
    char buf[LINE_LEN + 48];

    if (cols > LINE_LEN + 40)
        cols = LINE_LEN + 40;
    if (cols <= stamp + 6)
        return;
    damaged(log_x, log_y, log_x + log_w - 1, log_y + log_h - 1);
    for (r = 0; r < rows; r++) {
        LONG idx = nlines - rows + r, y = log_y + r * fh + base, n, at = stamp + 6;
        struct line *l;

        if (idx < 0 || idx < nlines - LINES) {
            memset(buf, ' ', cols);
            text_at(log_x, y, black, black, buf, cols);
            continue;
        }
        l = &lines[idx % LINES];
        if (stamp)
            text_at(log_x, y, dim, black, l->time, 8);
        text_at(log_x + stamp * fw, y, pen_of(l->kind, nlines - 1 - idx), black, tag_of(l->kind), 5);
        n = strlen(l->text);
        memcpy(buf, l->text, n);
        if (l->count > 1) {
            char num[12];
            LONG v = l->count, k = 11;

            num[k] = 0;
            do num[--k] = '0' + v % 10; while ((v /= 10) && k > 2);
            num[--k] = 'x';
            num[--k] = ' ';
            memcpy(buf + n, num + k, 11 - k);
            n += 11 - k;
        }
        if (n > cols - at)
            n = cols - at;
        memset(buf + n, ' ', cols - at - n);
        text_at(log_x + at * fw, y, pen_of(l->kind, nlines - 1 - idx), black, buf, cols - at);
    }
}

static void draw_cursor(BOOL on)
{
    LONG rows = log_h / fh, cols = log_w / fw, n, x, y;
    struct line *l;

    if (!nlines || rows < 1)
        return;
    l = &lines[(nlines - 1) % LINES];
    n = stamp + 6 + strlen(l->text) + (l->count > 1 ? 7 : 0);
    if (n >= cols)
        return;
    x = log_x + n * fw + 2;
    y = log_y + (rows - 1) * fh;
    box(x, y + 1, x + fw - 2, y + fh - 2, on ? green : black);
    damaged(x, y + 1, x + fw - 2, y + fh - 2);
}

/* One line of the side panel, label left and value right; nothing past the end. */
static LONG row(LONG y, const char *label, const char *value, LONG fg)
{
    LONG cols = (side_w - 12) / fw, n = strlen(value), l = strlen(label);
    char buf[64];

    if (y + fh > side_end)
        return y;
    if (cols > 63)
        cols = 63;
    if (l > cols)
        l = cols;
    memset(buf, ' ', cols);
    memcpy(buf, label, l);
    if (n <= cols - l - 1)
        memcpy(buf + cols - n, value, n);
    text_at(side_x + 6, y + base, gray, panel, buf, l);
    text_at(side_x + 6 + l * fw, y + base, fg, panel, buf + l, cols - l);
    return y + fh;
}

/* row(), the value cut to what fits instead of left out. */
static LONG row_cut(LONG y, const char *label, const char *value, LONG fg)
{
    char buf[64];
    LONG cols = (side_w - 12) / fw, room = cols - (LONG)strlen(label) - 1;

    if (room < 1)
        return row(y, label, "", fg);
    strncpy(buf, value, sizeof(buf) - 1);
    buf[sizeof(buf) - 1] = 0;
    if ((LONG)strlen(buf) > room && room < (LONG)sizeof(buf))
        buf[room] = 0;
    return row(y, label, buf, fg);
}

/* A section's title; when the section (need pixels below the title) has no
 * room, neither it nor anything after it is drawn. */
static LONG title(LONG y, const char *text, LONG need)
{
    LONG n = strlen(text);

    if (y + fh + 4 + need > side_end)
        return side_end;
    y += 3;
    box(side_x + 6, y + fh / 2, side_x + side_w - 7, y + fh / 2, dim);
    {
        char buf[24];

        buf[0] = ' ';
        strcpy(buf + 1, text);
        strcat(buf, " ");
        text_at(side_x + 12, y + base, green, panel, buf, n + 2);
    }
    return y + fh + 1;
}

/* The last minute as bars, newest on the right; scaled to its own peak. */
static LONG graph(LONG y, const UWORD *v, LONG fg, const char *label)
{
    LONG gx = side_x + 8, gw = side_w - 16, gh = fh * 2 + 2, i, top = 1, bw;
    char buf[32];

    if (y + gh + 3 > side_end)
        return y;
    for (i = 0; i < HISTORY; i++)
        if (v[i] > top)
            top = v[i];
    box(gx, y, gx + gw - 1, y + gh - 1, black);
    box(gx, y + gh, gx + gw - 1, y + gh, dim);
    bw = gw / HISTORY > 0 ? gw / HISTORY : 1;
    for (i = 0; i < HISTORY; i++) {
        LONG val = v[(st.at + 1 + i) % HISTORY], h = val * (gh - 1) / top;
        LONG x = gx + gw - (HISTORY - i) * bw;

        if (val && !h)
            h = 1;
        if (h && x >= gx)
            box(x, y + gh - h, x + (bw > 2 ? bw - 2 : 0), y + gh - 1, fg);
    }
    put_bytes(buf, (ULONG)top * 100);
    strcat(buf, "/s");
    text_at(gx + 2, y + base, gray, black, label, strlen(label));
    text_at(gx + gw - strlen(buf) * fw - 2, y + base, gray, black, buf, strlen(buf));
    return y + gh + 3;
}

/* ---- PiStorm (1.9.0) ----------------------------------------------------- */

/* What the Raspberry Pi under Emu68 reports, read only, through documented
 * interfaces and nothing else: Emu68's devicetree.resource (the /emu68 node
 * with its version, the board's /model) and, where Emu68 offers it,
 * mailbox.resource for two firmware property tags that only read: the SoC
 * temperature (0x00030006) and under-voltage and throttling (0x00030046).
 * No control register, no mailbox register, nothing written anywhere.
 * Without mailbox.resource temperature and throttling stay "unknown".
 *
 * Slowly: every PI_EVERY seconds at most, only while the section is drawn and
 * the window's screen is in front, never while amigentd measures (it sends Q
 * then, as for its benchmarks), not with NOPISTORM, and not after P until P
 * again. Built with vbcc only; other builds say so in the section. */
#define PI_EVERY 10

#ifdef __VBCC__
#define PI_BUILT 1
APTR __DT_OpenKey(__reg("a6") APTR, __reg("a0") const char *name) = "\tjsr\t-6(a6)";
void __DT_CloseKey(__reg("a6") APTR, __reg("a0") APTR key) = "\tjsr\t-12(a6)";
APTR __DT_FindProperty(__reg("a6") APTR, __reg("a0") APTR key, __reg("a1") const char *name) = "\tjsr\t-24(a6)";
ULONG __DT_GetPropLen(__reg("a6") APTR, __reg("a0") APTR prop) = "\tjsr\t-36(a6)";
APTR __DT_GetPropValue(__reg("a6") APTR, __reg("a0") APTR prop) = "\tjsr\t-48(a6)";
void __MB_RawCommand(__reg("a6") APTR, __reg("a0") ULONG *command) = "\tjsr\t-6(a6)";
#else
#define PI_BUILT 0
#endif

#define PI_UNKNOWN (-1L)

static struct {
    BOOL looked;      /* read at least once */
    BOOL emu68;       /* devicetree.resource with an /emu68 node */
    BOOL mailbox;     /* mailbox.resource is there */
    BOOL paused;      /* P or NOPISTORM */
    BOOL shown;       /* the section was drawn last time */
    char version[24]; /* "1.0.4", empty: unknown */
    char model[48];   /* "4 Model B Rev 1.5", empty: unknown */
    LONG temp;        /* millidegrees Celsius, or PI_UNKNOWN */
    LONG flags;       /* the throttling bits, or PI_UNKNOWN */
    ULONG at;         /* seconds_now() of the last reading */
} pi = {FALSE, FALSE, FALSE, FALSE, FALSE, "", "", PI_UNKNOWN, PI_UNKNOWN, 0};

#if PI_BUILT
static const void *pi_prop(APTR dt, const char *key, const char *name, ULONG *len)
{
    APTR k, p;
    const void *v = NULL;

    *len = 0;
    if (!(k = __DT_OpenKey(dt, key)))
        return NULL;
    if ((p = __DT_FindProperty(dt, k, name))) {
        v = __DT_GetPropValue(dt, p);
        *len = __DT_GetPropLen(dt, p);
    }
    __DT_CloseKey(dt, k);
    return v;
}

/* One firmware tag that reads a value: word which of the answer, or FALSE. */
static BOOL pi_tag(APTR mb, ULONG tag, ULONG id, LONG which, ULONG *out)
{
    /* in the Pi's own memory, sixteen-byte aligned, as the firmware wants it */
    ULONG *raw = AllocMem(64, MEMF_FAST | MEMF_PUBLIC | MEMF_CLEAR), *m;
    BOOL ok;

    if (!raw)
        return FALSE;
    m = (ULONG *)(((ULONG)raw + 15) & ~15UL);
    m[0] = 32;
    m[2] = tag;
    m[3] = 8;
    m[5] = id;
    __MB_RawCommand(mb, m);
    ok = m[1] == 0x80000000UL && (m[4] & 0x80000000UL);
    if (ok)
        *out = m[5 + which];
    FreeMem(raw, 64);
    return ok;
}
#endif

static void pi_text(char *out, LONG size, const UBYTE *v, ULONG len)
{
    LONG n = 0;

    while (len && !v[len - 1])
        len--;
    if (len >= 13 && !strncmp((const char *)v, "Raspberry Pi ", 13)) {  /* the section says Pi */
        v += 13;
        len -= 13;
    }
    for (; len && n < size - 1; v++, len--)
        out[n++] = *v < ' ' ? ' ' : *v;
    out[n] = 0;
}

/* "[$VER: ]Emu68 1.0.4 (18.10.2024) git:cf4b8f9": the number after "Emu68 ", for an
 * Emu68 without the /emu68 version property (1.0.4 has none). */
static void pi_idversion(char *out, LONG size, const UBYTE *v, ULONG len)
{
    LONG n = 0;

    out[0] = 0;
    if (len >= 6 && v[0] == '$' && !strncmp((const char *)v + 1, "VER: ", 5)) {  /* not one literal: Version */
        v += 6;
        len -= 6;
    }
    if (len < 7 || strncmp((const char *)v, "Emu68 ", 6) || v[6] < '0' || v[6] > '9')
        return;
    for (v += 6, len -= 6; len && n < size - 1 && ((*v >= '0' && *v <= '9') || *v == '.'); v++, len--)
        out[n++] = *v;
    out[n] = 0;
}

static void pi_read(void)
{
#if PI_BUILT
    APTR dt, mb;
    const ULONG *ver;
    const UBYTE *v;
    ULONG len, value;
    char *p;

    pi.looked = TRUE;
    pi.at = seconds_now();
    pi.emu68 = pi.mailbox = FALSE;
    pi.version[0] = pi.model[0] = 0;
    pi.temp = pi.flags = PI_UNKNOWN;
    if (!(dt = OpenResource("devicetree.resource")))
        return;
    if (!(v = pi_prop(dt, "/emu68", "idstring", &len)) || !len)
        return;  /* a device tree, but not Emu68's */
    pi.emu68 = TRUE;
    if ((ver = pi_prop(dt, "/emu68", "version", &len)) && len >= 12) {
        p = put_dec(pi.version, ver[0]);
        *p++ = '.';
        p = put_dec(p, ver[1]);
        *p++ = '.';
        put_dec(p, ver[2]);
    } else if ((v = pi_prop(dt, "/emu68", "idstring", &len)) && len)
        pi_idversion(pi.version, sizeof(pi.version), v, len);
    if ((v = pi_prop(dt, "/", "model", &len)) && len)
        pi_text(pi.model, sizeof(pi.model), v, len);
    if (!(mb = OpenResource("mailbox.resource")))
        return;
    pi.mailbox = TRUE;
    if (pi_tag(mb, 0x00030006, 0, 1, &value))
        pi.temp = (LONG)value;
    if (pi_tag(mb, 0x00030046, 0, 0, &value))
        pi.flags = (LONG)(value & 0x000F000FUL);
#endif
}

/* Bit now (0..3) and the same since power on (16..19): now, earlier or no. */
static const char *pi_flag(LONG flags, LONG bit, LONG *fg)
{
    if (flags == PI_UNKNOWN) {
        *fg = yellow;
        return "unknown";
    }
    if (flags & (1L << bit)) {
        *fg = red;
        return "now";
    }
    if (flags & (1L << (bit + 16))) {
        *fg = yellow;
        return "earlier";
    }
    *fg = green;
    return "no";
}

/* The ARM clock capped (bit 1) or throttled (bit 2), now or since power on. */
static const char *pi_throttled(LONG flags, LONG *fg)
{
    if (flags == PI_UNKNOWN) {
        *fg = yellow;
        return "unknown";
    }
    if (flags & 6) {
        *fg = red;
        return "now";
    }
    if (flags & 0x60000L) {
        *fg = yellow;
        return "earlier";
    }
    *fg = green;
    return "no";
}

static void draw_side(void)
{
    char buf[40];
    LONG y = log_y - 3, i;
    ULONG now = seconds_now(), sum = 0;

    pi.shown = FALSE;  /* until the section is drawn below */
    if (!side_w)  /* too narrow for the panel */
        return;
    damaged(side_x, log_y - 4, side_x + side_w - 1, side_end + 1);
    box(side_x, log_y - 4, side_x + side_w - 1, side_end + 1, panel);
    y = title(y, "LINK", 2 * fh);
    if (!st.heard || now - st.link_seen > 3)
        y = row(y, "amigentd", "not heard", red);
    else if (st.link_since) {
        put_clock(buf, now - st.link_since);
        y = row(y, "agent here for", buf, yellow);
    } else
        y = row(y, "agent", "not connected", gray);
    put_dec(buf, st.chans);
    if (st.screen)
        strcat(buf, " + screen");
    y = row(y, "links", buf, bright);

    y = title(y, "TRAFFIC", 9 * fh + 11);
    put_bytes(buf, (ULONG)st.rate_out[st.at] * 100);
    strcat(buf, "/s");
    y = row(y, "to the PC", buf, green);
    put_bytes(buf, (ULONG)st.rate_in[st.at] * 100);
    strcat(buf, "/s");
    y = row(y, "from the PC", buf, cyan);
    y = graph(y + 1, st.rate_out, green, "out");
    y = graph(y, st.rate_in, cyan, "in");
    put_bytes(buf, st.out);
    y = row(y, "sent", buf, green);
    put_bytes(buf, st.in);
    y = row(y, "received", buf, cyan);
    put_bytes(buf, st.peak_out);
    strcat(buf, "/s");
    y = row(y, "fastest out", buf, mid);

    y = title(y, "PISTORM", 2 * fh);
    pi.shown = y < side_end;
    if (pi.shown) {
        LONG fg;

        if (!PI_BUILT)
            y = row(y, "readings", "not in this build", gray);
        else if (pi.paused)
            y = row(y, "readings", opt_nopi ? "off" : "paused (P)", gray);
        else if (!pi.looked)
            y = row(y, "readings", "soon", gray);
        else if (!pi.emu68)
            y = row(y, "Emu68", "not found", gray);
        else {
            y = row_cut(y, "Emu68", pi.version[0] ? pi.version : "unknown", pi.version[0] ? bright : yellow);
            y = row_cut(y, "Pi", pi.model[0] ? pi.model : "unknown", pi.model[0] ? bright : yellow);
            if (pi.temp == PI_UNKNOWN)
                y = row(y, "temperature", "unknown", yellow);
            else {
                char *p = put_dec(buf, (ULONG)pi.temp / 1000);
                *p++ = '.';
                p = put_dec(p, (ULONG)pi.temp % 1000 / 100);
                strcpy(p, " C");
                y = row(y, "temperature", buf, pi.temp >= 80000 ? red : pi.temp >= 70000 ? yellow : green);
            }
            {
                const char *t = pi_throttled(pi.flags, &fg);  /* fg is set here, before row() */

                y = row(y, "throttled", t, fg);
                t = pi_flag(pi.flags, 0, &fg);
                y = row(y, "under-voltage", t, fg);
                t = pi_flag(pi.flags, 3, &fg);
                y = row(y, "temp limit", t, fg);
            }
            if (!pi.mailbox)
                y = row(y, "why unknown", "no mailbox.res", gray);
        }
    }

    y = title(y, "AGENT", 7 * fh);
    for (i = 0; i < HISTORY; i++)
        sum += st.work[i];
    put_dec(buf, sum);
    y = row(y, "requests a minute", buf, bright);
    put_dec(buf, st.tools);
    y = row(y, "tools called", buf, white);
    put_dec(buf, st.commands);
    y = row(y, "commands", buf, green);
    put_dec(buf, st.clicks);
    strcat(buf, " / ");
    put_dec(buf + strlen(buf), st.keys);
    y = row(y, "clicks / keys", buf, cyan);
    put_dec(buf, st.typed);
    y = row(y, "typed", buf, cyan);
    put_dec(buf, st.screens);
    y = row(y, "screen reads", buf, mid);
    put_dec(buf, st.errors);
    y = row(y, "failures", buf, st.errors ? red : mid);

    y = title(y, "AMIGA", 3 * fh);
    put_bytes(buf, AvailMem(MEMF_CHIP));
    y = row(y, "chip free", buf, bright);
    put_bytes(buf, AvailMem(MEMF_FAST));
    y = row(y, "fast free", buf, bright);
    put_clock(buf, now - st.started);
    row(y, "watching", buf, mid);
}

/* Where everything goes for an inner size of W x H; again after each resize. */
static void layout(void)
{
    LONG side_cols = W / fw >= 90 ? 30 : W / fw >= 72 ? 26 : 22;

    head_h = big->tf_YSize + 10;
    log_x = 8;
    log_y = head_h + 5;
    if (W / fw >= 56) {
        side_w = side_cols * fw + 12;
        side_x = W - side_w - 6;
        log_w = side_x - log_x - 8;
    } else {  /* no room for the panel: the log alone */
        side_w = 0;
        side_x = W;
        log_w = W - log_x - 8;
    }
    log_h = (H - 6 - log_y) / fh * fh;
    if (log_h < 0)
        log_h = 0;
    side_end = H - 6;
    stamp = log_w / fw >= 52 ? 9 : 0;
}

/* Called without the layer locked: the layout and the clip region follow the
 * window's size. */
static void fit_size(void)
{
    struct Rectangle r;

    cur_w = win->Width;
    cur_h = win->Height;
    W = cur_w - win->BorderLeft - win->BorderRight;
    H = cur_h - win->BorderTop - win->BorderBottom;
    layout();
    alloc_backing();
    clip_ok = FALSE;
    if (clip) {
        ClearRegion(clip);
        r.MinX = win->BorderLeft;
        r.MinY = win->BorderTop;
        r.MaxX = win->BorderLeft + W - 1;
        r.MaxY = win->BorderTop + H - 1;
        clip_ok = OrRectRegion(clip, &r) != 0;
    }
}

/* Locks the window's layer for drawing, so Intuition can't size it meanwhile;
 * a size that changed before the lock is laid out first, TRUE then. While
 * locked the clip region keeps all drawing inside the borders; it is taken
 * off again in unlock_drawing(), as Intuition draws the frame in the same
 * layer. */
static BOOL lock_for_drawing(void)
{
    BOOL resized = FALSE;

    for (;;) {
        LockLayer(0, win->WLayer);
        if (win->Width == cur_w && win->Height == cur_h)
            break;
        UnlockLayer(win->WLayer);
        fit_size();
        resized = TRUE;
    }
    if (clip_ok)
        InstallClipRegion(win->WLayer, clip);
    return resized;
}

static void unlock_drawing(void)
{
    if (clip_ok)
        InstallClipRegion(win->WLayer, NULL);
    UnlockLayer(win->WLayer);
}

/* A zoom or a size larger than the room from where the window stands would
 * leave part of it off the screen: move it back, shrink it if it must (the
 * new size is laid out when it has come). */
static void keep_on_screen(void)
{
    struct Screen *s = win->WScreen;
    LONG l = win->LeftEdge, t = win->TopEdge, w = win->Width, h = win->Height;

    if (w > s->Width)
        w = s->Width;
    if (h > s->Height)
        h = s->Height;
    if (l + w > s->Width)
        l = s->Width - w;
    if (t + h > s->Height)
        t = s->Height - h;
    if (l < 0)
        l = 0;
    if (t < 0)
        t = 0;
    if (l == win->LeftEdge && t == win->TopEdge && w == win->Width && h == win->Height)
        return;
    if (w == win->Width && h == win->Height)
        MoveWindow(win, l - win->LeftEdge, t - win->TopEdge);
    else
        ChangeWindowBox(win, l, t, w, h);
}

static void draw_all(void)
{
    damaged(0, 0, W - 1, H - 1);
    box(0, 0, W - 1, H - 1, black);
    draw_head();
    draw_log();
    draw_side();
}

/* ---- options ----------------------------------------------------------- */

static void tool_types(struct WBStartup *wb)
{
    struct DiskObject *dob;
    UBYTE *v;
    BPTR old;

    if (!(IconBase = OpenLibrary("icon.library", 36)))
        return;
    old = CurrentDir(wb->sm_ArgList[0].wa_Lock);
    if ((dob = GetDiskObject(wb->sm_ArgList[0].wa_Name))) {
        /* NDK FindToolType takes CONST_STRPTR *; DiskObject still exposes STRPTR *. */
        CONST_STRPTR *types = (CONST_STRPTR *)dob->do_ToolTypes;
        if ((v = FindToolType(types, "LEFT"))) StrToLong(v, &opt_left);
        if ((v = FindToolType(types, "TOP"))) StrToLong(v, &opt_top);
        if ((v = FindToolType(types, "WIDTH"))) StrToLong(v, &opt_w);
        if ((v = FindToolType(types, "HEIGHT"))) StrToLong(v, &opt_h);
        if ((v = FindToolType(types, "SIZE"))) StrToLong(v, &opt_size);
        if ((v = FindToolType(types, "NAME")))
            strncpy(opt_name, v, sizeof(opt_name) - 1);
        if ((v = FindToolType(types, "FONT")))
            strncpy(opt_font, v, sizeof(opt_font) - 1);
        if (FindToolType(types, "NOPISTORM"))
            opt_nopi = TRUE;
        FreeDiskObject(dob);
    }
    CurrentDir(old);
    CloseLibrary(IconBase);
}

static BOOL shell_args(void)
{
    LONG a[8] = {0};
    struct RDArgs *rd = ReadArgs("LEFT/K/N,TOP/K/N,WIDTH/K/N,HEIGHT/K/N,NAME/K,FONT/K,SIZE/K/N,NOPISTORM/S", a, NULL);

    if (!rd) {
        PrintFault(IoErr(), "amigent-monitor");
        return FALSE;
    }
    if (a[0]) opt_left = *(LONG *)a[0];
    if (a[1]) opt_top = *(LONG *)a[1];
    if (a[2]) opt_w = *(LONG *)a[2];
    if (a[3]) opt_h = *(LONG *)a[3];
    if (a[4]) strncpy(opt_name, (char *)a[4], sizeof(opt_name) - 1);
    if (a[5]) strncpy(opt_font, (char *)a[5], sizeof(opt_font) - 1);
    if (a[6]) opt_size = *(LONG *)a[6];
    opt_nopi = a[7] != 0;
    FreeArgs(rd);
    return TRUE;
}

/* ---- main -------------------------------------------------------------- */

int main(int argc, char **argv)
{
    struct MsgPort *port = NULL;
    struct Screen *scr = NULL;
    struct TextAttr ta, tb;
    WORD zoom[4];
    struct monmsg *m;
    ULONG ticks = 0;
    BOOL running = TRUE, changed, full, resized, cursor_on = FALSE;
    LONG rc = 20, room_w, room_h, min_w, min_h;

    if (argc == 0)
        tool_types((struct WBStartup *)argv);
    else if (!shell_args())
        return 10;
    if (!(IntuitionBase = (struct IntuitionBase *)OpenLibrary("intuition.library", 37)) ||
        !(GfxBase = (struct GfxBase *)OpenLibrary("graphics.library", 37)) ||
        !(LayersBase = OpenLibrary("layers.library", 37)))
        goto done;
    DiskfontBase = OpenLibrary("diskfont.library", 36);

    Forbid();
    if (FindPort(MON_PORT)) {
        Permit();
        if (argc)
            PutStr("amigent-monitor runs already\n");
        rc = 5;
        goto done;
    }
    if ((port = CreateMsgPort())) {
        port->mp_Node.ln_Name = MON_PORT;
        port->mp_Node.ln_Pri = 0;
        AddPort(port);
    }
    Permit();
    if (!port)
        goto done;

    ta.ta_Name = opt_font;
    ta.ta_YSize = opt_size;
    ta.ta_Style = 0;
    ta.ta_Flags = 0;
    font = DiskfontBase ? OpenDiskFont(&ta) : OpenFont(&ta);
    if (!font || (font->tf_Flags & FPF_PROPORTIONAL)) {  /* columns need a fixed width */
        if (font)
            CloseFont(font);
        ta.ta_Name = "topaz.font";
        ta.ta_YSize = 8;
        font = OpenFont(&ta);
    }
    if (!font)
        goto done;
    fw = font->tf_XSize;
    fh = font->tf_YSize + 1;
    base = font->tf_Baseline;

    if (!(scr = LockPubScreen(NULL)))
        goto done;
    /* What the screen has room for: a 640x256 Workbench gets a smaller window,
     * the time column goes first, then the side panel narrows. */
    room_w = scr->Width - scr->WBorLeft - scr->WBorRight - 8;
    room_h = scr->Height - scr->BarHeight - 1 - scr->WBorTop - scr->Font->ta_YSize - 1 - scr->WBorBottom - 4;
    min_w = 40 * fw;
    min_h = 12 * fh;
    W = opt_w < room_w ? opt_w : room_w;
    H = opt_h < room_h ? opt_h : room_h;
    if (W < min_w)
        W = min_w;
    if (H < min_h)
        H = min_h;
    if (W > room_w || H > room_h)
        goto done;
    big = NULL;
    if (H >= 300 && DiskfontBase) {  /* a larger title where there is room */
        tb = ta;
        tb.ta_YSize = ta.ta_YSize < 11 ? 11 : ta.ta_YSize + 3;
        tb.ta_Style = FSF_BOLD;
        if ((big = OpenDiskFont(&tb)) && (big->tf_Flags & FPF_PROPORTIONAL)) {
            CloseFont(big);
            big = NULL;
        }
    }
    if (!big)
        big = OpenFont(&ta);  /* the same, drawn bold */
    layout();
    /* The zoom gadget switches to the smallest size, in place on OS 3 (~0);
     * without this Intuition zooms to the largest size and the window hangs
     * off the screen. The outer size is a guess at the borders, a few pixels
     * more than the least is harmless. */
    zoom[0] = ((struct Library *)IntuitionBase)->lib_Version >= 39 ? ~0 : 0;
    zoom[1] = ((struct Library *)IntuitionBase)->lib_Version >= 39 ? ~0 : scr->BarHeight + 1;
    zoom[2] = min_w + scr->WBorLeft + scr->WBorRight + 18;
    zoom[3] = min_h + scr->WBorTop + scr->Font->ta_YSize + 1 + scr->Font->ta_YSize + 3;
    win = OpenWindowTags(NULL,
        WA_Left, opt_left >= 0 ? opt_left : scr->Width - W - scr->WBorLeft - scr->WBorRight - (scr->Width > 1000 ? 40 : 0),
        WA_Top, opt_top >= 0 ? opt_top : scr->BarHeight + 1 + (scr->Height > 600 ? 24 : 0),
        WA_InnerWidth, W, WA_InnerHeight, H,
        WA_Title, (ULONG)"Amigent Monitor",
        WA_ScreenTitle, (ULONG)"Amigent Monitor: what the agent does",
        WA_DragBar, TRUE, WA_DepthGadget, TRUE, WA_CloseGadget, TRUE,
        WA_SizeGadget, TRUE, WA_SizeBBottom, TRUE,
        WA_MaxWidth, ~0UL, WA_MaxHeight, ~0UL, WA_Zoom, (ULONG)zoom,
        WA_SmartRefresh, TRUE, WA_Activate, FALSE, WA_RMBTrap, TRUE,
        WA_IDCMP, IDCMP_CLOSEWINDOW | IDCMP_REFRESHWINDOW | IDCMP_NEWSIZE | IDCMP_VANILLAKEY,
        WA_PubScreen, (ULONG)scr, TAG_END);
    if (!win)
        goto done;
    /* The borders are known now: no smaller than the least the layout needs. */
    WindowLimits(win, min_w + win->BorderLeft + win->BorderRight,
                 min_h + win->BorderTop + win->BorderBottom, ~0UL, ~0UL);
    cmap = scr->ViewPort.ColorMap;
    get_pens(scr);
    UnlockPubScreen(NULL, scr);
    scr = NULL;
    SetFont(win->RPort, font);
    st.started = seconds_now();
    pi.paused = opt_nopi;
    add_line('S', "monitor up, listening on " MON_PORT);
    {
        char hello[80];

        strcpy(hello, "hello");
        if (opt_name[0]) {
            strcat(hello, " ");
            strcat(hello, opt_name);
        }
        strcat(hello, ", watching the agent ...");
        add_line('A', hello);
        st.tools = 0;
    }
    clip = NewRegion();
    lock_for_drawing();
    draw_all();
    present();
    unlock_drawing();
    rc = 0;

    while (running) {
        struct IntuiMessage *im;

        Delay(TICK);
        ticks++;
        if (SetSignal(0, SIGBREAKF_CTRL_C) & SIGBREAKF_CTRL_C)
            running = FALSE;
        full = changed = FALSE;
        while ((im = (struct IntuiMessage *)GetMsg(win->UserPort))) {
            ULONG cls = im->Class;
            UWORD code = im->Code;

            ReplyMsg(&im->ExecMessage);
            if (cls == IDCMP_CLOSEWINDOW || (cls == IDCMP_VANILLAKEY && code == 27))
                running = FALSE;
            else if (cls == IDCMP_VANILLAKEY && (code == 'c' || code == 'C')) {
                nlines = 0;
                changed = TRUE;
            } else if (cls == IDCMP_VANILLAKEY && (code == 'p' || code == 'P')) {
                pi.paused = !pi.paused;
                changed = TRUE;
            } else if (cls == IDCMP_NEWSIZE) {
                keep_on_screen();  /* the size itself is picked up below */
                full = TRUE;
            } else if (cls == IDCMP_REFRESHWINDOW) {
                BeginRefresh(win);
                EndRefresh(win, TRUE);
                full = TRUE;
            }
        }
        while ((m = (struct monmsg *)GetMsg(port))) {
            if (m->kind != 'K')
                changed = TRUE;
            add_line(m->kind, m->text);
            FreeVec(m);
        }
        /* While amigentd measures, nothing is drawn: the layer lock would
         * hold up Intuition. Afterwards everything once. */
        if (quiet > 0) {
            if (--quiet == 0)
                full = TRUE;
            else
                continue;
        }
        /* The Pi is asked slowly, before the layer is locked, and only where
         * someone can see the answer: see "PiStorm". */
        if (!pi.paused && pi.shown && win->WScreen == IntuitionBase->FirstScreen &&
            (!pi.looked || seconds_now() - pi.at >= PI_EVERY)) {
            pi_read();
            changed = TRUE;
        }
        /* Only with something to draw is the layer locked, and seldom: the
         * side panel once a second, the cursor blinks slowly. Everything is
         * drawn with the layer locked and for the size the window has now;
         * after a new size the whole inner box is cleared and drawn again,
         * then the frame, in case something reached it. */
        if (!(full || changed || ticks % 5 == 0 || win->Width != cur_w || win->Height != cur_h))
            continue;
        resized = lock_for_drawing();
        if (resized || full)
            draw_all();
        else {
            if (changed)
                draw_log();
            if (changed || ticks % 5 == 0)
                draw_side();
        }
        if (resized || full || changed || cursor_on != ((ticks / 5) & 1)) {
            cursor_on = (ticks / 5) & 1;
            draw_cursor(cursor_on);
        }
        present();
        unlock_drawing();
        if (resized)
            RefreshWindowFrame(win);
    }

done:
    free_backing();
    if (port) {
        Forbid();
        RemPort(port);
        while ((m = (struct monmsg *)GetMsg(port)))
            FreeVec(m);
        Permit();
        DeleteMsgPort(port);
    }
    if (win) {
        if (own_pens)
            while (npens > 0)
                ReleasePen(cmap, pens[--npens]);
        CloseWindow(win);
    }
    if (scr)
        UnlockPubScreen(NULL, scr);
    if (big)  /* may be font itself, opened twice: closed twice */
        CloseFont(big);
    if (font)
        CloseFont(font);
    if (clip)
        DisposeRegion(clip);
    if (DiskfontBase)
        CloseLibrary(DiskfontBase);
    if (LayersBase)
        CloseLibrary(LayersBase);
    if (GfxBase)
        CloseLibrary((struct Library *)GfxBase);
    if (IntuitionBase)
        CloseLibrary((struct Library *)IntuitionBase);
    return rc;
}
