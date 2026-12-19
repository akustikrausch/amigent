"""#89: the TLS accept diagnosis, run. note_accept_failure() from amigentd.c is
built for the PC with gcc and fed the standard failure states OpenSSL reports:
what SSL_get_error says and what the error queue holds. No handshake, no
socket, no certificate: only the line the daemon keeps for the monitor and
T:amigent-tls.err."""

import shutil
import subprocess
from pathlib import Path

import pytest

from test_frames_c import cut

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct ssl_st SSL;
static int kind_now;
static unsigned long queue[8];
static int queued, taken;
static const char *reasons[8];
static char kept[1024];
static int kept_times;
static int SSL_get_error(const SSL *s, int ret) { (void)s; (void)ret; return kind_now; }
static unsigned long ERR_get_error(void) { return taken < queued ? queue[taken++] : 0; }
/* as OpenSSL documents it: at most len - 1 characters and a NUL */
static void ERR_error_string_n(unsigned long e, char *buf, size_t len)
{
    const char *r = reasons[e - 1];
    size_t n = strlen(r) < len - 1 ? strlen(r) : len - 1;
    memcpy(buf, r, n);
    buf[n] = 0;
}
static void tls_keep_accept_error(const char *text)
{
    strncpy(kept, text, sizeof(kept) - 1);
    kept_times++;
}
"""

MAIN = r"""
static void one(int kind, int n, const char *const *why)
{
    int i;
    kind_now = kind;
    queued = n;
    taken = 0;
    kept_times = 0;
    for (i = 0; i < n; i++) {
        queue[i] = i + 1;
        reasons[i] = why[i];
    }
    note_accept_failure((SSL *)0, -1);
    printf("[%s] times=%d taken=%d len=%d\n", kept, kept_times, taken, (int)strlen(kept));
}

int main(void)
{
    static const char *const two[] = {"error:0A000418:SSL routines::tlsv1 alert unknown ca",
                                      "error:0A000197:SSL routines::shutdown while in init"};
    static char longer[6][200];
    const char *six[6];
    int i;

    for (i = 0; i < 6; i++) {
        memset(longer[i], 'a' + i, 199);
        longer[i][199] = 0;
        six[i] = longer[i];
    }
    one(1, 2, two);      /* SSL_ERROR_SSL with the reasons */
    one(5, 0, two);      /* SSL_ERROR_SYSCALL, nothing queued: a peer that went away */
    one(2, 0, two);      /* SSL_ERROR_WANT_READ */
    one(0, 0, two);
    one(12345, 0, two);  /* a number it does not know is still written out */
    one(1, 6, six);      /* more and longer reasons than the line holds */
    return 0;
}
"""


@pytest.fixture(scope="module")
def note(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    folder = tmp_path_factory.mktemp("tlsnote")
    src = folder / "note.c"
    src.write_text(PRELUDE + cut(code, "note_accept_failure") + MAIN, encoding="latin-1")
    exe = folder / "note"
    flags = ["-O1", "-Wall"]
    probe = subprocess.run(["gcc", "-fsanitize=address,undefined", "-x", "c", "-o", str(folder / "probe"), "-"],
                           input="int main(void){return 0;}", capture_output=True, text=True)
    if probe.returncode == 0:
        flags += ["-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"]
    done = subprocess.run(["gcc", *flags, "-o", str(exe), str(src)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-3000:]
    run = subprocess.run([str(exe)], capture_output=True, text=True, env={"ASAN_OPTIONS": "detect_leaks=0"})
    assert run.returncode == 0, run.stderr[-3000:]
    return run.stdout.splitlines()


def test_the_kind_and_the_queue_go_into_one_line(note):
    assert note[0] == ("[ssl=1 error:0A000418:SSL routines::tlsv1 alert unknown ca "
                       "error:0A000197:SSL routines::shutdown while in init] times=1 taken=2 len=109")


def test_an_empty_queue_is_said_and_not_left_blank(note):
    assert note[1] == "[ssl=5 queue=empty] times=1 taken=0 len=17"
    assert note[2] == "[ssl=2 queue=empty] times=1 taken=0 len=17"
    assert note[3] == "[ssl=0 queue=empty] times=1 taken=0 len=17"
    assert note[4] == "[ssl=12345 queue=empty] times=1 taken=0 len=21"


def test_a_long_queue_stays_within_the_line(note):
    line = note[5]
    text = line[1:line.index("]")]
    assert text.startswith("ssl=1 " + "a" * 79)  # each reason as ERR_error_string_n gives it, 79 at most
    assert len(text) == 239  # the 240-byte line, NUL included; nothing written past it
    assert line.endswith("times=1 taken=4 len=239")  # four reasons at most are read, the line keeps what fits
