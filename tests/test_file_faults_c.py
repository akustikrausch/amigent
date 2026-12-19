"""amigentd's file commands on a disk that fails (#73).

c_write (with its temporary name, the rename and the copy in place), c_read,
CHECKSUM, DELETE and RENAME, cut out of src/native/amiga/daemon/amigentd.c at
test time and built for this PC with gcc against tests/c/fileops_prelude.h: a
small AmigaDOS in memory whose calls fail on purpose. amigentd.c itself is not
changed for this; the harness takes the functions by their names, and the
whole FILEWAIT section (#70): every DOS call goes through the channel's helper
as on the Amiga, with only processes, signals and the clock played by the
prelude. A call can hang: the channel gives up on it, and it lands later.
Every case is checked as the command left the disk and again after that.

After every case: the old file is still there or the new one is complete,
nothing half-written stands under the real name, no handle or lock is left
open, a temporary file is only left when the reply names it, and a later
upload to the same name works.
"""

from __future__ import annotations

import random
import re
import shutil
import subprocess
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from faultlog import fuzz_runs, fuzz_seed, record

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "src/native/amiga/daemon/amigentd.c"
HELPERS = ("static void be16(", "static void be32(", "static void dec(char *p, ULONG v)\n{",
           "static ULONG next_run(void)\n{")
FIRST = ("static BOOL c_ok(", "static BOOL c_fail(", "static BOOL c_fault(", "static char *c_name(")
# FILEWAIT (#70): every DOS call goes through the channel's helper; taken whole,
# only the processes, signals and the clock are played by the prelude
FILEWAIT = ("/* ---- file work with a time limit", "static BOOL c_dir(")
COMMANDS = ("static BOOL seek_start(", "static BOOL c_read(", "static BOOL is_dir(", "static LONG copy_over(",
            "static BOOL c_fault_kept(", "static BOOL c_hung_kept(", "static BOOL c_write(",
            "static BOOL c_checksum(", "static BOOL c_path_cmd(", "static BOOL c_rename(",
            "static LONG append_at(", "static BOOL c_append_at(", "static LONG publish_over(",
            "static LONG publish_file(", "static BOOL c_publish(")

TARGET = "Work:d/target"
CHUNK = 1024  # as the prelude sets it: pieces of a write
OLD = bytes((i * 7 + 3) & 0xFF for i in range(2500))
NEW = bytes((i * 13 + 1) & 0xFF for i in range(3500))
BIG = b"".join(b"Workbench %d library %d\n" % (i, i * 37 % 1000) for i in range(3200))  # packs well
LATER = b"a later upload " * 150
OTHER = b"written by somebody else"
TMP = re.compile(r"amigentd-\d+\.tmp$", re.I)
NOT_FOUND, IN_USE, EXISTS, DISK_FULL, DELETE_PROT, WRITE_PROT = 205, 202, 203, 221, 222, 214
T = "amigentd-"  # fault filter: the temporary file
ERRORS = (DISK_FULL, DELETE_PROT, WRITE_PROT, 225, 218)  # full, protected, write-protected, not DOS, not mounted


def _cut(code: str, signature: str) -> str:
    start = code.index(signature)
    return code[start:code.index("\n}\n", start) + 3]


def build(folder: Path) -> Path:
    code = SOURCE.read_text(encoding="latin-1")
    parts = [_cut(code, sig) for sig in HELPERS + FIRST]
    parts.append(code[code.index(FILEWAIT[0]):code.index(FILEWAIT[1])])
    parts += [code[code.index("#define Z_WIN 32768L"):code.index("#define Z_BUF")],
              code[code.index("static const UWORD z_lbase[29]"):code.index("static BOOL z_ready;")],
              code[code.index("/* ---- inflate"):code.index("/* ---- how fast this Amiga packs")]]
    parts += [_cut(code, sig) for sig in COMMANDS]
    src = folder / "fileops.c"
    src.write_text((ROOT / "tests/c/fileops_prelude.h").read_text(encoding="latin-1") + "\n".join(parts)
                   + (ROOT / "tests/c/fileops_main.c").read_text(encoding="latin-1"), encoding="latin-1")
    exe = folder / "fileops"
    base = ["gcc", "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-O1", "-g"]
    # the sanitizers find leaks and overruns in the daemon's code too; not every gcc has them
    for flags in (["-fsanitize=address,undefined", "-fno-sanitize-recover=all"], []):
        done = subprocess.run(base + flags + ["-o", str(exe), str(src)], capture_output=True, text=True)
        if done.returncode == 0 and subprocess.run(
                [str(exe)], input="dir Work:d\nop checksum Work:d/x\n", capture_output=True,
                text=True).returncode == 0:
            return exe
    pytest.fail(done.stderr[-3000:] or "the harness does not run")


@pytest.fixture(scope="module")
def fileops(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    return build(tmp_path_factory.mktemp("fileops"))


@dataclass
class Disk:
    files: dict
    dirs: tuple = ("Work:d",)
    held: tuple = ()           # names somebody else keeps a lock on
    reborn: tuple | None = None  # (name, data): deleted, it comes right back
    cap: int = 0               # bytes all files may hold together

    def room(self, extra: int) -> int:
        """A capacity that leaves extra bytes free."""
        return sum(map(len, self.files.values())) + extra


@dataclass
class Result:
    alive: bool
    status: int | None
    text: str
    body: bytes
    second: tuple | None
    hits: int
    calls: int
    files: dict = field(default_factory=dict)  # at the end, when calls that hung came back late
    dirs: tuple = ()
    now: dict = field(default_factory=dict)  # as the command left it: a call that hung never returns
    hung: bool = False  # a DOS call did not come back in time (FILEWAIT)

    @property
    def ok(self) -> bool:
        return self.alive and self.status == 0

    @property
    def dos(self) -> int | None:
        m = re.search(r"\[(\d+)\]$", self.text)
        return int(m[1]) if m else None


def _reply(raw: bytes) -> tuple:
    if not raw:
        return None, "", b""
    if raw[0]:
        n = int.from_bytes(raw[1:3], "big")
        return raw[0], raw[3:3 + n].decode("latin-1"), b""
    return 0, "", raw[1:]


def run(exe, disk: Disk, op: str, *args, faults=(), cut: int | None = None, sendfail: int = 0,
        writer: tuple | None = None) -> Result:
    lines = [f"dir {d}" for d in disk.dirs]
    lines += [f"file {n} {d.hex()}" for n, d in disk.files.items()]
    lines += [f"held {n}" for n in disk.held if n in disk.files]
    if disk.reborn:
        lines.append(f"reborn {disk.reborn[0]} {disk.reborn[1].hex()}")
    if disk.cap:
        lines.append(f"cap {disk.cap}")
    lines += [" ".join(["fault", *map(str, f)]) for f in faults]
    if cut is not None:
        lines.append(f"cut {cut}")
    if sendfail:
        lines.append(f"sendfail {sendfail}")
    if writer:
        lines.append(f"writer {writer[0]} {writer[1].hex()}")
    if op in ("write", "append", "packed"):
        name, data = args
        if op == "packed":
            z = zlib.compressobj(6, zlib.DEFLATED, -15)
            data = z.compress(data) + z.flush()
        args = (name, data.hex())
    lines.append(" ".join(["op", op, *map(str, args)]))
    done = subprocess.run([str(exe)], input="\n".join(lines) + "\n", capture_output=True, text=True)
    assert done.returncode == 0, (op, args[:1], faults, done.returncode, done.stderr[-2000:])
    out = {}
    states = {"now": ({}, []), "late": ({}, [])}
    files, dirs = states["now"]
    for line in done.stdout.splitlines():
        key, _, rest = line.partition(" ")
        if key == "state":
            files, dirs = states[rest]
        elif key == "file":
            name, _, data = rest.partition(" ")
            files[name] = b"" if data == "-" else bytes.fromhex(data)
        elif key == "dir":
            dirs.append(rest)
        else:
            out[key] = rest
    files, dirs = states["late"]
    status, text, body = _reply(b"" if out["reply"] == "-" else bytes.fromhex(out["reply"]))
    second = None
    if out["reply2"] != "-":
        alive2, raw2 = out["reply2"].split(" ")
        status2, text2, _ = _reply(b"" if raw2 == "-" else bytes.fromhex(raw2))
        second = (alive2 == "1", status2, text2)
    return Result(out["alive"] == "1", status, text, body, second, int(out["hits"]), int(out["calls"]),
                  files, tuple(dirs), states["now"][0], out["hung"] != "0")


def leftovers(before: Disk, res: Result, files: dict | None = None) -> list[str]:
    return [n for n in (res.files if files is None else files) if TMP.search(n) and n not in before.files]


def check_write(exe, before: Disk, res: Result, new: bytes, label: str, append: bool = False,
                second: bytes | None = None, unnamed_ok: bool = False) -> None:
    """The rules of #73 for a WRITE, then a later upload to the same name."""
    old = before.files.get(TARGET)
    said = res.text + (res.second[2] if res.second else "")
    # both as the command left it and after calls that hung came back late (FILEWAIT)
    for files in (res.now, res.files):
        got = files.get(TARGET)
        kept = leftovers(before, res, files)
        for name in kept:  # a temporary file stays only when a reply says where
            if f"kept as {name}" not in said:  # or deleting it failed, the reply could not go out, a call hung
                lost = not res.alive or (res.second and not res.second[0])
                assert unnamed_ok or res.hung or (lost and files[name] in (new, second)), (label, kept, said)
                continue
            assert files[name] in (new, second), label
        if append:
            assert got is not None and got[:len(old)] == old, label
            assert new.startswith(got[len(old):]), (label, "an append adds a part of the new data, in order")
            if res.ok:
                assert got == old + new, label
        else:
            whole = {new} | ({second} if second is not None else set())
            later = res.second and "kept as" in res.second[2]  # a second writer came after, and failed
            if res.ok and not later:
                assert got in whole, label
            else:
                allowed = {old} | whole | ({before.reborn[1]} if before.reborn else set())
                # the old file went and the new one could not take its name: whole, under the one named
                aside = got is None and kept and ("kept as" in said or not res.alive)
                # the copy in place (the old file could not go, or came back) can't be undone when
                # it fails half way: then the reply says so and where the whole new file is
                # (or the reply that would say so was lost; the whole new file is still there)
                damaged = got is not None and kept and ("kept as" in said or not res.alive)
                assert got in allowed or aside or damaged, (label, res.text, None if got is None else len(got))
    if got is None:
        outcome = "absent, the reply names the new one" if kept else "absent, as before"
    elif got == (old + new if append and old else new):
        outcome = "complete"
    elif got == old:
        outcome = "old kept"
    elif second is not None and got == second:
        outcome = "the second writer's"
    elif before.reborn and got == before.reborn[1]:
        outcome = "the recreated one"
    elif append:
        outcome = "part appended"
    else:
        outcome = "damaged, the reply names the new one"
    op, name = "append" if append else "write", label
    for prefix, kind in (("packed: ", "packed write"), ("append: ", "append")):
        if name.startswith(prefix):
            op, name = kind, name[len(prefix):]
    record("amigentd", op, "random faults" if name.startswith("fuzz") else name.split(":")[0], name, outcome)
    # and then the same name takes a later upload, with nothing in the way any more
    again = Disk(dict(res.files), res.dirs, before.held)
    res2 = run(exe, again, "write", TARGET, LATER)
    assert res2.ok and res2.files[TARGET] == LATER, (label, "later upload", res2.text)
    assert not leftovers(again, res2), label


# Cases that found a real bug; each goes when the fix for it comes.
BUGS = {
    "rename": "a refused rename after the old file was deleted lost both files",
    "room": "the copy in place ran out of room half way and left half a file",
    "second": "two copies in place into the same file ran into each other",
}
KNOWN = {
}


def cases(items, key=lambda c: c[0]):
    """pytest params; a case that shows a known bug is expected to fail until it is fixed."""
    out = []
    for c in items:
        out.append(pytest.param(*c, id=c[0], marks=marks(key(c))))
    return out


def marks(name: str) -> list:
    bug = KNOWN.get(name)
    return [pytest.mark.xfail(strict=True, reason=BUGS[bug])] if bug else []


def known(name: str):
    m = marks(name)
    return m[0] if m else (lambda f: f)


def plain(files=None, **kw) -> Disk:
    return Disk({TARGET: OLD} if files is None else files, **kw)


# ---- WRITE: disk full, refusals, a target in use or recreated ---------------------------------

def _write_cases():
    d = plain()
    yield "clean", d, []
    yield "no old file", plain({}), []
    yield "disk full mid-piece", plain(cap=d.room(CHUNK + 500)), []
    yield "disk full at the last piece", plain(cap=d.room(3 * CHUNK + 300)), []
    yield "disk full: room for exactly the new file", plain(cap=d.room(len(NEW))), []
    for n in range(1, 5):
        yield f"write error: piece {n}", plain(), [("write", n, DISK_FULL, T)]
    yield "write error: every piece", plain(), [("write", 0, 225, T)]
    yield "close fails", plain(), [("close", 1, DISK_FULL, T)]
    yield "temporary file can't be opened", plain(), [("open", 1, DISK_FULL, T)]
    yield "is_dir's lock fails", plain(), [("lock", 1, 218, "target")]
    yield "old file delete-protected", plain(), [("delete", 1, DELETE_PROT, "target")]
    yield "old file can't be deleted, nor written", plain(), [
        ("delete", 1, DELETE_PROT, "target"), ("open", 1, WRITE_PROT, "target")]
    for e in ERRORS:
        yield f"rename refused: {e}", plain(), [("rename", 1, e, T)]
        yield f"rename refused, no old file: {e}", plain({}), [("rename", 1, e, T)]
    yield "rename refused, and the copy can't open it", plain(), [
        ("rename", 1, DISK_FULL, T), ("open", 1, DISK_FULL, "target")]
    yield "rename refused, and the copy runs out of room", plain(cap=d.room(len(NEW) + 400)), [
        ("rename", 1, DISK_FULL, T)]
    yield "rename refused, and the copy can't write", plain(), [
        ("rename", 1, DISK_FULL, T), ("write", 1, 225, "target")]
    yield "target in use", plain(held=(TARGET,)), []
    yield "target in use, not enough room to grow it", plain(held=(TARGET,), cap=d.room(len(NEW) + 400)), []
    yield "target in use, reading the new file fails", plain(held=(TARGET,)), [("read", 1, 225, T)]
    yield "target in use, its open fails", plain(held=(TARGET,)), [("open", 1, WRITE_PROT, "target")]
    yield "target in use, seek fails", plain(held=(TARGET,)), [("seek", 1, 219, "target")]
    yield "target in use, last setsize fails", plain(held=(TARGET,)), [("setsize", 0, 225, "target")]
    yield "target recreated by somebody", plain(reborn=(TARGET, OTHER)), []
    yield "target recreated, the copy can't open it", plain(reborn=(TARGET, OTHER)), [
        ("open", 1, IN_USE, "target")]
    yield "target recreated, not enough room", plain(reborn=(TARGET, OTHER), cap=d.room(len(NEW) + 10)), []
    yield "target in use, reading fails and the room can't go again", plain(held=(TARGET,)), [
        ("read", 1, 225, T), ("setsize", 2, 225, "target")]
    yield "temporary file can't be deleted", plain(), [("write", 2, DISK_FULL, T), ("delete", 0, 225, T)]


WRITE_CASES = list(_write_cases())


@pytest.mark.parametrize("label,disk,faults", cases(WRITE_CASES))
def test_a_write_on_a_failing_disk(fileops, label, disk, faults):
    res = run(fileops, disk, "write", TARGET, NEW, faults=faults)
    if label == "temporary file can't be deleted":
        # a leftover the reply can't name: the only case that leaves one; the real name is safe
        assert not res.ok and res.files[TARGET] == OLD and len(leftovers(disk, res)) == 1
        record("amigentd", "write", label, "", "old kept, temporary file left")
        return
    check_write(fileops, disk, res, NEW, label)
    if not faults and not disk.cap and disk.dirs:
        assert res.ok, (label, res.text)
    if label.startswith("rename refused: "):  # the old file went; the new one is written in its place
        assert res.ok and res.files[TARGET] == NEW and not leftovers(disk, res)


@known("in place damage")
def test_the_in_place_copy_damage_is_named(fileops):
    """An I/O error in the middle of writing a file somebody holds open can't be undone:
    the reply says so and where the whole new file is."""
    disk = plain(held=(TARGET,))
    res = run(fileops, disk, "write", TARGET, NEW, faults=[("write", 2, 225, "target")])
    check_write(fileops, disk, res, NEW, "target in use, write error in place")
    assert not res.ok


# ---- WRITE: the connection goes at every point ---------------------------------------------------

def _cuts(total: int) -> list[int]:
    n = len(TARGET)
    points = {0, 5, n, n + 1, n + CHUNK - 1, n + CHUNK, n + CHUNK + 1, n + 2 * CHUNK + 300,
              n + 3 * CHUNK, total - 1}
    return sorted(p for p in points if p < total)


@pytest.mark.parametrize("disk", [plain(), plain({}), plain(held=(TARGET,)),
                                  plain(reborn=(TARGET, OTHER))],
                         ids=["old file", "no old file", "target in use", "target recreated"])
def test_the_connection_goes_at_every_point_of_a_write(fileops, disk):
    for cut in _cuts(len(TARGET) + len(NEW)):
        res = run(fileops, disk, "write", TARGET, NEW, cut=cut)
        assert not res.alive and res.status is None
        assert res.files.get(TARGET) == disk.files.get(TARGET), cut  # nothing happened at all
        check_write(fileops, disk, res, NEW, f"connection gone: at byte {cut}")


@pytest.mark.parametrize("disk", [plain(), plain(held=(TARGET,))], ids=["old file", "target in use"])
def test_the_reply_is_lost_after_the_write(fileops, disk):
    res = run(fileops, disk, "write", TARGET, NEW, sendfail=1)
    assert not res.alive and res.files[TARGET] == NEW  # it landed; the PC asks again or checks
    check_write(fileops, disk, res, NEW, "connection gone: at the reply")


# ---- FILEWAIT: a DOS call that doesn't come back in time (#70) ------------------------------------

def _hang_points(exe, run_one):
    """Results with the 1st, 2nd, ... DOS call hanging, until no call is left to hang;
    past the first 16, every 5th (a big write is many alike Write calls)."""
    k = 1
    while True:
        res = run_one([("hang", k, 0, "")])
        if not res.hits:
            return
        yield k, res
        k += 1 if k < 16 else 5


@pytest.mark.parametrize("op,data", [("write", NEW), ("packed", BIG)], ids=["write", "packed write"])
@pytest.mark.parametrize("disk", [plain(), plain({}), plain(held=(TARGET,)), plain(reborn=(TARGET, OTHER)),
                                  plain(cap=plain().room(len(NEW) + 400), held=(TARGET,))],
                         ids=["old file", "no old file", "target in use", "target recreated", "in use, full"])
def test_a_call_that_hangs_at_every_step_of_a_write(fileops, op, data, disk):
    """The channel gives up on the call and answers 'timeout'; the call may still land
    later. Neither then nor later is half a file under the real name, unless the reply
    names the whole new one; the next upload works."""
    points = 0
    for k, res in _hang_points(fileops, lambda f: run(fileops, disk, op, TARGET, data, faults=f)):
        assert res.alive and res.status == 2 and res.text.startswith("timeout"), (k, res.text)
        check_write(fileops, disk, res, data, f"{'packed: ' if op == 'packed' else ''}call hangs: DOS call {k}")
        points += 1
    assert points >= 6


def test_a_call_that_hangs_in_an_append(fileops):
    disk = plain()
    for k, res in _hang_points(fileops, lambda f: run(fileops, disk, "append", TARGET, NEW, faults=f)):
        assert res.status == 2, k
        check_write(fileops, disk, res, NEW, f"append: call hangs: DOS call {k}", append=True)


@pytest.mark.parametrize("op", ["read", "checksum", "delete", "rename"])
def test_a_call_that_hangs_in_the_other_commands(fileops, op):
    disk = plain()
    args = {"read": (TARGET, 0), "rename": (TARGET, "Work:d/new")}.get(op, (TARGET,))
    for k, res in _hang_points(fileops, lambda f: run(fileops, disk, op, *args, faults=f)):
        if res.alive and res.status == 0:  # only the last Close hung: the answer was out already
            assert op in ("read", "checksum"), k
            assert res.body[4:] == OLD if op == "read" else int.from_bytes(res.body, "big") == zlib.crc32(OLD)
        elif res.alive:
            assert res.status == 2 and res.text.startswith("timeout"), (op, k)
        else:  # READ: the size was out already, so the link ends
            assert op == "read" and len(res.body) < 4 + len(OLD)
        for files in (res.now, res.files):
            if op == "delete":
                assert files.get(TARGET) in (OLD, None)
            elif op == "rename":
                assert files in ({TARGET: OLD}, {"Work:d/new": OLD})
            else:
                assert files == disk.files
        record("amigentd", op, "call hangs", f"DOS call {k}", "timeout")


# ---- WRITE: a second writer to the same name -----------------------------------------------------

@pytest.mark.parametrize("disk", [plain(), plain({}), pytest.param(
    plain(held=(TARGET,)), marks=marks("second writer, target in use"))], ids=["old file", "no old file", "target in use"])
def test_a_second_writer_at_every_step(fileops, disk):
    other = b"the second writer's file " * 40
    calls = run(fileops, disk, "write", TARGET, NEW).calls
    for at in range(1, calls + 1):
        res = run(fileops, disk, "write", TARGET, NEW, writer=(at, other))
        assert res.second is not None, at
        assert res.files[TARGET] in (NEW, other), at  # one of them, whole
        check_write(fileops, disk, res, NEW, f"second writer: at DOS call {at}", second=other)


# ---- packed WRITE ------------------------------------------------------------------------------

def _packed_cases():
    d = plain()
    yield "clean", d, [], None
    yield "disk full in the first half", plain(cap=d.room(20000)), [], None
    yield "disk full at the end", plain(cap=d.room(len(BIG) - 100)), [], None
    for n in (1, 2, 3):
        yield f"write error: flush {n}", plain(), [("write", n, DISK_FULL, T)], None
    yield "close fails", plain(), [("close", 1, DISK_FULL, T)], None
    yield "rename refused", plain(), [("rename", 1, DISK_FULL, T)], None
    yield "target in use", plain(held=(TARGET,)), [], None
    packed = len(zlib.compress(BIG, 6)) - 6
    for frac in (0, 0.1, 0.5, 0.99):
        cut = len(TARGET) + int(packed * frac)
        yield f"connection gone: {int(frac * 100)}% of the stream", plain(), [], cut


PACKED_CASES = list(_packed_cases())


@pytest.mark.parametrize("label,disk,faults,cut", cases(PACKED_CASES, key=lambda c: "packed: " + c[0]))
def test_a_packed_write_on_a_failing_disk(fileops, label, disk, faults, cut):
    res = run(fileops, disk, "packed", TARGET, BIG, faults=faults, cut=cut)
    if cut is not None:
        assert not res.alive and res.files[TARGET] == OLD
    check_write(fileops, disk, res, BIG, f"packed: {label}")
    if label == "clean":
        assert res.ok


def test_bad_packed_data_leaves_the_old_file(fileops):
    disk = plain()
    res = _raw_packed(fileops, disk, b"\xff" * 300)
    assert res.status == 1 and "bad compressed data" in res.text
    assert res.files[TARGET] == OLD and not leftovers(disk, res)
    record("amigentd", "write", "bad packed data", "", "old kept")


def _raw_packed(exe, disk: Disk, stream: bytes) -> Result:
    lines = [f"dir {d}" for d in disk.dirs] + [f"file {n} {d.hex()}" for n, d in disk.files.items()]
    lines.append(f"op packed {TARGET} {stream.hex()}")
    done = subprocess.run([str(exe)], input="\n".join(lines) + "\n", capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    out = dict(line.partition(" ")[::2] for line in done.stdout.splitlines() if not line.startswith("file"))
    files = {}
    for line in done.stdout.splitlines():
        if line.startswith("file "):
            name, _, data = line[5:].partition(" ")
            files[name] = bytes.fromhex(data) if data != "-" else b""
    status, text, body = _reply(bytes.fromhex(out["reply"]))
    return Result(out["alive"] == "1", status, text, body, None, 0, 0, files)


# ---- APPEND: resumable by design, so a part may stay; never out of order -------------------------

@pytest.mark.parametrize("label,disk,faults,cut", [
    ("clean", plain(), [], None),
    ("disk full mid-piece", plain(cap=plain().room(1500)), [], None),
    ("write error at the last piece", plain(), [("write", 4, DISK_FULL, "target")], None),
    ("close fails", plain(), [("close", 1, DISK_FULL, "target")], None),
    ("open fails", plain(), [("open", 1, IN_USE, "target")], None),
    ("seek to the end fails", plain(), [("seek", 1, 219, "target")], None),
    ("connection gone mid-piece", plain(), [], len(TARGET) + CHUNK + 200),
], ids=lambda v: v if isinstance(v, str) else None)
def test_an_append_on_a_failing_disk(fileops, label, disk, faults, cut):
    res = run(fileops, disk, "append", TARGET, NEW, faults=faults, cut=cut)
    check_write(fileops, disk, res, NEW, f"append: {label}", append=True)


# ---- READ and CHECKSUM: an error, or the link ends; never a short or shifted file as success -------

READ_FAULTS = [
    ("clean", []), ("open fails", [("open", 1, IN_USE, "")]), ("examine fails", [("examine", 1, 225, "")]),
    ("first read fails", [("read", 1, 225, "")]), ("second read fails", [("read", 2, 225, "")]),
    ("last read fails", [("read", 3, 225, "")]), ("first seek fails", [("seek", 1, 219, "")]),
    ("second seek fails", [("seek", 2, 219, "")]), ("read-back differs", [("flip", 2, 0, "")]),
]


@pytest.mark.parametrize("start", [0, 700])
@pytest.mark.parametrize("label,faults", READ_FAULTS, ids=[c[0] for c in READ_FAULTS])
def test_a_read_on_a_failing_disk(fileops, label, faults, start):
    disk = plain()
    res = run(fileops, disk, "read", TARGET, start, faults=faults)
    assert res.files == disk.files  # a read changes nothing
    if res.alive and res.status == 0:
        size = int.from_bytes(res.body[:4], "big")
        assert size == len(OLD) - start and len(res.body) == 4 + size
        if label == "read-back differs":  # the disk lied; only a CRC on the PC can see that
            outcome = "differs" if res.body[4:] != OLD[start:] else "whole"
        else:
            assert res.body[4:] == OLD[start:], label
            outcome = "whole"
    elif res.alive:
        assert res.dos, label
        outcome = "error reply"
    else:  # the size was out already: a short body ends the link, the PC sees it
        size = int.from_bytes(res.body[:4], "big")
        assert len(res.body) < 4 + size, label
        outcome = "link ended"
    record("amigentd", "read", label, f"from {start}", outcome)


@pytest.mark.parametrize("label,faults", [
    ("clean", []), ("open fails", [("open", 1, 225, "")]), ("read fails", [("read", 2, 225, "")]),
    ("read-back differs", [("flip", 1, 0, "")])], ids=lambda v: v if isinstance(v, str) else None)
def test_a_checksum_on_a_failing_disk(fileops, label, faults):
    res = run(fileops, plain(), "checksum", TARGET, faults=faults)
    assert res.alive
    if label == "clean":
        assert res.ok and int.from_bytes(res.body, "big") == zlib.crc32(OLD)
    elif label == "read-back differs":
        assert res.ok and int.from_bytes(res.body, "big") != zlib.crc32(OLD)  # the PC compares and refuses
    else:
        assert res.status == 1 and res.dos
    record("amigentd", "checksum", label, "", "error reply" if res.status else "crc")


# ---- DELETE and RENAME ---------------------------------------------------------------------------

@pytest.mark.parametrize("label,disk,faults,sendfail", [
    ("clean", plain(), [], 0), ("refused", plain(), [("delete", 1, DELETE_PROT, "")], 0),
    ("in use", plain(held=(TARGET,)), [], 0), ("not there", plain({}), [], 0),
    ("reply lost", plain(), [], 1)], ids=lambda v: v if isinstance(v, str) else None)
def test_a_delete_on_a_failing_disk(fileops, label, disk, faults, sendfail):
    res = run(fileops, disk, "delete", TARGET, faults=faults, sendfail=sendfail)
    if res.ok or (sendfail and not res.alive):
        assert TARGET not in res.files
    else:
        assert res.files == disk.files and res.dos
    record("amigentd", "delete", label, "", "gone" if TARGET not in res.files else "kept")
    again = run(fileops, Disk(dict(res.files), res.dirs, disk.held), "write", TARGET, LATER)
    assert again.ok and again.files[TARGET] == LATER


@pytest.mark.parametrize("label,files,faults,cut", [
    ("clean", {TARGET: OLD}, [], None),
    ("refused", {TARGET: OLD}, [("rename", 1, DISK_FULL, "")], None),
    ("new name taken", {TARGET: OLD, "Work:d/new": NEW}, [], None),
    ("connection gone in the new name", {TARGET: OLD}, [], len(TARGET) + 3)],
    ids=lambda v: v if isinstance(v, str) else None)
def test_a_rename_on_a_failing_disk(fileops, label, files, faults, cut):
    disk = plain(files)
    res = run(fileops, disk, "rename", TARGET, "Work:d/new", faults=faults, cut=cut)
    if res.ok:
        assert res.files == {"Work:d/new": OLD}
    else:
        assert res.files == files  # both names as they were
    record("amigentd", "rename", label, "", "moved" if res.ok else "unchanged")


# ---- the fuzzer ---------------------------------------------------------------------------------

KINDS = ("open", "read", "write", "close", "seek", "rename", "delete", "lock", "examine", "setsize", "hang")


def random_case(rnd: random.Random) -> dict:
    files = {TARGET: OLD} if rnd.random() < 0.8 else {}
    disk = Disk(files, held=(TARGET,) if files and rnd.random() < 0.25 else (),
                reborn=(TARGET, OTHER) if rnd.random() < 0.15 else None)
    op = rnd.choice(["write"] * 6 + ["packed", "append", "read", "checksum", "delete", "rename"])
    data = BIG if op == "packed" else NEW
    if op == "append" and not files:
        op = "write"
    if rnd.random() < 0.3:
        disk.cap = disk.room(rnd.randrange(0, len(data) * 2))
    faults = []
    for _ in range(rnd.choice([0, 1, 1, 2, 2, 3])):
        kind = rnd.choice(KINDS)
        errors = [DISK_FULL, 225, IN_USE, DELETE_PROT, WRITE_PROT, NOT_FOUND]
        if kind != "rename":  # a rename says 'exists' only when something is there; the disk does that
            errors.append(EXISTS)
        faults.append((kind, rnd.choice([0, 1, 1, 2, 3, 4]), rnd.choice(errors), rnd.choice(["", T, "target"])))
    request = len(TARGET) + (len(zlib.compress(data, 6)) if op == "packed" else len(data))
    return {"disk": disk, "op": op, "data": data, "faults": faults,
            "cut": rnd.randrange(request) if rnd.random() < 0.2 else None,
            "sendfail": 1 if rnd.random() < 0.1 else 0,
            "writer": (rnd.randrange(1, 30), b"second " * 30) if op == "write" and rnd.random() < 0.2 else None}


def fuzz_one(exe, case: dict) -> str:
    disk, op = case["disk"], case["op"]
    kw = dict(faults=case["faults"], cut=case["cut"], sendfail=case["sendfail"])
    if op in ("write", "packed", "append"):
        res = run(exe, disk, op, TARGET, case["data"], writer=case["writer"], **kw)
        second = case["writer"][1] if case["writer"] and res.second else None
        # only a refused delete of the temporary file itself leaves one the reply can't name
        unnamed = any(f[0] == "delete" and f[3] != "target" for f in case["faults"])
        check_write(exe, disk, res, case["data"], f"fuzz {op}", append=op == "append", second=second,
                    unnamed_ok=unnamed)
    elif op == "read":
        res = run(exe, disk, op, TARGET, 0, **kw)
        assert res.files == disk.files
        if res.ok and not any(f[0] == "flip" for f in case["faults"]):
            assert res.body[4:] == OLD
    elif op == "checksum":
        res = run(exe, disk, op, TARGET, **kw)
        assert res.files == disk.files
        if res.ok:
            assert int.from_bytes(res.body, "big") == zlib.crc32(OLD)
    elif op == "delete":
        res = run(exe, disk, op, TARGET, **kw)
        assert res.files.get(TARGET) in (disk.files.get(TARGET), None, OTHER)
        if res.ok:
            assert res.files.get(TARGET) in (None, OTHER)
    else:
        res = run(exe, disk, op, TARGET, "Work:d/new", **kw)
        if res.ok:
            assert res.files.get("Work:d/new") == disk.files.get(TARGET)
        else:  # or the line went after it, or a call that hung did it later
            assert res.files == disk.files or (not res.alive or res.hung) and res.files.get("Work:d/new") == OLD
    return op


@known("fuzz")
def test_fuzz_random_faults(fileops):
    """Random sequences of faults; AMIGENT_FUZZ_RUNS=5000 (and AMIGENT_FUZZ_SEED) for a long run."""
    seed = fuzz_seed(73)
    rnd = random.Random(seed)
    for i in range(fuzz_runs(150)):
        case = random_case(rnd)
        try:
            op = fuzz_one(fileops, case)
        except AssertionError as e:
            raise AssertionError(f"seed {seed}, case {i}: {case['op']} {case['faults']} cut={case['cut']} "
                                 f"held={case['disk'].held} reborn={bool(case['disk'].reborn)} "
                                 f"cap={case['disk'].cap} writer={case['writer'] and case['writer'][0]}: {e}")
        record("amigentd", "packed write" if op == "packed" else op, "random faults", f"seed {seed}", "ok")


@pytest.mark.parametrize("prefix", [0, 123, len(NEW)])
def test_checked_append_replays_only_the_missing_suffix(fileops, prefix):
    disk = Disk({TARGET: OLD + NEW[:prefix]})
    result = run(fileops, disk, "checked", TARGET, NEW.hex(), len(OLD))
    assert result.ok and result.files[TARGET] == OLD + NEW


def test_checked_append_refuses_a_conflicting_prefix(fileops):
    disk = Disk({TARGET: OLD + b"wrong"})
    result = run(fileops, disk, "checked", TARGET, NEW.hex(), len(OLD))
    assert not result.ok and result.files == disk.files


@pytest.mark.parametrize("error,source", [(IN_USE, TARGET), (EXISTS, "Work:d/data")])
def test_publish_copies_over_a_busy_or_recreated_file(fileops, error, source):
    stage = "Work:d/data"
    disk = Disk({TARGET: OLD, stage: NEW}, reborn=(TARGET, OTHER))
    result = run(fileops, disk, "publish", stage, TARGET, faults=[("rename", 1, error, source)])
    assert result.ok and result.files == {TARGET: NEW}


def test_publish_keeps_stage_after_partial_copy(fileops):
    stage = "Work:d/data"
    disk = Disk({TARGET: OLD, stage: NEW})
    result = run(fileops, disk, "publish", stage, TARGET,
                 faults=[("rename", 1, IN_USE, TARGET), ("write", 2, DISK_FULL, TARGET)])
    assert not result.ok and result.files[stage] == NEW


def test_publish_retains_locked_backup(fileops):
    stage = "Work:d/data"
    disk = Disk({TARGET: OLD, stage: NEW})
    result = run(fileops, disk, "publish", stage, TARGET, faults=[("delete", 1, IN_USE, ".old")])
    assert result.ok and result.files == {TARGET: NEW, stage + ".old": OLD}
