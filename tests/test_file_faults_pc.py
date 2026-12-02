"""The PC side of a transfer when storage fails (#73): files.put and files.get, the
viewer's upload, the resumable upload, amiga_replace_file and the install guard.

amigentd's own WRITE is all or nothing (tests/test_file_faults_c.py checks that
against a failing disk); here the Amiga answers with a refusal, the line goes
before or after a request, a read-back differs, or this PC's own disk fills up.
After each case: the old file is still there or the new one is complete, nothing
half-written stands under the real name, and a later transfer works.
"""

from __future__ import annotations

import errno
import io
import random
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from amigent import files, server, transfer
from amigent.channel import AmigaChannel
from amigent.errors import AmigaError
from amigent.viewer import UPLOAD_CHUNK, Viewer
from faultlog import fuzz_runs, fuzz_seed, record
from fakeamiga import FakeAmiga


READ, WRITE, STAT, DELETE, RENAME, CHECKSUM, DIR = 22, 23, 25, 26, 27, 29, 24
NAMES = {READ: "READ", WRITE: "WRITE", STAT: "STAT", DELETE: "DELETE", RENAME: "RENAME",
         CHECKSUM: "CHECKSUM", DIR: "DIR", 28: "MAKEDIR"}
ACTIONS = ("refused", "line gone before", "line gone after", "read-back differs")


class FaultyAmiga(FakeAmiga):
    """FakeAmiga with a plan: the nth request of a command is refused (as amigentd
    refuses: nothing changed), loses the line before or after it was done, or lands
    with one byte flipped."""

    def __init__(self):
        super().__init__()
        self.plan: dict[tuple[int, int], str] = {}
        self.seen: dict[int, int] = {}
        self.hit: list[tuple[int, int, str]] = []

    def _channel(self, rd, cmd, arg, x, y, w, h):
        n = self.seen[cmd] = self.seen.get(cmd, 0) + 1
        action = self.plan.get((cmd, n))
        if action is None:
            return super()._channel(rd, cmd, arg, x, y, w, h)
        self.hit.append((cmd, n, action))
        if action == "line gone before":
            raise OSError("the line went")  # _serve closes the connection; nothing was done
        if action == "refused":
            path = rd.read(x).decode("iso-8859-1")
            rd.read((w << 16 | h) if cmd == WRITE else y if cmd == RENAME else 0)
            return self.fail(f"Disk ist voll; {path} [221]")
        if action == "read-back differs":
            path = rd.read(x).decode("iso-8859-1")
            if cmd == WRITE:
                data = rd.read(w << 16 | h)
                if data:
                    data = bytes([data[0] ^ 0xFF]) + data[1:]
                with self.lock:
                    self.files[path] = (self.files.get(path, b"") if arg & 1 else b"") + data
                return self.ok()
            if cmd == CHECKSUM and path in self.files:
                return self.ok(struct.pack(">I", zlib.crc32(self.files[path]) ^ 1))
            if cmd == READ and path in self.files:
                data = bytearray(self.files[path])
                if data:
                    data[len(data) // 2] ^= 0x5A
                return self.ok(struct.pack(">I", len(data)) + bytes(data))
            raise AssertionError(f"no read-back for command {cmd}")
        answer = super()._channel(rd, cmd, arg, x, y, w, h)  # line gone after: done, no answer
        raise OSError("the line went after the request")


@pytest.fixture
def amiga():
    fake = FaultyAmiga()
    yield fake
    fake.close()


def channel(port):
    return AmigaChannel("127.0.0.1", port, timeout=5, key="")


def sequence(amiga, fn) -> list[tuple[int, int]]:
    """The requests fn makes when nothing fails: (command, nth of it)."""
    seen, order = {}, []
    real = FaultyAmiga._channel

    def spy(self, rd, cmd, *rest):
        seen[cmd] = seen.get(cmd, 0) + 1
        order.append((cmd, seen[cmd]))
        return real(self, rd, cmd, *rest)

    FaultyAmiga._channel = spy
    try:
        fn()
    finally:
        FaultyAmiga._channel = real
    return order


OLD = b"the old file " * 100
SMALL = b"a new small file " * 50
BIG = bytes(random.Random(3).getrandbits(8) for _ in range(40_000))  # above files.CHECK_FROM


# ---- files.put: one file --------------------------------------------------------------------

@pytest.mark.parametrize("new", [SMALL, BIG], ids=["small", "big"])
def test_put_one_file_with_a_fault_at_every_request(amiga, tmp_path, new):
    local = tmp_path / "new"
    local.write_bytes(new)
    probe = FaultyAmiga()
    probe.add("Work:d/file", OLD)
    steps = sequence(probe, lambda: files.put(channel(probe.port), local, "Work:d/file"))
    probe.close()
    assert steps and steps[-1][0] == WRITE
    for step in steps:
        for action in ACTIONS:
            if action == "read-back differs" and step[0] != CHECKSUM:
                continue
            amiga.files.clear()
            amiga.add("Work:d/file", OLD)
            amiga.plan, amiga.seen = {step: action}, {}
            try:
                said = files.put(channel(amiga.port), local, "Work:d/file")
                error = None
            except (AmigaError, OSError) as e:
                said, error = "", e
            got = amiga.files["Work:d/file"]
            assert got in (OLD, new), (step, action)
            if error is None:
                assert got == new or "already there" not in said, (step, action)
                assert got == new, (step, action, said)
            label = f"{NAMES[step[0]]} #{step[1]}"
            record("pc", "put file", action, label, "complete" if got == new else "old kept")
            amiga.plan = {}
            files.put(channel(amiga.port), local, "Work:d/file")
            assert amiga.files["Work:d/file"] == new


def test_put_says_done_when_the_amiga_wrote_a_different_file(amiga, tmp_path):
    """files.put does not read the file back (a CRC per file is slow on a 68000):
    a disk that writes something else goes unnoticed here. amiga_replace_file,
    the viewer's upload and amigent.transfer compare; their tests are below."""
    local = tmp_path / "new"
    local.write_bytes(SMALL)
    amiga.add("Work:d/file", OLD)
    amiga.plan = {(WRITE, 1): "read-back differs"}
    assert files.put(channel(amiga.port), local, "Work:d/file").startswith("copied 1")
    assert amiga.files["Work:d/file"] != SMALL
    record("pc", "put file", "read-back differs", "WRITE #1", "not compared")


# ---- files.put: a tree, pipelined -----------------------------------------------------------

def make_tree(root: Path, version: bytes) -> Path:
    for i in range(6):
        f = root / f"d{i % 2}" / f"f{i}.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(version + bytes([i]) * (300 + i))
    return root


def test_put_tree_with_a_fault_at_every_request(amiga, tmp_path):
    src = make_tree(tmp_path / "v2", b"v2")
    old = {f"Work:t/{p.relative_to(src).as_posix()}": b"v1" + p.read_bytes()[2:]
           for p in src.rglob("*") if p.is_file()}
    probe = FaultyAmiga()
    for k, v in old.items():
        probe.add(k, v)
    steps = sequence(probe, lambda: files.put(channel(probe.port), src, "Work:t"))
    probe.close()
    for step in steps:
        for action in ACTIONS[:3]:
            amiga.files.clear()
            amiga.dirs.clear()
            for k, v in old.items():
                amiga.add(k, v)
            amiga.plan, amiga.seen = {step: action}, {}
            try:
                files.put(channel(amiga.port), src, "Work:t")
                failed = False
            except (AmigaError, OSError):
                failed = True
            for name, before in old.items():
                new = (src / name[len("Work:t/"):]).read_bytes()
                assert amiga.files[name] in (before, new), (step, action, name)
                if not failed:
                    assert amiga.files[name] == new, (step, action, name)
            record("pc", "put tree", action, f"{NAMES[step[0]]} #{step[1]}", "failed" if failed else "complete")
            amiga.plan = {}
            files.put(channel(amiga.port), src, "Work:t")
            assert all(amiga.files[n] == (src / n[len("Work:t/"):]).read_bytes() for n in old)


# ---- files.get: this PC's disk fills up ----------------------------------------------------------

class FullDisk:
    """Path.open for writing that puts half of what it gets on the disk, then: no space left."""

    def __init__(self, monkeypatch, after: int = 1):
        self.after, self.opened = after, 0
        real = Path.open

        def open_(path, mode="r", *a, **kw):
            f = real(path, mode, *a, **kw)
            if "w" not in mode and "x" not in mode and "a" not in mode:
                return f
            self.opened += 1
            if self.opened < self.after:
                return f
            return _Filling(f)

        def write_bytes(path, data):
            with path.open("wb") as f:
                return f.write(data)

        monkeypatch.setattr(Path, "open", open_)
        monkeypatch.setattr(Path, "write_bytes", write_bytes)  # not every Python goes through open


class _Filling(io.RawIOBase):
    def __init__(self, f):
        self.f = f

    def writable(self):
        return True

    def write(self, b):
        b = bytes(b)
        self.f.write(b[:len(b) // 2])
        self.f.flush()
        raise OSError(errno.ENOSPC, "No space left on device")

    def close(self):
        self.f.close()
        super().close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def test_get_keeps_the_old_local_file_when_this_disk_is_full(amiga, tmp_path, monkeypatch):
    amiga.add("Work:d/file", SMALL)
    local = tmp_path / "file"
    local.write_bytes(OLD)
    with monkeypatch.context() as m:
        FullDisk(m)
        with pytest.raises(OSError):
            files.get(channel(amiga.port), "Work:d/file", local)
    assert local.read_bytes() == OLD
    assert sorted(p.name for p in tmp_path.iterdir()) == ["file"]  # nothing left half-written
    record("pc", "get file", "PC disk full", "", "old kept")
    files.get(channel(amiga.port), "Work:d/file", local)
    assert local.read_bytes() == SMALL


@pytest.mark.parametrize("nth", [1, 3, 6])
def test_get_tree_keeps_old_local_files_when_this_disk_fills_up(amiga, tmp_path, monkeypatch, nth):
    src = make_tree(tmp_path / "src", b"v2")
    for p in src.rglob("*"):
        if p.is_file():
            amiga.add(f"Work:t/{p.relative_to(src).as_posix()}", p.read_bytes())
    dest = make_tree(tmp_path / "dest", b"v1")
    before = {p: p.read_bytes() for p in dest.rglob("*") if p.is_file()}
    with monkeypatch.context() as m:
        FullDisk(m, after=nth)
        with pytest.raises(OSError):
            files.get(channel(amiga.port), "Work:t", dest)
    for p, data in before.items():
        new = (src / p.relative_to(dest)).read_bytes()
        assert p.read_bytes() in (data, new), p
    assert sorted(p for p in dest.rglob("*") if p.is_file()) == sorted(before)
    record("pc", "get tree", "PC disk full", f"file {nth}", "old kept")
    files.get(channel(amiga.port), "Work:t", dest)
    assert all(p.read_bytes() == (src / p.relative_to(dest)).read_bytes() for p in before)


@pytest.mark.parametrize("action", ["refused", "line gone before", "line gone after", "read-back differs"])
def test_get_with_a_fault_on_the_amiga_side(amiga, tmp_path, action):
    amiga.add("Work:d/file", SMALL)
    local = tmp_path / "file"
    local.write_bytes(OLD)
    amiga.plan = {(READ, 1): action}
    try:
        files.get(channel(amiga.port), "Work:d/file", local)
    except (AmigaError, OSError):
        pass
    assert local.read_bytes() in (OLD, SMALL) or action == "read-back differs"
    record("pc", "get file", action, "READ #1", "complete" if local.read_bytes() == SMALL else
           "old kept" if local.read_bytes() == OLD else "not compared")
    amiga.plan = {}
    files.get(channel(amiga.port), "Work:d/file", local)
    assert local.read_bytes() == SMALL


# ---- a Commands-like Amiga for the multi-step paths ------------------------------------------------

class PyAmiga:
    """The calls a Commands object answers, on a dict, with faults by plan:
    {(method, nth): 'refused' | 'line gone before' | 'line gone after' | 'read-back differs'}.
    A refused WRITE leaves the file as it was (amigentd's promise); a refused APPEND
    leaves part of its data, as a full disk does."""

    def __init__(self, files_=None, plan=None, in_use=()):
        self.files = dict(files_ or {})
        self.plan = dict(plan or {})
        self.seen: dict[str, int] = {}
        self.calls: list[str] = []
        self.in_use = set(in_use)
        self.connected = True

    def _fault(self, method: str):
        n = self.seen[method] = self.seen.get(method, 0) + 1
        self.calls.append(method)
        return self.plan.get((method, n))

    def connect(self):
        self.connected = True

    def close(self):
        self.connected = False

    def write_file(self, path, data, append=False):
        method = "append" if append else "write"
        action = self._fault(method)
        if action == "line gone before":
            raise OSError("the line went")
        if action == "refused":
            if append:
                self.files[path] = self.files.get(path, b"") + data[:len(data) // 2]
            raise AmigaError("Disk ist voll (the disk is full)", 1, 221)
        if action == "read-back differs" and data:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        self.files[path] = (self.files.get(path, b"") if append else b"") + data
        if action == "line gone after":
            raise OSError("the line went after the request")

    def _simple(self, method, path):
        action = self._fault(method)
        if action == "line gone before":
            raise OSError("the line went")
        if action == "refused":
            raise AmigaError("Lesefehler", 1, 225)
        if path not in self.files:
            raise AmigaError("Objekt nicht gefunden", 1, 205)
        return action

    def checksum(self, path, size=0):
        action = self._simple("checksum", path)
        crc = zlib.crc32(self.files[path]) ^ (1 if action == "read-back differs" else 0)
        if action == "line gone after":
            raise OSError("the line went after the request")
        return crc

    def stat(self, path):
        self._simple("stat", path)
        return {"type": "file", "size": str(len(self.files[path]))}

    def read_file(self, path):
        self._simple("read", path)
        return self.files[path]

    def delete(self, path):
        self._simple("delete", path)
        if path in self.in_use:
            raise AmigaError("Objekt ist in Gebrauch", 1, 202)
        del self.files[path]

    def rename(self, old, new):
        action = self._fault("rename")
        if action == "line gone before":
            raise OSError("the line went")
        if action == "refused":
            raise AmigaError("Disk ist schreibgeschützt", 1, 214)
        if old not in self.files:
            raise AmigaError("Objekt nicht gefunden", 1, 205)
        if new in self.files:
            raise AmigaError("Objekt existiert bereits", 1, 203)
        self.files[new] = self.files.pop(old)
        if action == "line gone after":
            raise OSError("the line went after the request")


def steps_of(run) -> list[tuple[str, int]]:
    """(method, nth) of every call a clean run makes."""
    amiga = run(None)
    seen, out = {}, []
    for m in amiga.calls:
        seen[m] = seen.get(m, 0) + 1
        out.append((m, seen[m]))
    return out


# ---- the viewer's upload ------------------------------------------------------------------------

def viewer_with(amiga: PyAmiga) -> Viewer:
    import threading
    v = object.__new__(Viewer)
    v.ctl, v.ctl_lock, v.enabled = amiga, threading.Lock(), True
    v.events = []
    v.event = lambda kind, **kw: v.events.append((kind, kw))
    return v


UPLOAD = bytes(random.Random(5).getrandbits(8) for _ in range(UPLOAD_CHUNK * 3 + 1000))
TARGET = "Work:d/upload.bin"


def upload(amiga: PyAmiga, data: bytes = UPLOAD) -> tuple[Viewer, str]:
    v = viewer_with(amiga)
    job = {"id": "j1", "path": TARGET, "size": len(data)}
    v._upload(job, data)
    return v, v.events[-1][1]["state"]


def whole_part_named(amiga: PyAmiga, v: Viewer, data: bytes) -> bool:
    kind, said = v.events[-1]
    return said["state"] == "failed" and any(
        n in said["error"] and amiga.files[n] == data for n in amiga.files if n != TARGET)


@pytest.mark.parametrize("data", [UPLOAD, UPLOAD[:1000]], ids=["in pieces", "one piece"])
@pytest.mark.parametrize("in_use", [False, True], ids=["", "target in use"])
def test_a_viewer_upload_with_a_fault_at_every_step(data, in_use):
    def run(plan):
        a = PyAmiga({TARGET: OLD}, plan, in_use=[TARGET] if in_use else [])
        upload(a, data)
        return a

    for step in steps_of(lambda plan: run(plan)):
        for action in ACTIONS:
            amiga = PyAmiga({TARGET: OLD}, {step: action}, in_use=[TARGET] if in_use else [])
            v, state = upload(amiga, data)
            got = amiga.files.get(TARGET)
            # or the old one went and the new one could not take its name: then the error
            # says where the whole new file is
            assert got in (OLD, data) or whole_part_named(amiga, v, data), \
                (step, action, state, None if got is None else len(got))
            if state == "done":
                assert got == data, (step, action)
            leftovers = [n for n in amiga.files if n != TARGET]
            if leftovers:  # when the error says where, or when deleting the part was refused
                said = v.events[-1][1].get("error", "")
                assert any(n in said for n in leftovers) or step[0] == "delete", \
                    (step, action, leftovers, v.events[-1])
            record("pc", "viewer upload", action, f"{step[0]} #{step[1]}",
                   "complete" if got == data else "old kept")
            amiga.plan = {}
            v2, state2 = upload(amiga, data)
            assert state2 == "done" and amiga.files[TARGET] == data, (step, action, v2.events[-1])


# ---- amigent.transfer: resumable, so it keeps going ---------------------------------------------

def test_the_resumable_upload_gets_there_through_every_fault(tmp_path, monkeypatch):
    data = bytes(random.Random(7).getrandbits(8) for _ in range(5000))
    local = tmp_path / "big"
    local.write_bytes(data)
    monkeypatch.setattr(transfer, "BLOCK", 1024)
    monkeypatch.setattr(transfer.time, "sleep", lambda s: None)
    monkeypatch.setattr("builtins.print", lambda *a, **k: None)

    def run(plan, old=OLD):
        amiga = PyAmiga({"Work:big": old} if old is not None else {}, plan)
        monkeypatch.setattr(transfer, "Commands", lambda host, timeout: amiga)
        try:
            transfer.upload("amiga", local, "Work:big")
        except SystemExit as e:
            return amiga, str(e)
        return amiga, ""

    for step in steps_of(lambda plan: run(plan)[0]):
        for action in ACTIONS:
            amiga, stopped = run({step: action})
            got = amiga.files["Work:big"]
            if stopped:  # a wrong CRC at the end: it says the file is damaged and stops
                assert "checksum mismatch" in stopped and action == "read-back differs", (step, action)
                outcome = "stopped: says damaged"
            else:
                assert got == data, (step, action)
                outcome = "complete"
            record("pc", "resumable upload", action, f"{step[0]} #{step[1]}", outcome)
            again, stopped = run({}, old=got)
            assert not stopped and again.files["Work:big"] == data


def test_the_resumable_upload_goes_on_only_from_its_own_start(tmp_path, monkeypatch):
    data = bytes(random.Random(8).getrandbits(8) for _ in range(5000))
    local = tmp_path / "big"
    local.write_bytes(data)
    monkeypatch.setattr(transfer, "BLOCK", 1024)
    monkeypatch.setattr("builtins.print", lambda *a, **k: None)
    for there, appends in ((data[:2048], 3), (OLD, 4)):  # its own start; another, shorter file
        amiga = PyAmiga({"Work:big": there})
        monkeypatch.setattr(transfer, "Commands", lambda host, timeout: amiga)
        transfer.upload("amiga", local, "Work:big")
        assert amiga.files["Work:big"] == data
        assert amiga.calls.count("append") == appends
        assert amiga.calls.count("write") == (0 if there == data[:2048] else 1)  # from the start


# ---- amiga_replace_file: a fault at every step ---------------------------------------------------

class ReplaceAmiga(PyAmiga):
    def exec(self, command, cd=None, timeout=30):
        import re
        a, b = re.fullmatch(r'Copy "(.+)" "(.+)" CLONE QUIET', command).groups()
        action = self._fault("copy")
        if action == "line gone before":
            raise OSError("the line went")
        if action == "refused" or a not in self.files:
            return SimpleNamespace(rc=20, output="disk full")
        self.files[b] = self.files[a] if action != "read-back differs" else b"x" + self.files[a][1:]
        if action == "line gone after":
            raise OSError("the line went after the request")
        return SimpleNamespace(rc=0, output="")


NEWPROG = b"the new program, a bit longer " * 20


def test_replace_file_with_a_fault_at_every_step(monkeypatch, machine_session, tmp_path):
    local = tmp_path / "prog"
    local.write_bytes(NEWPROG)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "amiga_mkdir", lambda path: "")
    monkeypatch.setattr(server, "_installs_open", lambda: False)
    monkeypatch.setattr(server.files, "put", lambda ctl, src, path: ctl.write_file(path, src.read_bytes()))

    def run(plan):
        amiga = ReplaceAmiga({"C:prog": OLD}, plan)
        monkeypatch.setattr(machine_session, "ctl", amiga)
        try:
            return amiga, server.amiga_replace_file(str(local), "C:prog", "Work:Backup"), None
        except (AmigaError, OSError) as e:
            return amiga, "", e

    for step in steps_of(lambda plan: run(plan)[0]):
        for action in ACTIONS:
            amiga, said, error = run({step: action})
            got, kept = amiga.files.get("C:prog"), amiga.files.get("Work:Backup/prog")
            if error is None:
                assert got == NEWPROG and kept == OLD, (step, action)
                outcome = "complete"
            elif got == OLD:
                outcome = "old kept"
            else:  # the old one could not go back: the reply says where it is, and it is whole
                assert "It is in Work:Backup/prog" in str(error) or "see Work:Backup/prog" in str(error), \
                    (step, action, str(error))
                assert kept == OLD, (step, action)
                outcome = "old in the backup, named"
            record("pc", "replace file", action, f"{step[0]} #{step[1]}", outcome)


# ---- the install guard: nothing is written before the old files are safe ---------------------------

@pytest.mark.parametrize("fault", ["script refused", "script line gone", "copy fails"])
def test_put_writes_nothing_when_the_install_guard_fails(monkeypatch, machine_session, tmp_path, fault):
    local = tmp_path / "lib"
    local.write_bytes(b"new library")
    amiga = PyAmiga({"LIBS:x.library": b"old library"},
                    {("write", 1): {"script refused": "refused", "script line gone": "line gone before"}
                     .get(fault)} if fault != "copy fails" else {})
    amiga.exec = lambda command, timeout=600: SimpleNamespace(rc=20, output="Copy: disk full")
    record_ = SimpleNamespace(name="lib", copied=[])
    monkeypatch.setattr(machine_session, "ctl", amiga)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "_installs_open", lambda: True)
    monkeypatch.setattr(server, "_open_installs", lambda: [record_])
    monkeypatch.setattr(server.install, "to_guard", lambda record, fulls: list(fulls))
    monkeypatch.setattr(server.install, "guard_script", lambda record, todo: "Copy x y\n")
    monkeypatch.setattr(server.install, "save", lambda amiga_, record: None)
    puts = []
    monkeypatch.setattr(server.files, "put", lambda ctl, src, path: puts.append(path))
    with pytest.raises((AmigaError, OSError)):
        server.amiga_put(str(local), "LIBS:x.library")
    assert not puts and amiga.files["LIBS:x.library"] == b"old library" and record_.copied == []
    record("pc", "install guard", fault, "", "nothing written")


# ---- the fuzzer: random faults on random transfers --------------------------------------------------

def test_fuzz_pc_transfers(tmp_path, monkeypatch):
    """Random faults on the viewer's upload; AMIGENT_FUZZ_RUNS for a long run."""
    seed = fuzz_seed(73)
    rnd = random.Random(seed)
    methods = ["write", "append", "checksum", "delete", "rename", "stat"]
    for i in range(fuzz_runs(60)):
        data = UPLOAD[:rnd.choice([10, 1000, UPLOAD_CHUNK, UPLOAD_CHUNK + 1, len(UPLOAD)])]
        plan = {(rnd.choice(methods), rnd.randint(1, 4)): rnd.choice(ACTIONS) for _ in range(rnd.randint(0, 3))}
        old = {TARGET: OLD} if rnd.random() < 0.8 else {}
        amiga = PyAmiga(old, plan, in_use=[TARGET] if old and rnd.random() < 0.3 else [])
        v, state = upload(amiga, data)
        got = amiga.files.get(TARGET)
        context = f"seed {seed}, case {i}: {plan} {len(data)} bytes, in use {bool(amiga.in_use)}"
        assert got in (old.get(TARGET), data) or whole_part_named(amiga, v, data), context
        if state == "done":
            assert got == data, context
        amiga.plan = {}
        assert upload(amiga, data)[1] == "done" and amiga.files[TARGET] == data, context
        record("pc", "viewer upload", "random faults", f"seed {seed}", "ok")
