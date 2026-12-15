/* A disk that fails on purpose, under amigentd's own file commands.
 *
 * tests/test_file_faults_c.py cuts c_read, c_write, copy_over, c_checksum,
 * c_path_cmd, c_rename and the inflate part out of
 * src/native/amiga/daemon/amigentd.c and puts them between this file and
 * fileops_main.c. Here is a small AmigaDOS in memory: files, folders, locks,
 * handles, a capacity, and faults to switch on per call. The link is a byte
 * buffer that can end early, and its replies can stop going out. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <ctype.h>

typedef int32_t LONG;
typedef uint32_t ULONG;
typedef int16_t WORD;
typedef uint16_t UWORD;
typedef uint8_t UBYTE;
typedef int BOOL;
typedef void *APTR;
typedef char *STRPTR;
typedef long BPTR;
#define TRUE 1
#define FALSE 0
#define MEMF_ANY 0
#define MEMF_CLEAR 1
#define MEMF_PUBLIC 2
#define CHUNK 1024  /* small pieces, so a few KB are many of them */
#define IO_SECONDS 30

#define MODE_OLDFILE 1005
#define MODE_NEWFILE 1006
#define MODE_READWRITE 1004
#define OFFSET_BEGINNING -1
#define OFFSET_CURRENT 0
#define OFFSET_END 1
#define SHARED_LOCK -2
#define ST_SOFTLINK 3
#define DOS_FIB 2

#define ERROR_NO_FREE_STORE 103
#define ERROR_OBJECT_IN_USE 202
#define ERROR_OBJECT_EXISTS 203
#define ERROR_DIR_NOT_FOUND 204
#define ERROR_OBJECT_NOT_FOUND 205
#define ERROR_OBJECT_WRONG_TYPE 212
#define ERROR_DISK_FULL 221
#define ERROR_DELETE_PROTECTED 222
#define ERROR_READ_PROTECTED 224
#define ERROR_SEEK_ERROR 219
#define ERROR_NO_MORE_ENTRIES 232
#define ERROR_HUNG 0x7F01
#define ERROR_BAD_NUMBER 115
#define ERROR_WRITE_PROTECTED 214
#define FIBF_DELETE (1 << 0)
#define FIBF_WRITE (1 << 2)

/* ---- what FILEWAIT's helpers need: a channel, its task, signals, a clock --- */

#define SIGBREAKF_CTRL_C (1UL << 12)
#define SIGBREAKF_CTRL_E (1UL << 14)
#define SIGBREAKF_CTRL_F (1UL << 15)
#define AMIGENT_SAVEDS
#define CHANNEL_SLOTS 5
#define TAG_END 0
#define NP_Entry 1
#define NP_Name 2
#define NP_StackSize 3
#define NP_Priority 4
#define NP_WindowPtr 5
typedef int8_t BYTE;
struct Task { void *tc_UserData; };
struct Process { struct Task pr_Task; };
struct InfoData { LONG id_NumBlocks; };
struct dproxy;
static struct channel {
    struct Process *proc;
    volatile UBYTE cmd;
    struct dproxy *px;
    BOOL hung;
    char hung_what[64];
} chans[CHANNEL_SLOTS];
static struct Task me = {&chans[0]};  /* the channel that runs the command */
static struct Task *server;
static BYTE chan_gone = 3;
static LONG children;
static ULONG file_wait = 20;
static ULONG clock_ms = 1000;
static struct Task *FindTask(const char *name) { (void)name; return &me; }
static ULONG now_ms(void) { return clock_ms; }
/* A wait for the helper: the time just passes (the helper answered at once, or hangs). */
static ULONG wait_ms(LONG ms, ULONG sigs) { (void)sigs; if (ms > 0) clock_ms += ms; return 0; }
static ULONG Wait(ULONG sigs) { (void)sigs; return 0; }
static ULONG SetSignal(ULONG a, ULONG b) { (void)a; (void)b; return 0; }
static BYTE AllocSignal(LONG n) { (void)n; return 7; }
static void FreeSignal(LONG n) { (void)n; }
static BPTR CurrentDir(BPTR d) { (void)d; return 0; }
static struct Process *new_helper(void);
#define CreateNewProcTags(...) new_helper()
static void Signal(struct Task *t, ULONG sigs);  /* the helper's side, in fileops_main.c */

enum {
    CMD_CHANNEL = 20, CMD_EXEC, CMD_READ_FILE, CMD_WRITE_FILE, CMD_DIR, CMD_STAT, CMD_DELETE,
    CMD_RENAME, CMD_MAKEDIR, CMD_CHECKSUM
};
#define CMD_PUBLISH 50
#define CMD_APPEND_AT 51

struct DateStamp { LONG ds_Days, ds_Minute, ds_Tick; };
struct FileInfoBlock {
    LONG fib_DirEntryType;
    char fib_FileName[108];
    LONG fib_Protection;
    LONG fib_Size;
    struct DateStamp fib_Date;
    char fib_Comment[80];
};

static void *AllocVec(ULONG n, ULONG f) { return f & MEMF_CLEAR ? calloc(1, n ? n : 1) : malloc(n ? n : 1); }
static void FreeVec(void *p) { free(p); }
static void CopyMem(const void *s, void *d, ULONG n) { memmove(d, s, n); }
static void Forbid(void) {}
static void Permit(void) {}
static void mon_say(UBYTE kind, const char *what, const char *arg) { (void)kind; (void)what; (void)arg; }

/* ---- the link -------------------------------------------------------- */

struct zpack;
struct link {
    const UBYTE *in;
    ULONG len, pos;  /* len: what the PC got out before the line went */
    UBYTE *out;
    ULONG olen, ocap;
    struct zpack *zp;
};

static LONG sends, send_fail_at;  /* the send_fail_at-th send finds the line gone */

static BOOL l_recv(struct link *l, void *d, ULONG n, LONG s)
{
    (void)s;
    if (l->pos + n > l->len) {
        l->pos = l->len;
        return FALSE;
    }
    memcpy(d, l->in + l->pos, n);
    l->pos += n;
    return TRUE;
}

static BOOL l_skip(struct link *l, ULONG n, LONG s)
{
    (void)s;
    if (l->pos + n > l->len) {
        l->pos = l->len;
        return FALSE;
    }
    l->pos += n;
    return TRUE;
}

static BOOL l_send(struct link *l, const void *data, ULONG n, LONG s)
{
    (void)s;
    if (++sends == send_fail_at)
        return FALSE;
    if (l->olen + n > l->ocap) {
        l->ocap = (l->olen + n) * 2 + 64;
        l->out = realloc(l->out, l->ocap);
    }
    memcpy(l->out + l->olen, data, n);
    l->olen += n;
    return TRUE;
}

static BOOL z_send_file(struct link *l, BPTR fh, ULONG size, UBYTE *buf)
{
    (void)l; (void)fh; (void)size; (void)buf;
    return FALSE;
}

/* ---- the disk -------------------------------------------------------- */

#define NODES 64
#define HANDLES 32

struct node {
    BOOL used, dir;
    char name[300];
    UBYTE *data;
    ULONG len;
    LONG locks;       /* handles and locks of ours */
    LONG held;        /* somebody else's shared lock: it can't go */
    BOOL newfile;     /* open with MODE_NEWFILE: exclusive */
    BOOL pinned;      /* somebody keeps it so it can't be renamed either */
    LONG prot;        /* protection bits */
    char comment[80];
};

struct handle {
    BOOL used;
    LONG node;
    ULONG pos, last;  /* last: bytes of the last Write, still in a buffer */
    BOOL writes;
};

static struct node nodes[NODES];
static struct handle handles[HANDLES];
static ULONG capacity;  /* bytes all files may hold together; 0: no limit */
static LONG ioerr;
static char reborn[300];  /* deleted, this name comes right back (someone recreates it) */
static UBYTE reborn_data[64];
static ULONG reborn_len;
static LONG calls;        /* every DOS call so far */

enum { F_OPEN, F_READ, F_WRITE, F_CLOSE, F_SEEK, F_RENAME, F_DELETE, F_LOCK, F_EXAMINE,
       F_SETSIZE, F_FLIP, F_HANG, F_KINDS };
static const char *fault_names[F_KINDS] = {
    "open", "read", "write", "close", "seek", "rename", "delete", "lock", "examine",
    "setsize", "flip", "hang"
};

#define FAULTS 16
static struct fault {
    LONG kind, nth, err, seen;
    char match[64];  /* only calls on names that hold this */
} faults[FAULTS];
static LONG nfaults;
static LONG faults_hit;

static void hook(void);

static const char *node_name(LONG n) { return n >= 0 ? nodes[n].name : ""; }

/* The error to fail this call with, or 0. */
static LONG fault(LONG kind, const char *name)
{
    LONG i, err = 0;

    calls++;
    hook();
    for (i = 0; i < nfaults; i++) {
        struct fault *f = &faults[i];
        if (f->kind != kind || (f->match[0] && !strstr(name ? name : "", f->match)))
            continue;
        f->seen++;
        if ((f->nth == 0 || f->seen == f->nth) && !err) {
            err = f->err ? f->err : -1;
            faults_hit++;
        }
    }
    return err;
}

static ULONG used_bytes(void)
{
    ULONG n = 0;
    LONG i;

    for (i = 0; i < NODES; i++)
        if (nodes[i].used && !nodes[i].dir)
            n += nodes[i].len;
    return n;
}

/* AmigaDOS names ignore case. */
static int same(const char *a, const char *b)
{
    while (*a && tolower((unsigned char)*a) == tolower((unsigned char)*b))
        a++, b++;
    return tolower((unsigned char)*a) == tolower((unsigned char)*b);
}

static LONG find(const char *name)
{
    LONG i;

    for (i = 0; i < NODES; i++)
        if (nodes[i].used && same(nodes[i].name, name))
            return i;
    return -1;
}

/* "Work:a/b" -> "Work:a"; "Work:b" -> "Work:" */
static void parent_of(const char *name, char *out)
{
    const char *slash = strrchr(name, '/'), *colon = strchr(name, ':');
    size_t n = slash ? (size_t)(slash - name) : colon ? (size_t)(colon - name + 1) : 0;

    memcpy(out, name, n);
    out[n] = 0;
}

static BOOL parent_there(const char *name)
{
    char p[300];
    LONG n;

    parent_of(name, p);
    if (!p[0] || p[strlen(p) - 1] == ':')
        return TRUE;
    n = find(p);
    return n >= 0 && nodes[n].dir;
}

static LONG make(const char *name, BOOL dir)
{
    LONG i;

    for (i = 0; i < NODES; i++)
        if (!nodes[i].used) {
            memset(&nodes[i], 0, sizeof(nodes[i]));
            nodes[i].used = TRUE;
            nodes[i].dir = dir;
            strncpy(nodes[i].name, name, sizeof(nodes[i].name) - 1);
            return i;
        }
    fprintf(stderr, "too many files\n");
    exit(9);
}

static void drop(LONG n)
{
    free(nodes[n].data);
    memset(&nodes[n], 0, sizeof(nodes[n]));
}

static void put(LONG n, ULONG at, const UBYTE *p, ULONG len)
{
    if (!len)
        return;
    if (at + len > nodes[n].len) {
        nodes[n].data = realloc(nodes[n].data, at + len + 1);
        if (at > nodes[n].len)
            memset(nodes[n].data + nodes[n].len, 0, at - nodes[n].len);
        nodes[n].len = at + len;
    }
    memcpy(nodes[n].data + at, p, len);
}

static LONG IoErr(void) { return ioerr; }
static void SetIoErr(LONG e) { ioerr = e; }

static struct handle *H(BPTR fh)
{
    if (fh < 1 || fh > HANDLES || !handles[fh - 1].used) {
        fprintf(stderr, "bad handle %ld\n", (long)fh);
        exit(8);
    }
    return &handles[fh - 1];
}

static BPTR Open(const char *name, LONG mode)
{
    LONG err = fault(F_OPEN, name), n = find(name), i;

    if (err) {
        ioerr = err;
        return 0;
    }
    if (n >= 0 && nodes[n].dir) {
        ioerr = ERROR_OBJECT_WRONG_TYPE;
        return 0;
    }
    if (n < 0 && mode == MODE_OLDFILE) {
        ioerr = parent_there(name) ? ERROR_OBJECT_NOT_FOUND : ERROR_DIR_NOT_FOUND;
        return 0;
    }
    if (n >= 0 && (nodes[n].newfile || (mode == MODE_NEWFILE && (nodes[n].locks || nodes[n].held)))) {
        ioerr = ERROR_OBJECT_IN_USE;
        return 0;
    }
    if (n < 0) {
        if (!parent_there(name)) {
            ioerr = ERROR_DIR_NOT_FOUND;
            return 0;
        }
        n = make(name, FALSE);
    }
    for (i = 0; i < HANDLES && handles[i].used; i++)
        ;
    if (i == HANDLES) {
        ioerr = ERROR_NO_FREE_STORE;
        return 0;
    }
    if (mode == MODE_NEWFILE) {
        nodes[n].len = 0;
        nodes[n].newfile = TRUE;
    }
    nodes[n].locks++;
    memset(&handles[i], 0, sizeof(handles[i]));
    handles[i].used = TRUE;
    handles[i].node = n;
    return i + 1;
}

static LONG Close(BPTR fh)
{
    struct handle *h = H(fh);
    struct node *nd = &nodes[h->node];
    LONG err = fault(F_CLOSE, nd->name);

    nd->locks--;
    nd->newfile = FALSE;
    h->used = FALSE;
    if (err && h->writes) {  /* the buffer did not make it to the disk */
        if (h->last && h->pos == nd->len)
            nd->len -= h->last;
        ioerr = err;
        return FALSE;
    }
    return TRUE;
}

static LONG Read(BPTR fh, APTR buf, LONG n)
{
    struct handle *h = H(fh);
    struct node *nd = &nodes[h->node];
    LONG err = fault(F_READ, nd->name), got;

    if (err) {
        ioerr = err;
        return -1;
    }
    got = h->pos >= nd->len ? 0 : (LONG)(nd->len - h->pos) < n ? (LONG)(nd->len - h->pos) : n;
    memcpy(buf, nd->data + h->pos, got);
    if (got > 0 && fault(F_FLIP, nd->name))
        ((UBYTE *)buf)[got / 2] ^= 0x5A;  /* comes back different from what is on the disk */
    h->pos += got;
    return got;
}

static LONG Write(BPTR fh, const void *p, LONG n)
{
    struct handle *h = H(fh);
    struct node *nd = &nodes[h->node];
    LONG err = fault(F_WRITE, nd->name);
    ULONG room = n, grow;

    h->writes = TRUE;
    grow = h->pos + n > nd->len ? h->pos + n - nd->len : 0;
    if (capacity && grow > capacity - used_bytes()) {
        room = n - (grow - (capacity - used_bytes()));
        err = ERROR_DISK_FULL;
    }
    if (err && room == (ULONG)n)
        room = n / 2;  /* half of it got onto the disk */
    put(h->node, h->pos, p, room);
    h->pos += room;
    h->last = room;
    if (err) {
        ioerr = err;
        return -1;
    }
    return n;
}

static LONG Seek(BPTR fh, LONG pos, LONG mode)
{
    struct handle *h = H(fh);
    struct node *nd = &nodes[h->node];
    LONG err = fault(F_SEEK, nd->name), old = h->pos, to;

    if (err) {
        ioerr = err;
        return -1;
    }
    to = mode == OFFSET_BEGINNING ? pos : mode == OFFSET_END ? (LONG)nd->len + pos : old + pos;
    if (to < 0 || to > (LONG)nd->len) {
        ioerr = ERROR_SEEK_ERROR;
        return -1;
    }
    h->pos = to;
    h->last = 0;
    return old;
}

static LONG SetFileSize(BPTR fh, LONG pos, LONG mode)
{
    struct handle *h = H(fh);
    struct node *nd = &nodes[h->node];
    LONG err = fault(F_SETSIZE, nd->name), to;

    to = mode == OFFSET_BEGINNING ? pos : mode == OFFSET_END ? (LONG)nd->len + pos : (LONG)h->pos + pos;
    if (!err && to < 0)
        err = ERROR_SEEK_ERROR;
    if (!err && capacity && to > (LONG)nd->len && (ULONG)to - nd->len > capacity - used_bytes())
        err = ERROR_DISK_FULL;
    if (err) {
        ioerr = err;
        return -1;
    }
    if ((ULONG)to > nd->len) {
        UBYTE *zero = calloc(1, to - nd->len);
        put(h->node, nd->len, zero, to - nd->len);
        free(zero);
    } else
        nd->len = to;
    if (h->pos > nd->len)
        h->pos = nd->len;
    h->last = 0;
    return to;
}

static LONG DeleteFile(const char *name)
{
    LONG err = fault(F_DELETE, name), n = find(name), i;

    if (!err && n < 0)
        err = ERROR_OBJECT_NOT_FOUND;
    if (!err && (nodes[n].locks || nodes[n].held))
        err = ERROR_OBJECT_IN_USE;
    if (!err && nodes[n].dir)
        for (i = 0; i < NODES; i++) {
            char p[300];
            if (!nodes[i].used)
                continue;
            parent_of(nodes[i].name, p);
            if (same(p, name))
                err = ERROR_DELETE_PROTECTED;  /* not empty, near enough */
        }
    if (err) {
        ioerr = err;
        return FALSE;
    }
    drop(n);
    if (reborn[0] && same(reborn, name)) {  /* somebody writes it again at once */
        n = make(reborn, FALSE);
        put(n, 0, reborn_data, reborn_len);
        reborn[0] = 0;
    }
    return TRUE;
}

static LONG Rename(const char *from, const char *to)
{
    LONG err = fault(F_RENAME, from), n = find(from);

    if (!err && n < 0)
        err = ERROR_OBJECT_NOT_FOUND;
    if (!err && find(to) >= 0 && find(to) != n)
        err = ERROR_OBJECT_EXISTS;
    if (!err && !parent_there(to))
        err = ERROR_DIR_NOT_FOUND;
    if (err) {
        ioerr = err;
        return FALSE;
    }
    if (nodes[n].pinned) {
        ioerr = ERROR_OBJECT_IN_USE;
        return FALSE;
    }
    strncpy(nodes[n].name, to, sizeof(nodes[n].name) - 1);
    if (reborn[0] && same(reborn, from)) {  /* the name went: somebody writes it again at once */
        n = make(reborn, FALSE);
        put(n, 0, reborn_data, reborn_len);
        reborn[0] = 0;
    }
    return TRUE;
}

static LONG SetComment(const char *name, const char *comment)
{
    LONG n = find(name);

    calls++;
    if (n < 0) {
        ioerr = ERROR_OBJECT_NOT_FOUND;
        return FALSE;
    }
    strncpy(nodes[n].comment, comment, sizeof(nodes[n].comment) - 1);
    return TRUE;
}

static LONG SetProtection(const char *name, LONG bits)
{
    LONG n = find(name);

    calls++;
    if (n < 0) {
        ioerr = ERROR_OBJECT_NOT_FOUND;
        return FALSE;
    }
    nodes[n].prot = bits;
    return TRUE;
}

/* A lock is a node number + 1000. */
static BPTR Lock(const char *name, LONG mode)
{
    LONG err = fault(F_LOCK, name), n = find(name);

    (void)mode;
    if (!err && n < 0 && name[strlen(name) - 1] == ':')
        return 999;  /* the volume itself */
    if (!err && n < 0)
        err = parent_there(name) ? ERROR_OBJECT_NOT_FOUND : ERROR_DIR_NOT_FOUND;
    if (err) {
        ioerr = err;
        return 0;
    }
    nodes[n].locks++;
    return 1000 + n;
}

static void UnLock(BPTR lock)
{
    if (lock >= 1000)
        nodes[lock - 1000].locks--;
}

static void fib_of(LONG n, struct FileInfoBlock *fib)
{
    const char *base;

    memset(fib, 0, sizeof(*fib));
    if (n < 0) {
        fib->fib_DirEntryType = 1;
        return;
    }
    base = strrchr(nodes[n].name, '/');
    base = base ? base + 1 : strchr(nodes[n].name, ':') + 1;
    strncpy(fib->fib_FileName, base, sizeof(fib->fib_FileName) - 1);
    fib->fib_DirEntryType = nodes[n].dir ? 2 : -3;
    fib->fib_Size = nodes[n].dir ? 0 : (LONG)nodes[n].len;
    fib->fib_Protection = nodes[n].prot;
    strncpy(fib->fib_Comment, nodes[n].comment, sizeof(fib->fib_Comment) - 1);
}

static LONG Examine(BPTR lock, struct FileInfoBlock *fib)
{
    LONG err = fault(F_EXAMINE, lock >= 1000 ? node_name(lock - 1000) : "");

    if (err) {
        ioerr = err;
        return FALSE;
    }
    fib_of(lock >= 1000 ? lock - 1000 : -1, fib);
    return TRUE;
}

static LONG ExamineFH(BPTR fh, struct FileInfoBlock *fib)
{
    struct handle *h = H(fh);
    LONG err = fault(F_EXAMINE, nodes[h->node].name);

    if (err) {
        ioerr = err;
        return FALSE;
    }
    fib_of(h->node, fib);
    return TRUE;
}

static LONG ExNext(BPTR lock, struct FileInfoBlock *fib)
{
    (void)lock; (void)fib;
    ioerr = ERROR_NO_MORE_ENTRIES;
    return FALSE;
}

static LONG Info(BPTR lock, struct InfoData *info) { (void)lock; (void)info; return TRUE; }

static BPTR CreateDir(const char *name)
{
    LONG n = find(name);

    calls++;
    if (n >= 0) {
        ioerr = ERROR_OBJECT_EXISTS;
        return 0;
    }
    if (!parent_there(name)) {
        ioerr = ERROR_DIR_NOT_FOUND;
        return 0;
    }
    n = make(name, TRUE);
    nodes[n].locks++;
    return 1000 + n;
}

static APTR AllocDosObject(ULONG type, void *tags)
{
    (void)type; (void)tags;
    return calloc(1, sizeof(struct FileInfoBlock));
}

static void FreeDosObject(ULONG type, APTR p) { (void)type; free(p); }

static LONG Fault(LONG code, STRPTR header, STRPTR buf, LONG len)
{
    (void)header;
    return snprintf(buf, len, "dos error %ld", (long)code);
}

static STRPTR PathPart(const char *path)
{
    const char *slash = strrchr(path, '/'), *colon = strchr(path, ':');

    return (STRPTR)(slash ? slash : colon ? colon + 1 : path);
}

static BOOL AddPart(STRPTR dir, STRPTR file, ULONG size)
{
    size_t n = strlen(dir);

    if (n && dir[n - 1] != ':' && dir[n - 1] != '/') {
        if (n + 1 >= size)
            return FALSE;
        dir[n++] = '/';
        dir[n] = 0;
    }
    if (n + strlen(file) + 1 > size)
        return FALSE;
    strcpy(dir + n, file);
    return TRUE;
}

static ULONG runs;

/* A second writer that comes while the first holds the semaphore waits for
 * it: here it runs when the first lets go. */
struct SignalSemaphore { LONG count; };
static struct SignalSemaphore replacing;
static BOOL second_waits;
static void second_writer(void);
static void ObtainSemaphore(struct SignalSemaphore *s)
{
    calls++;
    hook();
    s->count++;
}

static void ReleaseSemaphore(struct SignalSemaphore *s)
{
    calls++;
    if (--s->count == 0)
        hook();
    if (!s->count && second_waits) {
        second_waits = FALSE;
        second_writer();
    }
}

struct zin;
static BOOL c_hung(struct link *l);
static struct zin *zi_new(void);
static void zi_free(struct zin *z);
static BOOL zi_into(struct link *l, ULONG size, BPTR fh, LONG *err);
