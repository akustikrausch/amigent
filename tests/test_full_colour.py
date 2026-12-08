"""Full colour on graphics card screens and windows dragged as an outline (1.8.0):
what the PC asks amigentd for, and what it makes of the answers."""

import struct

from amigent import amigentd as ad
from amigent.planar import AS_332, Truecolour
from amigent.screenfeed import FAST_LINK, Feed, InputQueue, Planner
from amigent.viewer import window_layout


def screen(colour="auto", protocol=7):
    s = ad.Amigentd("192.0.2.1")
    s.planar, s.protocol, s.colour = True, protocol, colour
    s.width, s.height = 128, 64
    s.policy = type("P", (), {"frame_level": lambda self: 0})()
    return s


def test_frame_bits_follow_the_choice():
    assert screen("fast").frame_arg(False) & (ad.FRAME_FULL_COLOUR | ad.FRAME_LOSSY) == 0
    full = screen("full")
    assert full.frame_arg(False, busy=True) & ad.FRAME_FULL_COLOUR
    assert not full.frame_arg(False, busy=True) & ad.FRAME_LOSSY  # always exact
    auto = screen("auto")
    assert auto.frame_arg(False) & ad.FRAME_FULL_COLOUR and not auto.frame_arg(False) & ad.FRAME_LOSSY
    assert auto.frame_arg(False, busy=True) & ad.FRAME_LOSSY


def test_an_agent_gets_exact_pictures_unless_told(monkeypatch):
    monkeypatch.delenv("AMIGENT_COLOUR", raising=False)
    assert ad.Amigentd("192.0.2.1").colour == "full"
    monkeypatch.setenv("AMIGENT_COLOUR", "fast")
    assert ad.Amigentd("192.0.2.1").colour == "fast"


def frame3(tiles, w=128, h=64):
    head = struct.pack(">BBBBHHI", 3, 24, 0, 0, w, h, len(tiles))
    return head + b"".join(struct.pack(">HHHHBI", x, y, tw, th, m, len(d)) + d for x, y, tw, th, m, d in tiles)


def drive(s, data):
    parser = s._frame_reply(lambda tile: got.append(tile), planar=True)
    got, at = [], 0
    want = next(parser)
    try:
        while True:
            chunk, at = data[at:at + want], at + want
            want = parser.send(chunk)
    except StopIteration as done:
        return got, done.value


def test_format_3_fills_a_full_colour_picture_and_counts_rough_tiles():
    s = screen()
    events = []
    s.listeners.append(lambda kind, payload: events.append((kind, payload)))
    red = bytes([200]) * 64 * 64 + bytes([10]) * 64 * 64 + bytes([20]) * 64 * 64
    rough = bytes([0b11000111]) * 64 * 64  # RGB332: red 7, blue 3
    got, (count, _, _) = drive(s, frame3([(0, 0, 64, 64, 0, red), (64, 0, 64, 64, AS_332, rough)]))
    s._take_tiles(got)
    assert count == 2 and isinstance(s._frame, Truecolour) and s.full_colour
    assert s.pixels(0, 0, 1, 1) == bytes([200, 10, 20])
    assert s.pixels(64, 0, 1, 1) == bytes([255, 0, 255])
    assert s.colour_state() == {"kind": "full", "rough": 50}
    assert events[-1] == ("planar", [(0, 0, 64, 64), (64, 0, 64, 64)])  # regions for the page, as RGB
    exact = bytes([1]) * 64 * 64 * 3
    got, _ = drive(s, frame3([(64, 0, 64, 64, 0, exact)]))
    s._take_tiles(got)
    assert s.colour_state() == {"kind": "full", "rough": 0}


def test_format_2_after_3_starts_the_picture_over():
    s = screen()
    drive(s, frame3([(0, 0, 64, 64, 0, bytes(64 * 64 * 3))]))
    head = struct.pack(">BBBBHHI", 2, 8, 0, 0, 128, 64, 1) + struct.pack(">HHHHBI", 0, 0, 64, 64, 0, 4096)
    got, _ = drive(s, head + bytes([7]) * 4096)
    s._take_tiles(got)
    assert type(s._frame).__name__ == "Chunky"
    assert s._missing == {(64, 0)}  # the other tile has to come again
    assert s.colour_state() == {"kind": "rgb332", "why": "memory"}  # asked for full colour, got 256
    assert screen(protocol=6).colour_state() == {"kind": ""}


def test_auto_is_rough_only_while_busy_over_a_slow_line():
    s = screen()
    feed = Feed(s, lambda: None, InputQueue(), Planner())
    s._frame = Truecolour(128, 64)
    s._missing = set()
    feed.planner.rate, feed.planner.last_input = 50_000, 0.0
    assert not feed.busy(100.0)
    feed.planner.last_input = 99.5
    assert feed.busy(100.0)
    feed.planner.rate = FAST_LINK
    assert not feed.busy(100.0)  # a fast line takes full colour as it comes


def test_the_window_layout_for_the_page():
    lines = [l.split("\t") for l in [
        "S\t0001a000\t640\t256\tWorkbench\t\t10\t20",
        "W\t00200000\t40\t30\t300\t150\ta\tShell\t00c00000\t80\t40\t640\t256",
        "G\t00200000\t0\t40\t30\t260\t11\tsys\t\tdrag",
        "G\t00200000\t1\t40\t30\t18\t11\tsys\t\tclose",
        "G\t00200000\t2\t322\t164\t18\t16\tsys\t\tsize",
        "W\t00300000\t0\t0\t640\t256\tb\t\t00000000\t0\t0\t0\t0",
    ]]
    layout = window_layout(lines)
    assert layout["screen"] == "0001a000"
    shell, backdrop = layout["windows"]
    assert shell == {"id": "00200000", "box": [40, 30, 300, 150], "min": [80, 40], "max": [640, 256],
                     "drag": [40, 30, 260, 11], "size": [322, 164, 18, 16], "other": [[40, 30, 18, 11]]}
    assert backdrop["drag"] is None and backdrop["size"] is None
    # an older amigentd's window lines, without the limits, give nothing to drag
    assert window_layout([["W", "00200000", "1", "2", "3", "4", "", "T", "0"]])["windows"] == []


def test_window_box_on_the_wire():
    s = screen()
    sent = []

    class Sock:
        def settimeout(self, t):
            pass

        def send(self, data):
            sent.append(bytes(data))
            return len(data)

    s._sock = Sock()
    pipe = ad.Pipeline(s)
    pipe.window_box(0x00200000, -5, 12, size=False)
    pipe.window_box(0x00200000, 30, -2, size=True)
    pipe._write()
    assert sent[0] == (struct.pack(">BBHHHH", 59, 2, 0x0020, 0x0000, (-5) & 0xFFFF, 12) +
                       struct.pack(">BBHHHH", 59, 3, 0x0020, 0x0000, 30, (-2) & 0xFFFF))
