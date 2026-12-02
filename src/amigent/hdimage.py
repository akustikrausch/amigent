"""Hard disk and floppy images read on the PC: RDB, MBR, partitions, OFS, FFS, PFS3. Read only.

An image is a file of raw blocks: a whole disk with its Rigid Disk Block (an
.hdf as WinUAE and Amigent's backups make them), one partition alone, or a
floppy (.adf, gzipped .adz). The RDB sits in one of the first 16 blocks and
chains PART blocks; each partition's DosEnvec says where it starts (LowCyl),
how big its blocks are and how many it reserves. OFS and FFS, with or without
international mode and directory caches, share one layout: a root block in the
middle, directories as hash tables with chains, file headers with data block
lists and extension blocks. All offsets in a header count from its end, so the
same code reads 512-byte blocks and larger ones.

A manifest next to the image (image + ".json", format "amigent-disk-image/1")
is used when present: its partition table names the partitions and where they
are in the file. Plain .hdf and .adf files work without one.

PFS3 is read too (see Pfs3Volume). SFS and long file names (DOS\\6, DOS\\7) are
recognised and named, not read yet.
Nothing here writes to the image.
"""

from __future__ import annotations

import fnmatch
import gzip
import io
import json
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

T_HEADER, T_DATA, T_LIST = 2, 8, 16
ST_ROOT, ST_USERDIR, ST_SOFTLINK, ST_LINKDIR = 1, 2, 3, 4
ST_FILE, ST_LINKFILE = -3, -4
RDB_LIMIT = 16  # the RDB is in one of the first 16 blocks
FLOPPY = (1760 * 512, 3520 * 512)
MANIFEST_FORMAT = "amigent-disk-image/1"

FS_NAMES = {0: "OFS", 1: "FFS", 2: "OFS-INTL", 3: "FFS-INTL", 4: "OFS-DC", 5: "FFS-DC",
            6: "OFS-LNFS", 7: "FFS-LNFS"}


class ImageError(ValueError):
    pass


def fs_name(dostype: int) -> str:
    """0x444F5303 -> 'FFS-INTL'; PFS3, SFS and others by their tag."""
    tag = dostype.to_bytes(4, "big")
    if tag[:3] == b"DOS" and tag[3] in FS_NAMES:
        return FS_NAMES[tag[3]]
    if tag[:3] in (b"PFS", b"PDS"):
        return "PFS3" if tag[3] >= 2 else "PFS"
    if tag[:3] == b"SFS":
        return "SFS"
    if tag[:3] == b"FAT" or tag[:2] == b"MS":
        return "FAT"
    text = "".join(chr(c) if 32 < c < 127 else f"\\{c}" for c in tag)
    return text


PFS_TAGS = (b"PFS", b"PDS", b"AFS")


def readable(dostype: int) -> bool:
    """OFS and FFS (DOS\\0 to DOS\\5) and PFS3 are read."""
    tag = dostype.to_bytes(4, "big")
    return (tag[:3] == b"DOS" and tag[3] <= 5) or tag[:3] in PFS_TAGS


def amiga_date(days: int, minutes: int, ticks: int) -> str:
    """A DateStamp as amigentd writes it: 'YYYY-MM-DD HH:MM:SS'."""
    import datetime
    try:
        day = datetime.date(1978, 1, 1) + datetime.timedelta(days=max(0, days))
    except OverflowError:
        day = datetime.date(1978, 1, 1)
    minutes = max(0, minutes) % 1440
    return (f"{day.isoformat()} {minutes // 60:02d}:{minutes % 60:02d}:"
            f"{max(0, ticks) // 50 % 60:02d}")


def flags(protection: int) -> str:
    """Protection bits as 'hsparwed', '-' where not set (RWED are active low on disk)."""
    bits = protection ^ 0x0F
    return "".join(c if bits & (128 >> i) else "-" for i, c in enumerate("hsparwed"))


def _bstr(raw: bytes, at: int, most: int) -> str:
    n = min(raw[at], most)
    return raw[at + 1:at + 1 + n].decode("iso-8859-1")


def _sum(raw: bytes) -> int:
    return sum(struct.unpack(f">{len(raw) // 4}I", raw)) & 0xFFFFFFFF


@dataclass
class Partition:
    name: str
    dostype: int
    offset: int  # bytes into the image file
    length: int
    block_size: int = 512  # file system block
    reserved: int = 2
    bootpri: int = 0
    source: str = ""  # rdb, mbr, manifest, floppy, single
    mount: bool = True
    sector: int = 512  # the device's block, which PFS3 counts in

    @property
    def fs(self) -> str:
        return fs_name(self.dostype)

    def describe(self) -> str:
        mb = self.length / 1048576
        size = f"{mb:.1f} MB" if mb >= 1 else f"{self.length // 1024} KB"
        extra = "" if self.mount else ", not mounted at boot"
        return f"{self.name}: {self.fs} ({self.dostype:08X}), {size}, {self.block_size}-byte blocks{extra}"


class Source:
    """Bytes of an image file, read where asked; a gzipped one is unpacked into memory."""

    def __init__(self, path: str | Path | bytes):
        if isinstance(path, (bytes, bytearray)):
            data = bytes(path)
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            self._f = io.BytesIO(data)
            self.size = len(data)
            return
        p = Path(path)
        with open(p, "rb") as f:
            magic = f.read(2)
        if magic == b"\x1f\x8b":
            with gzip.open(p, "rb") as f:
                data = f.read()
            self._f = io.BytesIO(data)
            self.size = len(data)
        else:
            self._f = open(p, "rb")  # noqa: SIM115 - closed with the Image
            self.size = p.stat().st_size

    def read(self, offset: int, n: int) -> bytes:
        if offset < 0 or offset + n > self.size:
            raise ImageError(f"bytes {offset}..{offset + n} are outside the image ({self.size} bytes)")
        self._f.seek(offset)
        data = self._f.read(n)
        if len(data) != n:
            raise ImageError(f"short read at byte {offset}")
        return data

    def close(self) -> None:
        self._f.close()


def load_manifest(path: str | Path) -> dict | None:
    """The manifest next to an image (image + '.json'), or None."""
    p = Path(str(path) + ".json")
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ImageError(f"{p.name} is not a readable manifest: {e}") from e
    if not isinstance(data, dict) or data.get("format") != MANIFEST_FORMAT:
        return None
    return data


def _manifest_partitions(manifest: dict, size: int) -> list[Partition]:
    out = []
    for p in manifest.get("partitions") or []:
        at = p.get("image_offset")
        if at is None or not isinstance(p.get("length"), int):
            continue
        length = min(int(p["length"]), max(0, size - int(at)))
        dostype = p.get("dostype")
        if isinstance(dostype, str):
            dostype = int(dostype, 16)
        out.append(Partition(str(p.get("name") or f"P{len(out)}"), int(dostype or 0), int(at), length,
                             int(p.get("block_size") or 512), int(p.get("reserved") or 2), int(p.get("bootpri") or 0), "manifest",
                             True, int(manifest.get("block_size") or 512)))
    return out


def rdb_partitions(src: Source, base: int = 0, end: int | None = None,
                   prefix: str = "") -> list[Partition] | None:
    """The partitions an RDB lists, None when there is no RDB.

    base is where the disk starts in the image: 0, or an MBR partition holding an
    Amiga disk (type 0x76, as a PiStorm's SD card has them)."""
    end = src.size if end is None else min(end, src.size)
    for blk in range(RDB_LIMIT):
        if base + (blk + 1) * 512 > end:
            return None
        raw = src.read(base + blk * 512, 512)
        if raw[:4] == b"RDSK":
            break
    else:
        return None
    rdsk = struct.unpack(">128l", raw)
    bb = rdsk[4] if rdsk[4] in (256, 512, 1024, 2048, 4096) else 512
    out: list[Partition] = []
    part, hops = rdsk[7], 0
    while part not in (-1, 0) and hops < 128:
        hops += 1
        if base + (part + 1) * bb > end:
            raise ImageError(f"the RDB points at block {part}, outside the image")
        raw = src.read(base + part * bb, bb)
        if raw[:4] != b"PART":
            raise ImageError(f"block {part} should be a partition (PART) block")
        longs = struct.unpack(f">{bb // 4}l", raw)
        name = prefix + (_bstr(raw, 36, 31) or f"P{len(out)}")
        env = longs[32:32 + 17]
        table = env[0]
        sector = (env[1] or 128) * 4
        surfaces, per_block, per_track = env[3], max(1, env[4]), env[5]
        reserved, low, high = env[6], env[9], env[10]
        dostype = (env[16] & 0xFFFFFFFF) if table >= 16 else 0x444F5300
        bootpri = env[15] if table >= 15 else 0
        cyl = surfaces * per_track * sector
        out.append(Partition(name, dostype, base + low * cyl, (high - low + 1) * cyl, sector * per_block,
                             reserved, bootpri, "rdb", not (longs[5] & 2), sector))
        part = longs[4]
    return out


MBR_AMIGA = 0x76  # an MBR partition that holds an Amiga disk with its own RDB


def mbr_partitions(src: Source) -> list[Partition]:
    """Amiga disks inside MBR partitions (a PiStorm SD card); [] without any."""
    head = src.read(0, 512)
    if head[510:512] != b"\x55\xaa":
        return []
    out: list[Partition] = []
    disks = [struct.unpack_from("<II", head, 446 + 16 * i + 8) for i in range(4)
             if head[446 + 16 * i + 4] == MBR_AMIGA]
    for n, (lba, count) in enumerate(disks):
        found = rdb_partitions(src, lba * 512, (lba + count) * 512,
                               f"mbr{n + 1}/" if len(disks) > 1 else "")
        for p in found or []:
            p.source = "mbr"
        out += found or []
    return out


def find_partitions(src: Source, name: str = "", manifest: dict | None = None) -> list[Partition]:
    """Partitions of an image: from its manifest, its RDB, or the image as one volume."""
    if manifest:
        found = _manifest_partitions(manifest, src.size)
        if found:
            return found
    found = rdb_partitions(src)
    if found is not None:
        return found
    found = mbr_partitions(src)
    if found:
        return found
    if src.size < 1024:
        raise ImageError("too small for a disk image")
    head = src.read(0, 4)
    dostype = struct.unpack(">I", head)[0]
    if head[:3] not in (b"DOS", b"PFS", b"PDS", b"SFS"):
        if src.size in FLOPPY:
            raise ImageError("not an AmigaDOS disk (custom format, as many games use)")
        raise ImageError("neither an RDB nor a known file system at the start of the image")
    if src.size in FLOPPY:
        return [Partition(name or "DF0", dostype, 0, src.size, 512, 2, 0, "floppy")]
    return [Partition(name or "DH0", dostype, 0, src.size, 512, 2, 0, "single")]


@dataclass
class Entry:
    path: str
    kind: str  # file, dir, softlink
    size: int
    protection: int
    date: str
    comment: str = ""
    block: int = 0
    target: str = ""  # a soft link's target
    data_block: int = field(default=0, repr=False)  # the header holding a hard link's data

    def line(self) -> str:
        what = "DIR " if self.kind == "dir" else "LINK" if self.kind == "softlink" else "    "
        size = "" if self.kind != "file" else str(self.size)
        tail = f"  -> {self.target}" if self.target else ""
        note = f"  ; {self.comment}" if self.comment else ""
        return f"{what} {size:>9} {flags(self.protection)} {self.date}  {self.path}{tail}{note}"


class Volume:
    """One OFS or FFS partition of an image."""

    def __init__(self, src: Source, part: Partition):
        self.src, self.part = src, part
        if not readable(part.dostype) and part.fs in ("PFS3", "PFS", "SFS"):
            raise ImageError(f"{part.name}: {part.fs} is not read yet; OFS and FFS partitions are")
        head = src.read(part.offset, 4)
        if head[:3] == b"DOS":
            dostype = struct.unpack(">I", head)[0]
        elif head == b"\0\0\0\0" and part.length and readable(part.dostype):
            raise ImageError(f"{part.name}: the partition is not formatted (empty boot block)")
        else:
            dostype = part.dostype
        if head[:3] in (b"PFS", b"PDS", b"SFS"):
            raise ImageError(f"{part.name}: {fs_name(struct.unpack('>I', head)[0])} is not read yet; "
                             "OFS and FFS partitions are")
        if not readable(dostype):
            if dostype >> 8 == 0x444F53:
                raise ImageError(f"{part.name}: {fs_name(dostype)} (long file names) is not read yet")
            raise ImageError(f"{part.name}: {fs_name(dostype)} is not an OFS or FFS partition")
        self.dostype = dostype
        self.ffs = bool(dostype & 1)
        sizes = [part.block_size] + [s for s in (512, 1024, 2048, 4096, 8192) if s != part.block_size]
        if part.source in ("rdb", "mbr", "manifest"):
            sizes = sizes[:1]
        for bs in sizes:
            self.bs = bs
            self.n = bs // 4
            self.blocks = part.length // bs
            self.ht = self.n - 56
            self.root = (part.reserved + self.blocks - 1) // 2
            if self.blocks > self.root >= 2 and self._is_root(self.root):
                break
        else:
            raise ImageError(f"{part.name}: no root block where OFS/FFS keeps it")

    def _is_root(self, n: int) -> bool:
        longs = self.longs(n)
        return longs[0] == T_HEADER and longs[-1] == ST_ROOT

    def raw(self, n: int) -> bytes:
        if not 0 <= n < self.blocks:
            raise ImageError(f"block {n} is outside {self.part.name}")
        return self.src.read(self.part.offset + n * self.bs, self.bs)

    def longs(self, n: int) -> tuple:
        return struct.unpack(f">{self.n}l", self.raw(n))

    @property
    def label(self) -> str:
        return _bstr(self.raw(self.root), self.bs - 80, 30)

    def _entry(self, n: int, prefix: str) -> Entry | None:
        raw = self.raw(n)
        longs = struct.unpack(f">{self.n}l", raw)
        N, bs = self.n, self.bs
        if longs[0] != T_HEADER:
            raise ImageError(f"block {n} should be an entry header")
        name = _bstr(raw, bs - 80, 30)
        if not name or "/" in name or ":" in name:
            return None
        sec = longs[N - 1]
        e = Entry(prefix + name, "", 0, longs[N - 48] & 0xFFFFFFFF,
                  amiga_date(longs[N - 23], longs[N - 22], longs[N - 21]), _bstr(raw, bs - 184, 79), n)
        if sec in (ST_USERDIR, ST_LINKDIR):
            e.kind = "dir"
            if sec == ST_LINKDIR:
                e.data_block = longs[N - 11]
        elif sec == ST_FILE:
            e.kind, e.size = "file", longs[N - 47] & 0xFFFFFFFF
        elif sec == ST_LINKFILE:
            real = longs[N - 11]
            rl = self.longs(real)
            e.kind, e.size, e.data_block = "file", rl[N - 47] & 0xFFFFFFFF, real
        elif sec == ST_SOFTLINK:
            e.kind = "softlink"
            e.target = raw[24:bs - 200].split(b"\0", 1)[0].decode("iso-8859-1")
        else:
            return None
        return e

    def children(self, dir_block: int) -> list[int]:
        out, seen = [], set()
        for key in self.longs(dir_block)[6:6 + self.ht]:
            while key and key not in seen:
                if len(seen) > self.blocks:
                    raise ImageError("a hash chain does not end")
                seen.add(key)
                out.append(key)
                key = self.longs(key)[self.n - 4]
        return out

    def walk(self, folder: str = "", recursive: bool = True) -> list[Entry]:
        """Entries below folder ('' for the root), paths relative to it, sorted."""
        start = self.lookup(folder) if folder else None
        if start is not None and start.kind != "dir":
            raise ImageError(f"{folder} is not a folder")
        top = start.block if start else self.root
        out: list[Entry] = []
        todo, seen = [(top, "")], {top}
        while todo:
            block, prefix = todo.pop()
            for key in self.children(block):
                e = self._entry(key, prefix)
                if e is None:
                    continue
                out.append(e)
                if e.kind == "dir" and recursive and not e.data_block and key not in seen:
                    seen.add(key)
                    todo.append((key, e.path + "/"))
        return sorted(out, key=lambda e: e.path.lower())

    def lookup(self, path: str) -> Entry:
        """An entry by its path (AmigaDOS: case does not matter)."""
        path = path.split(":", 1)[-1].strip("/")
        block, prefix, found = self.root, "", None
        for part in [p for p in path.split("/") if p]:
            if found is not None and found.kind != "dir":
                raise ImageError(f"{found.path} is not a folder")
            for key in self.children(block):
                e = self._entry(key, prefix)
                if e and e.path.rsplit("/", 1)[-1].lower() == part.lower():
                    found = e
                    break
            else:
                raise ImageError(f"{prefix}{part} is not in {self.part.name}")
            if found.kind == "dir":
                block = found.data_block or found.block
            prefix = found.path + "/"
        if found is None:
            raise ImageError("which file? give a path inside the partition")
        return found

    def read(self, entry: Entry) -> bytes:
        if entry.kind != "file":
            raise ImageError(f"{entry.path} is not a file")
        header = entry.data_block or entry.block
        N = self.n
        size = self.longs(header)[N - 47] & 0xFFFFFFFF
        keys: list[int] = []
        ext, hops = header, 0
        while ext:
            longs = self.longs(ext)
            count = min(max(longs[2], 0), self.ht)
            keys += [longs[N - 51 - i] for i in range(count)]
            ext = longs[N - 2]
            hops += 1
            if hops > self.blocks:
                raise ImageError("extension blocks run in a circle")
        data = bytearray()
        for key in keys:
            raw = self.raw(key)
            if self.ffs:
                data += raw
            else:
                longs = struct.unpack(">6l", raw[:24])
                if longs[0] != T_DATA:
                    if len(keys) == (size + self.bs - 1) // self.bs:
                        data += raw  # OFS disk with a file written FFS style
                        continue
                    raise ImageError(f"block {key} is not a data block")
                data += raw[24:24 + max(0, min(longs[3], self.bs - 24))]
            if len(data) >= size:
                break
        if len(data) < size:
            raise ImageError(f"{entry.path} is shorter than its size says")
        return bytes(data[:size])


# ---- PFS3 ---------------------------------------------------------------------
#
# Written from the published description of the PFS3 layout. Block numbers count
# device sectors from the partition's start. The root block is sector 2; it and
# every other "reserved" block (anode, index, directory blocks) is reserved_blksize
# bytes long. Files and directories are anode chains: (clustersize, blocknr, next).
# Anodes sit in anode blocks ('AB'), found through index blocks ('IB'), which the
# root block lists itself or, in super mode, through super blocks ('SB') named in
# the root block extension ('EX'). Directory blocks ('DB') hold packed entries.

PFS_ROOT = 2
PFS_ROOTDIR = 5  # the root directory's anode
MODE_SPLITTED_ANODES, MODE_DIR_EXTENSION, MODE_EXTENSION = 0x2, 0x4, 0x20
MODE_SUPERINDEX, MODE_LARGEFILE = 0x80, 0x800
ST_ROLLOVER = -16


class Pfs3Volume:
    """One PFS3 partition of an image, read only."""

    def __init__(self, src: Source, part: Partition):
        self.src, self.part = src, part
        self.sector = part.sector or 512
        self._blocks: dict[tuple, bytes] = {}
        root = self._read(PFS_ROOT * self.sector, 512)
        if root[:3] not in PFS_TAGS and root[:4] != b"muPF":
            raise ImageError(f"{part.name}: no PFS3 root block in sector {PFS_ROOT}")
        (self.options,) = struct.unpack_from(">I", root, 4)
        self.rbs = struct.unpack_from(">H", root, 64)[0] or 1024
        if self.rbs % 512 or not 512 <= self.rbs <= 32768:
            raise ImageError(f"{part.name}: PFS3 reserved blocks of {self.rbs} bytes make no sense")
        root = self._read(PFS_ROOT * self.sector, self.rbs)
        self.root = root
        self.label = _bstr(root, 20, 31)
        self.split = bool(self.options & MODE_SPLITTED_ANODES)
        self.extension_mode = bool(self.options & MODE_DIR_EXTENSION)
        self.super = bool(self.options & MODE_SUPERINDEX)
        self.anodes_per_block = (self.rbs - 16) // 12
        self.index_per_block = (self.rbs - 12) // 4
        self.ext = None
        ext_block = struct.unpack_from(">I", root, 88)[0]
        if self.options & MODE_EXTENSION and ext_block:
            self.ext = self.reserved(ext_block, b"EX")
        if self.super and self.ext is None:
            raise ImageError(f"{part.name}: PFS3 in super index mode without its root block extension")

    def _read(self, at: int, n: int) -> bytes:
        if at < 0 or at + n > self.part.length:
            raise ImageError(f"byte {at} is outside {self.part.name}")
        return self.src.read(self.part.offset + at, n)

    def reserved(self, blk: int, kind: bytes) -> bytes:
        raw = self._read(blk * self.sector, self.rbs)
        if raw[:2] != kind:
            raise ImageError(f"{self.part.name}: sector {blk} should be a PFS3 {kind.decode()} block")
        return raw

    def _cached(self, blk: int, kind: bytes) -> bytes:
        key = (blk, kind)
        if key not in self._blocks:
            if len(self._blocks) > 4096:
                self._blocks.clear()
            self._blocks[key] = self.reserved(blk, kind)
        return self._blocks[key]

    def _index(self, seq: int) -> bytes:
        if self.super:
            sseq, soff = divmod(seq, self.index_per_block)
            if sseq >= 16:
                raise ImageError("anode index beyond the super blocks")
            sblk = struct.unpack_from(">I", self.ext, 64 + 4 * sseq)[0]
            blk = struct.unpack_from(">I", self._cached(sblk, b"SB"), 12 + 4 * soff)[0]
        else:
            if seq >= 99:
                raise ImageError("anode index beyond the root block")
            blk = struct.unpack_from(">I", self.root, 116 + 4 * seq)[0]
        if not blk:
            raise ImageError("an anode index that is not there")
        return self._cached(blk, b"IB")

    def anode(self, nr: int) -> tuple[int, int, int]:
        """(clustersize, blocknr, next) of anode nr."""
        if self.split:
            seq, off = nr >> 16, nr & 0xFFFF
        else:
            seq, off = divmod(nr, self.anodes_per_block)
        if off >= self.anodes_per_block:
            raise ImageError(f"anode {nr:#x} does not fit its block")
        iseq, ioff = divmod(seq, self.index_per_block)
        blk = struct.unpack_from(">I", self._index(iseq), 12 + 4 * ioff)[0]
        if not blk:
            raise ImageError(f"anode {nr:#x} is in no anode block")
        return struct.unpack_from(">III", self._cached(blk, b"AB"), 16 + 12 * off)

    def chain(self, nr: int) -> list[tuple[int, int]]:
        """(blocknr, clustersize) of every anode in a chain."""
        out, seen = [], set()
        while nr:
            if nr in seen:
                raise ImageError("an anode chain runs in a circle")
            seen.add(nr)
            size, blk, nr = self.anode(nr)
            out.append((blk, size))
        return out

    def _entries(self, anode: int, prefix: str) -> list[Entry]:
        out = []
        step = self.rbs // self.sector
        for blk, count in self.chain(anode):
            for k in range(max(1, count)):
                raw = self.reserved(blk + k * step, b"DB")
                at = 20
                while at + 18 <= len(raw):
                    size = raw[at]
                    if size == 0:
                        break
                    e = self._entry(raw[at:at + size], prefix)
                    if e:
                        out.append(e)
                    at += size
        return out

    def _extra(self, ent: bytes, used: int) -> list[int]:
        """The extra fields as 11 words (link, uid, gid, prot, virtualsize, rollpointer, fsizex)."""
        words = [0] * 11
        if not self.extension_mode or len(ent) < used + 2:
            return words
        end = len(ent)
        (flags_,) = struct.unpack_from(">H", ent, end - 2)
        end -= 2
        for i in range(11):
            if flags_ >> i & 1:
                end -= 2
                if end < used:
                    return [0] * 11
                (words[i],) = struct.unpack_from(">H", ent, end)
        return words

    def _entry(self, ent: bytes, prefix: str) -> Entry | None:
        kind = struct.unpack_from(">b", ent, 1)[0]
        anode, fsize, day, minute, tick = struct.unpack_from(">IIHHH", ent, 2)
        prot, nlen = ent[16], ent[17]
        name = ent[18:18 + nlen].decode("iso-8859-1")
        clen = ent[18 + nlen] if 18 + nlen < len(ent) else 0
        comment = ent[19 + nlen:19 + nlen + clen].decode("iso-8859-1")
        used = 19 + nlen + clen
        x = self._extra(ent, used + (used & 1))
        prot |= ((x[4] << 16 | x[5]) & 0xFFFFFF00)
        if self.options & MODE_LARGEFILE:
            fsize |= x[10] << 32
        if not name or "/" in name or ":" in name:
            return None
        e = Entry(prefix + name, "", 0, prot, amiga_date(day, minute, tick), comment, anode)
        if kind in (ST_USERDIR, ST_LINKDIR):
            e.kind = "dir"
            if kind == ST_LINKDIR:
                e.kind, e.target = "hardlink", "(a hard link to a folder)"
        elif kind in (ST_FILE, ST_ROLLOVER):
            e.kind, e.size = "file", fsize
        elif kind == ST_LINKFILE:
            e.kind, e.target = "hardlink", "(a hard link)"
        elif kind == ST_SOFTLINK:
            e.kind = "softlink"
            try:
                e.target = self._data(anode, fsize).split(b"\0", 1)[0].decode("iso-8859-1")
            except ImageError:
                e.target = "?"
        else:
            return None
        return e

    def _data(self, anode: int, size: int) -> bytes:
        data = bytearray()
        for blk, count in self.chain(anode):
            if len(data) >= size:
                break
            data += self._read(blk * self.sector, min(count * self.sector,
                                                     ((size - len(data)) + self.sector - 1)
                                                     // self.sector * self.sector))
        if len(data) < size:
            raise ImageError("a file is shorter than its size says")
        return bytes(data[:size])

    def walk(self, folder: str = "", recursive: bool = True) -> list[Entry]:
        top = PFS_ROOTDIR
        if folder:
            start = self.lookup(folder)
            if start.kind != "dir":
                raise ImageError(f"{folder} is not a folder")
            top = start.block
        out: list[Entry] = []
        todo, seen = [(top, "")], {top}
        while todo:
            anode, prefix = todo.pop()
            for e in self._entries(anode, prefix):
                out.append(e)
                if e.kind == "dir" and recursive and e.block not in seen:
                    seen.add(e.block)
                    todo.append((e.block, e.path + "/"))
        return sorted(out, key=lambda e: e.path.lower())

    def lookup(self, path: str) -> Entry:
        path = path.split(":", 1)[-1].strip("/")
        anode, prefix, found = PFS_ROOTDIR, "", None
        for part in [p for p in path.split("/") if p]:
            if found is not None and found.kind != "dir":
                raise ImageError(f"{found.path} is not a folder")
            for e in self._entries(anode, prefix):
                if e.path.rsplit("/", 1)[-1].lower() == part.lower():
                    found = e
                    break
            else:
                raise ImageError(f"{prefix}{part} is not in {self.part.name}")
            anode, prefix = found.block, found.path + "/"
        if found is None:
            raise ImageError("which file? give a path inside the partition")
        return found

    def read(self, entry: Entry) -> bytes:
        if entry.kind != "file":
            raise ImageError(f"{entry.path} is not a file")
        return self._data(entry.block, entry.size)


def open_volume(src: Source, part: Partition) -> "Volume | Pfs3Volume":
    """The partition's file system: OFS/FFS or PFS3; others are refused by name."""
    head = src.read(part.offset, 4) if part.length >= 4 else b""
    if head[:3] in PFS_TAGS or head == b"muPF" or (
            part.dostype.to_bytes(4, "big")[:3] in PFS_TAGS and head[:3] != b"DOS"):
        return Pfs3Volume(src, part)
    return Volume(src, part)


class Image:
    """An image file with its partitions."""

    def __init__(self, path: str | Path | bytes):
        self.path = None if isinstance(path, (bytes, bytearray)) else Path(path)
        if self.path is not None and not self.path.is_file():
            raise ImageError(f"{self.path} is not a file")
        self.src = Source(path)
        self.manifest = load_manifest(self.path) if self.path else None
        stem = ""
        if self.manifest and self.manifest.get("scope") == "partition":
            stem = str(self.manifest.get("partition") or "")
        self.partitions = find_partitions(self.src, stem, self.manifest)

    def close(self) -> None:
        self.src.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def partition(self, name: str = "") -> Partition:
        if name:
            want = name.rstrip(":").lower()
            for p in self.partitions:
                if p.name.lower() == want:
                    return p
            raise ImageError(f"no partition {name}; the image has "
                             + ", ".join(p.name for p in self.partitions))
        usable = [p for p in self.partitions if readable(p.dostype)] or self.partitions
        if len(usable) == 1:
            return usable[0]
        raise ImageError("which partition? " + ", ".join(p.name for p in self.partitions))

    def volume(self, name: str = "") -> "Volume | Pfs3Volume":
        return open_volume(self.src, self.partition(name))

    def describe(self) -> list[str]:
        lines = []
        m = self.manifest
        if m:
            who = (m.get("machine") or {}).get("name") or ""
            lines.append(f"backup of {who or 'an Amiga'}" + (f", {m['created']}" if m.get("created") else "")
                         + ("" if m.get("complete", True) else ", INCOMPLETE")
                         + ("" if m.get("consistent", True) else ", taken while the disk was in use"))
        for p in self.partitions:
            line = p.describe()
            if readable(p.dostype) or p.fs.startswith("DOS"):
                try:
                    line += f', volume "{open_volume(self.src, p).label}"'
                except ImageError as e:
                    line += f" ({e})"
            else:
                line += " (not read yet)"
            lines.append(line)
        return lines


def amiga_pattern(pattern: str) -> str:
    """'#?.info' -> '*.info'; AmigaDOS patterns to shell ones, the common cases."""
    return pattern.replace("#?", "*").replace("#", "*")


def matches(entry: Entry, pattern: str) -> bool:
    pat = amiga_pattern(pattern).lower()
    name = entry.path.rsplit("/", 1)[-1].lower()
    return fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(entry.path.lower(), pat)


def snapshot(volume: Volume, folder: str = "", crc: bool = True) -> dict:
    """{relative path: entry dict} like install.snapshot gets from TREE."""
    out = {}
    for e in volume.walk(folder):
        if e.kind not in ("file", "dir"):
            continue
        d = {"type": "DIR" if e.kind == "dir" else "FILE", "name": e.path,
             "size": e.size if e.kind == "file" else 0, "protection": f"{e.protection:08x}",
             "date": e.date, "comment": e.comment}
        if crc and e.kind == "file":
            d["crc"] = zlib.crc32(volume.read(e)) & 0xFFFFFFFF
        out[e.path] = d
    return out


def _why(old: dict, new: dict) -> str:
    if old["type"] != new["type"]:
        return f"was a {old['type'].lower()}, now a {new['type'].lower()}"
    if old["type"] == "DIR":
        return ""
    if old["size"] != new["size"]:
        return f"size {old['size']} -> {new['size']}"
    if old.get("crc") is not None and new.get("crc") is not None:
        if old["crc"] != new["crc"]:
            return f"content (CRC-32 {old['crc']:08x} -> {new['crc']:08x})"
    elif old["date"] != new["date"]:
        return f"date {old['date']} -> {new['date']}"
    if int(old["protection"], 16) != int(new["protection"], 16):
        return (f"protection {flags(int(old['protection'], 16))} -> "
                f"{flags(int(new['protection'], 16))}")
    return ""


def compare(before: dict, after: dict) -> dict:
    """{'added': [...], 'changed': [(path, why)], 'removed': [...]}; names compared without case."""
    b = {k.lower(): v for k, v in before.items()}
    a = {k.lower(): v for k, v in after.items()}
    added = sorted((a[k]["name"] for k in a if k not in b), key=str.lower)
    removed = sorted((b[k]["name"] for k in b if k not in a), key=str.lower)
    changed = []
    for k in sorted(set(a) & set(b)):
        why = _why(b[k], a[k])
        if why:
            changed.append((b[k]["name"], why))
    return {"added": added, "changed": changed, "removed": removed}


def report(diff: dict, old: str, new: str, limit: int = 200) -> list[str]:
    """The lines of a comparison: what is new, changed and gone in new against old."""
    lines = [f"{len(diff['added'])} new, {len(diff['changed'])} changed, "
             f"{len(diff['removed'])} removed ({new} against {old})"]
    for title, items in (("new", diff["added"]), ("changed", diff["changed"]),
                         ("removed", diff["removed"])):
        if not items:
            continue
        lines.append(f"{title}:")
        for item in items[:limit]:
            lines.append(f"  {item[0]}: {item[1]}" if isinstance(item, tuple) else f"  {item}")
        if len(items) > limit:
            lines.append(f"  ... and {len(items) - limit} more")
    return lines
