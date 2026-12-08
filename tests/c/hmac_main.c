/* hmac < u8 key length, key, message > HMAC-SHA-256 (32 bytes), then SHA-256 of the message
 * amigentd's hash for finding an Amiga, cut out of amigentd.c by tests/test_hmac_c.py. */
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

int main(void)
{
    static UBYTE in[1 << 16];
    struct sha pads[2], s;
    UBYTE out[32];
    size_t n;
    LONG klen;

#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    n = fread(in, 1, sizeof(in), stdin);
    if (n < 1 || (klen = in[0]) > 64 || n < (size_t)(1 + klen))
        return 2;
    hmac_pads(in + 1, klen, pads);
    hmac(pads, in + 1 + klen, (ULONG)(n - 1 - klen), out);
    fwrite(out, 1, 32, stdout);
    sha_init(&s);
    sha_add(&s, in + 1 + klen, (ULONG)(n - 1 - klen));
    sha_end(&s, out);
    fwrite(out, 1, 32, stdout);
    return 0;
}
