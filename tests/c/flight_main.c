/* Drives amigentd's pure flight recorder and Workbench pieces on the PC. */

static UBYTE mem[65536];  /* a fake Amiga: addresses 0x10000..0x1FFFF, big endian */
#define BASE 0x10000UL

static ULONG rd32(ULONG at)
{
    at -= BASE;
    return (ULONG)mem[at] << 24 | (ULONG)mem[at + 1] << 16 | (ULONG)mem[at + 2] << 8 | mem[at + 3];
}

static UWORD rd16(ULONG at)
{
    at -= BASE;
    return (UWORD)(mem[at] << 8 | mem[at + 1]);
}

static void wr32(ULONG at, ULONG v)
{
    at -= BASE;
    mem[at] = v >> 24; mem[at + 1] = v >> 16; mem[at + 2] = v >> 8; mem[at + 3] = v;
}

static void wr16(ULONG at, UWORD v)
{
    at -= BASE;
    mem[at] = v >> 8; mem[at + 1] = v;
}

static BOOL ram(ULONG at, ULONG n)
{
    return at >= BASE + 0x400 && at + n <= BASE + sizeof(mem);
}

static void add(struct fl_slot *slot, LONG *used, ULONG task, const char *name, int pri, int got, int wanted)
{
    LONG k = fl_slot(slot, used, task);
    slot[k].pri = pri;
    slot[k].got = got;
    slot[k].wanted = wanted;
    strcpy(slot[k].name, name);
}

static void show(UWORD flags, struct fl_task *out, UWORD n)
{
    UWORD i;
    printf("flags %u\n", flags);
    for (i = 0; i < n; i++)
        printf("task %s %d %u %u\n", out[i].name, out[i].pri, out[i].got, out[i].wanted);
}

int main(int argc, char **argv)
{
    static struct fl_slot slot[FL_SLOTS];
    struct fl_task out[FL_TASKS];
    UWORD n = 0, flags;
    LONG used = 0, i;
    const char *what = argc > 1 ? argv[1] : "";

    if (!strcmp(what, "ring")) {
        static struct fl_ring r;
        for (i = 0; i < 45; i++)
            fl_push(&r)->ms = i;
        printf("count %ld first %lu last %lu ms %lu\n", (long)r.count, (unsigned long)fl_at(&r, 0)->seq,
               (unsigned long)fl_at(&r, r.count - 1)->seq, (unsigned long)fl_at(&r, 0)->ms);
        printf("beyond %d\n", fl_at(&r, 40) == 0);
    } else if (!strcmp(what, "hog")) {
        add(slot, &used, 0x100, "Hog", 10, 100, 100);
        add(slot, &used, 0x200, "Starved", 5, 0, 98);
        add(slot, &used, 0x300, "input.device", 20, 0, 1);
        flags = fl_judge(slot, used, 100, 0, 0, 0, out, &n);
        show(flags, out, n);
    } else if (!strcmp(what, "quiet")) {
        add(slot, &used, 0x100, "Workbench", 1, 3, 3);
        add(slot, &used, 0x200, "ramlib", 0, 1, 1);
        flags = fl_judge(slot, used, 100, 96, 5000000, 4990000, out, &n);
        show(flags, out, n);
    } else if (!strcmp(what, "busy")) {
        for (i = 0; i < 8; i++) {
            char name[8];
            sprintf(name, "t%ld", (long)i);
            add(slot, &used, 0x100 + i, name, (int)(i == 7 ? 3 : 0), (int)(10 + i), (int)(10 + i));
        }
        flags = fl_judge(slot, used, 200, 50, 0, 0, out, &n);
        show(flags, out, n);
    } else if (!strcmp(what, "memdrop")) {
        flags = fl_judge(slot, used, 100, 100, 4000000, 1000000, out, &n);
        show(flags, out, n);
        flags = fl_judge(slot, used, 100, 100, 4000000, 3990000, out, &n);
        show(flags, out, n);
    } else if (!strcmp(what, "fine")) {
        LONG calm = 0, loaded = 0;
        UWORD seq[] = {0, FLF_LOAD, FLF_LOAD, 0, 0, 0, 0, 0, 0, 0, FLF_HOG, 0};
        for (i = 0; i < (LONG)(sizeof(seq) / sizeof(seq[0])); i++)
            printf("%d", fl_fine(seq[i], &calm, &loaded));
        printf("\n");
    } else if (!strcmp(what, "slots")) {
        for (i = 0; i < FL_SLOTS + 5; i++)
            if (fl_slot(slot, &used, 0x1000 + i) < 0)
                break;
        printf("full at %ld again %ld\n", (long)i, (long)fl_slot(slot, &used, 0x1000));
    } else if (!strcmp(what, "wb")) {
        /* a stack at 0x11000..0x11400, the port at 0x12000, the message at 0x13000 */
        ULONG port = 0x12000, msg = 0x13002, args = 0x13100, seg = 0x14000 >> 2;
        LONG at = argc > 2 ? atoi(argv[2]) : 0;  /* 0 good, 1 other port, 2 no message, 3 odd */
        wr16(msg + 8, 5 << 8);
        wr16(msg + 18, 40);
        wr32(msg + WB_PROCESS, at == 1 ? 0x12100 : port);
        wr32(msg + WB_SEGMENT, seg);
        wr32(msg + WB_NUMARGS, 1);
        wr32(msg + WB_ARGLIST, args);
        wr32(0x11300, 0x12345678);  /* not RAM */
        wr32(0x11308, port);        /* RAM, but no message */
        if (at != 2)
            wr32(0x113F6, at == 3 ? msg + 1 : msg);  /* an even, not long aligned, slot */
        printf("found %lx\n", (unsigned long)wb_scan(0x11000, 0x11400, port, rd32, rd16, ram));
    }
    return 0;
}
