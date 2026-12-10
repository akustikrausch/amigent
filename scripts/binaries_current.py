"""Are the prebuilt Amiga programs built from the current source?

Every program in src/amigent/amiga/bin must carry the $VER string of its C
source, and src/native/amiga/BUILT.txt must name the exact source (git blob)
and program (sha256) it was built from. A changed source, or a new program
nobody recorded, is a finding.
make_release.py refuses to pack when this finds anything, and a test runs it,
so a stale build (as the 68080 one was from 1.4.0 to 1.7.0) cannot ship again.

The AmigaOS 4 build is also looked into: its TLS calls must go to the places
AmiSSL 5 has them (amissl_problems).
"""

from __future__ import annotations

import hashlib
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "src" / "amigent" / "amiga" / "bin"
NATIVE = ROOT / "src" / "native" / "amiga"
RECORD = NATIVE / "BUILT.txt"
HEADER = ("# Which source each prebuilt program in src/amigent/amiga/bin is built from: name, git blob\n"
          "# of the source, sha256 of the program. Written by scripts/binaries_current.py --built NAME\n"
          "# right after a rebuild; never by hand.")

# program in bin -> its C source (relative to src/native/amiga); a tuple when more
# sources go into it, the first one carrying $VER
SOURCES = {
    "amigentd": "daemon/amigentd.c",
    "amigentd.000": "daemon/amigentd.c",
    "amigentd.080": "daemon/amigentd.c",
    "amigentd.os4": ("daemon/amigentd.c", "daemon/os4compat.c", "daemon/os4compat.h"),  # Makefile.os4
    "amigent-status": "tools/amigent-status.c",
    "amigent-monitor": "tools/amigent-monitor.c",
    "amigent-bench": "tools/amigent-bench.c",
    "amigent-bench.020": "tools/amigent-bench.c",
    "amigent-levels": "tools/amigent-levels.c",
}


# Where AmiSSL 5 (the one amigentd opens with AMISSL_V303) has these two in its
# AmigaOS 4 interface; amigentd calls them one after the other when it loads the
# certificate. AmiSSL 6 has them at 12168 and 4120.
AMISSL5_TLS_SERVER_METHOD = 18044
AMISSL5_SSL_CTX_NEW = 5548


def amissl_problems(program: bytes) -> list[str]:
    """What says an AmigaOS 4 amigentd was not built against the AmiSSL 5 headers.

    Built against those of AmiSSL 6 it compiles and runs, and crashes as soon as
    TLS loads its certificate: every call lands on another function. The offsets
    are in the code, as the displacement of the lwz that fetches the function.
    """
    try:
        if program[:6] != b"\x7fELF\x01\x02":
            return ["not a big-endian 32-bit ELF program"]
        shoff, = struct.unpack_from(">I", program, 32)
        entsize, count, names = struct.unpack_from(">HHH", program, 46)
        sections = [struct.unpack_from(">10I", program, shoff + i * entsize) for i in range(count)]
        table = sections[names][4]
        text = next(s for s in sections if program[table + s[0]:table + s[0] + 6] == b".text\0")
        words = struct.unpack_from(f">{text[5] // 4}I", program, text[4])
    except (struct.error, IndexError, StopIteration):
        return ["its ELF sections cannot be read"]
    loads = [(i, w & 0xFFFF) for i, w in enumerate(words) if w >> 26 == 32]  # lwz rX,offset(rY)
    first = [i for i, offset in loads if offset == AMISSL5_TLS_SERVER_METHOD]
    second = {i for i, offset in loads if offset == AMISSL5_SSL_CTX_NEW}
    if any(second & set(range(i + 1, i + 9)) for i in first):
        return []
    return ["its TLS calls are not where AmiSSL 5 has them (built against other AmiSSL headers?); "
            "TLS would crash, see Makefile.os4"]


def version_of(text: bytes | str) -> str:
    """The first $VER: string in a source or a program, "" when there is none."""
    if isinstance(text, str):
        text = text.encode("latin-1", "replace")
    match = re.search(rb"\$VER: [^\x00\"\n]+", text)
    return match.group(0).decode("latin-1").strip() if match else ""


def blob(data: bytes) -> str:
    """git's object name of a file's content, so no git is needed to compare."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _sources(name: str) -> tuple[str, ...]:
    source = SOURCES[name]
    return (source,) if isinstance(source, str) else source


def source_blob(name: str, native: Path = NATIVE) -> str:
    """blob() of the source; of all of them one after the other when there are more."""
    return blob(b"".join((native / part).read_bytes() for part in _sources(name)))


def read_record(record: Path = RECORD) -> dict:
    """name -> (source blob, sha256 of the program) from BUILT.txt."""
    out = {}
    if record.exists():
        for line in record.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3 and not line.startswith("#"):
                out[parts[0]] = (parts[1], parts[2])
    return out


def note(names, bin_dir: Path = BIN, native: Path = NATIVE, record: Path = RECORD) -> None:
    """After a rebuild: write which source each program is built from."""
    known = read_record(record)
    for name in names:
        known[name] = (source_blob(name, native),
                       hashlib.sha256((bin_dir / name).read_bytes()).hexdigest())
    lines = [HEADER] + [f"{n} {s} {b}" for n, (s, b) in sorted(known.items())]
    record.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def problems(bin_dir: Path = BIN, native: Path = NATIVE, record: Path = RECORD) -> list[str]:
    """Everything that says a program in bin_dir is not built from its current source."""
    found = []
    known = read_record(record)
    for name in SOURCES:
        source = _sources(name)[0]
        program, src = bin_dir / name, native / source
        if not program.exists() or not all((native / part).exists() for part in _sources(name)):
            continue
        code = src.read_bytes()
        want = version_of(code)
        have = version_of(program.read_bytes())
        if want and have != want:
            found.append(f"{name}: carries {have or 'no $VER'!r}, its source {source} says {want!r}; rebuild it")
            continue
        if name not in known:
            found.append(f"{name}: not in {record.name}; rebuild it, then binaries_current.py --built {name}")
            continue
        recorded_blob, program_sum = known[name]
        if recorded_blob != source_blob(name, native):
            found.append(f"{name}: {source} changed since the program was built; rebuild it, "
                         f"then binaries_current.py --built {name}")
        elif program_sum != hashlib.sha256(program.read_bytes()).hexdigest():
            found.append(f"{name}: other bytes than recorded in {record.name}; if it is a fresh build of "
                         f"{source}, run binaries_current.py --built {name}")
        if name == "amigentd.os4":
            found += [f"{name}: {text}" for text in amissl_problems(program.read_bytes())]
    return found


if __name__ == "__main__":
    if sys.argv[1:2] == ["--built"]:
        note(sys.argv[2:])
    issues = problems()
    print("\n".join(issues) if issues else "All prebuilt Amiga programs match their sources.")
    raise SystemExit(1 if issues else 0)
