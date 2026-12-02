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
 *
 * Output: alive, reply HEX, reply2 HEX, hits, then dir and file lines. */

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
    second.alive = c_write(&second.l, FALSE, FALSE, nlen, second.len);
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

            ran = TRUE;
            if (w)
                body = unhex(c ? c : "", &blen);
            strncpy(second.name, b, sizeof(second.name) - 1);
            in = malloc(alen + clen + blen + 1);
            memcpy(in, b, alen);
            if (!strcmp(a, "rename"))
                memcpy(in + alen, c, clen);
            else
                clen = 0;
            if (w)
                memcpy(in + alen, body, blen);
            l.in = in;
            l.len = alen + clen + blen < cut ? alen + clen + blen : cut;
            if (w)
                alive = c_write(&l, !strcmp(a, "append"), !strcmp(a, "packed"), alen, blen);
            else if (!strcmp(a, "read"))
                alive = c_read(&l, alen, c ? strtoul(c, NULL, 10) : 0);
            else if (!strcmp(a, "checksum"))
                alive = c_path_cmd(&l, CMD_CHECKSUM, alen);
            else if (!strcmp(a, "delete"))
                alive = c_path_cmd(&l, CMD_DELETE, alen);
            else if (!strcmp(a, "makedir"))
                alive = c_path_cmd(&l, CMD_MAKEDIR, alen);
            else if (!strcmp(a, "rename"))
                alive = c_rename(&l, alen, clen);
            else {
                fprintf(stderr, "no op %s\n", a);
                return 7;
            }
            free(in);
        }
    }
    if (!ran)
        return 6;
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
    printf("alive %d\nreply ", alive ? 1 : 0);
    hex(l.out, l.olen);
    printf("\nreply2 ");
    if (second.done) {
        printf("%d ", second.alive ? 1 : 0);
        hex(second.l.out, second.l.olen);
    } else
        putchar('-');
    printf("\nhits %ld\ncalls %ld\n", (long)faults_hit, (long)calls);
    for (i = 0; i < NODES; i++)
        if (nodes[i].used && nodes[i].dir)
            printf("dir %s\n", nodes[i].name);
    for (i = 0; i < NODES; i++)
        if (nodes[i].used && !nodes[i].dir) {
            printf("file %s ", nodes[i].name);
            hex(nodes[i].data, nodes[i].len);
            putchar('\n');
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
