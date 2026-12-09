"""The prebuilt amigentd lets the left button go again.

vbcc 0.9 -O2 once merged hw_buttons' "PRA &= ~0x40" (press) with
"DDRA &= ~0x40" (release), ran the first always and dropped the second: a
left click through the mouse port stayed pressed for good. The source now reads
DDRA once and writes it once; this checks the machine code keeps it that way.
"""

import re

import pytest

from amigent.paths import AMIGA

DDRA = b"\x00\xbf\xe2\x01"


@pytest.mark.parametrize("name", ["amigentd", "amigentd.000", "amigentd.080"])
def test_ddra_is_read_once_and_written_whole(name):
    path = AMIGA / "bin" / name
    if not path.exists():
        pytest.skip(f"{name} is not built")
    code = path.read_bytes()
    reads = writes = 0
    for m in re.finditer(re.escape(DDRA), code):
        op = int.from_bytes(code[m.start() - 2:m.start()], "big")
        if op & 0xF1FF == 0x1039:    # move.b $bfe201,Dn
            reads += 1
        elif op & 0xFFF8 == 0x13C0:  # move.b Dn,$bfe201
            writes += 1
        else:                        # ori/andi/bset straight on DDRA: the merge is back
            pytest.fail(f"{name}: DDRA changed in place by opcode ${op:04X} at {m.start():#x}")
    assert reads == 1 and writes == 1
