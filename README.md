```
     _____            .__                            __
    /  _  \    _____  |__|   ____    ____    ____  _/  |_
   /  /_\  \  /     \ |  |  / ___\ _/ __ \  /    \ \   __\
  /    |    \|  Y Y  \|  | / /_/  >\  ___/ |   |  \ |  |
  \____|__  /|__|_|  /|__| \___  /  \___  >|___|  / |__|
          \/       \/     /_____/       \/      \/

     complete remote control for a real Amiga, by AI or manually
            tuned for slow Amigas and slow networks
```

<p align="center"><img src="https://raw.githubusercontent.com/akustikrausch/amigent/main/src/amigent/web/icon.png" width="96" alt="Amigent icon"></p>

Amigent connects your PC or Mac to your real Amiga over the home network.

## Set up in three steps

**1. On the Amiga:** copy [`amigentd`](https://github.com/akustikrausch/amigent/blob/main/src/amigent/amiga/bin/amigentd)
over (`amigentd.000` on a 68000, `amigentd.os4` on AmigaOS 4) and start it with `amigentd SETUP` in a Shell.

**2. On the PC or Mac:** paste this into your AI agent:

    Install Amigent for me: run "pipx install amigent" (if pipx or Python 3.10
    or newer is missing, install them first: Windows winget, macOS Homebrew,
    Linux the package manager). Then run amigent-setup; it finds my Amiga on
    the network by itself. Register the MCP server "amigent" with the command
    amigent-server, and run amigent-viewer --install so the remote desktop
    shows up as a program. Tell me if you need to be restarted.

**3. Ask for something:** "Open the remote desktop", or "Install the newest
HippoPlayer from Aminet".

The details, and the way without an AI agent, are under [Installation](#installation).

## What it does

Once connected, you can:

- **let an AI agent do the work**, for example Claude Code or Codex: install
  software, update programs, change settings, copy files, click through
  programs. Just tell it what you want.
- **use the Amiga yourself from your computer**, as a remote desktop like
  TeamViewer or VNC: a window with the live screen, your own mouse and
  keyboard, file transfer and a shared clipboard.
- **and both of these quickly, even on a slow machine.** Amigent is tuned for
  slow Amigas and slow networks: a 7 MHz 68000 sends its whole screen in
  under a second, and over a plipbox a click shows its result in a fraction of a second.
  On a fast Amiga in a home network the picture follows as things move.
  [How it stays fast](https://github.com/akustikrausch/amigent#made-for-slow-machines-and-slow-wires).

Both at the same time: you see every click the agent makes and can take over at
any moment. You always come first: while you use the Amiga's own mouse and keyboard,
or the remote desktop, the agents wait, and one key on the Amiga stops them all.

![The remote desktop with a Shell on the Workbench screen and the keyboard panel](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/viewer.png)

Programs that open their own screen, such as SysInfo on the chipset next to a
graphics-card Workbench, show up as they are. The screen menu at the top brings
any screen to the front, from the PC.

![SysInfo on its own chipset screen in the remote desktop, dark appearance, with the screen menu open](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/screens.png)

## How it fits together

```mermaid
flowchart LR
    subgraph PC["PC or Mac"]
        agent["AI agent<br/>(Claude Code, Codex, ...)"] -- MCP --> server["amigent-server"]
        you["you"] --> viewer["remote desktop<br/>amigent-viewer"]
    end
    subgraph Amiga["Amiga"]
        daemon["amigentd"] --> os["screen, mouse and keys,<br/>files, Shell, ARexx"]
        daemon --> monitor["amigent-monitor<br/>(what the agent does)"]
    end
    server -- "home network<br/>key, TLS" --> daemon
    viewer -- "home network" --> daemon
```

One small program on the Amiga, `amigentd`, does what the PC asks: it sends
the screen, moves the mouse, types, runs commands and copies files. On the PC,
`amigent-server` gives an AI agent its tools, and the remote desktop shows the
screen to you. Both can work at once.

## Installation

### On the Amiga

**1.** Copy [`amigentd`](https://github.com/akustikrausch/amigent/blob/main/src/amigent/amiga/bin/amigentd) to the Amiga (`amigentd.000` on a
68000, `amigentd.os4` on AmigaOS 4), or unpack the archive from the
[releases](https://github.com/akustikrausch/amigent/releases).

**2.** Start it with `amigentd SETUP` in a Shell, or double-click its icon.

### On the PC or Mac

**3.** Give your AI agent the prompt from [step 2 above](#set-up-in-three-steps).
The agent sets up the Amiga over the network; from then on amigentd starts
with it.

**Windows:** Amigent appears in the Start menu. For an encrypted connection
`openssl` is needed, which comes with Git for Windows.

**macOS:** Amigent appears in `~/Applications`. On its first start, allow it
access to the local network, or it cannot reach the Amiga. Cmd is the right
Amiga key.

**Linux:** there is no program entry; start the remote desktop with
`amigent-viewer`.

Without an AI agent: see the [manual installation](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#manual-installation).

### Updating

Amigent has two halves, amigentd on the Amiga and the program on your PC or
Mac. Update both; either order works.

Paste this into your AI agent:

    Update Amigent for me, both halves: run "pipx upgrade amigent" on this
    computer, then "amigent-setup --update" for the amigentd on my Amiga.
    Then tell me to restart you, so you get the new tools.

Or in a terminal:

    pipx upgrade amigent
    amigent-setup --update

Then restart your AI app and the remote desktop, so they run the new version.

At the Amiga instead: unpack the new archive from the
[releases](https://github.com/akustikrausch/amigent/releases) or Aminet and
double-click *Amigent-Update* in its drawer, then update the PC as above.

Amigent tells you itself when a new release is out, at most once a day, and
updates both halves once you agree. It only asks PyPI for the version list;
`AMIGENT_NO_UPDATE_CHECK=1` switches it off.

Key, encryption and the start line stay as they are. One side alone keeps
working as before; the new features need both.

## What you need

- An Amiga with AmigaOS 2.04 or newer, any CPU from the 68000 on, or AmigaOS 4 on
  PowerPC ([what its build leaves out](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#amigaos-4)), a network connection
  (a plipbox on the parallel port is enough) and a TCP/IP stack such as Roadshow.
  An encrypted connection needs OS 3.0 and AmiSSL 5 (5.1 or newer; with AmiSSL 6,
  install AmiSSL 5.27 as well, the two live side by side); updating at the
  Amiga itself needs ARexx (RexxMast).
- A PC or Mac with Windows, macOS or Linux and Python 3.10 or newer.

## What you can ask for

    "Check which programs on the Amiga are outdated."
    "Install the game from my Downloads folder and add it to the Games menu."
    "Copy the demo to the Amiga and start it."
    "Open the remote desktop."
    "Install the newest HippoPlayer from Aminet, so I can take it back if it doesn't work."
    "Build my program, run it on the Amiga and show me its debug output."
    "Keep the last pictures while I try this program, it may freeze the Amiga."
    "The Amiga froze. What was it?"
    "Play the MOD Work:Music/intro.mod in HippoPlayer."
    "Copy the files I selected in Directory Opus to the other window."
    "Which AHI driver is really loaded?"
    "Find out whether my program leaks memory."
    "Windows stutter when I drag them. Find out what holds things up."
    "Is the Pi in my PiStorm too hot, and which Emu68 does it run?"
    "Back up my boot partition to the PC."
    "Is the Amiga slower since I installed the new driver?"

## Made for slow machines and slow wires

Most of the work in Amigent went into making a slow Amiga on a slow network
feel quick, for the AI agent and for you at the mouse:

- **The screen travels as the Amiga keeps it.** Chipset screens go out as
  bitplanes, graphics-card screens as small palette tiles, and only the tiles
  that changed, often as the difference to what you already have.
- **Your input comes first.** Mouse moves, clicks and keys are carried out
  even while a picture is still on its way, and the area around the pointer is
  sent before the rest.
- **The Amiga says when something changes.** From 1.9.0 the PC no longer asks
  for the screen again and again: one request stays open, and amigentd answers
  it the moment the picture changes.
- **The Amiga keeps its time.** While nothing happens, watching the screen takes
  little of the CPU, and while a program is at work Amigent leaves it the larger share.
  On a 7 MHz 68000 (an emulator running at that speed) a text that takes 2.7 s to run
  through a window takes 5 s while you watch and move the mouse; with 1.8.0 it took 45 s.
- **Reading text costs programs less.** amigentd notes the text programs draw.
  Up to 1.8.0 that could hold up a program that paints many labels off-screen
  and then copies them to its window; 1.9.0 looks only at the part being painted.
- **Files go in one go.** Whole folders travel in a single stream, and files
  that are already there stay where they are. A big file goes on where it stopped
  after a dropped line.
- **Text where text is enough.** The AI agent reads what programs write on
  the screen as text, a few hundred bytes, and takes a picture only of the
  part where it needs one. It waits on the Amiga itself for a window or a
  line of text instead of looking again and again.
- **Packed when the Amiga is fast.** With an accelerator behind a slow
  network, replies, files and screen tiles travel packed; a slow CPU on a
  fast network stays unpacked. Amigent measures both and decides.

Measured with a 640×256 Workbench screen:

| Amiga | whole screen | unchanged screen | CPU while watching |
|---|---|---|---|
| 68000, 7 MHz | 0.6–1.0 s | 80–95 ms | under 10 % |
| A1200, 68020 at 14 MHz | 0.1 s | 15 ms | 2–3 % |

On a 1920×1080 graphics-card screen over a plipbox (about 50 KB/s):

![Seconds per screen update over a plipbox, bar lengths to scale: whole screen as raw pixels 124 s each time; Amigent 1.9 s for the first picture (64 times faster), 170 ms for a typed line (730 times), 7 ms when nothing changed (18,000 times)](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/speed.svg)

The orange bars are what moving the whole screen as raw 24-bit pixels costs on
that wire, every time; the blue ones are Amigent, measured on a real A1200 with
the picture in 256 colours.

On a fast Amiga in a home network it is not the line that counts but how soon a
change is noticed. Version 1.9.0 against 1.8.0, on the same accelerated A1200 with a
1920×1080 Workbench over WiFi:

![Version 1.8.0 against 1.9.0: picture changes a second while text scrolls 1.2 and 9.5; a new window is complete after 1.1 s and 0.5 s; longest time the picture stands still while text scrolls 1.4 s and 0.4 s; slowest of 20 typed keys to show 0.37 s and 0.14 s](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/speed-lan.svg)

![Before 1.9.0 the PC asked for the whole screen every half second, so a change waited for the next question; from 1.9.0 one question stays open and the Amiga answers when something changes](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/how-it-waits.svg)

Both halves have to be 1.9.0 for this. A second measurement, both versions in turns,
gave 10.9 against 1.3 picture changes a second and a new window after 0.53 s against
0.73 s. The price: the scrolling text itself took 5.5 s instead of 4.7 s while watched.
All numbers, how they were taken and how to repeat them are in
[docs/PERFORMANCE.md](https://github.com/akustikrausch/amigent/blob/main/docs/PERFORMANCE.md).

## Good to know

### Everyday use

- **New address after a restart?** Amigent finds the Amiga again by itself. It
  takes only the one that proves to be yours; with amigentd 1.8.0 the search
  does not send your key.
- **A graphics card?** Its screens come in full colour. Over a slow line,
  photos and gradients come roughly first and sharpen once the screen is still;
  windows you drag move as an outline and land once.
- **Several Amigas?** `amigent-viewer` opens **Your Amigas**, with a machine
  selector, connection status and controls to rename or manage each machine.
  One MCP server can control them all: name the targets in your request.
- **Watching from the Amiga?** `amigent-monitor` in the Amigent folder opens a
  window there that lists, line by line, what the agent is doing. On a PiStorm
  with Emu68 its side panel also shows the Emu68 version, the Pi model, the
  temperature and whether the Pi is throttled. Temperature and throttling need an
  Emu68 with `mailbox.resource`; with Emu68 1.0.4 they say "unknown".
- **Several agents, one Amiga?** They take turns. Looking is always free; for an
  install or a test run an agent takes a turn, the others wait in line and are
  told who has the Amiga and why. You go first: the agents hold back while you
  use the mouse or keyboard, and **Ctrl Alt H** on the Amiga, *Pause agents*
  in the remote desktop, or switching Amigent off in Exchange keeps their hands
  off until you let them go on. `amigent-status` shows whose turn it is.
- **Trying out software?** The agent can record an installation and take it
  back completely, and fetch programs from Aminet straight from the PC.
- **Big copies?** The agent shows the plan first, and copies can be limited
  in speed; on a slow line they give way while you use the remote desktop.
- **Safe copies.** From 256 KB on, a file is checked on the Amiga by size and
  checksum before it replaces the old one. If the line drops or something restarts,
  repeat the copy and it goes on from the part that is already there.
- **Music and Directory Opus?** The agent plays a MOD in a running HippoPlayer, and
  works in the windows of a running Directory Opus 5: open, read, select, copy.
  Both go through ARexx, without the mouse.
- **Which output is the picture on?** With a graphics card, a chipset screen in
  front is on the Amiga's own video output; Amigent says so.

### When something goes wrong

- **A hang, a stutter, a guru?** The agent tells what a task waits for, who
  holds a lock, how much CPU each task takes, and what a guru code means.
- **After a freeze or a restart**, amigentd's flight recorder shows the agent
  what ran, what waited and what ran short in the minutes before; after a warm
  restart it still has them, and the kprintf log goes on. A disk that
  stops answering no longer holds amigentd up; the agent names the handler.
- **What was on the screen before the hang?** Ask the agent to start the watchdog
  before you try what freezes the Amiga. The remote desktop then plays the last
  pictures on a timeline (⋯ → *Replay of a hang…*). Keys and text are not recorded,
  and everything stays on your PC. See
  [Replay of a hang](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#replay-of-a-hang).
- **Slower than before?** `amiga_benchmark` measures CPU, memory, disk,
  graphics and network and keeps a history, so a change shows up in numbers.
- **A WHDLoad game running?** It switches the Amiga's system off, and the
  network with it. Amigent says so instead of reporting a crash, and with a USB
  HDMI capture stick it shows the Amiga's own video output meanwhile. See
  [Programs without the OS](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#programs-without-the-os).
- **CaffeineOS shows "Recoverable Alert 0100 0023"?** A known, open issue
  ([#85](https://github.com/akustikrausch/amigent/issues/85)), reported when ScreenMode
  opens. Start amigentd with `NOTEXT NODEBUG` there; see the
  [FAQ](https://github.com/akustikrausch/amigent/blob/main/docs/FAQ.md).
- **After a big OS update**, `amigent-repair` puts back what the update removed.

### Developing and testing

- **Developing for the Amiga?** The agent builds and runs your program and
  reads its kprintf and Enforcer output, and keeps a copy of a growing log on
  the PC that survives a crash. Programs that read the mouse buttons from the
  hardware, such as ProTracker, get clicks and mouse moves through the mouse
  port itself, and the agent can picture a display they set up on their own.
- **Running a test or a benchmark?** *Pause the picture* in the remote desktop
  (or `PAUSE` by ARexx) gives the Amiga's CPU back to it for a while; mouse,
  keys and files keep working.
- **PiStorm with Emu68?** The agent tells what runs on the Raspberry Pi, tries
  JIT settings while the Amiga runs, and changes boot options or updates Emu68
  on the SD card with a backup and a way back. See
  [docs/EMU68.md](https://github.com/akustikrausch/amigent/blob/main/docs/EMU68.md).

### Disks and backups

- **Backing up a disk?** The agent maps every disk and partition and copies a
  whole disk or one partition into an image on the PC that WinUAE opens; the
  next backup only fetches what changed. Images on the PC can be browsed,
  searched and compared with the Amiga.
- This reads disks block by block, so it stays off until you allow it with
  `amigent-setup --allow-disks`. It never writes to the Amiga's disks.

### Safety

- **Safe at home.** A key keeps other computers on the network out, and the
  connection can be encrypted. The keys stay in your system's own key store
  where there is one. Don't open the Amiga to the internet.
- **Only looking?** `AMIGENT_READ_ONLY=1` gives the AI agent nothing but tools
  that change nothing, and `AMIGENT_REQUIRE_TLS=1` allows no unencrypted line.

<p align="center"><img src="https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/monitor.png" width="772" alt="amigent-monitor on the Amiga: the agent's tool calls, commands and screen reads line by line, next to link, traffic and memory figures"></p>

More in the [guide](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md) and the [FAQ](https://github.com/akustikrausch/amigent/blob/main/docs/FAQ.md).

## Donate

Amigent is free. If you like it, you can support its author:

<a href="https://paypal.me/akustikrausch"><img src="https://img.shields.io/badge/PayPal-paypal.me%2Fakustikrausch-00457C?logo=paypal&logoColor=white" alt="Donate with PayPal: paypal.me/akustikrausch"></a>

## License

MIT, see [LICENSE](https://github.com/akustikrausch/amigent/blob/main/LICENSE). By Andreas Wendorf (Akustikrausch).
Changes are in the [changelog](https://github.com/akustikrausch/amigent/blob/main/CHANGELOG.md).
