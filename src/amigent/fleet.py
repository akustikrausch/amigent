"""An overview of several Amigas, each with its own remote desktop.

Usage: amigent-fleet                       open the overview
       amigent-fleet --add NAME ADDRESS     remember an Amiga
       amigent-fleet --remove NAME
       amigent-fleet --pi NAME [USER@]ADDRESS   the Raspberry Pi of a classic PiStorm
       amigent-fleet --list

Every Amiga gets a Viewer in this one process, so previews and remote desktop
windows share one screen connection per Amiga. Fleet-wide commands ride a
command channel of their own, so a long one never freezes a preview.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import zlib
from urllib.parse import parse_qs, urlparse

from . import dashboard, journal, machines, net, noos, notices, roster, safety, tls
from .amigactl import join_path
from .errors import AmigaError
from .amigentd import AmigentdError
from .channel import Commands
from .power import flush_volumes, reboot
from .secret import FOLDER
from .viewer import UPLOAD_CHUNK, WEB, Viewer, _amiga_name, open_window, status_free_bytes
from .webserver import MAX_UPLOAD, QuietServer, TokenHandler

PREVIEW_EVERY = 20  # seconds between previews of one Amiga; the link has no cycles to waste
PREVIEW_WIDTH = 480
RUN_TIMEOUT = 120  # one command for the whole fleet: generous, plipboxes are no T1 lines
OUTPUT_LIMIT = 8000  # chars per Amiga, tail end only; the page is no log viewer
FLEET_STATIC = {"fleet.js": "text/javascript", "fleet.css": "text/css"}
BATCH_FILE_MAX = 64 * 2**20  # one file for several Amigas sits in memory until each has it
BATCH_PARALLEL = 6  # Amigas worked on at once; the rest wait their turn
UPDATE_TIMEOUT = 900
LONG_RUN = 30  # seconds after which a command's end is worth a notice


class Fleet:
    def __init__(self, amigas: list[dict], existing=None):
        self.token = secrets.token_urlsafe(18)
        self.entries = []
        self.screen_port = int(os.environ.get("AMIGENT_SCREEN_PORT", "6801"))
        self.ctl_port = int(os.environ.get("AMIGENT_CTL_PORT", "6800"))
        self.saved = all("id" in a for a in amigas)
        self.guard = threading.RLock()
        self.direct = {}
        self.httpd = None
        self.url = ""
        self.last_page = time.monotonic()
        self.overview_until = 0.0
        self.look_all = True  # until a page says which cards it shows
        self.diary = journal.Journal()
        self.batches: dict[str, dict] = {}
        self.ever_joined = False
        for i, amiga in enumerate(amigas):
            self.entries.append(self._entry(amiga, i))
        if existing is not None:
            entry = next((e for e in self.entries if e["id"] == existing.host), None)
            if entry:
                entry["viewer"] = existing
            else:
                self.direct[existing.host] = existing
            existing.manager = self

    def _entry(self, amiga, index=0):
        ident = amiga.get("id", index)  # compatibility for unsaved fleet callers
        host = amiga.get("id", amiga["name"])
        return {**amiga, "id": ident, "viewer": None, "commands": Commands(host, self.ctl_port, self.screen_port),
                "busy": threading.Lock(), "online": None, "info": {}, "preview": None,
                "seen": 0.0, "error": "", "stop": threading.Event(), "card": dashboard.Card(),
                "looked": 0.0, "wake": threading.Event(), "info_at": 0.0}

    def sync(self):
        if not self.saved:
            return
        with self.guard:
            current = machines.load()
            by_id = {e["id"]: e for e in self.entries}
            updated = []
            for a in current:
                e = by_id.pop(a["id"], None)
                if e is None:
                    e = self._entry(a)
                    if self.httpd:
                        threading.Thread(target=self._watch, args=(e,), daemon=True).start()
                elif e["host"] != a["host"] and a.get("found_at") == a["host"]:
                    with e["busy"]:  # same Amiga at a new address: the next call connects there
                        e["commands"].close()
                elif e["host"] != a["host"]:
                    self._retire(e)
                    e = self._entry(a)
                    if self.httpd:
                        threading.Thread(target=self._watch, args=(e,), daemon=True).start()
                e.update({k: a[k] for k in ("id", "name", "host")})
                e["default"] = a.get("default", False)
                updated.append(e)
            for e in by_id.values():
                self._retire(e)
            self.entries = updated

    def _retire(self, entry):
        entry["stop"].set()
        entry["wake"].set()
        if entry["viewer"]:
            entry["viewer"].retire()
        with entry["busy"]:
            entry["commands"].close()

    def start(self, port: int = 6820) -> str:
        if self.httpd:
            return self.url
        handler = type("FleetHandler", (_FleetHandler,), {"fleet": self})
        try:
            self.httpd = QuietServer(("127.0.0.1", port), handler)
        except OSError:
            self.httpd = QuietServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/?t={self.token}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        for entry in self.entries:
            threading.Thread(target=self._watch, args=(entry,), daemon=True).start()
        return self.url

    def _watch(self, entry):
        # A greeting checks reachability without taking over the screen stream.
        # What else is asked, and how often, dashboard.Card decides: a card on
        # screen gets numbers and a picture, one nobody looks at a SYSINFO now and then.
        entry.setdefault("card", dashboard.Card())
        entry.setdefault("wake", threading.Event())
        entry.setdefault("looked", 0.0)
        greeted = -1e9
        while not entry["stop"].is_set():
            now = time.monotonic()
            looked = self._looked(entry, now)
            if now - greeted >= dashboard.GREET_EVERY:
                greeted = now
                self._greet(entry)
            if entry["stop"].is_set():
                break
            if entry["online"]:
                try:
                    self._survey(entry, looked)
                except (OSError, AmigaError, AmigentdError, EOFError, ValueError) as e:
                    entry["error"] = str(e)
            elif entry["viewer"] is not None and not entry["viewer"].clients:
                self._let_go(entry)
            entry["wake"].clear()
            for _ in range(5 if looked else dashboard.GREET_EVERY):  # a card coming into view wakes it
                if entry["stop"].is_set() or entry["wake"].is_set():
                    break
                entry["stop"].wait(1)

    def _looked(self, entry, now: float) -> bool:
        """Is this card on someone's screen? An older page that does not say: all are."""
        if now >= self.overview_until:
            return False
        return now - entry["looked"] < dashboard.LOOK_SECONDS or self.look_all

    def _greet(self, entry) -> None:
        card = entry["card"]
        reason = ""
        try:
            if safety.require_tls():  # the pinned TLS port or nothing
                hello = tls.greet(entry["id"] if self.saved else entry["host"], self.screen_port, 2,
                                  connect_timeout=2)
            else:
                target = machines.address(entry["id"]) if self.saved else entry["host"]
                hello = net.greet(target, self.screen_port, 2, connect_timeout=2)
            entry["online"] = hello[:4] == b"AMGT"
            entry["error"] = "" if entry["online"] else "Not reachable"
            if entry["online"]:
                entry["seen"] = time.time()
        except (OSError, AmigaError, ValueError) as e:
            entry["online"] = False
            entry["error"] = str(e)
        if not entry["online"]:
            note = noos.current(str(entry["id"])) if self.saved else None
            reason = (f"{note['program']} runs without the OS" if note and note.get("program")
                      else entry["error"])
        with card.lock:
            events = card.reachable(bool(entry["online"]), reason)
        self._tell(entry, events)

    def _agent(self, entry) -> dict | None:
        """The last thing the AI agent did on this Amiga, from the journal on this PC."""
        if not self.saved:
            return None
        last = self.diary.recent(str(entry["id"]), most=1)
        if not last:
            return None
        return {"did": str(last[-1].get("did", ""))[:120], "at": last[-1].get("at", 0),
                "failed": bool(last[-1].get("failed"))}

    def _survey(self, entry, looked: bool) -> None:
        """Ask what is due; nothing at all while a command for the whole fleet runs there."""
        card = entry["card"]
        now = time.monotonic()
        agent = self._agent(entry)
        busy = card.busy(now, agent["at"] if agent else None, time.time())
        want = [k for k in ("info", "volumes", "load", "temp") if card.due(k, now, looked, busy)]
        if want and entry["busy"].acquire(blocking=False):
            try:
                self._ask(entry, want)
                if not looked:  # amigentd has four channels; one asked every few minutes need not hold one
                    entry["commands"].close()
            finally:
                entry["busy"].release()
        if card.due("picture", time.monotonic(), looked, busy):
            started, changed = time.monotonic(), False
            try:
                changed = self._preview(entry)
            finally:
                with card.lock:
                    card.pictured(started, time.monotonic(), changed)
        elif not looked:
            self._let_go(entry)

    def _ask(self, entry, want: list[str]) -> None:
        card, commands = entry["card"], entry["commands"]
        events = []
        try:
            if self.saved:
                machines.address(entry["id"])
            for kind in want:
                now = time.monotonic()
                card.asking(kind, now)
                if kind == "info":
                    info = commands.sysinfo()
                    entry["seen"] = time.time()
                    with card.lock:
                        events += card.took_info(info, now, time.time())
                elif kind == "volumes":
                    found = commands.volumes()
                    with card.lock:
                        events += card.took_volumes(found)
                elif kind == "load" and card.info.get("probe") == "1":
                    lines = commands.cpu(dashboard.LOAD_SECONDS, dashboard.LOAD_EVERY_MS)
                    with card.lock:
                        card.took_load(lines)
                elif kind == "temp" and card.info.get("emu68") == "1":
                    lines = commands.emu68_info()
                    with card.lock:
                        card.took_temp(lines)
        except (OSError, AmigaError, AmigentdError, EOFError) as e:
            commands.close()
            entry["error"] = str(e) or type(e).__name__
        self._tell(entry, events)

    def _tell(self, entry, events: list[dict]) -> None:
        """Post what happened as notices, and show them on the Amiga if its settings say so."""
        for event in events:
            notice = notices.post(str(entry["id"]), event["kind"], event["text"], name=entry["name"])
            if notice and notices.for_amiga(notice) and entry["busy"].acquire(timeout=5):
                try:
                    notices.send_to_amiga(entry["commands"], notice)
                finally:
                    entry["busy"].release()

    def _let_go(self, entry) -> None:
        """Nobody looks: the screen connection goes, so the Amiga reads its screen for nobody."""
        viewer = entry["viewer"]
        if viewer is None or viewer.clients:
            return
        with viewer.lock():
            if not viewer.clients and getattr(viewer.screen, "_sock", None):
                viewer.screen.close()

    def look(self, ids: list[str]) -> None:
        """The page says which cards are on screen; those are looked after closely."""
        now = time.monotonic()
        self.look_all = False
        wanted = {str(i) for i in ids}
        for entry in list(self.entries):
            if str(entry["id"]) in wanted:
                fresh = now - entry["looked"] >= dashboard.LOOK_SECONDS
                entry["looked"] = now
                if fresh:
                    entry["wake"].set()  # a card that came into view gets its picture now

    def _viewer(self, entry):
        with self.guard:
            if entry["stop"].is_set():
                raise ValueError("Machine changed; select it again in Your Amigas.")
            if entry["viewer"] is None:
                entry["viewer"] = Viewer(entry["id"] if self.saved else entry["name"],
                                        ctl_port=self.ctl_port, screen_port=self.screen_port)
                entry["viewer"].manager = self
            return entry["viewer"]

    def _preview(self, entry) -> bool:
        """A small picture of the screen; True when it differs from the last one.

        A remote desktop window that is open has the picture anyway. Otherwise the
        screen connection stays open while the card is looked at, so amigentd only
        sends the tiles that changed since the last picture."""
        viewer = self._viewer(entry)
        with viewer.lock():
            if not viewer.enabled:
                return False
            picture = viewer.screen.snapshot() if viewer.clients else viewer.screen.capture()
        changed = False
        if picture:
            scale = min(1, PREVIEW_WIDTH / picture.width)
            small = picture.resize((round(picture.width * scale), max(1, round(picture.height * scale))))
            out = io.BytesIO()
            small.save(out, "PNG")
            data = out.getvalue()
            changed = data != entry["preview"]
            entry["preview"] = data
        if time.monotonic() - entry["info_at"] > 300 or not entry["info"]:
            entry["info_at"] = time.monotonic()  # the details: OS, CPU, versions; they hardly change
            entry["info"] = dict(viewer.amiga) if viewer.clients and viewer.amiga else viewer.read_amiga()
        return changed

    def status(self) -> list[dict]:
        self.sync()
        with self.guard:
            entries = list(self.entries)
        rows = []
        groups = dashboard.prefs()["groups"] if self.saved else {}
        for e in entries:
            info = e["info"]
            conflicts = machines.conflicts(e, entries) if self.saved else []
            card = e.get("card") or dashboard.Card()
            with card.lock:
                live = card.row(time.time())
            if not info and card.info:
                info = {"os": card.info.get("os", ""), "cpu": card.info.get("cpu", "")}
            free = status_free_bytes(info.get("chip_free"), info.get("fast_free"))
            if card.info:
                free = status_free_bytes(dashboard._int(card.info, "chip_free"),
                                         dashboard._int(card.info, "fast_free")) or free
            rows.append({**live, "agent": self._agent(e), "group": groups.get(str(e["id"]), ""),
                         "id": e["id"], "name": e["name"], "host": e["host"],
                         "default": bool(e.get("default")), "conflicts": conflicts,
                         "online": False if conflicts else e["online"],
                         "error": ("Address also assigned to " + ", ".join(conflicts)) if conflicts else e["error"],
                         "os": info.get("os", ""), "cpu": info.get("cpu", ""),
                         "free": free, "info": info, "seen": e["seen"], "preview": bool(e["preview"]),
                         "watching": bool(e["viewer"] and e["viewer"].clients)})
        return rows

    def entry(self, ident):
        self.sync()
        with self.guard:
            found = next((e for e in self.entries if str(e["id"]) == str(ident)), None)
        if found is None:
            raise ValueError("No such saved Amiga.")
        return found

    def manage(self, body):
        ident, action = body.get("id"), body.get("action")
        if action == "search":
            return self.search()
        self.entry(ident)
        if action == "rename":
            machines.edit(ident, name=str(body.get("name", "")))
        elif action == "address":
            machines.edit(ident, address=str(body.get("address", "")))
        elif action == "default":
            machines.edit(ident, make_default=True)
        elif action == "remove":
            machines.forget(ident)
        else:
            raise ValueError("Unknown machine action.")
        self.sync()
        return {"machines": self.status()}

    def search(self) -> dict:
        """Ask the network for every saved Amiga by its key (amigentd 1.8.0) and take
        the address of one that answers somewhere else: the answer proves it, and the
        key stays on this PC. Returns the rows of machines.find_all() as well."""
        found = machines.find_all()
        for row in found:
            row["moved"] = bool(row["found"] and row["found"] != row["address"])
            if row["moved"]:
                machines.move(row["id"], row["found"])
        self.sync()
        return {"machines": self.status(), "search": found}

    def connect(self, target):
        # Selecting a saved name/ID and a one-off address both leave the registry
        # unchanged. Never use machines.move() for a connection request.
        target = target.strip()
        known = machines.find(target)
        if known and target.casefold() != known["host"].casefold():
            return self.open_viewer(known["id"])
        target = machines.validate_address(target)
        with self.guard:
            if target not in self.direct:
                self.direct[target] = Viewer(roster.DirectAddress(target), ctl_port=self.ctl_port, screen_port=self.screen_port)
                self.direct[target].manager = self
            return self.direct[target].start(0)

    def unused_for(self):
        viewers = [e["viewer"] for e in self.entries if e["viewer"]] + list(self.direct.values())
        self.ever_joined |= any(v.ever_joined for v in viewers)
        return min([time.monotonic() - self.last_page, *(v.unused_for() for v in viewers)])

    def _command(self, entry: dict, job) -> dict:
        """One Amiga, one job, its own channel: errors come back as text, never as a guru."""
        commands = entry["commands"]
        with entry["busy"]:
            try:
                if self.saved:
                    machines.address(entry["id"])
                return {"ok": True, **(job(commands) or {})}
            except (OSError, AmigaError, AmigentdError, EOFError) as e:
                commands.close()
                return {"ok": False, "error": str(e) or type(e).__name__}

    def run(self, command: str, ids: list[int] | None = None) -> list[dict]:
        """One AmigaDOS line on every chosen Amiga at once; the A500 doesn't hold up the 060."""
        self.sync()
        chosen = [e for e in self.entries if ids is None or e["id"] in ids]

        def one(entry) -> dict:
            def job(commands):
                result = commands.exec(command, timeout=RUN_TIMEOUT)
                return {"rc": result.rc, "output": result.output[-OUTPUT_LIMIT:]}
            return {"id": entry["id"], "name": entry["name"], **self._command(entry, job)}

        if not chosen:
            return []
        with concurrent.futures.ThreadPoolExecutor(len(chosen)) as pool:
            return list(pool.map(one, chosen))

    # ------------------------------------------------------------ several Amigas at once

    def start_batch(self, action: str, ids: list, *, command: str = "", confirm: bool = False,
                    data: bytes | None = None, folder: str = "", name: str = "",
                    overwrite: bool = False) -> dict:
        """One action on each chosen Amiga, side by side; each gets a result of its own.

        run: one AmigaDOS line. file: one file into the same folder on each. update:
        amigent-setup --update for each. restart: flush the disks and restart, only
        with confirm (the page asks first). The answer is the batch to poll."""
        if action not in ("run", "file", "update", "restart"):
            raise ValueError("Unknown action.")
        if not isinstance(ids, list) or not ids:
            raise ValueError("Choose at least one Amiga.")
        if action != "run" and safety.read_only():
            raise ValueError("AMIGENT_READ_ONLY: only commands that look are offered.")
        if action == "run":
            command = str(command or "").strip()
            if not command or "\n" in command or "\r" in command:
                raise ValueError("One command line, please.")
        if action == "restart" and not confirm:
            raise ValueError("A restart has to be confirmed.")
        if action == "file":
            if data is None or len(data) > BATCH_FILE_MAX:
                raise ValueError(f"A file for several Amigas may have at most {BATCH_FILE_MAX >> 20} MB.")
            if not str(name or "").strip():
                raise ValueError("The file needs a name.")
            name = _amiga_name(name)
        self.sync()
        wanted = [str(i) for i in ids]
        chosen = [e for e in self.entries if str(e["id"]) in wanted]
        if len(chosen) != len(set(wanted)):
            raise ValueError("No such saved Amiga.")
        ident = secrets.token_hex(4)
        batch = {"id": ident, "action": action, "started": time.time(), "done": False,
                 "results": [{"id": e["id"], "name": e["name"], "state": "waiting"} for e in chosen]}
        with self.guard:
            self.batches[ident] = batch
            for old in sorted(self.batches.values(), key=lambda b: b["started"])[:-20]:
                if old["done"]:
                    self.batches.pop(old["id"], None)
        gate = threading.Semaphore(BATCH_PARALLEL)

        def one(entry, result):
            with gate:
                result["state"] = "running"
                started = time.monotonic()
                try:
                    if action == "update":
                        outcome = self._update_one(entry)
                    else:
                        job = {"run": lambda c: self._run_job(c, command),
                               "restart": lambda c: reboot(c, flush_volumes()),
                               "file": lambda c: self._file_job(c, data, folder, name, overwrite)}[action]
                        outcome = self._command(entry, job)
                except Exception as e:  # noqa: BLE001 - every Amiga gets a result, never silence
                    outcome = {"ok": False, "error": str(e) or type(e).__name__}
                result.update(outcome, state="done" if outcome.get("ok") else "failed")
                self._batch_notice(entry, action, result, time.monotonic() - started, command, name)

        def run_all():
            workers = [threading.Thread(target=one, args=(e, r), daemon=True)
                       for e, r in zip(chosen, batch["results"])]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            batch["done"] = True

        threading.Thread(target=run_all, daemon=True).start()
        return batch

    def batch(self, ident: str) -> dict:
        found = self.batches.get(str(ident))
        if found is None:
            raise ValueError("No such batch.")
        return found

    @staticmethod
    def _run_job(commands, command: str) -> dict:
        result = commands.exec(command, timeout=RUN_TIMEOUT)
        return {"rc": result.rc, "output": result.output[-OUTPUT_LIMIT:]}

    @staticmethod
    def _file_job(commands, data: bytes, folder: str, name: str, overwrite: bool) -> dict:
        path = join_path(folder.strip() or "RAM:", name)
        if not overwrite:
            try:
                commands.stat(path)
            except AmigaError as e:
                if e.code is None:
                    raise
            else:
                return {"ok": False, "error": f"{path} is there already", "path": path}
        done = 0
        while True:
            commands.write_file(path, data[done:done + UPLOAD_CHUNK], append=done > 0)
            done += min(UPLOAD_CHUNK, len(data) - done)
            if done >= len(data):
                break
        if commands.checksum(path, len(data)) != zlib.crc32(data):
            return {"ok": False, "error": "checksum differs after the transfer", "path": path}
        return {"path": path, "size": len(data)}

    def _update_one(self, entry) -> dict:
        """amigent-setup --update for one Amiga, in a process of its own as amiga_update does."""
        target = str(entry["id"] if self.saved else entry["host"])
        try:
            step = subprocess.run([sys.executable, "-m", "amigent.setup", target, "--update"],
                                  capture_output=True, text=True, timeout=UPDATE_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:
            return {"ok": False, "error": str(e) or type(e).__name__}
        lines = [x for x in (step.stdout or "").splitlines() if x.strip()]
        text = lines[-1] if lines else (step.stderr or "").strip()[-300:]
        with entry["busy"]:
            entry["commands"].close()  # the daemon there is a new one now
        if step.returncode:
            return {"ok": False, "error": text or f"amigent-setup ended with {step.returncode}"}
        return {"ok": True, "output": text}

    def _batch_notice(self, entry, action, result, seconds, command, name) -> None:
        ok = result.get("ok")
        if action == "update":
            text = ("amigentd updated" if ok else "update failed") + (
                f": {result.get('output') or result.get('error', '')}")
            kind = "update"
        elif action == "file":
            text = (f"{name} copied to {result.get('path', '')}" if ok
                    else f"copying {name} failed: {result.get('error', '')}")
            kind = "copy"
        elif action == "run" and seconds >= LONG_RUN:
            text = (f"{command} ended" + (f" with rc {result.get('rc')}" if ok else f": {result.get('error', '')}"))
            kind = "job"
        else:
            return
        self._tell(entry, [{"kind": kind, "text": text}])

    def restart(self, index: int) -> dict:
        """Disks flushed, then a warm restart; the preview picks it up once it's back."""
        return self._command(self.entry(index), lambda commands: reboot(commands, flush_volumes()))

    def open_viewer(self, index: int) -> str:
        entry = self.entry(index)
        if self.saved:
            machines.address(entry["id"])  # refuse unresolved duplicate addresses
        with self.guard:
            return self._viewer(entry).start(0)


class _FleetHandler(TokenHandler):
    fleet: Fleet
    extra_static = FLEET_STATIC

    @property
    def gate(self):
        return self.fleet

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query, keep_blank_values=True)  # look= (no card on screen) counts
        if self._static(url.path.lstrip("/")):
            return
        if not self._allowed(query):
            return self._reply(403, b"Open the overview through amigent-fleet.", "text/plain")
        if url.path == "/":
            return self._reply(200, (WEB / "fleet.html").read_bytes(), "text/html; charset=utf-8")
        if url.path in ("/api/fleet", "/api/machines"):
            self.fleet.last_page = time.monotonic()
            self.fleet.ever_joined = True
            if url.path == "/api/machines":
                return self._json(200, {"machines": self.fleet.status(), "overview": self.fleet.url, "current": ""})
            self.fleet.overview_until = time.monotonic() + 2 * PREVIEW_EVERY
            if "look" in query:  # the cards on screen, by ID; '' when none is
                self.fleet.look([x for x in query["look"][0].split(",") if x])
            return self._reply(200, json.dumps(self.fleet.status()).encode(), "application/json")
        if url.path == "/api/notices":
            return self._json(200, notices_reply(query))
        if url.path == "/api/dashboard":
            return self._json(200, {**dashboard.prefs(), "notice_settings": notice_settings(self.fleet)})
        if url.path.startswith("/api/batch/"):
            try:
                return self._json(200, self.fleet.batch(url.path.rsplit("/", 1)[1]))
            except ValueError as e:
                return self._json(404, {"error": str(e)})
        if url.path.startswith("/api/preview/"):
            try:
                preview = self.fleet.entry(url.path.rsplit("/", 1)[1])["preview"]
            except (ValueError, IndexError):
                preview = None
            if preview:
                return self._reply(200, preview, "image/png")
            return self._reply(404, b"no preview yet", "text/plain")
        if url.path.startswith("/api/open/"):
            try:
                address = self.fleet.open_viewer(url.path.rsplit("/", 1)[1])
            except (ValueError, IndexError):
                return self._reply(404, b"no such Amiga", "text/plain")
            return self._reply(200, json.dumps({"url": address}).encode(), "application/json")
        self._reply(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if not self._allowed(query):
            return self._reply(403, b"forbidden", "text/plain")
        if url.path == "/api/batch-file":  # the file itself is the body
            try:
                size = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                size = -1
            if size < 0 or size > min(MAX_UPLOAD, BATCH_FILE_MAX):
                self.close_connection = True
                return self._json(413, {"error": f"at most {BATCH_FILE_MAX >> 20} MB"})
            data = self.rfile.read(size)
            try:
                batch = self.fleet.start_batch(
                    "file", [x for x in query.get("ids", [""])[0].split(",") if x], data=data,
                    folder=query.get("folder", ["RAM:"])[0], name=query.get("name", [""])[0],
                    overwrite=query.get("overwrite", ["0"])[0] == "1")
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            return self._json(200, batch)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size) or b"{}") if 0 <= size <= 65536 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._reply(400, b"bad request", "text/plain")
        if url.path in ("/api/machines", "/api/connect"):
            try:
                result = self.fleet.manage(body) if url.path == "/api/machines" else {"url": self.fleet.connect(str(body.get("target", "")))}
                return self._json(200, result)
            except (ValueError, OSError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/batch":
            try:
                return self._json(200, self.fleet.start_batch(
                    str(body.get("action", "")), body.get("ids"), command=str(body.get("command", "")),
                    confirm=body.get("confirm") is True))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/dashboard":
            try:
                return self._json(200, dashboard.set_prefs(body))
            except (ValueError, OSError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/notice-settings":
            try:
                self.fleet.entry(body.get("id"))
                return self._json(200, notices.change(str(body.get("id")), body.get("settings")))
            except (ValueError, OSError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/run":
            command = str(body.get("command", "")).strip()
            ids = body.get("ids")
            if not command or "\n" in command or (ids is not None and not isinstance(ids, list)):
                return self._reply(400, b"one command line, please", "text/plain")
            result = self.fleet.run(command, ids)
            return self._reply(200, json.dumps(result).encode(), "application/json")
        if url.path.startswith("/api/restart/"):
            try:
                result = self.fleet.restart(url.path.rsplit("/", 1)[1])
            except (ValueError, IndexError):
                return self._reply(404, b"no such Amiga", "text/plain")
            return self._reply(200, json.dumps(result).encode(), "application/json")
        self._reply(404, b"not found", "text/plain")


def notices_reply(query: dict) -> dict:
    """GET /api/notices?after=ID: what is new since the page last asked."""
    try:
        after = int(query.get("after", [""])[0])
    except ValueError:
        after = None
    return notices.since(after)


def notice_settings(fleet: Fleet) -> dict:
    return {str(e["id"]): notices.settings(str(e["id"])) for e in list(fleet.entries)}


def _main() -> None:
    parser = argparse.ArgumentParser(prog="amigent-fleet", description="An overview of your Amigas.")
    parser.add_argument("--add", nargs=2, metavar=("NAME", "ADDRESS"))
    parser.add_argument("--remove", metavar="NAME")
    parser.add_argument("--rename", nargs=2, metavar=("NAME", "NEW_NAME"))
    parser.add_argument("--default", metavar="NAME")
    parser.add_argument("--address", nargs=2, metavar=("NAME", "ADDRESS"))
    parser.add_argument("--pi", nargs=2, metavar=("NAME", "PI"),
                        help="[user@]address of the Raspberry Pi with the classic PiStorm emulator; '' removes it")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--run", metavar="COMMAND", help="run on every Amiga and compare")
    parser.add_argument("--port", type=int, default=int(os.environ.get("AMIGENT_FLEET_PORT", "6820")))
    parser.add_argument("--no-window", action="store_true")
    args = parser.parse_args()
    amigas = machines.load()
    try:
        if args.add:
            machines.remember(*args.add)
            return
        if args.rename:
            machines.edit(args.rename[0], name=args.rename[1])
            return
        if args.address:
            machines.edit(args.address[0], address=args.address[1])
            return
        if args.default:
            machines.edit(args.default, make_default=True)
            return
        if args.pi:
            from .pistorm import set_pi
            set_pi(*args.pi)
            return
        if args.remove:
            if not machines.forget(args.remove):
                parser.error(f"no Amiga called {args.remove}")
            return
    except ValueError as e:
        parser.error(str(e))
    if args.run:
        print(compare_runs(run_everywhere(args.run, amigas)))
        return
    if args.list or not amigas:
        for a in amigas:
            print(f"{a['name']}\t{a['host']}" + (f"\tpi {a['pi']}" if a.get("pi") else ""))
        if not amigas:
            print("No Amigas yet: amigent-fleet --add NAME ADDRESS")
        return
    fleet = Fleet(amigas)
    url = fleet.start(args.port)
    print(f"Amigent fleet: {url}\nCtrl+C to stop.", flush=True)
    if not args.no_window:
        open_window(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass




def compare_runs(results: list[dict]) -> str:
    """The same command on several Amigas: which agree, which differ, and how."""
    groups: dict[tuple, list[str]] = {}
    for r in results:
        key = (r.get("rc"), r.get("output", "").strip()) if r.get("ok") else ("error", r.get("error", ""))
        groups.setdefault(key, []).append(r.get("name", "?"))
    lines = []
    if len(groups) == 1:
        lines.append(f"all {len(results)} Amigas agree")
    else:
        lines.append(f"{len(groups)} different results on {len(results)} Amigas")
    for (rc, output), names in groups.items():
        head = ", ".join(names) + (f": error {output}" if rc == "error" else f": rc {rc}")
        lines.append(head)
        if rc != "error":
            lines += ["    " + x for x in output.splitlines()[-20:]]
    return "\n".join(lines)


def run_everywhere(command: str, amigas: list[dict] | None = None, timeout: float = RUN_TIMEOUT,
                   *, execute=None) -> list[dict]:
    """One AmigaDOS line on every known Amiga at once, each on a channel of its own."""
    amigas = amigas if amigas is not None else machines.load()

    def run_command(target, command, timeout):
        machines.address(target)
        commands = Commands(target)
        try:
            return commands.exec(command, timeout=timeout)
        finally:
            try:
                commands.close()
            except OSError:
                pass

    run = execute or run_command

    def one(entry: dict) -> dict:
        try:
            result = run(entry.get("id", entry["host"]), command, timeout)
            return {"name": entry["name"], "ok": True, "rc": result.rc,
                    "output": result.output[-OUTPUT_LIMIT:]}
        except (OSError, AmigaError, AmigentdError, EOFError) as e:
            return {"name": entry["name"], "ok": False, "error": str(e) or type(e).__name__}

    if not amigas:
        return []
    with concurrent.futures.ThreadPoolExecutor(len(amigas)) as pool:
        return list(pool.map(one, amigas))




def main() -> None:
    from .roster import RegistryError
    try:
        _main()
    except RegistryError as e:  # a damaged amigas.json: say what is wrong, not a traceback
        raise SystemExit(f"amigent-fleet: {e}") from None


if __name__ == "__main__":
    main()
