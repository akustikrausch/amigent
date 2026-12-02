"""amigentd's notice queue (NOTICE, opcode 57), built for the PC with gcc (#78)."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = r"""
#include <stdio.h>
#include <string.h>
typedef long LONG; typedef unsigned long ULONG; typedef unsigned char UBYTE; typedef short BOOL;
#define TRUE 1
#define FALSE 0
static int forbid_depth, forbid_most;
static void Forbid(void) { if (++forbid_depth > forbid_most) forbid_most = forbid_depth; }
static void Permit(void) { forbid_depth--; }
"""

MAIN = r"""
int main(int argc, char **argv)
{
    char lines[NOTICE_LINES][NOTICE_TEXT + 1], title[32], ctl[3] = {'a', 1, 'b'}, longer[300];
    LONG i, n;

    for (i = 1; i < argc; i++)
        notice_push(argv[i], strlen(argv[i]));
    notice_push(ctl, 3);
    memset(longer, 'x', sizeof(longer));
    if (argc > 5)
        notice_push(longer, sizeof(longer));
    n = notice_title(title, notice_take(lines));
    printf("%s|%ld|%d|%d\n", title, n, (int)notice_new, forbid_depth);
    for (i = NOTICE_LINES - n; i < NOTICE_LINES; i++)
        printf("[%s]\n", lines[i]);
    notice_forget();
    n = notice_title(title, notice_take(lines));
    printf("%s|%ld|%ld\n", title, n, (long)strlen(lines[NOTICE_LINES - 1]));
    return 0;
}
"""


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- notice queue"):code.index("/* ---- notice window")]
    folder = tmp_path_factory.mktemp("notice")
    src = folder / "notice.c"
    src.write_text(PRELUDE + part + MAIN, encoding="latin-1")
    exe = folder / "notice"
    done = subprocess.run(["gcc", "-std=c89", "-Wall", "-Werror", "-Wno-unused-function", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run(exe, *lines):
    done = subprocess.run([str(exe), *lines], capture_output=True, text=True, encoding="latin-1")
    assert done.returncode == 0
    return done.stdout.splitlines()


def test_one_notice_is_titled_plainly_and_control_characters_go(harness):
    out = run(harness)
    assert out[0] == "Amigent|1|0|0"  # taken, seen, Forbid balanced
    assert out[1] == "[a b]"


def test_several_notices_are_grouped_newest_last_and_counted(harness):
    out = run(harness, "job 3 ended", "copied Foo", "guru 8100000C", "Work: full")
    assert out[0] == "Amigent: 5 notices|4|0|0"
    assert out[1:5] == ["[copied Foo]", "[guru 8100000C]", "[Work: full]", "[a b]"]
    assert out[5] == "Amigent|0|0"  # forgotten after the window closed


def test_a_long_line_is_cut_to_the_window_buffer(harness):
    out = run(harness, "1", "2", "3", "4", "5")
    assert out[0].startswith("Amigent: 7 notices|4|")
    assert out[-2] == "[" + "x" * 120 + "]"
