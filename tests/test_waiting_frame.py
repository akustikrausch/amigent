"""The live picture asks sooner: waiting frames (protocol 8) and the pace of a fast line."""

import sys
import threading
import time

import pytest
from PIL import Image

import fakeamiga
import slowlink
from amigent import amigentd as ad
from amigent import screenfeed as sf
from amigent.amigentd import Amigentd, Pipeline
from amigent.screenfeed import Feed, InputQueue, Planner
from slowlink import FakeAmiga, SlowLink, mark_rgb


def until(test, seconds=5.0):
    start = time.monotonic()
    while not test():
        assert time.monotonic() - start < seconds
        time.sleep(0.005)
    return time.monotonic() - start


class Desk:
    """A feed at work on a pretend Amiga, as the viewer runs it."""

    def __init__(self, port, colour="full"):
        self.screen = Amigentd("127.0.0.1", port, timeout=5, key="")
        self.screen.colour = colour
        self.lock = threading.Lock()
        self.inputs = InputQueue()
        self.watching = True
        self.seen = []  # (when, tiles) as a page gets them
        self.screen.listeners.append(self._heard)
        self.feed = Feed(self.screen, lambda: self.lock, self.inputs, watching=lambda: self.watching,
                         alive=lambda: True)
        threading.Thread(target=self.feed.run, daemon=True).start()

    def _heard(self, kind, payload):
        if kind != "size":
            self.seen.append((time.monotonic(), {t[:2] for t in payload}))

    def ready(self):
        until(lambda: self.screen.width and not self.screen.missing_tiles(), 10)
        return self

    def send(self, **op):
        self.inputs.put(op)
        self.feed.ring()

    def pixel(self, x, y):
        with self.lock:
            return tuple(self.screen.pixels(x, y, 1, 1)) if self.screen.has_picture() else None


@pytest.fixture
def desks():
    """Feeds that fall asleep with the test."""
    made = []

    def make(*args, **kw):
        made.append(Desk(*args, **kw))
        return made[-1]
    yield make
    for desk in made:
        desk.watching = False


@pytest.fixture
def card():
    """A graphics card on a fast CPU behind a LAN, by protocol."""
    made = []

    def make(protocol, size=(1366, 768)):
        amiga = FakeAmiga(*size, profile="card", planar="rtg", protocol=protocol, sndbuf=1 << 16)
        link = SlowLink(amiga.port, 1_500_000, 0.005, buffer=1 << 16)
        made.extend((amiga, link))
        return amiga, link.port
    yield make
    for thing in made:
        thing.close()


# They measure how soon something comes, against an Amiga and a line played in this very
# process. The shared macOS and Windows machines of the CI play a fast line at a slow one's pace.
pace = pytest.mark.skipif(sys.platform != "linux", reason="measures pace, only on Linux")


# ---- the wire


def connected(protocol=8, **kw):
    amiga = FakeAmiga(256, 128, profile="fast", protocol=protocol, **kw)
    screen = Amigentd("127.0.0.1", amiga.port, timeout=5, key="")
    screen.connect()
    screen.poll()
    return amiga, screen


def drain(pipe, seconds=3.0):
    end = time.monotonic() + seconds
    while pipe.busy():
        assert time.monotonic() < end
        pipe.pump(0.2)


@pace
def test_a_waiting_frame_comes_with_the_change():
    amiga, screen = connected()
    pipe = Pipeline(screen)
    done = []
    pipe.frame(0, 0, 256, 128, wait=True, on_done=lambda count, *r: done.append(count))
    assert pipe.frames == pipe.waits == 1
    for _ in range(6):
        pipe.pump(0.05)
    assert not done  # nothing changed: no answer
    amiga.paint(70, 70, 5, 5, 9)
    drain(pipe, 0.5)
    assert done == [1] and pipe.waits == pipe.frames == 0
    pipe.close()
    amiga.close()


def test_a_quiet_waiting_frame_ends_after_a_second_and_input_ends_it_at_once():
    amiga, screen = connected()
    pipe = Pipeline(screen)
    order = []
    start = time.monotonic()
    pipe.frame(0, 0, 256, 128, wait=True, on_done=lambda count, *r: order.append(count))
    drain(pipe)
    assert 0.8 < time.monotonic() - start < 1.5 and order == [0]
    start = time.monotonic()
    pipe.frame(0, 0, 256, 128, wait=True, on_done=lambda count, *r: order.append("frame"))
    pipe.command(3, 0, 5, 5, on_reply=lambda ok, took: order.append("move"))
    drain(pipe)
    assert time.monotonic() - start < 0.3 and order[1:] == ["frame", "move"]  # answers as asked
    pipe.close()
    amiga.close()


def test_only_one_waiting_frame_and_none_below_protocol_8():
    amiga, screen = connected()
    pipe = Pipeline(screen)
    pipe.frame(0, 0, 256, 128, wait=True)
    with pytest.raises(AssertionError):
        pipe.frame(0, 0, 64, 64, wait=True)
    amiga.close()
    amiga, screen = connected(protocol=7)
    assert not screen.can_wait()
    with pytest.raises(AssertionError):
        Pipeline(screen).frame(0, 0, 64, 64, wait=True)
    amiga.close()


# ---- the feed with them


@pace
@pytest.mark.parametrize("kind", ["yes", "rtg"])
def test_an_idle_feed_keeps_one_waiting_and_shows_a_change_at_once(kind, desks):
    amiga = FakeAmiga(640, 256, profile="fast", planar=kind, protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    time.sleep(0.3)
    commands = amiga.commands
    time.sleep(2)
    assert amiga.commands - commands < 14  # quieter than sweeping
    took = []
    for i in range(6):
        amiga.paint(400, 100, 8, 8, 5 + i)
        want = tuple(mark_rgb(1 + i))
        took.append(until(lambda: desk.pixel(402, 102) == want, 2))
        time.sleep(0.11)
    assert sorted(took)[3] < 0.6  # the pretend amigentd looks four times a second when nobody works;
    # a busy CI machine needs its time as well
    assert amiga.most_waiting == 1
    amiga.close()


def test_the_lock_comes_free_for_others(desks):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    for _ in range(4):
        start = time.monotonic()
        while not desk.lock.acquire(blocking=False):  # knocking every 50 ms, as on Windows
            assert time.monotonic() - start < 2
            time.sleep(0.05)
        desk.lock.release()
        time.sleep(0.07)
    amiga.close()


def test_a_closed_page_ends_the_waiting(desks):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    desk.watching = False
    time.sleep(1.3)
    commands = amiga.commands
    time.sleep(0.7)
    assert amiga.commands == commands
    amiga.close()


def test_a_pause_stops_the_frames_and_its_end_brings_them_back(desks, monkeypatch):
    monkeypatch.setattr(sf, "PAUSE_LOOK", 0.2)
    amiga = fakeamiga.FakeAmiga()
    amiga.protocol = 8
    desk = desks(amiga.port).ready()
    until(lambda: len(amiga.waits) > 1)
    amiga.set_pause(30)
    until(lambda: desk.screen.paused_until > time.monotonic(), 1.5)
    time.sleep(0.2)
    frames = amiga.counts[2]
    desk.send(t="move", x=5, y=5)
    time.sleep(0.8)
    assert amiga.counts[2] == frames and amiga.counts[3] == 1
    amiga.set_pause(0)
    until(lambda: amiga.counts[2] > frames, 2)
    amiga.close()


def test_another_screen_in_front_starts_the_picture_over(desks):
    amiga = fakeamiga.FakeAmiga(Image.new("RGB", (640, 256), (255, 0, 0)))
    amiga.protocol = 8
    desk = desks(amiga.port).ready()
    until(lambda: len(amiga.waits) > 1)
    amiga.sent = {}
    amiga.picture = Image.new("RGB", (320, 200), (0, 0, 255))
    until(lambda: desk.screen.width == 320 and not desk.screen.missing_tiles(), 3)
    assert desk.pixel(300, 190) == (0, 0, 255)
    amiga.close()


def test_another_client_takes_the_screen_and_the_feed_comes_back(desks):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    other = Amigentd("127.0.0.1", amiga.port, timeout=5, key="")
    for left in range(4, -1, -1):  # the feed may take it back before the first answer
        try:
            other.connect()
            amiga.paint(400, 100, 8, 8, 9)
            other.poll()
            break
        except ad.AmigentdError:
            if not left:
                raise
    until(lambda: amiga.takeovers >= 3 and desk.pixel(402, 102) == tuple(mark_rgb(5)), 6)
    other.close()
    amiga.close()


def test_a_new_colour_choice_ends_the_wait(desks, monkeypatch):
    args = []
    real = Amigentd.frame_arg
    monkeypatch.setattr(Amigentd, "frame_arg", lambda *a, **k: args.append(real(*a, **k)) or args[-1])
    amiga = FakeAmiga(640, 256, profile="fast", planar="rtg", protocol=8)
    desk = desks(amiga.port, colour="fast").ready()
    until(lambda: amiga.waits > 1)
    assert not args[-1] & ad.FRAME_FULL_COLOUR
    desk.screen.colour = "full"
    desk.feed.ring()
    until(lambda: args[-1] & ad.FRAME_FULL_COLOUR, 0.3)
    amiga.close()


def test_an_older_amigentd_is_never_asked_to_wait(desks, monkeypatch):
    asked = []
    real = Pipeline.frame
    monkeypatch.setattr(Pipeline, "frame",
                        lambda self, *a, **k: asked.append(k.get("wait")) or real(self, *a, **k))
    amiga = FakeAmiga(640, 256, profile="fast", protocol=7)
    desk = desks(amiga.port).ready()
    desk.send(t="char", c="a")
    time.sleep(1)
    assert amiga.waits == 0 and not any(asked)
    amiga.close()


@pace
def test_over_a_thin_line_a_wait_covers_little_while_someone_works(desks, monkeypatch):
    waits = []
    real = Pipeline.frame

    def frame(self, x, y, w, h, *a, **k):
        if k.get("wait"):
            waits.append((w, h))
        return real(self, x, y, w, h, *a, **k)

    monkeypatch.setattr(Pipeline, "frame", frame)
    amiga = FakeAmiga(640, 512, protocol=8)
    link = SlowLink(amiga.port, 15_000, 0.05)
    desk = desks(link.port).ready()
    until(lambda: (640, 512) in waits, 5)  # nobody works: the whole screen
    assert not desk.feed.planner.quick
    desk.send(t="move", x=300, y=200)
    time.sleep(0.3)
    waits.clear()
    for _ in range(5):
        desk.send(t="char", c="a")
        time.sleep(0.25)
    assert waits and all(w * h <= 9 * 64 * 64 for w, h in waits)
    assert amiga.most_waiting == 1
    until(lambda: (640, 512) in waits, 6)  # and the whole screen again afterwards
    amiga.close()
    link.close()


# ---- a fast line, with and without them


@pace
@pytest.mark.parametrize("protocol", [7, 8])
def test_a_window_away_from_the_pointer_shows_up_whole(protocol, card, desks):
    amiga, port = card(protocol)
    desk = desks(port).ready()
    assert desk.feed.planner.quick
    took, parts = [], []
    for i in range(5):
        desk.send(t="move", x=30 + i, y=700)
        time.sleep(0.7)
        x, y = 448 + 64 * i, 64
        wanted = {(tx, ty) for tx in range(x, x + 384, 64) for ty in range(y, y + 256, 64)}
        seen = len(desk.seen)
        amiga.window = (x, y, 384, 256, 5 + i, 0.0)
        start = time.monotonic()
        desk.send(t="buttons", mask=1)
        desk.send(t="buttons", mask=0)
        until(lambda: wanted <= set().union(*(tiles for _, tiles in desk.seen[seen:])), 3)
        first = next(at for at, tiles in desk.seen[seen:] if tiles & wanted)
        took.append(time.monotonic() - start)
        parts.append(time.monotonic() - first)
    assert sorted(took)[2] < 0.45  # the old pace: half a second and the look itself
    assert sorted(parts)[2] < 0.08
    assert amiga.most_waiting == (protocol == 8)


@pace
@pytest.mark.parametrize("protocol", [7, 8])
def test_an_animation_goes_on_while_the_pointer_moves(protocol, card, desks):
    amiga, port = card(protocol)
    desk = desks(port).ready()
    amiga.busy, amiga.busy_every = (1024, 64, 256, 128), 0.04
    end = time.monotonic() + 1
    i = 0

    def wiggle(until_then):
        nonlocal i
        while time.monotonic() < until_then:
            i += 1
            desk.send(t="move", x=60 + i % 30, y=700)
            time.sleep(0.008)

    wiggle(end)
    start = time.monotonic()
    wiggle(start + 2)
    shown = {int((at - start) * 30) for at, tiles in desk.seen if at >= start and (1024, 64) in tiles}
    assert len(shown) / 2 > (8 if protocol == 7 else 6)  # changes a second; it was one or two


def test_a_click_does_not_wait_behind_a_move():
    feed = Feed(None, lambda: None, InputQueue())
    feed.pipe = type("P", (), {"moves": 1})()
    feed.inputs.put({"t": "move", "x": 1, "y": 1})
    assert feed._hold_moves(0.0)
    feed.inputs.put({"t": "buttons", "mask": 1})
    assert not feed._hold_moves(0.0)


def test_a_line_cut_in_a_frame_starts_the_picture_over():
    amiga = FakeAmiga(640, 256, profile="fast")
    screen = Amigentd("127.0.0.1", amiga.port, timeout=5, key="")
    lock = threading.Lock()
    feed = Feed(screen, lambda: lock, InputQueue())
    screen.connect()
    screen.poll()
    feed.next_sweep = 0.0
    real = Pipeline.pump

    def pump(self, *a):
        if self.frames:
            raise OSError("cut")
        real(self, *a)

    Pipeline.pump = pump
    try:
        with pytest.raises(OSError):
            feed._burst()
    finally:
        Pipeline.pump = real
    feed._broken()
    assert not screen.has_picture()  # amigentd may count tiles as ours that never got here
    amiga.close()


# ---- what the pace is made of


def test_a_planner_learns_a_fast_line_from_small_frames():
    p = Planner()
    assert not p.quick
    for i in range(20):  # 6 KB each, 10 ms apart: no single one tells anything
        p.note_rate(6000, 0.001, 6)
        p.note_service(6000, 0.010, 6, 6, 0.010, i)
    assert p.quick and 400_000 < p.rate < 700_000
    p.slow_bus = True
    assert not p.quick


def test_near_empty_tiles_do_not_make_a_line_slow_nor_a_thin_one_fast():
    p = Planner()
    for i in range(30):  # a bare backdrop, as fast as the Amiga packs it
        p.note_service(600, 0.0084, 6, 6, 0.0084, i)
    assert p.quick and p.rate < sf.FAST_LINK  # worth a try, not a promise
    p.note_rate(10_000, 0.25, 100)
    assert p.quick  # 100 tiles of 100 bytes, 2.5 ms each: nothing said about the line
    for _ in range(3):
        p.note_rate(8000, 0.5, 8)  # full tiles at 16 KB/s do say something
    assert not p.quick
    thin = Planner()
    for i in range(50):
        thin.note_service(600, 0.04, 6, 6, 0.04, i)
    assert not thin.quick


def test_a_slow_amiga_keeps_the_gentle_pace():
    p = Planner()
    p.rate = 1_000_000.0
    p.last_input = 100.0
    assert p.quick
    for _ in range(20):
        p.note_service(12, 0.08, 40, 0, 0.08, 100.1)  # 2 ms a tile: a 68000
    assert not p.quick
    feed = Feed(None, lambda: None, InputQueue(), p)
    feed.screen = type("S", (), {"missing_tiles": lambda self: set()})()
    assert feed._pause(100.5, 0.08) == sf.SWEEP_ACTIVE
    p.look = 0.0004
    assert feed._pause(100.5, 0.08) < 0.05
    assert feed._pause(100.5, 60.0) == sf.SWEEP_ACTIVE  # never less often than before


def test_hot_boxes_follow_what_changes_and_stay_cheap():
    p = Planner()
    p.look = 0.0004
    tile = lambda x, y: (x, y, 64, 64, b"")  # noqa: E731
    p.note_input({"t": "move", "x": 0, "y": 0}, 9.9)
    p.note_tiles([tile(640, 64), tile(704, 64), tile(128, 640)], 10.0)
    assert sorted(p.hot(1920, 1080, 10.1)) == [(128, 640, 64, 64), (640, 64, 128, 64)]
    assert not p.news((640, 64), 10.1) and p.news((1280, 64), 10.1) and not p.news((64, 64), 10.1)
    assert p.hot(1920, 1080, 10.0 + sf.HOT_KEEP + 0.1) == []
    p.note_tiles([tile(x, y) for x in range(0, 1920, 64) for y in range(0, 1080, 64)], 20.0)
    assert p.hot(1920, 1080, 20.1) == []  # all of it: that is a sweep's work


# ---- the corners of "waiting for a change" in PROTOCOL.md


def test_a_palette_without_tiles_repaints_and_the_wait_goes_on(desks, monkeypatch):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    old = slowlink._LUT_R
    monkeypatch.setattr(slowlink, "_LUT_R", bytes(255 - v for v in old))
    desk.seen.clear()
    amiga.new_palette = True
    until(lambda: any((0, 0) in tiles for _, tiles in desk.seen), 1.5)  # the whole page again
    assert desk.pixel(600, 200)[0] == 255 - old[2] or desk.pixel(5, 5)[0] == 255 - old[2]
    waits = amiga.waits
    until(lambda: amiga.waits > waits, 1.5)
    assert desk.feed.empties == 0
    amiga.close()


def test_fast_empty_answers_are_not_asked_for_in_a_circle(desks):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    amiga._wait = lambda *a: []  # answers at once, and INFO knows no reason
    until(lambda: desk.feed.empties > 4, 4)
    amiga.commands = 0
    time.sleep(2)
    assert amiga.commands < 15
    amiga.close()


def test_planes_to_a_card_screen_that_tells_only_differences(desks):
    amiga = FakeAmiga(640, 256, profile="fast", protocol=8)
    desk = desks(amiga.port).ready()
    until(lambda: amiga.waits > 1)
    amiga._read(amiga._tiles(0, 0, 0, 0))
    amiga.ref = dict(amiga.cur)  # it thinks we still have that screen's picture
    amiga.planar = "rtg"
    until(lambda: desk.screen._frame is not None and not desk.screen.missing_tiles(), 4)
    amiga.paint(400, 100, 8, 8, 9)
    until(lambda: desk.pixel(402, 102) == tuple(mark_rgb(5)), 2)
    amiga.close()


def test_a_fast_line_asks_for_light_packing():
    s = Amigentd.__new__(Amigentd)
    s.planar, s.colour, s.protocol = True, "auto", 8
    s.policy = type("P", (), {"frame_level": lambda self: 2})()
    light = ad.FRAME_LIGHT
    assert s.frame_arg(False, light=True) & light == light
    assert s.frame_packed(s.frame_arg(False, light=True)) is None  # says nothing about deflate
    assert s.frame_arg(True, light=True) & light == 16  # a whole picture is worth packing
    s.protocol = 7  # both bits would mean deflate there
    assert s.frame_arg(False, light=True) & light == 0
