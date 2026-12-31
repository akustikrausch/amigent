"""amigentd's key events, built for the PC with gcc: no modifier stays held after a key."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"

PRELUDE = r"""
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
typedef int LONG; typedef unsigned char UBYTE; typedef unsigned short UWORD; typedef short BOOL;
typedef char *STRPTR;
#define TRUE 1
#define FALSE 0
#define IECLASS_RAWKEY 1
#define IECODE_UP_PREFIX 0x80
struct InputEvent {
    UBYTE ie_Class; UWORD ie_Code, ie_Qualifier;
    struct { struct { UBYTE ie_prev1DownCode, ie_prev1DownQual, ie_prev2DownCode, ie_prev2DownQual; } ie_dead; } ie_position;
};
static UBYTE keys_down[16], prev_code[2], prev_qual[2];
static void write_event(struct InputEvent *ev) { printf("%02x:%04x ", ev->ie_Code, ev->ie_Qualifier); }
static void note_reset_chord(UBYTE code, BOOL down) { (void)code; (void)down; }
/* A keymap with '!' as Shift and the key 1, and a dead key before 'e'. */
static LONG MapANSI(STRPTR in, LONG n, STRPTR out, LONG size, void *map)
{
    char c = in[0] ? in[0] : in[1];  /* the word is big endian on the Amiga */
    (void)n; (void)size; (void)map;
    if (c == '!') { out[0] = 0x01; out[1] = 0x01; return 1; }
    if (c == 'e') { out[0] = 0x2B; out[1] = 0x10; out[2] = 0x12; out[3] = 0x00; return 2; }
    return 0;
}
"""

MAIN = r"""
int main(int argc, char **argv)
{
    int i;

    for (i = 1; i < argc; i++) {
        unsigned code = strtoul(argv[i] + 1, NULL, 16), qual = strtoul(strchr(argv[i], ',') + 1, NULL, 16);
        if (argv[i][0] == 'c')
            type_char(code, qual);
        else if (argv[i][0] == 'x')
            keys_let_go();
        else
            key(code, argv[i][0] == 'd', qual);
    }
    return 0;
}
"""


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* The modifier keys, raw keys"):code.index("/* ---- screen -")]
    folder = tmp_path_factory.mktemp("keys")
    src, exe = folder / "keys.c", folder / "keys"
    src.write_text(PRELUDE + part + MAIN, encoding="latin-1")
    done = subprocess.run(["gcc", "-std=c89", "-Wall", "-Werror", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return lambda *ops: subprocess.run([str(exe), *ops], capture_output=True, text=True, check=True).stdout.split()


def test_a_combination_lets_its_modifiers_go(keys):
    assert keys("d31,8", "u31,8") == ["31:0008", "b1:0000"]  # ctrl+z
    assert keys("d44,90", "u44,90") == ["44:0090", "c4:0000"]  # lalt+ramiga+return


def test_a_typed_character_lets_shift_and_alt_go(keys):
    assert keys("c21,0") == ["01:0001", "81:0000"]  # ! is shift+1
    assert keys("c21,8") == ["01:0009", "81:0000"]
    assert keys("c65,0") == ["2b:0010", "ab:0000", "12:0000", "92:0000"]  # a dead key keeps its Alt


def test_a_modifier_that_is_down_stays_held(keys):
    got = keys("d64,10", "d01,11", "u01,11", "d02,10", "u02,10", "u64,0")
    assert got == ["64:0010", "01:0011", "81:0010", "02:0010", "82:0010", "e4:0000"]


def test_caps_lock_and_the_keypad_are_not_touched(keys):
    assert keys("d1d,104", "u1d,104") == ["1d:0104", "9d:0104"]


def test_a_broken_connection_lets_all_keys_go(keys):
    assert keys("d64,10", "d01,10", "x0,0") == ["64:0010", "01:0010", "81:0000", "e4:0000"]
