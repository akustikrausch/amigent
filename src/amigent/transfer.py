"""Verified file transfers through a daemon advertising publish and readrange."""

from __future__ import annotations

import hashlib
import re
import secrets
import sys
import tempfile
import time
import zlib
from contextlib import contextmanager
from pathlib import Path

from . import locks, paths
from .channel import AmigaChannel, Commands
from .client import join_path
from .errors import AmigaError

BLOCK = 65535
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
            with tempfile.NamedTemporaryFile(dir=receipts, delete=False) as tmp:
                tmp.write(name.encode("ascii"))
            Path(tmp.name).replace(receipt)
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
                    if "data" in entries or call(lambda: ch.stat(target))["type"].lower() != "file":
                        raise AmigaError(f"previous replacement left a recovery copy in {folder}", 1)
                    # The previous publish finished. Its backup belongs to that
                    # transfer, even when the new source has different bytes.
                    call(lambda: ch.delete(stage + ".old"))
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
                block = source.read(BLOCK)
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


@contextmanager
def destination(target):
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(".amigent-" + secrets.token_hex(12))
    stream = temporary.open("xb")  # use the caller's umask for a new file
    try:
        with stream:
            yield stream
        if target.exists():
            temporary.chmod(target.stat().st_mode & 0o777)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def receive(ch, source: str, target: Path, size: int) -> None:
    """Keep the local destination until a complete download matches the source."""
    if not 0 <= size <= MAX_SIZE:
        raise AmigaError("file size exceeds the range supported by this daemon", 1)
    with destination(target) as stream:
        offset = crc = 0
        while offset < size:
            length = min(BLOCK, size - offset)
            block = _retry(ch, lambda _: ch.read_range(source, offset, length))
            if len(block) != length:
                raise AmigaError(f"source changed at byte {offset}", 1)
            stream.write(block)
            crc = zlib.crc32(block, crc)
            offset += len(block)
        if not matches_snapshot(ch, source, size, crc):
            raise AmigaError("download differs from source", 1)


def matches_snapshot(ch, source, size, crc, checksum=None):
    """Check the original extent of an append-only file even while it grows."""
    if checksum is None:
        checksum = ch.checksum(source, size)
    if checksum == crc:
        return True
    if int(ch.stat(source)["size"]) <= size:
        return False
    prefix = 0
    for offset in range(0, size, BLOCK):
        length = min(BLOCK, size - offset)
        data = ch.read_range(source, offset, length)
        if len(data) != length:
            return False
        prefix = zlib.crc32(data, prefix)
    return prefix == crc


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


def upload(host: str, local: Path, target: str) -> None:
    total = local.stat().st_size
    while True:
        ctl = Commands(host, timeout=60)
        ch = None
        try:
            ctl.connect()
            ch = getattr(ctl, "backend", ctl)
            if can_stage(ch):
                from .files import crc_of

                def progress(done):
                    print(f"{done}/{total} bytes", flush=True)

                with local.open("rb") as stream:
                    warning = send(ch, stream, target, total, crc_of(local), progress)
                if warning:
                    print(warning, flush=True)
                print("verified", flush=True)
                return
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
            print("verified", flush=True)
            return
        except (OSError, EOFError, AmigaError) as e:
            if isinstance(e, AmigaError) and e.code is not None and isinstance(ch, AmigaChannel):
                raise
            print(f"interrupted: {e}", flush=True)
            time.sleep(RETRY_SECONDS)
        finally:
            ctl.close()


if __name__ == "__main__":
    upload(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
