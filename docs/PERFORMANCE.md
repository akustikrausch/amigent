# performance

Amigent is built for slow Amigas and slow wires. These are the numbers behind
that claim, how they were taken, and how to take them again.

## The Amiga side

Measured with `amigentd` on WinUAE with real CPU timing (`cpu_speed=real`),
Workbench 3.1 at 640×256 with 4 colours, before and after the planar frames:

| | 68000, 7 MHz | | 68020, 14 MHz | |
|---|---|---|---|---|
| | before | now | before | now |
| whole screen | 15.4 s | 0.64 s | 1.59 s | 0.11 s |
| unchanged screen | 13.1 s | 80 ms | 1.0–1.3 s | 10–19 ms |
| mouse move behind a whole frame | 15.9 s | 120 ms | 1.97 s | during the frame |
| CPU while the PC watches | machine full | under 10 % | machine full | 2.4 % |

What makes the difference:

- **Bitplanes as they are.** Chipset screens go out in the planes the Amiga
  keeps anyway, so a 68000 converts nothing. It notices changes by comparing the
  planes in chip RAM with a copy, 40 KB in about 54 ms; while it waits for a
  change, a fourth of the rows each time.
- **Packing that costs the Amiga little.** Each 64×64 tile is PackBits of the
  difference to the previous tile, to the same picture scrolled, or to the row
  above, whichever is small enough first (1.9.0). Where the CPU is fast and the line
  slow, the smallest of all is searched for instead.
- **Graphics-card screens** go out as tiles with their own palette of 2 to 16
  colours where that fits. Other tiles travel in full colour from 1.8.0 on, as
  three packed planes, or as 8-bit colour with *Economical*. With 8-bit colour
  a 1920×1080 Workbench drops from 128 KB to 88 KB, and over a plipbox from 9.6–13.1 s to 3.0–4.7 s.
- **Input between tiles.** Mouse moves, clicks and keys arriving while a frame
  is on its way are carried out at once, not after it.
- **No tiny packets.** The plipbox pays per packet, so frames are sent in large
  pieces.

End to end with the PC client, on the slowest machine we have: an A500+ with a
7 MHz 68000, Kickstart 2.04 and 1 MB of chip RAM, 640×256 Workbench:

| step | time |
|---|---|
| whole screen, the first time | 0.96 s |
| unchanged screen | 80–94 ms |
| mouse move and the area around the pointer | 39–56 ms |

### A slow Amiga at work

What watching costs the program that runs there, and how it feels: a 68000 at
7 MHz with a 640×256 Workbench in 4 colours and 4 MB of fast memory, emulated with
real CPU timing at the speed of the real clock, on a line that is faster than that of a
real one. Measured with `scripts/bench_slow.py`, 1.8.0 on both sides (medians of two
runs) against 1.9.0 on both sides (medians of three):

| | 1.8.0 | 1.9.0 |
|---|---|---|
| a text file runs through a window, pointer moving (2.7 s with nobody watching) | 45 s | 5.0 s |
| the same, pointer still | 21 s | 4.4 s |
| a command starts, pointer moving | 27 s | 1.5 s |
| a command starts, pointer still | 4.2 s | 1.5 s |
| picture changes a second while the text runs, pointer moving | 0.5 | 1.5 |
| a typed key shows, typical | 0.20 s | 0.10 s |
| first picture | 1.0 s | 0.6 s |

For one picture of a scrolling window, 19 tiles, the 68000 used to spend 90 ms on
finding the changes, 44 on fetching the tiles, 700 on packing and 39 on its books. Now
it is 28, 26, 100 and at most 32: the inner loops are in assembler and go through a tile a long
at a time, rows that did not change are skipped, scrolling is recognised, and nothing
is copied around before it is packed. `scripts/planar_bench.py` builds the program that
takes these times, from the functions as they are in amigentd.c. Pointer moves
no longer make amigentd look at the screen: the pointer is a sprite and changes nothing.

Every screen depth was checked pixel for pixel against the full-colour path:
16 and 256 colours, HAM6, HAM8 and Extra Halfbrite.

## Over the wire

Measured on a real A1200 (PiStorm, 1920×1080 RTG Workbench) over its plipbox:

| update | whole screen as raw pixels | Amigent |
|---|---|---|
| first picture | 6.2 MB, about 124 s | 69 KB, 1.9 s |
| one line typed in a Shell | 6.2 MB, about 124 s | 3.2 KB, 0.17 s |
| nothing changed | 6.2 MB, about 124 s | 12 bytes, 7 ms |

The raw figure is plain arithmetic: 1920 × 1080 × 3 bytes at 50 KB/s. Amigent's
were taken with 256 colours, which the remote desktop still offers as *Economical*;
full colour, the default from 1.8.0 on, takes more data where a tile has more than
16 colours.

## In a home network

Measured with `scripts/bench_live.py` on an accelerated A1200 (PiStorm with Emu68,
1920×1080 Workbench in 24 bit, WiFi, ping 7 to 90 ms), 1.8.0 on both sides against
1.9.0 on both sides, medians of four and of nine runs. The pointer moves all the time, as a
hand does, except while typing:

| | 1.8.0 | 1.9.0 |
|---|---|---|
| picture changes a second while a directory scrolls through a window | 1.2 | 9.5 |
| longest time without a change meanwhile | 1.4 s | 0.4 s |
| a new window is complete, from the command that opens it | 1.1 s | 0.5 s |
| a typed key shows, typical | 37 ms | 54 ms |
| the same, slowest of 20 keys | 365 ms | 141 ms |
| keys of 20 that showed before the next one was typed | 15 | 20 |
| that directory listing takes (3.0 s with nobody watching) | 4.7 s | 5.2 s |

The single runs of the first row lay between 1.0 and 1.5, and between 6.4 and 16.
The typical time counts only the keys that showed before the next one; with 1.8.0 five
of 20 did not.
Watching still costs the program on the Amiga time, a little more than before.

What changed:

- **One request stays open.** amigentd answers it when the picture changes
  (PROTOCOL.md, waiting for a change). Before, the PC asked for the whole screen
  at most every half second while someone worked.
- **A copy in the card's own format.** amigentd compares the graphics card's
  memory with it and converts only the tiles that changed: a look at the whole
  screen took 145 ms and takes 36 ms, the network included.
- **Light packing on a fast line.** Finding the smallest form of a tile took
  longer than sending a larger one.
- **The page draws regions, not tiles.** In the browser a full 1920×1080
  repaint went from 309 to 41 ms.

Graphics card screens of 256 colours or less and AmigaOS 4 are read as before
and gain from the open request only; for chipset screens see
[A slow Amiga at work](#a-slow-amiga-at-work). An Amiga still on amigentd 1.8.0 is asked more
often by a 1.9.0 PC over a fast line; that was measured against a simulated Amiga only.
Over a slow line the pace is mostly as it was. In one simulated case it got worse: a
graphics card screen over 15 KB/s with 100 ms delay, where a key typed while something
scrolls showed after 2.0 s instead of 1.3 s.

![Before 1.9.0 the PC asked for the whole screen every half second, so a change waited for the next question; from 1.9.0 one question stays open and the Amiga answers when something changes](screenshots/how-it-waits.svg)

### Measured again, in turns

On 21 December, the same A1200 and screen, each version with its own PC side, three
runs each in turns (medians):

| | 1.8.0 | 1.9.0 |
|---|---|---|
| picture changes a second while text scrolls | 1.3 | 10.9 |
| longest time the picture stands still | 1.38 s | 0.40 s |
| a new window is complete | 0.73 s | 0.53 s |
| typed keys that showed, of 20 | 15 | 20 |
| slowest key to show | 0.42 s | 0.11 s |
| the scrolling text itself, while watched | 4.7 s | 5.5 s |

## Programs that paint off-screen

amigentd notes the text programs draw. For a program that paints many labels into an
off-screen bitmap and copies it to its window, 1.8.0 looked through all of them at
every call (#93); 1.9.0 keeps them by bands of 16 rows. One repaint of
`tests/native/amiga/paint-test`, medians of steady repaints:

| | 1.8.0 | 1.9.0 | without screen text |
|---|---|---|---|
| A1200 with a PiStorm (Emu68), 768 labels | 450 ms | 300 ms | 250 ms |
| emulated A1200, 68020 at 14 MHz, 80 labels | 480–520 ms | 320–400 ms | 160–200 ms |

The report named 35–40 s for one repaint of Amigram on a 14 MHz 68020. This test
program did not show that, and Amigram itself and a real 14 MHz A1200 are not yet measured.

## A ZZ9000

A ZZ9000 keeps its screen in the card's memory, so reading it crosses the
Zorro bus, changed or not. Its ARM has an encoder that compares the screen with
the picture it told amigentd last and answers with the changed tiles only, so
amigentd reads through that (see PROTOCOL.md, frame). Measured on a Zorro III
Amiga with a 68060 and the ZZ9000, 1280×720 Workbench in 32 bit with a backdrop
picture and a meter that changes two or three tiles a second, a link of about
1.7 MB/s, medians of 5 to 10 looks:

| look | read over Zorro | through the card |
|---|---|---|
| a few tiles changed | 0.73 s | 55 ms |
| a Shell full of new text, about 50 tiles | 1.39 s | 0.48 s |
| the whole picture again | 1.97 s | 0.87 s |
| connect and first picture | 2.0 s | 1.0 s |
| the same, first time after amigentd starts | 2.0 s | 2.3–2.5 s |
| another screen of the same size comes to the front | 2.2–2.5 s | 1.7–2.8 s |

The first time, and after a switch to another screen, the card has to send all
of its picture; the more there is on the screen, the longer that takes, so a
switch to the Workbench with its backdrop is 0.3 s slower than reading over
Zorro and one to a plain screen 0.5 s faster. A whole picture is now mostly
amigentd packing tiles for the wire (0.6 of the 0.87 s); that part is the same
with any graphics card. While a viewer looks five times a second, amigentd
takes about 13 % of the 68060.

## The remote desktop

Measured with `scripts/bench_viewer.py`, a fake `amigentd` behind a simulated
link (rate, latency, small buffers like a plipbox), old PC side against new:

| link | first tile | whole picture | key on a busy screen | click |
|---|---|---|---|---|
| 50 KB/s, 20 ms | 2.56 → 0.26 s | 2.56 → 0.80 s | 1101 → 57 ms | 1797 → 66 ms |
| 15 KB/s, 100 ms | 8.13 → 1.05 s | 8.13 → 2.44 s | 3009 → 543 ms | 5756 → 267 ms |
| 68000, 15 KB/s, 100 ms | 6.73 → 1.12 s | 6.73 → 2.15 s | 3242 → 334 ms | 6607 → 298 ms |

While idle the viewer asks about once a second and costs the Amiga 4–8 % of
its time instead of up to 76 %. Mouse moves never queue up, and held keys drop
repeats instead of piling them up behind a slow link.

## The AI agent

Measured with `scripts/bench_mcp.py` on the same simulated links:

| task | 50 KB/s, 20 ms | 15 KB/s, 100 ms |
|---|---|---|
| copy a folder of 200 files (500 KB) | 19.1 → 10.4 s | 76.7 → 34.7 s |
| the same folder again | 19.6 → 2.9 s | 79.0 → 3.9 s |
| recursive listing | 0.73 → 0.31 s | 3.0 → 1.13 s |
| `wait_change` with a 3 s limit | 5.0 → 3.0 s | 16.4 → 3.0 s |

A 1920×1080 screenshot for the model shrank from 557 KB to 58 KB at the same
detail, and asking again for an unchanged screen returns a short note instead
of a picture. On the real A1200, 100 files (236 KB) go up in 5.3 s, and again
in 0.7 s because unchanged files stay where they are.

## Measure it yourself

```bash
python scripts/bench_viewer.py
```

```bash
python scripts/bench_mcp.py
```

```bash
python scripts/bench_live.py <name or address>
```

```bash
python scripts/bench_slow.py <name or address>
```

The first two run offline against the simulated link and print a table; `--save` and
`--compare` keep a run for a before/after. The third measures the remote desktop on a real
Amiga, the fourth what it costs a slow one; nobody should use that Amiga meanwhile. Against a real Amiga,
`amigent-doctor` reports the link speed and the time for a whole and an
unchanged screen.
