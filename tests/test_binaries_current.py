"""The prebuilt Amiga programs are built from the sources in the tree (no stale build ships)."""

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
