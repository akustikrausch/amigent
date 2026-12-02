"""Small OFS/FFS volumes and RDB disks, written for the tests (never committed as files).

Volume builds one partition's bytes with any block size; rdb_disk puts several
of them behind a Rigid Disk Block the way HDToolBox lays one out.
"""

from __future__ import annotations

import struct

T_HEADER, T_DATA, T_LIST = 2, 8, 16
ST_ROOT, ST_USERDIR, ST_SOFTLINK, ST_FILE, ST_LINKFILE = 1, 2, 3, -3, -4


def _hash(name: str, ht: int, intl: bool) -> int:
    h = len(name)
    for c in name.encode("iso-8859-1"):
        if intl and (224 <= c <= 254 and c != 247):
            c -= 32
        elif 97 <= c <= 122:
            c -= 32
        h = (h * 13 + c) & 0x7FF
    return h % ht


class Volume:
    def __init__(self, dostype: int = 1, blocks: int = 1760, bs: int = 512, label: str = "Test",
                 reserved: int = 2):
        self.bs, self.n = bs, bs // 4
        self.ht = self.n - 56
        self.dostype = dostype
        self.ffs = bool(dostype & 1)
        self.intl = dostype in (2, 3, 4, 5)
        self.data = bytearray(blocks * bs)
        self.data[:4] = b"DOS" + bytes([dostype])
        self.root = (reserved + blocks - 1) // 2
        self.free = [b for b in range(reserved, blocks) if b != self.root]
        self._header(self.root, ST_ROOT, label, 0)
        self._put(self.root, 3, self.ht)

    # raw access
    def _put(self, n, i, v):
        struct.pack_into(">l", self.data, n * self.bs + i * 4, v)

    def _get(self, n, i):
        return struct.unpack_from(">l", self.data, n * self.bs + i * 4)[0]

    def _bstr(self, n, at, text, most):
        raw = text.encode("iso-8859-1")[:most]
        base = n * self.bs + at
        self.data[base] = len(raw)
        self.data[base + 1:base + 1 + len(raw)] = raw

    def _alloc(self) -> int:
        return self.free.pop(0)

    def _header(self, n, sec, name, parent, date=(0, 0, 0), comment="", protection=0):
        N = self.n
        self._put(n, 0, T_HEADER)
        self._put(n, 1, n)
        self._put(n, N - 3, parent)
        self._put(n, N - 1, sec)
        self._put(n, N - 48, protection)
        self._put(n, N - 23, date[0])
        self._put(n, N - 22, date[1])
        self._put(n, N - 21, date[2])
        self._bstr(n, self.bs - 80, name, 30)
        if comment:
            self._bstr(n, self.bs - 184, comment, 79)

    def _link(self, parent, n, name):
        bucket = 6 + _hash(name, self.ht, self.intl)
        self._put(n, self.n - 4, self._get(parent, bucket))
        self._put(parent, bucket, n)

    def _checksum(self, n):
        self._put(n, 5, 0)
        total = sum(struct.unpack_from(f">{self.n}I", self.data, n * self.bs)) & 0xFFFFFFFF
        self._put(n, 5, struct.unpack(">l", struct.pack(">I", (-total) & 0xFFFFFFFF))[0])

    # building
    def mkdir(self, parent, name, date=(0, 0, 0)):
        n = self._alloc()
        self._header(n, ST_USERDIR, name, parent, date)
        self._link(parent, n, name)
        self._checksum(n)
        return n

    def add(self, parent, name, body, date=(0, 0, 0), comment="", protection=0):
        N = self.n
        n = self._alloc()
        self._header(n, ST_FILE, name, parent, date, comment, protection)
        self._put(n, N - 47, len(body))
        self._link(parent, n, name)
        per = self.bs if self.ffs else self.bs - 24
        chunks = [body[i:i + per] for i in range(0, len(body), per)]
        keys = []
        for seq, chunk in enumerate(chunks, 1):
            k = self._alloc()
            keys.append(k)
            if self.ffs:
                self.data[k * self.bs:k * self.bs + len(chunk)] = chunk
            else:
                self._put(k, 0, T_DATA)
                self._put(k, 1, n)
                self._put(k, 2, seq)
                self._put(k, 3, len(chunk))
                self.data[k * self.bs + 24:k * self.bs + 24 + len(chunk)] = chunk
        if keys:
            self._put(n, 4, keys[0])
        block, rest = n, keys
        while True:
            part, rest = rest[:self.ht], rest[self.ht:]
            self._put(block, 2, len(part))
            for i, k in enumerate(part):
                self._put(block, N - 51 - i, k)
            if not rest:
                self._checksum(block)
                break
            ext = self._alloc()
            self._put(ext, 0, T_LIST)
            self._put(ext, 1, ext)
            self._put(ext, N - 3, n)
            self._put(ext, N - 1, ST_FILE)
            self._put(block, N - 2, ext)
            self._checksum(block)
            block = ext
        return n

    def hardlink(self, parent, name, real):
        n = self._alloc()
        self._header(n, ST_LINKFILE, name, parent)
        self._put(n, self.n - 11, real)
        self._link(parent, n, name)
        return n

    def softlink(self, parent, name, target):
        n = self._alloc()
        self._header(n, ST_SOFTLINK, name, parent)
        raw = target.encode("iso-8859-1")
        self.data[n * self.bs + 24:n * self.bs + 24 + len(raw)] = raw
        self._link(parent, n, name)
        return n

    def bytes(self) -> bytes:
        self._checksum(self.root)
        return bytes(self.data)


def _rdb_checksum(block: bytearray, longs: int) -> None:
    struct.pack_into(">l", block, 8, 0)
    total = sum(struct.unpack_from(f">{longs}I", block, 0)) & 0xFFFFFFFF
    struct.pack_into(">I", block, 8, (-total) & 0xFFFFFFFF)


def rdb_disk(parts: list[tuple[str, int, bytes]], heads: int = 1, sectors: int = 32,
             first_cyl: int = 2, at: int = 0, flags: list[int] | None = None) -> bytes:
    """A disk with an RDB in block at and the partitions (name, dostype, bytes) behind it.

    Each partition's size must be a whole number of cylinders (heads*sectors*512 bytes)."""
    cyl = heads * sectors * 512
    total_cyl = first_cyl + sum(len(p[2]) // cyl for p in parts)
    disk = bytearray(total_cyl * cyl)
    rdsk = bytearray(512)
    rdsk[:4] = b"RDSK"
    longs = [0, 64, 0, 7, 512, 0, -1, at + 1, -1, -1]
    for i, v in enumerate(longs[1:], 1):
        if i != 2:
            struct.pack_into(">l", rdsk, i * 4, v)
    struct.pack_into(">l", rdsk, 64, total_cyl)  # rdb_Cylinders
    struct.pack_into(">l", rdsk, 68, sectors)
    struct.pack_into(">l", rdsk, 72, heads)
    _rdb_checksum(rdsk, 64)
    disk[at * 512:(at + 1) * 512] = rdsk
    cyl_no = first_cyl
    for i, (name, dostype, body) in enumerate(parts):
        blk = at + 1 + i
        part = bytearray(512)
        part[:4] = b"PART"
        struct.pack_into(">l", part, 4, 64)
        struct.pack_into(">l", part, 12, 7)
        struct.pack_into(">l", part, 16, at + 2 + i if i + 1 < len(parts) else -1)
        struct.pack_into(">l", part, 20, (flags or [0] * len(parts))[i])
        raw = name.encode("iso-8859-1")
        part[36] = len(raw)
        part[37:37 + len(raw)] = raw
        ncyl = len(body) // cyl
        env = [16, 128, 0, heads, 1, sectors, 2, 0, 0, cyl_no, cyl_no + ncyl - 1, 30, 0,
               0x7FFFFFFF, 0x7FFFFFFE, -i, dostype]
        for j, v in enumerate(env):
            struct.pack_into(">l" if v < 2 ** 31 else ">L", part, 128 + j * 4, v)
        _rdb_checksum(part, 64)
        disk[blk * 512:(blk + 1) * 512] = part
        disk[cyl_no * cyl:cyl_no * cyl + len(body)] = body
        cyl_no += ncyl
    return bytes(disk)


class PfsVolume:
    """A PFS3 partition: root block with extension, index or super blocks, anode
    blocks, directories over several directory blocks, fragmented files."""

    SPLIT, DIREXT, EXT, SUPER, LARGE = 0x2, 0x4, 0x20, 0x80, 0x800

    def __init__(self, sectors: int = 8192, label: str = "Work", rbs: int = 1024, superindex: bool = True,
                 dostype: bytes = b"PFS\x03"):
        self.sectors, self.rbs, self.step = sectors, rbs, rbs // 512
        self.superindex, self.dostype = superindex, dostype
        self.data = bytearray(sectors * 512)
        self.label = label
        self.next_res = 2  # the root block
        self.next_data = sectors // 4
        self.anodes: list[tuple[int, int, int]] = [(0, 0, 0)] * 6  # 0-4 reserved, 5 the root dir
        self.dirs: dict[int, list[bytes]] = {5: []}
        self.apb = (rbs - 16) // 12
        self.root = self._res()

    def _res(self) -> int:
        n = self.next_res
        self.next_res += self.step
        assert self.next_res < self.sectors // 4
        return n

    def _nr(self, index: int) -> int:
        seq, off = divmod(index, self.apb)
        return seq << 16 | off

    def _anode(self, size, blk, nxt=0) -> int:
        self.anodes.append((size, blk, nxt))
        return len(self.anodes) - 1

    def _data(self, body: bytes, fragments: int) -> int:
        """Anode nr of the chain holding body, in fragments with gaps between them."""
        sectors = max(1, (len(body) + 511) // 512)
        per = max(1, -(-sectors // fragments))
        indices, at = [], 0
        while at < sectors:
            n = min(per, sectors - at)
            blk = self.next_data
            self.next_data += n + 3  # a gap: the next part is elsewhere
            chunk = body[at * 512:(at + n) * 512]
            self.data[blk * 512:blk * 512 + len(chunk)] = chunk
            indices.append(self._anode(n, blk))
            at += n
        for a, b in zip(indices, indices[1:]):
            size, blk, _ = self.anodes[a]
            self.anodes[a] = (size, blk, self._nr(b))
        return self._nr(indices[0])

    @staticmethod
    def entry(kind, anode, fsize, name, date=(0, 0, 0), comment="", protection=0, extra=None):
        raw_name, raw_comment = name.encode("iso-8859-1"), comment.encode("iso-8859-1")
        body = struct.pack(">bIIHHHBB", kind, anode, fsize & 0xFFFFFFFF, *date, protection & 0xFF,
                           len(raw_name)) + raw_name + bytes([len(raw_comment)]) + raw_comment
        size = 1 + len(body)
        size += size & 1
        tail = b""
        if extra:
            words = [0] * 11
            for i, w in extra.items():
                words[i] = w
            flag = sum(1 << i for i, w in enumerate(words) if w)
            tail = b"".join(struct.pack(">H", words[i]) for i in reversed(range(11)) if words[i])
            tail += struct.pack(">H", flag)
        out = bytes([size + len(tail)]) + body + bytes(size - 1 - len(body)) + tail
        assert len(out) < 256
        return out

    def mkdir(self, parent: int, name: str, date=(0, 0, 0), comment=""):
        nr = self._nr(self._anode(0, 0))  # filled in when the blocks are laid out
        self.dirs[nr] = []
        self.dirs[parent].append(self.entry(2, nr, 0, name, date, comment))
        return nr

    def add(self, parent, name, body, date=(0, 0, 0), comment="", protection=0, fragments=1,
            high_protection=0):
        nr = self._data(body, fragments) if body else 0
        extra = {4: high_protection >> 16, 5: high_protection & 0xFF00} if high_protection else None
        self.dirs[parent].append(self.entry(-3, nr, len(body), name, date, comment,
                                            protection | high_protection, extra))
        return nr

    def softlink(self, parent, name, target):
        raw = target.encode("iso-8859-1")
        nr = self._data(raw, 1)
        self.dirs[parent].append(self.entry(3, nr, len(raw), name))

    def _lay_out_dirs(self):
        for nr, entries in self.dirs.items():
            blocks, cur = [], []
            for e in entries:
                if 20 + sum(map(len, cur)) + len(e) + 1 > self.rbs:
                    blocks.append(cur)
                    cur = []
                cur.append(e)
            blocks.append(cur)
            first = None
            prev = None
            for entries_ in blocks:
                blk = self._res()
                raw = bytearray(self.rbs)
                raw[:2] = b"DB"
                struct.pack_into(">II", raw, 12, nr, 0)
                at = 20
                for e in entries_:
                    raw[at:at + len(e)] = e
                    at += len(e)
                self.data[blk * 512:blk * 512 + self.rbs] = raw
                if first is None:
                    first = blk
                    index = (nr >> 16) * self.apb + (nr & 0xFFFF)
                    self.anodes[index] = (1, blk, 0)
                    prev = index
                else:
                    new = self._anode(1, blk)
                    size, b, _ = self.anodes[prev]
                    self.anodes[prev] = (size, b, self._nr(new))
                    prev = new
            self.dir_blocks = getattr(self, "dir_blocks", 0) + len(blocks)

    def bytes(self) -> bytes:
        self._lay_out_dirs()
        ab_blocks = []
        for seq in range(-(-len(self.anodes) // self.apb)):
            blk = self._res()
            raw = bytearray(self.rbs)
            raw[:2] = b"AB"
            struct.pack_into(">I", raw, 8, seq)
            for off, a in enumerate(self.anodes[seq * self.apb:(seq + 1) * self.apb]):
                struct.pack_into(">III", raw, 16 + 12 * off, *a)
            self.data[blk * 512:blk * 512 + self.rbs] = raw
            ab_blocks.append(blk)
        ib = self._res()
        raw = bytearray(self.rbs)
        raw[:2] = b"IB"
        for i, b in enumerate(ab_blocks):
            struct.pack_into(">I", raw, 12 + 4 * i, b)
        self.data[ib * 512:ib * 512 + self.rbs] = raw
        ext = self._res()
        raw = bytearray(self.rbs)
        raw[:2] = b"EX"
        options = self.SPLIT | self.DIREXT | self.EXT
        if self.superindex:
            sb = self._res()
            sraw = bytearray(self.rbs)
            sraw[:2] = b"SB"
            struct.pack_into(">I", sraw, 12, ib)
            self.data[sb * 512:sb * 512 + self.rbs] = sraw
            struct.pack_into(">I", raw, 64, sb)
            options |= self.SUPER
        self.data[ext * 512:ext * 512 + self.rbs] = raw
        root = bytearray(self.rbs)
        root[:4] = b"PFS\x01"
        struct.pack_into(">I", root, 4, options)
        raw_label = self.label.encode("iso-8859-1")
        root[20] = len(raw_label)
        root[21:21 + len(raw_label)] = raw_label
        struct.pack_into(">IIIHH", root, 52, self.next_res, 2, 0, self.rbs, self.step)
        struct.pack_into(">I", root, 84, self.sectors)
        struct.pack_into(">I", root, 88, ext)
        if not self.superindex:
            struct.pack_into(">I", root, 116, ib)
        self.data[2 * 512:2 * 512 + self.rbs] = root
        self.data[:4] = self.dostype
        return bytes(self.data)
