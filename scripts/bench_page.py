"""The last stretch of the live picture, in a real browser: viewer process to pixels, mouse to viewer.

    python3 scripts/bench_page.py                         this tree
    python3 scripts/bench_page.py --src OTHER/src         the same against another tree
    python3 scripts/bench_page.py --browser /path/chrome  a certain browser

Starts a Viewer without an Amiga, opens its page in a headless Chrome, Edge or
Chromium, hands tiles to the viewer the way the screen client does and lets
the page answer at each stage. Offline, localhost only. The numbers are medians
in milliseconds; "page has it", "drawn" and "next frame" count from the moment
the tiles are complete in the PC's picture and have the answer's way back
(half an empty round trip) taken off. The page answers once it has drawn as many
pixels as were handed over, so it does not matter in which messages they came.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
W, H, TILE = 1920, 1080, 64
BROWSERS = ["google-chrome", "chromium", "chromium-browser", "microsoft-edge",
            "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
            "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]

# Runs in the page before its own scripts: notes when messages come, when the
# canvas was drawn on, and when input events turn into messages.
PROBE = r"""
(() => {
  const P = window.probe = { msgs: 0, tiles: 0, area: 0, wait: null, came: 0, drawMs: 0, sends: [], frames: [], last: null, perFrame: [] };
  const Real = window.WebSocket;
  let drawn = 0;
  const proto = CanvasRenderingContext2D.prototype;
  for (const name of ["putImageData", "drawImage"]) {
    const real = proto[name];
    proto[name] = function (...args) { drawn++; P.tiles++; if (name === "putImageData") P.area += args[0].width * args[0].height;
      return real.apply(this, args); };
  }
  const now = () => performance.now();
  const check = (ws) => {
    if (!P.wait || P.area < P.wait.area) return;
    const id = P.wait.id, say = (what, ago) => ws.send(JSON.stringify({ t: "bench", what, id, ago }));
    P.wait = null;
    say("drawn", now() - P.came);
    requestAnimationFrame(() => { const c = new MessageChannel(); c.port1.onmessage = () => say("frame", 0); c.port2.postMessage(0); });
  };
  window.WebSocket = class extends Real {
    constructor(...a) {
      super(...a);
      P.ws = this;
      this.addEventListener("message", (e) => { if (typeof e.data !== "string") { P.msgs++; P.came = now(); } });
    }
    set onmessage(fn) {
      super.onmessage = (e) => {
        if (typeof e.data === "string") {
          if (e.data.startsWith('{"type": "bench"')) {
            const m = JSON.parse(e.data);
            if (m.zero) P.area = 0;
            else { P.wait = m; if (!m.area) P.came = now(); check(this); }
            return;
          }
          return fn(e);
        }
        const t = now(), before = drawn;
        fn(e);
        Promise.resolve().then(() => Promise.resolve()).then(() => { P.drawMs += now() - t; check(this); });
      };
    }
    get onmessage() { return super.onmessage; }
    send(d) { if (P.ev && !d.startsWith('{"t":"bench"')) P.sends.push([JSON.parse(d).t, now() - P.ev]); super.send(d); }
  };
  // the newest input event's own time: what waits between it and send() is the page's doing
  for (const name of ["pointermove", "pointerrawupdate", "pointerdown", "pointerup", "keydown"]) {
    window.addEventListener(name, (e) => { P.ev = e.timeStamp; }, true);
  }
  let t0 = 0, n0 = 0;
  const tick = (t) => { if (t0) { P.frames.push(t - t0); if (P.frames.length > 5000) P.frames.length = 0; } t0 = t;
    if (drawn !== n0) { P.perFrame.push(drawn - n0); n0 = drawn; } requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
})();
"""


class Cdp:
    """As much of the DevTools protocol as this needs, on a plain socket."""

    def __init__(self, url: str):
        host, path = url.removeprefix("ws://").split("/", 1)
        name, port = host.split(":")
        self.sock = socket.create_connection((name, int(port)), 10)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.sendall(f"GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\n"
                          "Sec-WebSocket-Version: 13\r\n\r\n".encode())
        self.file = self.sock.makefile("rb")
        while self.file.readline() not in (b"\r\n", b""):
            pass
        self.id = 0

    def call(self, method: str, **params):
        self.id += 1
        data = json.dumps({"id": self.id, "method": method, "params": params}).encode()
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else struct.pack(">BH", 0xFE, n) if n < 65536
                                else struct.pack(">BQ", 0xFF, n))
        self.sock.sendall(head + b"\0\0\0\0" + data)
        while True:
            b1, b2 = self.file.read(2)
            n = b2 & 0x7F
            n = struct.unpack(">H", self.file.read(2))[0] if n == 126 else \
                struct.unpack(">Q", self.file.read(8))[0] if n == 127 else n
            answer = json.loads(self.file.read(n)) if b1 & 15 == 1 else self.file.read(n) and {}
            if answer.get("id") == self.id:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error']}")
                return answer["result"]

    def eval(self, js: str):
        said = self.call("Runtime.evaluate", expression=js, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in said:
            raise RuntimeError(said["exceptionDetails"])
        return said["result"].get("value")


class Browser:
    def __init__(self, exe: str | None, show: bool = False):
        exe = exe or next((b for b in BROWSERS if shutil.which(b) or Path(b).is_file()), None)
        if not exe:
            raise SystemExit("no Chrome, Edge or Chromium here; give one with --browser")
        self.exe, base = exe, None
        windows = exe.startswith("/mnt/") and exe.endswith(".exe")
        if windows:  # from WSL: the profile must lie where Windows can write
            said = subprocess.run(["cmd.exe", "/c", "echo %TEMP%"], capture_output=True, text=True, cwd="/mnt/c")
            base = subprocess.run(["wslpath", said.stdout.strip()], capture_output=True, text=True).stdout.strip()
        self.profile = Path(tempfile.mkdtemp(prefix="amigent-bench-", dir=base))
        shown = subprocess.run(["wslpath", "-w", str(self.profile)], capture_output=True,
                               text=True).stdout.strip() if windows else str(self.profile)
        self.proc = subprocess.Popen(
            [exe, *([] if show else ["--headless=new"]), "--remote-debugging-port=0", f"--user-data-dir={shown}",
             "--no-first-run", "--no-default-browser-check", "--window-size=1920,1080", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = self.profile / "DevToolsActivePort"
        end = time.monotonic() + 30
        while not (port_file.is_file() and port_file.read_text().count("\n")):
            if time.monotonic() > end:
                raise SystemExit(f"{exe} did not start")
            time.sleep(0.1)
        self.port = int(port_file.read_text().split()[0])
        pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=5))
        self.page = Cdp(next(p for p in pages if p["type"] == "page")["webSocketDebuggerUrl"])

    def close(self) -> None:
        try:
            self.page.call("Browser.close")
        except (OSError, RuntimeError, ValueError):
            pass
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)


def med(values, digits=2):
    return round(statistics.median(values), digits) if values else None


def p95(values):
    return round(sorted(values)[int(len(values) * 0.95)], 2) if values else None


class Bench:
    def __init__(self, browser: str | None, show: bool):
        from amigent import machines, planar, secret, tls, viewer

        folder = Path(tempfile.mkdtemp(prefix="amigent-bench-"))
        secret.FOLDER = tls.FOLDER = folder
        machines.scan = lambda: []
        self.planar, self.mod = planar, viewer
        self.viewer = v = viewer.Viewer("127.0.0.1", screen_port=1)
        v.feed.run = lambda: None  # no Amiga: the tiles come from here
        v._read_screens = lambda: None
        v.read_amiga = lambda: {"cpu": "68040"}
        v.online = True
        v.screen.protocol = 7
        self.acks: dict = {}
        self.got: list = []
        self.cond = threading.Condition()
        real = v.submit

        def submit(op, page=None):
            if op.get("t") == "bench":
                with self.cond:
                    self.acks[(op["what"], op["id"])] = (time.perf_counter(), op)
                    self.cond.notify_all()
                return
            self.got.append((time.perf_counter(), op))
            real(op, page)

        v.submit = submit
        v.screen._apply_size(W, H)
        self.rnd = random.Random(1)
        from fakeamiga import desktop
        self.desktop = desktop(W, H).convert("RGB")
        self.fill("full")
        v.start(0)
        self.browser = Browser(browser, show)
        cdp = self.browser.page
        cdp.call("Page.enable")
        cdp.call("Page.addScriptToEvaluateOnNewDocument", source=PROBE)
        cdp.call("Page.navigate", url=v.url)
        end = time.monotonic() + 20
        while not v.clients:
            if time.monotonic() > end:
                raise SystemExit("the page did not connect: does the browser reach 127.0.0.1 here?")
            time.sleep(0.05)
        time.sleep(1.5)
        self.n = 0
        self.gpu = cdp.eval("(() => { const g = document.createElement('canvas').getContext('webgl');"
                            "const e = g && g.getExtension('WEBGL_debug_renderer_info');"
                            "return g ? g.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : g.RENDERER) : 'no webgl'; })()")
        self.back = med([self.mark()["came"] for _ in range(40)], 4) / 2

    def fill(self, kind: str) -> None:
        """A picture in the PC's copy: "full" colour (a desktop, or noise), "planes" or "rgb332"."""
        s = self.viewer.screen
        s.drop_picture()
        if kind.startswith("full"):
            s._frame = self.planar.Truecolour(W, H)
            for p, band in zip(s._frame.planes, self.desktop.split()):
                p[:] = self.rnd.randbytes(len(p)) if "noise" in kind else band.tobytes()
        elif kind == "planes":
            s._planes = self.planar.Planes(4, W, H)
            s._planes.set_palette(self.rnd.randbytes(48))
            s._planes.repaint = False
            for p in s._planes.planes:
                p[:] = self.rnd.randbytes(len(p))
        else:
            from fakeamiga import rgb332
            s._frame = self.planar.Chunky(W, H)
            s._frame.planes[0][:] = rgb332(self.desktop)
        s._missing = set()

    def tiles(self, box=None) -> list:
        x0, y0, x1, y1 = box or (0, 0, W, H)
        frame = self.viewer.screen._frame
        chunky = isinstance(frame, self.planar.Chunky)
        out = []
        for y in range(y0, y1, TILE):
            for x in range(x0, x1, TILE):
                w, h = min(TILE, W - x), min(TILE, H - y)
                out.append((x, y, w, h, frame.tile(x, y, w, h) if chunky else b""))
        return out

    def mark(self, batches=()) -> dict:
        """Hand tiles over and have the page answer behind them: ms until each stage."""
        self.n += 1
        self.viewer.event("bench", zero=True)
        if batches:
            time.sleep(0.005)
        start = time.perf_counter()
        for batch in batches:
            self.viewer.screen._take_tiles(batch)
        handed = time.perf_counter()
        self.viewer.event("bench", id=self.n, area=sum(t[2] * t[3] for b in batches for t in b))
        keys = [(what, self.n) for what in ("drawn", "frame")]
        with self.cond:
            if not self.cond.wait_for(lambda: all(k in self.acks for k in keys), 20):
                raise SystemExit("the page does not answer")
        back = getattr(self, "back", 0)
        out = {k[0]: (self.acks[k][0] - start) * 1000 - back for k in keys}
        out["came"] = out["drawn"] - self.acks[keys[0]][1]["ago"]
        out["handed"] = (handed - start) * 1000
        return out

    def picture(self, box, batch: int, n: int) -> dict:
        tiles = self.tiles(box)
        batches = [tiles[i:i + batch] for i in range(0, len(tiles), batch)]
        self.mark(batches)
        ms0 = self.browser.page.eval("probe.drawMs")
        found = []
        for _ in range(n):
            found.append(self.mark(batches))
            time.sleep(0.03 + self.rnd.random() * 0.017)  # not in step with the screen
        draw = (self.browser.page.eval("probe.drawMs") - ms0) / n
        return {"feed thread held": med([f["handed"] for f in found]), "page has it": med([f["came"] for f in found]),
                "drawn": med([f["drawn"] for f in found]), "next frame": med([f["frame"] for f in found]),
                "page's draw time": round(draw, 2)}

    def stream(self, seconds: float = 3.0, rate: int = 60) -> dict:
        """A window's worth of tiles at a steady rate: how many picture changes reach the glass?"""
        cdp = self.browser.page
        cdp.eval("probe.perFrame.length = 0; probe.frames.length = 0")
        tiles = self.tiles((256, 256, 896, 768))
        n, start = int(seconds * rate), time.perf_counter()
        for i in range(n):
            self.viewer.screen._take_tiles(tiles)
            time.sleep(max(0, start + (i + 1) / rate - time.perf_counter()))
        took = time.perf_counter() - start
        shown = len(cdp.eval("probe.perFrame"))
        time.sleep(0.5)
        frames = cdp.eval("probe.frames")
        return {"handed over a second": round(n / took, 1), "changes shown a second": round(shown / took, 1), "longest frame": round(max(frames), 1)}

    def pointer(self) -> dict:
        """Real input events through the browser's own pipeline."""
        cdp = self.browser.page
        box = cdp.eval("(() => { const r = document.getElementById('screen').getBoundingClientRect();"
                       "return [r.left, r.top, r.width, r.height]; })()")
        x0, y0 = box[0] + box[2] / 2, box[1] + box[3] / 2
        out = {}

        def run(label, act, kind, n=60):
            cdp.eval("probe.sends.length = 0")
            wire = []
            for i in range(n):
                self.got.clear()
                start = time.perf_counter()
                act(i)
                end = time.monotonic() + 1
                while not any(op.get("t") == kind for _, op in self.got) and time.monotonic() < end:
                    time.sleep(0.0005)
                hit = next((at for at, op in self.got if op.get("t") == kind), None)
                if hit:
                    wire.append((hit - start) * 1000)
                time.sleep(0.02 + self.rnd.random() * 0.017)
            waits = [w for k, w in cdp.eval("probe.sends") if k == kind]
            out[f"{label}: event to send"] = med(waits)
            out[f"{label}: event to send, p95"] = p95(waits)
            out[f"{label}: injected to viewer"] = med(wire)

        def mouse(kind, i, **more):
            cdp.call("Input.dispatchMouseEvent", type=kind, x=x0 + i % 50 * 3, y=y0 + i % 7, **more)

        run("move", lambda i: mouse("mouseMoved", i), "move")
        run("click", lambda i: mouse("mousePressed" if i % 2 == 0 else "mouseReleased", 0, button="left",
                                     buttons=1 if i % 2 == 0 else 0, clickCount=1), "buttons")
        cdp.eval("document.getElementById('screen').focus()")
        run("key", lambda i: (cdp.call("Input.dispatchKeyEvent", type="keyDown", key="a", code="KeyA", text="a"),
                              cdp.call("Input.dispatchKeyEvent", type="keyUp", key="a", code="KeyA")), "char", 40)
        return out

    def two_pages(self) -> dict:
        """A page that stops reading next to one that does: what does the good one wait?"""
        self.fill("rgb332")  # a small first picture, so that it gets as far as being a page
        slow = socket.create_connection(("127.0.0.1", self.viewer.port), 5)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        slow.sendall(f"GET /ws?t={self.viewer.token} HTTP/1.1\r\nHost: 127.0.0.1:{self.viewer.port}\r\n"
                     "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                     "Sec-WebSocket-Version: 13\r\n\r\n".encode())
        end = time.monotonic() + 5
        while len(self.viewer.clients) < 2 and time.monotonic() < end:
            time.sleep(0.01)
        if len(self.viewer.clients) < 2:
            raise SystemExit("the second page did not connect")
        self.fill("full, noise")  # so that its line fills up
        worst = 0.0
        tiles = self.tiles()
        for _ in range(6):
            worst = max(worst, self.mark([tiles])["drawn"])
        slow.close()
        return {"worst full repaint next to a page that does not read": round(worst, 1)}

    def close(self) -> None:
        self.browser.close()


def run(args) -> dict:
    bench = Bench(args.browser, args.show)
    out = {"browser": Path(bench.browser.exe).name, "gpu": bench.gpu, "empty round trip": round(bench.back * 2, 2)}
    try:
        for kind in ("full", "full, noise", "planes", "rgb332"):
            bench.fill(kind)
            out[f"{kind}: full repaint at once (510 tiles)"] = bench.picture(None, 510, 12)
            out[f"{kind}: full repaint in 64 KB pieces"] = bench.picture(None, 8 if kind.startswith("full") else 32, 12)
            out[f"{kind}: 10x8 tiles"] = bench.picture((256, 256, 896, 768), 80, 25)
            out[f"{kind}: 3x3 tiles"] = bench.picture((256, 256, 448, 448), 9, 40)
        for kind in ("full", "full, noise"):
            bench.fill(kind)
            out[f"{kind}: 10x8 tiles, 60 times a second"] = bench.stream()
        out["input"] = bench.pointer()
        out["slow page"] = bench.two_pages()
    finally:
        bench.close()
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--browser", help="path of a Chrome, Edge or Chromium")
    parser.add_argument("--show", action="store_true", help="with a window instead of headless")
    parser.add_argument("--src", default=str(ROOT / "src"), help="the tree to measure")
    parser.add_argument("--save", metavar="FILE", help="also write the numbers as JSON")
    args = parser.parse_args()
    sys.path[:0] = [args.src, str(ROOT / "tests")]
    out = run(args)
    if args.save:
        Path(args.save).write_text(json.dumps(out, indent=1))
    for name, value in out.items():
        if isinstance(value, dict):
            print(name)
            for key, v in value.items():
                print(f"    {key:58}{v}")
        else:
            print(f"{name}: {value}")


if __name__ == "__main__":
    main()
