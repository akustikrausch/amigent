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
                    if "data" in entries or not call(lambda: _matches(ch, target, size, crc)):
                        raise AmigaError(f"previous replacement left a recovery copy in {folder}", 1)
                    try:
                        call(lambda: ch.delete(stage + ".old"))
                    except AmigaError as exc:
                        if exc.code is None:
                            raise
                        return f"Published successfully; recovery copy retained in {folder} ({exc})."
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
def _destination(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        yield temporary
        if target.exists():
            temporary.chmod(target.stat().st_mode & 0o777)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def save_verified(target, data):
    with _destination(target) as temporary:
        temporary.write_bytes(data)


def receive(ch, source: str, target: Path, size: int) -> None:
    """Keep the local destination until a complete download matches the source."""
    if not 0 <= size <= MAX_SIZE:
        raise AmigaError("file size exceeds the range supported by this daemon", 1)
    with _destination(target) as temporary:
        offset = crc = 0
        with temporary.open("wb") as stream:
            while offset < size:
                length = min(BLOCK, size - offset)
                block = _retry(ch, lambda _: ch.read_range(source, offset, length))
                if len(block) != length:
                    raise AmigaError(f"source changed at byte {offset}", 1)
                stream.write(block)
                crc = zlib.crc32(block, crc)
                offset += len(block)
        if int(ch.stat(source)["size"]) != size or ch.checksum(source, size) != crc:
            raise AmigaError("download differs from source", 1)


def upload(host: str, local: Path, target: str) -> None:
    from .files import crc_of

    size, crc = local.stat().st_size, crc_of(local)

    def progress(done):
        print(f"{done}/{size} bytes", flush=True)

    while True:
        ctl = Commands(host, timeout=60)
        try:
            ctl.connect()
            with local.open("rb") as stream:
                if can_stage(ctl.backend):
                    warning = send(ctl.backend, stream, target, size, crc, progress)
                    if warning:
                        print(warning, flush=True)
                else:
                    try:
                        offset = int(ctl.stat(target)["size"])
                    except AmigaError as exc:
                        if exc.code is None:
                            raise
                        offset = 0
                    if offset > size or (offset and ctl.checksum(target, offset) != _prefix_crc(stream, offset)):
                        offset = 0
                    send_legacy(ctl, stream, target, size, crc, offset, progress)
            print("verified", flush=True)
            return
        except (AmigaError, OSError, EOFError) as exc:
            if isinstance(exc, AmigaError) and exc.code is not None:
                raise
            print(f"interrupted: {exc}", flush=True)
        finally:
            ctl.close()
        time.sleep(RETRY_SECONDS)


def send_legacy(ch, source, target, size, crc, offset, progress, call=lambda fn: fn()):
    source.seek(offset)
    while offset < size or size == 0:
        block = source.read(BLOCK)
        if not block and offset < size:
            raise AmigaError("source shrank during upload", 1)
        call(lambda: ch.write_file(target, block, append=offset > 0))
        offset += len(block)
        progress(offset)
        if not block:
            break
    if call(lambda: ch.checksum(target, size)) != crc:
        raise AmigaError("checksum differs after the transfer", 1)


if __name__ == "__main__":
    upload(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
