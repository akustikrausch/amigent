"""1.9.0: a chipset screen over a thin line waits for changes on the whole screen,
except while someone types or clicks and something moves by itself. Then that animation would
go out in every answer ahead of what the input changed (Astra's slow-profile finding:
key 410 -> 844 ms in the simulated 68000 at 15 KB/s); the sweeps leave it for later."""

import time

from amigent.screenfeed import ANIMATED_KEEP, Feed, InputQueue


class Screen:
    width, height = 640, 256
    paused_until = 0.0
    _frame = None

    def __init__(self):
        self._planes = object()  # a chipset screen, as planes

    def can_wait(self):
        return True

    def missing_tiles(self):
        return set()


def feed():
    f = Feed(Screen(), lock=None, inputs=InputQueue())
    f.planner.rate, f.planner.avg_tile = 15_000.0, 150.0  # a plipbox, small planar tiles
    f.planner.look = 1.0  # a 68000: never quick
    return f


def test_a_quiet_thin_line_waits_on_the_whole_screen():
    f = feed()
    assert not f.planner.quick
    assert f._wait_alone()


def test_an_animation_alone_still_waits_on_the_whole_screen():
    f = feed()
    f.planner.animated = {(512, 64): time.monotonic()}
    assert f._wait_alone()  # nobody works: the animation is all there is to show


def test_while_someone_types_or_clicks_an_animation_goes_to_the_sweeps():
    f = feed()
    now = time.monotonic()
    f.planner.animated = {(512, 64): now}
    f.planner.note_input({"t": "move", "x": 10, "y": 10}, now)
    assert f._wait_alone()  # a pointer that only moves: the animation goes on
    for op in ({"t": "char", "c": "a"}, {"t": "buttons", "mask": 1}):
        g = feed()
        g.planner.animated = {(512, 64): now}
        g.planner.note_input(op, now)
        assert not g._wait_alone(), op
    f.planner.animated = {(512, 64): now - ANIMATED_KEEP - 1}  # long still
    assert f._wait_alone()


def test_a_quick_line_keeps_its_whole_screen_wait():
    f = feed()
    f.planner.rate, f.planner.look = 1_500_000.0, 0.0001
    now = time.monotonic()
    f.planner.note_input({"t": "char", "c": "a"}, now)
    f.planner.animated = {(512, 64): now}
    assert f.planner.quick  # a LAN and an Amiga that looks fast
    assert f._wait_alone()
