"""The map of an Amiga's disks: DOS devices, the Rigid Disk Block, an MBR, and what is odd.

amigentd's DEVICES (opcode 52) tells the DOS devices with their environment
(P lines) and the units behind them (D and E lines). The partition table on
the disk itself comes from RAWREAD (53): the Rigid Disk Block in the first 16
blocks, or an MBR on a FAT card. Everything here only reads. Pure functions
take the text and the blocks, so the tests need no Amiga.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

RDB_LIMIT = 16  # RDB_LOCATION_LIMIT: the RDB lives in one of the first 16 blocks
PART_MAX = 64  # partitions followed in one RDB, against loops
GAP_MIN = 1 << 20  # unused space below this is not worth a word
G4 = 1 << 32

# DosEnvec indices (dos/filehandler.h)
DE_TABLESIZE, DE_SIZEBLOCK, DE_SECORG, DE_NUMHEADS, DE_SECSPERBLK, DE_BLKSPERTRACK = 0, 1, 2, 3, 4, 5
DE_RESERVEDBLKS, DE_PREFAC, DE_INTERLEAVE, DE_LOWCYL, DE_UPPERCYL, DE_NUMBUFFERS = 6, 7, 8, 9, 10, 11
DE_MEMBUFTYPE, DE_MAXTRANSFER, DE_MASK, DE_BOOTPRI, DE_DOSTYPE = 12, 13, 14, 15, 16

DOS_NAMES = {0: "OFS", 1: "FFS", 2: "OFS-INTL", 3: "FFS-INTL", 4: "OFS-DC", 5: "FFS-DC",
             6: "OFS-LNFS", 7: "FFS-LNFS"}
MBR_TYPES = {0x01: "FAT12", 0x04: "FAT16", 0x06: "FAT16", 0x0B: "FAT32", 0x0C: "FAT32",
             0x0E: "FAT16", 0x07: "NTFS/exFAT", 0x83: "Linux", 0x76: "Amiga (PiStorm)",
             0x05: "extended", 0x0F: "extended"}


class Finding(str):
    """A finding in English, with a key and values the remote desktop shows in its language."""

    def __new__(cls, key: str, text: str, **values):
        self = super().__new__(cls, text)
        self.key, self.values = key, {k: str(v) for k, v in values.items()}
        return self

    def as_dict(self) -> dict:
        return {"key": "dk_" + self.key, "values": self.values, "text": str(self)}


def group_sum(data: bytes) -> str:
    """What amigentd's BLOCKSUM and RAWREAD say about a piece: CRC-32 then Adler-32, 16 hex digits."""
    return f"{zlib.crc32(data):08x}{zlib.adler32(data):08x}"


def dostype_text(dostype: int) -> str:
    """0x444F5303 -> 'DOS\\3'; printable bytes as they are, the last as a number."""
    raw = dostype.to_bytes(4, "big")
    head = "".join(chr(b) if 32 < b < 127 else "?" for b in raw[:3])
    last = chr(raw[3]) if 32 < raw[3] < 127 else f"\\{raw[3]}"
    return head + last


def fs_name(dostype: int) -> str:
    """A file system's plain name from its DosType."""
    raw = dostype.to_bytes(4, "big")
    if raw[:3] == b"DOS" and raw[3] in DOS_NAMES:
        return DOS_NAMES[raw[3]]
    if raw[:3] in (b"PFS", b"PDS"):
        return f"PFS{raw[3]}" if raw[3] < 10 else "PFS"
    if raw[:3] == b"SFS":
        return "SFS" if raw[3] == 0 else f"SFS{raw[3]}"
    if raw in (b"FAT\x00", b"FAT\x01", b"FAT\x02", b"MSD\x00", b"MSH\x00", b"CROS"):
        return "FAT"
    if raw[:3] == b"CD0" or raw == b"CDFS":
        return "CD"
    if raw[:3] == b"NTF":
        return "NTFS"
    return dostype_text(dostype)


def is_ffs(dostype: int) -> bool:
    """OFS and FFS in all their kinds: the bitmap of free blocks can be read."""
    raw = dostype.to_bytes(4, "big")
    return raw[:3] == b"DOS" and raw[3] in DOS_NAMES


@dataclass
class Geometry:
    """A partition as a DosEnvec describes it, in bytes from the start of the unit."""
    sector: int  # SizeBlock * 4
    per_block: int  # SectorPerBlock
    heads: int
    track: int  # blocks per track, in sectors
    low: int
    high: int
    reserved: int

    @classmethod
    def from_env(cls, env: list[int]) -> "Geometry":
        def at(i):
            return env[i] if len(env) > i and env[0] >= i else 0
        return cls(at(DE_SIZEBLOCK) * 4 or 512, at(DE_SECSPERBLK) or 1, at(DE_NUMHEADS),
                   at(DE_BLKSPERTRACK), at(DE_LOWCYL), at(DE_UPPERCYL), at(DE_RESERVEDBLKS))

    @property
    def cylinder(self) -> int:
        return self.heads * self.track * self.sector

    @property
    def offset(self) -> int:
        return self.low * self.cylinder

    @property
    def length(self) -> int:
        return max(0, self.high - self.low + 1) * self.cylinder

    @property
    def block_size(self) -> int:
        """The file system's block: SizeBlock times SectorPerBlock."""
        return self.sector * self.per_block

    def same(self, other: "Geometry") -> bool:
        return (self.offset, self.length, self.block_size) == (other.offset, other.length, other.block_size)

    def short(self) -> str:
        """Cylinders, heads, blocks per track and block size: '2-250 x1 x32, 512'."""
        return f"{self.low}-{self.high} x{self.heads} x{self.track}, {self.block_size}"

    def text(self) -> str:
        return (f"cylinders {self.low}-{self.high}, {self.heads} heads, {self.track} blocks per track, "
                f"{self.block_size}-byte blocks")


@dataclass
class Partition:
    name: str
    device: str
    unit: int
    dostype: int = 0
    geometry: Geometry | None = None
    bootpri: int = 0
    buffers: int = 0
    memtype: int = 0
    mask: int = 0xFFFFFFFE
    max_transfer: int = 0x7FFFFFFF
    source: str = "dos"  # dos, rdb, both, mbr
    mounted: bool = False  # a DOS device of this name exists
    started: bool = False  # its handler runs
    flags: int = 0  # RDB PART flags: 1 bootable, 2 no automount
    stored: Geometry | None = None  # what the RDB says, where it differs from the DOS device
    mbr_start: int = 0  # MBR: bytes
    mbr_length: int = 0

    @property
    def offset(self) -> int:
        return self.geometry.offset if self.geometry else self.mbr_start

    @property
    def length(self) -> int:
        return self.geometry.length if self.geometry else self.mbr_length

    @property
    def end(self) -> int:
        return self.offset + self.length

    @property
    def block_size(self) -> int:
        return self.geometry.block_size if self.geometry else 512

    @property
    def fs(self) -> str:
        if self.source == "mbr":
            return MBR_TYPES.get(self.dostype, f"type ${self.dostype:02X}")
        return fs_name(self.dostype)

    def as_dict(self, image_start: int | None = None, image_end: int | None = None) -> dict:
        inside = image_start is not None and image_start <= self.offset and self.end <= image_end
        sector = self.geometry.sector if self.geometry else 512
        return {"name": self.name, "dostype": self.dostype,
                "dostype_hex": f"0x{self.dostype:08X}", "fs": self.fs,
                "first_block": self.offset // sector, "blocks": self.length // sector,
                "offset": self.offset, "length": self.length,
                "image_offset": self.offset - image_start if inside else None,
                "bootpri": self.bootpri, "buffers": self.buffers, "mask": self.mask,
                "max_transfer": self.max_transfer, "block_size": self.block_size,
                "reserved": self.geometry.reserved if self.geometry else 0,
                "mounted": self.mounted, "source": self.source}


@dataclass
class Disk:
    device: str
    unit: int
    sector: int = 512
    sectors: int = 0
    cylinders: int = 0
    heads: int = 0
    track: int = 0
    devtype: int = 0
    removable: bool = False
    nsd64: bool = False
    max_transfer: int = 0
    mask: int = 0
    error: int = 0  # the unit did not open: OpenDevice's error
    geometry_error: int = 0
    rdb: dict | None = None
    mbr: bool = False
    partitions: list[Partition] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)

    @property
    def size(self) -> int:
        return self.sector * self.sectors

    @property
    def label(self) -> str:
        return f"{self.device} unit {self.unit}"

    @property
    def floppy(self) -> bool:
        return self.device == "trackdisk.device" or self.removable and 0 < self.size <= 2 << 20


def _hex(text: str) -> int:
    return int(text, 16)


def parse_devices(lines: list[str]) -> tuple[list[Partition], list[Disk]]:
    """DEVICES' text -> the DOS devices as partitions, and the units."""
    parts, units = [], []
    for line in lines:
        f = line.split("\t")
        if f[0] == "P" and len(f) >= 7:
            env = [_hex(v) for v in f[6].split()]
            g = Geometry.from_env(env)

            def at(i, default=0):
                return env[i] if len(env) > i and env[0] >= i else default
            parts.append(Partition(f[1], f[2], int(f[3]), dostype=at(DE_DOSTYPE), geometry=g,
                                   bootpri=struct.unpack(">i", at(DE_BOOTPRI).to_bytes(4, "big"))[0],
                                   buffers=at(DE_NUMBUFFERS), memtype=at(DE_MEMBUFTYPE),
                                   mask=at(DE_MASK, 0xFFFFFFFE) or 0xFFFFFFFE,
                                   max_transfer=at(DE_MAXTRANSFER, 0x7FFFFFFF) or 0x7FFFFFFF,
                                   mounted=True, started=f[5] == "1"))
        elif f[0] == "D" and len(f) >= 13:
            d = Disk(f[1], int(f[2]), geometry_error=int(f[3]), sector=_hex(f[4]), sectors=_hex(f[5]),
                     cylinders=_hex(f[6]), heads=_hex(f[7]), track=_hex(f[8]), devtype=_hex(f[9]),
                     removable=bool(_hex(f[10]) & 1), nsd64=f[11] == "1", max_transfer=_hex(f[12]),
                     mask=_hex(f[13]) if len(f) > 13 else 0)
            units.append(d)
        elif f[0] == "E" and len(f) >= 4:
            units.append(Disk(f[1], int(f[2]), error=int(f[3])))
    return parts, units


def _longs(block: bytes) -> list[int]:
    return list(struct.unpack(f">{len(block) // 4}I", block[:len(block) // 4 * 4]))


def summed_ok(block: bytes, count: int | None = None) -> bool:
    """The RDB way: the first count longs add up to 0."""
    longs = _longs(block)
    n = count if count is not None else len(longs)
    return 0 < n <= len(longs) and sum(longs[:n]) & 0xFFFFFFFF == 0


def _bstr(raw: bytes) -> str:
    n = raw[0] if raw else 0
    return raw[1:1 + min(n, len(raw) - 1)].decode("iso-8859-1")


def find_rdb(read_block, sector: int = 512) -> tuple[int, bytes] | None:
    """(block number, block) of the RDSK block in the first 16 blocks, or None."""
    for n in range(RDB_LIMIT):
        block = read_block(n)
        if block[:4] == b"RDSK":
            return n, block
    return None


def parse_rdb(read_block, device: str, unit: int, sector: int = 512) -> tuple[dict | None, list[Partition], list[str]]:
    """The Rigid Disk Block and its PART blocks: (rdb facts, partitions, findings).

    read_block(n) returns block n of the unit (sector bytes). Damaged blocks
    are reported, never followed blindly."""
    findings: list[str] = []
    found = find_rdb(read_block, sector)
    if not found:
        return None, [], findings
    at, block = found
    longs = _longs(block)
    if not summed_ok(block, longs[1]):
        findings.append(Finding("rdb_checksum", f"the Rigid Disk Block of {device} unit {unit} (block {at}) "
                                "has a bad checksum", unit=f"{device} {unit}", block=at))
    rdb = {"block": at, "block_bytes": longs[4], "flags": longs[5], "cylinders": longs[16],
           "sectors": longs[17], "heads": longs[18], "rdb_blocks": (longs[32], longs[33]),
           "lo_cylinder": longs[34], "hi_cylinder": longs[35], "cyl_blocks": longs[36],
           "vendor": block[160:168].decode("iso-8859-1").strip(" \0"),
           "product": block[168:184].decode("iso-8859-1").strip(" \0"),
           "filesystems": []}
    parts: list[Partition] = []
    seen = set()
    nxt = longs[7]
    while nxt != 0xFFFFFFFF and len(parts) < PART_MAX:
        if nxt in seen or nxt > 1 << 24:
            findings.append(Finding("part_list", f"the partition list on {device} unit {unit} loops or "
                                    "points nowhere", unit=f"{device} {unit}"))
            break
        seen.add(nxt)
        pb = read_block(nxt)
        pl = _longs(pb)
        if pb[:4] != b"PART":
            findings.append(Finding("not_part", f"block {nxt} on {device} unit {unit} should be a partition "
                                    "(PART) and is not", unit=f"{device} {unit}", block=nxt))
            break
        name = _bstr(pb[36:68])
        if not summed_ok(pb, pl[1]):
            findings.append(Finding("part_checksum", f"the partition block of {name or '?'} (block {nxt}) "
                                    "has a bad checksum", name=name or "?", block=nxt))
        env = pl[32:32 + 20]
        env = env[:min(len(env), env[0] + 1)] if env else env
        g = Geometry.from_env(env)

        def at_env(i, default=0):
            return env[i] if len(env) > i else default
        parts.append(Partition(name, device, unit, dostype=at_env(DE_DOSTYPE), geometry=g,
                               bootpri=struct.unpack(">i", at_env(DE_BOOTPRI).to_bytes(4, "big"))[0],
                               buffers=at_env(DE_NUMBUFFERS), memtype=at_env(DE_MEMBUFTYPE),
                               mask=at_env(DE_MASK, 0xFFFFFFFE) or 0xFFFFFFFE,
                               max_transfer=at_env(DE_MAXTRANSFER, 0x7FFFFFFF) or 0x7FFFFFFF,
                               source="rdb", flags=pl[5]))
        nxt = pl[4]
    nxt, seen = longs[8], set()
    while nxt != 0xFFFFFFFF and len(rdb["filesystems"]) < PART_MAX and nxt not in seen and nxt < 1 << 24:
        seen.add(nxt)
        fb = read_block(nxt)
        if fb[:4] != b"FSHD":
            break
        fl = _longs(fb)
        rdb["filesystems"].append({"dostype": fl[8], "name": fs_name(fl[8]),
                                   "version": f"{fl[9] >> 16}.{fl[9] & 0xFFFF}"})
        nxt = fl[4]
    return rdb, parts, findings


MBR_PISTORM = 0x76  # a whole Amiga disk with its own RDB, which Emu68's driver shows as a unit
MBR_EXTENDED = (0x05, 0x0F, 0x85)  # containers for logical partitions


def parse_mbr(block: bytes, device: str, unit: int) -> list[Partition]:
    """The four primary entries of a PC partition table, as partitions."""
    if len(block) < 512 or block[510:512] != b"\x55\xAA":
        return []
    out = []
    for i in range(4):
        e = block[446 + 16 * i:462 + 16 * i]
        kind = e[4]
        start, count = struct.unpack("<II", e[8:16])
        if kind and count:
            out.append(Partition(f"MBR{i + 1}", device, unit, dostype=kind, source="mbr",
                                 mbr_start=start * 512, mbr_length=count * 512, flags=e[0]))
    # A FAT boot sector has 55AA too: its "entries" are code. Real tables don't overlap.
    spans = sorted((p.offset, p.end) for p in out)
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])) or any(p.offset == 0 for p in out):
        return []
    return out


def _mb(n: int) -> str:
    if n >= 10 << 30:
        return f"{n / (1 << 30):.0f} GB"
    if n >= 1 << 30:
        return f"{n / (1 << 30):.1f} GB"
    if n >= 10 << 20:
        return f"{n / (1 << 20):.0f} MB"
    return f"{n / (1 << 20):.1f} MB" if n >= 1 << 20 else f"{n // 1024} KB"


def merge(disk: Disk, dos: list[Partition], stored: list[Partition], rdb_findings: list[str]) -> None:
    """The DOS devices on this unit and the stored table, one list, with findings."""
    disk.findings.extend(rdb_findings)
    mine = [p for p in dos if p.device == disk.device and p.unit == disk.unit]
    by_name = {p.name.upper(): p for p in mine}
    out = []
    for s in stored:
        if s.source == "mbr":
            continue  # PC partition tables come after, matched by place
        p = by_name.pop(s.name.upper(), None)
        if p is None:
            if s.flags & 2:
                disk.findings.append(Finding("not_mounted_flag", f"{s.name} is in the partition table but "
                                             "not mounted (marked not to mount)", name=s.name))
            else:
                disk.findings.append(Finding("not_mounted", f"{s.name} is in the partition table but not "
                                             "mounted", name=s.name))
            out.append(s)
            continue
        p.source, p.flags = "both", s.flags
        if s.geometry and p.geometry and not p.geometry.same(s.geometry):
            p.stored = s.geometry
            disk.findings.append(Finding("geometry", f"{p.name} is mounted with {p.geometry.text()}, but the "
                                         f"partition table says {s.geometry.text()}", name=p.name,
                                         mounted=p.geometry.short(), stored=s.geometry.short()))
        if s.dostype != p.dostype and s.source == "rdb":
            disk.findings.append(Finding("fs_mismatch", f"{p.name} is mounted as {fs_name(p.dostype)}, the "
                                         f"partition table says {fs_name(s.dostype)}", name=p.name,
                                         mounted=fs_name(p.dostype), stored=fs_name(s.dostype)))
        out.append(p)
    for p in by_name.values():
        if disk.rdb is not None:
            disk.findings.append(Finding("mountlist", f"{p.name} is mounted but not in the disk's partition "
                                         "table (from a Mountlist?)", name=p.name))
        out.append(p)
    for s in (s for s in stored if s.source == "mbr"):
        same = next((p for p in out if p.source != "mbr" and p.offset == s.offset and p.length == s.length), None)
        if same is not None:
            continue  # the mounted partition is this entry
        if s.dostype == MBR_PISTORM:
            disk.findings.append(Finding("mbr_amiga", f"{s.name} holds an Amiga disk of its own (PiStorm); "
                                         f"{disk.device} shows it as another unit", name=s.name, device=disk.device))
        elif s.dostype not in MBR_EXTENDED and not any(p.offset >= s.offset and p.end <= s.end
                                                        for p in out if p.source != "mbr"):
            disk.findings.append(Finding("not_mounted", f"{s.name} is in the partition table but not "
                                         "mounted", name=s.name))
        out.append(s)
    disk.partitions = sorted(out, key=lambda p: (p.offset, p.name))
    check_layout(disk)


def check_layout(disk: Disk) -> None:
    """Overlaps, gaps, the end of the disk and the 4 GB line, in words."""
    parts = [p for p in disk.partitions if p.length > 0]
    for i, a in enumerate(parts):
        for b in parts[i + 1:]:
            inside = [x for x, y in ((a, b), (b, a)) if x.source == "mbr" and x.dostype in MBR_EXTENDED
                      and y.offset >= x.offset and y.end <= x.end]
            if inside:
                continue  # an extended entry holds the logical partitions
            if b.offset < a.end and a.offset < b.end:
                size = _mb(min(a.end, b.end) - max(a.offset, b.offset))
                disk.findings.append(Finding("overlap", f"{b.name} starts before {a.name} ends: they overlap "
                                             f"by {size}", a=a.name, b=b.name, size=size))
    if disk.rdb and parts:
        first = disk.rdb["lo_cylinder"] * disk.rdb["cyl_blocks"] * disk.sector
        if parts[0].offset < first:
            disk.findings.append(Finding("rdb_area", f"{parts[0].name} starts inside the area the RDB keeps "
                                         "for itself", name=parts[0].name))
    edge = (disk.rdb["lo_cylinder"] * disk.rdb["cyl_blocks"] * disk.sector) if disk.rdb else 0
    for p in parts:
        if p.offset - edge >= GAP_MIN:
            disk.findings.append(Finding("gap", f"{_mb(p.offset - edge)} unused before {p.name}",
                                         size=_mb(p.offset - edge), name=p.name))
        edge = max(edge, p.end)
    if disk.size and parts:
        if disk.size - edge >= GAP_MIN and not disk.floppy:
            disk.findings.append(Finding("gap_end", f"{_mb(disk.size - edge)} unused at the end of the disk",
                                         size=_mb(disk.size - edge)))
        for p in parts:
            if p.end > disk.size:
                disk.findings.append(Finding("past_end", f"{p.name} ends {_mb(p.end - disk.size)} past the "
                                             "end of the disk", name=p.name, size=_mb(p.end - disk.size)))
    for p in parts:
        if p.end > G4 and not disk.nsd64 and p.source != "mbr":
            disk.findings.append(Finding("past_4g", f"{p.name} reaches past 4 GB, and {disk.device} does not "
                                         "say it reads past 4 GB the new-style way (NSD); unless the file "
                                         "system uses TD64, what lies there cannot be reached",
                                         name=p.name, device=disk.device))
        if p.mounted and p.geometry and disk.sector and p.geometry.sector != disk.sector \
                and p.source in ("both", "dos") and disk.sectors:
            disk.findings.append(Finding("sector", f"{p.name} uses {p.geometry.sector}-byte sectors, the disk "
                                         f"has {disk.sector}-byte sectors", name=p.name,
                                         part=p.geometry.sector, disk=disk.sector))


def build(lines: list[str], read) -> list[Disk]:
    """The whole map. read(device, unit, offset, length) returns bytes of a unit."""
    dos, units = parse_devices(lines)
    disks = []
    for d in units:
        if d.error:
            d.findings.append(Finding("no_open", f"{d.label} does not open (error {d.error})",
                                      unit=f"{d.device} {d.unit}", error=d.error))
            d.partitions = [p for p in dos if p.device == d.device and p.unit == d.unit]
            disks.append(d)
            continue
        stored, found = [], []
        if not d.floppy and d.sectors:
            cache: dict[int, bytes] = {}

            def block(n, d=d, cache=cache):
                if n not in cache:
                    cache[n] = read(d.device, d.unit, n * d.sector, d.sector)
                return cache[n]
            try:
                d.rdb, stored, found = parse_rdb(block, d.device, d.unit, d.sector)
                if d.rdb is None:
                    stored = parse_mbr(block(0), d.device, d.unit)
                    d.mbr = bool(stored)
            except Exception as e:  # noqa: BLE001 - a unit that won't read still belongs on the map
                d.findings.append(Finding("unreadable", f"the partition table of {d.label} could not be "
                                          f"read: {e}", unit=f"{d.device} {d.unit}", error=e))
        merge(d, dos, stored, found)
        disks.append(d)
    known = {(d.device, d.unit) for d in disks}
    for p in dos:  # a DOS device whose unit DEVICES could not list
        if (p.device, p.unit) not in known:
            known.add((p.device, p.unit))
            d = Disk(p.device, p.unit)
            merge(d, dos, [], [])
            disks.append(d)
    return disks


def bar(disk: Disk, width: int = 60) -> str:
    """[DH0==|DH1=====|......] scaled to the disk; '.' is unused, '#' overlap."""
    size = max([disk.size] + [p.end for p in disk.partitions])
    if not size:
        return ""
    cells = ["."] * width
    owner: list = [None] * width
    for p in disk.partitions:
        if p.source == "mbr" and p.dostype in MBR_EXTENDED:
            continue  # only a container: its logical partitions are drawn
        a = p.offset * width // size
        b = max(a + 1, p.end * width // size)  # neighbours do not share their border cell
        mine = []
        for i in range(a, min(b, width)):
            o = owner[i]
            if o is None:
                cells[i], owner[i] = "=", p
                mine.append(i)
            elif o.offset < p.end and p.offset < o.end:  # a real overlap
                cells[i] = "#"
            # else a small neighbour holds the cell already
        label = p.name[:max(0, len(mine) - 1)]
        for k, ch in zip(mine, label):
            cells[k] = ch
    return "[" + "".join(cells) + "]"


def text(disks: list[Disk]) -> str:
    """The map for the AI agent: a block per disk, a line per partition, then the findings."""
    out = []
    for d in disks:
        if d.error:
            head = f"{d.label}: does not open (error {d.error})"
        else:
            kind = "RDB" if d.rdb else "MBR" if d.mbr else "no partition table"
            head = (f"{d.label}: {_mb(d.size)}, {d.sector}-byte blocks, {kind}"
                    + (", 64-bit reads (NSD)" if d.nsd64 else "")
                    + (f", MaxTransfer ${d.max_transfer:X}, Mask ${d.mask:08X}" if d.max_transfer else ""))
            if d.rdb and (d.rdb["vendor"] or d.rdb["product"]):
                head += f" ({d.rdb['vendor']} {d.rdb['product']})".replace("( ", "(")
        out.append(head)
        if bar_text := bar(d):
            out.append("  " + bar_text)
        for p in d.partitions:
            state = ("mounted" if p.mounted else "not mounted") if p.source != "mbr" else "MBR entry"
            extra = ""
            if p.geometry:
                extra = (f", {p.block_size}-byte blocks, boot priority {p.bootpri}, {p.buffers} buffers, "
                         f"Mask ${p.mask:08X}, MaxTransfer ${p.max_transfer:X}")
            out.append(f"  {p.name}: {p.fs} ({dostype_text(p.dostype) if p.source != 'mbr' else 'MBR'}), "
                       f"{_mb(p.length)} at {_mb(p.offset)}, {state}{extra}")
        if d.rdb and d.rdb["filesystems"]:
            out.append("  file systems in the RDB: " + ", ".join(
                f"{f['name']} {f['version']}" for f in d.rdb["filesystems"]))
        for f in d.findings:
            out.append(f"  Note: {f}")
    return "\n".join(out) or "no disks found"


def as_json(disks_: list[Disk]) -> list[dict]:
    """The map for the remote desktop: a bar per disk, its partitions and findings."""
    out = []
    for d in disks_:
        size = max([d.size] + [p.end for p in d.partitions])
        out.append({"label": d.label, "device": d.device, "unit": d.unit, "size": size,
                    "disk_size": d.size, "error": d.error,
                    "table": "RDB" if d.rdb else "MBR" if d.mbr else "",
                    "partitions": [{"name": p.name, "fs": p.fs, "offset": p.offset, "length": p.length,
                                    "mounted": p.mounted, "source": p.source} for p in d.partitions],
                    "findings": [f.as_dict() if isinstance(f, Finding) else {"key": "", "values": {}, "text": f}
                                 for f in d.findings]})
    return out
