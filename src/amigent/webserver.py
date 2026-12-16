"""The viewer's plumbing: HTTP for the page and its files, RFC 6455 for the live link.

Nothing here knows about Amigas; _Handler talks to a viewer object that has
token, port, join/leave/submit and the file calls.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import socket
import struct
import sys
import threading
import time
import zlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from .amigactl import AmigaError
from .platform_util import in_wsl

WEB = Path(__file__).with_name("web")
STATIC = {"ui.js": "text/javascript", "machines.js": "text/javascript", "notices.js": "text/javascript", "replay.js": "text/javascript", "live.js": "text/javascript", "replay.css": "text/css", "machines.css": "text/css", "viewer.js": "text/javascript", "viewer.css": "text/css", "icon.svg": "image/svg+xml",
          "icon.png": "image/png", "amigent.ico": "image/x-icon"}
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_UPLOAD = 512 * 2**20
MAX_MESSAGE = 1 << 20
MAX_REPORT = 32 << 20  # the choices and, if wanted, the page's picture of the screen
SEND_TIMEOUT = 5  # seconds a page may not read at all before its link is given up
BEHIND = 16 << 20  # bytes of messages that may wait for one page, pictures not counted
PICTURE_MESSAGE = 1 << 20  # bytes of picture in one message: the page draws it in one go
DEFLATE_FROM = 16 << 10  # smaller messages are there sooner as they are
DEFLATE_SAMPLE = 8 << 10  # this much is tried first, so noise is not packed for nothing
# A refused POST still reads what the page sends, up to this much and this long: a socket
# closed with unread bytes sends a reset, and the page sees "connection reset" (WinError
# 10053 on Windows) instead of the reason.
DRAIN_LIMIT = 16 << 20
DRAIN_SECONDS = 3.0


class WebSocket:
    """Just enough RFC 6455 for one local page: unfragmented sends, masked receives.

    send() and draw() only put things down; a thread of this page's own writes
    them. So whoever has a picture never waits for a page, and a page that is
    slow or asleep holds up no other. Pictures that wait are kept once per place:
    what a newer one covers is never sent, and the page goes straight to now.

    deflate: the page takes packed messages (RFC 7692). Worth it only where the
    way to the browser is slow, which is from WSL to Windows.
    """

    def __init__(self, reader, sock: socket.socket, deflate: bool = False):
        self.reader = reader
        self.sock = sock
        self.deflate = deflate
        self._cond = threading.Condition()
        self._queue: deque = deque()  # (data, opcode), in order, before any picture
        self._queued = 0
        self._picture: dict = {}  # place (x, y, w, h) -> (kind, bytes), oldest first
        self._pack = None
        self.picture_bytes = 0  # waiting to be sent
        self._writer: threading.Thread | None = None
        self._closing = self._dead = False

    @staticmethod
    def accept_key(key: str) -> str:
        return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()

    @staticmethod
    def takes_deflate(offer: str) -> bool:
        return any(part.strip().split(";")[0].strip() == "permessage-deflate" for part in offer.split(","))

    # out

    def _wake(self) -> None:
        """Something was put down; the caller holds _cond."""
        if self._writer is None:
            self._writer = threading.Thread(target=self._write, daemon=True)
            self._writer.start()
        self._cond.notify()

    def send(self, data: bytes | str, opcode: int | None = None) -> None:
        """Queue a message. OSError when the link is gone or the page stopped reading."""
        if isinstance(data, str):
            data, opcode = data.encode(), opcode or 1
        with self._cond:
            if self._dead or self._closing:
                raise OSError("the page is gone")
            if self._queued > BEHIND:
                self._fail()
                raise OSError("the page stopped reading")
            self._queue.append((data, opcode or 2))
            self._queued += len(data)
            self._wake()

    def draw(self, regions, pack) -> None:
        """Picture regions (kind, x, y, w, h, bytes); pack(kind, regions) makes a message of some."""
        with self._cond:
            if self._dead or self._closing:
                raise OSError("the page is gone")
            self._pack = pack
            for kind, x, y, w, h, data in regions:
                if old := self._picture.pop((x, y, w, h), None):
                    self.picture_bytes -= len(old[1])
                if self._picture and w * h > 4096:  # a tile covers nothing but itself
                    for place in [p for p in self._picture if x <= p[0] and y <= p[1]
                                  and p[0] + p[2] <= x + w and p[1] + p[3] <= y + h]:
                        self.picture_bytes -= len(self._picture.pop(place)[1])
                self._picture[(x, y, w, h)] = (kind, data)  # last: it lies over what it overlaps
                self.picture_bytes += len(data)
            self._wake()

    def forget_picture(self) -> None:
        """What waits to be drawn belongs to a picture that is gone."""
        with self._cond:
            self._picture.clear()
            self.picture_bytes = 0

    def _next_picture(self):
        """The oldest waiting regions, as many of one kind as fit a message."""
        regions, size, kind = [], 0, None
        for place, (k, data) in self._picture.items():
            if regions and (k != kind or size + len(data) > PICTURE_MESSAGE):
                break
            kind = k
            size += len(data)
            regions.append((*place, data))
        for region in regions:
            del self._picture[region[:4]]
        self.picture_bytes -= size
        return kind, regions

    def _write(self) -> None:
        try:
            while True:
                with self._cond:
                    while not (self._queue or self._picture or self._closing or self._dead):
                        self._cond.wait()
                    if self._dead:
                        return
                    if self._queue:
                        data, opcode = self._queue.popleft()
                        self._queued -= len(data)
                        kind = None
                    elif self._picture:
                        kind, regions = self._next_picture()
                        pack = self._pack
                    else:
                        return
                if kind is not None:
                    data, opcode = pack(kind, regions), 2
                self._frame(data, opcode)
        except OSError:
            with self._cond:
                self._fail()

    def _fail(self) -> None:
        """The link is no good: drop everything and let receive() see the end."""
        self._dead = True
        self._queue.clear()
        self._picture.clear()
        self._queued = self.picture_bytes = 0
        self._cond.notify()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _frame(self, data: bytes, opcode: int) -> None:
        packed = opcode == 2 and self.deflate and len(data) >= DEFLATE_FROM and self._deflated(data)
        if packed:
            data = packed
        n = len(data)
        head = bytes([(0xC0 if packed else 0x80) | opcode])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += struct.pack(">BH", 126, n)
        else:
            head += struct.pack(">BQ", 127, n)
        if n < 65536:
            self.sock.sendall(head + data)
        else:  # no second copy of a big one
            self.sock.sendall(head)
            self.sock.sendall(data)

    @staticmethod
    def _deflated(data: bytes) -> bytes | None:
        """The message packed as RFC 7692 wants it, or None when that gains little."""
        middle = max(0, len(data) // 2 - DEFLATE_SAMPLE // 2)
        if len(zlib.compress(data[middle:middle + DEFLATE_SAMPLE], 1)) > DEFLATE_SAMPLE // 2:
            return None
        packer = zlib.compressobj(1, zlib.DEFLATED, -15, 9)
        return (packer.compress(data) + packer.flush(zlib.Z_SYNC_FLUSH))[:-4]

    # in

    def receive(self) -> str | bytes | None:
        """Next message, or None when the page closed the socket."""
        message, kind, packed = b"", None, False
        while True:
            b1, b2 = self._exact(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            if n > MAX_MESSAGE:
                raise EOFError  # nothing the page sends is that large
            mask = self._exact(4) if b2 & 0x80 else b""
            payload = self._exact(n)
            if mask and n:
                key = (mask * (n // 4 + 1))[:n]
                payload = (int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")
            opcode = b1 & 0x0F
            if opcode == 8:
                return None
            if opcode == 9:
                self.send(payload, 10)
                continue
            if opcode == 10:
                continue
            if kind is None:
                kind, packed = opcode, bool(b1 & 0x40)
            message += payload
            if b1 & 0x80:
                if packed:
                    message = self._inflated(message)
                return message.decode("utf-8", "replace") if kind == 1 else message

    def _exact(self, n: int) -> bytes:
        data = self.reader.read(n) if n else b""
        if len(data) != n:
            raise EOFError
        return data

    @staticmethod
    def _inflated(data: bytes) -> bytes:
        try:
            out = zlib.decompressobj(-15).decompress(data + b"\0\0\xff\xff", MAX_MESSAGE + 1)
        except zlib.error as e:
            raise EOFError from e
        if len(out) > MAX_MESSAGE:
            raise EOFError
        return out

    def close(self) -> None:
        """Say goodbye behind what is queued; the waiting picture is dropped."""
        self.forget_picture()
        try:
            self.send(b"", 8)
        except OSError:
            pass
        with self._cond:
            self._closing = True
            self._cond.notify()
            writer = self._writer
        if writer:
            writer.join(1)



class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        pass  # a page that closes mid-request is no news


_Server = QuietServer  # the old name, kept for old imports


class TokenHandler(BaseHTTPRequestHandler):
    """The bouncer every local page shares: right Host, right token, or no entry.

    Subclasses set `gate`, anything with a `port` and a `token`, and may add
    their own files to `extra_static`."""

    gate = None
    extra_static: dict[str, str] = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass  # stdout belongs to MCP, and nobody needs the noise on stderr

    def _allowed(self, query: dict) -> bool:
        port = self.gate.port
        host_ok = self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")
        return host_ok and secrets.compare_digest(query.get("t", [""])[0], self.gate.token)

    def _reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, value) -> None:
        self._reply(code, json.dumps(value).encode())

    def _body_size(self) -> int:
        """Content-Length, or -1 when it is missing, malformed or chunked."""
        if self.headers.get("Transfer-Encoding"):
            return -1
        try:
            return int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return -1

    def _refuse(self, code: int, value, size: int, kind: str = "application/json") -> None:
        """Answer a POST without reading its body, so that the page still gets the answer."""
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)  # the answer is complete
        except OSError:
            return
        left = min(size, DRAIN_LIMIT) if size > 0 else 0
        deadline = time.monotonic() + DRAIN_SECONDS
        try:
            while left > 0:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    break
                self.connection.settimeout(wait)
                chunk = self.rfile.read1(min(left, 1 << 16))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _static(self, name: str) -> bool:
        """Serve the page's own files and languages to anyone; True if that was the job."""
        if name in STATIC or name in self.extra_static:
            self._reply(200, (WEB / name).read_bytes(), STATIC.get(name) or self.extra_static[name])
            return True
        if re.fullmatch(r"locales/[a-z]{2}\.json", name) and (WEB / name).is_file():
            self._reply(200, (WEB / name).read_bytes(), "application/json; charset=utf-8")
            return True
        return False


class _Handler(TokenHandler):
    viewer: "Viewer"  # noqa: F821 - set by the viewer, which imports us

    @property
    def gate(self):
        return self.viewer

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if self._static(url.path.lstrip("/")):
            return
        if not self._allowed(query):
            return self._reply(403, b"Open the viewer through amigent.", "text/plain")
        if url.path == "/":
            return self._reply(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/ws":
            return self._websocket()
        if url.path == "/api/notices":  # what ended or went wrong, for the system's notifications (#78)
            from . import notices
            try:
                after = int(query.get("after", [""])[0])
            except ValueError:
                after = None
            return self._json(200, notices.since(after))
        if url.path == "/api/machines":
            manager = self.viewer.machine_manager()
            return self._json(200, {"machines": manager.status(), "overview": manager.url,
                                    "current": self.viewer.host})
        if url.path == "/api/folders":
            try:
                return self._json(200, self.viewer.folders(query.get("path", [""])[0]))
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/turns":
            try:
                return self._json(200, self.viewer.turns())
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/disks":
            try:
                return self._json(200, self.viewer.disks())
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/download":
            path = query.get("path", [""])[0]
            try:
                data = self.viewer.download(path)
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
            name = re.split(r"[:/]", path)[-1] or "file"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path == "/api/images":
            try:
                return self._json(200, {"images": self.viewer.image_list()})
            except (OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/image":
            one = lambda k: query.get(k, [""])[0]  # noqa: E731
            try:
                return self._json(200, self.viewer.image_browse(one("image"), one("partition"),
                                                                one("folder"), one("pattern")))
            except (OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/image/file":
            one = lambda k: query.get(k, [""])[0]  # noqa: E731
            try:
                name, data = self.viewer.image_take(one("image"), one("partition"), one("path"))
            except (OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path in ("/api/replays", "/api/replay", "/api/replay/picture"):
            return self._replay(url.path, query)
        if url.path == "/api/capture":
            try:
                found = self.viewer.capture_devices() if query.get("list") else []
            except (AmigaError, OSError) as e:
                return self._json(200, {**self.viewer.capture_state(), "devices": [], "error": str(e)})
            return self._json(200, {**self.viewer.capture_state(), "devices": found})
        if url.path == "/capture.mjpg":
            return self._capture_stream()
        if url.path == "/api/clients":
            with self.viewer.clients_lock:
                return self._json(200, {"clients": len(self.viewer.clients)})
        if url.path == "/api/clipboard":
            try:
                return self._json(200, {"text": self.viewer.read_clipboard()})
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        self._reply(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if not self._allowed(query) or url.path not in ("/api/upload", "/api/clipboard", "/api/address",
                                                       "/api/machines", "/api/connect", "/api/update",
                                                       "/api/capture", "/api/report", "/api/preview", "/api/image/restore",
                                                       "/api/turns"):
            return self._refuse(403, b"forbidden", self._body_size(), "text/plain")
        size = self._body_size()
        if size < 0:
            return self._refuse(400, {"error": "length missing"}, size)
        limit = {"/api/upload": MAX_UPLOAD, "/api/report": MAX_REPORT}.get(url.path, MAX_MESSAGE)
        if size > limit:
            return self._refuse(413, {"error": f"too large: at most {limit >> 20} MB", "limit": limit}, size)
        data = self.rfile.read(size)
        if url.path in ("/api/machines", "/api/connect", "/api/address"):
            try:
                manager = self.viewer.machine_manager()
                if url.path == "/api/address":
                    result = {"url": self.viewer.set_address(data.decode("utf-8", "replace"))}
                else:
                    body = json.loads(data)
                    if not isinstance(body, dict):
                        raise ValueError("Expected an object.")
                    result = manager.manage(body) if url.path == "/api/machines" else {"url": manager.connect(str(body.get("target", "")))}
                return self._json(200, result)
            except (ValueError, OSError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/capture":
            try:
                body = json.loads(data or b"{}")
                device = body.get("device")
                auto = body.get("auto")
                return self._json(200, self.viewer.set_capture(
                    None if device is None else str(device), None if auto is None else bool(auto)))
            except (ValueError, AttributeError, OSError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/report":
            return self._report(data)
        if url.path == "/api/turns":  # "off" pauses every AI agent, "on" lets them go on
            try:
                word = data.strip()
                if word not in (b"off", b"on"):
                    return self._json(400, {"error": "send off or on"})
                return self._json(200, self.viewer.set_hands_off(word == b"off"))
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/image/restore":
            try:
                body = json.loads(data or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("Expected an object.")
                said = self.viewer.image_restore(*(str(body.get(k) or "") for k in (
                    "image", "partition", "path", "amiga_path", "backup")))
                return self._json(200, {"said": said})
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except (AmigaError, OSError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/update":
            try:
                return self._json(200, self.viewer.update_action(data.decode("utf-8", "replace").strip()))
            except (OSError, ValueError) as e:
                return self._json(400, {"error": str(e)})
        if url.path == "/api/preview":
            try:
                body = json.loads(data or b"{}")
                if not isinstance(body, dict) or not isinstance(body.get("files"), list):
                    raise ValueError("Expected an object with files.")
                return self._json(200, self.viewer.preview_upload(str(body.get("folder", "")), body["files"]))
            except (ValueError, TypeError) as e:
                return self._json(400, {"error": str(e)})
            except (AmigaError, OSError) as e:
                return self._json(502, {"error": str(e)})
        if url.path == "/api/clipboard":
            try:
                self.viewer.write_clipboard(data.decode("utf-8", "replace"))
            except (AmigaError, OSError, ValueError) as e:
                return self._json(502, {"error": str(e)})
            return self._json(200, {})
        try:
            job = self.viewer.queue_upload(query.get("folder", ["RAM:"])[0],
                                           query.get("name", ["file"])[0], data,
                                           query.get("overwrite", ["0"])[0] == "1",
                                           query.get("plan", [""])[0])
        except (AmigaError, OSError) as e:
            return self._json(502, {"error": str(e)})
        self._json(409 if job.get("exists") or job.get("changed") else 200, job)

    def _replay(self, path: str, query: dict) -> None:
        """The watchdog's recordings of this Amiga, from this PC's disk; the Amiga is not asked."""
        from . import replay
        host, ident = self.viewer.host, query.get("id", [""])[0]
        try:
            if path == "/api/replays":
                return self._json(200, {"recordings": replay.recordings(host)})
            if path == "/api/replay":
                return self._json(200, replay.load(host, ident))
            return self._reply(200, replay.picture(host, ident, query.get("name", [""])[0]), "image/jpeg")
        except (OSError, ValueError):
            return self._json(404, {"error": "no such recording"})

    def _report(self, data: bytes) -> None:
        """Preview as JSON, or with save the file itself; it goes to this page and nowhere else."""
        try:
            choices = json.loads(data or b"{}")
            if not isinstance(choices, dict):
                raise ValueError("Expected an object.")
            rendered, made = self.viewer.problem_report(choices)
        except (ValueError, TypeError, OSError, AmigaError) as e:
            return self._json(400, {"error": str(e)})
        if not choices.get("save"):
            return self._json(200, {"text": rendered.text, "found": rendered.found})
        body = rendered.data()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip" if rendered.picture else "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{rendered.name(made)}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _capture_stream(self) -> None:
        """The capture device as multipart JPEG, which an <img> shows as it comes (#3)."""
        try:
            stream = self.viewer.capture_stream()
            seen, picture = stream.next(0, timeout=10)
        except (AmigaError, OSError) as e:
            return self._reply(502, str(e).encode(), "text/plain; charset=utf-8")
        if not picture:
            return self._reply(504, (stream.error or "no picture from the capture device").encode(),
                               "text/plain; charset=utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while picture:
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(picture)).encode() + b"\r\n\r\n" + picture + b"\r\n")
                self.wfile.flush()
                seen, picture = stream.next(seen, timeout=10)
        except OSError:
            pass  # the page stopped looking

    def _websocket(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in self.headers.get("Upgrade", "").lower():
            return self._reply(400, b"websocket expected", "text/plain")
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", WebSocket.accept_key(key))
        deflate = in_wsl() and WebSocket.takes_deflate(self.headers.get("Sec-WebSocket-Extensions", ""))
        if deflate:
            self.send_header("Sec-WebSocket-Extensions",
                             "permessage-deflate; server_no_context_takeover; client_no_context_takeover")
        self.end_headers()
        self.wfile.flush()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:  # sends give up instead of waiting forever for a page that stopped reading
            if sys.platform == "win32":
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, SEND_TIMEOUT * 1000)
            else:
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                                           struct.pack("ll", SEND_TIMEOUT, 0))
        except OSError:
            pass
        ws = WebSocket(self.rfile, self.connection, deflate)
        try:
            self.viewer.join(ws)
            while (message := ws.receive()) is not None:
                if isinstance(message, str):
                    try:
                        self.viewer.submit(json.loads(message), ws)
                    except ValueError:
                        pass
        except (OSError, EOFError):
            pass
        finally:
            self.viewer.leave(ws)
            ws.close()
            self.close_connection = True
