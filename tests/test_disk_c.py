"""amigentd's pure disk helpers (DEVICES, RAWREAD, BLOCKSUM), built for the PC with gcc."""

import random
import shutil
import subprocess
import zlib
from pathlib import Path

import pytest

from amigent import disks

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    code = SOURCE.read_text(encoding="latin-1")
    part = code[code.index("/* ---- disk helpers (pure C"):code.index("/* ---- disk commands")]
    at = code.index("static ULONG crc_table[256];")  # shared with the file commands
    part = code[at:code.index("\n}\n", at) + 3] + part
    folder = tmp_path_factory.mktemp("diskharness")
    src = folder / "disk_harness.c"
    src.write_text((ROOT / "tests/c/disk_harness.c").read_text().replace("/*@@HELPERS@@*/", part),
                   encoding="latin-1")
    exe = folder / "disk_harness"
    done = subprocess.run(["gcc", "-O1", "-Wall", "-Wno-unused-function", "-o", str(exe), str(src)],
                          capture_output=True, text=True)
    if done.returncode:
        pytest.fail(done.stderr[-3000:])
    return exe


def run(exe, *args, data: bytes = b"") -> str:
    done = subprocess.run([str(exe), *args], input=data, capture_output=True)
    assert done.returncode == 0, (args, done.returncode)
    return done.stdout.decode().strip()


@pytest.mark.parametrize("size", [0, 1, 511, 512, 5552, 5553, 65536, 300_000])
def test_sum_is_crc32_then_adler32(harness, size):
    data = random.Random(size).randbytes(size)
    assert run(harness, "sum", data=data) == disks.group_sum(data)
    assert disks.group_sum(data) == f"{zlib.crc32(data):08x}{zlib.adler32(data):08x}"


def test_sum_of_ones_does_not_overflow(harness):
    data = b"\xff" * 200_000  # Adler's b grows fastest on 0xFF
    assert run(harness, "sum", data=data) == disks.group_sum(data)


@pytest.mark.parametrize("text,want", [
    ("0 200 scsi.device", "0 200 scsi.device"),
    ("00000001fffffe00 10000 2nd.scsi.device", "1fffffe00 10000 2nd.scsi.device"),
    ("FFFF 1 a", "ffff 1 a"),
    ("ffffffffffffffff 1 x", "ffffffffffffffff 1 x"),
])
def test_parse(harness, text, want):
    assert run(harness, "parse", text) == want


@pytest.mark.parametrize("text", ["", "0 200", "0 200 ", "x 200 scsi.device", "0  scsi.device",
                                  "10000000000000000 1 x", "0 1 " + "d" * 64, "0 1 a\tb"])
def test_parse_refuses(harness, text):
    assert run(harness, "parse", text) == "bad"


def test_pieces_obey_max_transfer(harness):
    assert run(harness, "piece", "0", "65536", "0x1fe00", "512") == "65536:1"
    assert run(harness, "piece", "0", "65536", "0xfe00", "512") == "65024:1 512:1"
    assert run(harness, "piece", "0", "4096", "100", "512") == " ".join(["512:1"] * 8)
    assert run(harness, "piece", "0", "2048", "0x7fffffff", "2048") == "2048:1"


def test_pieces_never_cross_four_gigabytes(harness):
    at = (1 << 32) - 1024
    assert run(harness, "piece", str(at), "4096", "0x10000", "512") == "1024:1 3072:3"
    assert run(harness, "piece", str(at), "4096", "0x10000", "512", "1") == "1024:1 3072:2"
    assert run(harness, "piece", str(1 << 33), "512", "0x10000", "512", "1") == "512:2"


@pytest.mark.parametrize("addr,n,mask,ok", [
    (0x00200000, 65536, 0xFFFFFFFE, 1),
    (0x08000000, 65536, 0x00FFFFFE, 0),   # 32-bit Fast RAM, 24-bit DMA
    (0x00FF0000, 0x20000, 0x00FFFFFE, 0),  # runs past 16 MB
    (0x00FF0000, 0x10000, 0x00FFFFFE, 1),
    (0x00200001, 512, 0xFFFFFFFE, 0),     # odd start, word alignment wanted
    (0x00200002, 512, 0xFFFFFFFC, 0),     # long alignment wanted
    (0x00200004, 512, 0xFFFFFFFC, 1),
])
def test_reachable(harness, addr, n, mask, ok):
    assert run(harness, "reach", hex(addr), str(n), hex(mask)) == str(ok)
