"""The prebuilt Amiga programs are built from the sources in the tree (no stale build ships)."""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import binaries_current  # noqa: E402


def test_every_prebuilt_program_matches_its_source():
    assert binaries_current.problems() == []


def test_every_program_in_bin_is_known():
    names = {p.name for p in binaries_current.BIN.iterdir() if not p.suffix == ".info" and p.name[0] != "A"}
    assert names <= set(binaries_current.SOURCES)


def _tree(tmp_path, version="1.0"):
    native, bin_dir = tmp_path / "native", tmp_path / "bin"
    (native / "tools").mkdir(parents=True)
    bin_dir.mkdir()
    (native / "tools" / "amigent-levels.c").write_text(f'const char v[] = "$VER: amigent-levels {version} (1.1.2026)";\n')
    (bin_dir / "amigent-levels").write_bytes(b"\0\0\3\363$VER: amigent-levels 1.0 (1.1.2026)\0code")
    return native, bin_dir, tmp_path / "BUILT.txt"


def test_an_old_version_string_is_found(tmp_path):
    native, bin_dir, record = _tree(tmp_path, "1.1")
    found = binaries_current.problems(bin_dir, native, record)
    assert found and "rebuild" in found[0]


def test_a_changed_source_with_the_same_version_is_found(tmp_path):
    native, bin_dir, record = _tree(tmp_path)
    assert "not in" in binaries_current.problems(bin_dir, native, record)[0]
    binaries_current.note(["amigent-levels"], bin_dir, native, record)
    assert binaries_current.problems(bin_dir, native, record) == []
    src = native / "tools" / "amigent-levels.c"
    src.write_text(src.read_text() + "/* a fix */\n")
    assert "changed since" in binaries_current.problems(bin_dir, native, record)[0]


def test_a_program_swapped_without_a_record_is_found(tmp_path):
    native, bin_dir, record = _tree(tmp_path)
    binaries_current.note(["amigent-levels"], bin_dir, native, record)
    (bin_dir / "amigent-levels").write_bytes(b"\0\0\3\363$VER: amigent-levels 1.0 (1.1.2026)\0other")
    assert "other bytes" in binaries_current.problems(bin_dir, native, record)[0]


def _os4():
    return (binaries_current.BIN / "amigentd.os4").read_bytes()


def _with_offsets(program, changes):
    """The program with the lwz displacements swapped, as other AmiSSL headers would leave them."""
    out, swapped = bytearray(program), 0
    for at in range(0, len(out) - 3, 4):
        word, = struct.unpack_from(">I", out, at)
        if word >> 26 == 32 and word & 0xFFFF in changes:
            struct.pack_into(">I", out, at, word & 0xFFFF0000 | changes[word & 0xFFFF])
            swapped += 1
    assert swapped
    return bytes(out)


def test_the_os4_build_calls_amissl_5():
    assert binaries_current.amissl_problems(_os4()) == []


def test_an_os4_build_against_amissl_6_headers_is_found():
    # as amigentd.os4 was before b3eef5c: it ran, and crashed when TLS loaded its certificate
    wrong = _with_offsets(_os4(), {binaries_current.AMISSL5_TLS_SERVER_METHOD: 12168,
                                   binaries_current.AMISSL5_SSL_CTX_NEW: 4120})
    assert "AmiSSL 5" in binaries_current.amissl_problems(wrong)[0]


def test_an_os4_build_with_only_one_call_right_is_found():
    wrong = _with_offsets(_os4(), {binaries_current.AMISSL5_SSL_CTX_NEW: 4120})
    assert binaries_current.amissl_problems(wrong)


def test_something_that_is_no_elf_program_is_found():
    assert binaries_current.amissl_problems(b"\0\0\3\363 a 68k program")
    assert binaries_current.amissl_problems(b"\x7fELF\x01\x02" + b"\xff" * 60)
