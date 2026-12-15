/* fileops < script: sets up the disk, switches faults on, runs one command
 * the way a channel does, then prints the reply and every file.
 *
 *   dir NAME | file NAME HEX | held NAME | reborn NAME HEX | cap BYTES
 *   fault KIND NTH ERR [MATCH]   NTH 0: every call; ERR 0: -1
 *   sendfail N                   the Nth send of a reply finds the line gone
 *   cut N                        the link ends after N bytes of the request
 *   writer K HEX                 at DOS call K a second writer puts HEX to the same name
 *   op write|append|packed NAME HEX | op read NAME FROM | op checksum NAME
 *   op delete NAME | op rename OLD NEW | op makedir NAME
 *   fault hang NTH 0 [MATCH]     that DOS call doesn't come back in time (FILEWAIT)
 *
 * Output: alive, reply HEX, reply2 HEX, hits, then dir and file lines as the
 * command left them ("state now": a call that hung never comes back), then
 * once more after the calls that hung came back late and their helpers ended
 * ("state late"). */

static void hex(const UBYTE *p, ULONG n);

/* ---- FILEWAIT's helper processes, played in this one -------------------- */

#define HELPERS 64
static struct Process helpers[HELPERS];
static LONG nhelpers, hangs;

static struct Process *new_helper(void)
{
    if (nhelpers == HELPERS) {
        fprintf(stderr, "too many helpers\n");
        exit(9);
    }
    return &helpers[nhelpers++];
}

static const char *call_name(struct dproxy *p)
{
    switch (p->op) {
    case D_LOCK: case D_OPEN: case D_DELETE: case D_RENAME: case D_CREATEDIR:
        return p->name;
    case D_UNLOCK: case D_EXAMINE: case D_EXNEXT:
        return p->a >= 1000 && p->a < 1000 + NODES ? nodes[p->a - 1000].name : "";
    default:
        return p->a >= 1 && p->a <= HANDLES && handles[p->a - 1].used ?
               nodes[handles[p->a - 1].node].name : "";
    }
}

/* What d_main does when it ends: let go of what the last call gave back. */
static void helper_ends(struct dproxy *p)
{
    if (p->res && (p->op == D_LOCK || p->op == D_CREATEDIR))
        UnLock((BPTR)p->res);
    else if (p->res && p->op == D_OPEN)
        Close((BPTR)p->res);
    p->res = 0;
    d_drop(p);
    children--;
}

/* The helper's side of a Signal: CTRL_E runs the call at once, unless it
 * is to hang; CTRL_C ends an idle helper that nobody needs any more. */
static void Signal(struct Task *t, ULONG sigs)
{
    struct dproxy *p;

    for (p = proxies; p && !(p->proc && &p->proc->pr_Task == t); p = p->next)
        ;
    if (!p)
        return;
    if ((sigs & SIGBREAKF_CTRL_E) && p->busy) {
        if (fault(F_HANG, call_name(p))) {
            hangs++;
            return;  /* stays busy: the channel gives up on it */
        }
        d_run(p);
        p->busy = FALSE;
    }
    if ((sigs & SIGBREAKF_CTRL_C) && !p->busy && p->orphan)
        helper_ends(p);
}

/* The calls that hung come back at last; their helpers end. */
static void late_calls(void)
{
    struct dproxy *p;
    BOOL again = TRUE;

    while (again) {
        again = FALSE;
        for (p = proxies; p; p = p->next)
            if (p->busy) {
                d_run(p);
                p->busy = FALSE;
                if (p->orphan) {
                    helper_ends(p);
                    again = TRUE;
                    break;
                }
            }
    }
}

static void print_state(const char *when)
{
    LONG i;

    printf("state %s\n", when);
    for (i = 0; i < NODES; i++)
        if (nodes[i].used && nodes[i].dir)
            printf("dir %s\n", nodes[i].name);
    for (i = 0; i < NODES; i++)
        if (nodes[i].used && !nodes[i].dir) {
            printf("file %s ", nodes[i].name);
            hex(nodes[i].data, nodes[i].len);
            putchar('\n');
            if (nodes[i].prot || nodes[i].comment[0])
                printf("attr %s %ld %s\n", nodes[i].name, (long)nodes[i].prot, nodes[i].comment);
        }
}

static UBYTE *unhex(const char *s, ULONG *n)
{
    size_t len = strlen(s), i;
    UBYTE *out = malloc(len / 2 + 1);

    for (i = 0; i + 1 < len && isxdigit((unsigned char)s[i]); i += 2) {
        unsigned v;
        sscanf(s + i, "%2x", &v);
        out[i / 2] = (UBYTE)v;
    }
    *n = (ULONG)(i / 2);
    return out;
}

static void hex(const UBYTE *p, ULONG n)
{
    ULONG i;

    for (i = 0; i < n; i++)
        printf("%02x", p[i]);
    if (!n)
        putchar('-');
}

static struct {
    LONG at;
    UBYTE *data;
    ULONG len;
    char name[300];
    BOOL done;
    struct link l;
    BOOL alive;
} second;

/* The second writer: the same name, while the first one is under way. */
static void hook(void)
{
    if (!second.at || second.done || calls != second.at)
        return;
    if (replacing.count) {  /* it would wait for the first one's last step */
        second_waits = TRUE;
        second.done = TRUE;
        return;
    }
    second.done = TRUE;
    second_writer();
}

static void second_writer(void)
{
    UBYTE *in;
    UWORD nlen;

    nlen = (UWORD)strlen(second.name);
    in = malloc(nlen + second.len + 1);
    memcpy(in, second.name, nlen);
    memcpy(in + nlen, second.data, second.len);
    second.l.in = in;
    second.l.len = nlen + second.len;
    me.tc_UserData = &chans[1];  /* another channel, with its own file helper */
    chans[1].hung = FALSE;
    second.alive = c_write(&second.l, FALSE, FALSE, nlen, second.len);
    d_end(&chans[1], FALSE);
    me.tc_UserData = &chans[0];
    free(in);
}

/* One line of any length, without its end; NULL at the end of the input. */
static char *get_line(char **buf, size_t *cap)
{
    size_t n = 0;
    int ch;

    while ((ch = getchar()) != EOF && ch != '\n') {
        if (n + 2 > *cap) {
            *cap = *cap * 2 + 256;
            *buf = realloc(*buf, *cap);
        }
        (*buf)[n++] = (char)ch;
    }
    if (ch == EOF && !n)
        return NULL;
    if (n && (*buf)[n - 1] == '\r')  /* Windows sends CR LF through a text pipe */
        n--;
    if (!*buf)
        *buf = malloc(*cap = 256);
    (*buf)[n] = 0;
    return *buf;
}

int main(void)
{
    char *line = NULL, *kind, *a, *b, *c, *d;
    size_t cap = 0;
    struct link l;
    UBYTE *body = NULL, *in;
    ULONG blen = 0, cut = (ULONG)-1, n;
    BOOL alive = FALSE, ran = FALSE;
    LONG i;

    memset(&l, 0, sizeof(l));
    while (get_line(&line, &cap)) {
        line[strcspn(line, "\r\n")] = 0;
        kind = strtok(line, " ");
        a = strtok(NULL, " ");
        b = strtok(NULL, " ");
        c = strtok(NULL, " ");
        d = strtok(NULL, " ");
        if (!kind)
            continue;
        if (!strcmp(kind, "dir"))
            make(a, TRUE);
        else if (!strcmp(kind, "file")) {
            UBYTE *data = unhex(b ? b : "", &n);
            put(make(a, FALSE), 0, data, n);
            free(data);
        } else if (!strcmp(kind, "held"))
            nodes[find(a)].held++;
        else if (!strcmp(kind, "pinned"))
            nodes[find(a)].pinned = TRUE;
        else if (!strcmp(kind, "attr")) {
            nodes[find(a)].prot = atol(b);
            if (c)
                strncpy(nodes[find(a)].comment, c, sizeof(nodes[0].comment) - 1);
        }
        else if (!strcmp(kind, "reborn")) {
            UBYTE *data = unhex(b ? b : "", &n);
            strncpy(reborn, a, sizeof(reborn) - 1);
            reborn_len = n > sizeof(reborn_data) ? sizeof(reborn_data) : n;
            memcpy(reborn_data, data, reborn_len);
            free(data);
        } else if (!strcmp(kind, "cap"))
            capacity = strtoul(a, NULL, 10);
        else if (!strcmp(kind, "fault")) {
            struct fault *f = &faults[nfaults++];
            for (i = 0; i < F_KINDS && strcmp(fault_names[i], a); i++)
                ;
            if (i == F_KINDS) {
                fprintf(stderr, "no fault %s\n", a);
                return 7;
            }
            f->kind = i;
            f->nth = atol(b);
            f->err = atol(c);
            if (d)
                strncpy(f->match, d, sizeof(f->match) - 1);
        } else if (!strcmp(kind, "sendfail"))
            send_fail_at = atol(a);
        else if (!strcmp(kind, "cut"))
            cut = strtoul(a, NULL, 10);
        else if (!strcmp(kind, "writer")) {
            second.at = atol(a);
            second.data = unhex(b ? b : "", &second.len);
        } else if (!strcmp(kind, "op")) {
            UWORD alen = (UWORD)strlen(b), clen = c ? (UWORD)strlen(c) : 0;
            BOOL w = !strcmp(a, "write") || !strcmp(a, "append") || !strcmp(a, "packed");
            BOOL at = !strcmp(a, "appendat") || !strcmp(a, "appendatz");  /* name offset hex [count] */

            ran = TRUE;
            if (w)
                body = unhex(c ? c : "", &blen);
            if (at)
                body = unhex(d ? d : "", &blen);
            strncpy(second.name, b, sizeof(second.name) - 1);
            in = malloc(alen + clen + blen + 1);
            memcpy(in, b, alen);
            if (!strcmp(a, "rename") || !strcmp(a, "publish"))
                memcpy(in + alen, c, clen);
            else
                clen = 0;
            if (w || at)
                memcpy(in + alen, body, blen);
            l.in = in;
            l.len = alen + clen + blen < cut ? alen + clen + blen : cut;
            if (w)
                alive = c_write(&l, !strcmp(a, "append"), !strcmp(a, "packed"), alen, blen);
            else if (!strcmp(a, "read"))
                alive = c_read(&l, alen, c ? strtoul(c, NULL, 10) : 0, d ? strtoul(d, NULL, 10) : (ULONG)~0);
            else if (!strcmp(a, "checksum"))
                alive = c_path_cmd(&l, CMD_CHECKSUM, alen);
            else if (!strcmp(a, "delete"))
                alive = c_path_cmd(&l, CMD_DELETE, alen);
            else if (!strcmp(a, "makedir"))
                alive = c_path_cmd(&l, CMD_MAKEDIR, alen);
            else if (!strcmp(a, "rename"))
                alive = c_rename(&l, alen, clen);
            else if (!strcmp(a, "publish"))
                alive = c_publish(&l, alen, clen);
            else if (!strcmp(a, "appendat"))
                alive = c_append_at(&l, alen, strtoul(c, NULL, 10), (UWORD)blen, FALSE);
            else if (!strcmp(a, "appendatz"))  /* the body is 2 length bytes and a deflate stream */
                alive = c_append_at(&l, alen, strtoul(c, NULL, 10), (UWORD)strtoul(strtok(NULL, " "), NULL, 10), TRUE);
            else {
                fprintf(stderr, "no op %s\n", a);
                return 7;
            }
            free(in);
        }
    }
    if (!ran)
        return 6;
    d_end(&chans[0], FALSE);  /* as the channel does after each command */
    printf("alive %d\nreply ", alive ? 1 : 0);
    hex(l.out, l.olen);
    printf("\nreply2 ");
    if (second.done) {
        printf("%d ", second.alive ? 1 : 0);
        hex(second.l.out, second.l.olen);
    } else
        putchar('-');
    printf("\nhits %ld\ncalls %ld\nhung %ld\n", (long)faults_hit, (long)calls, (long)hangs);
    print_state("now");
    late_calls();
    d_end(&chans[0], TRUE);  /* the channels end */
    d_end(&chans[1], TRUE);
    late_calls();
    if (proxies) {
        fprintf(stderr, "a file helper is left\n");
        return 5;
    }
    print_state("late");
    for (i = 0; i < HANDLES; i++)
        if (handles[i].used) {
            fprintf(stderr, "handle left open on %s\n", nodes[handles[i].node].name);
            return 5;
        }
    for (i = 0; i < NODES; i++)
        if (nodes[i].used && nodes[i].locks) {
            fprintf(stderr, "lock left on %s\n", nodes[i].name);
            return 5;
        }
    for (i = 0; i < NODES; i++)
        if (nodes[i].used)
            drop(i);
    free(l.out);
    free(second.l.out);
    free(second.data);
    free(body);
    free(line);
    return 0;
}
