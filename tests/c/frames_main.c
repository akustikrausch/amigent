/* frames < W H pix, then frames > for each: u32 bytes, the reply, the reference
 *
 * amigentd's frame_chunky() and what it calls, cut out of amigentd.c by
 * tests/test_frames_c.py, run on a picture in memory instead of a screen.
 * Input: u16 width, u16 height, u8 bytes a pixel (1 or 3); then frames, each
 * u8 flags (1 everything, 2 RGB332 allowed) and width * height RGB888 pixels.
 * For each frame the reply as amigentd sends it, then ref, the picture amigentd
 * thinks the client has, plane after plane. */
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

static UBYTE *sent_out;
static LONG sent_len;

static BOOL put(const void *data, LONG len)
{
    memcpy(sent_out + sent_len, data, len);
    sent_len += len;
    return TRUE;
}

static BOOL flush(void) { return TRUE; }
static BOOL sneak_input(void) { return TRUE; }

/* The screen is already in cur: only the compare of a real read. */
static BOOL grab(BOOL force, LONG x0, LONG y0, LONG x1, LONG y1, LONG *w, LONG *h)
{
    LONG tx, ty;

    (void)force, (void)x0, (void)y0, (void)x1, (void)y1;
    *w = ref_w;
    *h = ref_h;
    for (ty = 0; ty < rows; ty++)
        for (tx = 0; tx < cols; tx++) {
            LONG tw = tx * TILE + TILE < ref_w ? TILE : ref_w - tx * TILE;
            LONG th = ty * TILE + TILE < ref_h ? TILE : ref_h - ty * TILE;
            if (differs(tx * TILE, ty * TILE, tw, th))
                valid[ty * cols + tx] |= DIFF;
            else
                valid[ty * cols + tx] &= ~DIFF;
        }
    return TRUE;
}

static int get16(void)
{
    int hi = getchar(), lo = getchar();
    return hi << 8 | lo;
}

static void out32(ULONG v)
{
    putchar(v >> 24), putchar(v >> 16 & 255), putchar(v >> 8 & 255), putchar(v & 255);
}

int main(void)
{
    LONG w, h, n, y, flags;
    UBYTE *rgb_in;

#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    tables_init();
    w = get16(), h = get16();
    pix = pix_want = getchar();
    ref_w = w, ref_h = h;
    cols = (w + TILE - 1) / TILE, rows = (h + TILE - 1) / TILE;
    ref = calloc(w * h, pix), cur = calloc(w * h, pix);
    valid = calloc(cols * rows, 1), want = calloc(cols * rows, 1);
    rgb_in = malloc(w * h * 3);
    sent_out = malloc(16 + cols * rows * (13 + TC_BUF));
    /* the buffers exactly as big as amigentd's, so a sanitizer sees a step over */
    if (pix == 3) {
        penc_at[0] = malloc(TC_BUF), penc_at[1] = malloc(TC_BUF);
        ptile_at = malloc(TC_BUF), pwork_at = malloc(TC_BUF), pold_at = malloc(TC_BUF);
    } else {
        penc_at[0] = malloc(PENC_LONGS * 4), penc_at[1] = malloc(PENC_LONGS * 4);
        ptile_at = malloc(8 * 8 * TILE), pwork_at = malloc(8 * 8 * TILE), pold_at = malloc(8 * 8 * TILE);
    }
    while ((flags = getchar()) != EOF) {
        if (fread(rgb_in, 3, w * h, stdin) != (size_t)(w * h))
            return 2;
        for (y = 0; y < h; y++)
            if (pix == 1)
                rgb_to_332(rgb_in + 3 * y * w, cur + y * w, w);
            else
                rgb_split(rgb_in + 3 * y * w, cur + y * w, w * h, w);
        lossy_ok = (flags & 2) != 0;
        frame_light = (flags & 4) != 0;
        sent_len = 0;
        if (!frame_chunky(flags & 1, 0, 0, 0, 0))
            return 3;
        out32(sent_len);
        fwrite(sent_out, 1, sent_len, stdout);
        n = w * h * pix;
        fwrite(ref, 1, n, stdout);
    }
    return 0;
}
