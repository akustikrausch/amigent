"""A copy to the Amiga, shown before it starts (#75); it changes nothing.

The plan says per file whether it is new, changed, unchanged or newer on the
Amiga, which names the Amiga cannot take, what gets overwritten, the room it
needs and has, and how long the line will take. It costs few round trips: one
batch with STAT, TREE (or DIR level by level before amigentd 1.3.0), VOLUMES
and SYSINFO, then one batch of CRCs for files of the same size and cheap
probes for files that a program holds.

A plan gets a token. Carrying it out looks again first (local sizes and dates,
the Amiga's entries for the files concerned) and stops when anything moved.
"""

from __future__ import annotations

import math
import secrets
import threading
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import disks, files, pace
from .channel import (LOADED_PROTOCOL, PACK_PROTOCOL, READ, SYSINFO, VOLUMES, AmigaChannel, Request, _read_blob,
                      _read_text)
from .client import join_path
from .errors import AmigaError

NAME_MAX = 30  # characters in a name on OFS and FFS
PFS_NAME = 31  # PFS3 as set up by default
LONG_NAME = 107  # the long-name kinds of FFS (DOS\6, DOS\7) and SFS
FAT_NAME = 255
PLAN_LIFE = 3600.0  # seconds a plan can be carried out
PLANS_KEPT = 32
TIME_SLACK = 2.0  # seconds: FAT keeps dates to 2 s
SAMPLE = 256 << 10  # bytes per file packed to guess the packed size
SAMPLE_ALL = 8 << 20  # bytes packed at most for that guess
IN_USE = 202  # ERROR_OBJECT_IN_USE
PROBES = 200  # in-use probes per plan at most
FFS_POINTERS = 72  # data block pointers per header block at 512 bytes


class PlanError(AmigaError):
    """The plan says no; the Amiga is fine (code -1, so nobody retries on a new link)."""

    def __init__(self, message: str):
        super().__init__(message, -1)


class PlanChanged(PlanError):
    """Something moved between the preview and the copy; what moved is the message."""


@dataclass
class Local:
    """One file to send: below the source as rel, or the file itself."""
    rel: str
    size: int
    mtime: float  # seconds since the epoch
    path: Path | None = None  # on this PC; None for what the remote desktop holds
    crc: int | None = None

    def crc32(self) -> int | None:
        if self.crc is None and self.path is not None:
            self.crc = files.crc_of(self.path)
        return self.crc


@dataclass
class Item:
    rel: str
    full: str
    size: int
    state: str = "new"  # new, changed, same, newer
    amiga_size: int | None = None
    amiga_date: str = ""
    amiga_name: str = ""
    notes: list[str] = field(default_factory=list)
    problem: str = ""  # why it cannot go as it is
    guarded: bool = False  # an open installation copies the old one aside first
    wire: int = 0  # bytes on the line, guessed
    codes: list[str] = field(default_factory=list)  # the notes as words for the remote desktop
    long_parts: list[str] = field(default_factory=list)  # parts of the name over 30 characters
    problem_code: str = ""

    def note(self, code: str, text: str) -> None:
        self.codes.append(code)
        self.notes.append(text)

    def stop(self, code: str, text: str) -> None:
        if not self.problem:
            self.problem, self.problem_code = text, code

    @property
    def sends(self) -> bool:
        return self.state != "same"

    @property
    def overwrites(self) -> bool:
        return self.state in ("changed", "newer")

    def to_dict(self) -> dict:
        return {"rel": self.rel, "path": self.full, "size": self.size, "state": self.state,
                "amiga_size": self.amiga_size, "amiga_date": self.amiga_date,
                "notes": self.notes, "codes": self.codes, "problem": self.problem,
                "problem_code": self.problem_code, "guarded": self.guarded}


@dataclass
class Plan:
    token: str
    target: str
    source: str
    items: list[Item]
    folders: list[str]  # Amiga folders to make, parents first
    problems: list[str]  # for the whole copy
    volume: str = ""
    free: int | None = None
    block: int = 512
    line_kbs: float = 0.0
    packed: bool = False
    created: float = 0.0
    local: dict = field(default_factory=dict)  # rel -> (size, mtime) when planned
    remote: dict = field(default_factory=dict)  # Amiga path (lower) -> (type, size, date) or None
    locals_: dict = field(default_factory=dict)  # rel -> Local
    filesystem: str = ""  # of the target volume, when a long name made it worth asking

    def chosen(self, leave_out: set[str] | None = None) -> list[Item]:
        leave_out = leave_out or set()
        return [i for i in self.items if i.sends and i.rel not in leave_out]

    def needed(self, leave_out: set[str] | None = None) -> int:
        """Bytes of room the copy takes, the room of replaced files given back."""
        chosen = self.chosen(leave_out)
        blocks = sum(_blocks(i.size, self.block) for i in chosen)
        blocks -= sum(_blocks(i.amiga_size or 0, self.block) for i in chosen if i.overwrites)
        blocks += len(self.folders_for(chosen))
        return blocks * self.block

    def folders_for(self, chosen: list[Item]) -> list[str]:
        wanted = set()
        for item in chosen:
            parent = item.full.rpartition("/")[0]
            while parent and parent.lower() not in wanted:
                wanted.add(parent.lower())
                parent = parent.rpartition("/")[0]
        return [f for f in self.folders if f.lower() in wanted]

    def wire(self, leave_out: set[str] | None = None) -> int:
        return sum(i.wire for i in self.chosen(leave_out))

    def to_dict(self, limit: pace.Limit | None = None) -> dict:
        counts = {s: sum(1 for i in self.items if i.state == s) for s in ("new", "changed", "same", "newer")}
        return {"token": self.token, "target": self.target, "items": [i.to_dict() for i in self.items],
                "counts": counts, "folders": self.folders, "problems": self.problems,
                "volume": self.volume, "free": self.free, "filesystem": self.filesystem, "needed": self.needed(),
                "bytes": sum(i.size for i in self.chosen()), "wire": self.wire(),
                "line_kbs": round(self.line_kbs, 1), "packed": self.packed,
                "seconds": seconds_for(self.wire(), self.line_kbs, limit),
                "seconds_busy": seconds_for(self.wire(), self.line_kbs, limit, busy=True)}


def _blocks(size: int, block: int) -> int:
    """Blocks a file takes on FFS: its header, data, and extension blocks."""
    data = math.ceil(size / block) if size else 0
    per_header = max(1, FFS_POINTERS * block // 512)
    return 1 + data + max(0, math.ceil(data / per_header) - 1)


def seconds_for(wire: int, line_kbs: float, limit: pace.Limit | None = None, busy: bool = False) -> int:
    """How long wire bytes take on the line under the limit; busy: while the screen is in use."""
    rate = max(line_kbs, 0.1) * 1024
    if limit is not None:
        if limit.kind == "kbs":
            rate = min(rate, limit.value * 1024)
        elif limit.kind == "share":
            rate *= limit.value
        elif limit.kind == "polite" and busy:
            rate *= pace.POLITE_SHARE
    return math.ceil(wire / max(rate, pace.MIN_RATE)) if wire else 0


# local side

def scan(src: Path) -> list[Local]:
    if src.is_file():
        st = src.stat()
        return [Local(src.name, st.st_size, st.st_mtime, src)]
    out = []
    for p in sorted(src.rglob("*")):
        if p.is_file():
            st = p.stat()
            out.append(Local(p.relative_to(src).as_posix(), st.st_size, st.st_mtime, p))
    return out


def name_problem(name: str) -> str:
    """Why one name cannot be on the Amiga, '' when it can."""
    try:
        name.encode("iso-8859-1")
    except UnicodeEncodeError:
        return "has characters the Amiga cannot store (only Latin-1)"
    if ":" in name:
        return "has a colon, which AmigaDOS takes for a volume"
    if any(ord(c) < 32 or 127 <= ord(c) < 160 for c in name):
        return "has control characters"
    return ""


# the Amiga side

def _date_seconds(stamp: str) -> float | None:
    try:
        return time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def _protected(protection: str) -> str:
    try:
        bits = int(protection, 16)
    except (TypeError, ValueError):
        return ""
    said = [what for bit, what in ((4, "writing"), (1, "deleting")) if bits & bit]
    return f"protected against {' and '.join(said)}: the copy may be refused" if said else ""


def _look(ch: AmigaChannel, target: str, single: bool) -> tuple[dict | None, dict, list[str], dict]:
    """The target itself, everything below it by lower-case path, VOLUMES lines, SYSINFO."""
    if not ch._sock:
        ch.connect()
    device = target.split(":", 1)[0] + ":"
    tree = ch.protocol >= PACK_PROTOCOL and not single
    reqs = [Request.stat(target), Request.stat(device), Request(VOLUMES, read=_read_text),
            Request(SYSINFO, read=_read_text)]
    if single:
        parent = target.rpartition("/")[0] if "/" in target.split(":", 1)[1] else device
        reqs.append(Request.stat(parent))
    elif tree:
        reqs.append(Request.tree(target))
    answers = ch.pipeline(reqs)
    top = None if isinstance(answers[0], AmigaError) else answers[0]
    if isinstance(answers[1], AmigaError):
        raise PlanError(f"{device} is not there: no volume or assign of that name")
    info = {} if isinstance(answers[3], AmigaError) else dict(
        line.split("=", 1) for line in answers[3] if "=" in line)
    info["_volume"] = answers[1]["name"]
    if single and (isinstance(answers[4], AmigaError) or answers[4]["type"] != "DIR"):
        info["_no_parent"] = parent
    volumes = [] if isinstance(answers[2], AmigaError) else answers[2]
    below: dict = {}
    if top and top["type"] == "DIR" and not single:
        if tree:
            entries = answers[4]
            if isinstance(entries, AmigaError):
                raise entries
            if any(e["type"] == "MORE" for e in entries):
                raise PlanError(f"{target} holds more entries than a preview lists at once")
        else:
            entries = [e for e in ch.walk(target) if isinstance(e, dict)]
        for e in entries:
            if e["type"] in ("FILE", "DIR"):
                below[join_path(target, e["name"]).lower()] = e
    return top, below, volumes, info


def _snapshot(entry: dict | None):
    return None if entry is None else (entry["type"], entry["size"], entry["date"])


# planning

_plans: dict[str, Plan] = {}
_plans_lock = threading.Lock()


def plan(ch: AmigaChannel, locals_: list[Local], target: str, single: bool, *,
         source: str = "", guard=None, line_kbs: float | None = None, packed: bool | None = None) -> Plan:
    """What a copy of locals_ to target would do. guard(fulls) names the paths an open
    installation would copy aside first, without doing it."""
    if single and len(locals_) != 1:
        raise ValueError("a single file plan has one file")
    top, below, volumes, info = _look(ch, target, single)
    problems: list[str] = []
    if top and single and top["type"] == "DIR":
        problems.append(f"{target} is a folder on the Amiga; name the file inside it")
    if info.get("_no_parent"):
        problems.append(f"the folder {info['_no_parent']} is not on the Amiga; amiga_mkdir makes it")
    if top and not single and top["type"] != "DIR":
        problems.append(f"{target} is a file on the Amiga, not a folder")

    items: list[Item] = []
    seen: dict[str, str] = {}  # lower Amiga path -> rel that has it
    folders: list[str] = []
    for local in locals_:
        full = target if single else join_path(target, local.rel)
        item = Item(local.rel, full, local.size)
        parts = [PurePosixPath(full.split(":", 1)[1]).name] if single else list(PurePosixPath(local.rel).parts)
        for part in parts:
            if why := name_problem(part):
                item.stop("name", f"{part!r} {why}")
                break
            if len(part.encode("iso-8859-1")) > NAME_MAX:
                item.long_parts.append(part)
        key = full.lower()
        if key in seen and not item.problem:
            item.stop("case", f"becomes one file with {seen[key]!r} on the Amiga (names are not case sensitive)")
            first = next(i for i in items if i.full.lower() == key)
            first.stop("case", f"becomes one file with {local.rel!r} on the Amiga")
        seen.setdefault(key, local.rel)
        entry = top if single else below.get(key)
        if entry is None and not single:
            parent = full.rpartition("/")[0]
            chain = []
            while parent and parent.lower() != target.lower() and parent.lower() not in below:
                chain.append(parent)
                parent = parent.rpartition("/")[0]
            for f in reversed(chain):
                if f not in folders:
                    folders.append(f)
            if parent and parent.lower() in below and below[parent.lower()]["type"] != "DIR":
                item.stop("folder", f"{parent} is a file on the Amiga, not a folder")
        if entry is not None and entry["type"] == "DIR":
            item.stop("folder", "a folder of that name is on the Amiga")
            entry = None
        if entry is not None:
            item.amiga_size, item.amiga_date = int(entry["size"]), entry["date"]
            item.amiga_name = entry["name"]
            item.state = "changed"
            if why := _protected(entry.get("protection", "")):
                item.note("protected", why)
        items.append(item)
    if not top and not single:
        chain = [p for p in files._parents(target) if p.lower() not in below]
        folders = chain + [f for f in folders if f not in chain]
    for item in items:  # folders names count too
        for f in folders:
            if f.lower() == item.full.lower():
                item.stop("folder", "a folder of the copy has that name")

    _compare(ch, items, {i.rel: loc for i, loc in zip(items, locals_)}, info)
    if guard:
        fulls = [i.full for i in items if i.overwrites]
        kept = {g.lower() for g in (guard(fulls) if fulls else [])}
        for item in items:
            item.guarded = item.overwrites and item.full.lower() in kept

    volume, free, block = info.get("_volume", ""), None, 512
    for line in volumes:
        parts = line.split("\t")
        if len(parts) >= 5 and parts[0].rstrip(":").lower() == volume.rstrip(":").lower():
            free, block = int(parts[2]), int(parts[4]) or 512
    dostype = _filesystem(ch, volume, volumes, info) if any(i.long_parts for i in items) else None
    filesystem = _judge_names(items, dostype, volume)
    policy = ch.policy
    line = line_kbs if line_kbs is not None else (policy.line() if policy else pack_default())
    if packed is None:
        packed = bool(policy and ch.protocol >= PACK_PROTOCOL and policy.upload())
    _guess_wire(items, {i.rel: loc for i, loc in zip(items, locals_)}, packed)
    made = Plan(secrets.token_hex(4), target, source, items, folders, problems, volume, free, block,
                line, packed, time.monotonic(),
                local={loc.rel: (loc.size, loc.mtime) for loc in locals_},
                remote={i.full.lower(): _snapshot(top if single else below.get(i.full.lower()))
                        for i in items},
                locals_={loc.rel: loc for loc in locals_})
    made.filesystem = filesystem
    if free is not None and made.needed() > free:
        made.problems.append(f"not enough room on {volume}: it needs about {size_text(made.needed())}, "
                             f"{size_text(free)} are free")
    return made


def name_limit(dostype: int) -> tuple[int, bool, str]:
    """The longest name a file system takes, whether that is sure, and its name."""
    raw = dostype.to_bytes(4, "big")
    fs = disks.fs_name(dostype)
    if raw[:3] == b"DOS" and raw[3] in (6, 7):
        return LONG_NAME, True, fs
    if raw[:3] == b"DOS" and raw[3] <= 5:
        return NAME_MAX, True, fs
    if raw[:3] in (b"PFS", b"PDS"):
        return PFS_NAME, False, fs  # PFS3 takes up to 107 when set up for it
    if raw[:3] == b"SFS":
        return LONG_NAME, True, fs
    if fs == "FAT":
        return FAT_NAME, True, fs
    return NAME_MAX, False, fs


def _filesystem(ch: AmigaChannel, volume: str, volumes: list[str], info: dict) -> int | None:
    """The target volume's DosType: from VOLUMES when it carries one, else from DEVICES
    (amigentd 1.7.0 with ALLOWDISKS) and a STAT of each started device's root, which
    names its volume. None when neither tells; nothing is ever asked in read-only mode."""
    want = volume.rstrip(":").lower()
    for line in volumes:
        parts = line.split("\t")
        if len(parts) >= 6 and parts[0].rstrip(":").lower() == want:
            try:
                return int(parts[5], 16)
            except ValueError:
                break
    if ch.read_only or ch.protocol < LOADED_PROTOCOL or info.get("disks") != "1":
        return None
    try:
        ch._disks = "1"  # SYSINFO said so a moment ago
        found, _ = disks.parse_devices(ch.devices())
        started = [p for p in found if p.started]
        answers = ch.pipeline([Request.stat(p.name + ":") for p in started]) if started else []
    except AmigaError as e:
        if e.code is None:
            raise
        return None
    for p, answer in zip(started, answers):
        if not isinstance(answer, AmigaError) and answer["name"].rstrip(":").lower() == want:
            return p.dostype
    return None


def _judge_names(items: list[Item], dostype: int | None, volume: str) -> str:
    """Names over 30 characters against the file system: a problem where it surely refuses
    them, a note where it may, and the plain warning when the file system is unknown."""
    if dostype is None:
        for item in items:
            for part in item.long_parts:
                item.note("long", f"{part!r} is longer than {NAME_MAX} characters: OFS and FFS refuse it")
        return ""
    limit, sure, fs = name_limit(dostype)
    for item in items:
        for part in item.long_parts:
            if len(part.encode("iso-8859-1")) <= limit:
                continue
            if sure:
                item.stop("long", f"{part!r} is longer than {limit} characters, the most {fs} on "
                                  f"{volume} takes")
            else:
                item.note("long_fs", f"{part!r} is longer than {limit} characters: {fs} on {volume} "
                                     "takes it only when set up for long names")
    return fs


def pack_default() -> float:
    from .pack import UNKNOWN_LINE
    return UNKNOWN_LINE


def _compare(ch: AmigaChannel, items: list[Item], local: dict, info: dict) -> None:
    """CRCs of same-size files, dates of the others, and whether a program holds them."""
    reqs, whats = [], []
    probes = info.get("readfrom") == "1"
    for item in items:
        if item.state != "changed" or item.problem:
            continue
        if item.amiga_size == item.size and local[item.rel].crc32() is not None:
            reqs.append(Request.checksum(item.full, item.size))
            whats.append(("crc", item))
        elif probes and len(whats) < PROBES:
            start = item.amiga_size or 0  # READ from its end: nothing comes, but the open tells
            reqs.append(Request(READ, item.full, 1, 0, (start >> 16) & 0xFFFF, start & 0xFFFF,
                                read=_read_blob))
            whats.append(("probe", item))
    answers = ch.pipeline(reqs) if reqs else []
    for (kind, item), answer in zip(whats, answers):
        if isinstance(answer, AmigaError):
            if answer.dos_code == IN_USE or "[202]" in str(answer) or "in use" in str(answer).lower():
                item.note("in_use", "in use: a program holds it; the copy writes into it or is refused")
            elif kind == "crc":
                item.note("not_compared", f"could not be compared: {answer}")
            continue
        if kind == "crc" and answer == local[item.rel].crc32():
            item.state = "same"
    for item in items:
        if item.state == "changed" and item.size == item.amiga_size and local[item.rel].crc is None:
            item.note("not_compared", "same size; not compared")
        if item.state == "changed":
            amiga = _date_seconds(item.amiga_date)
            if amiga is not None and amiga > local[item.rel].mtime + TIME_SLACK:
                item.state = "newer"


def _guess_wire(items: list[Item], local: dict, packed: bool) -> None:
    budget = SAMPLE_ALL
    for item in items:
        overhead = 10 + len(item.full.encode("iso-8859-1", "replace")) + 1
        ratio = 1.0
        path = local[item.rel].path
        if packed and path is not None and budget > 0 and item.sends and item.size >= 512:
            try:
                with path.open("rb") as f:
                    sample = f.read(min(SAMPLE, budget))
                budget -= len(sample)
                if sample:
                    squeezed = zlib.compressobj(6, zlib.DEFLATED, -15)
                    small = len(squeezed.compress(sample) + squeezed.flush())
                    ratio = min(1.0, small / len(sample)) if small < len(sample) * 0.9 else 1.0
            except OSError:
                pass
        item.wire = overhead + math.ceil(item.size * ratio)


# keeping and carrying out

def remember(made: Plan) -> Plan:
    with _plans_lock:
        now = time.monotonic()
        for token in [t for t, p in _plans.items() if now - p.created > PLAN_LIFE]:
            del _plans[token]
        while len(_plans) >= PLANS_KEPT:
            del _plans[min(_plans, key=lambda t: _plans[t].created)]
        _plans[made.token] = made
    return made


def recall(token: str) -> Plan:
    with _plans_lock:
        made = _plans.get((token or "").strip())
    if made is None or time.monotonic() - made.created > PLAN_LIFE:
        raise PlanError(f"no plan {token!r}: plans last an hour and end with the server; "
                         "preview the copy again")
    return made


def forget(token: str) -> None:
    with _plans_lock:
        _plans.pop(token, None)


def changes(ch: AmigaChannel, made: Plan, fresh: list[Local] | None) -> list[str]:
    """What is different from when the plan was made, on this PC and on the Amiga."""
    said = []
    if fresh is not None:
        now = {loc.rel: (loc.size, loc.mtime) for loc in fresh}
        for rel, was in made.local.items():
            if rel not in now:
                said.append(f"{rel} is gone on this PC")
            elif now[rel][0] != was[0] or abs(now[rel][1] - was[1]) > 0.001:
                said.append(f"{rel} changed on this PC")
        said += [f"{rel} is new on this PC" for rel in now if rel not in made.local]
    single = len(made.items) == 1 and made.items[0].full == made.target
    top, below, _, _ = _look(ch, made.target, single)
    for item in made.items:
        key = item.full.lower()
        there = _snapshot(top if single else below.get(key))
        if there != made.remote.get(key):
            said.append(f"{item.full} changed on the Amiga")
    return said


def leave_out_set(made: Plan, leave_out) -> set[str]:
    out = set()
    by_full = {i.full.lower(): i.rel for i in made.items}
    rels = {i.rel for i in made.items}
    for name in leave_out or []:
        name = str(name).strip()
        if name in rels:
            out.add(name)
        elif name.lower() in by_full:
            out.add(by_full[name.lower()])
        else:
            prefix = name.rstrip("/") + "/"
            inside = {r for r in rels if r.startswith(prefix)}
            if not inside:
                raise PlanError(f"{name!r} is not in plan {made.token}; nothing was copied")
            out |= inside
    return out


def blockers(made: Plan, leave: set[str]) -> list[str]:
    """What stops the plan as it is, after leaving out leave."""
    out = [f"{i.rel}: {i.problem}" for i in made.items if i.problem and i.rel not in leave]
    for problem in made.problems:
        if problem.startswith("not enough room"):
            if made.free is not None and made.needed(leave) > made.free:
                out.append(problem)
        else:
            out.append(problem)
    return out


def carry_out(ch: AmigaChannel, made: Plan, leave: set[str], fresh: list[Local] | None,
              pacer=None) -> str:
    """Send what the plan says, after checking nothing moved; PlanChanged when it did."""
    if stop := blockers(made, leave):
        raise PlanError("the plan cannot go as it is; leave these out or fix them, nothing was "
                         "copied: " + "; ".join(stop[:8]) + (f" (+{len(stop) - 8} more)" if len(stop) > 8 else ""))
    if moved := changes(ch, made, fresh):
        raise PlanChanged("nothing was copied: since the preview, " + "; ".join(moved[:8])
                          + (f" (+{len(moved) - 8} more)" if len(moved) > 8 else ""))
    chosen = made.chosen(leave)
    todo = []
    for item in chosen:
        local = made.locals_[item.rel]
        if local.path is None:
            raise PlanError(f"{item.rel} is not on this PC")
        todo.append((item.full, local.path, item.rel))

    def check(rel: str, data: bytes) -> None:
        if len(data) != made.local[rel][0]:
            raise PlanChanged(f"{rel} changed on this PC during the copy; the files before it were copied")

    with files.attached(ch, pacer):
        errors = files.send_files(ch, todo, made.folders_for(chosen), pacer, check)
    if errors:
        raise files._failure(len(todo) - len(errors), len(todo), errors)
    forget(made.token)
    counts = {s: sum(1 for i in chosen if i.state == s) for s in ("new", "changed", "newer")}
    parts = [f"{n} {s}" for s, n in counts.items() if n]
    same = sum(1 for i in made.items if i.state == "same")
    tail = (f", {same} unchanged skipped" if same else "") + (f", {len(leave)} left out" if leave else "")
    return f"copied {len(todo)} file(s) to {made.target} as planned ({', '.join(parts) or 'nothing'}{tail})"


def check_one(ch: AmigaChannel, made: Plan, rel: str, size: int) -> Item:
    """The remote desktop sends one file of a plan: is it still as planned?"""
    item = next((i for i in made.items if i.rel == rel), None)
    if item is None:
        raise PlanError(f"{rel} is not in plan {made.token}")
    if size != item.size:
        raise PlanChanged(f"{rel} is not the size it had in the preview")
    try:
        entry = ch.pipeline([Request.stat(item.full)])[0]
    except AmigaError:
        raise
    now = None if isinstance(entry, AmigaError) else (entry["type"], entry["size"], entry["date"])
    if now != made.remote.get(item.full.lower()):
        raise PlanChanged(f"{item.full} changed on the Amiga since the preview")
    return item


# text for the agent

def size_text(n: int) -> str:
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{n} bytes"


def time_text(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


LISTED = 200


def describe(made: Plan, limit: pace.Limit | None = None) -> str:
    counts = {s: [i for i in made.items if i.state == s] for s in ("new", "changed", "newer", "same")}
    names = {"new": "new", "changed": "changed", "newer": "newer on the Amiga", "same": "unchanged"}
    lines = [f"Preview of the copy to {made.target}" + (f" from {made.source}" if made.source else "")
             + f"; nothing was changed. Plan {made.token}: amiga_put(plan=\"{made.token}\") carries it "
             "out, leave_out=[...] takes single files or folders out."]
    lines.append(", ".join(f"{names[s]} {len(v)} ({size_text(sum(i.size for i in v))})"
                           for s, v in counts.items() if v) or "no files")
    wire, raw = made.wire(), sum(i.size for i in made.chosen())
    if raw:
        took = seconds_for(wire, made.line_kbs, limit)
        speed = f"{made.line_kbs:.0f} KB/s line"
        text = (f"To send: {size_text(raw)}" + (f", about {size_text(wire)} packed" if made.packed and wire < raw else "")
                + f"; about {time_text(took)} at the {speed}")
        if limit is not None and limit.kind == "polite":
            busy = seconds_for(wire, made.line_kbs, limit, busy=True)
            text += f", polite: up to {time_text(busy)} while the screen is in use"
        elif limit is not None and limit.kind != "full":
            text += f", limited to {limit.text()}"
        lines.append(text + ".")
    if made.filesystem:
        lines.append(f"File system on {made.volume}: {made.filesystem}.")
    if made.free is not None:
        lines.append(f"Room on {made.volume}: needs about {size_text(max(made.needed(), 0))}, "
                     f"{size_text(made.free)} free.")
    over = counts["changed"] + counts["newer"]
    if over:
        guarded = sum(1 for i in over if i.guarded)
        lines.append(f"Overwrites {len(over)} file(s)" + (
            f"; the open installation copies {guarded} of them aside first" if guarded else "") + ".")
    if made.folders:
        lines.append(f"Makes {len(made.folders)} folder(s).")
    stop = blockers(made, set())
    if stop:
        lines.append("Problems (leave these out or fix them first): " + "; ".join(stop[:20])
                     + (f" (+{len(stop) - 20} more)" if len(stop) > 20 else ""))
    shown = [i for i in made.items if i.state != "same" or i.notes or i.problem]
    for item in shown[:LISTED]:
        extra = []
        if item.amiga_size is not None and item.state != "same":
            extra.append(f"Amiga: {size_text(item.amiga_size)}, {item.amiga_date}")
        if item.guarded:
            extra.append("copied aside first")
        extra += item.notes
        if item.problem:
            extra.append("PROBLEM: " + item.problem)
        lines.append(f"  {names[item.state]:<18} {size_text(item.size):>9}  {item.rel}"
                     + (f"  ({'; '.join(extra)})" if extra else ""))
    if len(shown) > LISTED:
        lines.append(f"  ... and {len(shown) - LISTED} more")
    return "\n".join(lines)
