/* planar < w, h, depth (be16 each), then frames: u8 flags, the planes (rows of
 * (w + 63) / 64 * 8 bytes, plane after plane). Flags: 1 force, 2 the frame after a
 * wait (a fourth of the rows looked at), 4 the line breaks in the middle.
 * For each: 1 if it broke, be32 length, the reply, then pref, what amigentd takes the client to hold. */
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
static UBYTE sent_out[1 << 20];
static LONG sent_len, out_limit;

static BOOL put(const void *data, LONG len)
{
    if (out_limit >= 0 && sent_len + len > out_limit)
        return FALSE;
    memcpy(sent_out + sent_len, data, len);
    sent_len += len;
    return TRUE;
}
static BOOL flush(void) { return TRUE; }
static BOOL sneak_input(void) { return TRUE; }
static LONG in16(void) { LONG a = getchar(); return a << 8 | getchar(); }
static void out32(ULONG v) { putchar(v >> 24), putchar(v >> 16), putchar(v >> 8), putchar(v); }

int main(void)
{
    static struct BitMap bm;
    LONG w, h, depth, bpr, p, ty, flags;

#ifdef _WIN32
    _setmode(0, _O_BINARY), _setmode(1, _O_BINARY);
#endif
    w = in16(), h = in16(), depth = in16(), bpr = (w + 63) / 64 * 8;

    the_screen.Width = w, the_screen.Height = h, the_screen.RastPort.BitMap = &bm;
    the_screen.MouseX = w / 3, the_screen.MouseY = h / 2;
    bm.BytesPerRow = bpr, bm.Depth = depth;
    for (p = 0; p < depth; p++)
        bm.Planes[p] = malloc(bpr * h);
    conn_serial = 1;
    while ((flags = getchar()) != EOF) {
        for (p = 0; p < depth; p++)
            if (fread(bm.Planes[p], 1, bpr * h, stdin) != (size_t)(bpr * h))
                return 2;
        waited = (flags & 2) && pref;
        if (waited) {
            static LONG turn;
            for (ty = 0; ty < prows; ty++)
                scan_changes(&bm, ty, 0, pcols - 1, turn & 3, LOOK_ROWS);
            turn++;
        }
        sent_len = 0, out_limit = flags & 4 ? 150 : -1;
        if (!frame_planar(flags & 1, TRUE, 0, 0, 0, 0)) {
            if (!(flags & 4))
                return 3;
            putchar(1);
        } else
            putchar(0);
        out32(sent_len);
        fwrite(sent_out, 1, sent_len, stdout);
        fwrite(pref, 1, depth * h * bpr, stdout);
    }
    return 0;
}
