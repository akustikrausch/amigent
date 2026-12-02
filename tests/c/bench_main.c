/* Host test driver for the pure part of amigent-bench.c (tests/test_bench_c.py).
 * Each command prints one line the test reads. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* A part whose run of n takes n * per_us microseconds (plus fixed), as an Amiga would. */
struct fake {
    unsigned long per_us, fixed, calls, fail_at;
};

static ULONG fake_run(void *ctx, ULONG n)
{
    struct fake *f = ctx;

    f->calls++;
    if (f->fail_at && f->calls >= f->fail_at)
        return BENCH_FAIL;
    return (ULONG)(f->fixed + (unsigned long long)n * f->per_us);
}

int main(int argc, char **argv)
{
    const char *cmd = argc > 1 ? argv[1] : "";

    if (!strcmp(cmd, "rate")) {
        printf("%lu\n", (unsigned long)bench_rate(strtoul(argv[2], 0, 10), strtoul(argv[3], 0, 10)));
    } else if (!strcmp(cmd, "calibrate")) {
        struct fake f = {0, 0, 0, 0};
        ULONG took = 0, n;

        f.per_us = strtoul(argv[2], 0, 10);
        f.fixed = strtoul(argv[3], 0, 10);
        f.fail_at = argc > 7 ? strtoul(argv[7], 0, 10) : 0;
        n = bench_calibrate(fake_run, &f, strtoul(argv[4], 0, 10), strtoul(argv[5], 0, 10),
                            strtoul(argv[6], 0, 10), &took);
        printf("%lu %lu %lu\n", (unsigned long)n, (unsigned long)f.calls, (unsigned long)took);
    } else if (!strcmp(cmd, "stats")) {
        ULONG v[BENCH_MAX_RUNS + 4];
        struct bench_stats s;
        int i, n = argc - 2;

        for (i = 0; i < n; i++)
            v[i] = strtoul(argv[i + 2], 0, 10);
        bench_statistics(v, n, &s);
        printf("%lu %lu %lu %lu\n", (unsigned long)s.median, (unsigned long)s.min,
               (unsigned long)s.max, (unsigned long)s.spread_permille);
    } else if (!strcmp(cmd, "warn")) {
        /* cpu caches_known cacr rtg depth pixel_ns aga */
        struct bench_facts f;

        f.cpu = atoi(argv[2]);
        f.caches_known = atoi(argv[3]);
        f.cacr = strtoul(argv[4], 0, 16);
        f.rtg = atoi(argv[5]);
        f.depth = atoi(argv[6]);
        f.pixel_ns = atoi(argv[7]);
        f.aga = atoi(argv[8]);
        printf("%d %d\n", bench_fetch_load(&f), bench_warnings(&f));
    } else if (!strcmp(cmd, "line")) {
        struct bench_stats s;
        struct bench_line b;

        s.median = 3500000;
        s.min = 3400000;
        s.max = 0xFFFFFFFFUL;
        s.spread_permille = 0;
        bench_result_line(&b, argv[2], "B/s", &s, 3, 131072, 1499600);
        fputs(b.text, stdout);
        bl_start(&b);
        bl_str(&b, "a\tb\nc");
        bl_hex(&b, 0xDFF000);
        bl_end(&b);
        fputs(b.text, stdout);
    } else if (!strcmp(cmd, "loop")) {
        printf("%lu %lu\n", (unsigned long)bench_int_loop(1000, 1), (unsigned long)bench_int_loop(0, 5));
    } else {
        return 2;
    }
    return 0;
}
