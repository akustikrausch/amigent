"""A synthetic Amiga hard disk for the tests: an RDB, PART blocks and a real FFS partition.

The FFS partition has a boot block, a root block in the middle with a valid
bitmap, and "files" that are runs of used blocks with data. Nothing here is a
complete file system; it is what amigentd's map and the image's free-block
skipping read.
"""

from __future__ import annotations

import struct

SECTOR = 512
HEADS, TRACK = 1, 32  # one cylinder = 32 blocks = 16 KB
CYL = HEADS * TRACK * SECTOR
FFS = 0x444F5301


def _fix(block: bytearray, at: int, count: int | None = None) -> None:
    """Set the long at index at so the first count longs add up to 0."""
    n = count if count is not None else len(block) // 4
    struct.pack_into(">I", block, at * 4, 0)
    total = sum(struct.unpack_from(f">{n}I", block, 0)) & 0xFFFFFFFF
    struct.pack_into(">I", block, at * 4, (-total) & 0xFFFFFFFF)


def env(low: int, high: int, dostype: int = FFS, bootpri: int = 0, maxtransfer: int = 0xFE00,
        mask: int = 0x7FFFFFFE, buffers: int = 30) -> list[int]:
    return [16, 128, 0, HEADS, 1, TRACK, 2, 0, 0, low, high, buffers, 1, maxtransfer, mask,
            bootpri & 0xFFFFFFFF, dostype]


class Disk:
    def __init__(self, cylinders: int = 256):
        self.cylinders = cylinders
        self.data = bytearray(cylinders * CYL)
        self.parts: list[tuple[str, list[int], int]] = []

    @property
    def blocks(self) -> int:
        return len(self.data) // SECTOR

    def write_rdb(self, bad_checksum: bool = False) -> None:
        rdb = bytearray(SECTOR)
        struct.pack_into(">4sIIIII", rdb, 0, b"RDSK", 64, 0, 7, SECTOR, 0)
        struct.pack_into(">IIII", rdb, 24, 0xFFFFFFFF, 1 if self.parts else 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)
        for i in range(10, 16):
            struct.pack_into(">I", rdb, i * 4, 0xFFFFFFFF)
        struct.pack_into(">III", rdb, 64, self.cylinders, TRACK, HEADS)
        struct.pack_into(">IIIII", rdb, 128, 0, 2 * TRACK * HEADS - 1, 2, self.cylinders - 1, TRACK * HEADS)
        rdb[160:168] = b"AMIGENT "
        rdb[168:184] = b"TEST DISK       "
        _fix(rdb, 2, 64)
        if bad_checksum:
            rdb[200] ^= 1
        self.data[0:SECTOR] = rdb
        for k, (name, e, flags) in enumerate(self.parts):
            part = bytearray(SECTOR)
            nxt = k + 2 if k + 1 < len(self.parts) else 0xFFFFFFFF
            struct.pack_into(">4sIIIII", part, 0, b"PART", 64, 0, 7, nxt, flags)
            raw = name.encode()
            part[36] = len(raw)
            part[37:37 + len(raw)] = raw
            struct.pack_into(f">{len(e)}I", part, 128, *e)
            _fix(part, 2, 64)
            self.data[(k + 1) * SECTOR:(k + 2) * SECTOR] = part

    def add_partition(self, name: str, low: int, high: int, flags: int = 1, **kw) -> "Ffs":
        e = env(low, high, **kw)
        self.parts.append((name, e, flags))
        self.write_rdb()
        return Ffs(self, low * CYL, (high - low + 1) * CYL, e[-1])

    def dos_line(self, name: str, low: int, high: int, device: str = "scsi.device", unit: int = 0,
                 started: int = 1, **kw) -> str:
        e = env(low, high, **kw)
        return f"P\t{name}\t{device}\t{unit}\t00000000\t{started}\t" + " ".join(f"{v:08x}" for v in e)


class Ffs:
    """An FFS partition inside a Disk: boot block, root block, one bitmap block."""

    def __init__(self, disk: Disk, offset: int, length: int, dostype: int = FFS):
        self.disk, self.offset, self.length = disk, offset, length
        self.count = length // SECTOR
        self.reserved = 2
        self.root = (self.count - 1 + self.reserved) // 2
        per = (SECTOR // 4 - 1) * 32
        self.maps = [self.root + 1 + k for k in range(-(-(self.count - self.reserved) // per))]
        self.bitmap_block = self.maps[0]
        self.used = {self.root, *self.maps}
        self.disk.data[offset:offset + 4] = dostype.to_bytes(4, "big")
        self._write_root()
        self._write_bitmap()

    def block(self, n: int) -> slice:
        a = self.offset + n * SECTOR
        return slice(a, a + SECTOR)

    def _write_root(self, valid: bool = True) -> None:
        r = bytearray(SECTOR)
        n = SECTOR // 4
        struct.pack_into(">I", r, 0, 2)
        struct.pack_into(">I", r, 12, 72)
        struct.pack_into(">I", r, (n - 50) * 4, 0xFFFFFFFF if valid else 0)
        for k, page in enumerate(self.maps):
            struct.pack_into(">I", r, (n - 49 + k) * 4, page)
        struct.pack_into(">I", r, (n - 1) * 4, 1)
        _fix(r, 5)
        self.disk.data[self.block(self.root)] = r

    def invalidate(self) -> None:
        self._write_root(valid=False)

    def _write_bitmap(self) -> None:
        per = SECTOR // 4 - 1
        words = [0] * (per * len(self.maps))
        for b in range(self.reserved, self.count):
            if b not in self.used:
                i = b - self.reserved
                words[i // 32] |= 1 << (i % 32)
        for k, page in enumerate(self.maps):
            m = bytearray(SECTOR)
            struct.pack_into(f">{per}I", m, 4, *words[k * per:(k + 1) * per])
            _fix(m, 0)
            self.disk.data[self.block(page)] = m

    def write_file(self, first: int, data: bytes) -> None:
        """data into blocks from first on, marked used."""
        n = -(-len(data) // SECTOR)
        for k in range(n):
            self.used.add(first + k)
            piece = data[k * SECTOR:(k + 1) * SECTOR].ljust(SECTOR, b"\0")
            self.disk.data[self.block(first + k)] = piece
        self._write_bitmap()

    def free(self, first: int, n: int) -> None:
        for k in range(n):
            self.used.discard(first + k)
        self._write_bitmap()


def standard(fill: int = 40) -> tuple[Disk, Ffs]:
    """4 MB disk: RDB, DH0 on cylinders 2-255 (FFS) with a few files."""
    disk = Disk(256)
    ffs = disk.add_partition("DH0", 2, 255)
    for k in range(fill):
        ffs.write_file(10 + k * 50, bytes([k + 1]) * 3000)
    return disk, ffs
