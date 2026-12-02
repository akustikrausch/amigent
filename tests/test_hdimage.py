"""Hard disk images on the PC: RDB, partitions, OFS/FFS variants, manifests, comparisons."""

import gzip
import struct
import json
import zlib

import pytest

from amigent import hdimage
from diskimages import Volume, rdb_disk

DAY = (17500, 12 * 60 + 34, 50 * 56)  # 2025-11-30 12:34:56


def sample(dostype=1, bs=512, blocks=1760, label="Work"):
    v = Volume(dostype, blocks, bs, label)
    s = v.mkdir(v.root, "S", DAY)
    v.add(s, "Startup-Sequence", b"Echo hello\n", DAY, comment="boots", protection=0x40)
    v.add(s, "User-Startup", b"Assign Foo: SYS:Foo\n", DAY)
    c = v.mkdir(v.root, "C")
    big = bytes(range(256)) * 300  # needs extension blocks
    real = v.add(c, "Big", big, DAY, protection=0x05)  # ----r-e- with write and delete off
    v.hardlink(c, "BigLink", real)
    v.softlink(v.root, "Soft", "SYS:C/Big")
    return v, big


@pytest.mark.parametrize("dostype", [0, 1, 2, 3, 4, 5])
def test_ofs_and_ffs_variants_read_through_an_rdb(dostype):
    v, big = sample(dostype)
    other, _ = sample(1, label="Other")
    disk = rdb_disk([("DH0", 0x444F5300 | dostype, v.bytes()), ("DH1", 0x444F5301, other.bytes())])
    with hdimage.Image(disk) as img:
        assert [p.name for p in img.partitions] == ["DH0", "DH1"]
        assert img.partitions[0].fs == hdimage.FS_NAMES[dostype]
        vol = img.volume("dh0:")
        assert vol.label == "Work"
        paths = [e.path for e in vol.walk()]
        assert paths == ["C", "C/Big", "C/BigLink", "S", "S/Startup-Sequence", "S/User-Startup", "Soft"]
        assert vol.read(vol.lookup("Work:c/big")) == big
        assert vol.read(vol.lookup("C/BigLink")) == big
        start = vol.lookup("S/Startup-Sequence")
        assert (start.comment, start.date, hdimage.flags(start.protection)) == \
               ("boots", "2025-11-30 12:34:56", "-s--rwed")
        assert hdimage.flags(vol.lookup("C/Big").protection) == "----r-e-"
        assert vol.lookup("Soft").target == "SYS:C/Big"
        assert img.volume("DH1").label == "Other"
        with pytest.raises(hdimage.ImageError, match="which partition"):
            img.volume()


def test_rdb_in_a_later_block_and_unmounted_partitions():
    v, _ = sample()
    disk = rdb_disk([("DH0", 0x444F5301, v.bytes())], at=3, flags=[2])
    img = hdimage.Image(disk)
    assert not img.partitions[0].mount
    assert "not mounted at boot" in img.describe()[0]
    assert img.volume().label == "Work"


@pytest.mark.parametrize("bs", [512, 1024, 2048])
def test_single_partition_images_with_larger_blocks(tmp_path, bs):
    v, big = sample(1, bs=bs, blocks=1760 * 512 // bs * 3)
    path = tmp_path / "part.hdf"
    path.write_bytes(v.bytes())
    with hdimage.Image(path) as img:
        assert img.partitions[0].source == "single"
        vol = img.volume()
        assert vol.bs == bs
        assert vol.read(vol.lookup("C/Big")) == big


def test_floppies_and_gzipped_ones(tmp_path):
    v, _ = sample(0)
    (tmp_path / "d.adz").write_bytes(gzip.compress(v.bytes()))
    with hdimage.Image(tmp_path / "d.adz") as img:
        assert img.partitions[0].name == "DF0"
        assert img.volume().read(img.volume().lookup("S/User-Startup")) == b"Assign Foo: SYS:Foo\n"


def test_sfs_and_long_names_are_named_not_read():
    pfs = bytearray(64 * 16384)
    pfs[:4] = b"PFS\x03"
    sfs = bytearray(64 * 16384)
    sfs[:4] = b"SFS\x00"
    disk = rdb_disk([("DH0", 0x50465303, bytes(pfs)), ("DH1", 0x53465300, bytes(sfs))])
    img = hdimage.Image(disk)
    lines = img.describe()
    assert "PFS3" in lines[0] and "no PFS3 root block" in lines[0]
    assert "SFS" in lines[1] and "not read yet" in lines[1]
    with pytest.raises(hdimage.ImageError, match="SFS is not read yet"):
        img.volume("DH1")
    lnfs, _ = sample(7)
    with pytest.raises(hdimage.ImageError, match="long file names"):
        hdimage.Image(rdb_disk([("DH0", 0x444F5307, lnfs.bytes())])).volume()


def test_not_an_image():
    with pytest.raises(hdimage.ImageError, match="custom format"):
        hdimage.Image(bytes(1760 * 512))
    with pytest.raises(hdimage.ImageError, match="neither an RDB"):
        hdimage.Image(bytes(4096))


def test_a_manifest_names_the_partitions(tmp_path):
    v, big = sample()
    disk = rdb_disk([("DH0", 0x444F5301, v.bytes())])
    path = tmp_path / "A1200-disk.hdf"
    path.write_bytes(disk)
    start = 2 * 32 * 512
    manifest = {"format": "amigent-disk-image/1", "machine": {"id": "x", "name": "A1200"},
                "scope": "disk", "offset": 0, "length": len(disk), "complete": True, "consistent": False,
                "created": "2026-12-01T10:00:00Z",
                "partitions": [{"name": "Work", "dostype": 0x444F5301, "image_offset": start,
                                "length": len(v.data), "block_size": 512},
                               {"name": "Gone", "dostype": 0x444F5301, "image_offset": None,
                                "length": 100}]}
    (tmp_path / "A1200-disk.hdf.json").write_text(json.dumps(manifest))
    with hdimage.Image(path) as img:
        assert [p.name for p in img.partitions] == ["Work"]
        assert "backup of A1200" in img.describe()[0] and "in use" in img.describe()[0]
        assert img.volume().read(img.volume().lookup("C/Big")) == big


def test_compare_two_snapshots():
    old, big = sample()
    new = Volume(1, 1760, 512, "Work")
    s = new.mkdir(new.root, "S", DAY)
    new.add(s, "Startup-Sequence", b"Echo hello\n", DAY, comment="boots", protection=0x40)
    new.add(s, "User-Startup", b"Assign Foo: SYS:Bar\n", DAY)
    c = new.mkdir(new.root, "c")
    new.add(c, "Big", big, DAY, protection=0x00)
    new.add(c, "New", b"x", DAY)
    a = hdimage.snapshot(hdimage.Image(rdb_disk([("DH0", 0x444F5301, old.bytes())])).volume())
    b = hdimage.snapshot(hdimage.Image(rdb_disk([("DH0", 0x444F5301, new.bytes())])).volume())
    assert a["C/Big"]["crc"] == zlib.crc32(big)
    diff = hdimage.compare(a, b)
    assert diff["added"] == ["c/New"]
    assert diff["removed"] == ["C/BigLink"]
    changed = dict(diff["changed"])
    assert set(changed) == {"C/Big", "S/User-Startup"}
    assert "protection" in changed["C/Big"] and "content" in changed["S/User-Startup"]
    text = "\n".join(hdimage.report(diff, "old", "new"))
    assert text.startswith("1 new, 2 changed, 1 removed")


# ---- PFS3 -----------------------------------------------------------------

from diskimages import PfsVolume  # noqa: E402


def pfs_sample(superindex=True):
    v = PfsVolume(sectors=16384, label="Work", superindex=superindex)
    s = v.mkdir(5, "S", DAY, comment="scripts")
    v.add(s, "Startup-Sequence", b"Echo hello\n", DAY, comment="boots", protection=0x40)
    c = v.mkdir(5, "C", DAY)
    big = bytes(range(256)) * 400  # 102400 bytes in 5 pieces
    v.add(c, "Big", big, DAY, protection=0x05, fragments=5)
    many = v.mkdir(5, "Many")
    for i in range(120):  # needs several directory blocks
        v.add(many, f"file-with-a-long-name-{i:03d}", f"body {i}".encode(), DAY, comment="c" * (i % 30))
    v.add(5, "Empty", b"")
    v.add(5, "Odd", b"x", high_protection=0x00010000)
    v.softlink(5, "Soft", "Work:C/Big")
    return v, big


@pytest.mark.parametrize("superindex", [True, False])
def test_pfs3_reads_through_an_rdb(superindex):
    v, big = pfs_sample(superindex)
    raw = v.bytes()
    assert v.dir_blocks > 4
    disk = rdb_disk([("DH0", 0x50465303, raw)])
    with hdimage.Image(disk) as img:
        assert "PFS3" in img.describe()[0] and 'volume "Work"' in img.describe()[0]
        vol = img.volume()
        assert isinstance(vol, hdimage.Pfs3Volume) and vol.label == "Work"
        everything = vol.walk()
        assert len(everything) == 3 + 1 + 1 + 120 + 3
        assert len(vol.chain(vol.lookup("C/Big").block)) == 5
        assert vol.read(vol.lookup("work:c/BIG")) == big
        assert vol.read(vol.lookup("Empty")) == b""
        start = vol.lookup("S/Startup-Sequence")
        assert (start.comment, start.date, hdimage.flags(start.protection)) == \
               ("boots", "2025-11-30 12:34:56", "-s--rwed")
        assert vol.lookup("S").comment == "scripts"
        assert hdimage.flags(vol.lookup("C/Big").protection) == "----r-e-"
        assert vol.lookup("Odd").protection == 0x00010000
        assert vol.lookup("Soft").target == "Work:C/Big"
        names = [e.path for e in vol.walk("Many")]
        assert names[0] == "file-with-a-long-name-000" and len(names) == 120
        assert vol.read(vol.lookup("Many/file-with-a-long-name-119")) == b"body 119"
        assert vol.lookup("Many/file-with-a-long-name-029").comment == "c" * 29
        snap = hdimage.snapshot(vol)
        assert snap["C/Big"]["crc"] == zlib.crc32(big) and "Soft" not in snap


def test_pfs3_as_a_single_partition_and_inside_an_mbr(tmp_path):
    v, big = pfs_sample()
    raw = v.bytes()
    single = hdimage.Image(raw)
    assert single.volume().read(single.volume().lookup("C/Big")) == big
    disk = rdb_disk([("DH0", 0x50465303, raw)])
    mbr = bytearray(2048 * 512)
    struct.pack_into("<II", mbr, 446 + 8, 2048, len(disk) // 512)
    mbr[446 + 4] = 0x76
    mbr[510:512] = b"\x55\xaa"
    card = bytes(mbr) + disk
    img = hdimage.Image(card)
    assert img.partitions[0].source == "mbr"
    assert img.volume("DH0").read(img.volume("DH0").lookup("C/Big")) == big


def test_pfs3_broken_blocks_are_said():
    v, _ = pfs_sample()
    raw = bytearray(v.bytes())
    raw[2 * 512:2 * 512 + 4] = b"XXXX"
    raw[:4] = b"PFS\x03"
    with pytest.raises(hdimage.ImageError, match="no PFS3 root block"):
        hdimage.Image(bytes(raw)).volume()
