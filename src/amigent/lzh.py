"""Just enough LHA: unpacks Aminet archives (-lh0-, -lh5- to -lh7-) and packs the release.

pack() writes what the Amiga's LhA writes with "LhA -r -x a": level 1 headers, OS
'A', the drawer in a path extension with 0xFF between the parts, a header CRC,
the protection bits in the attribute byte and the file comment after a NUL in
the name. Same input, same bytes: no clock, no randomness.
"""

from __future__ import annotations

import heapq
import struct
from typing import NamedTuple

MAX_MATCH = 256
THRESHOLD = 3
NC = 255 + MAX_MATCH + 2 - THRESHOLD
NP = 14
NT = 19


class Bits:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0  # in bits, MSB first, like the blitter likes it

    def peek(self, n: int) -> int:
        byte = self.pos >> 3
        chunk = self.data[byte : byte + 4].ljust(4, b"\0")
        value = int.from_bytes(chunk, "big")
        return value >> (32 - n - (self.pos & 7)) & ((1 << n) - 1)

    def get(self, n: int) -> int:
        if n == 0:
            return 0
        value = self.peek(n)
        self.pos += n
        return value


def _table(lengths: list[int]) -> tuple[int, dict]:
    """Canonical Huffman codes as {(length, code): symbol}; bit-by-bit lookup, fine for one archive per setup."""
    codes = {}
    code = 0
    for length in range(1, 17):
        for symbol, bits in enumerate(lengths):
            if bits == length:
                codes[(length, code)] = symbol
                code += 1
        code <<= 1
    return max(lengths, default=0), codes


def _symbol(bits: Bits, table: tuple[int, dict]) -> int:
    longest, codes = table
    code = 0
    for length in range(1, longest + 1):
        code = code << 1 | bits.get(1)
        if (length, code) in codes:
            return codes[(length, code)]
    raise ValueError("bad huffman code")


def _read_lengths(bits: Bits, count: int, width: int, gap: int) -> tuple[list[int], int | None]:
    n = bits.get(width)
    if n == 0:
        return [0] * count, bits.get(width)
    lengths = [0] * count
    i = 0
    while i < n:
        c = bits.peek(3)
        if c == 7:
            mask = 1 << 12
            while bits.peek(16) & mask:
                mask >>= 1
                c += 1
            bits.pos += c - 3
        else:
            bits.pos += 3
        lengths[i] = c
        i += 1
        if i == gap:
            i += bits.get(2)
    return lengths, None


def _read_c(bits: Bits, pt: tuple[int, dict], pt_single: int | None) -> tuple[list[int], int | None]:
    n = bits.get(9)
    if n == 0:
        return [0] * NC, bits.get(9)
    lengths = [0] * NC
    i = 0
    while i < n:
        c = pt_single if pt_single is not None else _symbol(bits, pt)
        if c <= 2:
            skip = 1 if c == 0 else bits.get(4) + 3 if c == 1 else bits.get(9) + 20
            i += skip
        else:
            lengths[i] = c - 2
            i += 1
    return lengths, None


DICT_BITS = {b"-lh5-": 13, b"-lh6-": 15, b"-lh7-": 16}


def lh5_decode(data: bytes, size: int, dict_bits: int = 13) -> bytes:
    """-lh5- by default; -lh6- and -lh7- differ only in window and position codes."""
    np, pbit = dict_bits + 1, 4 if dict_bits <= 13 else 5
    bits = Bits(data)
    out = bytearray()
    while len(out) < size:
        block = bits.get(16)
        lengths, single = _read_lengths(bits, NT, 5, 3)
        c_lengths, c_single = _read_c(bits, _table(lengths), single)
        c_table = _table(c_lengths) if c_single is None else None
        p_lengths, p_single = _read_lengths(bits, np, pbit, -1)
        p_table = _table(p_lengths) if p_single is None else None
        for _ in range(block):
            symbol = c_single if c_table is None else _symbol(bits, c_table)
            if symbol < 256:
                out.append(symbol)
                continue
            length = symbol - 256 + THRESHOLD
            p = p_single if p_table is None else _symbol(bits, p_table)
            distance = p if p < 2 else (1 << (p - 1)) + bits.get(p - 1)
            start = len(out) - distance - 1
            for k in range(length):
                out.append(out[start + k])
    return bytes(out[:size])


class Member(NamedTuple):
    name: str  # path inside the archive, "/" between the parts
    method: bytes
    body: bytes  # packed
    size: int
    crc: int  # CRC-16 of the unpacked data
    stamp: int  # MS-DOS date and time (levels 0, 1) or Unix time (level 2)
    attr: int  # Amiga protection bits on Amiga archives (hsparwed, rwed inverted)
    os: str  # "A" for Amiga, "" when the header has none (level 0)
    comment: str  # Amiga file comment
    level: int


def entries(archive: bytes):
    """Yield (name, method, packed body, size) per member; header levels 0, 1 and 2."""
    for m in members(archive):
        yield m.name, m.method, m.body, m.size


def members(archive: bytes):
    """Yield a Member per entry, with everything the header says."""
    pos = 0
    while pos < len(archive) and archive[pos]:
        level = archive[pos + 20]
        method = archive[pos + 2 : pos + 7]
        packed, size = struct.unpack_from("<II", archive, pos + 7)
        if level == 0 or level == 1:
            head = archive[pos] + 2
            n = archive[pos + 21]
            name = archive[pos + 22 : pos + 22 + n].replace(b"\\", b"/")
            crc = struct.unpack_from("<H", archive, pos + 22 + n)[0]
            stamp = struct.unpack_from("<I", archive, pos + 15)[0]
            os_id = chr(archive[pos + 24 + n]) if level == 1 else ""
            if level == 1:
                ext = struct.unpack_from("<H", archive, pos + head - 2)[0]
                off = pos + head
                while ext:
                    if archive[off] == 2:
                        path = archive[off + 1 : off + ext - 2].rstrip(b"\xff").replace(b"\xff", b"/")
                        name = (path + b"/" if path else b"") + name
                    packed -= ext
                    head += ext
                    next_ext = struct.unpack_from("<H", archive, off + ext - 2)[0]
                    off += ext
                    ext = next_ext
        elif level == 2:
            head = struct.unpack_from("<H", archive, pos)[0]
            stamp = struct.unpack_from("<I", archive, pos + 15)[0]
            crc = struct.unpack_from("<H", archive, pos + 21)[0]
            os_id = chr(archive[pos + 23])
            off = pos + 24
            name = b""
            directory = b""
            ext = struct.unpack_from("<H", archive, off)[0]
            off += 2
            while ext:
                kind = archive[off]
                if kind == 1:
                    name = archive[off + 1 : off + ext - 2]
                elif kind == 2:
                    directory = archive[off + 1 : off + ext - 2].replace(b"\xff", b"/")
                next_ext = struct.unpack_from("<H", archive, off + ext - 2)[0]
                off += ext
                ext = next_ext
            if directory and not directory.endswith(b"/"):
                directory += b"/"
            name = directory + name
        else:
            raise ValueError(f"LHA header level {level}")
        body = archive[pos + head : pos + head + packed]
        name, _, comment = name.partition(b"\0")  # Amiga LhA: the file comment follows the name
        yield Member(name.decode("latin-1"), method, body, size, crc, stamp, archive[pos + 19],
                     os_id, comment.decode("latin-1"), level)
        pos += head + packed


def unpack(method: bytes, body: bytes, size: int) -> bytes:
    if method in (b"-lh0-", b"-lhd-"):
        return body
    if method in DICT_BITS:
        return lh5_decode(body, size, DICT_BITS[method])
    raise ValueError(f"cannot unpack {method!r}")


def extract(archive: bytes, suffix: str) -> bytes:
    """The first member whose name ends with suffix, unpacked."""
    for name, method, body, size in entries(archive):
        if name.lower().endswith(suffix.lower()):
            return unpack(method, body, size)
    raise KeyError(suffix)


def extract_all(archive: bytes) -> dict[str, bytes]:
    """Every file member by its path in the archive; directories (-lhd-) left out."""
    return {name: unpack(method, body, size) for name, method, body, size in entries(archive)
            if method != b"-lhd-" and not name.endswith("/")}


# ---------------------------------------------------------------- writing

def _crc_table() -> list[int]:
    table = []
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
        table.append(c)
    return table


_CRC = _crc_table()


def crc16(data: bytes, crc: int = 0) -> int:
    """LHA's CRC-16 (the ARC one): of the file data and of a level 1/2 header."""
    for byte in data:
        crc = _CRC[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc


class _BitWriter:
    def __init__(self):
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, nbits: int, value: int) -> None:
        if nbits == 0:
            return
        self.acc = (self.acc << nbits) | (value & ((1 << nbits) - 1))
        self.n += nbits
        while self.n >= 8:
            self.n -= 8
            self.out.append((self.acc >> self.n) & 0xFF)
        self.acc &= (1 << self.n) - 1

    def bytes(self) -> bytes:
        if self.n:
            return bytes(self.out) + bytes([(self.acc << (8 - self.n)) & 0xFF])
        return bytes(self.out)


def _lengths(freq: list[int], limit: int = 16) -> list[int]:
    """Huffman code lengths of at most limit bits, the way LHA limits them; at least two symbols."""
    used = [s for s, f in enumerate(freq) if f]
    # Huffman depths, ties broken by creation order so the result never varies
    heap = [(freq[s], i, (s,)) for i, s in enumerate(used)]
    heapq.heapify(heap)
    depth = dict.fromkeys(used, 0)
    order = len(heap)
    while len(heap) > 1:
        f1, _, a = heapq.heappop(heap)
        f2, _, b = heapq.heappop(heap)
        for s in a + b:
            depth[s] += 1
        heapq.heappush(heap, (f1 + f2, order, a + b))
        order += 1
    count = [0] * (limit + 1)
    for s in used:
        count[min(depth[s], limit)] += 1
    total = sum(count[i] << (limit - i) for i in range(1, limit + 1))
    while total > 1 << limit:  # too deep: move leaves up, as LHA's count_len does
        count[limit] -= 1
        for i in range(limit - 1, 0, -1):
            if count[i]:
                count[i] -= 1
                count[i + 1] += 2
                break
        total -= 1
    lengths = [0] * len(freq)
    ranked = sorted(used, key=lambda s: (-freq[s], s))
    k = 0
    for bits in range(1, limit + 1):
        for _ in range(count[bits]):
            lengths[ranked[k]] = bits
            k += 1
    return lengths


def _codes(lengths: list[int]) -> list[int]:
    """Canonical codes, the order _table() reads them in."""
    codes = [0] * len(lengths)
    code = 0
    for bits in range(1, 17):
        for symbol, n in enumerate(lengths):
            if n == bits:
                codes[symbol] = code
                code += 1
        code <<= 1
    return codes


def _write_pt(out: _BitWriter, lengths: list[int], width: int, gap: int) -> None:
    n = len(lengths)
    while n > 0 and lengths[n - 1] == 0:
        n -= 1
    out.put(width, n)
    i = 0
    while i < n:
        k = lengths[i]
        i += 1
        if k <= 6:
            out.put(3, k)
        else:
            out.put(k - 3, (1 << (k - 3)) - 2)
        if i == gap:
            while i < 6 and lengths[i] == 0:
                i += 1
            out.put(2, (i - 3) & 3)


def _c_runs(c_len: list[int]):
    """The c lengths as t symbols with their extra bits: (symbol, extra width, extra value)."""
    n = len(c_len)
    while n > 0 and c_len[n - 1] == 0:
        n -= 1
    i = 0
    while i < n:
        k = c_len[i]
        i += 1
        if k:
            yield k + 2, 0, 0
            continue
        count = 1
        while i < n and c_len[i] == 0:
            i += 1
            count += 1
        if count <= 2:
            for _ in range(count):
                yield 0, 0, 0
        elif count <= 18:
            yield 1, 4, count - 3
        elif count == 19:
            yield 0, 0, 0
            yield 1, 4, 15
        else:
            yield 2, 9, count - 20


def _single(freq: list[int]) -> int | None:
    used = [s for s, f in enumerate(freq) if f]
    return used[0] if len(used) == 1 else (0 if not used else None)


def _lz77(data: bytes, window: int, chain: int = 96):
    """Literals (int) and matches (length, distance-1), greedy with one step of look-ahead."""
    n = len(data)
    head: dict[bytes, int] = {}
    prev = [-1] * n
    tokens: list = []

    def insert(p: int) -> None:
        if p + THRESHOLD <= n:
            key = data[p : p + THRESHOLD]
            prev[p] = head.get(key, -1)
            head[key] = p

    def longest(p: int) -> tuple[int, int]:
        limit = min(MAX_MATCH, n - p)
        if limit < THRESHOLD:
            return 0, 0
        best, where = 0, 0
        q = head.get(data[p : p + THRESHOLD], -1)
        tries = chain
        while q >= 0 and p - q <= window and tries:
            tries -= 1
            if data[q + best] == data[p + best] if best < limit else False:
                m = 0
                while m + 16 <= limit and data[q + m : q + m + 16] == data[p + m : p + m + 16]:
                    m += 16
                while m < limit and data[q + m] == data[p + m]:
                    m += 1
                if m > best:
                    best, where = m, q
                    if m == limit:
                        break
            q = prev[q]
        return (best, p - where - 1) if best >= THRESHOLD else (0, 0)

    p = 0
    pending = longest(0) if n else (0, 0)
    while p < n:
        length, dist = pending
        insert(p)
        if length:
            nxt = longest(p + 1) if p + 1 < n else (0, 0)
            if nxt[0] > length:
                tokens.append(data[p])
                p += 1
                pending = nxt
                continue
            tokens.append((length, dist))
            for k in range(p + 1, p + length):
                insert(k)
            p += length
        else:
            tokens.append(data[p])
            p += 1
        pending = longest(p) if p < n else (0, 0)
    return tokens


BLOCK = 0x4000  # tokens per block; LHA allows up to 0xFFFF


def lh5_encode(data: bytes, dict_bits: int = 13) -> bytes:
    """-lh5- (and with dict_bits 15/16 -lh6-/-lh7-): static Huffman blocks over LZ77."""
    np, pbit = dict_bits + 1, 4 if dict_bits <= 13 else 5
    tokens = _lz77(data, 1 << dict_bits)
    out = _BitWriter()
    for start in range(0, len(tokens), BLOCK):
        block = tokens[start : start + BLOCK]
        c_freq, p_freq = [0] * NC, [0] * np
        for t in block:
            if isinstance(t, int):
                c_freq[t] += 1
            else:
                c_freq[t[0] - THRESHOLD + 256] += 1
                p_freq[t[1].bit_length()] += 1
        out.put(16, len(block))
        c_one = _single(c_freq)
        if c_one is not None:
            out.put(5, 0)
            out.put(5, 0)
            out.put(9, 0)
            out.put(9, c_one)
            c_len, c_code = [0] * NC, [0] * NC
        else:
            c_len = _lengths(c_freq)
            c_code = _codes(c_len)
            runs = list(_c_runs(c_len))
            t_freq = [0] * NT
            for sym, _, _ in runs:
                t_freq[sym] += 1
            t_one = _single(t_freq)
            if t_one is not None:
                out.put(5, 0)
                out.put(5, t_one)
                t_len, t_code = [0] * NT, [0] * NT
            else:
                t_len = _lengths(t_freq)
                t_code = _codes(t_len)
                _write_pt(out, t_len, 5, 3)
            n = len(c_len)
            while n > 0 and c_len[n - 1] == 0:
                n -= 1
            out.put(9, n)
            for sym, width, extra in runs:
                out.put(t_len[sym], t_code[sym])
                out.put(width, extra)
        p_one = _single(p_freq)
        if p_one is not None:
            out.put(pbit, 0)
            out.put(pbit, p_one)
            p_len, p_code = [0] * np, [0] * np
        else:
            p_len = _lengths(p_freq)
            p_code = _codes(p_len)
            _write_pt(out, p_len, pbit, -1)
        for t in block:
            if isinstance(t, int):
                out.put(c_len[t], c_code[t])
                continue
            sym = t[0] - THRESHOLD + 256
            out.put(c_len[sym], c_code[sym])
            bits = t[1].bit_length()
            out.put(p_len[bits], p_code[bits])
            if bits > 1:
                out.put(bits - 1, t[1] - (1 << (bits - 1)))
    return out.bytes()


class Entry(NamedTuple):
    """One file to pack. path uses "/"; stamp is (year, month, day, hour, minute, second)."""
    path: str
    data: bytes
    stamp: tuple
    protection: int = 0  # Amiga bits hsparwed as in a FileInfoBlock: 0 is ----rwed
    comment: str = ""


def dos_time(stamp: tuple) -> int:
    year, month, day, hour, minute, second = stamp
    if not 1980 <= year <= 2107:
        raise ValueError(f"LHA dates run from 1980 to 2107, not {year}")
    return (year - 1980) << 25 | month << 21 | day << 16 | hour << 11 | minute << 5 | second // 2


def _header(entry: Entry, method: bytes, packed: int, crc: int) -> bytes:
    parts = entry.path.split("/")
    if any(not p for p in parts):
        raise ValueError(f"empty part in {entry.path!r}")
    name = parts[-1].encode("latin-1")
    if entry.comment:
        comment = entry.comment.encode("latin-1")
        if len(comment) > 79 or b"\0" in comment or b"\n" in comment:
            raise ValueError(f"comment of {entry.path} too long or with NUL/newline")
        name += b"\0" + comment
    if len(name) > 230:
        raise ValueError(f"name and comment of {entry.path} too long")
    exts = []
    if len(parts) > 1:
        directory = b"\xff".join(p.encode("latin-1") for p in parts[:-1]) + b"\xff"
        exts.append(b"\x02" + directory)
        exts.append(b"\x00\x00\x00")  # header CRC, filled in below; LhA adds it with a path
    ext_total = sum(len(e) + 2 for e in exts)
    base = bytearray(method + struct.pack("<IIIBB", packed + ext_total, len(entry.data), dos_time(entry.stamp),
                                         entry.protection & 0xFF, 1))
    base += bytes([len(name)]) + name + struct.pack("<H", crc) + b"A"
    # sizes chain: base ends with the size of the first extension, each extension with the next one's
    sizes = [len(e) + 2 for e in exts] + [0]
    base += struct.pack("<H", sizes[0])
    head = bytearray([len(base), sum(base) & 0xFF]) + base
    for k, ext in enumerate(exts):
        head += ext + struct.pack("<H", sizes[k + 1])
    if exts:
        at = len(head) - 4  # the CRC field of the last extension, 00 crc crc 00 00
        head[at : at + 2] = struct.pack("<H", crc16(bytes(head)))
    return bytes(head)


def pack(entries_: list[Entry], method: bytes = b"-lh5-") -> bytes:
    """An LHA archive of entries in the order given, level 1 headers as the Amiga's LhA writes."""
    out = bytearray()
    for entry in entries_:
        crc = crc16(entry.data)
        body, how = entry.data, b"-lh0-"
        if method == b"-lh5-" and entry.data:
            packed = lh5_encode(entry.data)
            if len(packed) < len(entry.data):
                body, how = packed, method
        out += _header(entry, how, len(body), crc) + body
    out += b"\0"
    return bytes(out)
