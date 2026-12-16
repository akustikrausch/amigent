"""The way from the viewer to the page: one sender a page, newest picture only, and live.js."""

import json
import shutil
import socket
import struct
import subprocess
import threading
import time
import zlib
from pathlib import Path

import pytest

from amigent import webserver
from amigent.viewer import RUN_PIXELS, Viewer, picture_message, runs
from amigent.webserver import WebSocket

WEB = Path(__file__).resolve().parents[1] / "src" / "amigent" / "web"


class End:
    """The browser's end of a page's link, reading only when told."""

    def __init__(self, deflate=False, small=False):
        ours, self.sock = socket.socketpair()
        if small:
            ours.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        self.ws = WebSocket(ours.makefile("rb"), ours, deflate)
        self.ours = ours
        self.sock.settimeout(5)
        self.file = self.sock.makefile("rb")

    def message(self):
        b1, b2 = self.file.read(2)
        n = b2 & 0x7F
        n = struct.unpack(">H", self.file.read(2))[0] if n == 126 else \
            struct.unpack(">Q", self.file.read(8))[0] if n == 127 else n
        data = self.file.read(n)
        if b1 & 0x40:
            data = zlib.decompressobj(-15).decompress(data + b"\0\0\xff\xff")
        return b1, data

    def picture(self):
        while (got := self.message())[0] & 15 != 2:
            pass
        return regions(got[1])


def regions(data):
    at, out = 1, []
    while at < len(data):
        x, y, w, h = struct.unpack(">HHHH", data[at:at + 8])
        if data[0] == 1:
            n = struct.unpack(">I", data[at + 8:at + 12])[0]
            at += 4
        else:
            n = w * h * 3
        out.append((x, y, w, h, data[at + 8:at + 8 + n]))
        at += 8 + n
    return out


def area(x, y, w, h, value):
    return (3, x, y, w, h, bytes([value]) * (w * h * 3))


def block(end):
    """Fill the line so that the page's thread waits in a send."""
    end.ws.send(b"\x09" + bytes(1 << 20))
    time.sleep(0.1)


def test_a_page_that_does_not_read_holds_up_nobody_and_gets_the_newest_only():
    end = End(small=True)
    block(end)
    start = time.perf_counter()
    for i in range(200):
        end.ws.draw([area(0, 0, 64, 64, i), area(64, 0, 64, 64, i)], picture_message)
    assert time.perf_counter() - start < 1
    assert end.ws.picture_bytes == 2 * 64 * 64 * 3  # one picture a place, however many came
    end.message()
    got = end.picture()
    assert [r[:4] for r in got] == [(0, 0, 64, 64), (64, 0, 64, 64)]
    assert {r[4][0] for r in got} == {199}
    end.ws.close()


def test_a_region_over_waiting_ones_replaces_them_and_the_order_stays():
    end = End(small=True)
    block(end)
    ws = end.ws
    ws.draw([area(0, 0, 64, 64, 1), area(256, 0, 64, 64, 1)], picture_message)
    ws.draw([area(0, 0, 128, 64, 2)], picture_message)  # covers the first
    ws.draw([area(64, 0, 128, 64, 3)], picture_message)  # overlaps: must be drawn after it
    ws.draw([area(256, 0, 64, 64, 4)], picture_message)
    end.message()
    assert [(*r[:4], r[4][0]) for r in end.picture()] == [(0, 0, 128, 64, 2), (64, 0, 128, 64, 3),
                                                          (256, 0, 64, 64, 4)]
    ws.close()


def test_events_go_ahead_of_pictures_and_a_dropped_picture_never_comes():
    end = End(small=True)
    block(end)
    end.ws.draw([area(0, 0, 64, 64, 1)], picture_message)
    end.ws.forget_picture()
    end.ws.send('{"type": "size"}')
    end.ws.draw([area(0, 0, 32, 32, 2)], picture_message)
    end.message()
    assert end.message() == (0x81, b'{"type": "size"}')
    assert [r[:4] for r in end.picture()] == [(0, 0, 32, 32)]
    end.ws.close()


def test_rgb332_tiles_and_rgb_regions_go_in_messages_of_their_own():
    end = End(small=True)
    block(end)
    end.ws.draw([(1, 0, 0, 2, 1, b"\x01\x02"), area(64, 0, 2, 1, 7)], picture_message)
    end.message()
    assert end.message()[1] == b"\x01" + struct.pack(">HHHHI", 0, 0, 2, 1, 2) + b"\x01\x02"
    assert end.message()[1] == b"\x03" + struct.pack(">HHHH", 64, 0, 2, 1) + b"\x07" * 6
    end.ws.close()


def test_a_big_picture_comes_in_messages_the_page_can_draw_in_one_go():
    end = End()
    end.ws.draw([area(0, y, 1920, 128, 1) for y in range(0, 1024, 128)], picture_message)
    got = []
    while len(got) < 8:
        kind, data = end.message()
        assert len(data) <= webserver.PICTURE_MESSAGE + 64
        got += regions(data)
    assert [r[1] for r in got] == list(range(0, 1024, 128))
    end.ws.close()


def test_a_page_that_reads_nothing_at_all_is_given_up(monkeypatch):
    monkeypatch.setattr(webserver, "BEHIND", 1 << 20)
    end = End(small=True)
    block(end)
    with pytest.raises(OSError):
        for _ in range(100):
            end.ws.send(bytes(1 << 16))
    with pytest.raises(OSError):
        end.ws.draw([area(0, 0, 64, 64, 1)], picture_message)
    end.ws._writer.join(5)
    assert not end.ws._writer.is_alive()
    with pytest.raises((EOFError, OSError)):  # so the handler's loop ends and the page leaves
        end.ws.receive()


def test_close_says_goodbye_and_ends_the_thread():
    end = End()
    end.ws.send("last words")
    end.ws.close()
    assert end.message() == (0x81, b"last words") and end.message() == (0x88, b"")
    assert not end.ws._writer.is_alive()
    with pytest.raises(OSError):
        end.ws.send("more")


def test_packed_messages_only_when_agreed_and_only_when_they_gain():
    import os

    plain, packed = End(), End(deflate=True)
    flat, noise = b"\x03" + bytes(200_000), b"\x03" + os.urandom(200_000)
    plain.ws.send(flat)
    assert plain.message() == (0x82, flat)
    packed.ws.send(flat)
    assert packed.message() == (0xC2, flat)
    for small_or_noise in (noise, b"\x03" + bytes(100)):
        packed.ws.send(small_or_noise)
        assert packed.message() == (0x82, small_or_noise)
    packed.ws.send("{}" * 20_000)  # text stays as it is
    assert packed.message()[0] == 0x81
    for end in (plain, packed):
        end.ws.close()


def test_packed_input_from_the_page():
    def frame(payload, b1):
        return bytes([b1, 0x80 | len(payload)]) + bytes(4) + payload

    def squeeze(data):
        c = zlib.compressobj(6, zlib.DEFLATED, -15)
        return (c.compress(data) + c.flush(zlib.Z_SYNC_FLUSH))[:-4]

    end = End(deflate=True)
    end.sock.sendall(frame(squeeze(b'{"t":"move"}'), 0xC1) + frame(b"plain", 0x81))
    assert end.ws.receive() == '{"t":"move"}' and end.ws.receive() == "plain"
    bomb = squeeze(bytes(webserver.MAX_MESSAGE * 4))
    end.sock.sendall(bytes([0xC2, 0xFE]) + struct.pack(">H", len(bomb)) + bytes(4) + bomb)
    with pytest.raises(EOFError):
        end.ws.receive()


@pytest.mark.parametrize("wsl, offer, agreed", [
    (True, "permessage-deflate; client_max_window_bits", True), (True, "x-other", False),
    (False, "permessage-deflate", False)])
def test_packing_is_agreed_on_only_from_wsl(monkeypatch, wsl, offer, agreed):
    monkeypatch.setattr(webserver, "in_wsl", lambda: wsl)
    viewer = Viewer("127.0.0.1", screen_port=1)
    viewer.start(0)
    sock = socket.create_connection(("127.0.0.1", viewer.port), 5)
    sock.sendall(f"GET /ws?t={viewer.token} HTTP/1.1\r\nHost: 127.0.0.1:{viewer.port}\r\nUpgrade: websocket\r\n"
                 f"Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                 f"Sec-WebSocket-Extensions: {offer}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        head += sock.recv(4096)
    assert (b"permessage-deflate" in head.split(b"\r\n\r\n")[0]) is agreed
    sock.close()
    viewer.httpd.shutdown()
    viewer.httpd.server_close()
    viewer.enabled = False


def covered(rects):
    out = {}
    for x, y, w, h in rects:
        for py in range(y, y + h, 8):
            for px in range(x, x + w, 8):
                out[(px, py)] = out.get((px, py), 0) + 1
    return out


def test_neighbouring_tiles_become_few_regions_and_every_pixel_once():
    tiles = [(x, y, min(64, 1920 - x), min(64, 1080 - y)) for y in range(0, 1080, 64) for x in range(0, 1920, 64)]
    made = runs(tiles)
    assert len(made) == 9 and all(w * h <= RUN_PIXELS for _, _, w, h in made)
    assert covered(made) == covered(tiles)
    odd = [(0, 0, 64, 64), (128, 0, 64, 64), (64, 64, 64, 64), (128, 64, 64, 64), (0, 0, 64, 64)]
    assert covered(runs(odd)) == covered(set(odd))
    assert runs([(0, 0, 64, 64), (0, 64, 64, 64)]) == [(0, 0, 64, 128)]
    assert covered(runs([(0, 0, 1920, 1080)])) == covered([(0, 0, 1920, 1080)])


class SlowPage:
    """Takes pictures like a WebSocket whose page reads nothing."""

    def __init__(self):
        self.ws = WebSocket(None, socket.socketpair()[0])
        self.ws._wake = lambda: None  # nothing is ever sent

    def __getattr__(self, name):
        return getattr(self.ws, name)


def test_pieces_that_overlap_never_pile_up_beyond_two_pictures():
    viewer = Viewer("127.0.0.1", screen_port=1)
    screen = viewer.screen
    screen._apply_size(256, 256)
    from amigent.planar import Truecolour
    screen._frame = Truecolour(256, 256)
    page = SlowPage()
    viewer.clients.add(page)
    for i in range(40):  # never one inside the other
        viewer._on_screen("planar", [(i * 2, 0, 130, 256)] if i % 2 else [(0, i * 2, 256, 130)])
        assert page.picture_bytes <= 2 * 3 * 256 * 256
    screen._frame.planes[0][:] = b"\xff" * (256 * 256)
    viewer._on_screen("planar", [(0, 0, 256, 256)])
    assert [p for p in page._picture] == [(0, 0, 256, 256)]
    viewer._on_screen("size", (64, 64))
    assert page.picture_bytes == 0


def test_a_stuck_page_does_not_hold_the_feed_thread():
    viewer = Viewer("127.0.0.1", screen_port=1)
    from amigent.planar import Truecolour
    viewer.screen._apply_size(1280, 720)
    viewer.screen._frame = Truecolour(1280, 720)
    stuck, good = End(small=True), End()
    viewer.clients |= {stuck.ws, good.ws}
    stuck.ws.send(b"\x09" + bytes(1 << 22))
    seen = []
    threading.Thread(target=lambda: seen.append(good.picture()), daemon=True).start()
    start = time.perf_counter()
    viewer._on_screen("planar", [(0, 0, 64, 64)])
    while not seen and time.perf_counter() - start < 5:
        time.sleep(0.001)
    assert seen and time.perf_counter() - start < 1
    viewer.clients.clear()
    good.ws.close()
    stuck.sock.close()


# live.js, without a page

def node(script):
    program = shutil.which("node")
    if not program:
        pytest.skip("node is not installed")
    head = f"const l = require({json.dumps(str(WEB / 'live.js'))}); const a = require('assert');\n"
    done = subprocess.run([program, "-e", head + script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_a_move_goes_at_once_and_the_newest_of_a_burst_follows():
    node("""
    let t = 100, timer = null;
    const sent = [];
    const clock = { now: () => t, later: (fn, ms) => { timer = { fn, at: t + ms }; return 1; }, cancel: () => { timer = null; } };
    const p = new l.MovePacer((m) => sent.push([t, m]), 16, clock);
    p.put(1);
    a.deepStrictEqual(sent, [[100, 1]]);
    t = 104; p.put(2); t = 108; p.put(3);
    a.strictEqual(timer.at, 116);
    t = 116; const fire = timer.fn; timer = null; fire();
    a.deepStrictEqual(sent, [[100, 1], [116, 3]]);
    t = 120; p.put(4); p.drop();
    a.strictEqual(timer, null);
    t = 140; p.put(5);
    a.deepStrictEqual(sent.slice(2), [[140, 5]]);
    """)


def test_response_counts_to_the_frame_that_shows_the_answer():
    node("""
    const r = new l.ResponseMeter();
    a.strictEqual(r.frame(5), 0);
    r.ping(12); r.ping(10); r.ping(0);
    r.input(1000);
    r.picture(1004); a.strictEqual(r.frame(1006), 0);  // was on its way before the click got there
    r.input(1010);  // the first unanswered input counts
    r.picture(1030);
    a.strictEqual(r.frame(1040), 40);
    r.picture(1050); a.strictEqual(r.frame(1056), 0);  // nobody asked
    r.input(2000); r.picture(2100); a.strictEqual(r.frame(2140), 40 * 0.6 + 140 * 0.4);
    """)


def test_an_input_that_changed_nothing_does_not_spoil_the_next():
    node("""
    const r = new l.ResponseMeter(3000);
    r.input(1000);
    r.input(10000);
    r.picture(10050);
    a.strictEqual(r.frame(10060), 60);
    r.input(20000); r.picture(25000); a.strictEqual(r.frame(25010), 0);
    """)


def test_picture_changes_a_second():
    node("""
    const c = new l.ChangeRate();
    for (let i = 0; i < 40; i++) c.frame(1000 + i * 50);
    a.strictEqual(c.rate(2950), 20);
    a(c.going(3000)); a(!c.going(3300));
    a.strictEqual(c.rate(3960), 0);
    a.strictEqual(c.frames.length, 0);
    for (let s = 0; s < 5; s++) { c.frame(10000 + s * 1000); a.strictEqual(c.rate(10100 + s * 1000), 0); }  // a clock
    """)


def test_the_page_loads_live_js_before_the_viewer():
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert "live.js" in webserver.STATIC
    assert page.index('src="live.js"') < page.index('src="viewer.js"')
