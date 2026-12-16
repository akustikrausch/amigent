"""Write planar-bench.c: the chipset screen path of amigentd.c, timed step by step on the Amiga.

    python3 scripts/planar_bench.py out.c

Takes the functions as they are in amigentd.c and puts tests/native/amiga/planar-bench-main.c
behind them. Build it with build-amigentd (SOURCE out.c TO planar-bench CPU 68000) and run it in
a Shell; a WinUAE with cpu_speed=real tells what a real 68000 takes. Numbers are tenths of a ms.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from test_frames_c import cut  # noqa: E402

HEAD = """#include <exec/types.h>
#include <exec/memory.h>
#include <devices/timer.h>
#include <graphics/gfx.h>
#include <graphics/gfxbase.h>
#include <graphics/rastport.h>
#include <proto/exec.h>
#include <proto/dos.h>
#include <proto/graphics.h>
#include <proto/timer.h>
#include <string.h>
#define TILE 64
static void be16(UBYTE *p, UWORD v) { p[0] = v >> 8, p[1] = v; }
static UBYTE *pref, *pcur, *pvalid, *porder, *plo, *phi;
static LONG pw, ph, pbpr, pdepth, pcols, prows, pplane;
static BOOL frame_light;
#define PENC_LONGS ((8 * 8 * TILE + 8 * 8 * TILE / 128 + 16 + 256) / 4)
static ULONG penc_mem[2][PENC_LONGS], ptile_mem[8 * 8 * TILE / 4];
static ULONG pwork_mem[8 * 8 * TILE / 4], pold_mem[8 * 8 * TILE / 4];
#define penc(i) ((UBYTE *)penc_mem[i])
#define ptile ((UBYTE *)ptile_mem)
#define pwork ((UBYTE *)pwork_mem)
#define pold ((UBYTE *)pold_mem)
"""
PARTS = ["SEND", "DIFF", "KEPT", "PB_MIN", "SHIFT_MAX", "SHIFT_ROWS", "row_differs", "scan_changes", "copy_rows", "grab_tile", "packbits",
         "tile_bytes", "order_tiles", "xor_rows", "row_xor", "shifted_bytes", "shift_ok", "rows_match", "find_row", "find_dy",
         "xor_pack", "TIGHT", "quick_tile", "planar_tile"]


def main() -> None:
    code = (ROOT / "src/native/amiga/daemon/amigentd.c").read_text(encoding="latin-1")
    def both(start: str) -> str:
        """An assembler and a C version, from the comment above them to their #endif."""
        at = code.index(start)
        return code[at:code.index("#endif", at) + 7]

    special = {"row_differs": both("/* n longs side by side; -1 if all equal") + both("/* Goes on to the first row"),
               "copy_rows": both("/* th rows of two longs."),
               "xor_pack": both("/* The inner loop of xor_pack()")}
    main_c = (ROOT / "tests/native/amiga/planar-bench-main.c").read_text()
    parts = [special.get(name, "") + cut(code, name) for name in PARTS]
    Path(sys.argv[1]).write_text(HEAD + "\n\n".join(parts) + "\n" + main_c, encoding="latin-1")


if __name__ == "__main__":
    main()
