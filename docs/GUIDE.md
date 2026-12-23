# guide

Everything the [README](../README.md) leaves out. The measurements behind the speed are in
[PERFORMANCE.md](PERFORMANCE.md).

## Requirements in detail

Amiga: AmigaOS 2.04 or newer (encryption needs OS 3.0 and AmiSSL), a TCP/IP
stack with `bsdsocket.library` such as
Roadshow, and a network connection. A plipbox on the parallel port is enough.
`amigentd` comes in builds for the 68020 and up, as `amigentd.000` for a
plain 68000 and as `amigentd.os4` for AmigaOS 4 (native PowerPC); `amigent-setup`
picks the right one. A Vampire's 68080 runs the plain `amigentd`. An RTG graphics
card is optional: chipset screens, HAM included, are read too. A plain 68000 at 7 MHz sends a whole 640×256 Workbench screen in
about 0.6 s; a faster CPU mainly helps with large graphics-card screens.

PC: Python 3.10 or newer on Windows, macOS or Linux. The remote desktop uses Edge
or Chrome. For encrypted connections `openssl` on the PC and AmiSSL 5 (5.1 or newer)
on the Amiga. AmiSSL 6 started a new interface that amigentd does not use yet: with
AmiSSL 6, install AmiSSL 5.27 as well, the two live side by side.

### AmigaOS 4

`amigentd.os4` is a native PowerPC program (from 1.8.0). `amigent-setup`, its
`--update` and *Amigent-Update* pick it on AmigaOS 4 and never put a 68k build
over it. Not in this build yet:

- screen text (`amiga_screen_text`, `amiga_wait_text`, `amiga_click_text`): the
  agent looks at pictures, or at `amiga_ui_tree`, instead
- the debug log (`amiga_debug_log`, ARexx `MARK`) and tracepoints (`amiga_trace`)
- mouse clicks and moves through the port's hardware (`hardware=True`)

A job that only runs `Execute script` returns no output there, because AmigaOS 4
does not pass the redirection on to the script's lines; `amiga_job` says so. Give
it the lines themselves instead.

## Manual installation

### On the Amiga

Copy [`amigentd`](../src/amigent/amiga/bin/amigentd) to the Amiga, or unpack
the archive from Aminet or the releases. If the Amiga has a browser or wget but
no other way in, `amigent-setup --serve` (see below) offers all three builds on the
network for 30 minutes and prints the address to open. Then start it:
double-click the icon, or `amigentd SETUP` in a Shell (`amigentd.000 SETUP` on a
68000, `amigentd.os4 SETUP` on AmigaOS 4).

### Windows

Python 3.10 or newer from python.org or `winget install Python.Python.3.13`.
In a terminal (PowerShell):

```powershell
py -m pip install --user pipx; py -m pipx ensurepath
```

```powershell
pipx install amigent
```

Open a new terminal, then:

```powershell
amigent-setup
```

```powershell
amigent-viewer --install
```

Inside WSL the Linux steps below apply, and `--install` still puts Amigent into
the Windows Start menu; `--serve` then runs its server in Windows Python,
because the network does not reach servers inside WSL.

### macOS

```bash
brew install pipx && pipx ensurepath
```

```bash
pipx install amigent
```

```bash
amigent-setup
```

```bash
amigent-viewer --install
```

Allow Amigent access to the local network when macOS asks on its first start.

### Linux

Install `pipx` from the package manager, then `pipx install amigent` and
`amigent-setup`. There is no `--install`; start the remote desktop with
`amigent-viewer`.

`uv tool install amigent` works instead of pipx everywhere. To work on Amigent
itself, clone the repository and run `pip install -e .` in a virtual
environment.

### What setup does

Without an address, `amigent-setup` searches your own /24 network; with one,
for example `amigent-setup 192.168.1.50`, it goes straight there. It copies
`amigentd` (the 68000 build on a 68000, the native one on AmigaOS 4) and the scripts to the Amiga, adds
`amigentd` to `S:User-Startup`, creates the key and, with `openssl` available,
the certificate. It remembers the Amiga under a name, "Amiga" unless you give
`--name A1200`.

Register the MCP server with your agent:

```bash
claude mcp add amigent -- amigent-server
```

```bash
codex mcp add amigent -- amigent-server
```

If the agent does not find `amigent-server`, give it the full path that
`pipx list` shows.

Codex asks before every tool call. To let it work on the Amiga on its own,
add to its entry in `~/.codex/config.toml`:

```toml
[mcp_servers.amigent]
default_tools_approval_mode = "approve"
```

Antigravity reads its servers from `~/.gemini/antigravity/mcp_config.json`, in
the usual `mcpServers` format. Other agents need the command `amigent-server`.
One MCP server can operate every registered Amiga. The agent calls
`amiga_machines()` to discover names, stable IDs, addresses and reachability,
then passes `machine` on each machine-specific tool call. For example:

```python
amiga_aminet_install(machine="Amiga3000", path="util/misc/example.lha", target="Work:Utilities")
amiga_aminet_install(machine="Amiga4000", path="util/misc/example.lha", target="Work:Utilities")
```

Read the package readme and check compatibility on each target first. Wrap
each machine's installation in `amiga_install_begin` and `amiga_install_end`;
run any required installer separately. Results identify the target, and each
machine keeps its own installation and undo records. A failure on one machine
does not roll back a successful installation on another.

Calls for different machines can run concurrently. Calls for the same machine
are serialized. Screen caches, connections, background log followers and
window tracking stay with their machine; there is no shared active-machine
switch. An omitted `machine` uses `AMIGENT_HOST` first, then the saved default,
then the sole registered machine. If several machines have no unique default,
pass the name or ID explicitly. Default-target calls retain their usual output and JSON format.
With several machines registered, an explicit target adds its name and address
to the reply. `amiga_everywhere` runs on all registered machines.

`AMIGENT_POWER_CMD` remains bound to the machine named by `AMIGENT_HOST` when
multiple machines are registered. It cannot switch another machine's outlet.

After updating Amigent, reconnect the MCP client so it reloads the tool schemas.
Existing separate MCP server entries with `AMIGENT_HOST` continue to work.

### When the address changes

Amigent keeps each saved Amiga under a stable internal ID in
`~/.config/amigent/amigas.json`. Renaming it preserves its credentials, notes,
installation records and inventory. Older registries migrate automatically;
the original registry and credential files are retained for recovery.

If a saved Amiga stops answering, Amigent asks the local network for it. An
amigentd from 1.8.0 on answers only a question made with its key, and proves
in its answer that it holds that key; the key itself never travels, and other
computers get no answer at all. An older amigentd is found by a sweep of the
local /24, and a new address counts only when its certificate or key matches.
**Manage Amigas… → Search the network** asks for every saved Amiga at once and
takes the new address of one that moved. To change an address yourself, use
**Manage Amigas… → Edit address**. Duplicate addresses are flagged
and must be resolved before selecting either saved machine.

Typing an IP address into **Connect** opens a one-off connection. It does not
change a saved machine's address, even when another machine was selected.
Previous addresses are migration hints, not aliases that redirect connections.

### Updating

Easiest with the AI agent. Paste this:

    Update Amigent for me, both halves: run "pipx upgrade amigent" on this
    computer, then "amigent-setup --update" for the amigentd on my Amiga.
    Then tell me to restart you, so you get the new tools.

It updates the PC side and the Amiga, whichever is behind, and needs nobody at
the Amiga. By hand:

Update the PC side as you installed it, for example `pipx upgrade amigent`.
When a new version brings a new amigentd, bring the Amiga along by network:

```bash
amigent-setup --update
```

It needs nobody at the Amiga. With several Amigas, give the name:
`amigent-setup --update A1200`. Afterwards restart the AI app (in Claude Code
`/mcp`, or the app itself) and the remote desktop, so they load the new version.

At the Amiga it works without the PC: unpack the new archive from Aminet and
double-click *Amigent-Update* in its drawer. (Double-clicking amigentd itself
only says that one runs already.) That updates only the Amiga half: run
`pipx upgrade amigent` on the PC as well and restart the AI app. From 1.3.0 on
the PC notices a newer amigentd: the agent's next answer starts with a note,
`amiga_status` lists it under `update_pc`, and the remote desktop shows a
message.

From 1.5.0 Amigent notices a new release itself, at most once a day: the AI
agent mentions it once (`amiga_status` lists it under `amigent_update`) and
updates both halves with `amiga_update(apply=True)` once you agree; the remote
desktop shows a slim banner with *Update now*, *Later* and *Skip this version*
(the ✕); after *Later* the offer stays in the ⋯ menu and in *About*. *Update
now* closes the remote desktop, updates the PC and every saved Amiga, renews the
Start menu entry and opens the remote desktop again; what happened is in
`update.log` next to `amigas.json`. Both work for pipx and pip installations; a
source checkout is told to `git pull`. The check asks PyPI for the list of
releases and the GitHub release for its notes, nothing else: no name, no Amiga,
no identifier goes out. `python -m amigent.update off` (or
`AMIGENT_NO_UPDATE_CHECK=1`) switches it off, `python -m amigent.update check`
asks at once.

`amigent-setup --update` also renews `amigent-repair` and its helpers in the
Amigent folder (from 1.5.0). With `--spare FOLDER` it keeps a second Amigent
folder on another disk, with the scripts, amigentd, the key, the certificate and
the repair modules, to repair from when the first disk is gone; the Amiga
remembers the folder, so later updates renew it without the option.

`amigent-setup --update` never puts an older amigentd over a newer one: with the
same version number the date in its version string decides, and a build of your
own with the same number stays. `--force` replaces it anyway, for instance to go
back to the released build.

Either way key, certificate and the start line in `S:User-Startup` (`TLSONLY`
included) stay, and so does the copy for `amigent-repair` in the scripts folder,
which gets the new amigentd too. Should the new amigentd not start, the Amiga
starts the old one again.

## Tools for the AI agent

| tool | purpose |
|---|---|
| `amiga_exec`, `amiga_job`, `amiga_start` | run commands, long jobs and programs |
| `amiga_jobs`, `amiga_job_output` | the background jobs with number and return code; what a job printed so far |
| `amiga_list`, `amiga_read_text`, `amiga_write_text` | read directories, read and write files; `amiga_list(protection=True)` with the protection flags. `encoding="base64"` for binary data, `offset` and `length` read a part, `expected_offset` appends a block at exactly that place; up to 65535 bytes a call (amigentd 1.9.0) |
| `amiga_put`, `amiga_get` | copy files and directory trees in both directions; `amiga_put(preview=True)` shows the plan first, `speed` limits the line; from 256 KB on a file is checked before it replaces the old one, see [Big files](#big-files) |
| `amiga_replace_file` | replace one file: backup, copy, check, and the old one back if that fails |
| `amiga_mkdir`, `amiga_move`, `amiga_delete` | manage files |
| `amiga_screen_text` | the text on the screen, window by window, with positions; far cheaper than a picture |
| `amiga_click_text` | click on visible text, such as a button label |
| `amiga_screenshot` | look at the screen, a part of it or one window (`window=`), PNG or JPEG; or only what changed. A program's own view (LoadView) is pictured as the monitor shows it; `copper="auto"` or a program name rebuilds the display of a program that drives the chipset itself (ProTracker, games) from its copper list. Exact colours at the picture's own size (from 1.9.0 also with more than 256 of them; a picture that has to be made smaller is reduced to 256); an amigentd before 1.8.0 sends graphics card screens with 256 |
| `amiga_screenshot_color` | a region in full colour, for small text and exact colours |
| `amiga_wait_change` | wait until something on the screen, or in a window, changes, matches a checksum or has been still for a while, without sending pictures |
| `amiga_wait_window`, `amiga_wait_text` | wait on the Amiga until a window or a text appears or goes |
| `amiga_wait_task` | wait until a task or program runs, or until it has ended |
| `amiga_wait_file`, `amiga_wait_up` | wait until a file is there, gone or complete (CRC-32), or until the Amiga answers again |
| `amiga_do` | several clicks, keys, waits and commands in one call, then one look |
| `amiga_pause_screen` | stop all screen reading for a while, so a test or benchmark has the CPU |
| `amiga_snapshot` | every task with state, priority and stack, and free Chip and Fast memory with the largest blocks, in one call; `count` and `every` for several in a row while a program loads |
| `amiga_watchdog` | the last pictures before a hang, kept on the PC: start, stop, status, show; a hang goes to disk with the time of the last answer and the power state; the remote desktop plays it, see [Replay of a hang](#replay-of-a-hang) |
| `amiga_turn` | on a shared Amiga: whose turn it is, take a turn (`wait=True` stands in line), give it back; see [Several agents, one Amiga](#several-agents-one-amiga) |
| `amiga_screens`, `amiga_screen_front` | list all screens and which one the chipset output shows, bring one to the front; `amiga_screenshot(screen=...)` pictures one behind without moving it |
| `amiga_ui_tree`, `amiga_ui_click` | windows and gadgets as text, click a gadget by its label or number |
| `amiga_windows`, `amiga_window_close` | the windows alone, with the program's task; close one by its id |
| `amiga_menus`, `amiga_menu_select` | menus as text, pick an item by name |
| `amiga_click`, `amiga_drag`, `amiga_mouse_move`, `amiga_button` | mouse, including menus and icons; `hardware=True` presses left or right through the mouse port's pins, for programs that read the hardware (ProTracker, games) |
| `amiga_type`, `amiga_key` | keyboard, through the Amiga's keymap |
| `amiga_mouse_relative` | mouse movement for games that ignore the pointer position; `hardware=True` moves the mouse port's own counters, for programs that read them (ProTracker, games) |
| `amiga_arexx`, `amiga_rexx_ports` | ARexx commands to any program with an ARexx port |
| `amiga_arexx_sample` | one ARexx command every few seconds, sent on the Amiga itself, all results in one reply |
| `amiga_opus` | Directory Opus 5 through its own ARexx port, without clicking: list, open and read windows, select entries, run Opus commands such as Copy. Needs RexxMast. DOpus4Vamp, a Directory Opus 4 for the Vampire, has its own shell command `DOpusCmd` for this: run it with `amiga_job`, and with `-p DOPUS.2` while Opus 5 runs as well |
| `amiga_play_mod` | play a MOD from the Amiga's disk in a HippoPlayer that is already running; it says "playing" only when the player itself reports this very file. It doesn't stop another track and saves no playlist, but may add the MOD to the list in memory. Needs RexxMast and amigentd 1.8.0 |
| `amiga_break` | Ctrl-C (or D, E, F) for a running command or a job by its number |
| `amiga_status`, `amiga_inventory` | memory, volumes, installed programs and versions, the CPU and FPU ("68040 with FPU (68040.library loaded)"); after a crash the guru in words and what happened before |
| `amiga_report` | a report about a problem for the user to attach: versions, connection, last calls and errors with times, system data, a screenshot if wanted; a preview first, names, addresses and paths as placeholders, never keys |
| `amiga_update` | is a newer Amigent out, and what is new; with `apply=True` (after the user agrees) updates this PC and every saved Amiga |
| `amiga_loaded` | libraries, devices, resources, running programs and resident modules in memory, with versions |
| `amiga_where`, `amiga_memory` | name an address (program and hunk, library function, ROM module); read memory as hex, text or 68k code; `prog hunk 4 +$10` (or `task=`, `hunk=`, `offset=`, kept inside the hunk) and the vectors below $400 (ExecBase at 4) work too |
| `amiga_tasks`, `amiga_task` | all tasks with priority, state and stack, programs that run twice marked; change a priority, send Ctrl-C to F; `stack=N` names what a task waits for and its return addresses |
| `amiga_locks` | who holds the layer locks of a screen and its windows, and who waits |
| `amiga_cpu` | CPU load per task, sampled on the Amiga itself; under Emu68 also the real MIPS |
| `amiga_flight` | what happened in the last minutes, from amigentd's flight recorder: busiest tasks, a task that ran without waiting and those it starved, free memory, hung file systems; the copy from before a restart, and what this PC read last when the Amiga is away |
| `amiga_stuck` | what hangs now: a file system with requests waiting, since when, who waits and for what; file calls amigentd let go of; a requester on the screen; what can be done |
| `amiga_emu68`, `amiga_emu68_jit` | under Emu68 (PiStorm and other Pi boards): Emu68 version, the Pi, boot options, temperature, under-voltage and throttling, JIT counters; JIT settings while it runs, taken back with one call, per program, see [EMU68.md](EMU68.md) |
| `amiga_graphics`, `amiga_screen_modes` | the graphics board: Picasso96 or CyberGraphX, card and chip driver with versions, the Zorro bus, Warp3D and MiniGL; the Picasso96 screen modes with the colour depths switched on, one switched on or off after a copy (`confirm=True`), undone in one call |
| `amiga_emu68_card` | Emu68's boot partition on the PiStorm's SD card, read only: kernel and version, board variant, Kickstart, `cmdline.txt` options explained, free space, problems; `check=True` reads every file |
| `amiga_emu68_option`, `amiga_emu68_kickstart`, `amiga_emu68_undo` | change one `cmdline.txt` option or the Kickstart file, and take it back; dry run until `confirm=True`, backup on the card and the PC first, see [Emu68's SD card](#emu68s-sd-card) |
| `amiga_emu68_update` | update Emu68 from a release zip on the PC, after checking version, board and VideoCore.card, with a backup of the whole boot partition |
| `amiga_amigus_status`, `amiga_audio_levels` | an AmiGUS card: which driver holds PCM, wavetable and codec, without reserving anything; its left and right output level over a few seconds |
| `amiga_benchmark` | how fast the Amiga is, in MB/s and million operations a second: CPU, FPU, Chip and Fast RAM, a file on disk (raw reads optional, 64-bit past 4 GB), blitter, screen copy and graphics card, and the network to the PC both ways, packed and unpacked, with the round trip of a command; each run kept per machine with its configuration and what was installed since, drops named, machines side by side, the limit in words |
| `amiga_drag_measure` | drag a window by its title bar and time every step: median, p95, max, steps it did not follow |
| `amiga_window` | move or resize a window in one step, by its id or part of its title; Intuition keeps it on the screen and within its limits (amigentd 1.8.0) |
| `amiga_quiet_monitor` | amigent-monitor stops drawing for a while, so it does not spoil a measurement |
| `amiga_software_failure` | a Software Failure requester: its text, the guru in words (for a line-F guru whether the FPU or its library is missing), and Suspend (never Reboot); a WarpOS or PowerUP crash window in words, and closing it |
| `amiga_ppc` | a PowerPC board, read only: the card, the 68k CPU beside it, WarpOS or PowerUP with versions, the flash ROM, 68040/68060.library, patches at boot, known conflicts; the PowerPC tasks with their load; the crash window |
| `amiga_trace` | tracepoints: the registers of a program when it gets to an address, without stopping it |
| `amiga_memory_write` | patch RAM, only when amigentd runs with `ALLOWPOKE` |
| `amiga_disks` | every disk as a map: partitions as mounted and as the RDB (or an MBR) stores them, file system, block size, boot priority, buffers, Mask, MaxTransfer, and what is odd in words; only with `ALLOWDISKS`, see [Disks and backups](#disks-and-backups) |
| `amiga_disk_image` | a whole disk or one partition into an image file on the PC while the Amiga runs: packed, checked, resumable, free blocks left out; only with `ALLOWDISKS` |
| `amiga_disk_history` | the disk backups in the store on the PC: list, what changed between two, check one, write one out as an image, prune |
| `amiga_hrtmon` | load HRTmon (Aminet dev/debug/HRTmon) for the user at the Amiga; entering it halts the system, so the agent never does |
| `amiga_gurus` | guru codes in words, the last one and those MCP logged; a line-F guru against this Amiga's FPU |
| `amiga_state` | before and after: memory, open libraries, tasks and ports, to find leaks |
| `amiga_screen_diff` | compare the screen, or one window, with a saved picture: share changed, boxes, a picture of it; or the region's checksum |
| `amiga_create_project`, `amiga_build` | a new C program with a vbcc build script, compiled on the Amiga; `fpu="auto"` builds FPU code for the FPU this Amiga has, `target="warpos"` a PowerPC program for WarpOS |
| `amiga_pointer` | read the Intuition pointer in pixels on the front screen |
| `amiga_everywhere` | one command on every Amiga Amigent knows, the results compared |
| `amiga_emulator` | for an Amiga in WinUAE 6.1: start and quit it, a disk in DF0:, pause, registers, memory, the custom chips (Paula, copper, sprites), a whole-machine save before installing |
| `amiga_image_list`, `amiga_image_get` | look into a disk image on this PC (a hard disk .hdf with its partitions, one partition, an .adf): list and search files, take some out with their date, protection and comment |
| `amiga_image_compare`, `amiga_image_diff` | what differs between an image and the Amiga now, or between two images: new, changed and removed files |
| `amiga_twin` | a test twin: a copy of the Amiga in WinUAE from its disk image, on a working copy; start, boot (time and what got loaded), stop, diff, reset, discard |
| `amiga_pistorm` | the classic PiStorm emulator under Linux on the Pi, over SSH: its configuration (with undo), restart, log, the Pi's temperature and power |
| `amiga_link` | whether data travel packed, the measured speeds, and setting it by hand |
| `amiga_install_begin`, `amiga_install_end`, `amiga_install_undo`, `amiga_installs` | installations that can be taken back |
| `amiga_aminet_search`, `amiga_aminet_readme`, `amiga_aminet_install` | find and install software from Aminet |
| `amiga_run`, `amiga_debug_log` | run a program under test, with its kprintf and Enforcer output; FPU code is not started on an Amiga without an FPU |
| `amiga_follow` | copy a growing log or the debug output to the PC while it grows, so it survives a hang |
| `amiga_pi_network` | on a PiStorm with Emu68: the Pi's Ethernet or Wi-Fi as a second network interface, switched on probation (see below) |
| `amiga_serial_log` | record the Pi's serial debug output on the PC through a USB serial adapter (see below) |
| `amiga_clipboard` | read or set the Amiga's clipboard |
| `amiga_notes`, `amiga_note` | what the agent learned about programs on this Amiga, for next time |
| `amiga_viewer` | open the remote desktop |
| `amiga_notify` | tell the user something through a desktop notification for this Amiga; at most 3 a minute and 30 an hour (see [Notices](#notices)) |
| `amiga_restart`, `amiga_power` | restart, and mains power if a smart plug is set up; both ask first while a program without the OS runs |
| `amiga_capture` | a USB HDMI capture device for the Amiga's own video output (see [Programs without the OS](#programs-without-the-os)) |
| `amiga_find` | find the Amiga again after its address changed, or set its address |

Gadgets without a readable label, such as GadTools buttons or MUI gadgets, come
with a small picture of each one and a number, so the agent can still click the
right one.

Text or picture: for information (a Shell's output, a requester's message, a
list) the agent reads the text amigentd records, a few hundred bytes. For
layout, graphics, icons and games, or when the text says something is missing,
it takes a picture, best of just that part. The remote desktop always shows
the picture.

Packing: when the Amiga packs much faster than its network carries (a PiStorm
or a 68080 behind a plipbox, say), replies, files and screen tiles travel
packed. Amigent measures both and decides; `amiga_link("off")` or
`AMIGENT_COMPRESS=off` switches it off, `fast` or `best` on.

#### Big files

With amigentd 1.9.0 a file from 256 KB on goes into a scratch folder next to its
target first. Only when its size and CRC-32 are right does it replace the old
file, which keeps its protection bits and comment. This holds for `amiga_put` and
for *Send file* in the remote desktop; smaller files go together in one batch.

- **The line dropped, or something restarted?** Repeat the same copy. The PC
  remembers the scratch folder, checks what is already there and sends the rest.
- **Room:** the volume needs space for the old and the new file at the same time.
- **The old file is in use?** Then the new content is written into it in place. If
  a copy of the old file has to stay, the answer names its folder.
- **From the Amiga to the PC** the old local file stays until the new one is
  complete and checked. A file that grows meanwhile, such as a log, comes as it was
  when the copy began. A replaced file keeps its permissions, and a symbolic link
  stays: the file it points to is replaced.
- **Without an AI agent:** `python -m amigent.transfer <address> <file> <target>`, for
  example `python -m amigent.transfer 192.168.1.50 disk.hdf Work:disk.hdf`, copies one
  file and goes on after an interruption when you run it again, with an older amigentd
  as well (there without the scratch folder). Use the Python that Amigent is installed in.

Preview of a copy: `amiga_put(local, target, preview=True)` changes nothing
and shows what the copy would do: new, changed, unchanged and
newer-on-the-Amiga files with sizes, the time the line will take, names the
Amiga cannot take (characters outside Latin-1, two names that differ only in
case and become one, and names longer than the target's file system takes:
30 characters on OFS and FFS, 107 on SFS and long-name FFS, 31 on PFS3 unless
it was set up for more; the file system comes from the disk map of amigentd
1.7.0 with `ALLOWDISKS`, otherwise a name over 30 characters is only a
warning), what gets
overwritten and whether an open installation copies it aside first, the room
it needs and has, and files that are protected or held by a program. A big
folder costs a few round trips: one listing of the whole tree, then CRCs of
the files of the same size. The plan has a token; `amiga_put(plan=token)`
carries out exactly that plan, `leave_out=[...]` takes single files or folders
out. If something changed in between, on the PC or on the Amiga, nothing is
copied and the new plan comes back. The remote desktop's send dialog shows
the same plan, where single files can be left out.

Speed limits: copies in both directions can be held to a rate, `speed="50"`
for 50 KB/s or `speed="25%"` for a share of the measured line, per call, or
for an Amiga with `"speed"` in `amigas.json` or `AMIGENT_SPEED`. The PC paces
what goes over the wire, after packing; the Amiga does no extra work. On
lines slower than about 2 MB/s the agent's big copies are `polite` unless
told otherwise: they take the whole line while nobody needs it, drop to a
quarter of it while the screen is in use (the remote desktop shows a moving
picture or someone types, or the agent looks at the screen), and halve that
while the remote desktop's answers stay slow. `speed="full"` turns that off.
The remote desktop lists running copies, also the agent's, with their speed,
a choice of limit and a pause button, and its own downloads the same way. A
pause falls between two files or blocks, never inside one, so a download of a
single file can be slowed down but not paused.

Jobs: `amiga_job` gives every background job a number. Several can run at
once; `amiga_jobs` lists them with their return codes, `amiga_job_output`
reads what one printed so far (with amigentd 1.4.0 also while it runs; the
Shell passes output on in blocks of a few KB) and `amiga_break(job=n)` stops it.

Installations that can be taken back: `amiga_install_begin(name, folders=...)`
records the folders an installation may touch and copies aside, on the Amiga
itself, what undo needs. The folders named in `folders` are copied whole. The
system folders (C:, LIBS:, DEVS:, S:, L:, ENVARC:, SYS:WBStartup,
SYS:Classes) are only recorded with name, size and date, which takes one
listing instead of copying thousands of files. Of them, only these are
copied: S:Startup-Sequence and S:User-Startup, the files named in `touch`
(for example `touch="LIBS:foo.library"`), and files that
`amiga_aminet_install` or `amiga_put` are about to overwrite while the
installation is open. `full=True` copies the system folders whole, as
before 1.5.0.

A record shows that a file changed, but it can't bring back the old content.
So `amiga_install_end` names every system file that changed or was deleted
without a copy, and `amiga_install_undo` removes what came, restores what it
has a copy of, and names the files it could not restore. When the installer
is known to write system files, name them in `touch`.

Before anything is copied, the answer gives an estimate: files, bytes, and
time, which gets more accurate after each backup on that Amiga. It also checks
the free space on the drive that holds the copies. Above 2000 files, 32 MB
or 5 minutes, nothing is copied until the call is repeated with
`confirm=True`; `estimate_only=True` only gives the estimate. The copying runs
as a background job at low priority, which can be followed with
`amiga_job_output` and stopped with `amiga_break(job=n)`. The job writes a
marker as its last step, only when every copy went well; a backup without
the marker is never used, and `amiga_install_end` refuses until it is there.
Records and copies from earlier versions still work with undo.

After a crash: amigentd reports exec's last alert, and Amigent puts it in
words: `8100000C` is "exec.library: the memory list is insane; dead end". The
PC keeps the agent's last calls for each Amiga, so `amiga_status` also says
what was done and which programs ran just before the Amiga went away.

### Disks and backups

`amiga_disks`, `amiga_disk_image` and `amiga_disk_history` read disks block by
block, past every file permission, so they are off unless the user turns them
on: start `amigentd` with `ALLOWDISKS` (on its line in `S:User-Startup`, or as
a tool type), and never with `AMIGENT_READ_ONLY`. Nothing here writes to a
disk.

`amigent-setup --allow-disks` puts `ALLOWDISKS` on amigentd's line in
`S:User-Startup`, after it says what that allows and the person at the
keyboard types `yes`; it never does so on its own or without a terminal.
`amigent-setup --no-disks` takes it off again. The rest of the file stays as it
was, and the old one is kept as `S:User-Startup.pre-allowdisks`. The change
counts from the next start of amigentd. `--update` keeps the switch; a repair
after an OS update writes the start line without it, so disk reads are off
again until allowed once more.

`amiga_disks` shows each disk with a bar of its partitions, from the mounted
DOS devices and from the disk's own partition table (the Rigid Disk Block, or
an MBR on a FAT card), so partitions that are not mounted or are damaged show
up too. The remote desktop shows the same map under About, This Amiga, Disks:
a bar per disk with its partitions and the findings in the page's language. It
names what is odd: "DH2 starts before DH1 ends", unused space, a
partition past 4 GB the driver cannot reach, a mounted geometry that differs
from the table.

`amiga_disk_image("DH0", "D:/backup/dh0.hdf")` copies a partition (or a
whole unit, `"scsi.device:0"`, with its RDB) into an image file. WinUAE opens
it as a hardfile as it is. Next to it goes a manifest, the image's name plus
`.json`, with the machine, the disk, the partition table, a checksum per
64 KB group and the SHA-256 of the whole image; its format is in
[PROTOCOL.md](PROTOCOL.md#disk-images). The copy runs in the background at
low priority and paced, so the Amiga stays usable; `amiga_disk_image()` shows
how far it is, with speed and time left, and `stop=True` stops it.

- Every piece carries a checksum the Amiga made, and travels packed when
  that pays.
- Free blocks of OFS and FFS partitions are left out and are zeros in the
  image, so a half-empty partition is quick. Other file systems are copied
  whole.
- Groups that change during the copy are read again, and the result says
  whether the image is consistent. Close programs that write to the disk
  first if it is not.
- After a broken link, a restart of either side or a full disk on the PC,
  the same call goes on where it stopped.

Each copy is also kept as a backup in a store in the Amigent folder
(`store=False` leaves it out). The store keeps each group once, across
backups, partitions and machines. The next backup of the same disk asks the
Amiga for its checksums first and fetches only the groups that changed, so a
weekly backup of a mostly unchanged disk carries little over a slow line.
Without `path` a copy goes only into the store. `amiga_disk_history` lists the
backups, says what changed between two (`compare="A B"`: the groups, the
partitions and, where the file system can be read on the PC, the files that
are new, changed or gone, by size, date and protection), reads one back and
checks it (`verify=`, with `check_amiga=True` also what differs on the Amiga
now), writes one out as a full image (`rebuild=`, `path=`), and prunes older
ones by count (`keep=`) or age (`days=`).

Memory and code: `amiga_loaded` shows what really runs, such as the AHI
driver in memory rather than the files on disk. `amiga_where` names an
address, for example a guru's or one from a debugging tool: program, hunk and
offset; library function through the library's jump table; or ROM module.
`amiga_memory` reads up to 64 KB of RAM or Kickstart ROM, never custom chips
or boards, as hex, text or 68k disassembly with the names of library calls
(`jsr -132(a6)` becomes `exec Forbid`). An address can be given as
`dos.library/Write`.

Emulators: WinUAE 6.1 has a GDB server. With `"gdb": "127.0.0.1:2345"` in the
Amiga's entry in `amigas.json`, and WinUAE started with
`-s debugging_features=gdbserver -s gdb_port=2345 -s cpu_threaded=false`,
`amiga_emulator` pauses and resumes the emulated CPU, reads registers and memory
even when the Amiga hangs, and saves or restores the whole machine. Then
`amiga_install_begin` also saves a state file, an undo of everything but the
disk changes.

Disk images on the PC: `amiga_image_list` reads a whole hard disk image with
its Rigid Disk Block, one partition alone, or a floppy, without an Amiga and
without an emulator. A manifest next to the image (the image's name plus
`.json`) names the partitions when there is one. OFS and FFS are read, with
international mode and directory caches, and PFS3; so are the Amiga disks inside
a PiStorm SD card image (MBR partitions of type 0x76). SFS and long file names
(`DOS\6`, `DOS\7`) are named but not read yet. `amiga_image_get` takes files
out with their Amiga date; `amiga_image_compare` lists what is new, changed or
gone on the Amiga against the image (TREE with CRC-32), and how to bring a file
back with `amiga_replace_file`. `amiga_image_diff` does the same for two images.
In the remote desktop, More, Files in a backup does the same by hand: it lists
the images in Amigent's folder (or takes a typed path), browses and searches a
partition, saves a file to the PC, and brings one back to the Amiga with the
present file kept in a backup folder first.

A test twin: `amiga_twin(action="create", image=..., kickstart=...)` writes a
WinUAE configuration from the Amiga's CPU, FPU, memory and screen, on a working
copy of the disk image in Amigent's folder; the image itself is never changed.
The Kickstart is a ROM file you name, or one read from your own Amiga with
`amiga_twin(action="read_kickstart")`; it stays on this PC. `start` and `stop`
run it. `boot` waits for the copy's own amigentd, which WinUAE's bsdsocket
emulation makes reachable on this PC, says how long the boot took and keeps
what is loaded as a baseline. `diff` shows changed files, startup scripts and
assigns against the backup, and while the twin runs, what got loaded against
that baseline, `reset` copies the backup again, `discard` removes the twin. A twin has
no expansion boards, no PiStorm or Emu68, no network or sound hardware, and the
emulator's speed; every result says so.

Classic PiStorm: the original PiStorm software runs as the program `emulator`
under Linux on the Raspberry Pi, with `.cfg` files such as `default.cfg`.
`amigent-fleet --pi NAME pi@address` keeps the Pi's address with the Amiga's
entry (`"pi"` in `amigas.json`). `amiga_pistorm` then logs in with the system's
`ssh` and your own key: `BatchMode=yes`, your `known_hosts`, no passwords
stored. Log in once yourself first (`ssh pi@address`) so the host key is
known; a port or key file goes into `~/.ssh/config`. It tells whether the
emulator runs from a systemd unit or was started by hand or a script, which
`.cfg` it reads, and the Pi's temperature and under-voltage state
(`vcgencmd`). It shows the `.cfg`, changes it after showing the difference
(a copy stays next to it on the Pi, and `undo` puts it back), restarts the
emulator the way it was started, and reads its log (the unit's journal, or
the file its output goes to). Nothing changes without `confirm=True`;
restarting and files owned by root need `sudo` without a password on the
Pi. Not for Emu68, which has no Linux.

Debugging a program: `amiga_create_project` writes `main.c` and a vbcc build
script, `amiga_build` compiles it on the Amiga, `amiga_run` runs it with its
kprintf and Enforcer output. Addresses in that output get names: a hit at
`PC: 0A12B4C0` says `myprog hunk 0 +$3D4`. `amiga_trace("set", address)` puts a
tracepoint there: when the program passes, its registers and the top of its
stack are kept and it runs on. `amiga_state` before and after a run lists what
it left: memory, open libraries, tasks, ports. `amiga_tasks` shows how much
stack each task uses, with a warning near the end. `amiga_screen_diff`
compares the screen with a saved picture, for tests of how a program looks.
`amiga_everywhere` runs one command on all known Amigas and compares.

The FPU: Amigent reads it from exec's AttnFlags, which amigentd reports, and
on a 68040 or 68060 also whether `68040.library` or `68060.library` is loaded;
the chip's FPU lacks some instructions (FSIN, FETOX and others) that the
library emulates. Emu68 on a PiStorm (told by its `devicetree.resource`) runs
all of them itself, so there it says "68040 with FPU (Emu68)", and with Emu68's
`nofpu` option no FPU. Without AttnFlags (an older amigentd) it falls back to what
`C:CPU` prints. A line-F guru is then explained: no FPU means the program needs
one; an FPU without its library means the library is missing. `amiga_build`
builds without FPU code by default, so the program runs on every Amiga;
`fpu="auto"` uses vbcc's `-fpu=68881` with `m881.lib` for a 68881/68882 and
`-fpu=68040` with `m040.lib` for a 68040/060, and is refused on an Amiga
without an FPU. Projects created before 1.5.0 need a new build script for it.
Before `amiga_run` starts a program on an Amiga without an FPU, or on a
68040/060 without its library, it looks through the program's code hunks for
FPU instructions; on an Amiga without an FPU it does not start one that has
them (`check_fpu=False` runs it anyway). This is a heuristic: a program may
test for an FPU before using it.

### The Pi's network on a PiStorm

A PiStorm Amiga often reaches the network through a slow adapter at the
parallel or serial port, while the Raspberry Pi behind it has Ethernet or
Wi-Fi. `amiga_pi_network()` only reads and tells what is possible: whether
Emu68 runs, which drivers are in `DEVS:Networks`, which TCP/IP stack is
installed, the interfaces in `DEVS:NetInterfaces` and the speed today.

| driver | for | comes from |
|---|---|---|
| `genet.device` | the Ethernet port of a Pi 4 or CM4 | the emu68-genet project; it needs a recent Emu68. The Pi 3's Ethernet sits on its USB hub and has no Amiga driver |
| `wifipi.device` | the Wi-Fi of a Pi 3, Pi 4 or Zero 2 W | Emu68-tools; many PiStorm distributions have it already |

Emu68 does not tell AmigaOS which Pi it runs on, so the report names what
each driver needs instead.

`amiga_pi_network("setup", "ethernet", confirm=True)` (or `"wifi"`) sets the
Pi's network up as a second Roadshow interface, `pieth` or `piwifi`, with
DHCP. The existing interface is not changed. The steps:

1. The interface file goes to `net/` in the Amigent folder on the Amiga,
   not yet to `DEVS:NetInterfaces`.
2. A probation script starts with `Run`. After the probation time (90 s by
   default, `probation=`) it takes the new interface down
   (`ConfigureNetInterface pieth STATE=DOWN`) unless the PC has confirmed.
   It needs no network, and since nothing in `DEVS:NetInterfaces` changed
   yet, a restart forgets the interface as well.
3. `AddNetInterface` brings the interface up. The PC waits for its address
   and connects there with the Amiga's key or certificate. If that works it
   confirms, measures the speed, copies the file to `DEVS:NetInterfaces`,
   writes a repair module and moves Amigent's entry for the Amiga to the new
   address.

`amiga_pi_network("undo")` takes the interface down, removes only the file
Amigent added, and moves the entry back. Amigent sets up only Roadshow; for
AmiTCP or Miami the report says so. Wi-Fi names and passwords are entered by
the user on the Amiga, where `wifipi.device` expects them; they never pass
through Amigent. The Pi's boot partition (`config.txt`, `cmdline.txt`) is
never read or written.

### The Pi's serial debug output

When an Amiga with Emu68 freezes hard, the Amiga cannot tell anything any
more, but Emu68 still writes its messages to a serial line of the Pi. A USB
serial adapter on the PC can record them:

```
pipx inject amigent pyserial        # or: pip install "amigent[serial]"
amigent-serial --list               # the serial ports this PC has
amigent-serial COM5                 # or /dev/ttyUSB0; Ctrl+C stops
```

`amiga_serial_log("start")` does the same inside the MCP server, and
`"stop"`, `"status"` and `"show"` go with it. Each line gets the PC's time and
goes to `serial/<id>.log` in the config folder. Nothing is ever sent on the
line. `amiga_debug_log` adds what came since its last call, also while the
Amiga does not answer. When the Amiga does not answer, `amiga_status` gives
the last lines, and after a restart it gives the lines from before it.

Wiring, from the PiStorm documentation:

- Use a 3.3 V TTL adapter only. A 5 V adapter or a real RS-232 port (±12 V)
  damages the Pi. Connect GND, and the Pi's data line to the adapter's RX.
  The adapter's TX stays unconnected; Amigent only listens.
- PiStorm32-lite: pin 0 of the debug connector (marked with a square) carries
  the data; GND is on the same connector.
- Classic PiStorm: the line is not on a connector; the data is on GPIO 26
  (pin 37 of the Pi's 40-pin header). It is not GPIO 14/15, the Pi's usual
  UART.
- Speed 921600 baud (Emu68 says 921.6 kBit), 8N1. FTDI adapters are known to
  work at this speed. Emu68's `fast_serial` mode is synchronous and needs an
  FT232H with its own tool; Amigent does not read it.

Emu68 writes JIT messages only with `debug` (and `disassemble`) in
`cmdline.txt` on the Pi's boot partition. Amigent does not write that file;
the user adds the words there. At boot this output can go past 200 MB, so
Emu68 can limit it at run time to a range of 68k addresses through its
control registers DBGCTRL, DBGADDRLO and DBGADDRHI.
`amiga_serial_log("narrow", low="$00F80000", high="$00FFFFFF", verbose=1,
confirm=True)` sets them with a small program written to `RAM:`, and
`"wide"` sets verbosity 0 for every address again. Only code translated
after that follows the new setting; the program clears the JIT cache for
this. Amigent runs it only when Emu68's `devicetree.resource` is loaded,
because on a real 68k CPU these instructions would crash.

Graphics boards: `amiga_graphics` reads what is loaded (`rtg.library`,
`cybergraphics.library`, the `.card` and `.chip` drivers, Warp3D and MiniGL),
the graphics boards in expansion.library's list, and `Version FILE` of
`LIBS:Warp3D.library` and `LIBS:minigl.library`. `amiga_screen_modes` reads
`DEVS:Picasso96Settings` and shows each resolution with its depths;
`need="640x480x32"` says why a program does not get a mode. Switching depths
on or off (`action="on"` or `"off"`, `confirm=True`) first copies the file to
`DEVS:Picasso96Settings.amigent-undo` (the first state also to
`.amigent-orig`); `action="undo", confirm=True` puts it back, a second undo
redoes. Picasso96 reads the file when it starts, so a change counts after a
restart. With CyberGraphX the board is only recognised; modes are managed for
Picasso96. On a card in a Zorro II slot every look at the screen reads the
card over the slow bus, so the remote desktop asks for smaller pieces and looks
less often there, and `amiga_screenshot` suggests a region; a ZZ9000 keeps its
own encoder, and PiStorm, UAE and CPU-slot cards stay as they were. The ZZ9000, Picasso II and IV,
CyberVision 64 and 64/3D, CyberVisionPPC, BlizzardVisionPPC, Merlin, Piccolo,
Spectrum, Retina, Domino, Vampire SAGA, Mediator cards and CyberGraphX are not
tested with this: their names come from the Zorro ID table and the driver
names, and `amiga_graphics` says so.

### A report for problems

`amiga_report`, or *Problem report…* in the remote desktop, makes one file to
attach to a bug report: Amigent's and Python's versions, the settings, the
connection, the last calls on this Amiga with their errors and times, its system
data and volumes, the Pi's serial line if recorded and, if wanted, a screenshot
(then the file is a ZIP with the text and the picture).

Before anything is saved there is a preview. Names, addresses and folders on the
PC are replaced by placeholders unless you choose to show them: `<amiga-1>`,
`<address-2>`, `<home>`. The same machine or address keeps its placeholder in the
whole report, and the text around it stays as it was. Model names such as A1200
stay. Keys, tokens, passwords and private keys are never included, whatever you
choose. Nothing is sent anywhere; the file lands in `~/.config/amigent/reports/`
(or where the browser saves downloads), and you attach it where you want.

## Emu68's SD card

On a PiStorm, Emu68 starts from the FAT partition of the Pi's SD card:
`config.txt` names the Emu68 file (`kernel=`) and the Kickstart
(`initramfs kick.rom`), `cmdline.txt` holds Emu68's options. A mistake there
and the Amiga does not start, and nothing on the Amiga can fix it. The
`amiga_emu68_*` tools therefore go carefully:

- `amiga_emu68_card` only reads. It finds the partition among the mounted
  volumes (or takes `volume="BOOT:"`), so the partition has to be mounted on
  the Amiga with a FAT file system. To write to it from the Amiga the card
  driver needs `sd.unit0=rw` (`emmc.unit0=rw` on a Pi 4); that makes the whole
  card writable, partition table included, so set it only while needed.
- Nothing is written unless the user has created a file `amigent-write-ok.txt`
  in the boot partition. Amigent never creates it.
- Every writing call shows its plan and writes nothing until it is called
  again with `confirm=True`.
- Before writing, the files it replaces are copied to `amigent-backup/<id>/`
  on the card and to the settings folder on the PC (`emu68/<machine>/<id>/`),
  each with a `manifest.json` of sizes and checksums, and checked. If that
  fails, nothing is written.
- New files are written next to the old ones as `<name>.amigent-new`, read
  back, and only then swapped in and read back again. On a failure the old
  file goes back. Only the files the plan names are touched; never
  `cmdline.txt` or the Kickstart during an update, never FPGA files, never the
  Amiga partitions.
- An update first checks the Emu68 version on the card against the new one,
  the board variant (the file names changed with Emu68 1.1: `Emu68-pistorm`
  was the CPLD PiStorm in 1.0 and is the PiStorm32-lite in 1.1), and the
  version of `LIBS:Picasso96/VideoCore.card`: Emu68 1.1 needs 1.5, which does
  not work with 1.0. Then it backs up the whole boot partition. After the
  restart, `amiga_emu68_update(after_restart=True)` checks that the new Emu68
  runs, by the versions of the drivers it brings in its ROM. Emu68 1.1 takes
  most options from overlays in `config.txt`; the update names the
  `cmdline.txt` options this concerns.
- When PiStormBoot is installed, use its boot menu for changes by hand;
  Amigent leaves its files alone.

**Try changes on a second SD card with a copy of the system first.**

### Rescue from the PC

If the Amiga no longer starts after a change, a power cycle does not help: the
Pi always starts what is on the card. Then:

1. Switch the Amiga off, take the SD card out of the Pi and put it into a card
   reader on the PC. The boot partition appears as a drive (Windows), under
   `/Volumes` (macOS) or under `/media` (Linux).
2. With Amigent on the PC, list the backups and check one:

   ```
   python -m amigent.emu68card list
   python -m amigent.emu68card verify <backup folder>
   ```

3. Show what a restore would write, then write it:

   ```
   python -m amigent.emu68card restore <backup folder> <card drive>
   python -m amigent.emu68card restore <backup folder> <card drive> --yes
   ```

   The backup folder can also be the one on the card,
   `<card drive>/amigent-backup/<id>`. Files the change added stay on the card;
   they do no harm.
4. Without Amigent: copy everything inside `amigent-backup/<id>/files/` on the
   card to the top of the card, replacing the files there. The `README.txt` in
   that folder says the same.
5. Eject the card safely, put it back into the Pi and switch on.

Never format or repartition the card for this; only files are copied.

PowerPC boards: `amiga_ppc` reads a CyberStorm PPC or Blizzard PPC from
expansion.library's board list (phase5, manufacturer 8512), tells which kernel
is in memory (WarpOS `powerpc.library` or PowerUP `ppc.library`, and the
bridges between them: ppclibemu, `powerpc.library` V7), the flash ROM's version
from its SCSI driver (`cybppc.device`, `blizzppc.device`), the 68040/68060
libraries, PPC patches in the startup scripts (BPPCFix, BK_RemPPCLib,
InitPPCLib, BPPCFixFix, CSPPC233Fix) and combinations known not to work, such
as both kernels at once. It only reads: nothing is opened or loaded that was
not active, and the flash ROM is never written. With WarpOS running it also
runs WarpOS's own tools: `showinfo` for the PowerPC and its clock, `stat` for
the PowerPC tasks and their load, which `amiga_tasks` then lists below the 68k
tasks. They are found along the Shell's path, or in the folder that
`AMIGENT_WARPOS_TOOLS` or `amiga_ppc(tools=...)` names. A WarpOS crash window
(`ENV:PowerPC/crashfile`) is read by `amiga_software_failure` and `amiga_run`:
the exception in words, the task, SRR0, LR and DAR named like a 68k crash
address, and the stack pointer for Aminet's checkstack. `amiga_build(folder,
target="warpos")` builds with vbcc's `+warpos` configuration; vbcc needs its
ppc-warpos target (Aminet `dev/c/vbcc_target_ppc-warpos`) on the Amiga.
PowerUP programs are not built yet. The board numbers, tool output and crash
text follow the documentation and WarpOS 4.0; reports from owners are welcome.

## Remote desktop

- **Screen.** Only the 64x64 pixel tiles that changed are transferred, the area
  around the mouse pointer first. Chipset screens come in their own colours,
  graphics-card screens in full colour (amigentd 1.8.0; 256 colours before).
  Your mouse and keys always go before the picture, so the Amiga reacts at once
  even while the screen is catching up.
- **Picture colours.** For graphics-card screens, the chip at the right of the
  status bar, or *Picture colours* in the ⋯ menu: *Automatic* sends parts with
  many colours (photos, gradients) roughly first while you work over a slow line
  and exact as soon as the screen is still; the chip shows how much is exact
  already. *Always exact* never sends anything rough, *Economical* keeps to 256
  colours, the least data, for a plipbox or a mobile line. Over a fast line
  *Automatic* is exact all the time. When the Amiga lacks the memory for full
  colour (twice three bytes a pixel, and 2 MB left over), it sends 256 colours
  and the chip says so.
- **Windows.** A drag on a window's title bar or size gadget draws an outline
  in the remote desktop, and the window moves or changes size on the Amiga once,
  when you let go (amigentd 1.8.0): over a slow line it does not crawl across
  the screen picture by picture. Esc lets go without moving it. A click on the
  title bar stays a click. *Drag windows as an outline* in the ⋯ menu switches
  it off.
- **Screens.** With two or more open screens, a list in the middle of the toolbar
  shows them and brings the one you pick to the front; it also has *Workbench to
  front* and *Next screen*.
- **Which output.** With a graphics card, a chipset screen in front (a game, a
  tracker, SysInfo) moves the picture to the Amiga's own video output; on a
  PiStorm that is the RGB port, not the Pi's HDMI. The window says so once and
  keeps a small *On the Amiga's video output* note with the screen mode while it
  lasts. The AI agent hears the same in `amiga_screenshot`, `amiga_screens` and
  `amiga_status`.
- **Mouse and keyboard.** Click, drag, right button for menus, mouse wheel.
  Characters are typed through the Amiga's keymap, so umlauts and AltGr
  characters arrive correctly. *Game mode* (tab *Mouse & games*) captures the
  mouse and sends its movement instead of a position, and sends keys by position,
  held as long as you hold them; Esc leaves it. *Advanced* has the two halves as
  separate switches.
- **Panel.** Four tabs: *Keys* (Esc, Tab, Del, Help, Return, F1 to F10, cursor
  keys, and both Amiga keys, Ctrl, Alt and Shift for the next key with one click
  or locked with a double click), *Programs* (menu shortcuts such as Open, Save
  and Quit, and the clipboard), *Mouse & games* and *Shell* (Ctrl-C, Ctrl-D,
  Ctrl-\). In a narrow window the panel becomes a sheet at the bottom.
  *Keyboard shortcuts* in the ⋯ menu lists what the PC keyboard does.
- **Files.** *Send file* in the toolbar, or drag files onto the screen. You
  choose the target folder on the Amiga; the transfer is checked with a checksum
  and asks before replacing a file. A big file that broke off goes on when you send
  it again, see [Big files](#big-files). *Get file* lists the Amiga's folders with
  their files; select one and *Get* saves it in the PC's downloads.
- **Clipboard.** In the *Programs* tab and the ⋯ menu: *Amiga → PC* copies the Amiga's clipboard to the PC, *PC →
  Amiga* puts the PC's clipboard on the Amiga's, to paste there with Right
  Amiga+V. Text only.
- **Text.** *Type text* sends a block of text; Ctrl+V sends the PC's clipboard.
- **View.** Fit to window or 1:1, full screen (where the Windows or Cmd keys act
  as the Amiga keys), screenshot as PNG, and *Restart Amiga…* in the ⋯ menu,
  which writes pending data to disk first. Light and dark appearance follow the
  system or are set in the ⋯ menu. The status bar shows screen size, link speed,
  ping, the response (from a click or key until the next change is on the screen),
  free memory and, while something moves, how often a second the picture is redrawn;
  a click opens *About → Connection*. With amigentd 1.9.0 the Amiga itself says when
  the picture changed, so on a fast line changes show soon after they happen; an
  older amigentd still works, only less smoothly.
- **Pause the picture.** *Pause the picture* in the ⋯ menu stops the Amiga
  reading its screen for 1, 5 or 15 minutes, so a test, a benchmark or a demo
  has the CPU and the chip bus to itself. The window keeps the last picture and
  shows the time left; mouse, keys and files keep working. *Resume* ends it
  early. The pause holds for every client: the AI agent's screenshots wait as
  well. On the Amiga, a script can do the same through ARexx:

  ```rexx
  address AMIGENT
  'PAUSE 300'   /* seconds; without a number it tells the seconds left */
  /* ... the test ... */
  'RESUME'
  ```

- **Scripts that type.** amigentd's ARexx port also brings a window to the
  front and types into it, through the Amiga's own keymap:

  ```rexx
  address AMIGENT
  'ACTIVATEWINDOW "Shell*"'   /* rc 5 when no window title matches */
  'TYPE "dir RAM:<return>"'   /* keys in angle brackets: <ctrl c>, <lamiga q> */
  'KEY "esc"'
  'BUSY'                      /* "menu" or "held" while a menu or popup holds Intuition up */
  ```

- **System information.** *About Amigent* in the More menu (⋯), tab *This
  Amiga*, shows Kickstart and Workbench versions, CPU, FPU, the connected
  amigentd, memory, the network stack and the free space of each volume.
- **Problem report.** *Problem report…* in the More menu (⋯) makes the same
  file as `amiga_report`, see [A report for problems](#a-report-for-problems). The
  preview changes with each choice; *Save report* downloads exactly what it shows.

![Choosing the target folder on the Amiga](screenshots/send.png)

![System information on the This Amiga tab of the About window](screenshots/about.png)

`amigent-viewer --install` adds Amigent to the Start menu, the desktop and
*Installed apps* on Windows (from WSL or a Windows Python), or puts `Amigent.app`
into `~/Applications` on macOS. Starting it a second time brings the open window
to the front. After an update, run `--install` again. `amigent-viewer
--uninstall` removes everything.

On macOS the app is signed with a Developer ID and notarized, the same app for
every Mac; what differs per Mac is in `~/.config/amigent/app.json`. The first
start asks for access to the local network, which it needs to reach the Amiga,
and a capture device for access to the camera.
`scripts/build-mac-app.sh` builds, signs and notarizes it again; without the
signed app, `--install` builds an unsigned one with the Xcode tools.

![SysInfo on its own chipset screen in the remote desktop, dark appearance, with the screen menu open](screenshots/screens.png)

### Replay of a hang

The recording has to run before the hang: ask your AI agent to start the watchdog
("keep the last pictures while I try this"). It takes a picture every two seconds
and keeps the last 30, unless you ask for something else, until you stop it or the
AI app ends.

While `amiga_watchdog` runs, the last pictures before a hang go to the PC's disk.
When the Amiga stops answering, the remote desktop offers them with *Show the last
pictures*, and again when the Amiga is back; ⋯ → *Replay of a hang…* lists the
older recordings.

The timeline marks the last change of the picture, the last click, changes of
control and the moment of the last answer. Space plays, ← and → go picture by
picture, PgUp and PgDn from marker to marker, Home and End to the ends.

- A gap in the pictures is drawn as one, with its length and, if known, the reason.
  Long gaps and the silence at the end are shortened on the timeline; their labels
  tell the real length.
- What a recording does not contain is said, not guessed. Recordings made before
  1.9.0 have no clicks and no changes of control.
- A click is the time of a button press and whether amigentd confirmed it, never
  the place. Keys and text are not recorded, nor the names of the agents.
- Clicks and changes of control come from the AI agent that runs the watchdog and
  the remote desktop it opened with `amiga_viewer`. A remote desktop started on its
  own is another program: its clicks are missing there.
- No answer does not have to be a crash: the network may be gone, or a program runs
  without the OS.

Everything stays in `hangs/` in the settings folder. Nothing is sent, and the Amiga
is not restarted.

## Programs without the OS

WHDLoad installs and most demos switch the operating system off. From then on
amigentd and the network are gone until the program quits, which to the PC
looks like a crash. When the AI agent starts WHDLoad or a `.slave`, Amigent
keeps a note of it:

- tools that lose the connection say that the program took the OS along, which
  key quits it (read from the slave, otherwise usually F10) and that it has to
  be pressed on the Amiga's own keyboard;
- `amiga_restart` and `amiga_power('off')` ask first instead of cutting the
  power of an Amiga that is busy playing; `force=True` goes ahead;
- the remote desktop shows what runs and since when, and connects again by
  itself once amigentd is back.

A program started from the Amiga itself, say from iGame, can't be told this
way; the connection is just lost.

### A capture device

To see such programs, the Amiga's own video output has to reach the PC. A USB
HDMI capture stick does that, behind an RGB-to-HDMI converter on a classic
Amiga. Amigent reads it with [ffmpeg](https://ffmpeg.org), which has to be
installed (Windows `winget install ffmpeg`, macOS `brew install ffmpeg`, Linux
the package manager).

Choose the device in the remote desktop under ⋯ → *Capture device…*, or let the
AI agent do it with `amiga_capture(action="devices")` and
`amiga_capture(action="set", device=...)`. The device is kept per Amiga.

- The remote desktop switches to the capture picture by itself while a program
  without the OS runs or a chipset screen is in front, with a note that this is
  the capture picture; *Back to amigentd* and ⋯ → *Show the capture picture*
  switch by hand. Mouse and keys don't go through the capture picture.
- ⋯ → *Capture picture in a corner* keeps it small in a corner next to the live
  picture, for setups where both outputs show something.
- `amiga_screenshot` and `amiga_wait_change` fall back to the capture device
  while a program without the OS runs, and say so. The agent can then see when
  a game reached its title screen or quit back to the Workbench.

Without a capture device, the agent can't see programs without the OS.

## Several Amigas

Run `amigent-viewer` to see **Your Amigas** when several machines are registered.
With one saved machine it opens that desktop directly. An explicit name, such
as `amigent-viewer "Amiga 2"`, opens that machine.

The Amiga menu at the left of the toolbar is in every desktop and in the
overview. It lists each machine with its state, opens **All Amigas at a glance**,
connects to an address, and **Manage Amigas…** provides **Rename**,
**Set default**, **Edit address** and **Remove**. Removing an entry keeps its
credentials and history on disk. The default is used by tools that need one
machine; the viewer still shows the overview when several are registered.

Each Amiga is checked every 20 seconds without taking over another viewer's
screen connection. Each Amiga needs its own credentials from `amigent-setup`.

### The dashboard

**Your Amigas** is a live dashboard with one card per Amiga: a small picture of
its screen, how long it has been running, the CPU load, free memory, the fullest
disk, the Pi's temperature on Emu68, and the last thing the AI agent did there.
An Amiga that restarted, runs low on memory, has a full disk, kept a guru from
before its last reset, or stopped answering gets a red frame and the reason on
its card.

The cards stay cheap. Only cards that are on screen are looked at closely: their
numbers every 20 seconds, the picture of what changed at a pace that leaves most
of the line free, the volumes every minute, the load every minute (a short
sample of ten looks), the temperature every five minutes. An Amiga whose card
nobody sees gets a SYSINFO every three minutes, enough to notice a restart, a
full disk or a guru. While someone moves the mouse at the Amiga or the agent
works there, the optional questions wait three times as long. An open remote
desktop shares its picture with the card.

- Click a card to open its desktop in place. **New tab** (or Ctrl+click) opens
  it in a tab, **Beside** (or Shift+click) above the cards, next to other ones,
  so several can be watched at once.
- Filter by name, address or group, or show only the Amigas that need
  attention, are reachable or are not.
- **⋯ → Group…** puts Amigas into named groups. Drag cards to set their order,
  or press Alt with an arrow key on a focused card. The arrow keys alone move
  between cards. Order and groups are kept on the PC.
- The bar above the cards runs one action on the selected Amigas, or on all
  shown when none is selected: a command, a file into a folder, an amigentd
  update, or a restart. Update and restart ask first. Each Amiga gets its own
  line with its result; one that fails never hides the others.

### Notices

Amigent tells when something ends or goes wrong: a background job, a long copy
or an update ends, an Amiga restarts, a disk runs full, a guru turns up. The AI
agent can tell something itself with `amiga_notify`, at most 3 times a minute
and 30 times an hour per Amiga.

Notices come as the system's own notifications through the remote desktop. They
are off until you allow them: the bell at the top right of **Your Amigas** asks
the browser once. Until then, and while the page has the focus, notices show on
the page and in the bell's list. **⋯ → Notices…** on a card sets, for that Amiga,
which kinds are told, a quiet time (notices are only listed meanwhile) and
whether they come without sound. A machine that stops answering and low memory
are off by default.

The same dialog can also show notices on the Amiga itself, in a small window
that amigentd opens on the Workbench screen. It never takes the focus, waits
while a game has its own screen in front or a program without the OS runs,
gathers several notices in one window and closes by itself after a few seconds.
This is off by default and needs amigentd 1.7.0.

The same controls are available from the command line:

```bash
amigent-fleet --add A1200 192.168.1.50
amigent-fleet --rename A1200 "Desk Amiga"
amigent-fleet --default "Desk Amiga"
amigent-fleet --address "Desk Amiga" 192.168.1.51
amigent-fleet --list
amigent-fleet --remove "Desk Amiga"
```

Adding a machine never replaces an existing machine's address. Use the explicit
address control to correct a saved mapping. `amigent-fleet` also opens the
overview directly.

### Saving several and choosing the default

Run `amigent-setup --name NAME` for each Amiga (with its address, for example
`amigent-setup 192.0.2.11 --name A500`), or add one that is already set up with
`amigent-fleet --add A500 192.0.2.11`. The first Amiga saved becomes the
default. Change it with `amigent-fleet --default A500` or **Manage Amigas… →
Set default**. Removing the default makes the first remaining Amiga the
default. `amiga_machines()` lists every saved Amiga with its ID and marks the
default.

### Naming one in a tool call

Every tool that works on one Amiga takes `machine`, a saved name or ID:

```python
amiga_status(machine="A500")
```

Without `machine` a tool uses `AMIGENT_HOST`, then the default, then the only
saved Amiga. With several saved and none of these (for example after editing
`amigas.json` by hand), it refuses and asks to name one. An unknown name or
address is refused too. Earlier addresses of an Amiga no longer find it; its
name, ID, current address and earlier names do.

`AMIGENT_POWER_CMD` and `AMIGENT_GDB` belong to the Amiga that `AMIGENT_HOST`
names. With several saved and no `AMIGENT_HOST`, `amiga_power` refuses, even
for the default, and `amiga_restart` does not cycle the power. For a smart
plug, add a second MCP server entry with `AMIGENT_HOST` and
`AMIGENT_POWER_CMD` for that Amiga; for WinUAE, set `"gdb"` in its entry in
`amigas.json`. `AMIGENT_KEY`, when set, is used for every Amiga, so leave it
unset with several.

### The remote desktop without an address

`amigent-viewer` without an address connects straight away only when exactly
one Amiga is saved. Otherwise, also with none saved, it opens **Your Amigas**,
whatever the default is. `amigent-viewer A500` opens that Amiga. An address,
such as `amigent-viewer 192.0.2.10`, opens a one-off connection, even when it
is a saved Amiga's address: it is not searched for when the Amiga moves. Use the
name in shortcuts and in `AMIGENT_HOST`.

### Files per Amiga

Everything lives in `~/.config/amigent/` (or `$XDG_CONFIG_HOME/amigent/`).
`amigas.json` holds the saved Amigas, each with an ID such as
`amiga-0123456789abcdef0123456789abcdef`. Key and certificate are
`key-<id>` and `tls-<id>.pem`; notes, installation records, the inventory, the
journal, `amiga_follow`'s copies (`follow/<id>/`) and the serial log
(`serial/<id>.log`) are filed under the same
ID. The ID is made on each PC, so the same Amiga has a different ID on another
PC.

`amigas.json` is checked when it is read. A damaged file is reported with its
path and what is wrong, and the tools refuse until it is mended; it is not
treated as empty.

Updating from 1.4 or earlier copies the files named after an Amiga's name or
address (`key-A1200`, `tls-192.0.2.10.pem`) to the new names. The old files
stay where they were, and the registry as it was is kept as
`amigas.pre-id.json`. Files whose name two Amigas could claim, such as an
address both had, are not copied; save the right one as `tls-<id>.pem` by hand.
The common `key` serves only an address that is not saved; on migration it is
copied to the Amiga only when just one was saved.

To use an Amiga from a second PC, copy its key and certificate there as
`key-<address>` and `tls-<address>.pem` and then run
`amigent-fleet --add NAME ADDRESS`; adding copies them to the new ID. With the
keys in the system's store, use the export below instead.

### Where the keys are kept

Where the system has a store for secrets, `amigent-setup` keeps the keys there,
and `key-<id>` only says where to find them:

| system | store |
|---|---|
| Windows (a Windows Python) | DPAPI for your Windows user; the file holds the encrypted key, which only you on this PC can open |
| macOS | the login keychain, through `/usr/bin/security` |
| Linux | the desktop's Secret Service through `secret-tool`, when it is installed and a desktop session runs |
| WSL, Linux without `secret-tool` | the file, readable only by you, as before |

Nothing extra is installed for this. WSL keeps files because it has its own
`~/.config/amigent/` and cannot open a Windows store reliably; a key that a
Windows Python stored with DPAPI opens only in that Windows Python.

The first `amigent-setup` that finds a store moves the keys already on the PC
there, once. Each key is written to the store and read back before its file is
changed; a key the store does not give back stays in its file. `amigent-setup`
says where the key is.

- `amigent-setup --keys show` lists where each key is, never the key itself.
- `amigent-setup --keys store` moves the keys into the store; `--keys file` moves
  them back into files, for example when the store is locked for a background
  process. `AMIGENT_KEY_STORE=file` keeps new keys in files.
- A locked or missing store ends the connection with a message that says which
  store and these ways back. `AMIGENT_KEY` works as before.
- `amigent-setup --export-keys FILE` writes all keys, the pinned certificates and
  the saved Amigas into one file, encrypted with a pass phrase of at least 10
  characters. `amigent-setup --import-keys FILE` on the second PC puts them into
  that PC's store; keys already there are kept. Delete the file afterwards.

The export uses only Python's standard library: scrypt derives two keys from
the pass phrase, SHAKE-256 makes the keystream, and HMAC-SHA256 over the whole
file is checked before anything is decrypted. The pinned certificates stay
files: they are public, and nothing secret is in them.

## Several agents, one Amiga

From 1.8.0 several AI agents (say Claude Code and Codex, or two sessions), a
remote desktop and you can share one Amiga. amigentd keeps the turns.

- **Looking is always free.** Screenshots, screen text, reading files, task lists,
  the flight recorder: nobody waits for those.
- **What changes something asks.** Mouse, keys, commands, writing, renaming and
  deleting files go ahead as before while nobody has taken a turn. When an agent
  must not be disturbed, for an install or a test run, it takes a turn:
  `amiga_turn(action="take", seconds=600, why="installing WHDLoad")`. The others
  are told who has the Amiga, for how long and why, and
  `amiga_turn(action="take", wait=True)` stands in line until the turn comes. The
  line goes by priority (0-99, default 50), then by waiting time;
  `take_over=True` takes a turn from a lower priority, and the one it came from is
  told by whom and why. `amiga_turn(action="give")` gives it back; a turn also ends
  by itself after its time. `amiga_do` takes a short turn for its steps by itself,
  so no other agent clicks into the middle of a sequence.
- **You come first.** amigentd tells its own input from the Amiga's real mouse and
  keyboard. For three seconds after you used them (`PRESENCE`) the agents wait,
  and the PC tries again by itself, so an agent never types into the middle of
  your typing. What you do in the remote desktop counts as you too.
- **Hands off.** Press **Ctrl Alt H** on the Amiga (`HANDSKEY` changes the
  key), click *Pause agents* in the remote desktop or the button in
  `amigent-status`, or make Amigent inactive in Exchange: every agent keeps its
  hands off until you do it again. A small window on the Amiga says so. Only a
  person can do this; agents cannot lift it.
- **Your own scripts** on the Amiga can take a turn too, with priority 95:
  `rx "address AMIGENT 'TAKE 600 nightly backup'"`, and `'GIVE'` when they are done.
  `ENDTURN` ends whoever's turn it is.

Each agent's connections carry its name, `AI agent on <PC> (<number>)` unless
`AMIGENT_NAME` says otherwise. An older amigentd, or an older Amigent on the PC,
simply has no turns and works as before. The details are in
[the protocol](PROTOCOL.md#turns).

## How it works

```
  AI agent ---- MCP ---- amigent-server ---+
                                           +--- :6801 --- amigentd   screen, mouse, keys,
  browser window --- :6810 ----------------+                         commands, files
       (remote desktop, local only)
```

`amigentd` is a small daemon in C. The screen client and up to four command
channels share one port. For the screen it keeps the last picture and sends only
the 64×64 tiles that changed. Chipset screens go out as the bitplanes the Amiga
keeps anyway, so a 68000 has almost nothing to convert; graphics-card screens go
out as tiles with their own small palette. Each tile is packed, often as the
difference to the picture the PC already has, or to the same picture scrolled.
Mouse and keys sent during a picture are carried out between its tiles. A
helper process at the lowest priority notices changes by comparing the planes
in chip RAM, so asking about an unchanged screen costs one network round trip
and the Amiga only a few percent of its CPU. It also reports
the screens, windows, gadgets and menus that Intuition knows. On a command
channel it runs Shell commands, reads and writes files and reports memory and
volumes; a long command doesn't hold up the screen.

Earlier installs used [amigactld](https://github.com/tbdye/amigactl) by tbdye
for commands and files. Amigent still talks to it when an older `amigentd` is
running; `amigent-setup --with-amigactld` installs it on request. amigactld is
a separate program under GPLv3, downloaded from its author and not part of this
repository.

The wire format is in [PROTOCOL.md](PROTOCOL.md).

## After a system update

A large OS or AmiKit update can remove startup entries. `amigent-repair` restores
what is missing and leaves everything else unchanged.
[`scripts/make_icon.py`](../scripts/make_icon.py) creates a desktop icon for it.
A small module per program in `repair.d` restores installed programs, their
settings and menu entries; see
[`src/native/amiga/examples/repair.d/example.repair.txt`](../src/native/amiga/examples/repair.d/example.repair.txt).

## Settings

| variable | default | meaning |
|---|---|---|
| `AMIGENT_HOST` | the remembered Amiga | name or address of the Amiga |
| `AMIGENT_AMIGA_DIR` | `SYS:amigent` | folder for the scripts on the Amiga |
| `AMIGENT_FLUSH_VOLUMES` | `SYS:` | volumes written to disk before a restart |
| `AMIGENT_POWER_CMD` | | command taking `on` or `off`, for a smart plug |
| `AMIGENT_VIEWER_PORT` | `6810` | port of the remote desktop, on 127.0.0.1 only |
| `AMIGENT_FLEET_PORT` | `6820` | port of the overview, on 127.0.0.1 only |
| `AMIGENT_KEY` | | key for `amigentd`, if not taken from `~/.config/amigent/` |
| `AMIGENT_KEY_STORE` | the system's | `file` keeps new keys in files; also `dpapi`, `keychain`, `secret-service`, see [Where the keys are kept](#where-the-keys-are-kept) |
| `AMIGENT_TLS` | `auto` | `off` talks to `amigentd` unencrypted even with a certificate |
| `AMIGENT_REQUIRE_TLS` | off | `1`: TLS with the pinned certificate or no connection at all, see [Security](#security) |
| `AMIGENT_SPEED` | | limit for copies: `full`, `polite`, KB/s such as `50`, or a share such as `25%`; also `"speed"` in `amigas.json` |
| `AMIGENT_READ_ONLY` | off | `1`: the MCP server offers only tools that change nothing, see [Security](#security) |
| `AMIGENT_GDB` | | `host:port` of WinUAE's GDB server, when not set as `"gdb"` in `amigas.json` |
| `AMIGENT_WINUAE` | | WinUAE's program, when not set as `"winuae"` in `amigas.json` |
| `AMIGENT_NO_UPDATE_CHECK` | | `1` stops looking for new releases (also `python -m amigent.update off`) |
| `AMIGENT_POWER_STATE_CMD` | none | a command whose last line says the power state, noted with a hang by `amiga_watchdog` |
| `AMIGENT_NAME` | `AI agent on <PC> (<number>)` | the name this agent's connections give amigentd, shown to others waiting for a turn |
| `AMIGENT_COLOUR` | exact for the agent, *Automatic* in the remote desktop | graphics card screens: `full` always exact, `auto` busy parts roughly first, `fast` 256 colours |
| `AMIGENT_OPENSSL` | found by itself | the `openssl` program to use |
| `AMIGENT_FFMPEG` | `ffmpeg` on the path | the ffmpeg program, for a capture device |
| `AMIGENT_SSH` | `ssh` | the ssh program, for `amiga_pistorm` |

An Amiga's entry in `amigas.json` can also hold `"gdb"`, `"winuae"`,
`"winuae_config"` (its `.uae` file, for `amiga_emulator("launch")`), `"pi"`
(`[user@]address` of a classic PiStorm's Raspberry Pi, for `amiga_pistorm`) and
`"devpack"` (the folder with vbcc and the NDK, for `amiga_build`).

On the Amiga, `amigentd` takes `SETUP`, `KEY=file`, `PORT=number`, `QUIET`,
`TLSONLY`, `NOTEXT` (don't note the text programs draw; the agent then takes pictures),
`NODEBUG` (don't record kprintf output), `ALLOWPOKE` (writing memory), `ALLOWDISKS` (reading disks block by block),
`HANDSKEY=keys` (the hands-off hotkey, default `ctrl alt h`), `PRESENCE=seconds`
(default 3) and `CX_PRIORITY=number` from the command line or, started from Workbench,
from the tool types of its icon. It answers ARexx on the port `AMIGENT` (`STATUS`,
`CLIENTS`, `VERSION`, `PAUSE`, `RESUME`, `ACTIVATEWINDOW`, `TYPE`, `KEY`, `BUSY`,
`HANDS`, `TAKE`, `GIVE`, `ENDTURN`, `HANDSOFF`, `HANDSON`, `MARK`, `HELP`, `QUIT`; see
[the protocol](PROTOCOL.md#arexx)), and `amigent-status` shows the same in a small
window, with whose turn it is and a hands-off button. `amigent-monitor` opens a window that lists what the agent does: each tool
it calls and the commands, files, clicks and keys that reach `amigentd`. Its tool
types: `NAME` (for the greeting), `WIDTH`, `HEIGHT`, `LEFT`, `TOP`, `FONT`, `SIZE`
(a fixed-width font). The window can be sized, and its zoom gadget switches
to a compact size; below 56 columns the side panel gives way to the log. Esc
or the close gadget ends it, C clears the log.

On a PiStorm with Emu68 the side panel has a PISTORM section: the Emu68
version, the Pi model, the temperature, and whether the Pi is throttled, has
too little voltage or is at its temperature limit, each as *now*, *earlier*
(since power on) or *no*. It reads only, through Emu68's `devicetree.resource`
and, for temperature and throttling, `mailbox.resource`; without that resource
those rows say *unknown*. On an Amiga without Emu68 the section says *not
found*. The readings come every ten seconds at most, only while the section is
on a screen in front, never while `amigentd` measures (`amiga_quiet_monitor`
and its benchmarks keep the monitor still), and not at all after the key P
(again P to resume) or with the switch `NOPISTORM` (tool type or Shell).

## Security

- `amigentd` asks every connection for a key. `amigent-setup` makes one per
  Amiga and stores it in `S:amigent.key` on the Amiga and in `~/.config/amigent/`
  on the PC. A wrong key costs a one-second pause and closes the connection.
- With `openssl` on the PC and AmiSSL on the Amiga, `amigentd` also accepts TLS
  on port 6802, and the PC accepts only the certificate `amigent-setup` made for
  that Amiga. Once that works, `amigent-setup` starts `amigentd` with `TLSONLY`:
  other computers then get in only encrypted (`--allow-plain` keeps the plain
  port open). Should AmiSSL or the certificate on the Amiga break, they don't
  get in at all until it is mended at the Amiga; see
  [PROTOCOL.md](PROTOCOL.md#tls) for how. Without TLS the connection is
  unencrypted, and someone who can read your network traffic could read the key
  too. When an encrypted connection fails, the monitor window and
  `T:amigent-tls.err` on the Amiga have the reason (amigentd 1.9.0).
- `AMIGENT_REQUIRE_TLS=1` makes the PC side refuse anything but TLS with the
  pinned certificate: no pin, `AMIGENT_TLS=off`, a failed handshake or another
  certificate end the attempt before a byte reaches a plain port. There is no
  fallback to `amigactld` and no sweep of plain ports for a moved Amiga; asking
  by key (amigentd 1.8.0) still finds it, as that gives nothing away, and
  `amiga_find` with an address still works. A refused TLS port is not
  explained from the plain port's hello. `amiga_restart` waits on the TLS port:
  gone once it takes no connection, back once the pinned `amigentd` says hello,
  with up to 30 seconds for a slow handshake. `amiga_machines` and the overview
  count an Amiga as reachable only there.
- `AMIGENT_READ_ONLY=1` makes `amigent-server` offer only `amiga_list`,
  `amiga_pointer`, `amiga_screen_text`, `amiga_tasks`, `amiga_loaded`, `amiga_notes` and
  `amiga_installs`, for every saved Amiga (`machine=`). Every other tool, and
  any tool added later, is neither listed nor run, whatever the AI app's own
  tool switches say, and the server refuses to start if anything else is
  registered. Its command channel sends only the commands those tools need
  (DIR, TEXT, TASKS, LOADED, SYSINFO), it does not fall back to `amigactld`, it
  opens no screen connection (that one carries mouse and keys), and
  `amigent-monitor` gets no line per tool. `amiga_tasks` leaves out the
  PowerPC section (it runs WarpOS's `stat`), and the server does not look for
  a new Amigent release. Its instructions to the AI name only those seven tools.
  `amiga_list` lists one directory at a time there, never recursively. The
  disk tools are not offered there, and the command channel does not send
  DEVICES, RAWREAD or BLOCKSUM. With
  mcp 1.7 or later these tools carry the MCP hint `readOnlyHint`; hints are
  for the AI app, the server does the enforcing. These tools do show the
  Amiga's file names, screen text and tasks to the AI.
- What `AMIGENT_REQUIRE_TLS` does not cover: the link to WinUAE's GDB server
  (`amiga_emulator`, `amiga_trace` on an emulator) is plain TCP on the PC;
  `amiga_pistorm` uses ssh and `amiga_serial_log` a local serial port. The
  remote desktop, the overview and `amigent-setup` follow the variable only
  when they see it, so set it for them too when they are started on their
  own.
- Reading disks block by block (`amiga_disks`, `amiga_disk_image`) needs
  `amigentd` started with `ALLOWDISKS`; without it amigentd refuses. It only
  ever reads; no write command is ever sent to a disk.
- amigentd answers on its UDP port (6801) only a question made with its key,
  at most 16 a second, and its answer carries proof that it holds that key
  (HMAC-SHA-256). The key is never sent, and other computers on the network get
  no answer at all: not even that an Amiga is there.
- Setup commands only work in `SETUP` mode, which `amigent-setup` switches off.
- The remote desktop and the overview listen only on the PC itself and need the
  token in their address.

Keep the Amiga in your home network and do not forward its ports.

## Building amigentd

vbcc and the NDK are needed; AmiKit's DevPack includes both. The AmigaDOS
script [`src/native/amiga/build-amigentd`](../src/native/amiga/build-amigentd) builds it on the Amiga
from `src/native/amiga` (SOURCE defaults to `daemon/amigentd.c`); `CPU 68000 TO amigentd.000` makes the 68000
build, `DEVPACK Work:DevPack` points it to another DevPack folder. `scripts/make_release.py` packs the
release archive on the PC, without an Amiga and without an `lha` program: `-lh5-` with level 1
headers, OS `A`, the drawer as a path extension, protection bits, file comments and one date for
every file, the form the Amiga's own `LhA -r -x a` writes. The same files and the same date give
the same bytes; the date is `--date`, `SOURCE_DATE_EPOCH`, the version's date in `CHANGELOG.md`
or the last commit's time. It unpacks the archive again and compares every file, and writes next
to it the Aminet readme, the release notes from `CHANGELOG.md` and a manifest with size, CRC and
SHA-256 of every file. `--on-amiga HOST` lets the Amiga's LhA test and unpack it as a last check;
`--pack-on-amiga HOST` packs with LhA on the Amiga as before.

`scripts/aminet_check.py` (also run by `make_release.py`) checks a release for Aminet before the
upload: the readme's fields, lengths and characters, the archive's name, contents, dates and
versions, file names of earlier releases, and what Aminet has published now. It prints one list of
findings with the reason and the fix; an error stops the upload. `--offline` leaves aminet.net out.
`--upload` sends `amigent.lha` and `amigent.readme` to Aminet after a check without errors, and
only after you type `upload` on a terminal. Tests for the PC side: `python3 -m pytest -q`.

A cross compiler on the PC works too: `m68k-amigaos-gcc -O2 -m68020 -noixemul -s
-o amigentd src/native/amiga/daemon/amigentd.c` (GCC 16 from the `amigadev/crosstools:m68k-amigaos`
Docker image; `-m68000` for the 68000 build). The released binaries are vbcc's and stay in `src/amigent/amiga/bin/`.
The AmigaOS 4 build comes from `src/native/amiga/Makefile.os4` with ppc-amigaos-gcc 11 and the
OS4 SDK, for example in the `walkero/amigagccondocker:os4-gcc11` Docker image:
`docker run --rm -v "$PWD:/src" -w /src/src/native/amiga walkero/amigagccondocker:os4-gcc11 make -f Makefile.os4`
writes `build/os4/amigentd`, which is released as `amigentd.os4`. Its TLS code needs the AmiSSL 5
SDK headers (`AmiSSL-5.20-SDK.lha` from the AmiSSL releases, unpacked to `build/amissl-sdk`): newer
OS4 SDKs carry those of AmiSSL 6, and the build stops when it sees them.
The `amiga` workflow builds amigentd, amigent-status and amigent-monitor this way
whenever something in `src/native/amiga/` changes and keeps them as an artifact of the run.

The benchmark helper `src/native/amiga/tools/amigent-bench.c` is built with vbcc, once for
the 68000 (`amigent-bench`) and once for the 68020 (`amigent-bench.020`); the build lines
are at the top of the file. `amiga_benchmark` takes the 68020 build where the CPU has one.

### Benchmark history and reference list

`amiga_benchmark` keeps each run as JSON under `benchmarks/<machine ID>/` in the Amigent
settings folder, with the date, the configuration (CPU, FPU, chipset, caches, screen mode,
disk device and MaxTransfer, Emu68, the helper's build) and the installations begun since
the run before. The next run names the parts that moved more than 10 % or more than the
runs' own spread, with those changes as the likely causes. CPU and FPU loops are compared
only between runs of the same build.

The network part runs from the PC through amigentd's own commands: a test file
`T:amigent-net.tmp` is written and read back, once unpacked and once packed (where the
link packs), and a small command is timed for the round trip. Its numbers are in KB/s
(1 KB = 1024 bytes) and ms; the address of the Amiga is part of the configuration, so a
change of the line (another interface, another address) shows up as a cause.

`benchmarks/reference.json` is the reference list for `action='compare'`: machine names
with values in the report's units (MB/s, million operations a second), for example
`{"A4000/040": {"fast_read": 38.0, "chip_read": 6.9}}`. `action='keep'` adds the current
machine's last run to it.

### Apollo V4 / 68080 (source-only)

Release packages (wheels, source distributions, and Aminet `.lha` archives) ship
`amigentd`, `amigentd.000`, `amigentd.os4`, `amigent-status` and `amigent-monitor`,
but nothing built for ApolloOS. No prebuilt `amigentd.apollo`, `amigent-apollo-probe`, or
`amigent-monitor.apollo` executable is included in upstream release packages.
`amigent-setup` keeps an existing Apollo daemon in place during a normal update
when no packaged `amigentd.apollo` is present (`--force` installs classic `amigentd`).

To build the Apollo binaries (`build/apollo/amigentd.apollo`,
`build/apollo/amigent-apollo-probe`, and `build/apollo/amigent-monitor.apollo`)
from source:

- With ApolloCrossDev (`GCC-6.50-Stable`, which supports `-m68080`):
  `APOLLOCROSSDEV=/path/to/ApolloCrossDev src/native/amiga/build-amigentd-apollo`
  (add `install` to stage locally into `src/amigent/amiga/bin/`).
- With GCC 16 (`amigadev/crosstools:m68k-amigaos`, as run by the `amiga` GitHub
  Actions workflow into the `amiga-gcc` artifact): upstream GCC 16 rejects
  `-m68080`, so CI passes `CPU_FLAG=-m68020`:
  `make -f src/native/amiga/Makefile.apollo PREFIX="$CROSS_ROOT" CC=m68k-amigaos-gcc CPU_FLAG=-m68020`
  (produces 68020-targeted CI build verification binaries with `-DAMIGENT_APOLLO`).

**Status: experimental.** AUDIO (opcode 49), the Viewer's Hear button and
`amiga_listen` are checked this way:

- Compilation: the Apollo binaries build without warnings with ApolloCrossDev
  GCC 6.5 (Stable and Dev) and with GCC 16 in CI.
- Simulation: the test suite runs the daemon's AUDIO task code against a
  simulated Exec, timer and TLS pump, and the Viewer's Hear against simulated
  PCM and pages.

Reports from V4-SA owners are welcome.

## Translations

Each language of the remote desktop is one file in
[`src/amigent/web/locales`](../src/amigent/web/locales). Copy `en.json`,
translate the values, keep the `{placeholders}` and add the language code to
`LANGUAGES` in `ui.js`. The tests report missing texts.
