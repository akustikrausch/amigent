"""Disk images and incremental disk backups, read from a running Amiga.

An image is the raw blocks of a whole unit (with its RDB, as WinUAE opens a
hardfile) or of one partition, in a file on the PC, with a JSON manifest next
to it (image path + ".json"). The manifest says what the image is (machine,
device, unit, byte range, partition table) and holds a checksum per group of
blocks and the SHA-256 of the whole image. While a copy runs, the manifest has
"complete": false and doubles as the state a broken copy goes on from.

The store keeps every group once, content-addressed by its SHA-256 and packed,
across backups, partitions and machines, with a manifest per backup under the
machine's ID. Any backup can be written out as a full image again.

Nothing here writes to the Amiga: the Amiga side is RAWREAD and BLOCKSUM.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import struct
import threading
import time
import zlib
from pathlib import Path

from . import disks, paths
from .errors import AmigaError

FORMAT = "amigent-disk-image/1"
GROUP = 64 * 1024  # bytes per group: the unit of checksums, fetching and the store
BATCH = 32 << 20  # bytes per BLOCKSUM request: short enough to let other tools in between
SAVE_EVERY = 20.0  # seconds between two saves of a running copy's manifest
ROUNDS = 2  # re-read passes for groups that changed during the copy
PACE = 0.25  # rest this share of each request's time, so the Amiga stays usable
RETRIES = (5, 15, 30)  # seconds to wait before trying again after a lost link
ZERO_SHA: dict[int, str] = {}


def now_text() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def zero_sha(size: int) -> str:
    if size not in ZERO_SHA:
        ZERO_SHA[size] = hashlib.sha256(bytes(size)).hexdigest()
    return ZERO_SHA[size]


def root() -> Path:
    """The disk store under the Amigent config folder."""
    return paths.FOLDER / "disks"


class Stopped(AmigaError):
    """The copy was asked to stop; its manifest is saved and it can go on later."""


# ---- free blocks of OFS and FFS -----------------------------------------------


def ffs_free(read, offset: int, length: int, block_size: int, reserved: int, dostype: int) \
        -> tuple[list[tuple[int, int]], str]:
    """Byte ranges (absolute on the unit) the file system marks free, and a note.

    read(offset, length) reads the unit. Any doubt (a bad checksum, a bitmap
    marked not valid, pointers out of range) means no ranges: copy it all."""
    bs = block_size
    if bs < 512 or bs % 512 or length < bs * 4:
        return [], "block size not usable"
    count = length // bs
    reserved = reserved or 2
    boot = read(offset, 512)
    if boot[:4] != dostype.to_bytes(4, "big"):
        return [], "the boot block does not carry the file system's DosType (not formatted?)"
    longs_per = bs // 4
    root_block = (count - 1 + reserved) // 2
    raw = read(offset + root_block * bs, bs)
    r = struct.unpack(f">{longs_per}I", raw)
    if r[0] != 2 or r[-1] != 1 or sum(r) & 0xFFFFFFFF:
        return [], "the root block is not where it should be or is damaged"
    if r[longs_per - 50] != 0xFFFFFFFF:
        return [], "the bitmap is marked not valid (being written, or the disk needs validating)"
    pages = [p for p in r[longs_per - 49:longs_per - 24] if p]
    ext = r[longs_per - 24]
    bits = count - reserved
    per_map = (longs_per - 1) * 32
    need = -(-bits // per_map)
    seen = set()
    while len(pages) < need and ext:
        if ext in seen or not reserved <= ext < count:
            return [], "the bitmap extension chain is damaged"
        seen.add(ext)
        e = struct.unpack(f">{longs_per}I", read(offset + ext * bs, bs))
        pages.extend(p for p in e[:-1] if p)
        ext = e[-1]
    if len(pages) < need:
        return [], "the bitmap is shorter than the partition"
    ranges: list[tuple[int, int]] = []
    start = None
    block = reserved
    for page in pages[:need]:
        if not reserved <= page < count:
            return [], "a bitmap block lies outside the partition"
        m = struct.unpack(f">{longs_per}I", read(offset + page * bs, bs))
        if sum(m) & 0xFFFFFFFF:
            return [], "a bitmap block is damaged"
        for word in m[1:]:
            for bit in range(32):
                if block >= count:
                    break
                free = word >> bit & 1
                if free and start is None:
                    start = block
                elif not free and start is not None:
                    ranges.append((offset + start * bs, offset + block * bs))
                    start = None
                block += 1
    if start is not None:
        ranges.append((offset + start * bs, offset + count * bs))
    return ranges, ""


def free_in(ranges: list[tuple[int, int]], a: int, b: int) -> bool:
    """[a, b) lies inside one of the sorted, merged ranges."""
    lo, hi = 0, len(ranges)
    while lo < hi:
        mid = (lo + hi) // 2
        if ranges[mid][1] <= a:
            lo = mid + 1
        else:
            hi = mid
    return lo < len(ranges) and ranges[lo][0] <= a and b <= ranges[lo][1]


# ---- what to copy ---------------------------------------------------------------


def resolve(map_: list, target: str) -> dict:
    """A partition name (DH0, DH0:) or a unit (scsi.device:0, 'scsi.device unit 0') -> the target."""
    t = target.strip()
    unit_match = re.fullmatch(r"(.+?\.device)\s*(?:[:/,]|\s+unit\s+|\s+)\s*(\d+)", t, re.I)
    for d in map_:
        if d.error:
            continue
        if unit_match and unit_match[1].lower() == d.device.lower() and int(unit_match[2]) == d.unit:
            return _target(d, None)
    name = t.rstrip(":").upper()
    hits = [(d, p) for d in map_ if not d.error for p in d.partitions if p.name.upper() == name]
    if len(hits) > 1:
        raise AmigaError(f"{target} names more than one partition; give the unit instead")
    if hits:
        return _target(*hits[0])
    raise AmigaError(f"no disk or partition {target!r}; amiga_disks lists them")


def _target(d, p) -> dict:
    if not d.size and p is None:
        raise AmigaError(f"{d.label} does not tell its size")
    offset, length = (0, d.size) if p is None else (p.offset, p.length)
    if offset % d.sector or length % d.sector or length <= 0:
        raise AmigaError(f"{p.name if p else d.label} does not lie on whole {d.sector}-byte blocks")
    if d.size and offset + length > d.size:
        raise AmigaError(f"{p.name} ends past the end of the disk; not copied")
    inside = [q for q in d.partitions if offset <= q.offset and q.end <= offset + length and q.length]
    return {"device": d.device, "unit": d.unit, "sector": d.sector, "offset": offset, "length": length,
            "scope": "disk" if p is None else "partition", "partition": p.name if p else None,
            "name": p.name if p else f"{d.device.rsplit('.', 1)[0]}-{d.unit}",
            "partitions": [q.as_dict(offset, offset + length) for q in d.partitions],
            "ffs": [{"name": q.name, "offset": q.offset, "length": q.length, "block_size": q.block_size,
                     "reserved": q.geometry.reserved, "dostype": q.dostype}
                    for q in inside if q.geometry and disks.is_ffs(q.dostype)]}


# ---- the store -------------------------------------------------------------------


class Store:
    """Groups once each (packed, by SHA-256), and a manifest per backup and machine."""

    def __init__(self, folder: Path | None = None):
        self.folder = folder or root()

    def _group(self, sha: str) -> Path:
        return self.folder / "groups" / sha[:2] / sha

    def has(self, sha: str) -> bool:
        return self._group(sha).exists()

    def put(self, data: bytes, sha: str | None = None) -> str:
        sha = sha or hashlib.sha256(data).hexdigest()
        path = self._group(sha)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(zlib.compress(data, 1))
            os.replace(tmp, path)
        return sha

    def get(self, sha: str) -> bytes:
        try:
            data = zlib.decompress(self._group(sha).read_bytes())
        except (OSError, zlib.error) as e:
            raise AmigaError(f"group {sha[:12]} is missing or damaged in the store: {e}") from e
        if hashlib.sha256(data).hexdigest() != sha:
            raise AmigaError(f"group {sha[:12]} in the store does not match its checksum")
        return data

    def machine(self, mid: str) -> Path:
        return self.folder / "machines" / paths.safe(mid)

    def partial(self, mid: str, name: str, offset: int, length: int) -> Path:
        return self.machine(mid) / "partial" / f"{paths.safe(name)}-{offset:x}-{length:x}.json"

    def save_backup(self, mid: str, manifest: dict) -> str:
        stamp = manifest["created"].replace(":", "").replace("-", "")
        base = f"{stamp}-{paths.safe(manifest['name'])}"
        folder = self.machine(mid) / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        bid, n = base, 1
        while (folder / f"{bid}.json").exists():
            n += 1
            bid = f"{base}-{n}"
        manifest = dict(manifest, id=bid)
        write_json(folder / f"{bid}.json", manifest)
        return bid

    def backups(self, mid: str) -> list[dict]:
        folder = self.machine(mid) / "backups"
        out = []
        for path in sorted(folder.glob("*.json")) if folder.exists() else []:
            try:
                out.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                continue
        return sorted(out, key=lambda m: (m.get("created", ""), m.get("id", "")))

    def backup(self, mid: str, bid: str) -> dict:
        found = [m for m in self.backups(mid) if m["id"] == bid or m["id"].startswith(bid)]
        if not found:
            raise AmigaError(f"no backup {bid!r} of this Amiga; amiga_disk_history lists them")
        if len(found) > 1 and not any(m["id"] == bid for m in found):
            raise AmigaError(f"{bid!r} fits more than one backup; give more of its name")
        return next((m for m in found if m["id"] == bid), found[0])

    def index(self) -> dict[tuple[int, str], str]:
        """(size, Amiga checksum) -> SHA-256 of every group the store holds."""
        out: dict[tuple[int, str], str] = {}
        machines = self.folder / "machines"
        if not machines.exists():
            return out
        for path in list(machines.glob("*/backups/*.json")) + list(machines.glob("*/partial/*.json")):
            try:
                m = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            for i, g in enumerate(m.get("groups") or []):
                if g and g.get("sum") and not g.get("skipped"):
                    out[(group_size(m, i), g["sum"])] = g["sha256"]
        return out

    def referenced(self) -> set[str]:
        machines = self.folder / "machines"
        out: set[str] = set()
        for path in (list(machines.glob("*/backups/*.json")) + list(machines.glob("*/partial/*.json"))
                     if machines.exists() else []):
            try:
                m = json.loads(path.read_text())
            except (OSError, ValueError):
                return set(self._all())  # unreadable: keep everything rather than guess
            out.update(g["sha256"] for g in m.get("groups") or [] if g and not g.get("skipped"))
        return out

    def _all(self):
        folder = self.folder / "groups"
        for path in folder.glob("*/*") if folder.exists() else []:
            if not path.name.endswith(".tmp"):
                yield path.name

    def gc(self) -> tuple[int, int]:
        """Groups no backup needs any more go: (count, bytes on the PC)."""
        keep = self.referenced()
        n = size = 0
        for sha in list(self._all()):
            if sha not in keep:
                path = self._group(sha)
                size += path.stat().st_size
                path.unlink()
                n += 1
        return n, size

    def prune(self, mid: str, keep: int = 0, days: float = 0, now: float | None = None) -> list[str]:
        """Older backups go, per disk or partition; the newest of each always stays."""
        now = time.time() if now is None else now
        gone = []
        by_target: dict[tuple, list[dict]] = {}
        for m in self.backups(mid):
            by_target.setdefault((m["device"], m["unit"], m["offset"], m["length"]), []).append(m)
        for items in by_target.values():
            items.sort(key=lambda m: m["created"])
            for k, m in enumerate(items[:-1]):
                old = days and _age_days(m["created"], now) > days
                many = keep and len(items) - k > keep
                if old or many:
                    (self.machine(mid) / "backups" / f"{m['id']}.json").unlink(missing_ok=True)
                    gone.append(m["id"])
        return gone


def _age_days(created: str, now: float) -> float:
    try:
        t = _dt.datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc)
    except ValueError:
        return 0.0
    return (now - t.timestamp()) / 86400


def group_size(m: dict, i: int) -> int:
    g = m["group_size"]
    return min(g, m["length"] - i * g)


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, separators=(",", ":")))
    os.replace(tmp, path)


# ---- the copy ----------------------------------------------------------------------


class Imager:
    """One copy of a target, into an image file, the store, or both.

    amiga has raw_read(device, unit, offset, length) and
    block_sums(device, unit, offset, length, group); errors with code None
    are a lost link and are tried again, others end the copy. All state is in
    the manifest, so a new Imager on the same target goes on where one stopped.
    """

    def __init__(self, amiga, target: dict, machine: dict, *, image: Path | None = None,
                 store: Store | None = None, group: int = GROUP, skip_free: bool = True,
                 rounds: int = ROUNDS, pace: float = PACE, sleep=time.sleep, clock=time.monotonic,
                 stop: threading.Event | None = None, batch: int = BATCH, retries=RETRIES):
        if image is None and store is None:
            raise AmigaError("an image file, the store, or both")
        if group % target["sector"] or not 4096 <= group <= 1 << 20:
            raise AmigaError(f"the group size must be whole blocks of {target['sector']} bytes, 4 KB to 1 MB")
        self.amiga, self.target, self.machine = amiga, target, machine
        self.image, self.store = image, store
        self.group, self.skip_free, self.rounds, self.pace = group, skip_free, rounds, pace
        self.sleep, self.clock, self.stop = sleep, clock, stop or threading.Event()
        self.batch = max(1, min(batch // group, 16384))
        self.retries = retries
        self.manifest_path = (Path(str(image) + ".json") if image is not None
                              else store.partial(machine["id"], target["name"], target["offset"],
                                                 target["length"]))
        self.status = {"phase": "starting", "done": 0, "total": target["length"], "fetched": 0,
                       "started": clock(), "note": ""}
        self.m: dict = {}
        self._saved = clock()
        self._file = None
        self._wire_time = 0.0
        self._resumed = False

    # amiga calls, paced and tried again after a lost link

    def _call(self, fn, *args):
        for wait in (*self.retries, None):
            if self.stop.is_set():
                raise Stopped("stopped; run it again to go on")
            start = self.clock()
            try:
                result = fn(*args)
            except AmigaError as e:
                if e.code is not None or wait is None:
                    raise
                self.status["note"] = f"link lost ({e}); trying again in {wait} s"
                self.sleep(wait)
                continue
            spent = self.clock() - start
            self._wire_time += spent
            if self.pace:
                self.sleep(spent * self.pace)
            self.status["note"] = ""
            return result
        raise AmigaError("unreachable")

    def _read(self, offset: int, length: int) -> bytes:
        t = self.target
        out = bytearray()
        while length > 0:
            n = min(length, 1 << 20)
            out += self._call(self.amiga.raw_read, t["device"], t["unit"], offset, n)
            offset += n
            length -= n
        return bytes(out)

    def _sums(self, first: int, last: int) -> list[str]:
        """Sums of groups first..last (inclusive) as the Amiga sees them now."""
        t, out = self.target, []
        i = first
        while i <= last:
            j = min(last, i + self.batch - 1)
            a = t["offset"] + i * self.group
            b = min(t["offset"] + (j + 1) * self.group, t["offset"] + t["length"])
            out += self._call(self.amiga.block_sums, t["device"], t["unit"], a, b - a, self.group)
            i = j + 1
        return out

    # the manifest

    def _new(self) -> dict:
        t, count = self.target, -(-self.target["length"] // self.group)
        return {"format": FORMAT, "machine": self.machine, "device": t["device"], "unit": t["unit"],
                "block_size": t["sector"], "scope": t["scope"], "partition": t["partition"],
                "name": t["name"], "offset": t["offset"], "length": t["length"],
                "partitions": t["partitions"], "group_size": self.group, "groups": [None] * count,
                "image": self.image.name if self.image else None, "sha256": None,
                "consistent": None, "complete": False, "created": now_text(), "free": None,
                "free_notes": [], "rounds": 0}

    def _load(self) -> dict:
        try:
            m = json.loads(self.manifest_path.read_text())
        except (OSError, ValueError):
            return self._new()
        t = self.target
        same = (m.get("format") == FORMAT and not m.get("complete") and m.get("device") == t["device"]
                and m.get("unit") == t["unit"] and m.get("offset") == t["offset"]
                and m.get("length") == t["length"] and m.get("group_size") == self.group
                and (m.get("machine") or {}).get("id") == self.machine["id"])
        if not same:
            return self._new()
        self.status["note"] = "going on from where the last copy stopped"
        self._resumed = True
        return m

    def _save(self, force: bool = False) -> None:
        if force or self.clock() - self._saved >= SAVE_EVERY:
            if self._file:
                self._file.flush()
            write_json(self.manifest_path, self.m)
            self._saved = self.clock()

    def _write(self, i: int, data: bytes) -> None:
        if self._file:
            self._file.seek(i * self.group)
            self._file.write(data)

    def _span(self, i: int) -> tuple[int, int]:
        a = self.target["offset"] + i * self.group
        return a, min(a + self.group, self.target["offset"] + self.target["length"])

    def _free(self) -> tuple[list[tuple[int, int]], list[str]]:
        ranges, notes = [], []
        for p in self.target["ffs"]:
            try:
                got, why = ffs_free(self._read, p["offset"], p["length"], p["block_size"],
                                    p["reserved"], p["dostype"])
            except AmigaError as e:
                if e.code is None:
                    raise
                got, why = [], str(e)
            if why:
                notes.append(f"{p['name']}: all blocks copied, {why}")
            ranges.extend(got)
        ranges.sort()
        merged: list[tuple[int, int]] = []
        for a, b in ranges:
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        return merged, notes

    def _fetch(self, i: int) -> dict:
        a, b = self._span(i)
        data = self._read(a, b - a)
        sha = hashlib.sha256(data).hexdigest()
        if self.store:
            self.store.put(data, sha)
        self._write(i, data)
        self.status["fetched"] += len(data)
        return {"sum": disks.group_sum(data), "sha256": sha, "skipped": False}

    def run(self) -> dict:
        try:
            return self._run()
        finally:
            if self._file:
                self._file.close()
                self._file = None

    def _run(self) -> dict:
        self.m = m = self._load()
        if self.image is not None and self.image.exists() and not self._resumed:
            raise AmigaError(f"{self.image} is there already and is not a copy that stopped halfway; "
                             "choose another path or delete it first")
        if self.image is not None:
            self.image.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(self.image, "r+b" if self.image.exists() else "w+b")
            self._file.truncate(self.target["length"])
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        groups = m["groups"]
        if self.skip_free and m["free"] is None:
            self.status["phase"] = "reading the bitmaps of free blocks"
            free, m["free_notes"] = self._free()
            m["free"] = [list(r) for r in free]
            self._save(force=True)
        free = [tuple(r) for r in m["free"] or []] if self.skip_free else []
        index = self.store.index() if self.store else {}
        self.status["phase"] = "copying"
        self.status["done"] = sum(self._span(i)[1] - self._span(i)[0] for i, g in enumerate(groups) if g)
        try:
            for start in range(0, len(groups), self.batch):
                todo = [i for i in range(start, min(start + self.batch, len(groups))) if groups[i] is None]
                if not todo:
                    continue
                sums = None
                need = [i for i in todo if not free_in(free, *self._span(i))]
                if index and need:
                    got = self._sums(need[0], need[-1])
                    sums = {i: got[i - need[0]] for i in need}
                for i in todo:
                    a, b = self._span(i)
                    if free_in(free, a, b):
                        groups[i] = {"sum": None, "sha256": zero_sha(b - a), "skipped": True}
                        self._write(i, bytes(b - a))
                    else:
                        sha = index.get((b - a, sums[i])) if sums else None
                        data = self.store.get(sha) if sha and self.store.has(sha) else None
                        if data is not None and disks.group_sum(data) == sums[i]:
                            groups[i] = {"sum": sums[i], "sha256": sha, "skipped": False}
                            self._write(i, data)
                        else:
                            groups[i] = self._fetch(i)
                    self.status["done"] += b - a
                    self._save()
                    if self.stop.is_set():
                        raise Stopped("stopped; run it again to go on")
            m["consistent"] = self._settle(free)
            self.status["phase"] = "checking the whole image"
            m["sha256"] = self._whole()
            m["complete"] = True
            m["finished"] = now_text()
            m["skipped_bytes"] = sum(self._span(i)[1] - self._span(i)[0]
                                     for i, g in enumerate(groups) if g["skipped"])
            m["fetched_bytes"] = self.status["fetched"]
            self._save(force=True)
            if self.store:
                m["id"] = self.store.save_backup(self.machine["id"], m)
                if self.image is not None:
                    self._save(force=True)
                else:
                    self.manifest_path.unlink(missing_ok=True)
            self.status["phase"] = "done"
            return m
        except BaseException:
            self._save(force=True)  # a full PC disk may refuse this too; the copy goes on from older state
            raise

    def _settle(self, free: list) -> bool:
        """Groups that changed during the copy are read again; True once a full check finds none."""
        groups = self.m["groups"]
        for round_ in range(self.rounds + 1):
            self.status["phase"] = "checking for changes made during the copy"
            now = self._sums(0, len(groups) - 1)
            if any(g["skipped"] for g in groups) and self.target["ffs"]:
                free_now, _ = self._free()
            else:
                free_now = free
            changed = [i for i, g in enumerate(groups)
                       if (not g["skipped"] and now[i] != g["sum"])
                       or (g["skipped"] and not free_in(free_now, *self._span(i)))]
            self.m["rounds"] = round_
            self.m["changed"] = len(changed)
            if not changed:
                return True
            if round_ == self.rounds:
                return False
            self.status["phase"] = f"reading {len(changed)} changed groups again"
            for i in changed:
                groups[i] = self._fetch(i)
            self._save(force=True)
        return False

    def _whole(self) -> str:
        h = hashlib.sha256()
        if self._file:
            self._file.flush()
            self._file.seek(0)
            while chunk := self._file.read(1 << 20):
                h.update(chunk)
            return h.hexdigest()
        for i, g in enumerate(self.m["groups"]):
            a, b = self._span(i)
            h.update(bytes(b - a) if g["skipped"] else self.store.get(g["sha256"]))
        return h.hexdigest()

    def progress(self) -> str:
        s = self.status
        spent = max(self.clock() - s["started"], 1e-6)
        rate = s["fetched"] / spent
        left = s["total"] - s["done"]
        eta = ""
        if s["done"] and s["phase"] == "copying":
            per = spent / max(s["done"], 1)
            eta = f", about {_duration(left * per)} left"
        return (f"{s['phase']}: {_size(s['done'])} of {_size(s['total'])} "
                f"({100 * s['done'] // max(s['total'], 1)}%), {_size(s['fetched'])} over the line at "
                f"{_size(rate)}/s{eta}" + (f"; {s['note']}" if s["note"] else ""))


def _size(n: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _duration(s: float) -> str:
    if s < 90:
        return f"{s:.0f} s"
    if s < 5400:
        return f"{s / 60:.0f} min"
    return f"{s / 3600:.1f} h"


def summary(m: dict, path: Path | None = None) -> str:
    """The end of a copy, for the AI agent."""
    lines = [f"{m['name']} ({m['device']} unit {m['unit']}, {_size(m['length'])}) "
             + (f"into {path}" if path else f"into the store as backup {m.get('id')}")]
    lines.append(f"{_size(m.get('fetched_bytes', 0))} came over the line, {_size(m.get('skipped_bytes', 0))} "
                 "of free blocks left out (zeros in the image)")
    if m["consistent"]:
        lines.append("consistent: a last check over the whole range found every group as copied")
    else:
        lines.append(f"NOT consistent: {m.get('changed', '?')} groups still changed while it was copied; "
                     "close programs that write to it and run it again")
    lines += [f"Note: {n}" for n in m.get("free_notes") or []]
    lines.append(f"SHA-256 {m['sha256']}")
    if path:
        lines.append(f"manifest {path}.json")
    return "\n".join(lines)


# ---- history ------------------------------------------------------------------------


def changed_groups(a: dict, b: dict) -> list[int]:
    if (a["offset"], a["length"], a["group_size"]) != (b["offset"], b["length"], b["group_size"]):
        raise AmigaError("these two backups are not of the same disk area with the same group size")
    return [i for i, (x, y) in enumerate(zip(a["groups"], b["groups"]))
            if x["sha256"] != y["sha256"]]


def ranges_of(indices: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for i in indices:
        if out and out[-1][1] == i:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return out


def compare_text(a: dict, b: dict) -> str:
    changed = changed_groups(a, b)
    if not changed:
        return f"{a['id']} and {b['id']}: no group differs"
    g = a["group_size"]
    lines = [f"{len(changed)} of {len(a['groups'])} groups differ ({_size(len(changed) * g)})"]
    hits: dict[str, int] = {}
    for i in changed:
        start = a["offset"] + i * g
        for p in a["partitions"]:
            if p["offset"] <= start < p["offset"] + p["length"]:
                hits[p["name"]] = hits.get(p["name"], 0) + 1
    if hits:
        lines.append("by partition: " + ", ".join(f"{k} {v}" for k, v in sorted(hits.items())))
    spans = ranges_of(changed)
    shown = ", ".join(f"bytes {_size(a['offset'] + s * g)}-{_size(a['offset'] + e * g)}" for s, e in spans[:12])
    lines.append("where: " + shown + (f" and {len(spans) - 12} more" if len(spans) > 12 else ""))
    return "\n".join(lines)


class StoreSource:
    """A backup read like an image file, group by group from the store, without writing it out.

    It has what hdimage.Source has: size, read(offset, n) and close()."""

    def __init__(self, store: Store, m: dict, keep: int = 64):
        self.store, self.m, self.size = store, m, m["length"]
        self.keep = keep
        self._cache: dict[int, bytes] = {}

    def _group(self, i: int) -> bytes:
        if i not in self._cache:
            g = self.m["groups"][i]
            data = bytes(group_size(self.m, i)) if g["skipped"] else self.store.get(g["sha256"])
            if len(self._cache) >= self.keep:
                self._cache.pop(next(iter(self._cache)))
            self._cache[i] = data
        return self._cache[i]

    def read(self, offset: int, n: int) -> bytes:
        from .hdimage import ImageError
        if offset < 0 or offset + n > self.size:
            raise ImageError(f"bytes {offset}..{offset + n} are outside the backup ({self.size} bytes)")
        g, out = self.m["group_size"], bytearray()
        while n > 0:
            i, at = divmod(offset, g)
            piece = self._group(i)[at:at + n]
            out += piece
            offset += len(piece)
            n -= len(piece)
        return bytes(out)

    def close(self) -> None:
        self._cache.clear()


def file_changes(store: Store, a: dict, b: dict, limit: int = 200) -> list[str]:
    """Which files differ between two backups, for every partition with a changed group.

    Read through hdimage, so every file system it reads works here; others say why
    not. Files are compared by type, size, date and protection, not by content."""
    from . import hdimage
    changed = changed_groups(a, b)
    if not changed:
        return []
    g = a["group_size"]
    src_a, src_b = StoreSource(store, a), StoreSource(store, b)
    stem = a.get("partition") or "" if a.get("scope") == "partition" else ""
    try:
        parts_a = {p.name.lower(): p for p in hdimage.find_partitions(src_a, stem, a)}
        parts_b = {p.name.lower(): p for p in hdimage.find_partitions(src_b, stem, b)}
    except hdimage.ImageError as e:
        return [f"files not compared: {e}"]
    lines = []
    for key, pa in parts_a.items():
        pb = parts_b.get(key)
        if pb is None or not any(pa.offset <= i * g + g - 1 and i * g < pa.offset + pa.length for i in changed):
            continue
        try:
            before = hdimage.snapshot(hdimage.Volume(src_a, pa), crc=False)
            after = hdimage.snapshot(hdimage.Volume(src_b, pb), crc=False)
        except hdimage.ImageError as e:
            lines.append(f"{pa.name}: files not compared: {e}")
            continue
        report = hdimage.report(hdimage.compare(before, after), a["id"], b["id"], limit)
        lines.append(f"{pa.name}: " + report[0])
        lines += ["  " + line for line in report[1:]]
    return lines


def rebuild(store: Store, m: dict, path: Path) -> str:
    """A backup as a full image file again, with its manifest; the SHA-256 is checked."""
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "wb") as f:
        for i, g in enumerate(m["groups"]):
            size = group_size(m, i)
            data = bytes(size) if g["skipped"] else store.get(g["sha256"])
            f.write(data)
            h.update(data)
    if h.hexdigest() != m["sha256"]:
        tmp.unlink(missing_ok=True)
        raise AmigaError("the rebuilt image does not match the backup's SHA-256")
    os.replace(tmp, path)
    write_json(Path(str(path) + ".json"), dict(m, image=path.name))
    return h.hexdigest()


def verify(store: Store, m: dict, now_sums: list[str] | None = None) -> str:
    """Every group read back from the store and checked; with now_sums, what changed on the Amiga since."""
    bad, h = [], hashlib.sha256()
    for i, g in enumerate(m["groups"]):
        size = group_size(m, i)
        try:
            data = bytes(size) if g["skipped"] else store.get(g["sha256"])
        except AmigaError:
            bad.append(i)
            data = bytes(size)
        h.update(data)
    lines = []
    if bad or h.hexdigest() != m["sha256"]:
        lines.append(f"DAMAGED: {len(bad)} groups missing or wrong in the store; the image would not "
                     "match its SHA-256")
    else:
        lines.append(f"{m['id']}: all {len(m['groups'])} groups read back, SHA-256 matches")
    if now_sums is not None:
        diff = [i for i, (g, s) in enumerate(zip(m["groups"], now_sums)) if not g["skipped"] and g["sum"] != s]
        lines.append(f"on the Amiga now, {len(diff)} groups differ from this backup "
                     f"({_size(len(diff) * m['group_size'])})" if diff
                     else "on the Amiga now, every copied group is as in this backup")
    return "\n".join(lines)


def history_text(items: list[dict]) -> str:
    if not items:
        return "no backups of this Amiga yet; amiga_disk_image makes one"
    lines = []
    for m in items:
        flag = "" if m.get("consistent") else ", not consistent"
        lines.append(f"{m['id']}: {m['name']} ({m['device']} unit {m['unit']}), {_size(m['length'])}, "
                     f"{m['created']}, {_size(m.get('fetched_bytes', 0))} fetched{flag}")
    return "\n".join(lines)
