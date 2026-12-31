# amigentd protocol

TCP port 6801. The client sends commands, the service answers each one once.
All numbers are big endian. One connection shows the screen and takes mouse and
keyboard; up to four more run commands and move files, see
[command channels](#command-channels).

## starting

    amigentd [PORT <n>] [SETUP] [KEY <file>] [QUIET] [TLSONLY] [NOTEXT] [NODEBUG]
             [FILEWAIT <s>] [FLIGHT <s>] [FLIGHTFILE <file>] [FLIGHTSAVE <min>]
             [HANDSKEY <keys>] [PRESENCE <s>] [CX_PRIORITY <n>]
    amigentd FOLLOW <pipe> TO <file>         (job helper, see below)
    amigentd EMU68JIT <reg:value:mask,...>   (JIT settings, see emu68)

Running, it answers on the ARexx port `AMIGENT`, see [arexx](#arexx).

`PORT` picks another port, handy for running a second copy next to the first.
`SETUP` switches on PUT and RUN, see below. `KEY` names the key file, default
`S:amigent.key`, see [key](#key). `QUIET` keeps it from saying anything, errors
included. `TLSONLY` closes the plain port to other machines whether or not the TLS
port opened, see [TLS](#tls). `NOTEXT` and `NODEBUG` leave out recording the text
programs draw and their debug output, see [hooks](#hooks). From 1.7.0 `FILEWAIT`
sets the seconds a DOS call of a file command may take (default 20, `0` no limit, see
[file time limit](#file-time-limit)); `FLIGHT` the seconds between flight recorder
snapshots (default 10, `0` off), `FLIGHTFILE` where its copy goes (default
`T:amigent-flight`) and `FLIGHTSAVE` every how many minutes (default 5, `0` only after
something odd), see [flight](#flight). From 1.8.0 `HANDSKEY` is the hotkey that keeps
every AI agent's hands off and lets them go on again (a Commodities key description,
default `ctrl alt h`, `NONE` for none), `PRESENCE` the seconds the agents wait after
the person at the Amiga last used its mouse or keyboard (default 3, `0` off), and
`CX_PRIORITY` amigentd's priority among the commodities; see [turns](#turns). The service
runs at priority 2, waits at boot until `bsdsocket.library` is there, and quits on Ctrl-C
or when it is removed in Exchange.

Started from Workbench, the same come from the icon's tool types: `PORT=<n>`,
`SETUP`, `KEY=<file>`, `QUIET`, `TLSONLY`, `NOTEXT`, `NODEBUG`, `FILEWAIT=<s>`, `FLIGHT=<s>`,
`FLIGHTFILE=<file>`, `FLIGHTSAVE=<min>`, `HANDSKEY=<keys>`, `PRESENCE=<s>`, `CX_PRIORITY=<n>`. Tool types in brackets, like `(SETUP)`, are
off. When it can't start (no OS 2.04, port taken, out of memory) it says so in a
requester, unless `QUIET` is set. A port that is taken is tried for a minute
first, as at boot.

What it needs: a 68020 or better for `bin/amigentd`, any 68000 for
`bin/amigentd.000` (built with `build-amigentd CPU 68000 TO amigentd.000`; no
68020 instructions, no word or long access at odd addresses), and for a Vampire
`bin/amigentd.080`, built by vbcc for the 68080 (`CPU 68080`; `bin/amigentd` runs
there as well), for AmigaOS 4 `bin/amigentd.os4`, a native PowerPC build
(`Makefile.os4`; SYSINFO says `arch=ppc`, and `text`, `debug`, `trace` and `hwbuttons` are 0), OS 2.04 or newer, and a TCP stack with
`bsdsocket.library` 4. Graphics cards are optional: chipset screens are read
through `graphics.library`, `cybergraphics.library` is only used when it is there. AmiSSL 5 is
only needed for [TLS](#tls).

On Kickstart 2.04 (V37) everything works that doesn't need a graphics card or
AmiSSL: key, command channels, files, EXEC, ARexx, input, SCREENS, UITREE,
MENUS and [planar](#planar) frames, which are the way to go there. Colours come
with 4 bits a gun, as the chipset has them. The classic frame, format 2 and
FRAME_RGB read pixels by hand there and want memory: the classic picture is
two bytes a pixel of the whole screen, FRAME_RGB three bytes a pixel of its
region. When that isn't to be had, the classic frame answers with no tiles,
format 2 with width and height 0, FRAME_RGB with `0`×`0`. Measured on an A500+
(68000 at 7 MHz, Kickstart 37.175, Workbench 2.04, 1 MB chip, no fast memory,
640×256 with 4 colours): planar full frame 0.69 s, unchanged 0.17 s, a typed
line 424 bytes; FRAME_RGB 320×64 in 1.9 s; the classic frame did not fit with
two Shells open.

## connections

A new connection first gets the hello. It may send AUTH, and then decides what it
is with its next command:

- CHANNEL (20) makes it a [command channel](#command-channels).
- Any other command makes it the screen client. There is one screen client at a
  time, and the newcomer always wins: the old one is reset at once, even in the
  middle of a frame, and whatever was still queued for it is thrown away. Mouse
  buttons still held by the old client are let go. The command that decided it
  is then carried out as usual.

So a connection that only sends its key, or asks for a command channel, leaves
the screen client alone. Up to four connections can wait undecided; a fifth
pushes out the one waiting longest. One that stays undecided for 120 seconds is
dropped, and so is a key that takes longer than 5 seconds to arrive.

A screen client that sends nothing for 120 seconds is dropped. A single send or
receive that stalls for 30 seconds drops it too.

New connections are accepted and greeted while a frame is still going out, so a
busy screen client doesn't hold them up. On a slow link they still share the line
with it: the hello waits behind the frame data already queued.

## hello

Service to client, 8 bytes: `AMGT`, `u16 version`, `u16 flags`. The version is
the protocol version, currently `8`. Flags, added up: `1` when a key is required
(see [key](#key)), `2` when AmiSSL is open, so [TLS](#tls) works as soon as a
certificate is there, `4` when the plain port is closed to other machines
(`TLSONLY`): a plain connection from another machine is closed right after the
hello, use PORT+1. Over TLS the hello shows `4` as well, and the connection stays.

## key

If the key file exists and its first line is not empty, every connection has to
send AUTH before anything else, command channels included. The key is that first line, at most 64 bytes,
with trailing spaces and tabs cut. The file is read again for every new
connection, so a key that arrives by PUT during SETUP counts from the next
connection on.

AUTH (17) sends `x` = key length, then the key right after the command. The
reply is `0` on a match. A wrong key, or any other command before a successful
AUTH, gets `1`, and the connection is closed about one second later. The service
waits that second before it does anything else, so there is no faster way to
guess. The comparison takes the same time whatever matches.

Without a key file AUTH always answers `0` and nothing else changes, SETUP
included.

## command

Always 10 bytes: `u8 command`, `u8 arg`, `u16 x`, `u16 y`, `u16 w`, `u16 h`.

| nr | command | arg | fields | reply |
|---|---|---|---|---|
| 1 | INFO | | | info |
| 2 | FRAME | 1 = everything, 2 = planar welcome, 4 = more methods, 8/16 = deflate (protocol 5), both = pack lightly (protocol 8), 32 = full colour, 64 = RGB332 tiles allowed (1.8.0), 128 = [wait](#waiting-for-a-change) for a change (protocol 8) | region | frame, or [planar](#planar) with 2 |
| 3 | MOVE | | x, y | ok |
| 4 | BUTTON | mask: 1 left, 2 right, 4 middle; 8 through the port's pins (1.8.0) | | ok |
| 5 | RAWKEY | 1 = press | x = rawkey, y = qualifier | ok |
| 6 | PING | | | ok |
| 7 | CHAR | | x = Latin-1 char, y = extra qualifier | ok |
| 8 | PUT | | x = path length, w/h = size high/low | ok |
| 9 | RUN | | x = command length | return code |
| 10 | SETUP_END | | | ok |
| 11 | SCREENS | | | screens |
| 12 | SCREEN_FRONT | 1 = aim FRAME_RGB only (1.5.0) | x = handle high word, y = handle low word | ok |
| 13 | FRAME_RGB | 1 = packed | region | rgb |
| 14 | MOVE_REL | | x = dx, y = dy, signed | ok |
| 15 | UITREE | 1 screen line only, 2 no gadgets, 6 windows with limits and system gadgets (1.8.0) | | text |
| 16 | MENUS | | | text |
| 17 | AUTH | | x = key length | ok |
| 18 | CLIENT | | x = id high word, y = id low word | ok |
| 19 | PAUSE | | x = seconds, 0 ends the pause | ok |
| 20 | CHANNEL | | | ok |
| 21-36 | | | | see [command channels](#command-channels) |
| 58 | HANDS | see [turns](#turns) | as on a channel | text (no status byte) |
| 59 | WINDOW_BOX | 1 = size instead of move, 2 = a person did it | x/y = window address high/low, w = dx, h = dy, signed | ok, see [windows](#windows) (1.8.0) |

ok is a single byte, `0` for success and `1` for failure. Unknown commands get a
`1` as well. From protocol 7, `3` means "not your turn": see [turns](#turns). PUT sends the path and then the data right after the command, RUN
sends the command line. Both work only in `SETUP` mode.

## info

`u16 width`, `u16 height`, `u16 tile size`, `u16 paused`. Size of the front
screen, tile size `64`, and from protocol 4 the seconds the screen pause still
runs, rounded up; `0` without a pause. Before protocol 4 that field was always
`0`.

## pause

PAUSE (19, protocol 4) stops all screen reading for `x` seconds, at most 65535:
until then every FRAME and FRAME_RGB is answered as if its region lay off the
screen, so it carries no tiles, and nothing reads the screen in the background
either. A test or benchmark on the Amiga then has the CPU and the chip bus to
itself. Mouse, keys, SCREENS, UITREE, MENUS and the command channels go on as
usual. A new PAUSE replaces the running one, `x` = 0 ends it. The pause belongs
to the Amiga, not to a connection: it holds for every client and outlives the
one that set it. It works on a command channel too, and through ARexx (PAUSE,
RESUME). INFO, SYSINFO (`screen_paused`) and the ARexx STATUS (`paused`) tell
the seconds left. After the pause the next frame sends what changed meanwhile.

## frame

`u32 tile count`, then for each changed tile:
`u16 x`, `u16 y`, `u16 w`, `u16 h`, `u32 bytes`, data.

Data is RGB332, row by row, as pairs of `u8 length-1`, `u8 colour`. If packing
doesn't help, `bytes` equals `w*h` and the data is raw.

The service remembers the last frame while it has a screen client, and across a
takeover, so a client that reconnects before its old link is gone doesn't pay a
full transfer. When the screen client goes away and no newcomer takes its place
(it closes, breaks off or is dropped as idle), the service frees the picture to
give the memory back: the next frame sends every tile and CLIENT answers `1`. A
client without a picture asks with arg 1.

That only works while one client gets all the frames. CLIENT tells which one is
asking: right after connecting, a client sends an id it picked at random, the
same for as long as it keeps its picture. The reply is `0` if the frames since
its last one all went to it, so its picture matches and arg 0 is safe, and `1`
otherwise: then it throws its picture away and asks with arg 1. A connection
that never sends CLIENT can't own the picture; anyone who gets changes after it
hears `1`.

The fine print:

- Tiles sit on a fixed 64 pixel grid starting at 0,0. A frame holds every tile
  that touches the region. Tiles at the right and bottom edge are smaller when
  the screen size isn't a multiple of 64.
- `w` or `h` of `0` reach to the edge of the screen. The region is clipped to the
  screen; a region off screen gives zero tiles.
- Colour byte layout: red in bits 0-2, green in bits 3-5, blue in bits 6-7.
- A run is at most 256 pixels and may carry on into the next row of the tile.
  Packed data is always shorter than `w*h`, so the length alone tells raw from
  packed.
- "Changed" means different from what the service last sent, compared in RGB332.
  A tile counts as sent once it is queued, whichever client got it.
- After each frame the service reads the same tiles again in the background, at
  priority -1, so only spare time goes into it. The next frame then just checks
  what changed, and a quiet screen answers in about one network round trip.
  Such an answer can show the screen up to half a second old. Fresh reads
  happen for arg 1, for tiles older than that, and for everything read less
  than a quarter of a second after the last MOVE, BUTTON, RAWKEY or CHAR, so a
  look right after a click shows what the click did.
- From protocol 8, a graphics card screen whose pixels are plain memory (15, 16,
  24 or 32 bit) is compared with a copy in the card's own format, and only the
  tiles that changed are converted. That takes the size of the screen in memory
  once more; without plenty free, and for screens of 256 colours, the screen is
  read as before. Such a look costs little, so there is no reading ahead then
  and no answer is older than a tenth of a second. `direct=1` in SYSINFO says
  the last look went this way.
- A new screen size (another screen in front) starts over: the next frame sends
  every tile.
- Screens on the chipset are read through their palette, HAM6 and HAM8
  included.
- On a ZZ9000 the screen the card shows (24 or 32 bit, or 8 bit through its
  palette; 15 and 16 bit screens are read the usual way) is not read over
  Zorro: the card's ARM compares it with the picture it told amigentd last
  (service `0x8200` of `zz9k.library`) and answers with the changed tiles only
  (16×16 pixels, 32×16 at 8 bit), which amigentd keeps in its own copy. Same
  rules as above, same frames on the wire; a read is one look at the whole
  screen, and a tile it did not change keeps its age. When the card starts over
  (a new screen size, another client of the encoder such as AmiNetXDuo's web
  console) the next look costs about a second; when that client keeps the
  encoder busy, amigentd reads the screen the usual way for 30 seconds before it
  tries again. `zz9000=1` in SYSINFO says the last look went this way.

## planar

From protocol `4` on, every daemon supports planar and format `2` replies.
Use INFO to get the screen size when connecting; do not send a FRAME to
negotiate the format. Protocol `3` shipped both with and without this support.

FRAME with arg bit `2` (so `2`, or `3` for everything) says the client can take
the bitplanes as they are. For a chipset screen with 1 to 8 planes that is what
it gets; for anything else (graphics card, more than 8 planes) the classic frame.
The reply starts with a format byte:

- `0`: a classic [frame](#frame) follows, exactly as for arg 0 or 1.
- `1`: planar. `u8 depth`, `u8 flags`, `u8 0`, `u16 width`, `u16 height`, then,
  with flag `2`, the palette: `u16 count`, `count` times `u8 r`, `u8 g`, `u8 b`.
  Then `u32 tile count`, and for each tile `u16 x`, `u16 y`, `u16 w`, `u16 h`,
  `u8 method`, `u32 bytes`, data.

Flags: `1` HAM (depth 6 or 8), `2` palette follows, `4` Extra Halfbrite (depth 6,
32 colours sent; pens 32-63 are the same colours at half brightness). The palette
comes with arg 1, on a new screen, and whenever it changed; keep it otherwise.

A tile unpacks to `depth` planes, plane 0 first; each plane is `h` rows of
`(w+7)/8` bytes, leftmost pixel in the top bit, pen bit `p` from plane `p`.
Methods:

- `0`: raw, those bytes as they are.
- `1`: PackBits. A byte `n` below 128 is followed by `n+1` literal bytes; above
  128 by one byte that repeats `257-n` times; 128 is never sent.
- `2`: PackBits of the XOR with the tile the client already has: unpack, then
  XOR into the old bytes. Only sent for tiles the client got before.

HAM pixels are worked out along the whole row from the left edge, starting from
colour 0, so a client keeps all planes and decodes rows across tile borders.

With arg bit `4` as well (`6`, or `7` for everything) the method byte is a set of
bits, and the service picks whatever comes out shortest for each tile:

- bits 0-1: `0` raw, `1` PackBits, `2` PackBits of an XOR with the old picture.
- `4`: row XOR. After unpacking, each row was XORed with the row above it in the
  same plane; undo it from the top: `row[y] ^= row[y-1]`, per plane.
- `8`: shifted (only with `2`). The data start with an `s16 dy`, then the PackBits.
  The XOR partner is not the tile's own old rows but the old picture `dy` rows
  further down, same columns: row `y` of the tile pairs with old row `y+dy`.
  Rows outside the screen count as zeros. That is a scrolled window.

The order to undo: unpack, undo the row XOR, then XOR with the partner. "Old
picture" always means the picture as it was before this frame, also for tiles
earlier in the same frame, so a client copies its planes when a frame starts and
takes the partners from that copy. Methods `0`, `1` and `2` mean exactly what
they meant without bit `4`.

With bit `4`, screens that aren't planar (graphics cards, more than 8 planes)
answer in format `2` instead of `0`:

- `2`: chunky. `u8 8`, `u8 0`, `u8 0`, `u16 width`, `u16 height`, `u32 tile
  count`, then tiles as in planar: `u16 x`, `u16 y`, `u16 w`, `u16 h`,
  `u8 method`, `u32 bytes`, data. A tile is `h` rows of `w` RGB332 bytes, the
  colour byte of the classic [frame](#frame). No palette.

The method bits are the same, a row being `w` bytes, plus:

- `16`: indexed, only with `0` or `1` in bits 0-1. The data start with `u8 k`
  (1 to 16) and `k` RGB332 colours; the rest is the tile as indices into them,
  `1` bit a pixel for up to 2 colours, `2` for up to 4, `4` for up to 16, the
  leftmost pixel in the top bits, each row starting on a new byte. Bits 0-1 and
  `4` apply to these index rows: unpack, undo the row XOR, then look up.

From protocol 5, arg bit `8` (fast) or `16` (thorough) with bit `4` lets the
service send a tile deflated when that comes out shorter: method bit `32`. The
data are then a raw deflate stream (RFC 1951) of exactly what the other method
bits describe; inflate it first, then go on as usual. Planar and chunky alike.
Worth it only when the Amiga packs much faster than the line carries; SYSINFO
tells how fast it packs.

From protocol 8, both bits together mean the opposite: the line is fast, pack
lightly. Nothing is deflated, and a tile of up to 16 colours comes as indices,
any other as it is, each with one PackBits pass; no search for the smallest, no
compare with the old tile. Planar tiles go the quick way whenever deflate is not
asked for: the difference to the old tile, to the old one moved, or row against
row, a long at a time, whichever is small enough first. A frame is larger then, but the Amiga is through with
it several times sooner.

Format `2` shares its picture with the classic frame (CLIENT and arg 1 work the
same way), and like that one reads ahead in the background. A desktop tile has
a handful of colours more often than not: the 640×256 Workbench above came to
5.7 instead of 11.4 KB. A 1920×1080 graphics card Workbench over plipbox took
87.6 KB and 3.0 to 4.7 s, against 127.8 KB and 9.6 to 13.1 s for the classic
frame, measured in turns.

The service looks for a scroll with one changed row of a tile the client
already has and checks that eight rows in a row agree; it looks up to 256 rows
either way. Measured on Workbench 3.1, 640×256 with 4 colours: a full frame with
two Shell windows went from 10.7 to 5.0 KB, a Shell that scrolled by one line
from 5.7 to 1.9 KB. Fresh text gains little, it is information after all.

What the planar path does differently, besides the format:

- No reading ahead: the service compares the planes in chip memory against what
  the client has, when asked, and sends what differs. A quiet screen costs one
  pass over the planes; between frames nothing runs at all.
- Skipping unchanged tiles and XOR need the client to hold the picture: the
  same connection, or the same CLIENT id. Anyone else gets everything, arg 1 or
  not. Classic and planar frames keep separate pictures.
- Tiles around the pointer come first, then the rest top to bottom.
- Sending starts once 8 KB are packed, while later tiles are still being packed.
  Not earlier: a slow link pays for every packet, and small sends make half
  empty ones.

Measured on a 68000 at 7 MHz (WinUAE, cycle exact, Workbench 3.1, 640×256 with
4 colours): a full frame went from 15.4 s to 0.64 s and from 8484 to 7136 bytes, an
unchanged screen from 13.1 s to 80 ms, a line of typed text 160-330 bytes.

### full colour

From amigentd 1.8.0, arg bit `32` together with `2` and `4` asks for graphics
card screens in full colour. They then answer in format `3` instead of `2`:

- `3`: `u8 24`, `u8 0`, `u8 0`, `u16 width`, `u16 height`, `u32 tile count`,
  then tiles as in format 2. A tile is three planes, red, green and blue, one
  after the other, each `h` rows of `w` bytes. Planes rather than RGB triples:
  PackBits finds the runs of a plain area in each plane, where red, green and
  blue in turn would break every run.

The method bits are those of format 2, applied to all three planes: a row is
`w` bytes, the row XOR runs within each plane, an XOR partner and a shifted
partner are the old picture's three planes. Indexed (`16`) has `u8 k` and then
`k` colours as `u8 r`, `u8 g`, `u8 b`; the index rows decode to the three planes.
And:

- `64`: this tile comes as RGB332, as format 2 would send it: `h` rows of `w`
  bytes with all of format 2's methods. Only when the frame asked with arg bit
  `64`, and only for a tile of more than 16 colours that comes out at least a
  quarter shorter that way. The client spreads it to the three planes as for
  format 2 (`k * 255 / 7`, `k * 255 / 3`, floored). An XOR partner is the old
  picture made RGB332 the way amigentd does it (to the nearest level,
  `(v * 7 + 127) / 255` and `(v * 3 + 127) / 255`), shifted by `dy` with bit
  `8`. amigentd keeps the tile as the client has it, so a later frame without
  bit `64` sends it again in full colour, and the client's picture and
  amigentd's stay the same throughout.

A client asks with `64` while someone is at work over a slow line, so pictures
of many colours come quickly, and without it once the screen is still, which
makes every tile exact again. A frame with `64` skips a tile that it sent as
RGB332 as long as that tile, made RGB332, has not changed.

Full colour keeps two copies of the screen at three bytes a pixel and work
buffers of 60 KB. amigentd takes that only when 2 MB stay free besides; without
it, it answers in format `2` and asks the memory again after 30 seconds. A ZZ9000's
own encoder speaks RGB332 only, so in full colour amigentd reads the screen
itself there. An amigentd before 1.8.0 ignores bits `32` and `64` and answers
in format `2`. Format `3` shares the picture with formats 0 and 2; changing
between full colour and RGB332 sends every tile again.

### waiting for a change

From protocol 8, FRAME with arg bit `128` together with `2` (and without `1`)
need not be asked again and again:

- If the region holds changed tiles, the answer is a normal frame, at once.
- If not, amigentd goes on looking and answers as soon as it finds some, with an
  empty frame (tile count 0) after at most 1000 ms, or at once when anything
  arrives from the client, when a [pause](#pause) begins or when another screen
  comes to the front. A new palette on a planar screen counts as a change: it
  comes with a frame that may have no tiles.
- Input that arrives during the wait is done first, then the frame goes out, then
  the answers to the input: [the order](#input-during-a-reply) is the order asked.
- A newcomer that asks for the screen gets it, as always; the old line closes.

A client keeps one such request open, as the last thing it asked for, and may
write input behind it at any time. That ends the wait, so the next request may go
out right behind the input, without waiting for the answers. The bit changes nothing else: formats,
methods and the region mean what they mean without it. With `1`, without `2`,
or during a pause it is ignored. A client that holds no picture gets everything
at once, as it would without the bit.

amigentd looks in steps of a few milliseconds: at the tiles round the pointer,
then at the next rows of the region, and a round that input cut short goes on
where it stopped in the next wait. Once a row has news, the rows next to it are
read too, so a window that opens comes in one frame. On a chipset screen a look
compares every fourth row of pixels, another fourth each time: a lone line shows
by the fourth look. Between the steps
it rests: looking and packing take at most 40 % of the Amiga's time for two seconds after
input, or while the screen is busy (more than clocks and a cursor), a quarter
after that and a tenth once nothing happened for 15 seconds; looking at a chipset
screen as much as ten rounds a second need at first, then four, then two or three; a little more where a
look at the whole screen takes over a tenth of a second, half of that on a
graphics card behind a slow bus. Packing a frame is followed by a rest as well,
150 ms at most (500 on a chipset screen), so a screen that moves all the time leaves time for the program that
moves it. On a screen that is busy or in use, a rest ends after a few
milliseconds when no other program wants the CPU. A ZZ9000 is asked as often as
before.

## windows

WINDOW_BOX (59, amigentd 1.8.0) moves the window at the address in `x` and `y`
(high and low word, as UITREE writes it) by `w` and `h` pixels, signed, or with
arg bit `1` makes it that much wider and taller: what a drag of its drag bar or
its size gadget does, in one step. By how much, not where to: the client's
picture of the window may be a moment old, the drag the person made is not.
amigentd keeps the window on its screen and within its limits, as Intuition
keeps a drag, and hands the change to Intuition (MoveWindow, SizeWindow), which
carries it out between two input events. The reply is `1` when there is no such
window any more, else `0`. It is input: with turns it needs the turn, unless arg
bit `2` says a person did it, as `h` does for MOVE.

A remote desktop that draws a window's outline while it is dragged, and sends
one WINDOW_BOX when the button comes up, saves a slow line every picture on the
way. It finds drag bars and size gadgets with UITREE arg `6`.

## find

amigentd answers on UDP, on the same port number as TCP (6801), a question
that is made with its key, and nothing else (amigentd 1.8.0). A PC finds an
Amiga that moved (DHCP) without sending the key, and a computer without the key
gets no answer, not even that an Amiga is there.

Question, 38 bytes: `AMGT?`, `u8 1`, 16 random bytes, and the first 16 bytes of
HMAC-SHA-256 (RFC 2104) of the 22 bytes before, under the key (the key line of
[key](#key), as bytes). The PC sends one per key it holds, to the broadcast
addresses, and when nothing answers within a second to each address of its
networks.

Answer: `AMGT!`, `u8 1`, the same 16 random bytes, `u16 port`, `u16 TLS port`
(`0` when TLS is not listening), `u8 protocol`, `u8 flags` (`1`: plain
connections from other computers are refused, TLSONLY), `u16 width`, `u16
height` of the front screen, `u8 n` and `n` bytes of the host name as the TCP
stack has it, `u8 n` and `n` bytes of the version (`1.8.0`), then the first 16
bytes of the HMAC of everything before it, under the same key. The PC checks
the random bytes and the HMAC: the answer comes from the Amiga with that key,
to this question.

amigentd checks at most 16 questions a second and drops the rest. Without a key
file it answers none: then any computer may connect anyway, and a PC finds it
by its address.

## input during a reply

MOVE, BUTTON, RAWKEY, CHAR and MOVE_REL that arrive while a reply is still
going out (a frame, say) are carried out right away, between two tiles. Their
answers follow that reply, in the order the commands came, so the wire looks
the same as before; only the pointer moves sooner. Any other command waits its
turn as usual.

## screens

`u16 count`, then for each screen, front to back: `u32 handle`, `u16 width`,
`u16 height`, `u16 depth`, `u16 flags`, `u16 title length`, title (Latin-1).
Flags: `1` frontmost, `2` Workbench screen, `4` graphics card (RTG), `8` HAM. The
title is the screen's default title, or its current one if it has none. The
handle is the screen's address; it means nothing but the screen, and only as
long as that screen stays open.

From 1.5.0 the flags also say what is on display. `0x8000` is set on every
screen when these bits are filled in; an older amigentd never sets it.
`0x4000`, on every screen: `GfxBase->ActiView` is not Intuition's `ViewLord`, so
the chipset shows a view a program loaded itself (or none). `32`: a chipset
screen whose ViewPort is in `ActiView` and not hidden. `16`: the frontmost of
those, the screen the chipset output shows. A graphics card screen never has
`16` or `32`; the card shows its own frontmost screen, which with a second
monitor is visible next to the chipset output. A copper list written straight
to the hardware leaves `ActiView` alone and does not show here.

From 1.8.0, `0x1000` on every screen: a program's own view is on display and
the picture (FRAME, INFO) is that view, not the front screen. amigentd takes the
view's largest visible ViewPort, from its scroll offset (`RxOffset` a multiple of
8), as long as a graphics card does not show the front screen. Sprites and copper
colour changes are not in it. A program that writes its copper list straight to
the hardware (`ActiView` empty) is pictured by the PC instead: it finds the list
in the program's chip hunks with PEEK and plays it through
(`amiga_screenshot(copper=...)`, `src/amigent/copper.py`).

SCREENS with arg `1` (from 1.6.0) adds each screen's display mode: `0x2000` is
set on every screen, and after its title come `u32 mode ID` (as `GetVPModeID`
gives it) and `u8 name length`, then the name from the display database
(Latin-1, at most 31 bytes, none if the mode has no name), such as `PAL:HighRes
Laced` or a graphics card's own. An older amigentd ignores the arg and never sets
`0x2000`, so a client reads the extra fields only where that bit is set.

SCREEN_FRONT brings the screen with that handle to the front, after checking that
it is still open. `1` if it isn't. The next FRAME then reads everything fresh.
The answer comes at once; while a menu is open, Intuition only switches screens
once it closes.

SCREEN_FRONT with arg `1` (from 1.5.0, only where SCREENS sets `0x8000`) moves
nothing: it aims FRAME_RGB at that screen, which then reads that screen's bitmap
and clips to its size, whether it is in front or not. Handle `0` aims at the
front screen again, as every new connection starts. `1` if the screen has
closed; a screen that closes after the aim gives the front one. An older
amigentd would take this for a plain SCREEN_FRONT, so a client checks `0x8000`
first.

## rgb

FRAME_RGB answers `u16 w`, `u16 h`, then `w*h*3` bytes RGB888, rows top to
bottom. The region is clipped to the front screen like FRAME's, `w` or `h` of `0`
reaching to the edge. A region of more than 512×512 = 262144 pixels after
clipping gets `w` = `h` = `0` and no data; any shape that fits counts, 1920×136
as well as 700×300. It reads straight from the screen and leaves FRAME's
picture and reference alone. Chipset and HAM screens come in full 24 bit.

With arg 1 the pixels come packed: `u16 w`, `u16 h`, `u32 bytes`, data. The data
are runs of equal pixels, `u8 count-1`, `u8 r`, `u8 g`, `u8 b`, row by row over
the whole region; a run is at most 256 pixels and carries on into the next row.
If packing doesn't make it shorter, as with gradients and photos, `bytes` is
`w*h*3` and the data is raw RGB888 as with arg 0. So the length alone tells which
it is, and nothing ever gets bigger than raw. Text and windows mostly pack to a
tenth or less: a 512×512 piece of the desktop went from 786432 to 47080 bytes.

## text

UITREE and MENUS answer `u32 length`, then Latin-1 text, one record per line,
fields separated by tabs, coordinates in pixels of the screen. Tabs and line ends
inside names become spaces.

UITREE describes the front screen. From amigentd 1.3.0 `x`/`y` (the command's
words) may hold another screen's handle from SCREENS, high and low word; a handle
that has gone, and older amigentd, give the front screen, so the `S` line's
handle tells which one came. Arg bit 1 sends the `S` line alone, a cheap way to
learn where the pointer is (older amigentd send the whole tree). Arg bit 2, from
amigentd 1.7.0, leaves the `G` lines out and adds `owner` to the `W` lines: the
address of the task the window's messages go to, `00000000` when there is none.

    S  handle  width  height  title  held  mousex  mousey
    W  window  x  y  w  h  flags  title  [owner]
    G  window  gadget  x  y  w  h  type  flags  label

Arg `6` (bits 2 and 4), from amigentd 1.8.0, adds four numbers to each `W`
line after `owner`: `minwidth`, `minheight`, `maxwidth`, `maxheight` as
Intuition keeps them (`0` for a maximum: none set), and sends the `G` lines of
the system gadgets only. That is what a remote desktop needs to drag windows
itself, see [windows](#windows). Older amigentd ignore bit 4.

    W  window  x  y  w  h  flags  title  owner  minw  minh  maxw  maxh

- `held`, from amigentd 1.3.0: `m` while a menu is open (Intuition locks the
  screen's layers then, also while a window is dragged), `h` while Intuition
  holds back new windows and screens without such a lock, as behind the pop-up a
  short right click leaves open on a DOpus desktop; empty when neither. amigentd
  tells `h` from a ScreenToFront of the front screen, which changes nothing, by a
  helper process: it counts when the call hasn't come back after 0.4 s.
  Older amigentd send no such field.
- `mousex`, `mousey`, from amigentd 1.3.0: where Intuition has the pointer, in
  the screen's pixels (MouseX, MouseY); after relative mouse movement this tells
  where it really went, acceleration included.
- Windows come front to back. `window` is the window's address in 8 hex digits,
  `handle` the screen's, as in SCREENS. Window flags: `a` active, `b` backdrop.
- `gadget` counts the window's gadgets from `0`, in list order, system gadgets
  included. It stays the same while the window keeps its gadgets.
- Types: `button`, `check` (a toggling button), `string`, `prop`, `sys`, and
  `other` for everything else, which includes BOOPSI, ReAction and MUI gadgets.
  For `sys` the label says which: `close`, `depth`, `zoom`, `size`, `drag`,
  `sdepth`, `sdrag`.
- Flags: `d` disabled, `s` selected.
- The label comes from the gadget's text, a plain string, or an `itexticlass`
  image. Underscores that mark shortcuts are dropped. GadTools keeps the text of
  its buttons in a private image, so those labels stay empty.
- Boxes follow the gadget's relative flags. Requesters are not listed.
- Pop-up menus that are windows, like the one on the DOpus desktop, show up as
  windows without a title.

MENUS describes the menu strip of the active window:

    A  window  flags  title
    M  menu  x  y  w  h  flags  title
    I  menu  item  x  y  w  h  flags  key  text
    U  menu  item  sub  x  y  w  h  flags  key  text

- The `A` line names the active window; flag `r` means it takes the right button
  for itself (RMBTRAP), so its strip never shows. Without an active window the
  answer is empty.
- Numbers count from `0`, as Intuition does. Flags: `e` enabled, `c` checked.
  `key` is the Amiga-key shortcut, if any. Items drawn as images, separators
  among them, have the text `(image)`.
- Boxes are where Intuition draws them: titles in the screen's title bar, items
  under their title while that menu is open, sub items next to their item while
  that item is highlighted. Checked on OS 3.2.
- Programs that handle the right button themselves never show their strip as a
  bar, even without RMBTRAP; the DOpus desktop opens its own pop-up instead. Menu
  patches that draw menus elsewhere aren't seen either.

## input

All input goes to the front screen, through `input.device`, as if it came from a
real mouse and keyboard. From protocol 7, `h` = `1` on MOVE, BUTTON, RAWKEY, CHAR,
MOVE_REL and SCREEN_FRONT says a person at a remote desktop did it; see
[turns](#turns). Others send `0` there.

- MOVE places the pointer at screen pixels x, y.
- BUTTON sends the whole mask, not a change. The service presses and releases
  whatever differs from the last mask. With `8` added (protocol 7) the left and
  right buttons go through the mouse port's own pins instead, for programs that
  read the hardware: the left as CIA-A port A bit 6 made an output at 0, the right
  as pin 9 through potgo.resource (OUTLY set, DATLY clear). A line is only ever
  pulled low, never driven high; letting go makes it an input again.
  gameport.device sees the pins and makes the usual input event from them. A
  client that goes, and amigentd that quits, let go of them.
- RAWKEY passes rawkey and qualifier as they are, see `devices/inputevent.h`.
  The release of a key keeps Shift, Ctrl, Alt and Amiga only while that key itself
  is down (rawkeys `0x60` to `0x67`), or they would stay held afterwards.
  From 1.4.0, Ctrl and both Amiga keys (`0x63`, `0x66`, `0x67`) pressed within
  five seconds and all still down restart the Amiga with `ColdReboot()`, as
  the keyboard would (Kickstart 2.0 and newer); flush the disks first.
- CHAR turns the character into keys through the system keymap, dead keys
  included, and adds `y` to each key's qualifier. Answers `1` if the keymap has no
  way to type it.
- MOVE_REL moves the pointer by dx, dy as a raw mouse event with the buttons
  held so far, for programs that read mouse movement and ignore positions.
  From 1.8.0, arg bit 8 moves the mouse port's own counters instead (JOYTEST),
  for programs that read JOY0DAT: steps of 4 counts, at most 64 a frame with a
  WaitTOF between them; port 2's counters get the same value. SYSINFO says
  `hwmove=1`, and `view=1` when the picture follows a program's own view.
- A short right click on the DOpus desktop leaves its pop-up menu open. While a
  menu is open Intuition holds back every new window and screen, so programs
  seem to hang on opening. Esc (rawkey `0x45`) closes it. For menus, hold the
  right button, move, and let go over the item. UITREE's `held` field and the
  ARexx command BUSY tell when this is the case.

## command channels

A connection that sends CHANNEL (after AUTH, if a key is set) becomes a command
channel. It gets `0` and from then on runs in a process of its own on the Amiga:
it never takes over or holds up the screen client, a new screen client doesn't
drop it, and a long command on one channel doesn't stop the others. Up to four
channels can be open. A fifth pushes out the one that has been idle longest; if
all four are busy it gets `1` and is closed. Channels have no idle limit.
From 1.7.0 there is a spare fifth slot: when all four are busy, a new channel
gets it, but it only takes commands that look (PING, SYSINFO, TEXT, COMPRESS,
NOTE, DEBUGLOG, LOADED, PEEK, TASKS, TASKCTL, LOCKS, CPU, QUIET, PAUSE, FLIGHT,
STUCK, EMU68 without arg 1, EXEC with a timeout); others get status `1` after
their payload was taken. Only when the spare one is busy too is a newcomer refused.

Requests use the same 10 byte header, followed by their payload. Every reply
starts with `u8 status`: `0` for success, followed by what the command returns;
otherwise `u16 length` and a Latin-1 error text, and nothing else. The text is
the AmigaDOS one for the error where there is one (in the Amiga's language, so
`Objekt nicht gefunden` on a German system); from amigentd 1.3.0 it ends in the
AmigaDOS error number in brackets, `Objekt nicht gefunden [205]`, so a client can
tell errors apart in any language. Status `2` means a timeout, `1` everything
else.

| nr | command | arg | fields | payload | success returns |
|---|---|---|---|---|---|
| 21 | EXEC | | x = command length, y = directory length, w = timeout in seconds, 0 = none | command, directory | `i32 return code`, `u32 length`, output |
| 22 | READ | 1 = from w/h (1.3.0, `readfrom=1` in SYSINFO); 2 = from w/h, at most y bytes (1.9.0, `readrange=1`) | x = path length, w/h = first byte high/low, y = most bytes (arg 2) | path | `u32 size` (what follows), data |
| 23 | WRITE | 1 = append | x = path length, w/h = size high/low | path, data | |
| 24 | DIR | | x = path length | path | text |
| 25 | STAT | | x = path length | path | text |
| 26 | DELETE | | x = path length | path | |
| 27 | RENAME | | x = old length, y = new length | old, new | |
| 28 | MAKEDIR | | x = path length | path | |
| 29 | CHECKSUM | | x = path length | path | `u32 CRC-32` |
| 19 | PAUSE | | x = seconds, 0 ends it | | |
| 30 | SYSINFO | | | | text |
| 31 | VOLUMES | | | | text |
| 32 | TEXT | | | | text, see [screen text](#screen-text) |
| 33 | WAIT | what, see [wait](#wait) | x = pattern length, w = timeout in seconds | pattern | text |
| 34 | COMPRESS | 0 off, 1 fast, 2 best | | | |
| 35 | TREE | 1 = with CRC-32 | x = path length, w = most entries (0: 50000) | path | text |
| 36 | DEBUGLOG | | w/h = count to start from, high/low | | `u32 count`, `u32 length`, bytes |
| 37 | NOTE | | x = text length | text | nothing, see [monitor](#monitor) |
| 38 | LOADED | | | | text, see [loaded](#loaded) (protocol 6) |
| 39 | PEEK | | x = address length, w/h = size high/low | address as hex text | `u32 size`, the bytes (protocol 6) |
| 40 | TASKS | | | | text, see [tasks](#tasks) (protocol 6) |
| 41 | TASKCTL | 1 priority, 2 signal | x = address length, y = priority or signals | task address as hex text | (protocol 6) |
| 42 | POKE | | x = address length, w/h = size high/low | address as hex text, the bytes | (protocol 6, only with `ALLOWPOKE`) |
| 43 | TRACE | 1 set, 2 list, 3 clear | x = address length | address as hex text (for 1) | text for 2, see [trace](#trace) (protocol 6) |
| 44 | LOCKS | | x = handle length | screen handle as hex text, `0` for the front screen | text, see [probes](#probes) (protocol 6, `probe`) |
| 45 | CPU | | y = seconds (1-60), w = milliseconds between samples (2-1000) | | text, see [probes](#probes) |
| 46 | DRAG | 0 zigzag, 1 jumps | x = window length, y = steps (2-512), w = pixels a step (1-64) | window address as hex text | text, see [probes](#probes) |
| 47 | QUIET | | y = seconds, 0 to end | | amigent-monitor draws nothing meanwhile |
| 48 | EMU68 | 0 all, 2 counters, 1 set | x = payload length (for 1) | for 1: register, value, mask as three `u32` each | text, see [emu68](#emu68) (amigentd 1.5.0, `emu68` in SYSINFO) |
| 49 | AUDIO | 0 one shot, 1 stream, 2 stop | y = milliseconds, at most 200, for a one shot | | Apollo build on ApolloOS or a 68080 only (`audio=49` in SYSINFO), see the GUIDE's Apollo section. One shot: status, `u32 rate`, `u32 length`, s16le stereo. A stream pushes the same 8-byte headers until length `0xffffffff`. |
| 50 | PUBLISH | | x = staging path length, y = target path length | both paths | status; see [ranged reads and verified file replacement](#ranged-reads-and-verified-file-replacement) (1.9.0, `publish=1` in SYSINFO) |
| 51 | APPEND_AT | 2 = packed (`appendpack=1`) | x = path length, y = data length, w/h = expected offset high/low | path, data | status; see [ranged reads and verified file replacement](#ranged-reads-and-verified-file-replacement) (1.9.0, `appendat=1` in SYSINFO) |
| 52 | DEVICES | bit 0: also try units 0-7 | | | text, see [disks](#disks) (amigentd 1.7.0, `disks` in SYSINFO, only with `ALLOWDISKS`) |
| 53 | RAWREAD | | x = name length, y = unit | `<offset hex> <length hex> <device>` | `u32 length`, the bytes, `u32 CRC-32`, `u32 Adler-32`; see [disks](#disks) |
| 54 | BLOCKSUM | | x = name length, y = unit, w/h = group size high/low | as RAWREAD | `u32 length`, 8 bytes per group; see [disks](#disks) |
| 55 | FLIGHT | | w/h = only snapshots after this number, high/low | | text, see [flight](#flight) (1.7.0, `flight=1` in SYSINFO) |
| 56 | STUCK | | | | text, see [stuck](#stuck) (1.7.0, `stuck=1` in SYSINFO) |
| 57 | NOTICE | | x = text length | text, Latin-1, one line | no data (the status alone); amigentd shows the line in its notice window (amigentd 1.7.0, `notice=1` in SYSINFO), see [notice](#notice) |
| 58 | HANDS | 0 ask, 1 name, 2 take, 3 give back, 4 leave the line, 5 hands off, 6 hands on | x = payload length, y = priority, w = seconds, h = flags | `name`, tab, kind, tab, why | text, see [turns](#turns) (protocol 7, `hands=1` in SYSINFO) |

PING and [PAUSE](#pause) work on a channel too. Other screen commands (1-18) get status `1`
and the text `not on a command channel`; for PUT, RUN and AUTH the service first
takes the data they carry.

Text is `u32 length`, then Latin-1 lines ending in a line feed, fields
separated by tabs.

- EXEC runs the line like a Shell would, through `SystemTags` in a process of
  its own, with input from `NIL:` and output and errors collected in a file in
  `T:`, which goes away afterwards. The command finds programs along the
  command path of the Shell that started amigentd (`Path`), so `rx` and the
  like work. Started from Workbench it takes the path of the Workbench process
  (the Shell that ran `LoadWB`); if that has none, `SYS:Utilities`, `SYS:Rexxc`,
  `SYS:System`, `S:`, `SYS:Prefs`, `SYS:WBStartup`, `SYS:Tools` and
  `SYS:Tools/Commodities`, those that exist. `C:` is always searched last. The directory is the
  current directory for the command; without one it is the one amigentd was
  started in. A volume that isn't there is an error at once, never an "insert
  volume" requester waiting for someone at the Amiga: amigentd, its channels
  and every command they run have `pr_WindowPtr` set to -1, from 1.3.0 on. A
  program that wants its requesters back sets its own. The output
  comes after the command has finished, all at once. Return code `-1` with a
  failure status: the line could not run at all. When the timeout runs out the
  command gets Ctrl-C and the reply is status `2`, text `timeout`; the command
  may keep running if it ignores the break, and its output is lost.
- READ sends the size first. If the file can't be read to the end after that,
  the channel is closed. The first block is read before the size goes out, so
  a file that opens but can't be read (read protected on some handlers) gets
  an error reply instead.
- WRITE takes all the data before it answers, even after an error. A new file
  (arg 0) is written under a temporary name in the same directory and only
  renamed when everything is there, so a broken transfer never leaves half a
  file; a file of the same name is replaced and its protection bits with it.
  Append (arg 1) creates the file if needed. A directory of that name is never
  touched. When the old file can't be replaced (a program keeps a lock on it,
  or a handler puts it right back), the new content is written into it in
  place, keeping its protection bits; if that fails as well, the error says
  why the old file could not go. The same happens when the old file went but
  the new one can't take its name. That copy first makes the file as long as
  the new one, so a full disk stops it before anything changed. If it still
  fails half way, or the old file is gone and nothing could take its name,
  the temporary file stays and the error names it:
  `<text>; the new file is kept as <path> [<code>]`. From 1.7.0 one WRITE at a
  time does this last step, and an append whose seek to the end fails writes
  nothing.
- DIR lists the directory, one line per entry:
  `FILE` or `DIR`, name, size (`0` for directories), protection as 8 hex
  digits, date as `YYYY-MM-DD HH:MM:SS`. Soft links count as files. STAT is
  the same line for the object itself; for a volume the name is the volume's.
- DELETE removes one file or an empty directory. RENAME also moves between
  directories of one volume.
- CHECKSUM is the zlib CRC-32 of the whole file.
- SYSINFO has `key=value` lines: `chip_free`, `chip_total`, `chip_largest`,
  `fast_free`, `fast_total`, `fast_largest`, `total_free` in bytes, and
  `exec_version`, `kickstart` (exec's version and the Kickstart revision, such
  as `47.115`), `bsdsocket` and `graphics` as `version.revision`, `cpu` (68000,
  68010, 68020, 68030, 68040 or 68060, from the CPU bits exec knows) and
  `attn_flags`, exec's AttnFlags as a number, for bits newer than that list,
  and from protocol 4 `screen_paused`, the seconds of [pause](#pause) left.
  From amigentd 1.3.0 also `uptime`, the seconds since the Amiga started (its
  E clock), `daemon_uptime`, the seconds since amigentd started, and
  `last_alert`, exec's last alert in 8 hex digits, when it kept one from before
  the last reset. A client compares the uptimes with its last look to tell a
  restart of the Amiga or of amigentd from a network fault. `chip_free` is
  available Chip RAM, `AvailMem(MEMF_CHIP)`, on a classic Amiga and on ApolloOS.
  `0` is a real amount of free Chip RAM. A daemon that omits the field has not
  reported it, and a client must not show that absence as zero.
- VOLUMES has one line per mounted volume: name with colon, used, free,
  capacity in bytes (also past 4 GB), block size; from 1.7.0 also the disk type
  the handler reports, in hex (`444f5301` for FFS, `50465303` for PFS3).
  Clients take the first five fields and ignore what follows.
- From protocol 5 SYSINFO also has `deflate_fast`, `deflate_best` and
  `inflate`, how many KB a second this Amiga packs (levels 1 and 2) and
  unpacks, measured once on text-like data at the first SYSINFO; `text` and
  `debug`, `1` while amigentd records screen text and debug output; `note`,
  `1` when it takes [NOTE](#monitor); `readfrom`, `1` when READ can start at an
  offset (1.3.0); `zz9000`, `1` when the last look at the screen went through a
  ZZ9000 card's own encoder, from protocol 8 `direct`, `1` when it compared the
  graphics card's memory with a copy (both see [frame](#frame)); `ports` and `tasks`, the
  names of all public message ports and of all other tasks, separated by `|`
  (a Shell process by the command it runs), at most 4 KB each. With them a
  client notices other remote control software on the Amiga, such as a second
  AI agent's daemon.
- TREE lists a folder and everything below it in one answer, lines as DIR has
  them with the path below the folder as name (`sub/file`), parents before
  children; with arg 1 a CRC-32 in 8 hex digits follows each file (`-` when
  it can't be read). A folder that can't be listed gives `ERR`, its path and
  the error number; more than the most entries end with a line `MORE`.
- WRITE with arg bit `2` takes a raw deflate stream (RFC 1951, any block
  type) of `w/h` bytes and writes what it unpacks to; bad data are refused
  with the text `bad compressed data`, the stream is taken in full anyway.

- From protocol 6 (amigentd 1.4.0) SYSINFO also has `last_alert_where`,
  exec's second alert number (the task or the address), next to `last_alert`;
  `loaded`, `1` when LOADED, PEEK, TASKS, TASKCTL and TRACE are understood;
  `poke`, `1` when amigentd runs with `ALLOWPOKE`; `probe`, `1` when LOCKS,
  CPU, DRAG and QUIET are understood; `execbase`, exec's base in hex; and `self`, where this
  amigentd lives (`PROGDIR:` and its name), for the job helper below.
- From amigentd 1.5.0 SYSINFO also has `emu68`: present when EMU68 is
  understood, `1` when Emu68 runs on this Amiga, `0` otherwise.
- From amigentd 1.7.0 SYSINFO also has `disks`: present when DEVICES, RAWREAD
  and BLOCKSUM are understood, `1` when amigentd runs with `ALLOWDISKS` (or
  that tool type), `0` otherwise. A client never sends opcodes 52-54 to an
  amigentd without the key: an older one would not take the name and the
  stream would lose its place.
- From amigentd 1.7.0 SYSINFO also has `flight` and `stuck`, `1` when FLIGHT and
  STUCK are understood (and file calls have their time limit and the spare channel
  is there); `filewait`, the seconds of that limit (`0`: none); `flight_secs`, the
  seconds between snapshots (`0`: the recorder is off); `hung`, how many file calls
  and file systems hang right now, and when that is not `0`, `hung_secs` and
  `hung_what` for the oldest.
- From amigentd 1.7.0 SYSINFO also has `notice`, `1` when NOTICE is understood.
- From amigentd 1.6.0 SYSINFO also has `pointer`, the mouse pointer on the front
  screen and that screen's size: `x<TAB>y<TAB>width<TAB>height` in signed
  screen pixels.
- On Apollo builds (`AMIGENT_APOLLO`), SYSINFO also reports `os` (`ApolloOS` or
  `AmigaOS`), `board` and `board_name` (from the SAGA board register when
  ApolloOS or `AFF_68080` is present), `trace=0` (tracepoints stay refused until
  hardware-validated on 68080), and, only where ApolloOS or `AFF_68080` is present,
  `audio=49` (`CMD_AUDIO` opcode number). On Apollo builds, PEEK and POKE also refuse Apollo SAGA/PIP/VREG/ARNE MMIO windows.
- PEEK reads memory as it is, at most 64 KB: only where exec has a memory
  header (Chip and Fast RAM) and the Kickstart ROM ($F80000-$FFFFFF), so a
  read never touches custom chips, CIAs, expansion boards or nothing at all.
  The vectors below $400 (with ExecBase at 4) can be read as well; Enforcer
  and MuForce may report that as a hit.
  Anything else gets status `1` and a text saying so. Packed after COMPRESS.

### loaded

LOADED lists what is in memory, under Forbid, one line per entry:

    L|D|R  name  version  revision  open_count  base  neg_size  pos_size  id_string
    H  task  command  hunk  start  size  [how  task_address  from  seconds  early]
    M  name  version  start  end

`L` libraries, `D` devices, `R` resources from exec's lists (a resource that
is a bare node has zeros); base, start and end in 8 hex digits. `H` lines are
the hunks of every process that runs a program: the Shell's `cli_Module`, or
the seglist a Workbench start or `CreateNewProc()` gave it; the size is that
of the code, without the size and link longs. From 1.7.0 a Workbench start is
found through its start message: the C startup code keeps it on the program's
stack for `main(0, msg)`, so amigentd looks at the top kilobyte of the stack of
each process without a Shell for a `WBStartup` whose `sm_Process` is that
process's port, and takes `sm_Segment`; then the command is the tool's name
(`wa_Name`). The five fields after size are new in 1.7.0: how (`cli`, `wb` or
`proc` for `pr_SegList`), the task's address in hex, the volume of its
directory (`Work:`, or empty), the seconds since amigentd first saw it, and
`1` when it ran already at amigentd's first look. Older clients read the first
six fields only. `M` lines are the resident
modules, from ROM and from disk (`rt_MatchTag` to `rt_EndSkip`). With them a
client names an address: a program's hunk and offset, a library function
through its jump table (read with PEEK), or a resident module.

### file time limit

From 1.7.0 every DOS call of READ, WRITE, DIR, STAT, TREE, CHECKSUM, DELETE,
RENAME, MAKEDIR and VOLUMES, and EXEC's directory, goes through a helper
process of the channel (`amigentd file`, priority 1, `pr_WindowPtr` -1). The
channel waits at most `FILEWAIT` seconds for each call. When that runs out,
the helper stays with the call and the command answers status `2` with
`timeout: <call> <path> - no answer from the file system in time; it is left
to a helper`; a READ whose size is out already closes the channel instead.
Buffers and FileInfoBlocks the file system writes into belong to the helper,
and when the call returns at last the helper closes what the command left
open and ends. Until then, calls on the same volume fail at once with that
status, and with eight hung helpers every file call does. VOLUMES leaves a
volume that hangs out of its list. An amigentd with hung helpers waits for
them when it quits, as for an EXEC runner. When a WRITE's call hangs while the
old file makes way for the new one, the old file may still go and the new one
may or may not take its name when the call returns; the temporary file with
the whole new content stays then, and the text ends with
`; the new file is kept as <path>` instead.

### stuck

STUCK asks without taking any lock but `AttemptLockDosList`, which it skips
when busy; the rest is read under Forbid.

    N  now_ms  file_wait  hung  channels_busy  spare_in_use
    C  slot  busy  busy_ms  command  spare
    F  slot  busy|hung  ms  helper  what
    H  device  port  task  task_name  run|ready|wait|?  priority  sig_wait  queued  stuck_ms
    P  device  packet  type  arg1  arg2  arg3  waiter  waiter_name

`C` lines are the open channels and their command numbers; `F` the file calls
out now (`hung` once the channel let go). `H` lines are the DOS devices with a
handler process: `stuck_ms` is how long the first request in its port has
been first, as far as amigentd looked (the flight recorder looks every
window), `0` when none waits; amigentd counts a handler as hung from 15
seconds on. `P` lines are up to 8 of the DOS packets waiting in that port:
`dp_Type`, the first three arguments in hex, and the task whose reply port
it names. A packet the handler took already is not in its port.

### flight

A process at priority 30 (`amigentd flight`) wakes every 100 ms (200 ms
without a 68020) and notes which task heads `TaskReady` (it ran) and which
others are in it (they wanted to). Every `FLIGHT` seconds that window becomes
a snapshot in a ring of 40. After a task above priority 0 that ran 95 % of a
window, a task that was ready 80 % of a window and got nothing, free memory
that fell by an eighth (and 64 KB), the sampler itself more than a second
late, or a handler that hangs, and after 90 % load in two windows running,
the next six windows last 2 seconds with a tick of 20 ms. The ring is copied
to `FLIGHTFILE` (written as `<file>.new`, then renamed) by a process of its
own every `FLIGHTSAVE` minutes and after an odd window, at most once a
minute; at the start amigentd reads the last copy back. FLIGHT answers:

    X  now_ms  clock  seconds  tick  fine  last_number  file  save_minutes
    B  <a line of the saved copy>          (when w/h is 0)
    S  number  ms  clock  flags  samples  tick  idle  gap_ms  chip  fast  largest  requests
       front_screen  active_window  last_request  devices  stuck
    T  number  task  priority  got  wanted  r|w|g  sig_wait  name

`clock` is seconds since 1978-01-01 by the Amiga's clock, `ms` since amigentd
started. Flags: 1 fine, 2 load (a task 90 %), 4 a task above 0 that never let
others run, 8 a task got no time, 16 memory fell, 32 the sampler was late
(`gap_ms`, 65535 for more), 64 a handler hangs (`stuck` names it and the
seconds), 128 the first window. `T` lines are up to five tasks: those that
starved, the highest priority one that ran, then the busiest; `got` and
`wanted` count samples, the state is at the window's end (`g`: gone). The
saved copy has an `R  clock  ms` line, then `S` and `T` lines as above.

### tasks

TASKS has a line per task, under Forbid, the running one first:

    T  address  name  command  task|process  priority  run|ready|wait  stack_size  stack_now  sig_wait  sig_recvd

`command` is the program a Shell process runs; `stack_now` is how much of
its stack a waiting task uses at that moment. TASKCTL changes one, after
making sure the address is a task: arg 1 sets the priority to `y` (as a signed
byte), arg 2 signals it with `y` as Ctrl-C (1), D (2), E (4), F (8), added up.

POKE writes the bytes into RAM exec manages (never ROM, chips or boards), with
interrupts off, and clears the caches. amigentd refuses it unless it was
started with `ALLOWPOKE` (or that tool type).

The bytes of a POKE, at most 64 KB, must keep coming and must all be there in
time, on every amigentd build: 30 seconds may pass between two pieces, and the
whole payload gets 30 seconds plus one for every 256 bytes (286 seconds for
64 KB). A slow line that keeps sending gets through; a sender that goes quiet
is dropped after 30 seconds, and one that trickles is dropped when its time is
up. A larger size closes the connection at once. A refused POKE (no
`ALLOWPOKE`, not RAM) still reads its bytes on the same terms before it
answers, and a payload that does not arrive closes the connection.

### trace

A tracepoint puts `TRAP #15` over the instruction at the address, which must
be in the code (a hunk) of a running process other than amigentd, and makes
amigentd's trap handler (`src/native/amiga/daemon/trapstub.s`, copied into memory of its own,
one per task) that process's `tc_TrapCode`; the earlier one is kept and gets
every other trap. When the process gets there, the handler keeps D0-D7, A0-A6,
its stack pointer, SR and PC and the top 8 longs of the stack, puts the
instruction back, clears the caches and lets the process go on from that
instruction: the program never stops, and each tracepoint fires once. At most
8. TRACE 2 lists them:

    SET|HIT|OFF  address  task  [hit_number  d0 ... d7  a0 ... a7  sr  pc  stack0 ... stack7]

all in hex but the number. When amigentd quits, armed tracepoints are taken
out; the handler stays (a task keeps its `tc_TrapCode`) and passes traps on.

### probes

LOCKS looks at a screen under `Forbid` only, never `LockIBase` or
`LockLayerInfo`, so it works on a screen that is stuck in them. One line per lock:

    K  kind  address  what  owner  nest  queue  waiters

kind is `layerinfo` (the screen's), `window`, `layer` (a layer without a
window) or `view` (graphics' ActiView semaphore). owner is `-` or the task's
address, name and Shell command; nest and queue are the semaphore's counts
(queue `-1` is free); waiters are listed with `, ` between them, ` s` after a
shared one. Intuition's IBase locks are private and not listed.

CPU raises the channel to priority 30 and samples every w milliseconds which
task heads `TaskReady`: the one it interrupted, or the next in turn at that
priority; none means idle. amigent-monitor is quiet meanwhile.

    N  samples  ms  idle  other  dispatches  idle_count
    C  task  samples  name

DRAG presses the left button on the middle of the window's drag bar (it must
be on the front screen and frontmost there), moves the pointer at priority 21
step by step with the button held, waits for the next frame after each step
and releases the button at the end. Zigzag goes 8 steps right and 8 left, jumps
4 steps' worth right and left in turn, so whole rounds end where they began.

    D  step  x  y  event_us  frame_us  left  top  mouse_x  mouse_y

event_us is how long input.device took the event, frame_us from the event to
the next frame, left and top the window's place then.

### notice

NOTICE (57) puts one line into amigentd's notice window. The PC sends it only
when the user turned that on for this Amiga; an amigentd that does not say
`notice=1` must not get it, since it would not take the text off the line. The
channel process only queues the line, at most 120 characters, control
characters as spaces; four lines are kept, the newest last. The main loop shows
them within a second: on the default public screen, only while that screen is
in front (a game's own screen in front, or a screen pause, makes it wait),
never activated, so it takes no keys. The title says how many notices came
since the window opened. It closes after 10 seconds plus 2 a line, a new line
starts the time again, and its close gadget closes it at once. Without the
OS (WHDLoad and the like) amigentd does not run at all, and the lines wait.

### keep

From 1.8.0 the flight recorder's ring and the kprintf ring (see DEBUGLOG) live in
one block that survives a warm restart: amigentd puts it on exec's KickMem list,
whose blocks exec allocates again at boot before anything else, and updates
`KickCheckSum`. The next amigentd finds it there: the snapshots from before come
back as the `B` part of FLIGHT, and the kprintf ring goes on with its count, after a
line that marks the restart. A cold start or power off clears it. On a normal quit
the block leaves the list and is freed. SYSINFO says `keep=1` while it is there and
`keep_reused=1` when it came from before a restart. Only the first amigentd has it,
not a copy on another port.

### turns

From protocol 7 (amigentd 1.8.0) several AI agents, a person at a remote desktop
and the person at the Amiga can share one Amiga. Looking is free for everybody, as
before: frames, SCREENS, UITREE, MENUS, TEXT, READ, DIR, STAT, CHECKSUM, TREE,
SYSINFO, TASKS and the other requests that change nothing. What changes something
asks whose turn it is: on a channel EXEC, WRITE, DELETE, RENAME, MAKEDIR, POKE,
TASKCTL, DRAG, TRACE set and clear, EMU68 set; on the screen connection MOVE,
BUTTON and RAWKEY presses, CHAR, MOVE_REL and SCREEN_FRONT. Letting go of a button
or a key always works, so nothing stays pressed. When the answer is no, a channel
gets status `3` and a text (the payload was taken, so the next request lines up),
the screen connection the byte `3`; it can ask HANDS why.

The rules, in this order:

1. A person always may. A connection that named itself with kind `P`, and input
   with `h` = `1`, count as a person.
2. Hands off: while the person at the Amiga asked for it (the hotkey, Amigent
   made inactive in Exchange, ARexx HANDSOFF, or HANDS 5 from a person) no one
   else may. The text starts `handsoff:`.
3. The person at the Amiga: for `PRESENCE` seconds after its own mouse movement,
   click or key (not ours: amigentd tells its own input apart), connections that
   named themselves as an agent wait. The text starts `person:` and ends with
   the seconds to wait, `try again in 2 s`. Unnamed connections are not held
   back by this, as before 1.8.0.
4. A turn: while someone has taken one, only connections with that name may.
   With nobody holding a turn but someone in line, the first in line goes
   next. The text starts `busy:` and says who, for how long, with which priority
   and why, and the asker's place in line; `taken:` first when this name's turn
   was taken over since it last asked.

With nobody holding a turn, nobody in line, no hands off and nobody at the Amiga,
everything goes on as before 1.8.0.

HANDS works on a channel and on the screen connection. Its payload is the
connection's name (at most 40 characters), a tab, its kind (`A` agent, the
default, `P` person, `S` script), a tab, and why (at most 60 characters); the name
sticks to the connection, so a PC names each connection once, right after
CHANNEL or AUTH, and an agent's turn then covers all its connections. arg:

- `0` ask, `1` name the connection (both answer the same report)
- `2` take a turn: y = priority 0-99 (a person gets 100), w = seconds (0 is 300,
  at most 3600), h = flags: `1` wait in line when someone else has it, `2` take
  it over from a lower priority. The one it was taken from is told on its next
  try.
- `3` give the turn back (and leave the line), `4` leave the line
- `5` hands off, `6` hands on again: a person only

The line goes by priority, then by waiting time. A place in line is kept 20
seconds after the last HANDS 2 of its owner, so whoever waits asks again every
few seconds. A turn ends by itself when its time runs out.

The answer is text, one line per fact, fields separated by tabs:

    you       name  state  place  message      state: turn, line, free or busy
    turn      name  kind  priority  seconds left  seconds held  why     (if someone has it)
    line      place  name  kind  priority  seconds waiting               (each in line)
    handsoff  0 or 1
    person    seconds since the person's own input (-1 never)  PRESENCE
    handskey  the hotkey, empty when there is none

amigentd is a commodity named `Amigent` from 1.8.0: inactive in Exchange means
hands off until it is active again, Remove quits it as Ctrl-C does. Its hotkey
switches hands off and on, and the notice window (see [notice](#notice)) says so
on the Amiga. A copy on another port, while the first is running, is no commodity.

### emu68

EMU68 looks for Emu68 first: `devicetree.resource` with an `/emu68` node that
has an `idstring`. Without it the answer is `emu68=0` and nothing else is
touched (a build without Emu68 support adds `why=`); arg 1 then fails with
`not Emu68`. With it, `key=value` lines:

- always: `emu68=1`; `cntfrq` (Hz of the free running counter), `cnt_hi`,
  `cnt_lo`, `insn_hi`, `insn_lo` (68k instructions), `arm_hi`, `arm_lo` (ARM
  instructions), each half in 8 hex digits; `jit_size`, `jit_free`,
  `jit_count`, `jit_cmiss`, `jit_sfthresh` in decimal; `jitctrl`, `jitctrl2`,
  `cacr` in hex. These are Emu68's control registers $E0-$EC and $1E0, read
  with MOVEC in supervisor mode, the 64 bit counters again until their high
  half stands still.
- with arg 0 also, when they are there: `idstring`, `version` (`1.0.4`),
  `git`, `variant` (from `/emu68`), `model`, `compatible` (from `/`),
  `bootargs` (from `/chosen`, up to 4 KB), `jit_size_mb`; from the Pi
  firmware's mailbox `board_revision` (hex), `firmware`, `temp`, `temp_max`
  (millidegrees Celsius), `arm_clock`, `arm_clock_measured`, `arm_clock_max`
  (Hz), `core_volt` (microvolts), `throttled` (hex, the firmware's
  get_throttled bits: 0-3 now, 16-19 since power on); and `mailbox`:
  `resource` (through `mailbox.resource`), `direct` (at the address in the
  device tree, under Forbid with a time limit, as EmuControl does) or `none`.

Arg 1 sets JIT fields: for each register `$EA` (JITSCFTHRESH), `$EB`
(JITCTRL) or `$1E0` (JITCTRL2) the bits of the mask take the value's bits.
Masks are cut to the fields Emu68 documents: all of `$EA`, `$FFFFFFF1` of
`$EB`, `$00000FFB` of `$1E0`; other registers are ignored. Read, change and
write happen under Disable, then the caches are cleared so the JIT translates
anew. The answer is that of arg 2. Nothing is written anywhere else.

`amigentd EMU68JIT reg:value:mask,...` (hex) does the same from a Shell and
quits; on an Amiga without Emu68 it changes nothing and returns 5.

### disks

DEVICES, RAWREAD and BLOCKSUM only read. No device is ever sent a write or
format command; a device has no read-only open, so the code itself is the
guarantee. Without `ALLOWDISKS` all three answer status `1` and
`reading disks is off; start amigentd with ALLOWDISKS to allow it` (RAWREAD
and BLOCKSUM take their name first). Amigent's PC side does not send them with
`AMIGENT_READ_ONLY`: sector reads pass every file permission.

DEVICES copies the DOS device list under its lock (no handler is asked) and
then opens each unit behind it:

    P  name  device  unit  flags  started  env
    D  device  unit  geometry_error  sector_size  sectors  cylinders  heads  track_sectors  device_type  flags  nsd64  max_transfer  mask  buf_mem_type
    E  device  unit  open_error

`P` is a DOS device with a disk behind it (a valid `FileSysStartupMsg`):
`flags` the open flags in hex, `started` `1` when its handler runs, `env` the
`DosEnvec` from `de_TableSize` on, as space-separated hex longs (at most 20).
`D` is a unit that opened: `TD_GETGEOMETRY` in hex (zeros with an error),
`nsd64` `1` when `NSCMD_DEVICEQUERY` lists `NSCMD_TD_READ64`, and the
MaxTransfer, Mask and buffer memory type amigentd uses for it (from the first
DOS device on the unit, else `$FE00`, `$FFFFFFFE`, public memory). `E` is a
unit that did not open. With arg bit 0, units 0 to 7 of every device seen
(0 to 3 of `trackdisk.device`) are tried too. The RDB and an MBR are read by
the client with RAWREAD.

RAWREAD's name is `<offset> <length> <device>`, offset and length in hex
(up to 16 digits, so offsets past 4 GB work), separated by one space; the
unit is `y`. Offset and length must be whole blocks of the unit, length 1
byte to 1 MB. A read below 4 GB is `CMD_READ`; past it `NSCMD_TD_READ64` when
the device lists it, else `TD_READ64`; a piece never crosses the 4 GB line
and never exceeds MaxTransfer. The buffer comes from the DOS device's buffer
memory type and must fit its Mask, else 24-bit DMA memory, else Chip RAM.
amigentd reads at task priority -1, so every program at normal priority goes
first. The answer is the bytes as a blob (packed after COMPRESS), then the
CRC-32 (zlib) and the Adler-32 of the bytes as the Amiga read them, so the
client can tell a damaged transfer. A device error is status `1` with
`device error <n> near byte $<offset>`, or that the driver cannot read past
4 GB.

BLOCKSUM takes the same name and the group size in `w/h` (512 bytes to 1 MB,
whole blocks; at most 16384 groups). It reads the range and answers 8 bytes
per group, CRC-32 then Adler-32, big-endian; the last group may be short.
Only these 8 bytes cross the line, so the PC tells which groups changed
without fetching them.

### disk images

`amiga_disk_image` writes a raw image file and a manifest next to it, named
image + `.json`. The image is the bytes of the unit from `offset` for
`length` bytes: a whole unit with its RDB (WinUAE opens it as an RDB
hardfile) or one partition alone. Free blocks of OFS and FFS (read from the
root block's bitmap, only when its flag says valid and every checksum is
right) are left out in whole groups and are zeros in the image.

The manifest, a JSON object:

| key | value |
|---|---|
| `format` | `amigent-disk-image/1` |
| `machine` | `{"id", "name"}` of the Amiga in Amigent |
| `device`, `unit` | where it was read |
| `block_size` | the unit's block (sector) size in bytes |
| `scope`, `partition`, `name` | `disk` or `partition`; the partition's name or null; a short name |
| `offset`, `length` | the image's byte range on the unit |
| `partitions` | every partition on the unit: `name`, `dostype`, `dostype_hex`, `fs`, `first_block`, `blocks` (in unit blocks), `offset`, `length` (bytes on the unit), `image_offset` (bytes into this image, null when it is not inside), `bootpri`, `buffers`, `mask`, `max_transfer`, `block_size` (the file system's), `reserved`, `mounted`, `source` (`dos`, `rdb`, `both`, `mbr`) |
| `group_size` | bytes per group, 65536 |
| `groups` | one entry per group in order: `sum` (16 hex digits from the Amiga, CRC-32 then Adler-32; null for a left-out group), `sha256` (of the group as in the image), `skipped` (free blocks, zeros) |
| `sha256` | of the whole image |
| `consistent` | true when a last BLOCKSUM over the whole range found every copied group as copied, and every left-out group still free |
| `complete` | false while a copy runs or after it stopped; such a manifest is the state it goes on from |
| `created`, `finished` | UTC, ISO 8601 |
| `free`, `free_notes` | the free byte ranges used, and why a partition was copied whole |
| `fetched_bytes`, `skipped_bytes`, `rounds`, `changed`, `id` | what the copy cost; `id` the backup in the store |

The backup store lives in the Amigent folder under `disks/`: `groups/` keeps
each group once, zlib-packed, named by its SHA-256; `machines/<id>/backups/`
has one manifest (as above, with `id`) per backup, `machines/<id>/partial/`
the state of a copy into the store that has not finished. A new copy asks
BLOCKSUM first and fetches only groups whose sum the store does not know.

### job helper

`amigentd FOLLOW pipe TO file` does not start the service: it copies what
arrives in a `PIPE:` to a file, a piece at a time with the file closed in
between, so another program can read the file while a job writes to the pipe
(a Shell redirection keeps its file locked until the command ends). When the
pipe ends it waits for `file` with `.rc` in place of `.out`, which the job
script writes with the return code, and renames it to `.done`. The PC starts
jobs as

    Run >NIL: "<self>" FOLLOW PIPE:amigent-job-<n> TO RAM:amigent-job-<n>.out
    <command> >PIPE:amigent-job-<n>
    Echo >RAM:amigent-job-<n>.rc "$RC"

The Shell passes output on in blocks of a few KB, so a job that prints little
shows it when it ends.

### packed replies

After COMPRESS with level 1 or 2, the bulk of these replies comes packed: the
data of READ, the output of EXEC and every text reply (DIR, STAT, SYSINFO,
VOLUMES, TEXT, WAIT, TREE). The length field before them still gives the
unpacked length; what follows is one raw deflate stream in frames, `u32
length` and that many bytes, ended by a frame of length `0`. Status, error
texts, CHECKSUM and DEBUGLOG never come packed. COMPRESS 0 goes back to plain
replies; the setting belongs to the channel.

### screen text

TEXT answers lines for the front screen:

    I  seconds_recorded  evicted  used  size
    W  window  x  y  w  h  flags  title
    L  window  x  y  w  h  text

`I` tells for how long amigentd records (`-1`: not at all), how many older
runs it dropped to make room, and its store. `W` lines come front to back as
in UITREE, flags `a` active, `b` backdrop, `o` open before recording started
(its text may be missing until it redraws), `m` amigent-monitor's window
(from 1.5.0; its log repeats the agent's own calls, so WAIT for a text skips
it). `L` lines are the rows of text
of the window above them, in screen pixels, top to bottom: runs on one line
close together are joined, ones further apart than twice the font height
stay separate rows with boxes of their own. Rows of a window behind another
are listed too; the client can tell from the `W` boxes which are covered.

Only what goes through graphics.library's Text() is seen: not text drawn as
pictures (many buttons, icons, games) and not windows on other screens. From
1.5.0 text a program draws into a bitmap of its own (a rastport without a
layer, or with a layer alone in its Layer_Info) is kept for that bitmap and
moves into the window with a plain ClipBlit or BltBitMapRastPort (minterm
`0xC0`) from it, as programs that draw off-screen against flicker do; older
amigentd miss such text.

### wait

WAIT holds the channel until something happens on the Amiga, which looks
ten times a second; the line stays quiet meanwhile. arg:

- `1`: a window whose title matches the pattern is open (any screen); with
  `+8` only one that was not open when the wait began. With `+16` as well,
  `y` window addresses (`u32` each) follow the pattern and stand in for
  "open when the wait began": a client that started a program passes the
  windows it saw before, so a window that opened in between still counts. The answer is its
  `W` line, flag `h` when it is on a screen behind the front one.
- `2`: no window matches any more. Empty answer.
- `3`: a row of the front screen's text contains the text, any case. The
  answer is its `L` line.
- `4`: no row contains it any more. Empty answer.

The pattern is an AmigaDOS pattern (`*` works as `#?`), or plain text that
may appear anywhere in the title, as for ACTIVATEWINDOW. At most 3600
seconds; when they run out the status is `2` with the text `timeout`.

### hooks

To see text and debug output amigentd patches graphics.library Text,
RectFill, EraseRect, SetRast, ScrollRaster and ScrollRasterBF,
layers.library DeleteLayer and exec's RawPutChar (as Sashimi does). Each
patch is a small stub in memory of its own: it saves all registers, calls
amigentd while it runs and goes on to the original. When amigentd quits it
puts the vectors back; if a program patched the same function later, the
stub stays in the chain and passes calls through. Stubs are never freed and
the next amigentd takes them over (a semaphore named `amigent hooks 1`).
Only one amigentd at a time records; a second one on another port takes
over once the first is gone. RawPutChar output still reaches the serial
port; DEBUGLOG keeps the last 64 KB. `NOTEXT` and `NODEBUG` leave the
patches out.

### monitor

amigent-monitor shows what the agent does on the Amiga. It opens the public
message port `Amigent.monitor`; while that port is there amigentd sends it
one message per request: EXEC lines, paths of READ, WRITE, DIR, TREE and the
like, WAIT patterns, clicks, keys, typed characters, screen pictures, links
coming and going, and every failure with its text. Without the port this
costs one FindPort per request.
Once a second it also sends kind `K` with four numbers: bytes received and
sent on all links since amigentd started, command links open, and `1` while
a screen link is up.

NOTE (37) adds a line of the client's own, at most 160 bytes: the PC sends
the name of each tool the agent calls. NOTE has no answer, so it costs no
round trip; the next request follows straight behind. SYSINFO says `note=1`
when amigentd understands it; an older amigentd would answer with a refusal,
so clients send NOTE only after seeing that.

A message is an exec `Message` followed by `UBYTE kind`, a pad byte and the
text with a 0 at its end, in one AllocVec block of `mn_Length` bytes. The
monitor frees it with FreeVec and does not reply. Kinds: `A` the agent's
NOTE, `C` a command, `I` mouse and keys, `T` a typed character, `V` the
screen being read, `S` a link, `E` a failure.

## tls

With AmiSSL 5 (`amisslmaster.library` 5 or newer and the libraries of AmiSSL 5.1 to 5.27;
AmiSSL 6 alone does not do) and the file `S:amigent-tls.pem`, the
service also listens on PORT+1 for TLS. Inside it is the same protocol, hello
first, key and command channels included. The file holds the certificate and
its private key, both PEM; an EC key (prime256v1) keeps the handshake quick,
about 0.2 s here. The service never makes keys itself, and doesn't check
clients: the client pins the certificate.

The file is looked at every 10 seconds: when it appears the TLS port opens, when
it changes it is loaded again (connections already open keep the old one), and
when it goes the port closes. Without AmiSSL, or with a file that doesn't load,
there is simply no TLS port; a file that doesn't load is tried again every 10
seconds. It may be written during SETUP: the port opens within about 10 seconds.
Up to eight TLS connections at once.

Each TLS connection is relayed to the plain port on 127.0.0.1, so it counts as
an ordinary connection there.

A handshake that fails leaves its reason in the monitor window and, from 1.9.0,
as one line in `T:amigent-tls.err`: `ssl=` with the number from `SSL_get_error`,
then what OpenSSL's error queue says. The file holds the last failure only.

With `TLSONLY`, while amigentd is not in SETUP mode, a new plain connection from
any address but 127.0.0.1 gets the hello with flag `4` and is closed at once,
whether or not the TLS port is listening. Connections already open stay.
127.0.0.1 stays open: the TLS pump connects there, and so can someone at the
Amiga. In SETUP mode the plain port stays open, so `amigent-setup` can deliver
the certificate; after SETUP_END new plain connections from outside are turned
away. TLS 1.2 and 1.3, as AmiSSL offers them.

So with `TLSONLY` a broken AmiSSL or a broken certificate locks every other
computer out until it is mended at the Amiga itself. The hello still tells which:
without flag `2` AmiSSL does not open; with it, the certificate is missing or
doesn't load. A PC with the certificate pinned reads that hello on the plain
port when PORT+1 refuses it, and sends nothing there, not even the key. To get
back in: install AmiSSL again, or delete
`S:amigent-tls.pem` and run `amigent-repair`, which copies the certificate back
from the Amigent folder. Or start `amigentd SETUP` at the Amiga and run
`amigent-setup` again from the PC.

## arexx

amigentd opens the ARexx port `AMIGENT`; a second copy on another port, while
the first has the name, gets `AMIGENT.<port>`, say `AMIGENT.6811`. No
`rexxsyslib.library`, no port; the rest runs regardless. Commands, any case:

| command | result |
|---|---|
| STATUS | `key=value` lines, see below |
| CLIENTS | a line per connection: kind, address, seconds connected, tab separated |
| VERSION | `amigentd 1.3.0 (06.11.2026)` |
| PAUSE [seconds] | stops screen reading for that long, see [pause](#pause); the seconds left, without a number just those |
| RESUME | ends the pause, `0` |
| ACTIVATEWINDOW pattern | brings the first window whose title matches to the front and gives it the keys; the title, return code 5 when none matched or a menu or pop-up holds Intuition up (see BUSY) |
| TYPE text | types the text through the Amiga's keymap, keys in angle brackets; return code 5 at the first unknown key or character |
| KEY name | presses one key, written as inside the brackets of TYPE |
| BUSY | `menu` while a menu is open, `held` while Intuition holds back new windows (a pop-up left open), empty when neither; the `held` field of [UITREE](#text) |
| HANDS | the [turns](#turns) report, as HANDS 0 answers it |
| TAKE [seconds] [why] | a script on the Amiga takes a turn as `Amiga (ARexx)` with priority 95, taking it over from lower ones (1.8.0); return code 5 if it could not |
| GIVE | gives that turn back |
| ENDTURN | ends whoever's turn it is; `1` if someone had one |
| HANDSOFF, HANDSON | hands off for every AI agent, and on again; the same as the hotkey |
| MARK text | the text and a line feed into the kprintf ring, as if it came from kprintf; the ring's count, 0 when there is no ring (NODEBUG, AmigaOS 4) (1.8.0) |
| HELP | the command names |
| QUIT | `bye`, then amigentd ends as on Ctrl-C |

STATUS: `version`, `protocol`, `port`, `uptime` in seconds, `tls`, `tls_only`,
`setup` and `key` as `on` or `off` (`tls` is on while the TLS port listens,
`key` while a key file is in force), `screen` (0 or 1), `channels`,
`tls_clients`, `pending` (connections that haven't said yet what they are),
`paused` (seconds of screen pause left); from 1.8.0 `turn` (1 while someone has a
turn), `waiting` (how many are in line), `handsoff` and `commodity` (`on` while it
is listed in Exchange).

CLIENTS kinds: `screen`, `channel`, `pending`, and `tls` for each TLS connection
with the address it came from. A TLS connection reaches the plain port through
127.0.0.1, so it shows twice: as `tls` with its real address, and as `screen`
or `channel` with `127.0.0.1`.

ACTIVATEWINDOW takes an AmigaDOS pattern, any case, with `*` as `#?`; plain
text without pattern characters matches any part of the title. Windows are
searched screen by screen, front screen first.

TYPE goes to the active window, as typed at the keyboard, so umlauts come out
as the keymap has them. Keys go in angle brackets: `<return>`, `<enter>` (the
number pad's), `<tab>`, `<esc>`, `<backspace>`, `<del>`, `<space>`, `<help>`,
`<up>` `<down>` `<left>` `<right>`, `<f1>` to `<f10>`, or one character, each
after qualifiers `shift`, `ctrl`, `alt`, `lamiga`, `ramiga` separated by spaces
or `+`: `<ctrl c>`, `<lamiga+q>`, `<shift tab>`. `<<` types a `<`. One pair of
quotes around the whole argument is taken off. Text typed ahead of a program
that is still busy waits in its input as it would from the keyboard.

Results come back with `options results`; an unknown command gives return code
10. The answer comes between two looks at the network, also between two tiles
of a frame going out.

    /* who is on? */
    options results
    address AMIGENT
    'CLIENTS'
    say result

`amigent-status` shows the same in a window and asks again every two seconds:
GadTools, OS 2.04 or newer, any 68000. It needs `rexxsyslib.library` but not
RexxMast. `amigent-status PORT AMIGENT.6811`, or the tool type `PORT=`, watches
a second copy. Esc or the close gadget ends it. With amigentd 1.8.0 it shows whose
turn it is and who waits, and its button (or the H key) switches hands off and on.

## setup

- PUT writes the file in one go. If it can't (no SETUP mode, bad path, disk
  full) the service still reads all the data, answers `1` and removes any half
  written file.
- RUN runs the line like a Shell would, with input and output on `NIL:`. The
  reply is the return code, `255` if the line didn't run at all or SETUP is off.
- SETUP_END leaves SETUP mode and answers `0`. The service keeps running as a
  plain screen service.

### Testing an update candidate

The executable's SELFTEST keyword accepts a 32-character lowercase hex
challenge and prints `amigent-trial/1` followed by that challenge. TRIAL uses
the same challenge. The updater starts it with the production arguments from
S:User-Startup, including KEY. TRIALPORT overrides PORT and TRIALTLS selects
the encrypted transport for a trial over TLS. The trial requires a key, has no
ARexx port or diagnostic hooks, and only serves command-channel compression,
SYSINFO and PING. It exits after a ping or a 90-second serving interval.

A trial sets greeting flag 8 and sends its 32 ASCII challenge bytes after
the greeting. The updater checks both challenge and key-required flag
before sending credentials. It connects to the existing peer address
with the machine's existing TLS policy. SYSINFO returns `trial=<challenge>`.
A regular client should close a trial connection before authentication.

### Ranged reads and verified file replacement

Protocol 6 daemons advertise these extensions individually through SYSINFO.
Clients must check the flags on each new connection. All offsets are unsigned
and all multi-byte integers use network byte order.

| Flag | Request | Successful reply |
| --- | --- | --- |
| `readrange=1` | READ (22), arg 2, x path length, y maximum bytes, w:h starting byte | A normal READ blob, shortened at EOF |
| `appendat=1` | APPEND_AT (51), x path length, y data length, w:h expected offset, followed by path and raw data | Status only |
| `publish=1` | PUBLISH (50), x staging path length, y destination path length, followed by both paths | Status only |

With `appendpack=1`, APPEND_AT also accepts arg 2. The path is followed by a
16-bit compressed length and a raw DEFLATE stream. The offset and uncompressed
length keep their usual meaning. Other daemons receive raw blocks.

APPEND_AT accepts at most 65535 bytes. If a previous attempt wrote some or all
of the block, it compares that prefix before appending the remaining bytes.
A gap, conflicting prefix, or existing tail beyond the block fails. These
requests and PUBLISH are serialized with each other. READ and APPEND_AT
support files up to 4294967295 bytes on handlers exposing that size.

Create a private scratch directory on the destination volume and upload into
a file inside it. Read back a block after a resend and verify the final size
and CRC-32 before PUBLISH. Keep enough free space for the staged file while
the original still exists. PUBLISH preserves protection bits and file comments.
It renames the old file to the staging path with `.old` appended, then renames
the staged file into place. A failed second rename triggers restoration.
When the target cannot be replaced by rename (a program keeps it open, or a
handler that watches it brings it straight back, such as `ENV:Sys/ahi.prefs`
while AHI runs), PUBLISH copies the staged file into the target in place, as
WRITE does, and deletes the staged file. A leftover `.old` file prevents another
publish from overwriting the recovery copy; the uploader deletes it when the
staged file is gone and the target is there, since that publish went through. If interrupted, inspect the scratch directory and destination before
removing either. Filesystem durability across a power loss depends on the
handler. If the new file is in place but the backup cannot be deleted,
PUBLISH succeeds. The uploader reports the remaining directory as a warning.
