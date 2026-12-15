/* Host execution of amigentd's TLS listener and pumps.
 * The Python test copies those functions here from amigentd.c. There is no
 * AmiSSL and no Amiga: the library calls record which task made them.
 * ULONG is pointer-sized so the pump entry, passed through a ULONG cast in
 * the daemon, survives on a 64-bit host. CreateNewProcTags is a macro with
 * the daemon's exact argument list, so the uncast integers in that call are
 * never read through varargs.
 */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
/* The system timeval and fd_set match the fields the daemon uses. */

typedef uintptr_t ULONG;
typedef intptr_t LONG;
typedef uint8_t UBYTE;
typedef uint16_t UWORD;
typedef int8_t BYTE;
typedef int BOOL;
typedef void *BPTR;
#define TRUE 1
#define FALSE 0

#define AMIGENT_SOCKLEN(p) (p)
#define AMIGENT_SAVEDS
#define SIGBREAKF_CTRL_C (1UL << 12)
#define SIGBREAKF_CTRL_F (1UL << 14)
#define MEMF_ANY 0
#define MEMF_CLEAR 1
#define TAG_DONE 0
#define TAG_END 0
#define TAG_USER 0x80000000UL
#define NP_Entry 1
#define AF_INET 2
#define SOCK_STREAM 1
#define IPPROTO_TCP 6
#define SOL_SOCKET 1
#define SO_REUSEADDR 2
#define SO_RCVTIMEO 3
#define SO_SNDTIMEO 4
#define TCP_NODELAY 1
#define FIONBIO 1
#define UNIQUE_ID (-1)
#define INADDR_ANY 0
#define INADDR_LOOPBACK 0x7f000001UL
#define SHARED_LOCK 1
#define DOS_FIB 1
#define SSL_FILETYPE_PEM 1
#define IO_SECONDS 30

struct Task {
    void *tc_UserData;
    ULONG sigs;
    pthread_cond_t cv;
    void (*entry)(void);
    int done;
};
struct Process {
    struct Task pr_Task;
};
struct Library {
    int unused;
};
struct sockaddr {
    UBYTE sa_len, sa_family;
};
struct in_addr {
    ULONG s_addr;
};
struct sockaddr_in {
    UBYTE sin_len, sin_family;
    UWORD sin_port;
    struct in_addr sin_addr;
};
struct DateStamp {
    LONG ds_Days, ds_Minute, ds_Tick;
};
struct FileInfoBlock {
    LONG fib_Size;
    struct DateStamp fib_Date;
};
typedef struct ssl_st SSL;
typedef struct ssl_ctx_st SSL_CTX;
typedef struct ssl_method_st SSL_METHOD;

#define AmiSSL_SocketBase (TAG_USER + 0x01)
#define AmiSSL_ErrNoPtr (TAG_USER + 0x0b)
#define AmiSSL_UsesOpenSSLStructs (TAG_USER + 0x0c)
#define AmiSSL_GetAmiSSLBase (TAG_USER + 0x0d)
#define AMISSL_V303 21
#define AMISSLMASTER_MIN_VERSION 5
#define AMIGENT_SSL_SOCKET(base) AmiSSL_SocketBase, (ULONG)(base)
#define AMIGENT_SSL_IFACE

static __thread struct Task *current;
static struct Task listener_task, server_task;
static pthread_mutex_t sched = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t forbid_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t kick_cv = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate_cv = PTHREAD_COND_INITIALIZER;
static __thread int forbid_depth;
static struct Task *started[16];
static int started_n;

static struct Library dummy_lib;
struct Library *AmiSSLMasterBase, *AmiSSLBase;
static volatile BOOL tls_ready, tls_open;
static UWORD plain_port;
static BYTE chan_gone = 1;
static LONG children;
static struct Task *server;

static volatile int fail_proc, fail_lib, lib_fail_seen, proc_fail_seen;
static volatile int hold_ssl_new, hold_pumps, end_pumps, stop_listener;
static volatile int accepts_queued, ssl_new_waiting, listener_loops, kick_gen;
static volatile int faults, listener_ssl_new, lives, same_task = 1;
static volatile LONG stamp_size = 100;
static int next_fd = 4;

struct Ctx {
    int listener_refs, ssl_refs, freed, id;
};
static struct Ctx *latest;
static int ctx_serial;

struct Ssl {
    struct Ctx *ctx;
    struct Task *born;
};

static void task_init(struct Task *t)
{
    memset(t, 0, sizeof(*t));
    pthread_cond_init(&t->cv, NULL);
}

struct Task *FindTask(const char *name)
{
    (void)name;
    return current;
}

ULONG Wait(ULONG mask)
{
    ULONG got;

    pthread_mutex_lock(&sched);
    while ((current->sigs & mask) == 0)
        pthread_cond_wait(&current->cv, &sched);
    got = current->sigs & mask;
    current->sigs &= ~got;
    pthread_mutex_unlock(&sched);
    return got;
}

void Signal(struct Task *t, ULONG bits)
{
    pthread_mutex_lock(&sched);
    t->sigs |= bits;
    pthread_cond_broadcast(&t->cv);
    pthread_mutex_unlock(&sched);
}

ULONG SetSignal(ULONG value, ULONG mask)
{
    ULONG old;

    pthread_mutex_lock(&sched);
    old = current->sigs;
    current->sigs = (old & ~mask) | (value & mask);
    pthread_mutex_unlock(&sched);
    return old;
}

void Delay(LONG ticks)
{
    usleep((useconds_t)ticks * 20000);
}

void Forbid(void)
{
    if (forbid_depth++ == 0)
        pthread_mutex_lock(&forbid_mu);
}

void Permit(void)
{
    if (forbid_depth > 0 && --forbid_depth == 0)
        pthread_mutex_unlock(&forbid_mu);
}

static void release_forbid(void)
{
    /* A pump ends inside Forbid. The Amiga drops that with the process. */
    while (forbid_depth)
        Permit();
}

void *AllocVec(ULONG size, ULONG flags)
{
    void *p = malloc((size_t)size);

    if (p && (flags & MEMF_CLEAR))
        memset(p, 0, (size_t)size);
    return p;
}

void FreeVec(void *p)
{
    free(p);
}

LONG AllocSignal(LONG n)
{
    (void)n;
    return 8;
}

struct Library *OpenLibrary(const char *name, ULONG ver)
{
    (void)ver;
    if (name && strcmp(name, "bsdsocket.library") == 0 && fail_lib) {
        fail_lib = 0;
        lib_fail_seen = 1;
        return NULL;
    }
    return &dummy_lib;
}

void CloseLibrary(struct Library *lib)
{
    (void)lib;
}

long OpenAmiSSLTags(long ver, ULONG tag, ...)
{
    (void)ver;
    (void)tag;
    return 0;
}

void CloseAmiSSL(void)
{
}

static __thread int amissl_inited;

long InitAmiSSL(ULONG tag, ...)
{
    (void)tag;
    if (current == &listener_task)
        faults++;
    amissl_inited = 1;
    return 0;
}

long CleanupAmiSSL(ULONG tag, ...)
{
    (void)tag;
    if (!amissl_inited || current == &listener_task)
        faults++;
    amissl_inited = 0;
    return 0;
}

const SSL_METHOD *TLS_server_method(void)
{
    return (const SSL_METHOD *)1;
}

/* Two pumps may end at the same moment: the counts here are the stub's own
 * (AmiSSL keeps its references safely itself), so they are taken under a lock. */
static pthread_mutex_t refs_mu = PTHREAD_MUTEX_INITIALIZER;

SSL_CTX *SSL_CTX_new(const SSL_METHOD *meth)
{
    struct Ctx *ctx = calloc(1, sizeof(*ctx));

    (void)meth;
    if (!ctx)
        return NULL;
    ctx->listener_refs = 1;
    ctx->id = ++ctx_serial;
    latest = ctx;
    return (SSL_CTX *)ctx;
}

void SSL_CTX_free(SSL_CTX *c)
{
    struct Ctx *ctx = (struct Ctx *)c;

    pthread_mutex_lock(&refs_mu);
    ctx->listener_refs--;
    if (ctx->listener_refs <= 0 && ctx->ssl_refs <= 0)
        ctx->freed = 1;
    pthread_mutex_unlock(&refs_mu);
}

int SSL_CTX_use_certificate_chain_file(SSL_CTX *c, const char *file)
{
    (void)c;
    (void)file;
    return 1;
}

int SSL_CTX_use_PrivateKey_file(SSL_CTX *c, const char *file, int type)
{
    (void)c;
    (void)file;
    (void)type;
    return 1;
}

int SSL_CTX_check_private_key(SSL_CTX *c)
{
    (void)c;
    return 1;
}

SSL *SSL_new(SSL_CTX *c)
{
    struct Ctx *ctx = (struct Ctx *)c;
    struct Ssl *ssl;

    if (current == &listener_task)
        listener_ssl_new++;
    if (!amissl_inited || ctx->freed)
        faults++;
    pthread_mutex_lock(&gate);
    ssl_new_waiting++;
    pthread_cond_broadcast(&gate_cv);
    while (hold_ssl_new)
        pthread_cond_wait(&gate_cv, &gate);
    ssl_new_waiting--;
    pthread_mutex_unlock(&gate);
    if (ctx->freed)
        faults++;
    ssl = calloc(1, sizeof(*ssl));
    ssl->ctx = ctx;
    ssl->born = current;
    pthread_mutex_lock(&refs_mu);
    ctx->ssl_refs++;
    pthread_mutex_unlock(&refs_mu);
    return (SSL *)ssl;
}

void SSL_free(SSL *s)
{
    struct Ssl *ssl = (struct Ssl *)s;

    if (current != ssl->born)
        same_task = 0;
    pthread_mutex_lock(&refs_mu);
    ssl->ctx->ssl_refs--;
    if (ssl->ctx->listener_refs <= 0 && ssl->ctx->ssl_refs <= 0)
        ssl->ctx->freed = 1;
    lives++;
    pthread_mutex_unlock(&refs_mu);
    free(ssl);
}

int SSL_set_fd(SSL *s, int fd)
{
    (void)s;
    (void)fd;
    return 1;
}

int SSL_accept(SSL *s)
{
    (void)s;
    return 1;
}

/* Only a failed SSL_accept uses these, and here none fails. */
int SSL_get_error(const SSL *s, int ret)
{
    (void)s;
    return ret;
}

unsigned long ERR_get_error(void)
{
    return 0;
}

void ERR_error_string_n(unsigned long e, char *buf, size_t len)
{
    (void)e;
    if (len)
        buf[0] = 0;
}

static void tls_keep_accept_error(const char *text)
{
    (void)text;
    faults++;
}

int SSL_read(SSL *s, void *buf, int n)
{
    (void)s;
    (void)buf;
    (void)n;
    return -1;
}

int SSL_write(SSL *s, const void *buf, int n)
{
    (void)s;
    (void)buf;
    return n;
}

int SSL_shutdown(SSL *s)
{
    (void)s;
    return 1;
}

int SSL_pending(const SSL *s)
{
    (void)s;
    return 0;
}

static struct Process *host_create_proc(void (*entry)(void));

#define CreateNewProcTags(tag1, entry, tag2, name, tag3, pri, tag4, stack, end) \
    host_create_proc((void (*)(void))(uintptr_t)(entry))

static void *pump_thread(void *arg)
{
    struct Task *t = arg;

    current = t;
    t->entry();
    release_forbid();
    pthread_mutex_lock(&sched);
    t->done = 1;
    pthread_cond_broadcast(&t->cv);
    pthread_mutex_unlock(&sched);
    return NULL;
}

static struct Process *host_create_proc(void (*entry)(void))
{
    struct Process *proc;
    pthread_t thread;

    if (fail_proc) {
        fail_proc = 0;
        proc_fail_seen = 1;
        return NULL;
    }
    proc = calloc(1, sizeof(*proc));
    task_init(&proc->pr_Task);
    proc->pr_Task.entry = entry;
    pthread_mutex_lock(&sched);
    if (started_n < 16)
        started[started_n++] = &proc->pr_Task;
    pthread_mutex_unlock(&sched);
    if (pthread_create(&thread, NULL, pump_thread, &proc->pr_Task) != 0)
        faults++;
    return proc;
}

ULONG now_ms(void)
{
    return 1;
}

ULONG wait_ms(LONG ms, ULONG sigs)
{
    (void)ms;
    return Wait(sigs);
}

static unsigned short host_htons(unsigned short x)
{
    return x;
}

static ULONG host_htonl(ULONG x)
{
    return x;
}

void *AllocDosObject(ULONG type, void *tags)
{
    (void)type;
    (void)tags;
    return calloc(1, sizeof(struct FileInfoBlock));
}

void FreeDosObject(ULONG type, void *obj)
{
    (void)type;
    free(obj);
}

BPTR Lock(const char *name, LONG mode)
{
    (void)name;
    (void)mode;
    return (BPTR)1;
}

void UnLock(BPTR lock)
{
    (void)lock;
}

int Examine(BPTR lock, struct FileInfoBlock *fib)
{
    (void)lock;
    fib->fib_Size = stamp_size;
    fib->fib_Date.ds_Days = (LONG)stamp_size;
    return 1;
}

static int listen_fd_host = 3;

static LONG host_socket(int domain, int type, int proto)
{
    (void)domain;
    (void)type;
    (void)proto;
    if (current == &listener_task)
        return listen_fd_host;
    return next_fd++;
}

static int host_setsockopt(int fd, int level, int opt, const void *val, int len)
{
    (void)fd;
    (void)level;
    (void)opt;
    (void)val;
    (void)len;
    return 0;
}

static int host_bind(int fd, const struct sockaddr *addr, int len)
{
    (void)fd;
    (void)addr;
    (void)len;
    return 0;
}

static int host_listen(int fd, int backlog)
{
    (void)fd;
    (void)backlog;
    return 0;
}

static int host_connect(int fd, const struct sockaddr *addr, int len)
{
    (void)fd;
    (void)addr;
    (void)len;
    return 0;
}

static LONG host_send(int fd, const void *buf, LONG n, int flags)
{
    (void)fd;
    (void)buf;
    (void)flags;
    return n;
}

static LONG host_recv(int fd, void *buf, LONG n, int flags)
{
    (void)fd;
    (void)buf;
    (void)n;
    (void)flags;
    return -1;
}

void CloseSocket(LONG fd)
{
    (void)fd;
}

LONG ReleaseSocket(LONG fd, LONG id)
{
    (void)id;
    return fd;
}

LONG ObtainSocket(LONG id, int domain, int type, int proto)
{
    (void)domain;
    (void)type;
    (void)proto;
    return id >= 0 ? id : -1;
}

int IoctlSocket(LONG fd, ULONG req, char *arg)
{
    (void)fd;
    (void)req;
    (void)arg;
    return 0;
}

static LONG host_accept(int fd, struct sockaddr *addr, LONG *len)
{
    struct sockaddr_in *in = (struct sockaddr_in *)addr;

    (void)fd;
    if (len)
        *len = (LONG)sizeof(*in);
    memset(in, 0, sizeof(*in));
    in->sin_addr.s_addr = 0x0a1414c7UL;
    pthread_mutex_lock(&sched);
    if (accepts_queued > 0)
        accepts_queued--;
    pthread_mutex_unlock(&sched);
    return next_fd++;
}

LONG WaitSelect(LONG nfd, fd_set *r, fd_set *w, fd_set *e, struct timeval *tv, ULONG *sigs)
{
    int seen;

    (void)nfd;
    (void)w;
    (void)e;
    if (tv == NULL) {
        pthread_mutex_lock(&sched);
        while (!end_pumps && hold_pumps && !(current->sigs & SIGBREAKF_CTRL_C))
            pthread_cond_wait(&current->cv, &sched);
        if (sigs)
            *sigs |= SIGBREAKF_CTRL_C;
        pthread_mutex_unlock(&sched);
        return 0;
    }
    pthread_mutex_lock(&sched);
    /* Count the entry, so a driver can see the listener is parked here. */
    listener_loops++;
    seen = kick_gen;
    while (!stop_listener && accepts_queued == 0 && kick_gen == seen)
        pthread_cond_wait(&kick_cv, &sched);
    if (sigs)
        *sigs = stop_listener ? SIGBREAKF_CTRL_C : 0;
    if (stop_listener) {
        pthread_mutex_unlock(&sched);
        return 0;
    }
    if (accepts_queued > 0 && r) {
        FD_SET(listen_fd_host, r);
        pthread_mutex_unlock(&sched);
        return 1;
    }
    pthread_mutex_unlock(&sched);
    return 0;
}

#define socket host_socket
#define setsockopt host_setsockopt
#define bind host_bind
#define listen host_listen
#define connect host_connect
#define send host_send
#define recv host_recv
#define accept host_accept
#define htons host_htons
#define htonl host_htonl
#include "tls_extract.inc"
#undef socket
#undef setsockopt
#undef bind
#undef listen
#undef connect
#undef send
#undef recv
#undef accept
#undef htons
#undef htonl

static void *listener_main(void *unused)
{
    (void)unused;
    current = &listener_task;
    tls_task = &listener_task;
    tls_main();
    release_forbid();
    return NULL;
}

static void queue_accept(void)
{
    pthread_mutex_lock(&sched);
    accepts_queued++;
    pthread_cond_broadcast(&kick_cv);
    pthread_mutex_unlock(&sched);
}

static int wait_for(volatile int *slot, int want)
{
    int i;

    for (i = 0; i < 200; i++) {
        if (*slot >= want)
            return 1;
        usleep(10000);
    }
        return 0;
}

static void stage(const char *name, int ok)
{
    if (!ok) {
        printf("failed=%s\n", name);
        fflush(stdout);
        exit(1);
    }
}

static int wait_pins(LONG want)
{
    int i;

    for (i = 0; i < 500; i++) {
        LONG pins, pumps;

        Forbid();
        pins = ctx_pins;
        pumps = tls_pumps;
        Permit();
        if (pins == want && pumps == 0)
            return 1;
        usleep(10000);
    }
    return 0;
}

int main(void)
{
    pthread_t listener;
    struct Ctx *held;
    int overlap_held = 0, ctx_survived = 0, proc_ok = 0, lib_ok = 0;
    int sequential;

    if (faults < 0)
        stop_tls();  /* keep the daemon's unused-on-the-host stop path compiled */
    task_init(&listener_task);
    task_init(&server_task);
    server = &server_task;
    plain_port = 6801;
    if (pthread_create(&listener, NULL, listener_main, NULL) != 0)
        return 2;
    Signal(&listener_task, SIGBREAKF_CTRL_F);
    stage("listener", wait_for(&listener_loops, 1));

    fail_proc = 1;
    queue_accept();
    proc_ok = wait_for(&proc_fail_seen, 1) && wait_pins(0);
    stage("proc-fail", proc_ok);

    fail_lib = 1;
    queue_accept();
    lib_ok = wait_for(&lib_fail_seen, 1) && wait_pins(0) && lives == 0;
    stage("library-fail", lib_ok);

    queue_accept();
    stage("sequential-1", wait_for(&lives, 1) && wait_pins(0));
    queue_accept();
    stage("sequential-2", wait_for(&lives, 2) && wait_pins(0));
    sequential = lives;

    hold_ssl_new = 1;
    hold_pumps = 1;
    queue_accept();
    queue_accept();
    if (!wait_for(&ssl_new_waiting, 2))
        faults++;
    held = latest;
    if (faults == 0 && held && ctx_pins == 2 && !held->freed) {
        int loops = listener_loops;

        stamp_size = 250;
        pthread_mutex_lock(&sched);
        kick_gen++;
        pthread_cond_broadcast(&kick_cv);
        pthread_mutex_unlock(&sched);
        if (wait_for(&listener_loops, loops + 1) && held == latest && !held->freed)
            overlap_held = 1;
        else
            faults++;
    } else
        faults++;

    pthread_mutex_lock(&gate);
    hold_ssl_new = 0;
    pthread_cond_broadcast(&gate_cv);
    pthread_mutex_unlock(&gate);
    {
        int i, pins_clear = 0;

        for (i = 0; i < 500; i++) {
            if (ctx_pins == 0 && held && held->ssl_refs == 2) {
                pins_clear = 1;
                break;
            }
            usleep(10000);
        }
        if (!pins_clear)
            faults++;
        else {
            int loops = listener_loops;

            pthread_mutex_lock(&sched);
            kick_gen++;
            pthread_cond_broadcast(&kick_cv);
            pthread_mutex_unlock(&sched);
            if (!wait_for(&listener_loops, loops + 1))
                faults++;
            if (held->listener_refs == 0 && held->ssl_refs == 2 && !held->freed)
                ctx_survived = 1;
            else
                faults++;
        }
    }

    pthread_mutex_lock(&sched);
    end_pumps = 1;
    hold_pumps = 0;
    {
        int i;

        for (i = 0; i < started_n; i++)
            pthread_cond_broadcast(&started[i]->cv);
    }
    pthread_mutex_unlock(&sched);
    if (!wait_for(&lives, 4))
        faults++;

    pthread_mutex_lock(&sched);
    stop_listener = 1;
    pthread_cond_broadcast(&kick_cv);
    pthread_mutex_unlock(&sched);
    pthread_join(listener, NULL);

    printf("faults=%d\n", faults);
    printf("listener_ssl_new=%d\n", listener_ssl_new);
    printf("same_task=%d\n", same_task);
    printf("sequential=%d\n", sequential);
    printf("overlap_held=%d\n", overlap_held);
    printf("ctx_survived=%d\n", ctx_survived);
    printf("proc_fail_recovered=%d\n", proc_ok);
    printf("library_fail_recovered=%d\n", lib_ok);
    printf("pins=%ld\n", (long)ctx_pins);
    printf("pumps=%ld\n", (long)tls_pumps);
    printf("lives=%d\n", lives);
    return faults == 0 && listener_ssl_new == 0 && same_task && sequential == 2 &&
           overlap_held && ctx_survived && proc_ok && lib_ok && ctx_pins == 0 &&
           tls_pumps == 0 && lives == 4 ? 0 : 1;
}
