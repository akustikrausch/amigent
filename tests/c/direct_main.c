/* direct < script
 *
 * amigentd's direct look at a graphics card screen (raw_read() and what it
 * calls, read_tiles(), differs()), cut out of amigentd.c by
 * tests/test_direct_c.py and run on a card that is a block of memory.
 * Arguments: seed, width, height, pixel format (1..13), bytes a pixel of cur
 * (1 or 3), bytes a row of the card is longer than its pixels. The card changes
 * at random, some looks go the old way, some locks fail, the format switches
 * its byte order; after every look cur has to be what a plain conversion of
 * the card gives, and DIFF has to say whether it differs from ref. */
static UBYTE *card;
static LONG card_bpr, card_fmt, lock_fails, linear = 1, locks, held, burst;
static ULONG clock_ms = 1000;

static ULONG now_ms(void) { return clock_ms; }
static ULONG tick(void) { tick_khz = 709; return clock_ms * 709; }
static BOOL os4_here(void) { return FALSE; }
static BOOL is_rtg(struct Screen *scr) { return TRUE; }

static ULONG GetCyberMapAttr(struct BitMap *bm, ULONG attr)
{
    return attr == CYBRMATTR_ISLINEARMEM ? linear : attr == CYBRMATTR_PIXFMT ? card_fmt :
           attr == CYBRMATTR_BPPIX ? raw_size(card_fmt) : 0;
}

static APTR LockBitMapTagList(APTR bm, struct TagItem *t)
{
    assert(!held);
    if (lock_fails && !--lock_fails)
        return NULL;
    for (; t->ti_Tag != TAG_DONE; t++)
        switch (t->ti_Tag) {
        case LBMI_BASEADDRESS: *(uintptr_t *)t->ti_Data = (uintptr_t)card; break;
        case LBMI_BYTESPERROW: *(ULONG *)t->ti_Data = card_bpr; break;
        case LBMI_PIXFMT: *(ULONG *)t->ti_Data = card_fmt; break;
        case LBMI_BYTESPERPIX: *(ULONG *)t->ti_Data = raw_size(card_fmt); break;
        default: assert(0);
        }
    locks++;
    clock_ms += rand() % 8;  /* a fast and a slow bus: rows a lock go up and down */
    held = 1;
    return card;
}

static void UnLockBitMap(APTR lock) { assert(held); held = 0; }

/* The reference: one pixel at a time, from the documented layouts. */
static void pixel(LONG x, LONG y, UBYTE *rgb)
{
    const UBYTE *p = card + y * card_bpr + x * raw_size(card_fmt);
    ULONG v;

    switch (card_fmt) {
    case 9: rgb[0] = p[0], rgb[1] = p[1], rgb[2] = p[2]; return;
    case 10: rgb[0] = p[2], rgb[1] = p[1], rgb[2] = p[0]; return;
    case 11: rgb[0] = p[1], rgb[1] = p[2], rgb[2] = p[3]; return;
    case 12: rgb[0] = p[2], rgb[1] = p[1], rgb[2] = p[0]; return;
    case 13: rgb[0] = p[0], rgb[1] = p[1], rgb[2] = p[2]; return;
    }
    v = card_fmt == 3 || card_fmt == 4 || card_fmt >= 7 ? p[0] | p[1] << 8 : p[0] << 8 | p[1];
    if (card_fmt <= 4) {
        rgb[0] = (v >> 10 & 31) << 3, rgb[1] = (v >> 5 & 31) << 3, rgb[2] = (v & 31) << 3;
    } else {
        rgb[0] = (v >> 11 & 31) << 3, rgb[1] = (v >> 5 & 63) << 2, rgb[2] = (v & 31) << 3;
    }
    if (card_fmt == 2 || card_fmt == 4 || card_fmt == 6 || card_fmt == 8) {
        UBYTE t = rgb[0];
        rgb[0] = rgb[2], rgb[2] = t;
    }
}

static void read_rgb(struct Screen *scr, LONG x0, LONG y0, LONG w, LONG h, UBYTE *out)
{
    LONG x, y;

    for (y = y0; y < y0 + h; y++)
        for (x = x0; x < x0 + w; x++, out += 3)
            pixel(x, y, out);
}

static void check(LONG ty, LONG tx0, LONG tx1)
{
    LONG plane = ref_w * ref_h, x, y, tx, p;

    for (tx = tx0; tx <= tx1; tx++) {
        BOOL differ = FALSE;
        for (y = ty * TILE; y < ref_h && y < (ty + 1) * TILE; y++)
            for (x = tx * TILE; x < ref_w && x < (tx + 1) * TILE; x++) {
                UBYTE c[3];
                LONG at = y * ref_w + x;
                pixel(x, y, c);
                if (pix == 1)
                    c[0] = rgb332(c[0], c[1], c[2]);
                for (p = 0; p < pix; p++) {
                    if (cur[p * plane + at] != c[p]) {
                        printf("wrong pixel %d,%d plane %d: %d, not %d\n", x, y, p, cur[p * plane + at], c[p]);
                        exit(1);
                    }
                    differ |= ref[p * plane + at] != c[p];
                }
            }
        if (differ != ((valid[ty * cols + tx] & DIFF) != 0)) {
            printf("tile %d,%d: differs %d, marked %d\n", tx, ty, differ, valid[ty * cols + tx]);
            exit(1);
        }
    }
}

int main(int argc, char **argv)
{
    struct Screen scr;
    LONG n, i, extra, direct = 0, size;

    srand(atoi(argv[1]));
    ref_w = atoi(argv[2]), ref_h = atoi(argv[3]), card_fmt = atoi(argv[4]), pix = atoi(argv[5]);
    extra = atoi(argv[6]);
    size = raw_size(card_fmt);
    assert(size == (card_fmt <= 8 ? 2 : card_fmt <= 10 ? 3 : 4) && !raw_size(0) && !raw_size(14) && !raw_size(~0u));
    tables_init();
    cols = (ref_w + TILE - 1) / TILE, rows = (ref_h + TILE - 1) / TILE;
    ref = calloc(ref_w * ref_h, pix), cur = calloc(ref_w * ref_h, pix);
    valid = calloc(cols * rows, 1), want = calloc(cols * rows, 1), stamp = calloc(cols * rows, sizeof(ULONG));
    rgb = malloc(RGB_TILES * TILE * TILE * 3);
    card_bpr = (ref_w * size + 1 & ~1) + extra;
    card = malloc((ref_h - 1) * card_bpr + ref_w * size);  /* a byte further and the sanitizer says so */
    for (i = 0; i < (ref_h - 1) * card_bpr + ref_w * size; i++)
        card[i] = rand();
    for (n = 0; n < 150; n++) {
        LONG ty = rand() % rows, tx0 = rand() % cols, tx1 = tx0 + rand() % (cols - tx0);

        for (i = rand() % 4; i > 0; i--) {  /* a few pixels, often a single bit */
            LONG x = rand() % ref_w, y = rand() % ref_h;
            UBYTE *p = card + y * card_bpr + x * size + rand() % size;
            *p ^= 1 << rand() % 8;
        }
        if (rand() % 40 == 0 && size != 3)  /* same size, another order */
            card_fmt = size == 2 ? 1 + rand() % 8 : 11 + rand() % 3;
        linear = rand() % 12 != 0;
        lock_fails = rand() % 12 == 0 ? 1 + rand() % 6 : 0;
        raw_burst = rand() & 1;
        if (rand() % 3 == 0)  /* the client got a tile */
            for (i = 0; i < pix * ref_w * ref_h; i += 1 + rand() % 2)
                ref[i] = cur[i];
        for (i = 0; i < cols * rows; i++)  /* ref moved on: what sent() does to the marks */
            if (differs(i % cols * TILE, i / cols * TILE, (i % cols + 1) * TILE < ref_w ? TILE : ref_w - i % cols * TILE,
                        (i / cols + 1) * TILE < ref_h ? TILE : ref_h - i / cols * TILE))
                valid[i] |= DIFF;
            else
                valid[i] &= ~DIFF;
        read_tiles(&scr, ty, tx0, tx1);
        direct += raw_live;
        check(ty, tx0, tx1);
        assert(!held);
    }
    printf("ok direct=%d locks=%d\n", direct, locks);
    return 0;
}
