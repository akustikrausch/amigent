"""Pack the Amiga side of a release as an .lha archive, on this PC.

Usage: make_release.py [--date YYYY-MM-DD] [--offline] [--on-amiga HOST]
                       [--pack-on-amiga HOST] [--upload]

Writes dist/amigent.lha with an Amigent drawer: amigentd (68020), amigentd.000
(68000) and amigentd.os4 (AmigaOS 4, PowerPC) if built, amigent-status and amigent-monitor if built, the icons,
Amigent-Update, ReadMe, Amigent.guide and the licence. Next to it: the same
archive as amigent-<version>.lha for the GitHub release, amigent.readme for
Aminet, release-notes-<version>.md from CHANGELOG.md and
amigent-<version>-manifest.txt with size, CRC and SHA-256 of every file.

The archive is packed in Python (src/amigent/lzh.py), -lh5- with level 1
headers, OS 'A', the drawer as a path extension and a header CRC: the form the
Amiga's own "LhA -r -x a" writes, which its LhA and UnLHA read. Every file
carries the release date, so the same files and the same date give the same
bytes. The date is --date, else SOURCE_DATE_EPOCH, else the date of the
version in CHANGELOG.md, else the time of the last commit. Afterwards the
archive is unpacked again and every file compared; then scripts/aminet_check.py
checks it for Aminet.

--on-amiga HOST     afterwards lets the Amiga's LhA test and unpack the archive
                    in RAM: and compares every file with the PC's (needs
                    amigentd and LhA in C:)
--pack-on-amiga HOST  packs with LhA on the Amiga, as up to 1.6.0, instead
--upload            after a check without errors, uploads amigent.lha and
                    amigent.readme to Aminet; asks on the terminal first

Aminet wants the version in the readme, not in the file name: uploading
amigent.lha again replaces the last one.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "src" / "amigent" / "amiga" / "bin"
AMIGA = ROOT / "src" / "amigent" / "amiga"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from amigent import __version__, lzh  # noqa: E402

import aminet_check  # noqa: E402
import binaries_current  # noqa: E402

README = f"""Amigent {__version__}

A remote desktop for your real Amiga, like TeamViewer or VNC, and an AI agent
that can work on it, both from a PC or Mac over the home network.
https://github.com/akustikrausch/amigent

This drawer is the Amiga half. The PC or Mac half comes from the internet.

On the Amiga

1. Copy this drawer to the Amiga, for example to RAM:.
2. Double-click amigentd, or run "amigentd SETUP" in a Shell.
   On a plain 68000 take amigentd.000 instead, on AmigaOS 4 amigentd.os4.

On the PC or Mac

3. Paste this into your AI agent (Claude, Codex or any other MCP client):

     Install Amigent from https://github.com/akustikrausch/amigent for me.

   The agent installs the Python package with "pipx install amigent", runs
   amigent-setup, which finds the Amiga on the network, copies amigentd to
   C:, adds it to S:User-Startup and gives it a key, and sets up the
   remote desktop as a program.

   Without an AI agent, in a terminal:

     pipx install amigent
     amigent-setup
     amigent-viewer --install

   The full guide is on the project page above.

Updating from an earlier Amigent: Amigent has two halves, amigentd on the
Amiga and the program on the PC or Mac. Update both. Easiest: paste this
into your AI agent:

     Update Amigent for me, both halves: run "pipx upgrade amigent" on this
     computer, then "amigent-setup --update" for the amigentd on my Amiga.
     Then tell me to restart you, so you get the new tools.

Or by hand:

- From the PC or Mac, both at once: "pipx upgrade amigent", then
  "amigent-setup --update", which puts the new amigentd on the Amiga.
- Or on the Amiga: copy this drawer over, double-click Amigent-Update.
  Then on the PC or Mac: "pipx upgrade amigent".

Afterwards restart the AI app and the remote desktop. Key, certificate and
the start line in S:User-Startup stay; should the new amigentd not start,
the old one starts again. One side alone keeps working as before, the new
features need both. From 1.5.0 on Amigent tells you when a new release is
out and offers the update.

Requirements: AmigaOS 2.04 or newer (encryption needs OS 3.0 and AmiSSL 5),
any CPU from the 68000 on (a Vampire's 68080 runs the plain amigentd), or
AmigaOS 4 on PowerPC (amigentd.os4); a TCP/IP stack with bsdsocket.library. On the PC or Mac: Python 3.10 or newer.

Tool types of the icon: SETUP (accept the first install from the PC),
KEY=<file> (default S:amigent.key), PORT=<n> (default 6801), QUIET, TLSONLY,
NOTEXT (don't note the text programs draw), NODEBUG (no debug log),
ALLOWPOKE (let the agent write memory; off unless given), ALLOWDISKS (let
the agent read disks block by block, for disk maps and images; off unless
given), HANDSKEY=<keys> (the hotkey that keeps every AI agent's hands off,
default ctrl alt h, NONE for none), PRESENCE=<s> (how long the agents
wait after you used the Amiga's mouse or keyboard, default 3), CX_PRIORITY=<n>.

amigent-monitor opens a window that shows, line by line, what the agent
does on this Amiga: the tools it calls, commands, files, clicks and keys,
next to the data rates and totals. Tool types: NAME=<your name> for the
greeting, WIDTH, HEIGHT, LEFT, TOP, FONT, SIZE, NOPISTORM. The window can
be sized and zoomed. Esc or the close gadget ends it, C clears the log.
On a PiStorm with Emu68 it also shows the Emu68 version, the Pi model, the
temperature and whether the Pi is throttled, every ten seconds, and
"unknown" for what it cannot read; P stops and resumes these readings.

amigent-status shows a small window with amigentd's state, its
connections and whose turn it is, refreshed every 2 seconds; its button
(or the H key) keeps the agents' hands off and lets them go on. amigentd is
a commodity: Exchange lists it, inactive means hands off, Remove quits it.
amigentd also answers ARexx on the port AMIGENT: STATUS, CLIENTS, VERSION,
PAUSE, RESUME, ACTIVATEWINDOW, TYPE, KEY, BUSY, HANDS, TAKE, GIVE, ENDTURN,
HANDSOFF, HANDSON, MARK, HELP, QUIT. TAKE <seconds> <why> keeps the agents off
while a script of yours runs, GIVE ends that. PAUSE <seconds> stops all screen reading for that
long, so a test or a benchmark has the CPU to itself; RESUME ends it.
ACTIVATEWINDOW <pattern> brings a window to the front, TYPE <text> types
into it through your keymap (keys in angle brackets: <return>, <ctrl c>),
KEY <name> presses one key, BUSY says whether a menu or a popup holds
Intuition up.

Amigent is free. If you like it, you can support its author:
https://paypal.me/akustikrausch

Licence: MIT, see LICENSE.
"""


# Aminet files from before the archive lost its version number; they go away with
# the next upload. Empty this once Aminet shows only amigent.lha.
REPLACES = ""

AMINET_HEAD = f"""Short:        Remote desktop and AI agent for Amigas
Author:       Andreas Wendorf (Akustikrausch)
Uploader:     akustikrausch@gmail.com (Andreas Wendorf)
Type:         comm/net
Version:      {__version__}
""" + (f"Replaces:     {REPLACES}\n" if REPLACES else "") + """\
Architecture: m68k-amigaos >= 2.0.4; ppc-amigaos >= 4.1.0
Distribution: Aminet
Requires:     a TCP/IP stack with bsdsocket.library, such as Roadshow
"""

AMINET_BODY = """
A REMOTE DESKTOP FOR YOUR REAL AMIGA, LIKE TEAMVIEWER OR VNC

Sit at your PC or Mac and use your Amiga as if it were in front of you: its
screen live in a window, your own mouse and keyboard on it, Amiga keys and
shortcuts on a side panel, files in either direction (drop them on the
window to send them) and one shared clipboard. No VNC server and no extra
software on the Amiga beyond this archive, and it stays quick even on a
7 MHz 68000 behind a plipbox.


AN AI AGENT THAT WORKS ON YOUR AMIGA, THROUGH MCP

An AI agent (Claude, Codex or any other MCP client) takes over the same
way: it runs commands, copies files, installs software and clicks through
programs, while you watch every click in that window and can take over at
any moment. It reads the screen as text where a picture isn't needed, can
take an installation back, explains a guru, sees which drivers really run,
and helps you develop: it builds C programs on the Amiga, reads their debug
output and sets tracepoints in them.

Several agents can share one Amiga and take turns, and you always come
first: while you use the Amiga's mouse and keyboard they wait, and Ctrl Alt
H keeps all of them off until you press it again.

This archive is the Amiga half: amigentd, the small service that does the
work on the Amiga, amigent-status, a window that shows who is connected,
amigent-monitor, a window that shows what the agent is doing,
Amigent-Update for updating an earlier installation, and Amigent.guide, the
help for all of it. The PC or Mac half is a Python package:

    pipx install amigent

or just tell your AI agent: "Install Amigent from
https://github.com/akustikrausch/amigent for me." It then finds the Amiga on
the network and sets everything up from the PC.


NEW IN THIS VERSION

A faster remote desktop
- The Amiga now tells the PC the moment its picture changes, instead of being
  asked again and again. On an accelerated Amiga in a home network the
  picture changes about eight times as often as with 1.8.0 while text
  scrolls, and a new window is complete sooner.
- A plain 68000 at 7 MHz has much more time for its programs while you watch:
  a text that took 45 s to run through a window with 1.8.0 takes 5 s
  (measured in an emulator at that speed).
- Graphics card screens in 15 to 32 bit are compared in the card's own format,
  and only what changed is converted.
- Update both halves: the new way needs 1.9.0 on the Amiga and on the PC.
- Over a thin line, what you type or click shows first even while something
  on the screen moves by itself, as with 1.8.0.
- Screenshots for the AI agent keep all colours of a graphics card screen.
- Programs that paint many labels into an off-screen picture and then copy
  it to their window lose less time to amigentd's screen text.
  With 1.8.0 one such repaint took 35 s on a 14 MHz 68020 (as reported).
  A test program like it needs about a quarter to a third less time per
  repaint than with 1.8.0, on a PiStorm A1200 and in an emulated 14 MHz
  A1200; not yet checked with the reported program or on a real 14 MHz A1200.

On a PiStorm
- amigent-monitor shows the Emu68 version, the Pi model, the temperature
  and whether the Pi is throttled, read only and every ten seconds; what it
  cannot read it shows as "unknown". Temperature and throttling need
  mailbox.resource, which Emu68 1.0.4 does not have. P or NOPISTORM stops it.

When the Amiga hangs
- The remote desktop plays the last pictures before a hang on a timeline, with
  the last change of the picture, the last click, changes of control and the
  moment of the last answer. Gaps are shown as gaps. It needs the recording
  switched on beforehand: ask your AI agent to start the watchdog.
- Keys and text are never recorded, and everything stays on the PC.

Copying files
- From 256 KB on, a file is checked on the Amiga by size and checksum before
  it replaces the old one. If the line drops, repeat the copy and it goes on
  from the part that is already there.

HippoPlayer and Directory Opus
- Your AI agent can play a MOD from the Amiga's disk in a running HippoPlayer,
  and says it plays only when the player itself confirms it.
- It works in the windows of a running Directory Opus 5 through ARexx: open,
  read, select, copy.

Encrypted connections
- amigentd sets up every TLS connection in its own process, and a new
  certificate no longer gets in the way of a connection being set up.
- When an encrypted connection fails, the reason is in the monitor window and
  in T:amigent-tls.err.

Known issue
- CaffeineOS (exec 45.20): a "Recoverable Alert 0100 0023" was reported when
  ScreenMode opens. The cause is not yet known. Start amigentd there with
  NOTEXT NODEBUG; only the screen text and the debug log are missing then.

Thanks to AmanitaHouse for the work on encrypted connections and to reinauer
for the verified file transfers.


TUNED FOR SLOW AMIGAS AND SLOW NETWORKS

Chipset screens go out as the bitplanes the Amiga keeps anyway, graphics card
screens as tiles with their own small palette, and only what changed. Mouse
and keys are carried out at once, even while a picture is still on its way.

  68000 at 7 MHz, 640x256:  whole screen 0.6-1.0 s, unchanged 80 ms,
                            under 10% of the CPU while the PC watches
  68020 at 14 MHz:          whole screen 0.1 s, 2-3% of the CPU
  1920x1080 RTG on a plipbox (about 50 KB/s), in 256 colours:
                            first picture 1.9 s, a typed line 0.2 s,
                            unchanged 7 ms


INSTALLATION

1. Unpack the archive, e.g.  LhA x amigent.lha RAM:
2. Double-click amigentd (amigentd.000 on a plain 68000, amigentd.os4 on
   AmigaOS 4), or in a Shell:
       RAM:Amigent/amigentd SETUP
3. On the PC or Mac: pipx install amigent, then amigent-setup.
   It copies amigentd to C:, adds it to S:User-Startup and gives it a key.
4. For the remote desktop alone, no AI agent needed: amigent-viewer --install
   puts Amigent into the Start menu (Windows) or Applications (macOS).

A Vampire's 68080 runs the plain amigentd. Tool types and Shell arguments:
SETUP, KEY=<file>, PORT=<n>, QUIET, TLSONLY, ALLOWPOKE, ALLOWDISKS,
HANDSKEY=<keys>, PRESENCE=<s>, CX_PRIORITY=<n>. amigentd answers ARexx on the
port AMIGENT (STATUS, CLIENTS, VERSION, PAUSE, RESUME, ACTIVATEWINDOW, TYPE,
KEY, BUSY, HANDS, TAKE, GIVE, ENDTURN, HANDSOFF, HANDSON, MARK, HELP, QUIT).


UPDATING FROM AN EARLIER AMIGENT

Amigent has two halves, amigentd on the Amiga and the program on the PC or
Mac. Update both. Easiest: paste this into your AI agent:

  Update Amigent for me, both halves: run "pipx upgrade amigent" on this
  computer, then "amigent-setup --update" for the amigentd on my Amiga.
  Then tell me to restart you, so you get the new tools.

By hand, from the PC or Mac, both at once: pipx upgrade amigent, then
amigent-setup --update. Or on the Amiga: unpack the archive, double-click
Amigent-Update in its drawer, then run pipx upgrade amigent on the PC.

Afterwards restart the AI app and the remote desktop. Key, certificate and
the start line in S:User-Startup stay. Should the new amigentd not start, the
old one starts again. One side alone keeps working as before; the new
features need both. From 1.5.0 on Amigent tells you when a new release is
out and offers the update.


REQUIREMENTS

AmigaOS 2.04 or newer, any CPU from the 68000 on, or AmigaOS 4 on PowerPC; a
network connection (a plipbox on the parallel port is enough). Encrypted
connections need OS 3.0 and AmiSSL 5 (5.1 or newer; with AmiSSL 6, install
AmiSSL 5.27 as well). Updating on the Amiga needs ARexx (RexxMast). On the PC:
Windows, macOS or Linux with Python 3.10 or newer.


SECURITY

amigentd asks every connection for a key that amigent-setup creates, and with
AmiSSL it encrypts the connection with TLS, pinned to the certificate made for
this Amiga. Reading disks block by block stays off until it is allowed with
amigent-setup --allow-disks. Keep it in your home network; do not open its
port to the internet.


Source, documentation and the wire protocol:
https://github.com/akustikrausch/amigent

Amigent is free. If you like it, you can support its author:
https://paypal.me/akustikrausch

Licence: MIT.
"""


# The same help as an AmigaGuide document, for MultiView. Lines stay short: the
# guide is also read on a 640 pixel Workbench.
GUIDE_NODES = [
    ("MAIN", f"Amigent {__version__}", """
@{b}Amigent@{ub}: a remote desktop for your real Amiga, and an AI agent that
can work on it, both from a PC or Mac over the home network.

This drawer is the Amiga half. The PC or Mac half is a Python package
that comes from the internet.

  @{" Installation       " link INSTALL}  the first time
  @{" Updating           " link UPDATE}  from an earlier Amigent
  @{" amigentd           " link AMIGENTD}  tool types and Shell arguments
  @{" ARexx              " link AREXX}  the port AMIGENT
  @{" amigent-monitor    " link MONITOR}  watch what the agent does
  @{" amigent-status     " link STATUS}  who is connected
  @{" Turns and hands off" link TURNS}  several agents, and you first
  @{" What the agent does" link AGENT}  and what is new
  @{" If it doesn't work " link TROUBLE}  the usual causes
  @{" Requirements       " link NEEDS}
  @{" Security           " link SECURITY}
  @{" Donate             " link DONATE}  support the author
  @{" Licence            " link LICENCE}

Source, the full guide and the wire protocol:
https://github.com/akustikrausch/amigent
"""),
    ("INSTALL", "Installation", """
@{b}On the Amiga@{ub}

1. Copy this drawer to the Amiga, for example to RAM:.
2. Double-click amigentd, or run "amigentd SETUP" in a Shell.
   On a plain 68000 take amigentd.000 instead, on AmigaOS 4 amigentd.os4.

It now waits for the PC. Nothing is installed yet.

@{b}On the PC or Mac@{ub}

3. Paste this into your AI agent (Claude, Codex or any other MCP
   client):

     Install Amigent from https://github.com/akustikrausch/amigent
     for me.

   The agent installs the Python package, finds the Amiga on the
   network, copies amigentd to C:, adds it to S:User-Startup, gives it
   a key and sets up the remote desktop as a program.

   Without an AI agent, in a terminal:

     pipx install amigent
     amigent-setup
     amigent-viewer --install

After that amigentd starts with the Amiga, and this drawer is no longer
needed, except for @{"amigent-monitor" link MONITOR} and @{"amigent-status" link STATUS}.
"""),
    ("UPDATE", "Updating from an earlier Amigent", """
Amigent has two halves, amigentd on the Amiga and the program on the PC
or Mac. Update both. Easiest: paste this into your AI agent:

  Update Amigent for me, both halves: run "pipx upgrade amigent" on
  this computer, then "amigent-setup --update" for the amigentd on my
  Amiga. Then tell me to restart you, so you get the new tools.

@{b}By hand, from the PC or Mac@{ub}

  pipx upgrade amigent
  amigent-setup --update

@{b}By hand, on the Amiga@{ub}

Double-click Amigent-Update in this drawer (it needs ARexx, RexxMast).
Then run "pipx upgrade amigent" on the PC or Mac.

Afterwards restart the AI app and the remote desktop. Key, certificate
and the start line in S:User-Startup stay. Should the new amigentd not
start, the old one starts again; the update waits up to a minute and a
half for the network port to become free.

One side alone keeps working as before; the new features need both.
From 1.5.0 on Amigent tells you when a new release is out and offers
the update.
"""),
    ("AMIGENTD", "amigentd", """
amigentd is the small service that does the work on the Amiga. Setup
copies it to C: and starts it from S:User-Startup.

Tool types of the icon, and the same words as Shell arguments:

  @{b}SETUP@{ub}        accept the first installation from the PC
  @{b}KEY=<file>@{ub}   the key file, default S:amigent.key
  @{b}PORT=<n>@{ub}     the TCP port, default 6801 (TLS on the next one)
  @{b}QUIET@{ub}        no output
  @{b}TLSONLY@{ub}      only encrypted connections from other computers
  @{b}ALLOWPOKE@{ub}    let the agent write memory (off unless given)
  @{b}ALLOWDISKS@{ub}   let the agent read disks block by block (off unless given)
  @{b}HANDSKEY=<keys>@{ub}  the hands-off hotkey, default ctrl alt h,
               NONE for none (see @{"Turns" link TURNS})
  @{b}PRESENCE=<s>@{ub} how long agents wait after you used the mouse
               or keyboard, default 3, 0 off
  @{b}CX_PRIORITY=<n>@{ub}  its priority among the commodities

Ctrl-C ends it, and so does QUIT on its @{"ARexx port" link AREXX},
and Remove in Exchange.

amigentd.000 is the build for a plain 68000. A Vampire's 68080 runs the
plain amigentd.

amigentd.os4 is the native build for AmigaOS 4. Screen text, the debug
log, tracepoints and mouse input through the port's hardware are not in
it yet; the agent looks at pictures there instead.
"""),
    ("AREXX", "ARexx", """
amigentd answers on the port @{b}AMIGENT@{ub}:

  STATUS                   one line on its state
  CLIENTS                  who is connected
  VERSION                  name, version and date
  PAUSE <seconds>          stop all screen reading for that long, so a
                           test or a benchmark has the CPU to itself
  RESUME                   end the pause
  ACTIVATEWINDOW <pattern> bring a window to the front
  TYPE <text>              type into it through your keymap; keys in
                           angle brackets: <return>, <ctrl c>
  KEY <name>               press one key
  BUSY                     whether a menu or a popup holds Intuition up
  HANDS                    whose turn it is, who waits
  TAKE <seconds> <why>     keep the agents off while your script runs
  GIVE                     end that turn
  ENDTURN                  end whoever's turn it is
  HANDSOFF, HANDSON        every agent's hands off, and on again
  MARK <text>              a line into the debug log, as from kprintf
                           (not on AmigaOS 4)
  HELP                     this list
  QUIT                     end amigentd

From a Shell:  rx "address AMIGENT; 'STATUS'; say result"
"""),
    ("MONITOR", "amigent-monitor", """
A window that shows, line by line, what the agent does on this Amiga:
the tools it calls, commands, files, clicks and keys, next to the data
rates, totals and free memory.

Tool types: NAME=<your name> for the greeting, WIDTH, HEIGHT, LEFT, TOP,
FONT, SIZE, NOPISTORM. The window can be sized and zoomed. Esc or the
close gadget ends it, C clears the log, P stops or resumes the PiStorm
readings.

@{b}PiStorm@{ub}
On a PiStorm with Emu68 the side panel shows the Emu68 version, the Pi
model, the temperature, and whether the Pi is throttled, short of voltage
or at its temperature limit: now, earlier (since power on) or no. It only
reads, through Emu68's devicetree.resource and mailbox.resource. Without
mailbox.resource temperature and throttling say "unknown"; without Emu68
the section says "not found". It reads every ten seconds at most, only
while the section is on the front screen, and not with NOPISTORM.

While the agent measures how windows move, the monitor stays still, so
it doesn't spoil the measurement; the PiStorm readings wait as well.
"""),
    ("STATUS", "amigent-status", """
A small window with amigentd's state, its connections and whose turn
it is, refreshed every 2 seconds. Its button, or the H key, keeps the
agents' hands off and lets them go on again. Tool type: PORT=<name> of
the ARexx port to watch, default AMIGENT.
"""),
    ("TURNS", "Turns and hands off", """
Several AI agents, a remote desktop and you can share one Amiga.

@{b}Looking is always free@{ub}: pictures, screen text, reading files,
the task list. What changes something - mouse, keys, commands,
writing files - asks whose turn it is.

@{b}An agent takes a turn@{ub} for some seconds when it must not be
disturbed, an install or a test run, and says why. The others wait in
line, by priority and then by waiting time, and are told who has the
Amiga, for how long and why. A turn ends by itself.

@{b}You come first.@{ub} amigentd tells your own mouse and keyboard from
the agents' input. While you use them, and PRESENCE seconds after,
the agents wait. The same holds for the remote desktop on the PC.

@{b}Hands off@{ub}: press Ctrl Alt H (HANDSKEY) and every agent keeps
off until you press it again. Pause agents in the remote desktop,
the button in @{"amigent-status" link STATUS}, Amigent made inactive
in Exchange and ARexx HANDSOFF do the same. A small window on the
Amiga says so.

@{b}Your own scripts@{ub} can keep the agents off while they run:

  rx "address AMIGENT 'TAKE 600 nightly backup'"
  ...
  rx "address AMIGENT 'GIVE'"
"""),
    ("AGENT", "What the agent does", """
Through the remote desktop you use the Amiga yourself from the PC or
Mac: live screen, mouse, keyboard, files in both directions, one
clipboard.

An AI agent (Claude, Codex or any other MCP client) works the same way,
while you watch: it runs commands, copies files, installs software and
can take an installation back, clicks through programs, reads the
screen as text, fetches programs from Aminet, and builds and tests C
programs on the Amiga.

@{b}New in this version@{ub}

- The remote desktop is quicker: the Amiga tells the PC when its picture
  changes. Needs 1.9.0 on both sides.
- A 68000 keeps much more time for its programs while you watch.
- The remote desktop plays the last pictures before a hang on a
  timeline: last change, last click, changes of control, last answer.
  The watchdog has to run beforehand; ask your AI agent to start it.
- Files from 256 KB on are checked before they replace the old one, and
  a copy that broke off goes on when it is repeated.
- The AI agent can play a MOD in a running HippoPlayer and work in the
  windows of a running Directory Opus 5.
- Every encrypted connection is set up in its own process.
- When an encrypted connection fails, the reason is in the monitor
  window and in T:amigent-tls.err.
- amigent-monitor shows the PiStorm: Emu68 version, Pi model,
  temperature and throttling (see @{"amigent-monitor" link MONITOR}).
  With Emu68 1.0.4 the last two say "unknown".
- Programs that paint many labels into an off-screen picture and copy
  it to their window lose less time to the screen text.

All tools are listed in the guide on the project page.
"""),
    ("TROUBLE", "If it doesn't work", """
@{b}The PC doesn't find the Amiga@{ub}
Is the TCP/IP stack running, and does the Amiga have an address? Ping
it from the PC. Then give the address: amigent-setup <address>.

@{b}"refused the key"@{ub}
The key on the PC and S:amigent.key on the Amiga differ. Run
"amigentd SETUP" on the Amiga and amigent-setup on the PC again.

@{b}The remote desktop keeps trying@{ub}
The page and the terminal say why. If small things work but a whole
screen never arrives, the network driver drops large packets.

@{b}A new window doesn't open@{ub}
A menu or a popup is open and holds Intuition up. Press Esc.

@{b}After an update the new tools are missing@{ub}
Restart the AI app; it reads the list of tools when it starts.

@{b}A disk map or backup says it is not allowed@{ub}
Reading disks block by block is off until you allow it on the PC with
"amigent-setup --allow-disks". It adds ALLOWDISKS to the start line.

@{b}The agent says it is not its turn, or "hands off"@{ub}
Another agent has a turn, or someone pressed the hands-off key. ARexx
HANDS or amigent-status tell who; Ctrl Alt H again lets the agents
go on. See @{"Turns" link TURNS}.

@{b}The agent sees no screen text on AmigaOS 4@{ub}
The native build doesn't record it yet; the agent takes pictures there.

@{b}"Recoverable Alert 0100 0023" when ScreenMode opens@{ub}
Seen on CaffeineOS (exec 45.20), not yet understood. Start amigentd
there with NOTEXT NODEBUG; you lose only the screen text and the
debug log.

@{b}The Amiga froze or restarted@{ub}
Ask the agent what happened: amigentd keeps a flight recorder of the
last minutes, and the agent reads it after the restart.

More in the FAQ on the project page.
"""),
    ("NEEDS", "Requirements", """
AmigaOS 2.04 or newer, any CPU from the 68000 on, or AmigaOS 4 on
PowerPC; a network connection with a TCP/IP stack that has
bsdsocket.library (a plipbox on the parallel port is enough).
Encrypted connections need OS 3.0 and AmiSSL 5 (5.1 or newer; with
AmiSSL 6, install AmiSSL 5.27 as well).
Amigent-Update needs ARexx (RexxMast).

On the PC or Mac: Windows, macOS or Linux with Python 3.10 or newer.
"""),
    ("SECURITY", "Security", """
amigentd asks every connection for a key that amigent-setup creates,
and with AmiSSL it encrypts the connection with TLS, pinned to the
certificate made for this Amiga. With TLSONLY it takes nothing else
from other computers.

Keep it in your home network; do not open its port to the internet.
"""),
    ("DONATE", "Donate", """
Amigent is free. If you like it, you can support its author:

  https://paypal.me/akustikrausch
"""),
    ("LICENCE", "Licence", """
MIT, see the file LICENSE in this drawer.

Andreas Wendorf (Akustikrausch)
https://github.com/akustikrausch/amigent
"""),
]


def amiga_guide(date: str, version: str = __version__) -> str:
    """The AmigaGuide document; date as in a version string, 18.11.2026."""
    out = ["@database Amigent.guide", f"@$VER: Amigent.guide {version} ({date})",
           "@author Andreas Wendorf", "@remark made by scripts/make_release.py", ""]
    for name, title, body in GUIDE_NODES:
        out += [f'@node {name} "{title}"', *([] if name == "MAIN" else ['@toc MAIN']), body.strip("\n"), "@endnode", ""]
    text = "\n".join(out)
    assert all(len(line) <= 100 for line in text.splitlines()), "keep guide lines short"
    return text


def aminet_readme() -> str:
    text = AMINET_HEAD + AMINET_BODY
    short = text.splitlines()[0].split(":", 1)[1].strip()
    assert len(short) <= 40, "Aminet allows 40 characters in Short:"
    assert all(len(line) <= 78 for line in text.splitlines()), "keep readme lines short"
    return text


DRAWER = "Amigent"
ARCHIVE = "amigent.lha"
SCRIPT = 0x40  # the s bit: a Shell script that runs by its name
PROTECT = {"Amigent-Update": SCRIPT}
COMMENTS: dict[str, str] = {}  # file comments (filenotes), by name in the drawer


def release_date(given: str | None = None, root: Path = ROOT, version: str = __version__) -> tuple:
    """(year, month, day, hour, minute, second) that every file in the archive carries."""
    if given:
        when = datetime.datetime.fromisoformat(given)
        return when.timetuple()[:6] if len(given) > 10 else (when.year, when.month, when.day, 12, 0, 0)
    if os.environ.get("SOURCE_DATE_EPOCH", "").isdigit():
        when = datetime.datetime.fromtimestamp(int(os.environ["SOURCE_DATE_EPOCH"]), datetime.timezone.utc)
        return when.timetuple()[:6]
    log = (root / "CHANGELOG.md").read_text(encoding="utf-8") if (root / "CHANGELOG.md").exists() else ""
    match = re.search(rf"^## {re.escape(version)} \((\d{{4}})-(\d{{2}})-(\d{{2}})\)", log, re.M)
    if match:
        return (*(int(g) for g in match.groups()), 12, 0, 0)
    try:
        stamp = subprocess.run(["git", "-C", str(root), "log", "-1", "--format=%ct"], capture_output=True,
                               text=True, check=True).stdout.strip()
        when = datetime.datetime.fromtimestamp(int(stamp), datetime.timezone.utc)
        return when.timetuple()[:6]
    except (OSError, ValueError, subprocess.CalledProcessError):
        raise SystemExit("No release date: give --date YYYY-MM-DD.") from None


def release_entries(date: tuple, bin_dir: Path = BIN, amiga: Path = AMIGA, root: Path = ROOT) -> list:
    """What goes into the archive, in the order LhA lists it: the drawer icon, then the drawer."""
    files = {"amigentd": bin_dir / "amigentd", "amigentd.info": bin_dir / "amigentd.info",
             "LICENSE": root / "LICENSE"}
    for name in ("amigent-status", "amigent-monitor"):
        if (bin_dir / name).exists():
            files[name] = bin_dir / name
            files[f"{name}.info"] = bin_dir / f"{name}.info"
    for name in ("amigentd.000", "amigentd.os4"):
        if (bin_dir / name).exists():
            files[name] = bin_dir / name
            files[f"{name}.info"] = bin_dir / "amigentd.info"
    for name in ("Amigent-Update", "Amigent-Update.info", "amigent-update.rexx", "Amigent.guide.info"):
        files[name] = amiga / name
    data = {name: path.read_bytes() for name, path in files.items()}
    data["ReadMe"] = README.encode("iso-8859-1")
    data["Amigent.guide"] = amiga_guide("%02d.%02d.%04d" % (date[2], date[1], date[0])).encode("iso-8859-1")
    stale = binaries_current.problems(bin_dir) if bin_dir == BIN else []
    if stale:
        raise SystemExit("Not packed: a prebuilt program is not built from its current source.\n  "
                         + "\n  ".join(stale))
    entries = [lzh.Entry(f"{DRAWER}.info", (bin_dir / "Amigent.info").read_bytes(), date)]
    for name in sorted(data, key=str.lower):
        entries.append(lzh.Entry(f"{DRAWER}/{name}", data[name], date, PROTECT.get(name, 0), COMMENTS.get(name, "")))
    return entries


def verify(archive: bytes, entries: list) -> list[str]:
    """Unpack the archive again and compare every file, its date, bits and comment; the problems."""
    problems = []
    want = {e.path: e for e in entries}
    seen = []
    for m in lzh.members(archive):
        seen.append(m.name)
        e = want.get(m.name)
        if e is None:
            problems.append(f"{m.name}: not asked for")
            continue
        try:
            body = lzh.unpack(m.method, m.body, m.size)
        except (ValueError, IndexError) as exc:
            problems.append(f"{m.name}: does not unpack ({exc})")
            continue
        if body != e.data:
            problems.append(f"{m.name}: unpacks to other bytes")
        if lzh.crc16(body) != m.crc:
            problems.append(f"{m.name}: CRC")
        if m.stamp != lzh.dos_time(e.stamp) or m.attr != e.protection or m.comment != e.comment or m.os != "A":
            problems.append(f"{m.name}: date, protection, comment or OS differ")
    if seen != [e.path for e in entries]:
        problems.append(f"members {seen} instead of {[e.path for e in entries]}")
    return problems


def protection_text(bits: int) -> str:
    flags = "".join(c if bits & 1 << (7 - i) else "-" for i, c in enumerate("hspa"))
    return flags + "".join("-" if bits & 1 << (3 - i) else c for i, c in enumerate("rwed"))


def manifest(entries: list, archive: bytes, readme: bytes, date: tuple, version: str = __version__) -> str:
    lines = [f"# Amigent {version}: {ARCHIVE}, every file dated "
             "%04d-%02d-%02d %02d:%02d:%02d" % date,
             "# size  crc16  protection  sha256  path"]
    for e in entries:
        lines.append(f"{len(e.data):7d}  {lzh.crc16(e.data):04x}  {protection_text(e.protection)}  "
                     f"{hashlib.sha256(e.data).hexdigest()}  {e.path}" + (f"  ({e.comment})" if e.comment else ""))
    lines.append(f"# {len(entries)} files, {sum(len(e.data) for e in entries)} bytes")
    for name, data in ((ARCHIVE, archive), (f"amigent-{version}.lha", archive), ("amigent.readme", readme)):
        lines.append(f"{len(data):7d}  ----  --------  {hashlib.sha256(data).hexdigest()}  {name}")
    return "\n".join(lines) + "\n"


def release_notes(version: str = __version__, root: Path = ROOT) -> str:
    """The GitHub release text: the version's section of CHANGELOG.md under a title."""
    log = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(version)}\b.*?\n(.*?)(?=^## |\Z)", log, re.M | re.S)
    if not match:
        raise SystemExit(f"CHANGELOG.md has no section for {version}.")
    return f"# Amigent {version}\n\n{match.group(1).strip()}\n"


def build(out: Path, date: tuple) -> tuple[list, bytes]:
    """Make and check the archive and write everything into out; (entries, archive)."""
    entries = release_entries(date)
    archive = lzh.pack(entries)
    problems = verify(archive, entries)
    if problems:
        raise SystemExit("The archive does not unpack to what went in:\n  " + "\n  ".join(problems))
    write(out, entries, archive, date)
    return entries, archive


def write(out: Path, entries: list, archive: bytes, date: tuple) -> None:
    out.mkdir(parents=True, exist_ok=True)
    readme = aminet_readme().encode("iso-8859-1")
    (out / ARCHIVE).write_bytes(archive)
    (out / f"amigent-{__version__}.lha").write_bytes(archive)
    (out / "amigent.readme").write_bytes(readme)
    (out / f"release-notes-{__version__}.md").write_text(release_notes(), encoding="utf-8", newline="\n")
    (out / f"amigent-{__version__}-manifest.txt").write_text(manifest(entries, archive, readme, date),
                                                               encoding="utf-8", newline="\n")


def pack_on_amiga(host: str, entries: list) -> bytes:
    """The archive packed by LhA on the Amiga from the same files, as up to 1.6.0."""
    from amigent.channel import Commands
    ctl = Commands(host, timeout=120)
    stage = "RAM:amigent-release"
    ctl.exec(f"Delete >NIL: {stage} ALL QUIET")
    ctl.makedir(stage)
    ctl.makedir(f"{stage}/{DRAWER}")
    for e in entries:
        ctl.write_file(f"{stage}/{e.path}", e.data)
    result = ctl.exec(f"LhA -r -x -q a {stage}/{ARCHIVE} {DRAWER} {DRAWER}.info", cd=stage, timeout=120)
    if result.rc > 5:
        raise SystemExit(f"LhA said {result.rc}:\n{result.output}")
    data = ctl.read_file(f"{stage}/{ARCHIVE}")
    ctl.exec(f"Delete >NIL: {stage} ALL QUIET")
    return data


def check_on_amiga(host: str, archive: bytes, entries: list, ctl=None) -> list[str]:
    """The Amiga's LhA tests and unpacks the PC's archive; every file is compared. The problems."""
    if ctl is None:
        from amigent.channel import Commands
        ctl = Commands(host, timeout=120)
    stage = "RAM:amigent-check"
    ctl.exec(f"Delete >NIL: {stage} ALL QUIET")
    ctl.makedir(stage)
    ctl.write_file(f"{stage}/{ARCHIVE}", archive)
    problems = []
    tested = ctl.exec(f"LhA -q t {stage}/{ARCHIVE}", cd=stage, timeout=120)
    if tested.rc > 0:
        problems.append(f"LhA t said {tested.rc}: {tested.output.strip()[-300:]}")
    unpacked = ctl.exec(f"LhA -q x {stage}/{ARCHIVE} {stage}/", cd=stage, timeout=120)
    if unpacked.rc > 0:
        problems.append(f"LhA x said {unpacked.rc}: {unpacked.output.strip()[-300:]}")
    for e in entries:
        try:
            if ctl.read_file(f"{stage}/{e.path}") != e.data:
                problems.append(f"{e.path}: other bytes on the Amiga")
        except Exception as exc:  # noqa: BLE001 - a missing file is a finding, whatever the error
            problems.append(f"{e.path}: not unpacked ({exc})")
    ctl.exec(f"Delete >NIL: {stage} ALL QUIET")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack the Amiga side of a release.",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--date", help="release date YYYY-MM-DD (or with THH:MM:SS) for every file")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="where the files go (dist/)")
    parser.add_argument("--offline", action="store_true", help="the Aminet check does not ask aminet.net")
    parser.add_argument("--on-amiga", metavar="HOST", help="let the Amiga's LhA test and unpack the archive")
    parser.add_argument("--pack-on-amiga", metavar="HOST", help="pack with LhA on the Amiga instead")
    parser.add_argument("--upload", action="store_true", help="upload to Aminet after a passing check")
    args = parser.parse_args(argv)
    out = Path(args.out)
    date = release_date(args.date)
    if args.pack_on_amiga:
        entries = release_entries(date)
        archive = pack_on_amiga(args.pack_on_amiga, entries)
        problems = verify(archive, entries)
        if any("other bytes" in p or "not asked" in p for p in problems):
            raise SystemExit("The Amiga's archive does not unpack to what went in:\n  " + "\n  ".join(problems))
        write(out, entries, archive, date)
    else:
        entries, archive = build(out, date)
    print(f"{out / ARCHIVE} ({len(archive)} bytes, {len(entries)} files, dated "
          "%04d-%02d-%02d %02d:%02d)" % date[:5])
    print(f"  amigent-{__version__}.lha for GitHub, amigent.readme, release-notes-{__version__}.md, "
          f"amigent-{__version__}-manifest.txt")
    if args.on_amiga:
        problems = check_on_amiga(args.on_amiga, archive, entries)
        print("On the Amiga: " + ("LhA tested and unpacked every file alike" if not problems
                                  else "\n  " + "\n  ".join(problems)))
        if problems:
            return 1
    print("\nAminet check:")
    ok = aminet_check.report(aminet_check.run(out, offline=args.offline))
    if args.upload:
        if not ok:
            print("The check found errors; not uploaded.")
            return 1
        return 0 if aminet_check.upload(out) else 1
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
