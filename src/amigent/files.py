"""Files and trees between PC and Amiga, without paying a round trip per file.

On a plipbox every round trip is dead air, so trees go out as pipelined batches
on one command channel (see AmigaChannel.pipeline), folders are listed level by
level in one go, and files the other side already has (same size, same CRC-32)
are not sent at all. amigactld can't pipeline; it gets the old one-by-one walk.
"""

from __future__ import annotations

import zlib
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from . import transfer
from .client import join_path
from .errors import AmigaError
from .channel import AmigaChannel, Request

CHECK_FROM = 16384  # below this a lone file just goes: asking costs about as much as sending
BATCH_BYTES = 4 << 20  # payload per pipeline batch, so a big tree never sits in RAM at once
STAGE_FROM = 256 << 10  # from this size a file goes staged and checked (amigentd with "publish");
# smaller ones go in pipelined WRITEs, one round trip per batch instead of several per file


def channel_of(ctl) -> AmigaChannel | None:
    """The pipelining backend behind Commands, or None for amigactld."""
    backend = getattr(ctl, "backend", ctl)
    return backend if isinstance(backend, AmigaChannel) else None


@contextmanager
def attached(ctl, pacer):
    """The copy inside runs at the pacer's speed (amigentd only; amigactld goes as it goes)."""
    ch = channel_of(ctl)
    if ch is None or pacer is None:
        yield
        return
    old, ch.pacer = ch.pacer, pacer
    try:
        yield
    finally:
        ch.pacer = old


def crc_of(path: Path) -> int:
    crc = 0
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            crc = zlib.crc32(block, crc)
    return crc


def _batches(items: list, size_of) -> list[list]:
    """Cut items into runs of at most BATCH_BYTES (one oversized item rides alone)."""
    out, run, total = [], [], 0
    for item in items:
        if run and total + size_of(item) > BATCH_BYTES:
            out.append(run)
            run, total = [], 0
        run.append(item)
        total += size_of(item)
    return out + ([run] if run else [])


def _failure(done: int, total: int, errors: list[tuple[str, AmigaError]]) -> AmigaError:
    detail = "; ".join(f"{p}: {e}" for p, e in errors[:5])
    more = f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""
    return AmigaError(f"copied {done} of {total} file(s); failed: {detail}{more}")


def _parents(path: str) -> list[str]:
    """'Work:a/b' -> ['Work:a', 'Work:a/b']: every folder on the way, volume excluded."""
    volume, _, rest = path.rpartition(":")
    current, out = f"{volume}:", []
    for part in PurePosixPath(rest).parts:
        current = join_path(current, part)
        out.append(current)
    return out


# PC -> Amiga

def put(ctl, src: Path, target: str, pacer=None) -> str:
    if not src.exists():
        raise AmigaError(f"{src} does not exist")
    ch = channel_of(ctl)
    if ch is None:
        return _put_one_by_one(ctl, src, target)
    with attached(ctl, pacer):
        if src.is_file():
            return _put_file(ch, src, target, pacer)
        return _put_tree(ch, src, target, pacer)


def _staged(ch: AmigaChannel, size: int) -> bool:
    return size >= STAGE_FROM and transfer.can_stage(ch)


def _send_staged(ch: AmigaChannel, src: Path, target: str, pacer=None) -> str:
    """One big file through the staging folder; the warning, if a backup stayed."""
    size, sent = src.stat().st_size, [0]

    def progress(done):
        if pacer:
            pacer.advance(done - sent[0], 0)
        sent[0] = done

    with src.open("rb") as stream:
        warning = transfer.send(ch, stream, target, size, crc_of(src), progress)
    if pacer:
        pacer.advance(0, 1)
    return warning


def _put_file(ch: AmigaChannel, src: Path, target: str, pacer=None) -> str:
    size = src.stat().st_size
    if _staged(ch, size):
        if _same_on_amiga(ch, target, size, crc_of(src)):
            return f"copied 0 file(s) to {target}; it was already there (same size and CRC)"
        warning = _send_staged(ch, src, target, pacer)
        return f"copied 1 file(s) to {target}" + (f". {warning}" if warning else "")
    data = src.read_bytes()
    if len(data) >= CHECK_FROM and _same_on_amiga(ch, target, len(data), zlib.crc32(data)):
        return f"copied 0 file(s) to {target}; it was already there (same size and CRC)"
    ch.write_file(target, data)
    if pacer:
        pacer.advance(len(data), 1)
    return f"copied 1 file(s) to {target}"


def _same_on_amiga(ch: AmigaChannel, path: str, size: int, crc: int) -> bool:
    """STAT first: a CRC over a file of the wrong size is seconds of 68000 wasted."""
    try:
        if int(ch.stat(path)["size"]) != size:
            return False
        return ch.checksum(path, size) == crc
    except AmigaError as e:
        if e.code is None:
            raise
        return False


def _put_tree(ch: AmigaChannel, src: Path, target: str, pacer=None) -> str:
    files = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
    # every folder on the way, so a/b/c.txt makes a before a/b
    folders = sorted({str(p) for f in files for p in PurePosixPath(f).parents} - {"."},
                     key=lambda f: (f.count("/"), f))
    sizes, present = _remote_sizes(ch, target, folders)
    unchanged = _unchanged(ch, target, [f for f in files if sizes.get(f) == (src / f).stat().st_size],
                           lambda f: (src / f))
    missing = ([] if "" in present else _parents(target)) + \
              [join_path(target, f) for f in folders if f not in present]
    todo = [f for f in files if f not in unchanged]
    big = [f for f in todo if _staged(ch, (src / f).stat().st_size)]
    small = [f for f in todo if f not in big]
    errors = send_files(ch, [(join_path(target, f), src / f, f) for f in small], missing, pacer)
    warnings = []
    for f in big:
        try:
            if warning := _send_staged(ch, src / f, join_path(target, f), pacer):
                warnings.append(warning)
        except AmigaError as e:
            if e.code is None:
                raise  # the line is gone: the next file would only knock again
            errors.append((f, e))
    if errors:
        raise _failure(len(todo) - len(errors), len(files), errors)
    skipped = f", {len(unchanged)} unchanged ones skipped" if unchanged else ""
    return " ".join([f"copied {len(todo)} file(s) to {target}{skipped}", *warnings])


def send_files(ch: AmigaChannel, todo: list[tuple[str, Path, str]], missing: list[str],
               pacer=None, check=None) -> list[tuple[str, AmigaError]]:
    """(Amiga path, local file, name to report) in batches, the missing folders first.

    check(name, data) may raise before a file goes, when it changed since it was
    planned. The errors per name come back."""
    errors: list[tuple[str, AmigaError]] = []
    first = True
    for run in _batches(todo, lambda t: t[1].stat().st_size) or [[]]:
        dirs = missing if first else []
        first = False
        reqs = [Request.makedir(d) for d in dirs]
        for full, local, name in run:
            data = local.read_bytes()
            if check:
                check(name, data)
            reqs.append(Request.write(full, data))
        answers = ch.pipeline(reqs)
        # MAKEDIR on a folder that's there fails too; only a write tells if it mattered
        failed = [(t[2], a) for t, a in zip(run, answers[len(dirs):]) if isinstance(a, AmigaError)]
        errors += failed
        if pacer:
            pacer.advance(sum(t[1].stat().st_size for t in run), len(run) - len(failed))
    return errors


def _remote_sizes(ch: AmigaChannel, target: str, folders: list[str]) -> tuple[dict, set]:
    """What the target tree already holds: {relative file: size} and the folders that exist.

    All folders are known from the PC side, so one batch lists them all at once."""
    rels = [""] + folders
    answers = ch.pipeline([Request.listing(join_path(target, r) if r else target) for r in rels])
    sizes, present = {}, set()
    for rel, answer in zip(rels, answers):
        if isinstance(answer, AmigaError):
            continue
        present.add(rel)
        for e in answer:
            if e["type"] == "FILE":
                sizes[f"{rel}/{e['name']}" if rel else e["name"]] = e["size"]
    return sizes, present


def _unchanged(ch: AmigaChannel, root: str, candidates: list[str], local_of) -> set[str]:
    """Of the same-size candidates, those whose CRC matches too. One batch for all."""
    if not candidates:
        return set()
    local = {f: crc_of(local_of(f)) for f in candidates}
    answers = ch.pipeline([Request.checksum(join_path(root, f), local_of(f).stat().st_size)
                           for f in candidates])
    return {f for f, crc in zip(candidates, answers) if crc == local[f]}


def _put_one_by_one(ctl, src: Path, target: str) -> str:
    """amigactld: no pipelining, so the classic walk."""
    files = [src] if src.is_file() else sorted(p for p in src.rglob("*") if p.is_file())
    made: set = set()
    if src.is_dir():
        makedirs(ctl, target, made)
    for f in files:
        dest = target
        if src.is_dir():
            rel = f.relative_to(src)
            if len(rel.parts) > 1:
                makedirs(ctl, join_path(target, rel.parent.as_posix()), made)
            dest = join_path(target, rel.as_posix())
        ctl.write_file(dest, f.read_bytes())
    return f"copied {len(files)} file(s) to {target}"


def makedirs(ctl, path: str, made: set | None = None) -> None:
    """Create path with all missing parents; folders that are already there are fine."""
    for current in _parents(path):
        if made is not None:
            if current.lower() in made:
                continue
            made.add(current.lower())
        try:
            ctl.makedir(current)
        except AmigaError as e:
            if e.code is None:
                raise
            try:  # already there is fine; anything else is a real error
                if ctl.stat(current)["type"].lower() != "dir":
                    raise e
            except AmigaError:
                raise e from None


# Amiga -> PC

def get(ctl, source: str, target: Path, pacer=None) -> str:
    ch = channel_of(ctl)
    if ch is None:
        return _save(target, ctl.read_file(source))
    with attached(ctl, pacer):
        ranged = ch.file_feature("readrange")
        # STAT and READ in one go: a file costs one round trip, a folder gets a failed READ.
        # With ranged reads only the first block comes: a big file then goes checked.
        first = (Request.read_range(source, 0, transfer.STAGE_BLOCK) if ranged
                 else Request.read_file(source))
        info, data = ch.pipeline([Request.stat(source), first])
        if isinstance(info, AmigaError):
            raise info
        if info["type"].upper() == "DIR":
            return _get_tree(ch, source, target, pacer)
        if isinstance(data, AmigaError):
            raise data
        size = int(info["size"])
        if ranged and len(data) < size:
            transfer.receive(ch, source, target, size)
            if pacer:
                pacer.advance(size, 1)
            return f"saved {size} bytes to {target}"
        if ranged and (len(data) != size or ch.checksum(source, size) != zlib.crc32(data)):
            raise AmigaError("download differs from source", 1)
        if pacer:
            pacer.advance(len(data), 1)
        return _save(target, data)


def _save(target: Path, data: bytes) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_whole(target, data)
    return f"saved {len(data)} bytes to {target}"


def _write_whole(target: Path, data: bytes) -> None:
    """The new file under a name next to it, then in place: a full disk keeps the old one.
    A new file gets the usual mode, a replaced one keeps its own, a link stays a link."""
    transfer.save_verified(target, data)


def _get_tree(ch: AmigaChannel, source: str, target: Path, pacer=None) -> str:
    # '..' is a perfectly legal AmigaDOS file name and a perfectly bad idea on the PC
    entries = [e for e in ch.walk(source) if not isinstance(e, dict)
               or not {".", ".."} & set(e["name"].split("/"))]
    files ={e["name"]: e["size"] for e in entries if isinstance(e, dict) and e["type"] == "FILE"}
    for e in entries:
        if isinstance(e, dict) and e["type"] == "DIR":
            (target / e["name"]).mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    same = [f for f, size in files.items()
            if (target / f).is_file() and (target / f).stat().st_size == size]
    unchanged = _unchanged(ch, source, same, lambda f: target / f) if same else set()
    todo = [f for f in files if f not in unchanged]
    errors: list[tuple[str, AmigaError]] = [(e.folder, e) for e in entries
                                            if isinstance(e, AmigaError)]
    total = 0
    ranged = ch.file_feature("readrange")
    big = [f for f in todo if ranged and files[f] >= STAGE_FROM]
    for run in _batches([f for f in todo if f not in big], lambda f: files[f]):
        reqs = [Request.read_file(join_path(source, f), files[f]) for f in run]
        if ranged:  # the CRCs ride in the same batch: no extra round trip
            reqs += [Request.checksum(join_path(source, f), files[f]) for f in run]
        answers = ch.pipeline(reqs)
        for i, f in enumerate(run):
            data = answers[i]
            if isinstance(data, AmigaError):
                if data.code is None:
                    raise data  # the line is gone
                errors.append((f, data))
            elif ranged and not isinstance(answers[len(run) + i], AmigaError) \
                    and zlib.crc32(data) != answers[len(run) + i]:
                errors.append((f, AmigaError("download differs from source", 1)))
            else:
                _write_whole(target / f, data)
                total += len(data)
                if pacer:
                    pacer.advance(len(data), 1)
    for f in big:
        try:
            transfer.receive(ch, join_path(source, f), target / f, files[f])
        except AmigaError as e:
            if e.code is None:
                raise  # the line is gone: the next file would only knock again
            errors.append((f, e))
            continue
        total += files[f]
        if pacer:
            pacer.advance(files[f], 1)
    if errors:
        raise _failure(len(todo) - len(errors), len(files), errors)
    skipped = f", {len(unchanged)} unchanged ones skipped" if unchanged else ""
    return f"saved {len(todo)} file(s), {total} bytes, to {target}{skipped}"


NO_FILE, IN_USE = (204, 205), 202  # ERROR_DIR_NOT_FOUND, ERROR_OBJECT_NOT_FOUND; ERROR_OBJECT_IN_USE


def replace(ctl, src: Path, amiga_path: str, backup: str, run=lambda fn: fn(),
            mkdir=None, guard=lambda: "") -> str:
    """Replace one file on the Amiga: the old one copied to backup and compared first,
    the new one compared after, and the old one back if that fails (amiga_replace_file).

    run wraps each call to the Amiga (a lock, a reconnect); mkdir makes the backup
    folder; guard() may note the change for an open installation record."""
    mkdir = mkdir or (lambda path: run(lambda: makedirs(ctl, path)))
    if not src.is_file():
        raise AmigaError(f"{src} is not a file")
    size, crc = src.stat().st_size, crc_of(src)
    name = amiga_path.replace(":", "/").rsplit("/", 1)[-1]
    kept = join_path(backup, name)

    def there(path: str) -> tuple[int, int] | None:
        try:
            found = int(run(lambda: ctl.stat(path))["size"])
        except AmigaError as e:
            if e.dos_code in NO_FILE:
                return None
            if e.code is not None and e.dos_code is None:
                raise AmigaError("replacing a file needs amigentd 1.3.0 or newer; "
                                "run amigent-setup --update") from e
            raise
        return found, run(lambda: ctl.checksum(path, found))

    def copy(a: str, b: str) -> None:
        said = run(lambda: ctl.exec(f'Copy "{a}" "{b}" CLONE QUIET', timeout=600))
        if said.rc:
            raise AmigaError(f"Copy {a} to {b} failed (rc={said.rc}): {said.output.strip()[-200:]}")

    for path in (amiga_path, backup):
        if '"' in path or "*" in path:
            raise AmigaError(f"{path!r}: no quotes or asterisks in a path here")
    old = there(amiga_path)
    if old is None:
        raise AmigaError(f"{amiga_path} is not there; amiga_put copies a new file")
    if old == (size, crc):
        return f"{amiga_path} is already that file ({size} bytes, CRC-32 {crc:08x}); nothing changed"
    mkdir(backup)
    if there(kept) is not None:
        raise AmigaError(f"{kept} exists already; choose another backup folder. Nothing was changed")
    copy(amiga_path, kept)
    if there(kept) != old:
        raise AmigaError(f"the backup {kept} differs from {amiga_path}; nothing was changed")
    guarded = guard()
    try:
        run(lambda: put(ctl, src, amiga_path))
        now = there(amiga_path)
        problem = None if now == (size, crc) else f"it differs from {src.name} after the copy"
    except (AmigaError, OSError) as e:
        problem = str(e)
    if problem:
        try:
            copy(kept, amiga_path)
            back = there(amiga_path) == old
        except (AmigaError, OSError) as e:
            raise AmigaError(f"{amiga_path}: {problem}; and the old file could not be put back ({e}). "
                             f"It is in {kept}") from e
        raise AmigaError(f"{amiga_path}: {problem}; the old file is back" + (
            "" if back else f" but differs from before, see {kept}"))
    return (f"replaced {amiga_path}: {old[0]} bytes, CRC-32 {old[1]:08x} -> {size} bytes, CRC-32 {crc:08x}, "
            f"checked; the old one is {kept}" + (f"; {guarded}" if guarded else ""))
