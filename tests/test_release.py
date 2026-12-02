"""The release archive made on the PC (#74) and the Aminet check before the upload (#79)."""

from __future__ import annotations

import random
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from amigent import __version__, lzh

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import aminet_check  # noqa: E402
import make_release  # noqa: E402

DATE = (2026, 11, 28, 12, 0, 0)
# The header the Amiga's LhA ("LhA -r -x a") wrote for Amigent/amigent-monitor in amigent-1.5.0.lha
AMIGA_LHA_HEADER = bytes.fromhex(
    "28f52d6c68352d532a0000c847000000b2765d00010f616d6967656e742d6d6f6e69746f72ae5d410b00"
    "02416d6967656e74ff050000c3e60000")


def samples():
    r = random.Random(7)
    yield b""
    yield b"a"
    yield b"ab" * 3
    yield bytes(70000)  # one long run, matches of 256
    yield bytes(r.randrange(256) for _ in range(6000))  # does not pack
    yield b"".join(b"line %d of the readme\n" % (i % 97) for i in range(4000))
    yield bytes(r.choice(b"ab") for _ in range(30000))
    yield (ROOT / "src" / "amigent" / "amiga" / "bin" / "amigentd").read_bytes()


@pytest.mark.parametrize("data", list(samples()), ids=lambda d: str(len(d)))
def test_lh5_round_trip(data):
    packed = lzh.lh5_encode(data)
    assert lzh.lh5_decode(packed, len(data)) == data
    assert lzh.lh5_encode(data) == packed


def test_lh5_many_blocks(monkeypatch):
    monkeypatch.setattr(lzh, "BLOCK", 100)
    data = b"".join(b"block %d says %s\n" % (i, b"x" * (i % 7)) for i in range(3000))
    packed = lzh.lh5_encode(data)
    assert lzh.lh5_decode(packed, len(data)) == data


def test_lh5_packs_like_lha():
    binary = (ROOT / "src" / "amigent" / "amiga" / "bin" / "amigentd").read_bytes()
    assert len(lzh.lh5_encode(binary)) < 0.6 * len(binary)


def test_header_is_byte_for_byte_what_the_amigas_lha_writes():
    entry = lzh.Entry("Amigent/amigent-monitor", b"\0" * 18376, (2026, 11, 22, 22, 16, 0))
    assert lzh._header(entry, b"-lh5-", 10819, 0x5DAE) == AMIGA_LHA_HEADER


def test_reader_takes_the_amigas_header():
    m = next(lzh.members(AMIGA_LHA_HEADER + bytes(10819) + b"\0"))
    assert (m.name, m.os, m.attr, m.size, m.crc, m.comment) == ("Amigent/amigent-monitor", "A", 0, 18376, 0x5DAE, "")


def test_pack_keeps_paths_bits_dates_and_comments():
    entries = [lzh.Entry("Amigent.info", b"icon" * 50, DATE),
               lzh.Entry("Amigent/Sub drawer/x.txt", b"hello world\n" * 40, DATE, 0x40, "a filenote"),
               lzh.Entry("Amigent/empty", b"", (1999, 1, 2, 3, 4, 6), 0x0F),
               lzh.Entry("Amigent/noise", random.Random(1).randbytes(3000), DATE, 0x02)]
    archive = lzh.pack(entries)
    got = list(lzh.members(archive))
    assert [m.name for m in got] == [e.path for e in entries]
    for m, e in zip(got, entries):
        assert lzh.unpack(m.method, m.body, m.size) == e.data
        assert (m.attr, m.comment, m.os, m.level) == (e.protection, e.comment, "A", 1)
        assert m.stamp == lzh.dos_time(e.stamp) and m.crc == lzh.crc16(e.data)
    assert [m.method for m in got] == [b"-lh5-", b"-lh5-", b"-lh0-", b"-lh0-"]
    assert lzh.extract_all(archive)["Amigent/Sub drawer/x.txt"] == entries[1].data
    assert archive.endswith(b"\0")


def test_header_checksum_and_crc():
    archive = lzh.pack([lzh.Entry("Amigent/a", b"abc" * 100, DATE)])
    size = archive[0]
    assert archive[1] == sum(archive[2 : 2 + size]) & 0xFF
    ext_total = 11 + 5
    head = bytearray(archive[: 2 + size + ext_total])
    stored = struct.unpack_from("<H", head, len(head) - 4)[0]
    head[-4:-2] = b"\0\0"
    assert lzh.crc16(bytes(head)) == stored


def test_pack_refuses_what_lha_cannot_hold():
    with pytest.raises(ValueError):
        lzh.pack([lzh.Entry("Amigent//a", b"x", DATE)])
    with pytest.raises(ValueError):
        lzh.pack([lzh.Entry("a", b"x", (1979, 1, 1, 0, 0, 0))])
    with pytest.raises(ValueError):
        lzh.pack([lzh.Entry("a", b"x", DATE, 0, "x" * 80)])


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    entries, archive = make_release.build(out, DATE)
    return out, entries, archive


@pytest.fixture
def release(built, tmp_path):
    out, entries, archive = built
    shutil.copytree(out, tmp_path / "dist")
    return tmp_path / "dist", entries, archive


def test_release_is_reproducible(tmp_path, built):
    _, entries, archive = built
    again, archive2 = make_release.build(tmp_path / "again", DATE)
    assert archive == archive2 and entries == again
    later = make_release.release_entries((2026, 11, 29, 12, 0, 0))
    assert [e.stamp for e in later] != [e.stamp for e in entries]
    assert lzh.pack(later[:1]) != lzh.pack(entries[:1])


def test_release_unpacks_to_its_sources(release):
    out, entries, archive = release
    files = lzh.extract_all(archive)
    bin_dir = ROOT / "src" / "amigent" / "amiga" / "bin"
    assert files["Amigent/amigentd"] == (bin_dir / "amigentd").read_bytes()
    assert files["Amigent/amigentd.000"] == (bin_dir / "amigentd.000").read_bytes()
    assert files["Amigent.info"] == (bin_dir / "Amigent.info").read_bytes()
    assert files["Amigent/ReadMe"].decode("latin-1") == make_release.README
    assert b"@$VER: Amigent.guide " + __version__.encode() + b" (28.11.2026)" in files["Amigent/Amigent.guide"]
    assert "Amigent/amigentd.080" not in files  # Apollo stays source-only
    modes = {m.name: m.attr for m in lzh.members(archive)}
    assert modes["Amigent/Amigent-Update"] == make_release.SCRIPT and modes["Amigent/amigentd"] == 0
    assert (out / "amigent.lha").read_bytes() == (out / f"amigent-{__version__}.lha").read_bytes() == archive
    assert make_release.verify(archive, entries) == []


def test_verify_notices_a_damaged_archive(release):
    _, entries, archive = release
    broken = bytearray(archive)
    broken[-200] ^= 0x55
    assert make_release.verify(bytes(broken), entries)
    assert make_release.verify(archive, entries[:-1])


def test_manifest_and_notes(release):
    out, entries, archive = release
    text = (out / f"amigent-{__version__}-manifest.txt").read_text()
    for e in entries:
        assert e.path in text
    import hashlib
    assert hashlib.sha256(archive).hexdigest() in text
    assert "-s--rwed" in text and "2026-11-28 12:00:00" in text
    notes = (out / f"release-notes-{__version__}.md").read_text()
    assert notes.startswith(f"# Amigent {__version__}\n\n- ") and "\n## " not in notes
    assert (out / "amigent.readme").read_bytes() == make_release.aminet_readme().encode("iso-8859-1")


def test_release_date(monkeypatch, tmp_path):
    assert make_release.release_date("2026-12-24") == (2026, 12, 24, 12, 0, 0)
    assert make_release.release_date("2026-12-24T08:30:00") == (2026, 12, 24, 8, 30, 0)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1796000000")
    assert make_release.release_date() == (2026, 11, 30, 0, 53, 20)  # UTC
    monkeypatch.delenv("SOURCE_DATE_EPOCH")
    (tmp_path / "CHANGELOG.md").write_text("## 9.9.9 (2027-01-03)\n- x\n")
    assert make_release.release_date(root=tmp_path, version="9.9.9") == (2027, 1, 3, 12, 0, 0)


@pytest.mark.skipif(not shutil.which("lha"), reason="no lha program on this PC")
def test_cross_check_with_lha(release, tmp_path):
    _, entries, archive = release
    path = tmp_path / "x.lha"
    path.write_bytes(archive)
    assert subprocess.run(["lha", "t", str(path)], capture_output=True).returncode == 0
    target = tmp_path / "out"
    target.mkdir()
    subprocess.run(["lha", "xq", str(path)], cwd=target, check=True, capture_output=True)
    for e in entries:
        assert (target / e.path).read_bytes() == e.data
    note = lzh.pack([lzh.Entry("Amigent/Sub drawer/x", b"abc" * 9, DATE, 0x40, "a filenote")])
    path.write_bytes(note)
    subprocess.run(["lha", "xq", str(path)], cwd=target, check=True, capture_output=True)
    assert (target / "Amigent" / "Sub drawer" / "x").read_bytes() == b"abc" * 9  # comment not in the name


class FakeAmiga:
    """amigentd with LhA in C:, just enough for check_on_amiga."""

    class Result:
        def __init__(self, rc=0, output=""):
            self.rc, self.output = rc, output

    def __init__(self, damage=None):
        self.files, self.commands, self.damage = {}, [], damage

    def exec(self, command, cd=None, timeout=None):
        self.commands.append(command)
        if command.startswith("LhA -q x"):
            archive = self.files["RAM:amigent-check/amigent.lha"]
            for name, body in lzh.extract_all(archive).items():
                self.files[f"RAM:amigent-check/{name}"] = body
        if self.damage and command.startswith("LhA -q x"):
            self.files[f"RAM:amigent-check/{self.damage}"] = b"?"
        return self.Result()

    def makedir(self, path):
        pass

    def write_file(self, path, data):
        self.files[path] = data

    def read_file(self, path):
        return self.files[path]


def test_check_on_amiga(release):
    _, entries, archive = release
    amiga = FakeAmiga()
    assert make_release.check_on_amiga("host", archive, entries, ctl=amiga) == []
    assert any(c.startswith("LhA -q t") for c in amiga.commands)
    problems = make_release.check_on_amiga("host", archive, entries, ctl=FakeAmiga("Amigent/LICENSE"))
    assert problems == ["Amigent/LICENSE: other bytes on the Amiga"]


# ---------------------------------------------------------------- the Aminet check

def errors(found):
    return [f.what for f in found if f.level == "error"]


def test_the_release_readme_passes():
    assert errors(aminet_check.check_readme(make_release.aminet_readme().encode("iso-8859-1"))) == []


GOOD = make_release.aminet_readme()


@pytest.mark.parametrize("change, expect", [
    (lambda t: t.replace("Remote desktop and AI agent for Amigas", "x" * 41), "Short: has 41"),
    (lambda t: t.replace("Type:         comm/net\n", ""), "no Type:"),
    (lambda t: t.replace("comm/net", "comm/nett"), None),  # unknown sub: warning only
    (lambda t: t.replace("comm/net", "games/net"), "unknown main directory"),
    (lambda t: t.replace("m68k-amigaos >= 2.0.4", "m68k-amigaos 2.0"), "is not like"),
    (lambda t: t.replace("m68k-amigaos >= 2.0.4", "amiga-os"), "unknown amiga-os"),
    (lambda t: t.replace(f"Version:      {__version__}", "Version:      0.9"), "the release is"),
    (lambda t: t.replace("Distribution: Aminet", "Distribution: Everywhere"), "Distribution"),
    (lambda t: t.replace("akustikrausch@gmail.com", "akustikrausch at gmail"), "e-mail"),
    (lambda t: t + "x" * 79 + "\n", "has 79 characters"),
    (lambda t: t.replace("\n", "\r\n"), "CR characters"),
    (lambda t: t + "get amigent-1.2.0.lha\n", "release 1.2.0"),
    (lambda t: t.replace("Short:", "Author2: x\nShort:", 1), "does not start with Short:"),
])
def test_readme_rules(change, expect):
    found = aminet_check.check_readme(change(GOOD).encode("latin-1"))
    if expect is None:
        assert errors(found) == [] and any(f.level == "warning" for f in found)
    else:
        assert any(expect in e for e in errors(found)), found


def test_readme_in_utf8_is_an_error():
    found = aminet_check.check_readme((GOOD + "Grüße\n").encode("utf-8"))
    assert any("UTF-8" in e for e in errors(found))
    assert errors(aminet_check.check_readme((GOOD + "Grüße\n").encode("latin-1"))) == []


def test_replaces_and_an_old_name():
    text = GOOD.replace("Architecture:", "Replaces:     comm/net/amigent-1.1.1.lha\nArchitecture:")
    assert errors(aminet_check.check_readme((text + "was amigent-1.1.1.lha\n").encode())) == []
    bad = GOOD.replace("Architecture:", "Replaces:     amigent-1.1.1.lha\nArchitecture:")
    assert any("full path" in e for e in errors(aminet_check.check_readme(bad.encode())))


def test_the_release_archive_passes(release):
    _, _, archive = release
    found = aminet_check.check_archive(archive, now=1797000000)
    assert errors(found) == [] and not [f for f in found if f.level == "warning"]


def test_archive_rules():
    def archive(*extra, readme=f"Amigent {__version__}\n", date=DATE):
        base = [lzh.Entry("Amigent.info", b"i", date)] + [
            lzh.Entry(f"Amigent/{n}", b"x", date) for n in ("amigentd", "amigentd.info", "Amigent.guide", "LICENSE")]
        return lzh.pack(base + [lzh.Entry("Amigent/ReadMe", readme.encode(), date), *extra])

    now = 1797000000  # 2026-12-13
    assert errors(aminet_check.check_archive(archive(), now=now)) == []
    assert any("ReadMe says 1.0.0" in e for e in errors(aminet_check.check_archive(archive(readme="Amigent 1.0.0\n"),
                                                                                    now=now)))
    for extra, expect in ((lzh.Entry("Amigent/amigent.key", b"k", DATE), "must not be"),
                          (lzh.Entry("loose", b"k", DATE), "outside"),
                          (lzh.Entry("Amigent/amigent-1.5.0.lha", b"k", DATE), "release 1.5.0"),
                          (lzh.Entry("Amigent/x", b"k", (2030, 1, 1, 0, 0, 0)), "dated")):
        assert any(expect in e for e in errors(aminet_check.check_archive(archive(extra), now=now))), expect
    broken = bytearray(archive())
    broken[-3] ^= 1
    assert any("CRC" in e for e in errors(aminet_check.check_archive(bytes(broken), now=now)))
    assert errors(aminet_check.check_archive(b"garbage", now=now))
    assert any("missing" in e for e in errors(aminet_check.check_archive(lzh.pack([]), now=now)))


def test_names():
    assert errors(aminet_check.check_names()) == []
    assert errors(aminet_check.check_names("a" * 28 + ".lha", "a" * 28 + ".readme"))
    assert errors(aminet_check.check_names("amigent.lha", "Amigent.readme"))
    assert not errors(aminet_check.check_names("amigent-1.7.0.lha", "amigent-1.7.0.readme"))


def fake_aminet(version="1.6.0", news="- old things", others=(), status=200):
    def get(url):
        if isinstance(status, Exception):
            raise status
        if url.endswith("amigent.readme"):
            body = f"Short: x\nType: comm/net\nVersion: {version}\n\nNEW IN THIS VERSION\n\n{news}\n\n\nMORE\n"
            return status, body.encode()
        links = "".join(f'<a href="/{o}">' for o in ("comm/net/amigent.lha", *others))
        return 200, links.encode()
    return get


def readme(version=__version__, news="- new things"):
    return f"Short: x\nType: comm/net\nVersion: {version}\n\nNEW IN THIS VERSION\n\n{news}\n\n\nMORE\n".encode()


def test_published_older_version_is_fine():
    found = aminet_check.check_published(readme(), __version__, fake_aminet("1.6.0"))
    assert errors(found) == [] and any("1.6.0" in f.what for f in found)


def test_published_same_or_newer_version_stops():
    assert any("not newer" in e for e in errors(aminet_check.check_published(readme(), __version__,
                                                                             fake_aminet(__version__))))
    assert errors(aminet_check.check_published(readme(), __version__, fake_aminet("99.0")))


def test_published_news_unchanged_stops():
    found = aminet_check.check_published(readme(news="- old things"), __version__, fake_aminet())
    assert any("NEW IN THIS VERSION" in e for e in errors(found))


def test_published_other_files_want_replaces():
    found = aminet_check.check_published(readme(), __version__, fake_aminet(others=["comm/net/amigent-1.1.1.lha"]))
    assert any("Replaces: comm/net/amigent-1.1.1.lha" in f.fix for f in found)


def test_published_unreachable_or_absent():
    found = aminet_check.check_published(readme(), __version__, fake_aminet(status=OSError("timed out")))
    assert errors(found) == [] and found[0].level == "warning"
    assert errors(aminet_check.check_published(readme(), __version__, fake_aminet(status=404))) == []


def test_run_offline_and_missing(release, tmp_path):
    out, _, _ = release
    found = aminet_check.run(out, offline=True, get=None)
    assert errors(found) == []
    assert any("missing" in e for e in errors(aminet_check.run(tmp_path / "none", offline=True)))


def test_upload_needs_a_terminal_and_a_typed_yes(release, monkeypatch):
    out, _, _ = release
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not upload"))
    assert aminet_check.upload(out, ask=lambda _: "upload", tty=False) is False
    assert aminet_check.upload(out, ask=lambda _: "yes", tty=True) is False


def test_upload_refused_after_errors(release, monkeypatch, capsys):
    out, _, _ = release
    (out / "amigent.readme").write_bytes(b"Short: x\n\nno type\n")
    monkeypatch.setattr(aminet_check, "upload", lambda *a, **k: pytest.fail("must not upload"))
    assert aminet_check.main([str(out), "--offline", "--upload"]) == 1
    assert "not uploaded" in capsys.readouterr().out
