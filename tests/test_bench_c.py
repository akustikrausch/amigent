"""amigent-bench's calibration, statistics, warnings and lines, built for the PC with gcc.

The Amiga parts (timer, memory, disk, graphics) need an Amiga; what decides how
long a part runs, how the runs are summed up and when a warning is due is
plain C between the "pure" markers and runs here as it does there."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/tools/amigent-bench.c"
PRELUDE = """#include <stdint.h>
typedef uint32_t ULONG;
typedef int32_t LONG;
typedef uint16_t UWORD;
typedef unsigned char UBYTE;
#define BENCH_HOST 1
"""


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- pure:"):code.index("/* ---- end of pure */")]
    folder = tmp_path_factory.mktemp("bench")
    src = folder / "bench.c"
    src.write_text(PRELUDE + part + (ROOT / "tests/c/bench_main.c").read_text(), encoding="latin-1")
    exe = folder / "bench"
    done = subprocess.run(["gcc", "-O1", "-Wall", "-Wno-unused-function", "-Werror", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])

    def run(*args):
        done = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True)
        assert done.returncode == 0, args
        return done.stdout
    return run


def test_the_pure_part_uses_no_os_call():
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- pure:"):code.index("/* ---- end of pure */")]
    for call in ("AllocMem", "PutStr", "ReadEClock", "Open(", "VPrintf", "printf"):
        assert call not in part


def test_rates_are_per_second_and_saturate(bench):
    assert bench("rate", 131072, 1000) == "131072000\n"
    assert bench("rate", 1, 0) == "1000000\n"  # no division by zero
    assert bench("rate", 4000000000, 1) == "4294967295\n"


def test_calibration_grows_the_work_to_the_target(bench):
    # 10 us per unit, target 1.5 s: 150000 units
    n, calls, took = map(int, bench("calibrate", 10, 0, 4, 10**9, 1_500_000).split())
    assert 140_000 <= n <= 160_000
    assert calls < 10
    assert took >= 750_000


def test_calibration_counts_fixed_cost(bench):
    # a disk run: 50 ms to open and close, 20 ms per 64 KB chunk
    n, _, _ = map(int, bench("calibrate", 20_000, 50_000, 4, 1024, 1_500_000).split())
    assert 70 <= n <= 76  # 50 ms + 72 * 20 ms is about 1.5 s


def test_calibration_stops_at_the_limit(bench):
    # 1 us per unit but at most 100: a short run, as much as allowed
    n, calls, _ = map(int, bench("calibrate", 1, 0, 4, 100, 1_500_000).split())
    assert n == 100 and calls <= 4


def test_a_failed_run_gives_no_calibration(bench):
    assert bench("calibrate", 10, 0, 4, 10**9, 1_500_000, 2).split()[0] == "0"


def test_a_very_fast_unit_does_not_overflow(bench):
    n, _, _ = map(int, bench("calibrate", 0, 0, 1000, 0x7FFFFFFF, 1_500_000).split())
    assert n == 0x7FFFFFFF


def test_statistics_median_and_spread(bench):
    assert bench("stats", 100, 90, 110) == "100 90 110 200\n"
    assert bench("stats", 4, 2, 8, 6) == "5 2 8 1200\n"
    assert bench("stats", 7) == "7 7 7 0\n"
    assert bench("stats") == "0 0 0 0\n"


@pytest.mark.parametrize("facts, load, bits", [
    # cpu caches cacr rtg depth ns aga
    ((68030, 1, "101", 0, 2, 70, 0), 4, 0),            # Workbench hires 4 colours: odd cycles only
    ((68000, 0, "0", 0, 4, 70, 0), 8, 4),              # hires 16 colours on OCS: every cycle
    ((68020, 1, "100", 0, 5, 140, 0), 5, 1 | 8),       # lores 32 colours, I-cache off
    ((68030, 1, "1", 0, 2, 70, 0), 4, 2),              # data cache off on a 68030
    ((68020, 1, "1", 0, 2, 70, 0), 4, 0),              # a 68020 has no data cache
    ((68040, 1, "80008101", 1, 8, 0, 1), 0, 0),        # a graphics card screen takes no Chip RAM time
    ((68030, 1, "101", 0, 8, 70, 1), 16, 4),           # AGA hires 256 colours: still heavy
    ((68030, 1, "101", 0, 4, 70, 1), 8, 0),            # AGA hires 16 colours: the wider fetch copes
    ((68060, 0, "0", 0, 3, 35, 0), 12, 4),             # productivity/super hires 8 colours
])
def test_warnings(bench, facts, load, bits):
    assert bench("warn", *facts) == f"{load} {bits}\n"


def test_result_line_format(bench):
    lines = bench("line", "chip_read").splitlines()
    assert lines[0].split("\t") == ["R", "chip_read", "B/s", "3500000", "3400000", "4294967295", "3",
                                    "131072", "1500"]
    assert lines[1] == "a b c00dff000"  # tabs and line ends in text become spaces


def test_the_integer_loop_is_deterministic(bench):
    first = bench("loop")
    assert first == bench("loop")
    a, b = map(int, first.split())
    assert a != 0 and b == (5 ^ 0x9E3779B9 ^ 7)


def test_keywords_are_followed_by_a_real_tab():
    """bl_str turns tabs into spaces (it carries free text), so a keyword's tab
    must come from bl_tab: with "BENCH\\t" the PC saw neither BENCH nor DONE."""
    import re
    code = SOURCE.read_text(encoding="latin-1")
    assert not re.search(r'bl_str\([^;]*\\t', code)
