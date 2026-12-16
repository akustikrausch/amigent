/* wait < script
 *
 * amigentd's FRAME_WAIT (wait_change(), frame_waited() and what they call),
 * cut out of amigentd.c by tests/test_wait_c.py and run against a screen,
 * a line and a clock that only exist here. Time goes by when tiles are read,
 * when a frame is sent and when amigentd sleeps, and nowhere else.
 *
 * The script, one per line, in any order of time (ms, tiles, pixels):
 *   screen COLS ROWS US PLANAR   tile reads take US microseconds each
 *   pointer X Y, free (the CPU has nothing else to do), idle (a minute goes by)
 *   tile T X Y                   that tile looks different from T on
 *   input T                      a MOVE to 0,0 arrives
 *   other T                      a PING arrives
 *   pause T, newcomer T, front T, palette T, closed T
 *   frame AT X Y W H             the client asks, not before AT
 * For each frame: when it was asked and answered, its tiles, the acks after it
 * and the share of the time amigentd was busy. */
#define EVENTS 20000
static struct event { double t; char kind; int x, y; } ev[EVENTS];
static int nev, sent_acks;
static double clock_us = 1e6, zero = 1e6, busy_us, tile_us = 100;
static struct Screen scr_a, scr_b, *now_front = &scr_a;
static struct BitMap bm_a, bm_b;
static int cpu_idle, is_planar, paused, newcomer_here, closed, looks[4096], change[4096], seen_change[4096];
static ULONG palette, client_palette;

static void spend(double us) { clock_us += us, busy_us += us; }
static ULONG now_ms(void) { return (ULONG)(clock_us / 1000); }
static ULONG tick(void) { return (ULONG)(uint64_t)(clock_us * .709); }

/* Everything that happened by now. Arrivals stay queued until they are read. */
static void world(void)
{
    int i;

    for (i = 0; i < nev; i++) {
        if (ev[i].t > clock_us)
            continue;
        switch (ev[i].kind) {
        case 't': change[ev[i].y * cols + ev[i].x]++; break;
        case 'p': paused = 1; break;
        case 'n': newcomer_here = 1; break;
        case 'f': now_front = &scr_b; break;
        case 'c': palette++; break;
        case 'x': closed = 1; break;
        default: continue;
        }
        ev[i].t = 1e18;
    }
}

static int arrived(void)
{
    int i, best = -1;

    for (i = 0; i < nev; i++)
        if ((ev[i].kind == 'i' || ev[i].kind == 'o') && ev[i].t <= clock_us && (best < 0 || ev[i].t < ev[best].t))
            best = i;
    return best;
}

static LONG pause_left(void) { world(); return paused; }
static struct Screen *pictured(void) { world(); return now_front; }
static BOOL planar_ok(struct Screen *s) { return is_planar; }
static ULONG bm_depth(struct BitMap *bm) { return 2; }
static BOOL planar_palette(struct Screen *s, LONG *n) { world(); return palette != client_palette; }
static BOOL zz_sync(struct Screen *s, BOOL force) { return FALSE; }

static struct Screen *front(ULONG *lock)
{
    struct Screen *s = pictured();

    if (s != seen)
        memset(stamp, 0, cols * rows * sizeof(ULONG)), seen = s;
    return s;
}

static void look_tile(LONG tx, LONG ty, UBYTE *marks)
{
    LONG t = ty * cols + tx;

    spend(tile_us);
    world();
    looks[t]++;
    if (change[t] != seen_change[t])
        marks[t] |= DIFF;
}

static void read_tiles(struct Screen *s, LONG ty, LONG tx0, LONG tx1)
{
    for (; tx0 <= tx1; tx0++)
        look_tile(tx0, ty, valid), stamp[ty * cols + tx0] = now_ms();
}

static void scan_changes(struct BitMap *bm, LONG ty, LONG tx0, LONG tx1, LONG first, LONG step)
{
    double all = tile_us;

    tile_us /= step;
    for (; tx0 <= tx1; tx0++)
        look_tile(tx0, ty, pvalid);
    tile_us = all;
}

static BOOL same_332(LONG px, LONG py, LONG tw, LONG th) { return FALSE; }
static BOOL newcomers(fd_set *r) { world(); return newcomer_here; }
static void rexx_messages(void) {}
static ULONG rexx_signal(void) { return 0; }
static void cx_messages(void) {}
static ULONG cx_signal(void) { return 0; }
static LONG watch(fd_set *r, LONG top) { return top; }

/* Sleeps in milliseconds as a timer does, until something happens. */
static LONG WaitSelect(LONG n, fd_set *r, void *w, void *e, struct atv *tv, ULONG *sigs)
{
    double until = clock_us + tv->tv_secs * 1e6 + tv->tv_micro;

    int may = *sigs & 1;

    *sigs = 0;
    for (;;) {
        world();
        if (arrived() >= 0 || closed || newcomer_here)
            return 1;
        if (clock_us >= until)
            return FD_CLR(client, r), 0;
        clock_us += 500;
        if (may && probing && cpu_idle) {  /* the reader got to run */
            probing = 0, *sigs = 1;
            return FD_CLR(client, r), 0;
        }
    }
}

static LONG recv(LONG fd, UBYTE *buf, LONG n, LONG flags)
{
    int i;

    world();
    if (closed)
        return 0;
    if ((i = arrived()) < 0)
        return -1;
    assert(n == 10);
    memset(buf, 0, 10);
    buf[0] = ev[i].kind == 'i' ? CMD_MOVE : CMD_PING;
    ev[i].t = 1e18;
    return 10;
}

static UBYTE do_input(const UBYTE *c) { input_ms = now_ms(); return 0; }

/* The real one's bookkeeping: what is due goes out and is the client's then. */
static int went;
static BOOL put(const void *data, LONG n) { went = 0; return n == 12; }  /* nothing_new() */
static BOOL flush(void) { return TRUE; }
static BOOL frame_planar(BOOL force, BOOL ext, LONG x, LONG y, LONG w, LONG h)
{
    UBYTE *marks = is_planar ? pvalid : valid;
    LONG t;

    assert(!force);
    if (is_planar)  /* the planes of another screen or palette are compared afresh */
        assert(waited == (pbm == now_front->RastPort.BitMap && palette == client_palette));
    went = 0;
    world();
    for (t = 0; t < cols * rows; t++) {
        LONG px = t % cols * TILE, py = t / cols * TILE;
        if (px + TILE <= x || py + TILE <= y || (w && px >= x + w) || (h && py >= y + h))
            continue;
        if (is_planar ? pbm != now_front->RastPort.BitMap : !stamp[t] || seen != now_front)
            marks[t] |= DIFF, stamp[t] = now_ms();
        if (marks[t] & DIFF) {
            marks[t] &= ~DIFF;
            seen_change[t] = change[t];
            went++;
            spend(200);
        }
    }
    seen = now_front, pbm = now_front->RastPort.BitMap;
    client_palette = palette, frame_tiles = went;
    return TRUE;
}

int main(void)
{
    char line[200];
    double at;
    int x, y, w, h, c, r, i, p;

    client = 3, tick_khz = 709;
    scr_a.RastPort.BitMap = &bm_a, scr_b.RastPort.BitMap = &bm_b;
    while (fgets(line, sizeof(line), stdin)) {
        char kind[20];
        double us;
        sscanf(line, "%s", kind);
        if (!strcmp(kind, "screen")) {
            assert(sscanf(line, "%*s %d %d %lf %d", &c, &r, &us, &p) == 4);
            cols = pcols = c, rows = prows = r, tile_us = us, is_planar = p, shown_as = p ? 1 : 2;
            ref_w = pw = c * TILE, ref_h = ph = r * TILE, pdepth = 2, pbm = &bm_a;
            scr_a.Width = scr_b.Width = ref_w, scr_a.Height = scr_b.Height = ref_h;
            valid = malloc(c * r), pvalid = malloc(c * r), stamp = calloc(c * r, sizeof(ULONG));
            memset(valid, 1, c * r), memset(pvalid, 1, c * r);
            for (i = 0; i < c * r; i++)
                stamp[i] = 1;  /* the client has it all */
            ref = pref = (UBYTE *)&ref, seen = &scr_a;
        } else if (!strcmp(kind, "pointer")) {
            assert(sscanf(line, "%*s %d %d", &x, &y) == 2);
            scr_a.MouseX = x, scr_a.MouseY = y;
        } else if (!strcmp(kind, "free")) {  /* nobody else wants the CPU */
            cpu_idle = 1;
        } else if (!strcmp(kind, "idle")) {  /* nobody did anything for long */
            clock_us += 60e6, zero = clock_us;
        } else if (!strcmp(kind, "frame")) {
            int acks_before = sent_acks;
            double start, work = busy_us;
            BOOL ok;
            assert(sscanf(line, "%*s %lf %d %d %d %d", &at, &x, &y, &w, &h) == 5);
            if (clock_us < zero + at * 1000)
                clock_us = zero + at * 1000;
            start = clock_us;
            if (in_have == 10)  /* serve() does the command that came in first */
                in_have = 0;
            ok = frame_waited(TRUE, x, y, w, h);
            printf("frame %.1f %.1f %d ok=%d acks=%d queued=%d busy=%.2f\n", (start - zero) / 1000, (clock_us - zero) / 1000,
                   went, ok, nacks, in_have == 10, clock_us > start ? (busy_us - work) / (clock_us - start) : 0);
            sent_acks += nacks, nacks = 0, (void)acks_before;
            went = 0;
        } else if (!strcmp(kind, "looks")) {
            for (i = 0; i < cols * rows; i++)
                printf("%d%c", looks[i], i + 1 < cols * rows ? ' ' : '\n');
        } else {
            x = y = 0;
            assert(sscanf(line, "%*s %lf %d %d", &at, &x, &y) >= 1 && nev < EVENTS);
            ev[nev].t = zero + at * 1000, ev[nev].x = x, ev[nev].y = y;
            ev[nev++].kind = !strcmp(kind, "closed") ? 'x' : !strcmp(kind, "palette") ? 'c' : kind[0];
        }
    }
    return 0;
}
