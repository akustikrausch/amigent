"""amigent-monitor 1.9.0: the PiStorm section reads only, through documented
interfaces, and says what it could not read. The helpers are built with gcc."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_frames_c import cut

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/tools/amigent-monitor.c"

PRELUDE = """#include <stdio.h>
#include <string.h>
#include <stdint.h>
typedef int32_t LONG;
typedef uint32_t ULONG;
typedef uint8_t UBYTE;
#define PI_UNKNOWN (-1L)
static LONG yellow = 1, red = 2, green = 3;
"""

MAIN = r"""
int main(void)
{
    char out[48];
    LONG fg;
    static const UBYTE model[] = "Raspberry Pi 4 Model B Rev 1.5\0";
    static const UBYTE odd[] = "CM4\tboard";

    pi_text(out, sizeof(out), model, sizeof(model));
    printf("model=%s\n", out);
    pi_text(out, 8, odd, sizeof(odd) - 1);
    printf("odd=%s\n", out);
    const char *t;
    t = pi_flag(PI_UNKNOWN, 0, &fg); printf("u=%s/%ld ", t, (long)fg);
    t = pi_flag(0, 0, &fg); printf("n=%s/%ld ", t, (long)fg);
    t = pi_flag(1, 0, &fg); printf("v=%s/%ld ", t, (long)fg);
    t = pi_flag(0x10000L, 0, &fg); printf("e=%s/%ld ", t, (long)fg);
    t = pi_flag(0x80000L, 3, &fg); printf("s=%s/%ld\n", t, (long)fg);
    printf("t=%s %s %s %s %s\n", pi_throttled(PI_UNKNOWN, &fg), pi_throttled(2, &fg), pi_throttled(4, &fg),
           pi_throttled(0x40000L, &fg), pi_throttled(0x10001L, &fg));
    put_dec(out, 1004);
    printf("dec=%s\n", out);
    static const UBYTE id[] = "Emu68 1.0.4 (18.10.2024) git:cf4b8f9\0";  /* Emu68 1.0.4 has no version property */
    static const UBYTE other[] = "Emu68 git build";
    pi_idversion(out, sizeof(out), id, sizeof(id));
    printf("id=%s ", out);
    pi_idversion(out, sizeof(out), other, sizeof(other) - 1);
    printf("other=[%s] ", out);
    pi_idversion(out, 4, id, sizeof(id));
    printf("cut=%s ", out);
    static const UBYTE ver[] = "$" "VER: Emu68 1.0.4 (18.10.2024) git:cf4b8f9";  /* as the Pi has it */
    pi_idversion(out, sizeof(out), ver, sizeof(ver) - 1);
    printf("ver=%s\n", out);
    return 0;
}
"""


def test_helpers_mark_what_is_unknown_and_tell_now_from_earlier(tmp_path):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    src = tmp_path / "pi.c"
    src.write_text(PRELUDE + "\n\n".join(cut(code, n) for n in ("put_dec", "pi_text", "pi_idversion", "pi_flag", "pi_throttled"))
                   + MAIN, encoding="latin-1")
    exe = tmp_path / "pi"
    done = subprocess.run(["gcc", "-O1", "-Wall", "-o", str(exe), str(src)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-2000:]
    out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
    assert "model=4 Model B Rev 1.5\n" in out  # the section says Pi already
    assert "odd=CM4 boa\n" in out  # control characters blank, cut to the buffer
    assert "u=unknown/1 n=no/3 v=now/2 e=earlier/1 s=earlier/1\n" in out
    assert "t=unknown now now earlier no\n" in out  # under-voltage alone is not throttling
    assert "dec=1004\n" in out
    assert "id=1.0.4 other=[] cut=1.0 ver=1.0.4\n" in out  # the version from the idstring, nothing made up


def test_only_documented_reading_interfaces():
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- PiStorm (1.9.0)"):code.index("static void draw_side(void)")]
    assert re.findall(r"OpenResource\(\"([^\"]+)\"\)", part) == ["devicetree.resource", "mailbox.resource"]
    # only the two firmware tags that read: temperature, throttling; no set tags (0x00038xxx)
    assert sorted(set(re.findall(r"0x000[0-9]{5}", part))) == ["0x00030006", "0x00030046"]
    for word in ("$4e7a", "$4e7b", "mb_regs", "Forbid", "Disable", "SetFunction", "Execute(", "SystemTags",
                 "Open(", "Write("):
        assert word not in part, word
    # nothing in the whole monitor talks to the Pi any other way
    assert code.count("__MB_RawCommand(") == 2  # its prototype and the one call in pi_tag


def test_readings_are_slow_and_stop_for_benchmarks():
    code = SOURCE.read_text(encoding="latin-1")
    assert re.search(r"#define PI_EVERY (\d+)", code)[1] == "10"
    loop = code[code.index("while (running)"):]
    asked = loop.index("pi_read();")
    quiet = loop.index("if (quiet > 0)")
    assert quiet < asked  # while amigentd measures, the loop goes on before any reading
    condition = loop[loop.rindex("if (", 0, asked):asked]
    for needed in ("!pi.paused", "pi.shown", "FirstScreen", "PI_EVERY"):
        assert needed in condition, needed
    assert "NOPISTORM/S" in code and 'FindToolType(types, "NOPISTORM")' in code


def test_header_shows_the_monitor_version():
    code = SOURCE.read_text(encoding="latin-1")
    assert '"coded by " AUTHOR "  " MON_VERSION' in code
    header = re.search(r'#define MON_VERSION "(\d+\.\d+\.\d+)"', code).group(1)
    assert re.search(r'"\$VER: amigent-monitor (\d+\.\d+\.\d+) ', code).group(1) == header
