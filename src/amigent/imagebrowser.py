"""The remote desktop's file browser over a disk image backup (#67).

The page lists the images in Amigent's folder, walks one partition, searches it,
hands a file to the browser, and brings a file back to the Amiga the way
amiga_replace_file does: the present file is kept in a backup folder first,
both are compared, and the old one comes back if the copy fails.
"""

from __future__ import annotations

import time
from pathlib import Path

from . import files, hdimage, paths
from .errors import AmigaError

SUFFIXES = (".hdf", ".hdz", ".adf", ".adz", ".img")
WHERE = ("disks", "images", "twins")  # below Amigent's folder
MOST_IMAGES, MOST_ENTRIES = 200, 1000


def found() -> list[dict]:
    """Disk images in Amigent's folder, newest first."""
    out = []
    for sub in WHERE:
        base = paths.FOLDER / sub
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if p.suffix.lower() in SUFFIXES and p.is_file() and p.stat().st_size >= 1024:
                info = {"path": str(p), "name": p.name, "size": p.stat().st_size,
                        "modified": p.stat().st_mtime}
                try:
                    manifest = hdimage.load_manifest(p)
                except hdimage.ImageError:
                    manifest = None
                if manifest:
                    info["machine"] = (manifest.get("machine") or {}).get("name", "")
                    info["created"] = manifest.get("created", "")
                out.append(info)
    out.sort(key=lambda i: i["modified"], reverse=True)
    return out[:MOST_IMAGES]


def _open(image: str) -> hdimage.Image:
    try:
        return hdimage.Image(Path(image).expanduser())
    except (hdimage.ImageError, OSError) as e:
        raise ValueError(f"{Path(image).name}: {e}") from None


def _entry(e: hdimage.Entry, name: str) -> dict:
    return {"name": name, "path": e.path, "kind": e.kind, "size": e.size, "date": e.date,
            "protection": hdimage.flags(e.protection), "comment": e.comment, "target": e.target}


def browse(image: str, partition: str = "", folder: str = "", pattern: str = "") -> dict:
    """One folder of one partition, or what a search finds in the whole partition."""
    with _open(image) as img:
        parts = []
        for p in img.partitions:
            item = {"name": p.name, "fs": p.fs, "readable": hdimage.readable(p.dostype), "label": ""}
            if item["readable"]:
                try:
                    item["label"] = hdimage.open_volume(img.src, p).label
                except hdimage.ImageError:
                    item["readable"] = False
            parts.append(item)
        usable = [p["name"] for p in parts if p["readable"]]
        reply = {"image": image, "partitions": parts, "partition": "", "label": "", "folder": folder,
                 "entries": [], "more": 0}
        name = partition or (usable[0] if len(usable) == 1 else "")
        if not name:
            return reply
        try:
            vol = img.volume(name)
            if pattern:
                hits = [e for e in vol.walk(folder) if hdimage.matches(e, pattern)]
                rows = [_entry(e, e.path) for e in hits]
            else:
                rows = [_entry(e, e.path.rsplit("/", 1)[-1]) for e in vol.walk(folder, recursive=False)]
                prefix = folder.strip("/") + "/" if folder.strip("/") else ""
                for r in rows:
                    r["path"] = prefix + r["path"]
        except hdimage.ImageError as e:
            raise ValueError(str(e)) from None
        reply.update(partition=vol.part.name, label=vol.label, entries=rows[:MOST_ENTRIES],
                     more=max(0, len(rows) - MOST_ENTRIES))
        return reply


def take(image: str, partition: str, path: str) -> tuple[str, bytes]:
    """(file name, contents) of one file in the image."""
    with _open(image) as img:
        try:
            vol = img.volume(partition)
            entry = vol.lookup(path)
            return entry.path.rsplit("/", 1)[-1], vol.read(entry)
        except hdimage.ImageError as e:
            raise ValueError(str(e)) from None


def default_target(image: str, partition: str, path: str) -> str:
    with _open(image) as img:
        try:
            label = img.volume(partition).label
        except hdimage.ImageError as e:
            raise ValueError(str(e)) from None
    return f"{label}:{path.strip('/')}"


def bring_back(ctl, image: str, partition: str, path: str, amiga_path: str, backup: str,
               run=lambda fn: fn()) -> str:
    """The image's file onto the Amiga: replaced with a backup, or put when it is not there."""
    name, data = take(image, partition, path)
    amiga_path = amiga_path or default_target(image, partition, path)
    volume = amiga_path.split(":", 1)[0]
    backup = backup or f"{volume}:amigent-restore/{time.strftime('%Y-%m-%d-%H%M%S')}"
    local = paths.FOLDER / "images" / "restore" / time.strftime("%Y%m%d-%H%M%S") / name
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(data)
    try:
        run(lambda: ctl.stat(amiga_path))
    except AmigaError as e:
        if e.dos_code not in files.NO_FILE:
            raise
        run(lambda: files.put(ctl, local, amiga_path))
        crc = files.crc_of(local)
        if run(lambda: ctl.checksum(amiga_path)) != crc:
            raise AmigaError(f"{amiga_path} differs from the backup's file after the copy") from None
        return f"put {amiga_path} ({len(data)} bytes, CRC-32 {crc:08x}); it was not there"
    return files.replace(ctl, local, amiga_path, backup, run=run)
