/* amigentd's pure disk helpers on a PC: tests/test_disk_c.py extracts them
 * from amigentd.c and appends this file. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif
typedef int32_t LONG;
typedef uint32_t ULONG;
typedef uint16_t UWORD;
typedef uint8_t UBYTE;
typedef int BOOL;
#define TRUE 1
#define FALSE 0
/*@@HELPERS@@*/

int main(int argc, char **argv)
{
    const char *mode = argc > 1 ? argv[1] : "";

#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);  /* no CR LF translation of the bytes */
#endif

    if (!strcmp(mode, "sum")) {  /* stdin -> 16 hex digits */
        size_t size = 1 << 20, n = 0, got;
        UBYTE *buf = malloc(size), out[8];
        int i;
        while ((got = fread(buf + n, 1, size - n, stdin)) > 0) {
            n += got;
            if (n == size)
                buf = realloc(buf, size *= 2);
        }
        disk_crc_init();
        disk_sum(buf, (ULONG)n, out);
        for (i = 0; i < 8; i++)
            printf("%02x", out[i]);
        printf("\n");
        return 0;
    }
    if (!strcmp(mode, "parse") && argc > 2) {
        unsigned long long at = 0, n = 0;
        const char *device = NULL;
        if (!disk_parse(argv[2], &at, &n, &device))
            printf("bad\n");
        else
            printf("%llx %llx %s\n", at, n, device);
        return 0;
    }
    if (!strcmp(mode, "piece") && argc > 5) {
        unsigned long long at = strtoull(argv[2], NULL, 0);
        ULONG left = strtoul(argv[3], NULL, 0), max = strtoul(argv[4], NULL, 0),
              sector = strtoul(argv[5], NULL, 0), n;
        int nsd = argc > 6 && atoi(argv[6]);
        /* the pieces a read would take: "n:how" each */
        while (left > 0) {
            n = disk_piece(at, left, max, sector);
            printf("%lu:%ld ", (unsigned long)n, (long)disk_how(at, n, nsd));
            at += n;
            left -= n;
        }
        printf("\n");
        return 0;
    }
    if (!strcmp(mode, "reach") && argc > 4) {
        printf("%d\n", disk_reachable(strtoul(argv[2], NULL, 0), strtoul(argv[3], NULL, 0),
                                      strtoul(argv[4], NULL, 0)));
        return 0;
    }
    return 2;
}
