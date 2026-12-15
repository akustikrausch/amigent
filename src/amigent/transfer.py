"""Resumable and verified file transfers.

Usage: python -m amigent.transfer HOST LOCAL AMIGA_PATH
Sends blocks and keeps going after dropped connections or an Amiga restart.

A daemon that advertises publish, appendat and readrange gets a staged upload:
the blocks go into a scratch folder next to the target, are checked, and only a
complete, verified copy replaces the target. Older daemons get the plain
resumable loop, which appends to the target itself.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

from . import locks, paths
from .channel import AmigaChannel, Commands
from .client import join_path
from .errors import AmigaError

BLOCK = 256 * 1024  # the plain loop's WRITE blocks
STAGE_BLOCK = 65535  # APPEND_AT carries at most this much
MAX_SIZE = 0xffffffff
RETRY_SECONDS = 30


def _retry(ch, operation):
    """Retry a replayable operation once after a lost reply on this channel."""
    try:
        return operation(False)
    except (AmigaError, OSError, EOFError) as exc:
        if isinstance(exc, AmigaError) and exc.code is not None:
            raise
        ch.close()
        ch.connect()
        return operation(True)


def can_stage(ch) -> bool:
    return isinstance(ch, AmigaChannel) and all(ch.file_feature(name) for name in
                                                ("publish", "appendat", "readrange"))


def send(ch, source, target: str, size: int, crc: int, progress=None, call=lambda fn: fn()) -> str:
    """Publish a verified stream. Keep its staging name across disconnects and restarts."""
    if not 0 <= size <= MAX_SIZE:
        raise AmigaError("this daemon supports transfers through 4294967295 bytes", 1)
    parent = target[:max(target.rfind(":"), target.rfind("/")) + 1]
    key = hashlib.sha256(f"{ch.host}\0{ch.port}\0{target.casefold()}".encode()).hexdigest()
    receipts = paths.FOLDER / "transfers"
    receipts.mkdir(parents=True, exist_ok=True)
    receipt = receipts / key
    with locks.exclusive(f"amigent-transfer-{key}.lock"):
        resumed = receipt.exists()
        if resumed:
            name = receipt.read_text("ascii")
            if not re.fullmatch(r"ag-[0-9a-f]{24}", name):
                raise AmigaError(f"invalid staging name in {receipt}", 1)
        else:
            name = "ag-" + secrets.token_hex(12)
            spare = receipt.with_name(receipt.name + ".new")
            spare.write_bytes(name.encode("ascii"))
            spare.replace(receipt)
        folder = parent + name
        stage = join_path(folder, "data")
        offset = 0
        if resumed:
            try:
                entries = {e["name"]: e for e in call(lambda: ch.list_dir(folder))}
            except AmigaError as exc:
                if exc.dos_code != 205:
                    raise
                resumed = False
            else:
                if entries.keys() - {"data", "data.old"}:
                    raise AmigaError(f"unexpected files in {folder}; inspect before resuming", 1)
                if "data.old" in entries:
                    # data gone and the target there: the last publish went through and
                    # only its backup was left. It is not needed any more.
                    if "data" in entries or not call(lambda: _exists(ch, target)):
                        raise AmigaError(f"previous replacement left a recovery copy in {folder}", 1)
                    try:
                        call(lambda: ch.delete(stage + ".old"))
                    except AmigaError as exc:
                        if exc.code is None:
                            raise
                        raise AmigaError(f"a recovery copy from the last replacement stays in {folder}: "
                                         f"{exc}", 1) from exc
                    if call(lambda: _matches(ch, target, size, crc)):
                        return _finish(ch, folder, receipt, call)
                if "data" in entries:
                    offset = int(entries["data"]["size"])
                    source.seek(0)
                    if offset > size or call(lambda: ch.checksum(stage, offset)) != _prefix_crc(source, offset):
                        call(lambda: ch.delete(stage))
                        offset = 0
        if not resumed:
            try:
                call(lambda: ch.makedir(folder))
            except AmigaError as exc:
                if exc.code is not None:
                    receipt.unlink()  # a refused mkdir never gave us ownership
                raise
        source.seek(offset)
        publishing = False
        try:
            while offset < size or size == 0:
                block = source.read(STAGE_BLOCK)
                if (not block and offset < size) or offset + len(block) > size:
                    raise AmigaError("source size changed during upload", 1)

                def write(replay):
                    ch.append_at(stage, offset, block)
                    if replay and ch.read_range(stage, offset, len(block)) != block:
                        raise AmigaError(f"staging file differs at byte {offset}", 1)

                call(lambda: _retry(ch, write))
                offset += len(block)
                if progress:
                    progress(offset)
                if not block:
                    break
            if source.read(1) or not call(lambda: _matches(ch, stage, size, crc)):
                raise AmigaError("staging file differs from the original source", 1)
            publishing = True

            def publish(replay):
                if replay and "data" not in {e["name"] for e in ch.list_dir(folder)}:
                    if _matches(ch, target, size, crc):
                        return
                    raise AmigaError("destination changed after replacement", 1)
                ch.publish(stage, target)

            call(lambda: _retry(ch, publish))
        except AmigaError as exc:
            if publishing and exc.code is not None:
                raise AmigaError(f"{exc}. Inspect {folder} for the staging or recovery file", 1) from exc
            if not publishing and exc.code is not None:
                try:
                    call(lambda: ch.delete(stage))
                    call(lambda: ch.delete(folder))
                    receipt.unlink()
                except (AmigaError, OSError):
                    pass  # the receipt lets the next attempt reclaim the stage
            raise
        return _finish(ch, folder, receipt, call)


def _exists(ch, path):
    try:
        ch.stat(path)
    except AmigaError as exc:
        if exc.code is None:
            raise
        return False
    return True


def _matches(ch, path, size, crc):
    return int(ch.stat(path)["size"]) == size and ch.checksum(path, size) == crc


def _prefix_crc(source, size):
    crc = 0
    while size:
        block = source.read(min(size, 1 << 20))
        if not block:
            raise AmigaError("source shrank during upload", 1)
        crc = zlib.crc32(block, crc)
        size -= len(block)
    return crc


def _finish(ch, folder, receipt, call):
    try:
        call(lambda: ch.delete(folder))
    except (AmigaError, OSError) as exc:
        return f"Published successfully; inspect {folder} for a retained recovery copy ({exc})."
    receipt.unlink()
    return ""


def _new_file(folder: Path) -> Path:
    """A new empty file next to the target, with the mode any new file gets here (umask)."""
    while True:
        path = folder / f".amigent-{secrets.token_hex(6)}.part"
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666))
            return path
        except FileExistsError:
            continue


@contextmanager
def _destination(target: Path):
    """A file that replaces target only when the block ends without an error.

    A symbolic link at target is followed, as a plain write would: the file it
    points to is replaced and the link stays."""
    if target.is_symlink():
        target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = _new_file(target.parent)
    try:
        yield temporary
        if target.exists():
            temporary.chmod(target.stat().st_mode & 0o7777)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def save_verified(target, data):
    with _destination(Path(target)) as temporary:
        temporary.write_bytes(data)


def receive(ch, source: str, target: Path, size: int) -> None:
    """Keep the local destination until a complete download matches the source.

    A file that grows meanwhile (a log) gives the size it had at the start, when
    its last block still reads the same."""
    if not 0 <= size <= MAX_SIZE:
        raise AmigaError("file size exceeds the range supported by this daemon", 1)
    with _destination(Path(target)) as temporary:
        offset = crc = 0
        tail = b""
        with temporary.open("wb") as stream:
            while offset < size:
                length = min(STAGE_BLOCK, size - offset)
                block = _retry(ch, lambda _: ch.read_range(source, offset, length))
                if len(block) != length:
                    raise AmigaError(f"source changed at byte {offset}", 1)
                stream.write(block)
                crc = zlib.crc32(block, crc)
                offset += len(block)
                tail = block
        now = int(ch.stat(source)["size"])
        if now == size:
            if ch.checksum(source, size) != crc:
                raise AmigaError("download differs from source", 1)
        elif now < size or (size and ch.read_range(source, size - len(tail), len(tail)) != tail):
            raise AmigaError("download differs from source", 1)


def remote_size(ctl: Commands, path: str) -> int:
    try:
        return int(ctl.stat(path)["size"])
    except AmigaError as e:
        if e.code is None:
            raise
        return 0


def head_start(ctl: Commands, path: str, local: Path, total: int) -> int:
    """How much of the upload is on the Amiga already: the target's size, when its
    CRC-32 matches the local file's first bytes. Any other file there starts over."""
    done = remote_size(ctl, path)
    if not 0 < done <= total:
        return 0  # a longer leftover isn't a head start, it's a different file
    crc, left = 0, done
    with local.open("rb") as f:
        while left and (block := f.read(min(left, 2**20))):
            crc = zlib.crc32(block, crc)
            left -= len(block)
    try:
        return done if ctl.checksum(path, done) == crc else 0
    except AmigaError as e:
        if e.code is None:
            raise
        return 0


def _upload_plain(ctl: Commands, local: Path, target: str, total: int) -> None:
    """Appends to the target itself; a dropped link goes on from what is there."""
    done = head_start(ctl, target, local, total)
    started, begin = time.monotonic(), done
    with local.open("rb") as f:
        f.seek(done)
        while done < total:
            ctl.write_file(target, f.read(BLOCK), append=done > 0)
            done = min(done + BLOCK, total)
            rate = (done - begin) / max(time.monotonic() - started, 1e-3) / 1024  # Windows' clock may not have moved
            print(f"{done // 2**20}/{total // 2**20} MB, {rate:.0f} KB/s", flush=True)
    crc = 0
    with local.open("rb") as f:
        while block := f.read(2**20):
            crc = zlib.crc32(block, crc)
    # the CRC takes the Amiga a while; its patience grows with the size, not a magic 600
    if ctl.checksum(target, total) != crc:
        raise SystemExit("checksum mismatch, file on the Amiga is damaged")


def send_legacy(ch, source, target, size, crc, offset, progress, call=lambda fn: fn()):
    """The plain loop for one open stream (the viewer's uploads to older daemons)."""
    source.seek(offset)
    while offset < size or size == 0:
        block = source.read(STAGE_BLOCK)
        if not block and offset < size:
            raise AmigaError("source shrank during upload", 1)
        call(lambda: ch.write_file(target, block, append=offset > 0))
        offset += len(block)
        progress(offset)
        if not block:
            break
    if call(lambda: ch.checksum(target, size)) != crc:
        raise AmigaError("checksum differs after the transfer", 1)


def upload(host: str, local: Path, target: str) -> None:
    from .files import crc_of

    total = local.stat().st_size
    while True:
        ctl = Commands(host, timeout=60)
        staged = False
        try:
            ctl.connect()
            staged = can_stage(getattr(ctl, "backend", None))
            if staged:
                started = time.monotonic()

                def progress(done):
                    rate = done / max(time.monotonic() - started, 1e-3) / 1024
                    print(f"{done // 2**20}/{total // 2**20} MB, {rate:.0f} KB/s", flush=True)

                with local.open("rb") as stream:
                    warning = send(ctl.backend, stream, target, total, crc_of(local), progress)
                if warning:
                    print(warning, flush=True)
            else:
                _upload_plain(ctl, local, target, total)
            print("verified", flush=True)
            return
        except (OSError, EOFError, AmigaError) as e:
            if staged and isinstance(e, AmigaError) and e.code is not None:
                raise  # the staged path said what is wrong; trying again changes nothing
            print(f"interrupted: {e}", flush=True)
            time.sleep(RETRY_SECONDS)
        finally:
            ctl.close()


if __name__ == "__main__":
    upload(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
