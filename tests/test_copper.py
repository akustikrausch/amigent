"""Rebuilding a program's display from its copper list (amiga_screenshot copper=)."""

import struct

import pytest

from amigent import copper


def _memory(blocks):
    """A chip RAM stand-in: {address: bytes}; everything else reads 0."""
    ram = bytearray(copper.CHIP_END)
    for at, data in blocks.items():
        ram[at:at + len(data)] = data

    def peek_many(spans):
        return [bytes(ram[a:a + n]) for a, n in spans]
    return peek_many


def _list(*pairs):
    return b"".join(struct.pack(">HH", a, b) for a, b in pairs) + b"\xff\xff\xff\xfe"


LORES_2 = 0x2200  # two planes, colour on


def _display(planes_at=(0x20000, 0x21000), extra=()):
    return _list((0x8E, 0x2C81), (0x90, 0x2CC1),  # 320 wide, lines $2C..$12B
                 (0x92, 0x38), (0x94, 0xD0),       # 20 words a line
                 (0x108, 0), (0x10A, 0),
                 (0xE0, planes_at[0] >> 16), (0xE2, planes_at[0] & 0xFFFF),
                 (0xE4, planes_at[1] >> 16), (0xE6, planes_at[1] & 0xFFFF),
                 (0x180, 0x000), (0x182, 0xF00), (0x184, 0x0F0), (0x186, 0x00F),
                 (0x100, LORES_2), *extra)


def test_a_list_is_found_among_data_and_played_through():
    lst = _display()
    block = b"\xff\xff\xff\xff" * 4 + lst + b"\x12\x34" * 8
    found = copper.find_lists(block, 0x30000)
    assert [f.start for f in found] == [0x30000 + 16]
    plane0 = bytes([0x80] + [0] * 39) * 256   # pixel 0 of every line: colour 1
    plane1 = bytes([0x40] + [0] * 39) * 256   # pixel 1: colour 2
    chip = copper.Chip(_memory({0x30000: block, 0x20000: plane0, 0x21000 + 0: plane1}))
    w, h, rgb = copper.render(copper.best_list([(0x30000, len(block))], chip), chip)
    assert (w, h) == (320, 256)
    assert rgb[0:3] == b"\xff\x00\x00" and rgb[3:6] == b"\x00\xff\x00" and rgb[6:9] == b"\x00\x00\x00"


def test_colour_changes_and_new_plane_pointers_take_effect_on_their_line():
    # at line $40 colour 1 turns blue, at $50 plane 1 points at an all-ones block
    lst = _display(extra=((0x4007, 0xFFFE), (0x182, 0x00F), (0x5007, 0xFFFE), (0xE0, 0x0002), (0xE2, 0x4000)))
    plane0 = bytes([0x80] + [0] * 39) * 256
    chip = copper.Chip(_memory({0x30000: lst, 0x20000: plane0, 0x24000: b"\xff" * 40 * 256}))
    w, h, rgb = copper.render(0x30000, chip)
    pixel = lambda x, y: rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]
    assert pixel(0, 0x3F - 0x2C) == b"\xff\x00\x00"
    assert pixel(0, 0x40 - 0x2C) == b"\x00\x00\xff"
    assert pixel(5, 0x50 - 0x2C) == b"\x00\x00\xff"  # plane 0 all ones from there: colour 1


def test_copjmp_follows_the_second_list():
    second = _list((0x182, 0xFF0))
    first = _display(extra=((0x84, 0x0003), (0x86, 0x1000), (0x8A, 0)))[:-4]
    chip = copper.Chip(_memory({0x30000: first, 0x31000: second, 0x20000: bytes([0x80] + [0] * 39) * 256}))
    w, h, rgb = copper.render(0x30000, chip)
    assert rgb[0:3] == b"\xff\xff\x00"


def test_a_list_without_planes_is_refused():
    chip = copper.Chip(_memory({0x30000: _list((0x180, 0xF00))}))
    with pytest.raises(copper.CopperError):
        copper.best_list([(0x30000, 8)], chip)


def test_a_hardware_move_asks_for_the_port_counters_and_stays_in_range():
    from amigent import amigentd

    link = amigentd.Amigentd.__new__(amigentd.Amigentd)
    sent = []
    link._need = lambda n: None
    link._ok = lambda *a: sent.append(a)
    link.protocol = 7
    link.move_relative(100, -40, hardware=True)
    link.move_relative(3, 4)
    assert sent == [(amigentd.CMD_MOVE_REL, amigentd.HARDWARE_MOVE, 100, (-40) & 0xFFFF),
                    (amigentd.CMD_MOVE_REL, 0, 3, 4)]
    with pytest.raises(amigentd.AmigentdError):
        link.move_relative(amigentd.HARDWARE_MOVE_MAX + 1, 0, hardware=True)
    link.protocol = 6
    with pytest.raises(amigentd.AmigentdError, match="1.8.0"):
        link.move_relative(10, 0, hardware=True)
