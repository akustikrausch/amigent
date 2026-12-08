"""amigentd's SHA-256 and HMAC, built for the PC with gcc, against Python's:
the hash that lets an Amiga that moved answer only those who know its key."""

import hashlib
import hmac
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_frames_c import cut

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"
PRELUDE = """#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef int32_t LONG;
typedef uint32_t ULONG;
typedef uint8_t UBYTE;
"""


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    struct = re.search(r"^struct sha \{.*?^\};", code, re.M | re.S).group(0)
    parts = [cut(code, n) for n in ("SHA_ROR", "sha_k", "sha_block", "sha_init", "sha_add", "sha_end",
                                    "hmac_pads", "hmac")]
    folder = tmp_path_factory.mktemp("hmac")
    src = folder / "hmac.c"
    src.write_text(PRELUDE + struct + "\n" + "\n\n".join(parts) + "\n" +
                   (ROOT / "tests/c/hmac_main.c").read_text(), encoding="latin-1")
    out = folder / "hmac"
    done = subprocess.run(["gcc", "-O1", "-w", "-o", str(out), str(src)], capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return out


def run(exe, key: bytes, msg: bytes) -> tuple[bytes, bytes]:
    done = subprocess.run([str(exe)], input=bytes([len(key)]) + key + msg, capture_output=True)
    assert done.returncode == 0
    return done.stdout[:32], done.stdout[32:]


def test_matches_python_for_every_length_around_the_block_edges(exe):
    rnd = random.Random(1)
    for n in list(range(0, 130)) + [200, 1000, 4097]:
        msg = bytes(rnd.getrandbits(8) for _ in range(n))
        for key in (b"", b"k", bytes(rnd.getrandbits(8) for _ in range(32)), b"x" * 64):
            mac, digest = run(exe, key, msg)
            assert digest == hashlib.sha256(msg).digest(), n
            assert mac == hmac.new(key, msg, hashlib.sha256).digest(), (n, len(key))
