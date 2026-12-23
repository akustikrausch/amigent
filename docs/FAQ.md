# faq

**`amigent-setup` can't find my Amiga.**
Check that `amigentd SETUP` is running, then give it the address directly:
`amigent-setup 192.168.1.50`. The search only covers your own /24.

**How do I get amigentd onto the Amiga without a USB stick?**
Run `amigent-setup --serve` on the PC. It prints an address; open it in the
Amiga's browser and save `amigentd` to `RAM:`, or fetch it with wget as shown.
Files saved from a browser may lack the execute bit: `Protect RAM:amigentd +e`.
The first time, Windows may ask whether Python may accept connections.

**What runs on the Amiga?**
Only `amigentd`, started from `S:User-Startup`. It handles the screen, commands
and files on one port. Older installs also had amigactld; it keeps working.

**How do I see on the Amiga who is connected?**
Double-click `amigent-status` in the Amigent folder (`SYS:amigent` after setup).
Its window shows amigentd's version, uptime, encryption, every connection
with its address and, from 1.8.0, whose turn it is, refreshed every 2 seconds.
Scripts get the same from the ARexx port `AMIGENT` with `STATUS`, `CLIENTS` and
`HANDS`; all its commands are in [the protocol](PROTOCOL.md#arexx).

**Can I watch on the Amiga what the agent does?**
Double-click `amigent-monitor` in the Amigent folder. Its window lists every tool
the agent calls and the commands, files, clicks and keys that reach amigentd, as
they happen. It never takes the input focus, so the agent's typing still goes where
it should. Beside the log it shows the data rates of the last minute, totals and how
much the agent did.

**Can several AI agents use one Amiga?**
Yes, from 1.8.0. Looking is always free; for an install or a test run an agent
takes a turn and the others wait in line. See
[Several agents, one Amiga](GUIDE.md#several-agents-one-amiga).

**How do I stop the agents for a moment?**
Press Ctrl Alt H on the Amiga, click *Pause agents* in the remote desktop, or use
the button in `amigent-status`. The same again lets them go on. While you use the
mouse or keyboard they wait by themselves.

**Does Amigent get along with other AI bridges?**
They use other ports, so both can be installed. What they share is the one mouse and
keyboard: if two agents drive the Amiga at the same time, clicks land elsewhere and
typing mixes. `amiga_status` says when such a program runs, for the bridges it
knows, and the agent is told once before it clicks or types. Amigent never
stops or removes the other one.

**Can I start amigentd from Workbench?**
Yes, from the icon in the archive. Its tool types work like the Shell options:
`SETUP`, `KEY=S:amigent.key`, `PORT=6801`, `QUIET`. Commands started through it
use the Workbench's command path, so `rx` and the like are found as in a
Shell.

**Does it run on OS 2.04?**
Yes, from Kickstart 2.04 on: commands, files, the remote desktop and the ARexx
port. Encryption needs OS 3.0 with AmiSSL. On a 1 MB machine the chipset screen
goes out as bitplanes, which needs no extra memory; the full-colour region tool
may refuse there for lack of memory. Workbench 2.04 has no `C:Reboot`, so
`amiga_restart` says so instead of restarting; copy `C:Reboot` over from a newer
Workbench, or restart by hand.

**What about PowerPC: AmigaOS 4, MorphOS, or a PPC board?**
A PowerPC board (WarpOS or PowerUP) on a classic Amiga is fine: amigentd runs on
the 68k side as usual, and Amigent names the PowerPC software it finds, so the
agent can pick the matching version of a program. `amiga_ppc` tells the card,
the kernel, the flash ROM and known conflicts, and the agent can build and
watch WarpOS programs (see the guide).

AmigaOS 4 has a native build from 1.8.0 on, `amigentd.os4`; `amigent-setup` and
the updates pick it. Commands, files, pictures, mouse and keys work as usual;
what it leaves out is in the [guide](GUIDE.md#amigaos-4). MorphOS runs the 68k
amigentd through its emulation: commands, files, mouse and keys should work
there, the screen text probably not; Amigent says so when it meets it.

**Does it run on a 68000?**
Use `amigentd.000`; `amigent-setup` picks it by itself. On a 7 MHz 68000 a whole
640×256 Workbench screen takes about 0.6 s, an unchanged one 80 ms, and
watching costs the Amiga under 10 % of its CPU.

**The AI agent waits for a command.**
A command holds its channel until it ends. Long work belongs in `amiga_job`,
which runs at low priority and keeps the line free.

**Is the connection encrypted?**
If `amigent-setup` found `openssl` on the PC and AmiSSL is installed on the
Amiga, yes: it then says so at the end. Run it again after installing either one.
On Windows, Amigent finds the `openssl` that comes with Git for Windows. `AMIGENT_TLS=off`
switches encryption off for a test.

**A second computer says amigentd takes only encrypted connections.**
That Amiga was set up for TLS only. Copy its key and certificate from
`~/.config/amigent/` on the computer that set it up (`key-<id>` and
`tls-<id>.pem`, the ID is in `amigas.json` there) to the same folder on the
other one, named `key-<address>` and `tls-<address>.pem`, then run
`amigent-fleet --add NAME ADDRESS` there. Or run `amigent-setup` there again
with `amigentd SETUP` running. With the keys in the system's store, run
`amigent-setup --export-keys FILE` on the first computer and
`amigent-setup --import-keys FILE` on the other.

**Amigent says AmiSSL does not open on the Amiga.**
amigentd runs `TLSONLY`, and without AmiSSL it has no encrypted port, so it
turns every other computer away. amigentd needs AmiSSL 5: AmiSSL 6 alone is not
enough, AmiSSL 5.27 can be installed next to it. At the Amiga, install AmiSSL 5 again and run
`amigent-repair` from the Amigent folder, or start `amigentd SETUP` and run
`amigent-setup` again from the PC.

**An encrypted connection fails now and then.**
`T:amigent-tls.err` on the Amiga has the reason of the last failed handshake
(amigentd 1.9.0), the monitor window shows it too. Please add that line to a
bug report.

**How do I update?**
Both halves, the PC and the Amiga. Paste this into your AI agent:

    Update Amigent for me, both halves: run "pipx upgrade amigent" on this
    computer, then "amigent-setup --update" for the amigentd on my Amiga.
    Then tell me to restart you, so you get the new tools.

By hand: [Updating](GUIDE.md#updating) in the guide. Updated only the Amiga,
with *Amigent-Update*? The PC says so from 1.3.0 on; run the prompt anyway.
From 1.5.0 Amigent notices a new release by itself and offers the update, in
the agent and in the remote desktop.

**What does Amigent send to the internet?**
Nothing about you or your Amiga. From 1.5.0 it asks PyPI, at most once a day,
which Amigent versions there are, and for a newer one GitHub for its release
notes: plain requests, as a browser makes them, so those sites see the PC's
address and nothing else. `python -m amigent.update off` or
`AMIGENT_NO_UPDATE_CHECK=1` stops it. Aminet is asked only when you or the agent
search it. There is no tracking.

**How do I add a second Amiga?**
Run `amigent-setup --name A500` with its address. Each Amiga gets its own key and
shows up in the Amiga menu at the left of the `amigent-viewer` toolbar. Use
**Manage Amigas…** there to rename it,
choose the default, edit its address or remove it. A single MCP server can
operate both: ask the agent to list your Amigas,
then name the machine or machines in your request. Tools take an explicit
`machine` argument, so connections and installation records stay separate.
Without one they use the default. With two or more Amigas saved,
`amigent-viewer` without a name opens **Your Amigas**; see
[Several Amigas](GUIDE.md#several-amigas).

**The Amiga got a new address.**
Nothing to do: Amigent searches the home network and takes the Amiga with your
certificate or key. To change the saved address yourself, use **Manage Amigas… →
Edit address**. **Connect to an address…** opens a one-off connection and leaves
the saved mapping unchanged.

**Directory Opus says it has waited long enough for a program.**
Something in `SYS:WBStartup` never exits. Services go into `S:User-Startup`.

**Files are gone after pulling the plug.**
PFS3 commits lazily, so the last minutes can be lost, while the volume stays fine.
Use `amiga_restart`, which commits first. Or yourself: `Lock SYS: ON`, `Lock SYS: OFF`.

**No network after a boot.**
Some setups need a cold start: 30 seconds without power. Set `AMIGENT_POWER_CMD`
to a script for your smart plug and `amiga_power('cycle')` does it for you.
With it set, `amiga_restart` also cycles the power by itself when the Amiga has
not answered two minutes after a restart.

**How do I add a program to the AmiStart menu?**

    rx menu-add.rexx AUDIO|My App|SYS:Utilities/MyApp/MyApp

Section, name, program, and optionally the stack size. It goes in sorted by name.
Don't use the AmiStart ARexx `SAVE` command for this: it rewrites the whole file.

**Does the AI agent need a screenshot for everything?**
No. From 1.3.0 amigentd records the text programs draw, and the agent reads
it with `amiga_screen_text`: a Shell's output or a requester's message costs a
few hundred bytes instead of a picture. It takes a screenshot for layout and
graphics, and when the text says something is missing. Start amigentd with
`NOTEXT` to leave the recording out.

**How smooth is the remote desktop?**
With 1.9.0 on both sides, a fast Amiga and a home network, the picture changes several
times as often as with 1.8.0 while something moves. *Updates* in the status bar shows how often a second it is
redrawn, *Response* the time from a click or key to the next change on the screen. If it
feels slow, look there first: a high ping means the network, and with an older
amigentd `amigent-setup --update` brings the new one onto the Amiga. Numbers are in
[PERFORMANCE.md](PERFORMANCE.md#in-a-home-network).

**A program draws its window more slowly while amigentd runs.**
Up to 1.8.0, noting the text on the screen could hold up programs that paint many
labels into an off-screen picture and then copy it to their window (#93). Update
amigentd to 1.9.0. If a program is still slow, start amigentd with `NOTEXT` once to
compare, and report it with both times. In a test program, screen text still costs
some time: on a PiStorm A1200 a repaint with 768 labels takes 300 ms instead of 250,
in an emulated 14 MHz A1200 one with 80 labels 320–400 ms instead of 160–200.

**Is the network faster with packing?**
When the Amiga packs much faster than its network carries, yes: with a
PiStorm accelerator behind a plipbox, command output came 11 times as fast and a
whole 1920x1080 screen 2.4 times. A plain 68000 stays unpacked, it would
only slow things down. Amigent measures both sides and decides by itself;
`amiga_link` shows the numbers, `AMIGENT_COMPRESS=off` (or `fast`, `best`)
decides it by hand. On a fast line the remote desktop packs changes only lightly,
whatever is set there.

**The Amiga crashed. What was it?**
Ask the agent once the Amiga is back. `amiga_status` puts the guru code in words
(`8100000C` is "exec.library: the memory list is insane"), and lists the agent's
last steps before it went away and the programs that ran then. With amigentd
1.4.0, `amiga_where` names an address from a debugging tool, and
`amiga_memory` shows the code there.

**Which driver really runs?**
`amiga_loaded` lists the libraries, devices and resources in memory with their
versions and open counts, the running programs and the resident modules: what
is loaded, not what is on disk. "Which AHI driver is loaded?" is enough.

**Can the agent debug in an emulator?**
WinUAE 6.1 has a GDB server. Put `"gdb": "127.0.0.1:2345"` into the Amiga's
entry in `amigas.json` and start WinUAE with `-s debugging_features=gdbserver
-s gdb_port=2345 -s cpu_threaded=false`. Then `amiga_emulator` reads registers
and memory even when the Amiga hangs, and saves the whole machine before an
installation.

**What was on the screen before the Amiga hung?**
Ask the agent to start the watchdog before you try what makes it hang. The remote
desktop then offers the last pictures on a timeline, see
[Replay of a hang](GUIDE.md#replay-of-a-hang).

**A big copy broke off. Do I have to start again?**
No. With amigentd 1.9.0, repeat the same copy: a file from 256 KB on goes on from the
part that is already on the Amiga, and the old file stays until the new one is
complete and checked. See [Big files](GUIDE.md#big-files).

**Can an installation be taken back?**
Ask the agent to make it undoable: `amiga_install_begin` records the system
folders, copies the program's folders and the system files it is known to
touch aside on the Amiga, `amiga_install_end` lists what came and changed,
`amiga_install_undo` puts back what it has copies of and names the rest. With
`full=True` the system folders are copied whole. See the
[guide](GUIDE.md) for details.

**Screenshots of a graphics-card screen look a bit rough.**
With amigentd 1.8.0 they come in full colour. An older amigentd sends 256
colours; `amiga_screenshot_color` fetches any region in full colour there. In
the remote desktop, *Automatic* sends parts with many colours roughly first
over a slow line and exact once the screen is still; the chip in the status bar
shows how far that got. Chipset screens always come in their exact colours.

**A game or a tracker doesn't show up in the screenshot.**
From 1.8.0 a display that a program loads through the system (LoadView) is in the
picture by itself. For one that drives the chipset directly while the system
still runs, such as ProTracker, the agent uses `amiga_screenshot(copper="auto")`;
sprites are missing there. A WHDLoad game switches the system off, and amigentd
with it. With a USB HDMI capture stick
the remote desktop and `amiga_screenshot` can show the Amiga's own video output
instead; see [Programs without the OS](GUIDE.md#programs-without-the-os).

**A WHDLoad game runs and the Amiga stopped answering.**
That is expected: the game switches the system off, and the network with it. From
1.6.0, when the AI agent started the game, Amigent names it and the key that
quits it (read from the game's slave, where it says), and `amiga_restart` and
`amiga_power` ask first.

**Which output is the picture on?**
With a graphics card, the Amiga's own video output may show another picture: a
chipset screen in front. From 1.6.0 `amiga_screenshot`, `amiga_screens` and
`amiga_status` say so, and the remote desktop shows a note while it lasts.

**The viewer window doesn't show up.**
The AI agent gets the address as well. Open it in any browser on the same PC. Under
WSL the window is started on the Windows side, which needs Edge (it's always
there) and localhost forwarding, which WSL does by default.

**How do I press the Amiga keys in the viewer?**
The side panel has them as sticky buttons, plus the usual combinations ready to
click. In full screen the browser hands over the Windows keys: left Windows is
left Amiga, right Windows or the menu key is right Amiga. On a Mac both Cmd keys
are right Amiga, so Cmd+O and the like work as Amiga shortcuts.

**How do I copy text between the PC and the Amiga?**
Ctrl+V (Cmd+V on a Mac) in the remote desktop types the PC's clipboard into the
active window.
The *Clipboard* buttons in the side panel copy the clipboard itself in either
direction; on the Amiga it is pasted with Right Amiga+V. Copying text out of a
Shell window needs ConClip running, which Workbench starts by default.

**Ctrl+W closed the viewer.**
Browsers keep a few shortcuts for themselves outside full screen. Go full screen,
or use the sticky Ctrl button.

**The mouse pointer in the viewer is my PC's.**
That's on purpose. The Amiga's pointer is a sprite and not part of the screen
picture, and your own pointer reacts without waiting for the network.

**Can I run `amigent-viewer` while the AI agent is working?**
It's fine: a second start opens the window of the viewer that already runs. If
the agent is connected but hasn't opened the viewer yet, better ask the agent to
open it, so both share one connection to the screen service.

**Clicks don't reach ProTracker or a game.**
Such programs read the mouse from the hardware. From 1.8.0 the agent can click and
move through the mouse port itself (`hardware=True`), except on AmigaOS 4.

**Keys in a game don't work.**
Switch the keyboard to *Direct*. Text mode presses and releases every character
at once, which is right for typing and wrong for games.

**Where does Amigent live on Windows?**
The shortcuts are in the Start menu and on the desktop, the launcher, icon and
uninstaller in `%LOCALAPPDATA%\amigent`, the entry for *Installed apps* in
`HKEY_CURRENT_USER`. No admin rights needed. Settings such as `AMIGENT_FLUSH_VOLUMES` are taken over
from the shell you ran `--install` in. Changed something? Run `--install` again.

**Where does Amigent live on macOS?**
`~/Applications/Amigent.app`, with its settings in `~/.config/amigent/app.json`.
`amigent-viewer --uninstall` removes both.

**Amigent on the Mac says the Amiga does not answer, but Terminal reaches it.**
macOS asks each program once for the local network. Allow Amigent in System
Settings → Privacy & Security → Local Network.

**Amigent does nothing when I click it.**
Run `amigent-viewer <address>` in a terminal once and read what it says. Under
WSL the shortcut starts your default distribution's Python, so Amigent must be
installed there.

**"amigentd refused the key" or "amigentd wants a key".**
The key on the PC (`key-<id>` in `~/.config/amigent/`, or `AMIGENT_KEY`) must
match `S:amigent.key` on the Amiga. Copy one over the other, or run `amigent-setup`
again with `amigentd SETUP` running. Deleting `S:amigent.key` switches the key
off.

**amigactld no longer answers this PC.**
Only for older installs that still use amigactld: it only accepts the addresses in `S:amigactld.conf`. If your PC got a new
address, add an `ALLOW` line for it there (or delete the file) and restart the
Amiga. `amigent-setup` keeps a copy in its folder on the Amiga.

**After a right click nothing opens any more.**
On a Directory Opus desktop a short right click leaves Opus' popup menu open,
and Intuition holds back every new window and screen until it is closed. Press
Esc. Menus are opened by holding the right button, moving and releasing. From
1.3.0 `amiga_ui_tree` says when a menu or such a popup holds things up, and
`amiga_start` closes the popup with Esc before it starts a program.

**A "Recoverable Alert 0100 0023" when ScreenMode opens (CaffeineOS).**
Reported on one system with exec.library 45.20 (#85); not seen here with OS 3.2
(AmiKit on an A1200 and in an emulator). It comes with either of amigentd's patches,
the screen text or the debug log, and not with both left out. The cause is not yet
known, and 1.9.0 does not fix it. Until then, start amigentd with
`NOTEXT NODEBUG` there: everything else works, the agent takes pictures instead of
reading the text, and there is no debug log.

**Which programs give their buttons a name in amiga_ui_tree?**
Classic Intuition gadgets and GadTools checkboxes, string gadgets and sliders.
BOOPSI, ReAction and MUI gadgets, and requesters changed by tools such as
ReqAttack, show up with their box but without a label. The agent then gets a
small picture of each one with its number and clicks by number.
