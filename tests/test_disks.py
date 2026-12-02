"""Disk map, images and incremental backups (#64, #65, #66) against a synthetic disk."""

import hashlib
import json
import threading
import zlib

import pytest

import amigent.server as server
from amigent import diskimage, disks
from amigent.channel import AmigaChannel, Commands, ReadOnlyRefused
from amigent.errors import AmigaError
from diskfake import CYL, SECTOR, Disk, standard
from fakeamiga import FakeAmiga

MACHINE = {"id": "amiga-test", "name": "Test"}


def fake_with(disk: Disk, lines: list[str] | None = None, switch: str = "1") -> FakeAmiga:
    fake = FakeAmiga()
    fake.protocol = 6
    fake.info["disks"] = switch
    fake.disks[("scsi.device", 0)] = disk.data
    fake.dos_lines = lines if lines is not None else [disk.dos_line("DH0", 2, 255)]
    return fake


@pytest.fixture
def fakes():
    made = []
    yield made
    for f in made:
        f.close()


def channel(fake, read_only=False) -> AmigaChannel:
    ch = AmigaChannel("127.0.0.1", fake.port, timeout=5, read_only=read_only)
    return ch


class Direct:
    """The Amiga side without sockets: what RAWREAD and BLOCKSUM answer, plus a hook."""

    def __init__(self, disk: Disk, hook=None):
        self.disk, self.hook = disk, hook
        self.read_bytes = 0
        self.calls = []

    def raw_read(self, device, unit, offset, length):
        self.calls.append(("read", offset, length))
        if self.hook:
            self.hook("read", offset, length)
        self.read_bytes += length
        return bytes(self.disk.data[offset:offset + length])

    def block_sums(self, device, unit, offset, length, group):
        self.calls.append(("sum", offset, length))
        if self.hook:
            self.hook("sum", offset, length)
        data = self.disk.data[offset:offset + length]
        return [disks.group_sum(bytes(data[i:i + group])) for i in range(0, length, group)]


def target_of(disk: Disk, lines=None, name="DH0") -> dict:
    lines = lines if lines is not None else [disk.dos_line("DH0", 2, 255)]
    total = len(disk.data) // SECTOR
    unit = f"D\tscsi.device\t0\t0\t200\t{total:x}\t{disk.cylinders:x}\t1\t20\t0\t0\t0\tfe00\t7ffffffe\t1"

    def read(device, unit_, offset, length):
        return bytes(disk.data[offset:offset + length])
    return diskimage.resolve(disks.build(lines + [unit], read), name)


def imager(disk, tmp_path, **kw):
    kw.setdefault("pace", 0)
    kw.setdefault("sleep", lambda s: None)
    amiga = kw.pop("amiga", None) or Direct(disk)
    target = kw.pop("target", None) or target_of(disk)
    return amiga, diskimage.Imager(amiga, target, MACHINE, **kw)


# ---- the channel ------------------------------------------------------------------------


def test_channel_reads_blocks_and_sums(fakes):
    disk, _ = standard()
    fake = fake_with(disk)
    fakes.append(fake)
    ch = channel(fake)
    assert ch.disks_enabled()
    assert ch.raw_read("scsi.device", 0, 0, 1024) == bytes(disk.data[:1024])
    sums = ch.block_sums("scsi.device", 0, 0, 3 * 65536, 65536)
    assert sums == [disks.group_sum(bytes(disk.data[i * 65536:(i + 1) * 65536])) for i in range(3)]
    assert any(line.startswith("D\tscsi.device") for line in ch.devices())
    assert fake.disk_asked[0] == (53, 0, 1024)


def test_damaged_piece_is_refused(fakes, monkeypatch):
    disk, _ = standard()
    fake = fake_with(disk)
    fakes.append(fake)
    real = fake._disk

    def flip(cmd, arg, name, unit, group):
        answer = real(cmd, arg, name, unit, group)
        return answer[:10] + bytes([answer[10] ^ 1]) + answer[11:] if cmd == 53 else answer
    monkeypatch.setattr(fake, "_disk", flip)
    with pytest.raises(AmigaError, match="damaged"):
        channel(fake).raw_read("scsi.device", 0, 0, 512)


def test_older_amigentd_is_never_sent_the_opcodes(fakes):
    disk, _ = standard()
    fake = fake_with(disk)
    del fake.info["disks"]
    fakes.append(fake)
    ch = channel(fake)
    with pytest.raises(AmigaError, match="1.7.0"):
        ch.raw_read("scsi.device", 0, 0, 512)
    with pytest.raises(AmigaError, match="1.7.0"):
        ch.devices()
    assert not any(fake.counts.get(c) for c in (52, 53, 54))


def test_switched_off_on_the_amiga_says_allowdisks(fakes):
    disk, _ = standard()
    fake = fake_with(disk, switch="0")
    fakes.append(fake)
    with pytest.raises(AmigaError, match="ALLOWDISKS"):
        channel(fake).block_sums("scsi.device", 0, 0, 65536, 65536)
    assert not any(fake.counts.get(c) for c in (52, 53, 54))


def test_amiga_refuses_when_asked_anyway(fakes):
    """An amigentd without ALLOWDISKS refuses on its own, too."""
    disk, _ = standard()
    fake = fake_with(disk, switch="0")
    fakes.append(fake)
    ch = channel(fake)
    ch._disks = "1"  # as if SYSINFO had said so
    ch.connect()
    ch._disks = "1"
    with pytest.raises(AmigaError, match="ALLOWDISKS"):
        ch.raw_read("scsi.device", 0, 0, 512)


def test_read_only_refuses_before_the_wire(fakes):
    disk, _ = standard()
    fake = fake_with(disk)
    fakes.append(fake)
    ch = channel(fake, read_only=True)
    for call in (lambda: ch.devices(), lambda: ch.raw_read("scsi.device", 0, 0, 512),
                 lambda: ch.block_sums("scsi.device", 0, 0, 512, 512)):
        with pytest.raises(ReadOnlyRefused):
            call()
    assert not any(fake.counts.get(c) for c in (52, 53, 54))


def test_read_only_server_does_not_offer_the_disk_tools():
    for name in ("amiga_disks", "amiga_disk_image", "amiga_disk_history"):
        assert name not in server.READ_ONLY_TOOLS


def test_request_limits():
    ch = AmigaChannel("127.0.0.1", 1)
    ch._sock, ch._disks, ch.protocol = object(), "1", 6
    with pytest.raises(AmigaError, match="1048576"):
        ch.raw_read("scsi.device", 0, 0, (1 << 20) + 512)
    with pytest.raises(AmigaError, match="16384"):
        ch.block_sums("scsi.device", 0, 0, 16385 * 512, 512)
    with pytest.raises(AmigaError, match="device name"):
        ch.raw_read("bad\tname", 0, 0, 512)


# ---- the map -------------------------------------------------------------------------------


def test_map_merges_rdb_and_mounted():
    disk, _ = standard()
    disk.add_partition("DH1", 256 - 10, 255, flags=3)  # overlaps DH0's end, not to be mounted
    target = target_of(disk)
    assert target["partition"] == "DH0" and target["offset"] == 2 * CYL
    found = disks.build([disk.dos_line("DH0", 2, 255)] + [
        f"D\tscsi.device\t0\t0\t200\t{len(disk.data) // 512:x}\t100\t1\t20\t0\t0\t0\tfe00\t7ffffffe\t1"],
        lambda d, u, o, n: bytes(disk.data[o:o + n]))
    d = found[0]
    names = {p.name: p for p in d.partitions}
    assert names["DH0"].source == "both" and names["DH1"].source == "rdb"
    text = disks.text(found)
    assert "DH1 is in the partition table but not mounted (marked not to mount)" in text
    assert "DH1 starts before DH0 ends" in text
    assert "AMIGENT TEST DISK" in text or "AMIGENT" in text
    assert "[" in text and "]" in text  # the bar


def test_map_tells_a_mismatch_and_a_mountlist_entry():
    disk, _ = standard()
    lines = [disk.dos_line("DH0", 2, 250), disk.dos_line("DH7", 251, 255)]
    found = disks.build(lines + [
        f"D\tscsi.device\t0\t0\t200\t{len(disk.data) // 512:x}\t100\t1\t20\t0\t0\t0\tfe00\t7ffffffe\t1"],
        lambda d, u, o, n: bytes(disk.data[o:o + n]))
    text = disks.text(found)
    assert "DH0 is mounted with cylinders 2-250" in text and "table says cylinders 2-255" in text
    assert "DH7 is mounted but not in the disk's partition table" in text


def test_map_bad_rdb_checksum_and_4gb():
    disk, _ = standard()
    disk.write_rdb(bad_checksum=True)
    _, parts, found = disks.parse_rdb(lambda n: bytes(disk.data[n * 512:(n + 1) * 512]), "scsi.device", 0)
    assert any("bad checksum" in f for f in found)
    d = disks.Disk("scsi.device", 0, sector=512, sectors=(6 << 30) // 512)
    big = disks.Partition("DH5", "scsi.device", 0, dostype=0x444F5301,
                          geometry=disks.Geometry(512, 1, 16, 63, 7000, 9000, 2), mounted=True)
    d.partitions = [big]
    disks.check_layout(d)
    assert any("past 4 GB" in f for f in d.findings)


def test_mbr_card():
    block = bytearray(512)
    block[446 + 4] = 0x0B
    block[446 + 8:446 + 16] = (2048).to_bytes(4, "little") + (100000).to_bytes(4, "little")
    block[510:512] = b"\x55\xAA"
    parts = disks.parse_mbr(bytes(block), "sdcard.device", 0)
    assert parts[0].fs == "FAT32" and parts[0].offset == 2048 * 512


def test_unit_that_does_not_open():
    found = disks.build(["E\tuaehf.device\t3\t-1"], lambda *a: b"")
    assert "does not open" in disks.text(found)


# ---- free blocks ------------------------------------------------------------------------------


def test_free_ranges_follow_the_bitmap():
    disk, ffs = standard()
    read = lambda o, n: bytes(disk.data[o:o + n])  # noqa: E731
    ranges, why = diskimage.ffs_free(read, ffs.offset, ffs.length, 512, 2, disks_ffs())
    assert not why
    for b in (0, 1, 10, ffs.root, ffs.bitmap_block):
        a = ffs.offset + b * 512
        assert not diskimage.free_in(ranges, a, a + 512), b
    a = ffs.offset + 3000 * 512
    assert diskimage.free_in(ranges, a, a + 512)


def disks_ffs():
    return 0x444F5301


def test_invalid_bitmap_means_copy_all():
    disk, ffs = standard()
    ffs.invalidate()
    read = lambda o, n: bytes(disk.data[o:o + n])  # noqa: E731
    ranges, why = diskimage.ffs_free(read, ffs.offset, ffs.length, 512, 2, disks_ffs())
    assert ranges == [] and "not valid" in why


def test_damaged_bitmap_means_copy_all():
    disk, ffs = standard()
    disk.data[ffs.block(ffs.bitmap_block).start + 100] ^= 0xFF
    read = lambda o, n: bytes(disk.data[o:o + n])  # noqa: E731
    ranges, why = diskimage.ffs_free(read, ffs.offset, ffs.length, 512, 2, disks_ffs())
    assert ranges == [] and "damaged" in why


# ---- images ---------------------------------------------------------------------------------


def expected(disk, ffs, ranges=None):
    """The partition as the image should hold it: free groups zero."""
    data = bytearray(disk.data[ffs.offset:ffs.offset + ffs.length])
    return data


def test_partition_image_is_the_partition_with_free_groups_zero(tmp_path):
    disk, ffs = standard()
    image = tmp_path / "dh0.hdf"
    amiga, im = imager(disk, tmp_path, image=image)
    m = im.run()
    got = image.read_bytes()
    want = bytes(disk.data[ffs.offset:ffs.offset + ffs.length])
    assert len(got) == len(want)
    skipped = [i for i, g in enumerate(m["groups"]) if g["skipped"]]
    assert skipped, "free groups should be left out"
    for i, g in enumerate(m["groups"]):
        piece = got[i * 65536:(i + 1) * 65536]
        assert piece == (bytes(len(piece)) if g["skipped"] else want[i * 65536:(i + 1) * 65536])
    assert m["consistent"] and m["complete"]
    assert m["sha256"] == hashlib.sha256(got).hexdigest()
    assert amiga.read_bytes < ffs.length  # free groups never crossed the line
    manifest = json.loads((tmp_path / "dh0.hdf.json").read_text())
    assert manifest["format"] == diskimage.FORMAT and manifest["machine"] == MACHINE
    assert manifest["partition"] == "DH0" and manifest["offset"] == ffs.offset
    assert manifest["partitions"][0]["image_offset"] == 0
    assert "summary" not in manifest
    assert "consistent" in diskimage.summary(m, image)


def test_whole_disk_image_keeps_the_rdb(tmp_path):
    disk, ffs = standard()
    target = target_of(disk, name="scsi.device:0")
    assert target["scope"] == "disk" and target["offset"] == 0
    image = tmp_path / "disk.hdf"
    _, im = imager(disk, tmp_path, image=image, target=target, skip_free=False)
    m = im.run()
    assert image.read_bytes() == bytes(disk.data)
    assert m["partitions"][0]["image_offset"] == ffs.offset
    assert image.read_bytes()[:4] == b"RDSK"


def test_resume_after_a_stop_fetches_the_rest_only(tmp_path):
    disk, ffs = standard()
    image = tmp_path / "dh0.hdf"
    stop = threading.Event()
    reads = []

    def hook(kind, offset, length):
        if kind == "read" and length == 65536:
            reads.append(offset)
            if len(reads) == 5:
                stop.set()
    amiga = Direct(disk, hook)
    _, im = imager(disk, tmp_path, image=image, amiga=amiga, stop=stop, store=None)
    with pytest.raises(diskimage.Stopped):
        im.run()
    state = json.loads((tmp_path / "dh0.hdf.json").read_text())
    assert not state["complete"] and sum(1 for g in state["groups"] if g) == 5
    amiga2 = Direct(disk)
    _, im2 = imager(disk, tmp_path, image=image, amiga=amiga2, store=None)
    m = im2.run()
    assert m["consistent"]
    group_reads = [o for k, o, n in amiga2.calls if k == "read" and n == 65536]
    assert not set(group_reads) & set(reads)  # nothing fetched twice
    assert len(reads) + len(group_reads) == sum(1 for g in m["groups"] if not g["skipped"])
    first_sum = next(i for i, c in enumerate(amiga2.calls) if c[0] == "sum")
    assert not any(k == "read" and n == 512 for k, o, n in amiga2.calls[:first_sum])  # free list kept
    want = bytes(disk.data[ffs.offset:ffs.offset + ffs.length])
    got = image.read_bytes()
    for i, g in enumerate(m["groups"]):
        if not g["skipped"]:
            assert got[i * 65536:(i + 1) * 65536] == want[i * 65536:(i + 1) * 65536]


def test_lost_link_is_tried_again(tmp_path):
    disk, _ = standard()
    failed = []

    def hook(kind, offset, length):
        if kind == "read" and len(failed) < 2:
            failed.append(offset)
            raise AmigaError("connection closed by amigentd")
    waits = []
    _, im = imager(disk, tmp_path, image=tmp_path / "x.hdf", amiga=Direct(disk, hook), sleep=waits.append)
    m = im.run()
    assert m["consistent"] and waits[:2] == [5, 15]


def test_a_real_error_ends_the_copy_and_keeps_the_state(tmp_path):
    disk, _ = standard()

    def hook(kind, offset, length):
        if kind == "read" and offset > 1 << 20:
            raise AmigaError("device error 45 near byte $0", 1)
    _, im = imager(disk, tmp_path, image=tmp_path / "x.hdf", amiga=Direct(disk, hook))
    with pytest.raises(AmigaError, match="device error"):
        im.run()
    assert not json.loads((tmp_path / "x.hdf.json").read_text())["complete"]


def test_groups_changed_during_the_copy_are_read_again(tmp_path):
    disk, ffs = standard()
    changed = []

    def hook(kind, offset, length):
        # after half the partition was read, a file at its start changes
        if kind == "read" and offset > ffs.offset + ffs.length // 2 and not changed:
            ffs.write_file(10, b"\xAB" * 2000)
            changed.append(1)
    image = tmp_path / "x.hdf"
    _, im = imager(disk, tmp_path, image=image, amiga=Direct(disk, hook))
    m = im.run()
    assert changed and m["consistent"]
    got = image.read_bytes()
    assert got[10 * 512:10 * 512 + 2000] == b"\xAB" * 2000


def test_a_block_allocated_in_a_free_group_is_fetched(tmp_path):
    disk, ffs = standard()
    late = 6000  # free when the bitmap was read
    done = []

    def hook(kind, offset, length):
        if kind == "read" and not done and offset > ffs.offset + 20 * 65536:
            ffs.write_file(late, b"\x5A" * 512)
            done.append(1)
    image = tmp_path / "x.hdf"
    _, im = imager(disk, tmp_path, image=image, amiga=Direct(disk, hook))
    m = im.run()
    assert done and m["consistent"]
    assert image.read_bytes()[late * 512:late * 512 + 512] == b"\x5A" * 512


def test_never_settling_disk_is_not_consistent(tmp_path):
    disk, ffs = standard()
    n = [0]

    def hook(kind, offset, length):
        if kind == "sum":
            n[0] += 1
            ffs.write_file(10, bytes([0x80 | n[0] & 127]) * 512)
    _, im = imager(disk, tmp_path, image=tmp_path / "x.hdf", amiga=Direct(disk, hook))
    m = im.run()
    assert m["consistent"] is False and m["complete"]
    assert "NOT consistent" in diskimage.summary(m, tmp_path / "x.hdf")


# ---- the store -----------------------------------------------------------------------------------


def test_second_backup_fetches_only_what_changed(tmp_path):
    disk, ffs = standard()
    store = diskimage.Store(tmp_path / "store")
    a1, im = imager(disk, tmp_path, store=store)
    first = im.run()
    ffs.write_file(10, b"\x77" * 512)  # one group changes
    a2, im2 = imager(disk, tmp_path, store=store)
    second = im2.run()
    reads = sum(n for k, o, n in a2.calls if k == "read")
    bitmap = 3 * 512 + 512  # boot, root, bitmap blocks for the free list
    assert reads <= 65536 + bitmap * 2
    assert first["id"] != second["id"]
    changed = diskimage.changed_groups(first, second)
    assert changed == [0]
    text = diskimage.compare_text(first, second)
    assert "1 of" in text and "DH0 1" in text
    # each group once in the store
    files = list((tmp_path / "store" / "groups").glob("*/*"))
    assert len(files) == len({g["sha256"] for m in (first, second) for g in m["groups"] if not g["skipped"]})


def test_store_backup_rebuilds_verifies_and_prunes(tmp_path):
    disk, ffs = standard()
    store = diskimage.Store(tmp_path / "store")
    _, im = imager(disk, tmp_path, store=store, image=tmp_path / "a.hdf")
    m = im.run()
    out = tmp_path / "again.hdf"
    assert diskimage.rebuild(store, m, out) == m["sha256"]
    assert out.read_bytes() == (tmp_path / "a.hdf").read_bytes()
    assert json.loads((tmp_path / "again.hdf.json").read_text())["sha256"] == m["sha256"]
    assert "SHA-256 matches" in diskimage.verify(store, m)
    now = [Direct(disk).block_sums("", 0, m["offset"] + i * 65536, 65536, 65536)[0]
           for i in range(len(m["groups"]))]
    assert "every copied group is as in this backup" in diskimage.verify(store, m, now)
    # a damaged group in the store is found
    sha = next(g["sha256"] for g in m["groups"] if not g["skipped"])
    path = store._group(sha)
    path.write_bytes(zlib.compress(b"broken"))
    assert "DAMAGED" in diskimage.verify(store, m)
    with pytest.raises(AmigaError):
        diskimage.rebuild(store, m, tmp_path / "bad.hdf")
    # three more backups, then keep two
    for k in range(3):
        ffs.write_file(100 + k, bytes([k + 9]) * 512)
        _, im = imager(disk, tmp_path, store=store)
        im.run()
    assert len(store.backups("amiga-test")) == 4
    gone = store.prune("amiga-test", keep=2)
    assert len(gone) == 2 and len(store.backups("amiga-test")) == 2
    removed, _ = store.gc()
    assert removed >= 1
    for b in store.backups("amiga-test"):
        assert "SHA-256 matches" in diskimage.verify(store, b)


def test_prune_by_age_keeps_the_newest(tmp_path):
    disk, _ = standard()
    store = diskimage.Store(tmp_path / "store")
    for _ in range(2):
        _, im = imager(disk, tmp_path, store=store)
        im.run()
    assert len(store.prune("amiga-test", days=1, now=9e9)) == 1
    assert len(store.backups("amiga-test")) == 1


# ---- the tools against the fake daemon -------------------------------------------------------------


@pytest.fixture
def on(machine_session, fakes):
    def use(fake):
        fakes.append(fake)
        machine_session.ctl.close()
        machine_session.ctl = Commands("127.0.0.1", 1, fake.port)
        return fake
    yield use
    machine_session.ctl.close()


def test_tools_end_to_end(on, tmp_path, monkeypatch):
    monkeypatch.setattr(diskimage, "PACE", 0)
    disk, ffs = standard()
    fake = on(fake_with(disk))
    text = server.amiga_disks()
    assert "DH0: FFS" in text and "scsi.device unit 0" in text
    image = tmp_path / "dh0.hdf"
    report = server.amiga_disk_image("DH0", str(image), wait=60)
    assert "consistent" in report and image.exists(), report
    assert image.stat().st_size == ffs.length
    history = server.amiga_disk_history()
    assert "DH0" in history
    bid = history.split(":", 1)[0]
    assert "SHA-256 matches" in server.amiga_disk_history(verify=bid, check_amiga=True)
    out = tmp_path / "rebuilt.hdf"
    assert "written to" in server.amiga_disk_history(rebuild=bid, path=str(out))
    assert out.read_bytes() == image.read_bytes()
    assert "no copy is running" in server.amiga_disk_image(stop=True)


def test_tool_survives_a_dropped_connection(on, tmp_path, monkeypatch):
    monkeypatch.setattr(diskimage, "PACE", 0)
    disk, ffs = standard()
    fake = on(fake_with(disk))
    drops = []

    def hook(cmd, offset, length):
        if cmd == 53 and offset > ffs.offset + 4 * 65536 and len(drops) < 1:
            drops.append(offset)
            raise ConnectionResetError("plug pulled")
    fake.disk_hook = hook
    report = server.amiga_disk_image("DH0", str(tmp_path / "d.hdf"), wait=60)
    assert drops and "consistent" in report, report


def test_tool_without_the_switch(on):
    disk, _ = standard()
    on(fake_with(disk, switch="0"))
    with pytest.raises(AmigaError, match="ALLOWDISKS"):
        server.amiga_disks()
    with pytest.raises(AmigaError, match="ALLOWDISKS"):
        server.amiga_disk_image("DH0")


def test_an_existing_file_is_never_overwritten(tmp_path):
    disk, _ = standard()
    image = tmp_path / "precious.hdf"
    image.write_bytes(b"mine")
    _, im = imager(disk, tmp_path, image=image)
    with pytest.raises(AmigaError, match="there already"):
        im.run()
    assert image.read_bytes() == b"mine"


# ---- the remote desktop's disk map (#64) ------------------------------------------------------


def test_viewer_disk_map(fakes, monkeypatch):
    from amigent.viewer import Viewer
    disk, _ = standard()
    disk.add_partition("DH1", 250, 255, flags=3)
    fake = fake_with(disk)
    fakes.append(fake)
    viewer = Viewer("127.0.0.1", screen_port=fake.port)
    viewer.ctl = Commands("127.0.0.1", 1, fake.port)
    try:
        data = viewer.disks()
        d = data["disks"][0]
        assert d["table"] == "RDB" and [p["name"] for p in d["partitions"]] == ["DH0", "DH1"]
        keys = {f["key"] for f in d["findings"]}
        assert {"dk_not_mounted_flag", "dk_overlap"} <= keys
        overlap = next(f for f in d["findings"] if f["key"] == "dk_overlap")
        assert overlap["values"]["a"] == "DH0" and overlap["values"]["b"] == "DH1"
        fake.info["disks"] = "0"
        viewer.ctl.close()
        assert viewer.disks() == {"off": "switch"}
        del fake.info["disks"]
        viewer.ctl.close()
        assert viewer.disks() == {"off": "old"}
        monkeypatch.setenv("AMIGENT_READ_ONLY", "1")
        assert viewer.disks() == {"off": "read_only"}
    finally:
        viewer.ctl.close()


def test_every_finding_key_has_english_and_german():
    import re
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "src/amigent/disks.py").read_text()
    keys = {"dk_" + k for k in re.findall(r'Finding\("([a-z_0-9]+)"', src)}
    web = Path(__file__).resolve().parents[1] / "src/amigent/web/locales"
    for code in ("en", "de"):
        texts = json.loads((web / f"{code}.json").read_text(encoding="utf-8"))
        assert keys <= texts.keys(), (code, keys - texts.keys())


# ---- which files changed between two backups (#66 with #67) -------------------------------------


def test_file_changes_between_two_backups(tmp_path):
    from diskimages import Volume as FsVolume, rdb_disk
    day = (17500, 600, 0)

    def make(extra: bool, text: bytes):
        v = FsVolume(1, 1760, 512, "Work")
        s = v.mkdir(v.root, "S", day)
        v.add(s, "Startup-Sequence", text, day)
        if extra:
            v.add(v.root, "New.txt", b"hello", day)
        holder = Disk(2 + 55)
        holder.data = bytearray(rdb_disk([("DH0", 0x444F5301, v.bytes())]))
        return holder
    first, second = make(False, b"Echo one\n"), make(True, b"Echo two, longer\n")
    store = diskimage.Store(tmp_path / "store")
    lines = [first.dos_line("DH0", 2, 56)]
    _, im = imager(first, tmp_path, store=store, target=target_of(first, lines))
    a = im.run()
    _, im = imager(second, tmp_path, store=store, target=target_of(second, lines), amiga=Direct(second))
    b = im.run()
    text = "\n".join(diskimage.file_changes(store, a, b))
    assert "DH0: 1 new, 1 changed, 0 removed" in text, text
    assert "New.txt" in text and "S/Startup-Sequence" in text
    whole = target_of(first, lines, name="scsi.device:0")
    _, im = imager(first, tmp_path, store=store, target=whole, skip_free=False)
    c = im.run()
    whole2 = target_of(second, lines, name="scsi.device:0")
    _, im = imager(second, tmp_path, store=store, target=whole2, amiga=Direct(second), skip_free=False)
    d = im.run()
    assert "DH0: 1 new, 1 changed" in "\n".join(diskimage.file_changes(store, c, d))


def test_file_changes_says_why_not(tmp_path):
    disk, ffs = standard()  # a root block without a hash table entry of its own kind
    store = diskimage.Store(tmp_path / "store")
    _, im = imager(disk, tmp_path, store=store)
    a = im.run()
    ffs.write_file(10, b"\x01" * 512)
    disk.data[ffs.offset:ffs.offset + 4] = b"PFS\x03"
    _, im = imager(disk, tmp_path, store=store, skip_free=False)
    b = im.run()
    text = "\n".join(diskimage.file_changes(store, a, b))
    assert "not compared" in text


def test_pistorm_card_as_the_a1200_shows_it():
    """BOOT: and FAT: are MBR entries mounted as they are, two entries are whole Amiga
    disks the driver shows as units, the extended one holds FAT:. Each entry once."""
    lines = [
        "P\tBOOT\tbrcm-emmc.device\t0\t00000000\t1\t00000013 00000080 00000000 00000001 00000001 00000001 "
        "00000002 00000000 00000000 00008000 00107fff 000001f4 00000001 0001fe00 fffffffe 00000000 46415401 "
        "000004b0 02016beb 00000000",
        "P\tFAT\tbrcm-emmc.device\t0\t00000000\t1\t00000013 00000080 00000000 00000001 00000001 00000001 "
        "00000002 00000000 00000000 06108800 0775ffff 000001f4 00000001 0001fe00 fffffffe 00000000 46415402 "
        "000004b0 02016bd1 00000000",
        "D\tbrcm-emmc.device\t0\t0\t00000200\t07700000\t00003b80\t00000080\t00000040\t00000000\t00000000\t0\t"
        "0001fe00\tfffffffe\t00000001"]
    block = bytes(446) + bytes.fromhex(
        "000a09020e4f0c430080000000001000004f0d4376feffff008010000000000200feffff76feffff00801002000000"
        "0400feffff0ffeffff008010060080650155aa")
    found = disks.build(lines, lambda d, u, o, n: block if o == 0 else bytes(n))
    text = disks.text(found)
    names = [p.name for p in found[0].partitions]
    assert names.count("MBR2") == 1 and "MBR1" not in names, names  # MBR1 is BOOT
    assert "overlap" not in text, text
    assert "MBR2 holds an Amiga disk of its own (PiStorm)" in text
    assert "MBR1 is in the partition table" not in text and "MBR4 is in the partition table" not in text
    assert "FAT ends 192 MB past the end of the disk" in text  # true on that card
