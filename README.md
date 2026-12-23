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

Use your real Amiga from your PC or Mac, over the home network. Amigent does two things:

1. **[Remote desktop](#1-remote-desktop):** you work on the Amiga yourself, in a window
   on your computer, like TeamViewer or VNC.
2. **[AI remote control](#2-ai-remote-control-over-mcp):** you say what you want, and an AI
   agent such as Claude Code or Codex does it on the Amiga, over MCP.

Use one of them or both. The remote desktop needs no AI.

## 1. Remote desktop

The Amiga's screen is live in a window, with your own mouse and keyboard on it.

- **Keyboard:** Amiga keys, shortcuts and Ctrl-C are on a side panel.
- **Files:** drop them on the window to send them, or fetch them from the Amiga's folders.
- **Clipboard:** copy text on one side and paste it on the other.
- **Screens:** pick any open screen from the menu, chipset or graphics card.
- **Several Amigas:** *Your Amigas* lists them all and shows which are on.

![The remote desktop with a Shell on the Workbench screen and the keyboard panel](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/viewer.png)

## 2. AI remote control, over MCP

You write a sentence, the agent does the work: it runs commands, installs software,
copies files and clicks through programs. Amigent is an MCP server, so any AI app
that speaks MCP can use it. For example:

    "Install the newest HippoPlayer from Aminet, so I can take it back if it doesn't work."
    "Check which programs on the Amiga are outdated."
    "Play the MOD Work:Music/intro.mod in HippoPlayer."
    "The Amiga froze. What was it?"
    "Build my program, run it on the Amiga and show me its debug output."
    "Back up my boot partition to the PC."

**You stay in charge.** You see every click in the remote desktop and can take over at
any moment. While you use the Amiga's mouse or keyboard, the agent waits, and
**Ctrl Alt H** on the Amiga keeps its hands off until you press it again.

On the Amiga, `amigent-monitor` lists line by line what the agent does:

<p align="center"><img src="https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/monitor.png" width="772" alt="amigent-monitor on the Amiga: the agent's tool calls, commands and screen reads line by line, next to link, traffic and memory figures"></p>

## Installation

**1. On the Amiga:** unpack the archive from the
[releases](https://github.com/akustikrausch/amigent/releases) or Aminet. Then double-click the
program for your Amiga, or start it in a Shell from the unpacked drawer:

| Your Amiga | Shell command |
|---|---|
| 68020 or better, also a Vampire | `amigentd SETUP` |
| 68000 or 68010 | `amigentd.000 SETUP` |
| AmigaOS 4 | `amigentd.os4 SETUP` |

It now waits for the PC. Leave it running.

**2. On the PC or Mac,** choose one way:

*With an AI agent.* Paste this into it; it sets up the remote desktop and the AI remote control:

    Install Amigent for me: run "pipx install amigent" (if pipx or Python 3.10
    or newer is missing, install them first: Windows winget, macOS Homebrew,
    Linux the package manager). Then run amigent-setup; it finds my Amiga on
    the network by itself. Register the MCP server "amigent" with the command
    amigent-server, and on Windows or macOS run amigent-viewer --install so the
    remote desktop shows up as a program. Tell me if you need to be restarted.

*By hand.* You need Python 3.10 or newer and pipx first; the
[guide](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#manual-installation) shows how to get them on your system.
Then in a terminal:

    pipx install amigent
    amigent-setup
    amigent-viewer --install

The last line is for Windows and macOS only. The remote desktop is now ready, and it needs no MCP.

*AI remote control, added by hand:* register the command `amigent-server` as an MCP server in
your AI app, then restart the app. For Claude Code or Codex:

    claude mcp add amigent -- amigent-server
    codex mcp add amigent -- amigent-server

**3. Start the remote desktop:** *Amigent* in the Start menu (Windows) or in `~/Applications`
(macOS), `amigent-viewer` on Linux. Or ask your agent to "open the remote desktop".

- **Windows:** an encrypted connection needs `openssl`, which comes with Git for Windows.
- **macOS:** the app is signed and notarized. It still needs Python and pipx. Allow access to the
  local network on the first start, or Amigent can't reach the Amiga. Cmd is the right Amiga key.

### What you need

- **Amiga:** AmigaOS 2.04 or newer with any CPU from the 68000 on, or AmigaOS 4 on PowerPC
  ([what its build leaves out](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#amigaos-4)). A network
  connection, a plipbox is enough, and a TCP/IP stack such as Roadshow.
- **For encryption:** OS 3.0 and AmiSSL 5. If you have AmiSSL 6, install AmiSSL 5.27 as well.
- **PC or Mac:** Windows, macOS or Linux with Python 3.10 or newer and pipx.

### Updating

Amigent has two halves, one on the Amiga and one on the PC. Update both, in one of these ways:

- **With an AI agent:** paste this into it.

      Update Amigent for me, both halves: run "pipx upgrade amigent" on this
      computer, then "amigent-setup --update" for the amigentd on my Amiga.
      Then tell me to restart you, so you get the new tools.

- **By hand, from the PC or Mac:** the second line updates the Amiga over the network.

      pipx upgrade amigent
      amigent-setup --update

- **At the Amiga:** unpack the new archive and double-click *Amigent-Update* in it (needs
  ARexx). This updates only the Amiga, so run `pipx upgrade amigent` on the PC or Mac as well.

Afterwards close and reopen the remote desktop. If you use an AI app, restart that too.

Amigent looks for a new release at most once a day and updates only after you agree;
[how it works, and how to turn it off](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#updating).

## What else helps

- **Quick on slow machines.** It works on a 7 MHz 68000 and over a plipbox, see
  [below](#how-fast-it-is).
- **Installations you can take back.** The agent records what an installer changes and can undo it.
- **Checked copies.** A file from 256 KB on is checked before it replaces the old
  one. If the line drops, repeat the copy and it goes on where it stopped.
- **Find out why it crashed.** After a restart the agent reads what ran in the last minutes and
  explains the guru. If you had it start the watchdog before, the remote desktop also
  [plays the last pictures](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#replay-of-a-hang) before the hang.
- **Back up disks.** Whole disks or partitions go into an image that WinUAE opens; the next
  backup fetches only what changed. This is off until you allow it, and it never writes to
  the Amiga's disks.
- **Develop for the Amiga.** The agent builds and runs your program, reads its
  debug output and helps to find memory leaks and stutters.
- **PiStorm with Emu68.** Amigent shows the version and the Pi model, and can change
  settings with a way back, see [EMU68.md](https://github.com/akustikrausch/amigent/blob/main/docs/EMU68.md). Temperature and
  throttling show only if Emu68 has `mailbox.resource`; 1.0.4 doesn't.
- **Directory Opus 5 and HippoPlayer.** The agent works with both directly, without clicking.
- **Several agents** take turns on one Amiga, and one agent can look after several Amigas.

The [guide](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md) covers all of it, with every tool and setting.

## How fast it is

The Amiga sends only what changed on the screen, in the form it keeps it anyway, and your
mouse and keys go first. With a 640×256 Workbench:

| Amiga | whole screen | unchanged screen | CPU while watching |
|---|---|---|---|
| 68000, 7 MHz | 0.6–1.0 s | 80–95 ms | under 10 % |
| A1200, 68020 at 14 MHz | 0.1 s | 15 ms | 2–3 % |

A 1920×1080 graphics card screen over a plipbox (about 50 KB/s), in 256 colours on a real
A1200, next to sending the raw picture:

![Seconds per screen update over a plipbox, bar lengths to scale: whole screen as raw pixels 124 s each time; Amigent 1.9 s for the first picture (64 times faster), 170 ms for a typed line (730 times), 7 ms when nothing changed (18,000 times)](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/speed.svg)

In a home network a fast Amiga gains most from 1.9.0: it now reports a change at once, where
the PC used to ask every half second. The same accelerated A1200 over WiFi, 1.8.0 against 1.9.0:

![Version 1.8.0 against 1.9.0: picture changes a second while text scrolls 1.2 and 9.5; a new window is complete after 1.1 s and 0.5 s; longest time the picture stands still while text scrolls 1.4 s and 0.4 s; slowest of 20 typed keys to show 0.37 s and 0.14 s](https://raw.githubusercontent.com/akustikrausch/amigent/main/docs/screenshots/speed-lan.svg)

Both halves have to be 1.9.0 for this. Watching still costs the Amiga some time while a
program is busy. How it was measured, what comes from an emulator, and how to repeat it:
[PERFORMANCE.md](https://github.com/akustikrausch/amigent/blob/main/docs/PERFORMANCE.md).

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

`amigentd` on the Amiga sends the screen, moves the mouse, types, runs commands and copies
files. `amigent-server` gives an AI agent its tools, the remote desktop shows the screen to you.

## Safety

- A key keeps other computers on your network out, and the connection can be encrypted.
  Don't open the Amiga to the internet.
- `AMIGENT_READ_ONLY=1` gives the agent only tools that change nothing. More under
  [Security](https://github.com/akustikrausch/amigent/blob/main/docs/GUIDE.md#security).

## If something doesn't work

The [FAQ](https://github.com/akustikrausch/amigent/blob/main/docs/FAQ.md) has the usual causes. One known issue is open: on CaffeineOS a
"Recoverable Alert 0100 0023" was reported when ScreenMode opens
([#85](https://github.com/akustikrausch/amigent/issues/85)). Start amigentd there with
`NOTEXT NODEBUG`.

## Donate

Amigent is free. If you like it, you can support its author:

<a href="https://paypal.me/akustikrausch"><img src="https://img.shields.io/badge/PayPal-paypal.me%2Fakustikrausch-00457C?logo=paypal&logoColor=white" alt="Donate with PayPal: paypal.me/akustikrausch"></a>

## License

MIT, see [LICENSE](https://github.com/akustikrausch/amigent/blob/main/LICENSE). By Andreas Wendorf (Akustikrausch).
Changes are in the [changelog](https://github.com/akustikrausch/amigent/blob/main/CHANGELOG.md).
