"""APPEND_AT and PUBLISH (#54) on the failing disk of tests/c/fileops_prelude.h.

append_at, c_append_at, publish_file and c_publish are cut out of amigentd.c
with the other file commands (see test_file_faults_c.py). A block sent again
must never be appended twice; a publish leaves the target either as it was or
whole and new, and the new content is never lost.
"""

from __future__ import annotations

import shutil
import subprocess
import zlib

import pytest

from test_file_faults_c import Disk, build, run

STAGE = "Work:d/ag-0123456789abcdef01234567/data"
FOLDER = "Work:d/ag-0123456789abcdef01234567"
TARGET = "Work:d/target"
OLD = bytes((i * 7 + 3) & 0xFF for i in range(2500))
NEW = bytes((i * 13 + 1) & 0xFF for i in range(3500))
SEEK_ERROR, EXISTS, DELETE_PROT, WRITE_PROT, BAD_NUMBER = 219, 203, 222, 214, 115


@pytest.fixture(scope="module")
def exe(tmp_path_factory):
    if not shutil.which("gcc"):
        pytest.skip("no gcc")
    return build(tmp_path_factory.mktemp("publish"))


def disk(files: dict, **kw) -> Disk:
    return Disk(dict(files), dirs=("Work:d", FOLDER), **kw)


def attrs(exe, d: Disk, op: str, *args, extra=()) -> dict:
    """The protection bits and comments as the command left them."""
    lines = [f"dir {x}" for x in d.dirs] + [f"file {n} {v.hex()}" for n, v in d.files.items()]
    lines += list(extra) + [" ".join(["op", op, *map(str, args)])]
    out = subprocess.run([str(exe)], input="\n".join(lines) + "\n", capture_output=True, text=True).stdout
    found = {}
    for line in out.split("state late")[0].splitlines():
        if line.startswith("attr "):
            _, name, prot, *comment = line.split(" ")
            found[name] = (int(prot), " ".join(comment))
    return found


def append(exe, d: Disk, offset: int, data: bytes, faults=()):
    return run(exe, d, "appendat", STAGE, offset, data.hex(), faults=faults)


# ---- APPEND_AT -------------------------------------------------------------------------------

def test_a_first_block_makes_the_file(exe):
    res = append(exe, disk({}), 0, NEW[:1000])
    assert res.ok and res.files[STAGE] == NEW[:1000]


def test_a_block_sent_again_is_not_appended_twice(exe):
    res = append(exe, disk({STAGE: NEW[:2000]}), 1000, NEW[1000:2000])
    assert res.ok and res.files[STAGE] == NEW[:2000]


def test_a_block_that_landed_half_gets_its_rest(exe):
    res = append(exe, disk({STAGE: NEW[:1500]}), 1000, NEW[1000:2000])
    assert res.ok and res.files[STAGE] == NEW[:2000]


@pytest.mark.parametrize("there, offset", [
    (NEW[:999] + b"X", 0),          # the part there differs from the block
    (NEW[:500], 1000),              # a gap
    (NEW[:3000], 1000),             # more there than the block reaches
])
def test_what_does_not_fit_is_refused_and_left_alone(exe, there, offset):
    res = append(exe, disk({STAGE: there}), offset, NEW[offset:offset + 1000])
    assert res.alive and res.dos == SEEK_ERROR
    assert res.files[STAGE] == there


def test_no_file_and_an_offset_is_refused(exe):
    res = append(exe, disk({}), 1000, NEW[1000:2000])
    assert res.alive and res.status and STAGE not in res.files


@pytest.mark.parametrize("kind", ["open", "read", "write", "seek", "close", "lock", "examine"])
def test_a_failing_call_leaves_a_prefix_a_resend_completes(exe, kind):
    for nth in (1, 2, 3):
        res = append(exe, disk({STAGE: NEW[:1000]}), 1000, NEW[1000:3000], faults=[(kind, nth, 221)])
        got = res.files.get(STAGE, b"")
        assert NEW.startswith(got), (kind, nth)  # never a wrong byte
        again = append(exe, disk({STAGE: got}), 1000, NEW[1000:3000])
        assert again.ok and again.files[STAGE] == NEW[:3000], (kind, nth)


def packed(exe, d: Disk, offset: int, data: bytes, stream: bytes | None = None):
    if stream is None:
        z = zlib.compressobj(6, zlib.DEFLATED, -15)
        stream = z.compress(data) + z.flush()
    body = len(stream).to_bytes(2, "big") + stream
    return run(exe, d, "appendatz", STAGE, offset, body.hex(), len(data))


def test_a_packed_block_goes_in_unpacked(exe):
    data = b"Workbench library " * 100
    res = packed(exe, disk({STAGE: b""}), 0, data)
    assert res.ok and res.files[STAGE] == data


def test_bad_packed_data_never_reaches_the_file(exe):
    data = b"Workbench library " * 100
    res = packed(exe, disk({STAGE: b"abc"}), 3, data, stream=b"\xff" * 40)
    assert res.alive and res.dos == BAD_NUMBER and res.files[STAGE] == b"abc"
    longer = packed(exe, disk({STAGE: b"abc"}), 3, data[:10], stream=zlib.compress(data)[2:-4])
    assert longer.alive and longer.status and longer.files[STAGE] == b"abc"


# ---- READ with a range -------------------------------------------------------------------------

def test_a_ranged_read_stops_at_its_length(exe):
    res = run(exe, disk({TARGET: OLD}), "read", TARGET, 100, 300)
    assert res.ok and res.body == (300).to_bytes(4, "big") + OLD[100:400]
    end = run(exe, disk({TARGET: OLD}), "read", TARGET, 2400, 300)
    assert end.ok and end.body == (100).to_bytes(4, "big") + OLD[2400:]


# ---- PUBLISH -------------------------------------------------------------------------------------

def publish(exe, d: Disk, faults=()):
    return run(exe, d, "publish", STAGE, TARGET, faults=faults)


def test_publish_without_a_target_renames(exe):
    res = publish(exe, disk({STAGE: NEW}))
    assert res.ok and res.files == {TARGET: NEW}


def test_publish_replaces_and_keeps_comment_and_bits(exe):
    res = publish(exe, disk({STAGE: NEW, TARGET: OLD}))
    assert res.ok and res.files == {TARGET: NEW}
    kept = attrs(exe, disk({STAGE: NEW, TARGET: OLD}), "publish", STAGE, TARGET,
                 extra=[f"attr {TARGET} 16 a-comment"])
    assert kept[TARGET] == (16, "a-comment")


def test_a_leftover_backup_stops_a_publish(exe):
    res = publish(exe, disk({STAGE: NEW, TARGET: OLD, STAGE + ".old": b"older"}))
    assert res.alive and res.dos == EXISTS
    assert res.files == {STAGE: NEW, TARGET: OLD, STAGE + ".old": b"older"}


def test_a_target_that_cannot_move_gets_the_content_in_place(exe):
    d = disk({STAGE: NEW, TARGET: OLD})
    lines = [f"pinned {TARGET}"]
    res = run(exe, d, "publish", STAGE, TARGET, faults=())  # baseline: it moves
    assert res.ok
    res = _with(exe, d, lines)
    assert res.ok and res.files == {TARGET: NEW}


def test_a_target_a_watcher_brings_back_gets_the_content(exe):
    res = publish(exe, disk({STAGE: NEW, TARGET: OLD}, reborn=(TARGET, b"from AHI")))
    assert res.ok and res.files[TARGET] == NEW and STAGE not in res.files
    assert STAGE + ".old" not in res.files


def test_a_target_somebody_holds_is_replaced_and_its_backup_stays(exe):
    res = publish(exe, disk({STAGE: NEW, TARGET: OLD}, held=(TARGET,)))
    assert res.ok and res.files[TARGET] == NEW and res.files[STAGE + ".old"] == OLD


@pytest.mark.parametrize("bits, dos", [(1, DELETE_PROT), (4, WRITE_PROT)])
def test_a_protected_target_is_refused(exe, bits, dos):
    res = _with(exe, disk({STAGE: NEW, TARGET: OLD}), [f"attr {TARGET} {bits}"])
    assert res.alive and res.dos == dos and res.files == {STAGE: NEW, TARGET: OLD}


@pytest.mark.parametrize("kind", ["rename", "lock", "examine", "delete", "open", "read", "write", "seek",
                                  "close", "setsize", "hang"])
def test_a_publish_on_a_failing_disk_never_loses_a_version(exe, kind):
    for nth in range(1, 5):
        for pinned in (False, True):
            d = disk({STAGE: NEW, TARGET: OLD})
            res = _with(exe, d, [f"pinned {TARGET}"] if pinned else [], faults=[(kind, nth, 221)])
            for files in (res.now, res.files):
                versions = set(files.values())
                assert NEW in versions, (kind, nth, pinned)  # the new content is never lost
                if files.get(TARGET) not in (OLD, NEW):
                    # half copied in place: the reply names the whole new file
                    assert not res.ok and STAGE in res.text and files[STAGE] == NEW, (kind, nth, pinned)
                elif files.get(TARGET) == OLD:
                    assert not res.ok, (kind, nth, pinned)
            if res.ok:
                assert res.files[TARGET] == NEW, (kind, nth, pinned)


def _with(exe, d: Disk, lines: list[str], faults=()) -> object:
    """run() with extra set-up lines (pinned, attr)."""
    import test_file_faults_c as h

    real = h.subprocess.run

    def patched(cmd, input=None, **kw):
        if input is not None and lines:
            head, _, op = input.rpartition("op ")
            input = head + "\n".join(lines) + "\nop " + op
        return real(cmd, input=input, **kw)

    h.subprocess.run = patched
    try:
        return run(exe, d, "publish", STAGE, TARGET, faults=faults)
    finally:
        h.subprocess.run = real
