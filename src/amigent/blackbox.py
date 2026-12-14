"""The last pictures before a hang: a ring of screen pictures kept on the PC.

amiga_watchdog starts a thread that takes a picture every few seconds and keeps
the newest ones in memory. When the Amiga stops answering for a while, the
ring goes to disk with the time of the last answer, what failed, and the
power state when a command for it is set. It notices when the Amiga is back
and how long it was gone. Everything stays on the PC, so it works when
amigentd cannot answer any more, which is the point.

Records go to ~/.config/amigent/hangs/<machine>/<YYYYmmdd-HHMMSS>/; replay.py
reads them for the remote desktop.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from . import paths

EVERY = 2.0      # seconds between pictures
KEEP = 30        # pictures in the ring
SILENT = 20.0    # seconds without an answer before it counts as a hang
WIDTH = 960      # pictures are scaled down to this width, as JPEG


def folder(host: str) -> Path:
    return paths.FOLDER / "hangs" / re.sub(r"[^A-Za-z0-9._-]+", "_", str(host) or "amiga")


def power_state() -> str:
    """What AMIGENT_POWER_STATE_CMD says; "" when it is not set or fails.

    Only this variable: AMIGENT_POWER_CMD takes on or off, and a script written
    for that could switch the Amiga off when asked anything else."""
    command = os.environ.get("AMIGENT_POWER_STATE_CMD")
    args = shlex.split(command) if command else []
    if not args:
        return ""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout or "").strip().splitlines()[-1][:80] if done.returncode == 0 and done.stdout.strip() else ""


def jpeg(picture, width: int = WIDTH) -> bytes:
    if picture.width > width:
        picture = picture.resize((width, max(1, picture.height * width // picture.width)))
    out = io.BytesIO()
    picture.convert("RGB").save(out, "JPEG", quality=70)
    return out.getvalue()


class Watchdog:
    """grab() returns a PIL picture or raises; on_hang(record) and on_back(record, seconds) tell."""

    def __init__(self, host: str, grab, every: float = EVERY, keep: int = KEEP, silent: float = SILENT,
                 on_hang=None, on_back=None, clock=time.time, power=power_state, events=None):
        self.host, self.grab = host, grab
        self.every, self.silent = max(0.5, every), max(2.0, silent)
        self.frames: deque = deque(maxlen=max(1, keep))
        self.on_hang, self.on_back, self.clock, self.power = on_hang, on_back, clock, power
        self.events = events  # trail.Trail.snapshot: clicks and who had control, when known
        # looks without a picture, so a gap in the recording can say why: (time, answered)
        self.misses: deque = deque(maxlen=max(1, keep) * 2)
        self.last_ok = 0.0
        self.last_error = ""
        self.down: Path | None = None
        self.down_since = 0.0
        self.records: list[Path] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive() and not self._stop.is_set():
            return
        self._stop = threading.Event()  # an old thread still in grab() keeps its own, set one
        self._thread = threading.Thread(target=self._run, name=f"amigent watchdog {self.host}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    def _run(self) -> None:
        stop = self._stop
        while not stop.is_set():
            try:
                self.step()
            except Exception as e:  # noqa: BLE001 - a full disk or a failed notice must not end the watch
                self.last_error = f"watchdog: {e}"[:300]
            stop.wait(self.every)

    def step(self) -> None:
        now = self.clock()
        try:
            picture = self.grab()
        except Exception as e:  # noqa: BLE001 - whatever failed, the Amiga did not answer
            self.last_error = str(e)[:300] or type(e).__name__
            self.misses.append((now, False))
            if self.last_ok and not self.down and now - self.last_ok >= self.silent:
                self.down_since = self.last_ok
                self.down = self.record(now)
                if self.on_hang:
                    self.on_hang(self.down)
            return
        now = self.clock()  # the answer is complete only now; a slow line takes seconds
        if picture is not None:
            self.frames.append((now, jpeg(picture)))
        else:
            self.misses.append((now, True))
        if self.down:
            gone = now - self.down_since
            self._note(self.down, {"back": _iso(now), "back_at": round(now, 2), "gone_seconds": round(gone)})
            if self.on_back:
                self.on_back(self.down, gone)
            self.down = None
        self.last_ok = now

    def record(self, now: float) -> Path:
        where = folder(self.host) / time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        where.mkdir(parents=True, exist_ok=True)
        names, times = [], []
        for i, (at, data) in enumerate(self.frames):
            name = f"{i:02d}-{time.strftime('%H%M%S', time.localtime(at))}.jpg"
            (where / name).write_bytes(data)
            names.append(name)
            times.append(round(at, 2))
        self._note(where, {"machine": self.host, "last_answer": _iso(self.last_ok), "noticed": _iso(now),
                           "silent_seconds": round(now - self.last_ok), "error": self.last_error,
                           "power": self.power() if self.power else "", "pictures": names,
                           # since 1.9.0, for the replay: seconds since 1970
                           "times": times, "every": self.every, "last_answer_at": round(self.last_ok, 2),
                           "noticed_at": round(now, 2),
                           "misses": [[round(at, 2), answered] for at, answered in self.misses],
                           **({"events": self.events()} if self.events else {})})
        self.records.append(where)
        return where

    @staticmethod
    def _note(where: Path, values: dict) -> None:
        info = where / "info.json"
        try:
            old = json.loads(info.read_text(encoding="utf-8")) if info.exists() else {}
        except (OSError, ValueError):
            old = {}
        old.update(values)
        info.write_text(json.dumps(old, indent=1), encoding="utf-8")


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""


def recorded(host: str, most: int = 10) -> list[dict]:
    """The newest hang records of a machine, newest first."""
    base = folder(host)
    out = []
    for where in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True)[:most] if base.is_dir() else []:
        try:
            info = json.loads((where / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        info["folder"] = str(where)
        out.append(info)
    return out
