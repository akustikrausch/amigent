# changelog

Versions follow [semver](https://semver.org). The number lives in
`src/amigent/__init__.py`, everything else reads it from there.

## 1.9.0 (unreleased)

- amigentd: its screen text no longer slows down a program that paints its window
  into one off-screen bitmap with many labels and then copies it (#93). Every Text,
  RectFill and blit looked through all text kept for that bitmap; on a 14 MHz 68020
  one repaint took 35–40 s instead of about 1.5 s (as reported, with 1.8.0). The text
  is now kept by bands of 16 rows, and only the bands a call touches are looked at;
  a bitmap or layer without text is passed over at once. In a simulation of such a
  paint with 640 labels the work per drawing call went from about 800 list steps to
  about 55 and no longer grows with the number of labels; every label still reads
  with its newest value (#41). With `tests/native/amiga/paint-test` (the regression
  check `paint`), screen text on, medians of steady repaints: on an A1200 with a
  PiStorm (Emu68), 768 labels 300 ms (1.8.0: 450 ms, without screen text 250 ms);
  in an emulated stock A1200 (68020 at 14 MHz, cycle exact), 80 labels 320–400 ms
  (1.8.0: 480–520 ms, without screen text 160–200 ms); every label at its newest
  value in every run. The 35 s of the report did not show with this program; not
  yet checked with Amigram itself or on a real 14 MHz A1200.
- Remote desktop over a thin line: while someone types or clicks and part of a chipset
  screen moves by itself, the PC no longer waits on the whole screen, whose answers
  carried that animation ahead of what the input changed; the sweeps leave it for
  later, as 1.8.0 did. A pointer that only moves keeps the whole-screen wait, so the
  animation goes on. Simulated, medians of three runs, before → after (1.8.0): a 68000
  at 15 KB/s, key on a busy screen 800 → 533 ms (410), eight keys 1118 → 379 ms (451),
  end of a drag 764 → 254 ms (252); 50 KB/s, key 362 → 75 ms, drag 157 → 45 ms. The
  price: a window that opens behind the animation is complete later, 1.06 → 1.53 s at
  15 KB/s (1.8.0: 1.49 s) and 0.44 → 0.53 s at 50 KB/s. Not yet measured on a real Amiga.
- Remote desktop on a fast line: after a key the text cursor's tiles are looked at
  first, before the waiting frame. In a simulated LAN a key showed after 26–29 ms
  instead of 98–127 ms (1.8.0: 46–62).
- `amiga_screenshot` and its changed places give the AI agent every colour of a
  picture shown at its own size, instead of reducing a picture of more than 256
  colours to 256 (the remote desktop was not affected); pictures that have to be
  made smaller are still reduced.
- An upload in the remote desktop no longer fails when the line drops while it asks
  what amigentd can; it goes on, and the file on the Amiga stays as it was meanwhile.
- Replay of a hang shows the recorded gaps also with only two pictures.

- amigent-monitor: a PISTORM section with the Emu68 version, the Pi model, the
  temperature and whether the Pi is throttled, short of voltage or at its temperature
  limit (now, earlier, no). It only reads, through Emu68's devicetree.resource and
  mailbox.resource, every ten seconds at most, only while the section is on the front
  screen and never while amigentd measures; "unknown" for what it cannot read, "not
  found" without Emu68. Emu68 1.0.4 has no mailbox.resource: there temperature and
  throttling stay "unknown". P stops and resumes the readings, NOPISTORM starts with them off.
- The diagnosis of a failed TLS handshake (#89) is tested by running it with the error
  states OpenSSL reports, also with more and longer reasons than its line holds.
- `scripts/regress.py` checks the verified transfers of #54 on the Amiga (`staged`):
  a file large enough for the staging folder, replaced once, with its comment and
  protection kept and nothing left behind.
- `scripts/ab/`: measures any remote desktop client by the pixels it shows on the PC,
  against a test picture on the Amiga (update rate, gaps, key to picture, dragging,
  exact colours, the Amiga's spare CPU).

- The remote desktop is much quicker on a fast line (#84). One request stays open and
  amigentd answers it the moment the picture changes, instead of the PC asking for the
  whole screen every half second (protocol 8, see PROTOCOL.md). On an accelerated A1200 with a
  1920×1080 Workbench over WiFi the picture changed 9.5 times a second while text
  scrolled, with 1.8.0 1.2 times, and a new window was complete after 0.5 s instead
  of 1.1 s. Measured again on 21 December, each version with its own PC side, three
  runs each in turns: 10.9 against 1.3 changes a second, the longest still picture
  0.40 s against 1.38 s, a new window complete after 0.53 s against 0.73 s, all 20
  keys shown (1.8.0: 15), the slowest after 0.11 s against 0.42 s, the 16 colour
  patches exact with both. The price: the text took 5.5 s while watched, with 1.8.0
  4.7 s. Needs 1.9.0 on both sides.
- amigentd: graphics card screens in 15 to 32 bit are compared with a copy in the card's
  own format, and only tiles that changed are converted. Without memory to spare for
  the copy, on AmigaOS 4 and for screens that are not plain memory it reads as before;
  SYSINFO says `direct=1` when the last look went the new way. On a fast line changes are
  packed lightly. While another program wants the CPU, looking and packing keep to
  two fifths of it.
- Watching a slow Amiga costs it far less (#84). On a 7 MHz 68000 (an emulator at that
  speed; not yet on a real A500) a text file that takes
  2.7 s alone took 45 s while somebody watched and moved the pointer; now it takes 5 s.
  Starting a command meanwhile took 27 s, now 1.5 s. Packing a tile of a
  chipset screen is in assembler and about seven times as fast, scrolling is recognised,
  unchanged rows are skipped, and moving the pointer alone no longer makes amigentd
  look at the screen.
- amigentd needs less memory on a 68000 or 68010: the first status question no longer
  takes 330 KB for a moment to time a packing those never use.
- A picture cut short by a dropped line no longer leaves marks behind that could spoil
  a later one.
- Cleaned up: leftovers for amigentd before 1.0 and functions nothing used are gone.
- The remote desktop's page draws neighbouring tiles in one go and sends pointer moves
  at once; a slow page no longer holds up the others. A window dragged as an outline keeps
  the outline until its new picture is there.
- The status bar and *About → Connection* show how often a second the picture is redrawn
  while something moves. *Response* now ends when the change is drawn, not when it
  arrived, so it reads a little higher than before for the same speed.
- A connection that broke in the middle of a picture could leave old parts on the
  screen until they changed again; the picture now starts over.
- Replay of a hang: the remote desktop plays the pictures `amiga_watchdog` kept, on a
  timeline with the last change of the picture, the last click, changes of control and
  the last answer. It offers them while the Amiga does not answer and when it is back;
  ⋯ → *Replay of a hang…* has the older ones. Gaps are shown with their length and
  reason, and what was not recorded is said. Keys and text are never recorded, and
  everything stays on the PC.
- `amiga_watchdog` also notes exact times, looks that brought no picture, the last
  click and changes of control with a hang. The time of a picture is when it had
  arrived, no longer when it was asked for.
- `amiga_play_mod` plays a MOD from the Amiga's disk in a running HippoPlayer and says
  "playing" only when the player itself reports that it plays this very file. It never
  stops another track and saves no playlist.
- `amiga_opus` drives a running Directory Opus 5 through its ARexx port instead of the
  mouse: list and open windows, read a drawer, select entries, run commands such as Copy.
- Fixed: every tool that returns a picture (`amiga_screenshot`, `amiga_screenshot_color`,
  `amiga_do` with a look, `amiga_watchdog` and others) failed over MCP with "Unable to
  serialize unknown type" with the current `mcp` package.
- An agent whose turn was taken over is told to look who has control before it goes on.
- The remote desktop and the overview of several Amigas say that a file is too large
  before they send it, and a refused upload now reaches the page with its reason
  instead of a dropped connection.
- amigentd: every TLS connection makes its SSL object in its own process, and a new
  certificate no longer frees the old one while a connection is being set up. Thanks to
  AmanitaHouse (#88).
- amigentd: when a TLS handshake fails, the reason goes to the monitor window and to
  `T:amigent-tls.err`. Thanks to AmanitaHouse (#90).
- amigentd: several encrypted connections at once no longer push each other out on a
  slow machine. Up to 12 connections may wait to say what they are (before: 4), and an
  encrypted connection waits up to 5 s for the service to take it on.
- Verified file transfers (thanks to reinauer, #54): from 256 KB on, a file goes to
  the Amiga into a scratch folder next to its target, is checked by size and CRC-32,
  and only then replaces the old file, which keeps its protection bits and comment.
  A dropped line or a restart goes on from the checked part; a block sent again is
  never appended twice. When the old file can't be moved (in use, or a program that
  watches it brings it straight back), the new content goes into it in place, as a
  normal write does. Smaller files still go together in one batch. A download keeps
  the old local file until the new one is complete and checked; a file that grows
  meanwhile comes as it was. amigentd: PUBLISH (50), APPEND_AT (51) and READ with a
  range, see PROTOCOL.md. `amiga_read_text` and `amiga_write_text` take base64 and a
  range or an expected offset.
- amigentd needs AmiSSL 5. AmiSSL 6 started a new interface; with AmiSSL 6 installed,
  install AmiSSL 5.27 as well, the two live side by side. The docs and the message for
  a closed encrypted port say so.
- `scripts/regress.py`: the screen text and debug log checks say "skip" with the reason
  when they run against a second amigentd, which cannot hold those hooks; `--hooks`
  counts that as a failure. The `paint` check deletes a log left from an earlier run
  before it starts.
- Known issue (#85): on CaffeineOS (exec 45.20) a "Recoverable Alert 0100 0023" was
  reported when ScreenMode opens, with either of amigentd's patches (screen text or
  debug log). Not seen with OS 3.2; the cause is not yet known. There, start amigentd
  with `NOTEXT NODEBUG`: only the screen text and the debug log are missing (FAQ, guide).

## 1.8.0 (2026-12-13)

- Turns: several AI agents, a person at the remote desktop and the person at the
  Amiga share one Amiga. Looking stays free for everybody (pictures, screen text,
  reading files, task lists); what changes something (mouse, keys, commands, writing
  files) asks whose turn it is. An agent takes a turn for some seconds with a reason
  (`amiga_turn`); the others wait in line, by priority and then by waiting time, and
  are told who has the Amiga, for how long and why. A higher priority may take a turn
  over, and the one it came from is told by whom and why. Turns end by themselves.
  With nobody taking a turn, everything goes on as before. `amiga_do` holds a short
  turn for its steps by itself, so another agent's clicks cannot land in the middle
  of a sequence; it waits in line for that when someone else has the Amiga.
- The person comes first. amigentd tells its own input from the Amiga's real mouse
  and keyboard; for a moment after the person used them (`PRESENCE`, 3 seconds)
  agents wait, and the PC tries again by itself. Input from the remote desktop
  counts as the person too, even when the remote desktop shares its connection
  with an agent.
- Hands off: a hotkey on the Amiga (`HANDSKEY`, Ctrl Alt H), *Pause agents* in
  the remote desktop, ARexx `HANDSOFF` or Amigent made inactive in Exchange keep
  every agent's hands off until the person lets them go on; the notice window says
  so on the Amiga. amigentd is a commodity: Exchange lists it, Remove quits it
  (`CX_PRIORITY`).
- ARexx: `HANDS`, `TAKE`, `GIVE`, `ENDTURN`, `HANDSOFF`, `HANDSON`; scripts on the
  Amiga take a turn with priority 95, so a long job there is not disturbed. STATUS
  tells `turn`, `waiting`, `handsoff` and `commodity`.
- `amigent-status` shows whose turn it is and who waits, and switches hands off
  and on with its button or the H key.
- After a warm restart the minutes before are still there: amigentd keeps the flight
  recorder and the kprintf ring in memory that exec gives back to it after a reset
  (KickMem), so `amiga_flight` shows the snapshots from before the restart and
  `amiga_debug_log` goes on where it stopped, with a line that marks the restart. A cold
  start clears it. ARexx `MARK <text>` writes a line of one's own into that ring, and returns
  0 where there is no ring (NODEBUG, AmigaOS 4).
- `amiga_watchdog` keeps the last pictures before a hang on the PC: a picture every few
  seconds in a ring; when the Amiga stops answering, the ring goes to disk with the time
  of the last answer, what failed and the power state (`AMIGENT_POWER_STATE_CMD`), a
  notice says so, and the return is noted with how long it was gone.
- `amiga_snapshot`: every task with state, priority and stack, and free Chip and Fast
  memory with their largest blocks, in one call; several in a row show the lowest free
  memory, tasks that came or went and stacks that grew while a program loads.
- Clicks through the mouse port: `amiga_click(..., hardware=True)` and `amiga_button`
  press the left or right button on the port's own pins (CIA-A for the left, potgo for
  the right), for programs that read the hardware instead of the input stream, such
  as ProTracker and many games. amigentd pulls a line low, as the button does, and
  leaves it as the system keeps it when it lets go. amigentd reads the port's direction register
  once and writes it once: vbcc had merged the release into the press, so a left
  click through the port never let go again.
- Mouse moves through the port: `amiga_mouse_relative(..., hardware=True)` moves the
  mouse port's own counters (JOYTEST), for programs that read them instead of the
  input stream; together with the hardware clicks a requester that only takes the
  mouse can be answered from afar.
- What the monitor shows when a program brings its own display: a view loaded with
  LoadView is the picture in screenshots and the remote desktop, its largest part as
  shown, instead of the Intuition screen behind it. A program that writes its copper
  list straight to the hardware, such as ProTracker, is pictured with
  `amiga_screenshot(copper="auto")` or the program's name: the PC finds the list in the
  program's chip memory, plays it through line by line, colour changes and a second
  list included, and reads the bitplanes it points at. Sprites are not in it.
- On OS 3.2, mouse buttons go into input.device so that it keeps their state, as for
  the real mouse: programs that ask input.device whether a button is held
  (`PeekQualifier`) get the same answer as with the mouse.
- Keys still held down when a remote desktop connection breaks off are let go, as the
  mouse buttons already were.
- The remote desktop's status bar shows the response: the time from a click or key
  press to the next change on the screen.
- Graphics card screens come in full colour, in the remote desktop and in
  `amiga_screenshot`, instead of 256 colours. A tile travels as three planes, red,
  green and blue, with the same tricks as before (PackBits, XOR with the old tile,
  scrolls, up to 16 colours as indices, deflate), so a desktop costs little more.
  The remote desktop chooses in the status bar or the ⋯ menu: *Automatic* sends
  parts with many colours as RGB332 while someone works over a slow line and makes
  them exact once the screen is still (the chip shows how far), *Always exact*, or
  *Economical* with 256 colours. Without 2 MB to spare for it the Amiga sends 256
  colours, and the chip says so.
- Windows dragged in the remote desktop: an outline follows the mouse, and the
  window moves or changes size on the Amiga once, when the button comes up. Over a
  slow line a window no longer crawls across the screen picture by picture. Esc lets
  go without moving it; a click on a title bar stays a click.
- `amiga_window` moves or resizes a window in one step, by its id or title.
- A moved Amiga is found by its key: amigentd answers on its UDP port only a
  question made with its key, and proves in its answer that it holds it
  (HMAC-SHA-256). The key never leaves the PC and other computers get no answer.
  The search used to send the key to every amigentd on the network that asked
  for one; for an amigentd from 1.8.0 on it no longer does. *Manage Amigas… →
  Search the network* asks for every saved Amiga at once.
- amigentd speaks protocol 7: HANDS (58), status `3` for "not your turn", and
  `h` = 1 on input from a person; FRAME arg bits 32 and 64 with format 3, UITREE
  arg 6 with window limits and system gadgets, WINDOW_BOX (59), and the UDP
  question. Older PCs and older amigentds keep working together as before.
- `bin/amigentd.080`, the build for a Vampire's 68080, is current again; it had stayed
  at 1.4.0. A release is now refused when any prebuilt Amiga program is not built from
  the current source (`src/native/amiga/BUILT.txt`, `scripts/binaries_current.py`).
- The live picture rounds each colour to the nearest of its 256-colour levels instead of
  cutting the low bits off, which gave graphics card screens a green-yellow cast and
  black shadows. Thanks to Grassinix for the report. (#84)
- `amiga_arexx` writes each script under a name of its own, and a job starts only once
  its files are written, so on a shared Amiga neither runs another agent's script.
- `amigent-monitor` is built from its current source again.
- A screen connection no longer sends an empty FRAME to find out about planar
  pictures on protocol 4 and newer, and amigentd does not wake the ZZ9000's
  encoder for an empty region; on an A4000 with a ZZ9000 that probe reset the
  Amiga. Thanks to midwan. (#83)
- amigentd checks pointers before it follows them: a Shell's CLI and command name, a
  seglist array, a window without a title (it used to read address 0), and library id
  strings, now shown only from RAM or from the Kickstart ROM range up to 16 MB. When the
  68k build runs on AmigaOS 4 it skips the flight recorder's stack scan and treats the ROM
  range and the low page as absent: that avoids the two Grim Reapers seen there (flight
  recorder, LOADED). Under OS4's 68k emulation TypeOfMem() cannot tell mapped memory from
  unmapped, so pointers can't be fully checked there and other crashes remain possible.
  Thanks to kaffeine1. (#86)
- AmigaOS 4 gets a native PowerPC amigentd, `amigentd.os4`: it asks the MMU before it
  follows a pointer, and needs about a third of the CPU time the 68k build needs under
  emulation for continuous screen pictures. `amigent-setup`, its update and Amigent-Update on the
  Amiga pick it on AmigaOS 4 and never replace an installed one with a 68k build. Screen
  text, the debug log, tracepoints and buttons through the port's pins are not in this
  build yet. Built with `src/native/amiga/Makefile.os4` against the AmiSSL 5 SDK headers: built
  against AmiSSL 6's, TLS crashed as soon as it loaded the certificate, and the build now
  stops instead; the release check also looks into the program for where it calls AmiSSL.
  Thanks to kaffeine1. (#87)
- `amigent-setup --serve` offers `amigentd.os4` too.
- On AmigaOS 4 `amiga_job` with several lines returns their output again; it was lost,
  because a redirection of Execute does not hold for the lines of its script there. For a
  lone `Execute script` the answer says that its output is missing.
- A way to support the author by PayPal: *Donate…* in the remote desktop's ⋯ menu, a
  line in *About Amigent*, the README, the Amiga help and the project pages. Amigent
  itself never asks for it and sends nothing there.
- Fixed: *About Amigent*, *Type text*, *Restart Amiga*, *Capture device*, *Problem
  report* and *Files in a backup* opened without being visible in the remote desktop
  (since 1.7.0); the dialog before them in the page was not closed.
- Fixed: the remote desktop's *Connection* tab shows its protocol, and the menu shows
  the chosen picture colours in words from the start.

## 1.7.0 (2026-12-06)

- Flight recorder: amigentd keeps a ring of snapshots (load per task with priorities,
  tasks that got no time, free memory, front screen and window, the last request, open
  devices, hung file systems), sampled cheaply and finer after something odd. A copy goes
  to `T:amigent-flight` every few minutes (`FLIGHTFILE`, `FLIGHTSAVE`, `FLIGHT` change
  it); amigentd reads it back when it starts. `amiga_flight` tells the last minutes in
  plain words; `amiga_status` keeps a copy on the PC now and then, shown when the Amiga
  restarted or does not answer. (#69)
- File commands (READ, WRITE, DIR, STAT, TREE, CHECKSUM, DELETE, RENAME, MAKEDIR,
  VOLUMES) get a time limit for each DOS call, 20 seconds (`FILEWAIT`). A file system that
  does not answer leaves the work to a helper, and the command answers `timeout`; later
  calls on that volume fail at once until it answers. A fifth channel is kept for
  commands that only look, so the Amiga can always be asked what is wrong. `amiga_stuck`
  names the file system, since when, who waits and for what, a requester on the screen,
  and what can be done; `amiga_status` says in one line when something hangs. (#70)
- `amiga_loaded('programs')` lists programs started from Workbench too, with their hunks,
  found through the start message Workbench gives them; each program says how it was
  started, from which volume, and since when amigentd sees it.
  `amiga_memory(task=…, hunk=…)` and `amiga_where` work for them, and two programs of
  one name stay apart. (#82)
- *Your Amigas* is a live dashboard: each card has a small picture of the screen (only
  what changed, at a pace the line carries), uptime, CPU load, free memory, the fullest
  disk, the Pi's temperature on Emu68, and the AI agent's last action there. An Amiga that
  restarted, runs low, has a full disk, kept a guru or stopped answering stands out with the
  reason. Only cards on screen are asked closely; the others get a SYSINFO every few
  minutes, and an Amiga in use is asked less. A command, a file, an amigentd update or a
  restart (asked first) runs on the selected Amigas, each with its own result. Cards open in
  place, in a new tab or beside each other; filters, groups, an order of your own, and the
  keyboard work throughout. (#72)
- Notices: the remote desktop shows the system's own notification when a job, a long copy
  or an update ends, an Amiga restarts, a disk runs full or a guru turns up, once the user
  allowed it in the browser. Kinds, a quiet time and sound are set per Amiga.
  `amiga_notify` lets the AI agent tell the user something, at most 3 times a minute and
  30 times an hour. With amigentd 1.7.0, and only when turned on, amigentd shows them in a
  small window of its own on the Workbench screen (NOTICE, opcode 57, `notice=1` in
  SYSINFO), which never takes the focus and waits while a game has the screen. (#78)
- `amiga_screenshot_color` refuses an empty, negative or impossibly large region with a
  clear message. A width or height of 0 ended in an internal error.
- `amiga_job` sees a redirection anywhere on the line, as the Shell does, and leaves it
  alone. `cmd ARG >file` got a second one, so the file was never written. `*>` still only
  takes the error output. (#59)
- A job of several lines (`amiga_job`, the installation backup, `amiga_arexx_sample`) came
  back empty on an Amiga without PIPE: (OS 3.1): Execute hands its lines to the Shell and
  returns, so its redirection ended before they ran. There each line now appends to the
  job's output itself.
- `amiga_tree` reports entries it could not read again: amigentd wrote their `ERR` mark
  with a space where the PC expects a tab.
- `amiga_click(window=…)` clicks only if that window is in front at the place.
  `amiga_ui_click` wants a window with a gadget number, which every window has. (#60)
- `amiga_windows` lists the windows without their gadgets, with the program's task from
  amigentd 1.7.0 on; `amiga_window_close` closes one by id and refuses one that is gone,
  covered or has another title by now. (#61)
- `amiga_replace_file` replaces one file: backup, copy, CRC-32 check, and the old file
  back if that fails. (#62)
- `amiga_arexx_sample` sends an ARexx command every few seconds on the Amiga itself and
  brings all results back at once, with the CPU load if wanted. (#63)
- `amiga_find(address)` keeps an address only when this Amiga answers there and proves it
  with its certificate or key; anything else leaves the saved address alone. (#81)
- `amigent-setup --update` tries the new amigentd before it stops the old one: the upload
  is compared, the program tests itself and answers once on a port of its own, with the
  Amiga's start arguments, key and TLS. After the restart the PC confirms the new one by
  checksum; without that the old one comes back by itself. A copy of the previous amigentd
  stays on the PC. (#55, reinauer)
- The keys move into the system's own store: DPAPI on Windows, the login keychain on
  macOS, the Secret Service on Linux when `secret-tool` is there; WSL and other systems
  keep the file. Existing keys move once, each read back first. `amigent-setup --keys`
  shows where they are and moves them back into files; `--export-keys` and
  `--import-keys` carry them to a second PC, encrypted with a pass phrase. (#76)
- `amiga_report` and *Problem report…* in the remote desktop make one file for a bug
  report: versions, the connection, the last calls with their errors and times, the
  Amiga's system data and, if wanted, a screenshot. A preview comes first; names,
  addresses and PC folders become placeholders unless chosen, and keys, tokens and
  passwords are never in it. Nothing is sent anywhere. Failed calls now keep their
  error text in the journal. (#77)

- Disk images on the PC: `amiga_image_list` and `amiga_image_get` read hard disk
  images with an RDB, single partitions and floppies, OFS and FFS (also international
  and with directory caches), read only: list, search, take files out with date,
  protection and comment. A manifest next to the image is used when there is one.
  `amiga_image_compare` shows what differs on the Amiga now, `amiga_image_diff` between
  two images. PFS3 is read too, and Amiga disks inside the MBR of a PiStorm SD card
  image. SFS and long file names are named, not read yet. (#67)
- The remote desktop browses a backup image: More, Files in a backup. It lists and
  searches a partition, saves a file to the PC, and brings one back to the Amiga the
  way `amiga_replace_file` does, with the present file kept in a backup folder. (#67)
- `amiga_twin` makes a WinUAE configuration from what Amigent knows about an Amiga and
  runs it on a working copy of its disk image, with stop, diff (files, startup scripts,
  assigns, what got loaded), reset and discard. `boot` measures the time until the
  copy's own amigentd answers. The Kickstart is a file the user names or one read from
  their own Amiga in a separate step. What a twin cannot be is said with it. (#68)
- `scripts/make_release.py` packs the release archive on the PC, in Python: `-lh5-`, level 1
  headers as the Amiga's LhA writes them, protection bits, file comments and one date for
  every file, so the same files give the same bytes. It unpacks the archive again and compares
  every file, and writes a manifest with sizes and checksums and the release notes from this
  changelog. `--on-amiga HOST` lets the Amiga's LhA test and unpack it as a last check. (#74)
- `scripts/aminet_check.py` checks a release for Aminet before the upload: readme fields,
  line lengths and Latin-1, the archive's contents, dates and versions, leftovers of earlier
  releases, and whether the version is newer than the one on Aminet. An error stops the upload;
  `--upload` asks on the terminal first. (#79)

- `amiga_benchmark` measures the Amiga with the new helper amigent-bench: CPU and FPU
  loops, Chip and Fast RAM read, write and copy, a file on disk (raw reads only where
  amigentd allows them), blits, screen copies, graphics card transfers, and the network to the PC both ways,
  packed and unpacked, with the round trip of a command. Raw reads past 4 GB use
  NSCMD_TD_READ64 or TD_READ64 where the device has them. Each part
  calibrates itself and repeats, with its spread. It refuses on a busy Amiga and warns
  when caches are off or the screen mode takes Chip RAM time. Runs are kept per machine
  with the date, configuration and installations since; a drop after a change is named,
  machines and a reference list are put side by side, and the limit is said in words. (#71)
- `amiga_disks` maps every disk: partitions as mounted and as the RDB or an MBR stores
  them, so unmounted and damaged ones show up; file system, block size, boot priority,
  buffers, Mask and MaxTransfer; overlaps, gaps, partitions past 4 GB and mismatched
  geometry in words. amigentd 1.7.0 reads disks only when started with `ALLOWDISKS`, and
  never with `AMIGENT_READ_ONLY`. (#64)
- `amiga_disk_image` copies a whole disk or a partition of the running Amiga into an image
  file WinUAE opens, with a JSON manifest: packed, every piece checked against the Amiga's
  checksums, free OFS/FFS blocks left out, changed groups read again with a verdict on
  consistency, resumable after a broken link or restart, at low priority. (#65)
- Disk backups only fetch what changed: amigentd checksums 64 KB groups on the Amiga, and a
  store on the PC keeps each group once. `amiga_disk_history` lists backups, compares two,
  checks one, writes one out as an image, and prunes by count or age. Comparing two backups
  also lists the files that are new, changed or gone. (#66)
- `amiga_put(preview=True)` shows what a copy would do and changes nothing: new, changed,
  unchanged and newer-on-the-Amiga files, the time the line takes, names the Amiga cannot
  take, what gets overwritten and whether an open installation copies it aside, room
  needed and free, protected files and files a program holds. `amiga_put(plan=token)`
  carries out exactly that plan, `leave_out` takes files out, and a change in between
  stops it with the new plan. The remote desktop's send dialog shows the plan first and
  lets single files be left out. Long names are checked against the target's real file
  system when amigentd 1.7.0 runs with ALLOWDISKS; otherwise names over 30 characters
  get a warning. (#75)
- Speed limits for copies in both directions: KB/s or a share of the measured line, per
  call (`speed`), per Amiga (`"speed"` in amigas.json) or with `AMIGENT_SPEED`. The PC
  paces the wire after packing; the Amiga does no extra work. On slow lines the agent's
  big copies are polite: they give way while the screen is in use or the remote
  desktop's answers get slow, and take the whole line otherwise. The remote desktop
  shows running copies with their speed, a limit to choose and a pause button; its own
  uploads and downloads are paced too. (#80)
- The remote desktop shows the disk map under About, This Amiga: a bar per disk with its
  partitions and the findings, in all its languages. (#64)
- `amigent-setup --allow-disks` turns disk reads on for an Amiga after asking at the
  keyboard; `--no-disks` turns them off. (#64)
- Transfers on a failing disk are tested: amigentd's file commands run on the PC against
  a disk that fails at every step (full, refused, in use, recreated, the line gone, a
  second writer), with a fuzzer; `scripts/fault_coverage.py` prints what was covered.
  Fixed on the way (#73):
  - amigentd: a WRITE whose rename was refused after the old file was deleted lost both
    files. The new content now goes under the name another way, or stays in the
    temporary file, which the error names.
  - amigentd: writing into a file in use takes the room first, so a full disk no longer
    leaves it half old, half new; two WRITEs to such a file no longer mix.
  - amigentd: an append whose seek to the end failed wrote over the start of the file.
  - amigentd: a WRITE whose DOS call timed out (FILEWAIT) while the old file made way
    names the temporary file with the whole new content in its timeout reply.
  - `amiga_get` keeps the old local file when this PC's disk fills up.
  - The remote desktop's upload goes to `amigent-ID.part` next to the file and takes
    the name only when its checksum is right; a broken upload leaves the old file.
  - `python -m amigent.transfer` resumes only from its own start: another, shorter file
    under the name made every run end with "damaged".

## 1.6.0 (2026-11-29)

- Amigent says which video output the picture is on. With a graphics card, a
  chipset screen in front moves the picture to the Amiga's own output (on a
  PiStorm the RGB port, not HDMI): `amiga_screenshot`, `amiga_screens` and
  `amiga_status` say so with the screen mode, and the remote desktop shows a
  note while it lasts. amigentd 1.6.0 adds each screen's mode ID and name to
  SCREENS (arg `1`); an older one leaves them out. (#1)
- A program without the OS, such as a WHDLoad install, is no longer taken for a
  crash. Started by the agent, it leaves a note: a lost connection says what
  runs and which key quits it, `amiga_restart` and `amiga_power` ask first
  (`force=True` goes ahead), and the remote desktop shows it instead of
  "not answering". (#2)
- An optional USB HDMI capture device for the Amiga's own video output, read
  with ffmpeg: the remote desktop switches to it for programs without the OS
  and chipset screens, and `amiga_screenshot` and `amiga_wait_change` fall back
  to it. `amiga_capture` lists and sets the device. (#3)
- `Amigent.app` on macOS asks for the camera, which a capture device counts as, and
  carries the number of this release.
- Remote desktop: the capture dialog has Search again for a device plugged in
  while it is open, its menu items moved to the Amiga section, and the capture
  and no-OS texts no longer speak of amigentd.
- Programs without the OS started by the agent run at priority 0, not at
  amigentd's -5, where a WHDLoad splash could look hung. A short break in the
  connection while such a program loads no longer clears its note, and the
  remote desktop shows "Without its OS" with an amber dot instead of offline.
- Capture device: ⋯ → *Capture picture in a corner* shows it small next to the
  live picture, for setups where both outputs carry something. Chipset screens
  say that sprites and copper colour changes are missing from amigentd's picture. (#1, #3)
- `amiga_screenshot`, `amiga_wait_change` and `amiga_screen_diff` take `window=` for one
  window, with coordinates counted from its corner; `amiga_screenshot` also makes JPEG
  (`jpeg_quality`), `amiga_wait_change` also waits for a checksum or for stillness, and
  `amiga_screen_diff(action="checksum")` gives one. On the front screen they go through
  the tile cache. (#56, reinauer)
- `amiga_wait_file` waits until a file is there, gone or complete (CRC-32), and
  `amiga_wait_up` until the Amiga answers again. (#57, reinauer)
- `amiga_pointer` says where the mouse pointer is, read-only too, and
  `amiga_list(protection=True)` shows each entry's protection flags. amigentd 1.6.0
  adds the pointer to SYSINFO. (#53, reinauer)
- Apollo builds hear an AHI program with `amiga_listen` and the remote desktop's Hear
  button (AUDIO, opcode 49), only where ApolloOS or a 68080 is, and only from a
  source build: no Apollo executable is in the packages. (#50, #58, AmanitaHouse)
- amigentd copies the task lists with interrupts off before it reads them. An
  interrupt could move a task meanwhile, so `amiga_tasks`, `amiga_task`,
  `amiga_loaded` and `amiga_trace` sometimes missed a running program, most on a
  slow Amiga.
- `AMIGENT_REQUIRE_TLS=1`: TLS with the pinned certificate or no connection.
  No plain dial, no `amigactld` fallback, no network sweep for a moved Amiga,
  no key on a plain line, and no plain hello read to explain a refused TLS
  port; `amiga_restart` waits on the TLS port, with time for a slow handshake,
  and `amiga_machines` and the overview check reachability there.
- `AMIGENT_READ_ONLY=1`: `amigent-server` lists and runs only `amiga_list`,
  `amiga_pointer`, `amiga_screen_text`, `amiga_tasks`, `amiga_loaded`, `amiga_notes`
  and `amiga_installs`, on every saved Amiga, refuses every other name, and will
  not start with anything else registered. Its channel sends only the commands
  those tools need; `amiga_tasks` leaves out the PowerPC section, which runs
  commands. There is no update check either, and the server's instructions to
  the AI name only those seven tools.
  `amiga_list` lists one directory at a time there. With mcp 1.7 or later
  these seven tools carry the MCP hint `readOnlyHint`; the default server gives
  no hints, as before.
- `amiga_job` puts its output redirection right after the command word, where
  AmigaDOS takes it. At the end of the line it reached the program as one more
  argument, so a job with its own `>file` failed with "bad number" or "wrong
  number of arguments"; such a job now keeps its own file.

## 1.5.0 (2026-11-23)

### Updates

- Amigent notices a new release by itself: at most once a day it asks PyPI
  which versions there are, in the background and with a short timeout, so an
  offline PC notices nothing. It sends nothing else.
- The AI agent hears of a new version once per session, in `amiga_status`.
  `amiga_update()` tells what is new and what an update would do;
  `amiga_update(apply=True)`, once the user agrees, runs `pipx upgrade amigent`
  and then `amigent-setup --update` for every saved Amiga, each in a process of
  its own, and says what to restart. A pip installation works the same way; a
  source checkout is told to `git pull`.
- The remote desktop shows a slim banner with the new version, *Update now*,
  *Later* and *Skip this version*; after *Later* the offer waits in the ⋯ menu
  and in *About*, with a few lines of what is new. *Update now* closes it,
  updates the PC and the Amigas, renews the Start menu entry or the app on the
  Mac, and opens the remote desktop again, which then says how it went.
- `python -m amigent.update check|on|off|apply`; `AMIGENT_NO_UPDATE_CHECK=1`
  switches the check off
  ([#15](https://github.com/akustikrausch/amigent/issues/15)).

### Remote desktop

- A new layout. The Amiga menu at the left of the toolbar shows the machine,
  its state, OS and CPU, and switches between saved Amigas, the overview, a
  one-off address and the manager; the overview has the same menu. The screen
  list sits in the middle; rarer actions moved into a ⋯ menu.
- The keyboard panel has tabs: Keys (now with cursor keys), Programs (menu
  shortcuts with their keys, clipboard), Mouse & games and Shell. The modifier
  keys also apply to the panel's own keys. In a narrow window the panel becomes
  a sheet at the bottom.
- *Game mode* captures the mouse and sends keys by position in one switch; a
  note over the picture says so, and Esc leaves it.
- *About* has tabs for Amigent, this Amiga, the connection (port, TLS,
  protocol, link speed, ping, amigentd version) and the keyboard shortcuts. The
  status bar is labelled and opens the connection details.
- *About* also names the connected daemon: which build the file it started
  from is, its target CPU, the protocol and what it can do, apart from the
  Amiga's own OS and CPU. The file is recognised by size and CRC on the Amiga,
  so nothing is sent over the link (#51).
- A dark appearance, following the system or chosen in the ⋯ menu.
- Questions such as replacing a file or restarting from the overview are
  dialogs in the page's style. *Get file* selects a file first, then gets it.
- Every text in the pages is translatable; the machine manager and the
  overview use the same language as the remote desktop.

### Repair

- `amigent-setup --update` renews `amigent-repair` and its helper scripts in
  the Amigent folder. They used to stay as the first installation left them,
  so a repair after a system update could run a script from many versions ago.
- `amigent-setup --update --spare FOLDER` keeps a second Amigent folder on
  another disk: the scripts (repairing from that folder), this amigentd, the
  key, the certificate and the repair modules. The Amiga remembers it, and
  every later update renews it too.

### Several Amigas

- Saved Amigas now keep credentials, settings and history under a stable ID.
  Migration keeps the original files. After a downgrade, older versions see
  the pre-migration history. Later writes remain under the machine ID.
- One MCP server drives every saved Amiga; each tool takes `machine` (a saved
  name or ID). Without it a tool uses `AMIGENT_HOST`, then the saved default,
  then the only saved Amiga. With several saved and none of these, the tool
  refuses and says to name one; `amigent-fleet --default NAME` or *Set default*
  in **Manage Amigas…** sets the default. (#12, #13)
- `AMIGENT_POWER_CMD` and `AMIGENT_GDB` belong to the Amiga named by
  `AMIGENT_HOST`. With several saved and no `AMIGENT_HOST`, `amiga_power`
  refuses, even for the default, and `amiga_restart` no longer cycles the
  power; put the power command into an MCP entry with `AMIGENT_HOST`, and the
  debugger address into the Amiga's `"gdb"` in `amigas.json`. (#40)
- `amigent-viewer` without an address opens **Your Amigas** unless exactly one
  Amiga is saved, also when none is (it used to stop with a message). Give a
  name to open one directly. (#40)
- Addresses an Amiga had earlier no longer find it; only its name, ID, current
  address or an earlier name do. A tool call with an unknown name or address
  is refused; an address given to `amigent-viewer` opens a one-off connection
  that is not searched for when the Amiga moves. Use the name in
  `AMIGENT_HOST` and in shortcuts. (#40)
- `amigas.json` is checked strictly. A damaged file is reported with its path
  and what is wrong, and tools refuse until it is mended, instead of acting as
  if no Amiga were saved. (#40)
- Key and certificate are read from `key-<id>` and `tls-<id>.pem` in
  `~/.config/amigent/`. The files named after the name or address, the common
  `key`, and `amigas.pre-id.json` (the registry before the IDs) stay where they
  were. The common `key` now only serves an address that is not saved; on
  migration it is copied to the Amiga only when just one was saved. (#40)
- `amiga_follow` copies into `follow/<id>/` in `~/.config/amigent/` by default,
  one folder per Amiga, instead of `follow/` itself. (#40)

### Classic PiStorm

- `amiga_pistorm` manages the original PiStorm emulator under Linux on the
  Raspberry Pi over SSH, with your own key and the system's `ssh`; Amigent
  stores no passwords. It shows how the emulator is started (systemd unit or
  by hand) and which `.cfg` it reads, shows and changes that file with a copy
  on the Pi and a one-call undo, restarts the emulator, reads its log, and
  tells the Pi's temperature and under-voltage state. Read-only unless
  `confirm=True`. `amigent-fleet --pi NAME ADDRESS` keeps the Pi with the
  Amiga's entry
  ([#25](https://github.com/akustikrausch/amigent/issues/25)).

### Installing and updating

- `amigent-setup` picks the amigentd build from a catalogue: the 68000 build
  where the 68020 one is missing, and it tells why when C:CPU gives no answer.
  `--update` never replaces a newer amigentd or a build of its own; with the
  same version the build date decides, and `--force` replaces it anyway. (#38)
- ApolloOS is told from AmigaOS on the same Vampire (exec 51 and the 68080
  bit), for an Apollo build of amigentd once there is one; until then nothing
  changes there. ApolloOS and AROS are no longer called AmigaOS 4. (#31)
- `amiga_install_begin` no longer copies the whole system by default. It
  records the system folders (name, size, date) and copies the named
  folders, S:Startup-Sequence, S:User-Startup, the files given in `touch`,
  and what `amiga_aminet_install` or `amiga_put` overwrite while the
  installation is open; `full=True` copies everything as before. First comes
  an estimate (files, bytes, time) and a check of the free space, and above a
  limit it asks for `confirm=True`. The copying runs as a job that
  `amiga_break` can stop, and a backup without its completion marker is never
  used. `amiga_install_end` and `amiga_install_undo` name the system files
  that changed without a copy. Older records still undo. (#39)

### Security

- With `TLSONLY`, amigentd now turns away plain connections from other
  computers even when its TLS port did not open, instead of falling back to
  plain. A broken AmiSSL or certificate therefore locks remote PCs out until it
  is mended at the Amiga; Amigent says which of the two it is and how to
  recover. (#27)

### Emu68

- `amiga_emu68` tells what runs on the Raspberry Pi of a PiStorm or another
  Emu68 board: Emu68's version and variant, the Pi's model and memory, the
  boot options from `cmdline.txt`, temperature, ARM clock and core voltage,
  whether the Pi reported under-voltage or throttling since power on, and the
  JIT cache and counters. It names PiStormBoot and Emu68PWM when they are there.
  `amiga_status` mentions under-voltage and throttling by itself, and
  `amiga_cpu` adds the real MIPS and JIT cache misses. Read only; on an Amiga
  without Emu68 it says so and touches nothing
  ([#16](https://github.com/akustikrausch/amigent/issues/16)).
- `amiga_emu68_jit` shows and changes the JIT settings Emu68 documents as
  changeable at run time (chip and DBF slowdown, blitter wait, CCR scan depth,
  instruction depth, inlining, loop count, soft flush), with no restart and
  nothing written to the SD card. `restore=True` puts back the values from
  before the first change, which the PC keeps. `program=` runs a program with
  settings and the Amiga puts the old ones back when it ends; `remember=True`
  keeps them as a note for the next start
  ([#17](https://github.com/akustikrausch/amigent/issues/17)).
- amigentd 1.5.0: new command EMU68 (48), `emu68` in SYSINFO, and
  `amigentd EMU68JIT reg:value:mask,...` for job scripts. See
  [docs/EMU68.md](docs/EMU68.md).

### FPU

- Amigent tells the FPU from exec's AttnFlags instead of the text of `C:CPU`:
  68881, 68882, the FPU of a 68040, 68060 or 68080, or none (such as a
  68EC020 or 68LC040). On a 68040/060 it also checks that
  `68040.library` or `68060.library` is loaded. Emu68 on a PiStorm, known by
  its `devicetree.resource`, runs every FPU instruction itself and needs no
  such library; started with `nofpu` it has no FPU. `amiga_status`, the inventory
  and the remote desktop's About show it, such as "68040 with FPU
  (68040.library loaded)" or "68LC040, no FPU".
- A line-F guru or Software Failure says whether the Amiga has no FPU (the
  program needs one) or has one without its support library. The FPU
  exceptions of the 68040/060 have names too.
- `amiga_build(fpu="auto")` builds FPU code for the FPU the Amiga has (vbcc
  `-fpu=68881` with `m881.lib`, or `-fpu=68040` with `m040.lib`) and is
  refused on an Amiga without one. The default stays without FPU code.
- `amiga_run` looks for FPU instructions in a program's code before starting
  it on an Amiga without an FPU, and does not start one that has them
  (`check_fpu=False` runs it anyway); on a 68040/060 without its library it
  warns. The check is a heuristic.
  ([#42](https://github.com/akustikrausch/amigent/issues/42))

### Emu68 on the SD card

- `amiga_emu68_card` reads Emu68's boot partition: the kernel with its Emu68
  version and board variant, the Kickstart file (size, header, checksum), FPGA
  files named in `config.txt` (shown, never written), every `cmdline.txt`
  option explained, overlays, free space and problems such as a file
  `config.txt` names that is missing; `check=True` reads every file once and
  measures the speed. It says what `sd.unit0=rw` means.
- `amiga_emu68_option` sets, changes or removes one option in `cmdline.txt`,
  only an option Emu68 knows with a valid value (`force=True` for an unknown
  one); `amiga_emu68_kickstart` boots another Kickstart after checking it, and
  the old ROM stays on the card; `amiga_emu68_undo` takes a change back
  ([#18](https://github.com/akustikrausch/amigent/issues/18)).
- `amiga_emu68_update` updates Emu68 from a release zip on the PC: it checks
  the version, the board variant and whether VideoCore.card fits (Emu68 1.1
  needs 1.5), backs up the whole boot partition on the card, with a README on
  how to go back, and on the PC, with checksums; it writes the new files next
  to the old ones and swaps them in only once all are verified, and confirms
  after the restart that the new Emu68 runs. If it does not start, the rescue
  is the card in a PC: `python -m amigent.emu68card restore <backup> <card>`
  on Windows, macOS or Linux
  ([#19](https://github.com/akustikrausch/amigent/issues/19)).
- A `config.txt` with one kernel per board, as AmiKit ships it (`[gpio24=0]`
  for PiStorm32-lite, `[gpio24=1]` for the CPLD PiStorm), is read and changed:
  the update replaces only the kernel for the board of the release, a new
  Kickstart goes into every `initramfs` line, and comment lines stay.
- Every writing call is a dry run until `confirm=True`, writes only on a card
  where the user created `amigent-write-ok.txt`, refuses when the backup
  fails, reads back what it wrote, and touches only the files its plan names.
  A second SD card with a copy of the system is the place for a first try.

### PowerPC boards

- `amiga_ppc` reads a CyberStorm PPC or Blizzard PPC: the card from
  expansion.library, the 68k CPU beside it, the kernel in memory (WarpOS or
  PowerUP, with versions, ppclibemu and `powerpc.library` V7 told apart), the
  flash ROM's version, 68040/68060.library, PPC patches at boot, and
  combinations known not to work. With WarpOS running, the PowerPC and its
  clock from WarpOS's `showinfo`. Read only: nothing is loaded that was not
  active. ([#23](https://github.com/akustikrausch/amigent/issues/23))
- A WarpOS or PowerUP crash window is read by `amiga_software_failure`,
  `amiga_ppc("crash")` and `amiga_run`: the exception in words, the task,
  SRR0 and LR named like a 68k crash address; `dismiss` closes the window.
  ([#23](https://github.com/akustikrausch/amigent/issues/23))
- `amiga_build(target="warpos")` builds a PowerPC program with vbcc's WarpOS
  target; `amiga_tasks` lists the PowerPC tasks with their load (WarpOS's
  `stat`); `amiga_run` warns when a WarpOS program meets an Amiga without
  WarpOS. ([#24](https://github.com/akustikrausch/amigent/issues/24))

### Building

- A GitHub workflow builds amigentd, amigent-status and amigent-monitor with
  GCC 16 whenever `amiga/` changes. (#26)

### Fixes

- A viewer that takes over from another one keeps the screen picture instead
  of starting from black. (#29)
- On ApolloOS, `amiga_status` takes the system from amigentd's own report when
  the version text alone looks like AmigaOS 4, so the FPU is described again.
  (#49, thanks to AmanitaHouse)
- `amigent-setup --update` leaves the amigentd on an ApolloOS machine in place
  when the package has no Apollo build; `--force` replaces it all the same.
- Jobs no longer pipe through amigentd's FOLLOW helper when the path amigentd
  reports for itself does not exist; they run as before 1.4.0 then.
- A screen pause of 120 s is reported as 120 s, not 121. (#32)
- `amigent-doctor --help` exits with 0. (#34)
- The remote desktop no longer sends the reset chord to Kickstart 1.3 and
  older, which cannot reset that way and kept the keys down. (#28)
- Auto packing waits for a real measurement of the line on a fast CPU instead
  of a guess that never ended. (#30)
- An amigentd that does not report free Chip RAM shows it as unknown, not as
  0 bytes. (#33)
- When the remote desktop cannot reach the Amiga it gives one of a few fixed
  reasons in the page's language, including a TLS certificate that does not
  match; the full text goes to the terminal only. (#36)
- Auto packing never has a 68000 or 68010 deflate its screens or replies, not
  even as a try now and then: there it cost more time than it saved bytes. A
  packing level chosen by hand still applies. (#43)
- amigentd turns screens into tiles faster: RGB888 to RGB332 through lookup
  tables, a tighter PackBits and colour index pass, and no try of a method
  that cannot beat the best one so far. The tiles on the wire stay the same.
  (#43)
- amigentd's tile buffers were 14 bytes short for PackBits of noise in a full
  64×64 chunky or 8-plane tile; the last bytes ran past them. (#43)
- `amiga_screen_text` reads `amigent-monitor` again, and other programs that
  draw text into a bitmap of their own and copy it to their window against
  flicker. The monitor's window is marked; `amiga_wait_text`,
  `amiga_click_text` and a search with `find` leave it out unless it is named,
  since its log repeats the agent's own calls. (#41)
- `amigent-monitor` runs on a 68000 again: 1.4.0 shipped a 68020 build, which
  stopped an A500 with an illegal instruction. On chipset Amigas, closing the
  monitor or resizing its window could also crash the Amiga a moment later,
  because the monitor freed its drawing buffer while the blitter was still
  clearing it. (#41)

### Tools and languages

- `amiga_hrtmon` loads the HRTmon debugger from Aminet for the user at the
  Amiga. The agent never enters it: that halts the system. (#37)
- `amiga_screenshot` says when the display shows something other than the
  front Intuition screen: a chipset screen on the chipset output next to a
  graphics card Workbench, the card's screen next to a chipset one, or a view
  a program loaded itself. `screen=` takes a screen from `amiga_screens` and
  reads it from its bitmap, in front or not, without moving it. Needs the new
  amigentd; older ones picture the front screen as before. (#44)
- `amiga_memory` reads a running program's memory by hunk:
  `ProTracker:hunk1+$120`, or `task=`, `hunk=` and `offset=`. The read stays
  inside the hunk. (#44)
- `amiga_wait_task` waits until a task or program runs, or until it has
  ended, for programs a script started with `Run`. (#45)
- `amiga_amigus_status` tells whether an AmiGUS card is there, whether
  amigus.library and the AHI driver are loaded, and who holds PCM, wavetable
  and codec. It reads amigus.library's records and reserves nothing. (#45)
- `amiga_audio_levels` reads an AmiGUS card's left and right output level for
  a few seconds, with the small program `amigent-levels` on the Amiga. (#45)
- `amiga_pi_network` tells, on a PiStorm with Emu68, which of the Pi's
  network drivers are there (`genet.device` for the Ethernet of a Pi 4 or
  CM4, `wifipi.device` for Wi-Fi; a missing one is named with where it comes
  from), the TCP/IP stack, Roadshow's interfaces and the link speed. With
  `confirm=True` it adds the Pi's Ethernet or Wi-Fi as a second Roadshow
  interface next to the existing one, on probation: a script on the Amiga
  takes it down again unless the PC reaches the Amiga through the new address
  in time, and a restart forgets it. Once reached, it is kept, the speed
  before and after is measured, and Amigent moves to the new address;
  `undo` takes it back. The Pi's boot partition is never touched. (#20)
- The Pi's serial debug output (Emu68) can be recorded on the PC through a
  USB serial adapter, with time stamps: `amiga_serial_log('start')` or
  `amigent-serial`, with the optional `amigent[serial]` (pyserial).
  `amiga_debug_log` includes it, also while the Amiga is frozen, and
  `amiga_status` gives the last lines when the Amiga does not answer.
  `amiga_serial_log('narrow', low=..., high=...)` limits Emu68's JIT debug
  output to an address range at run time. Without an adapter nothing
  changes. (#21)
- `amiga_graphics` tells the graphics board: Picasso96 or CyberGraphX, the
  card and chip driver with versions, the board's Zorro bus, and Warp3D and
  MiniGL. `amiga_screen_modes` lists the Picasso96 screen modes with the colour
  depths switched on, explains a missing mode, and switches single depths on or
  off with a copy first and undo in one call. On a Zorro II card the remote
  desktop asks for smaller pieces and looks less often. (#22)
- The remote desktop in Russian. (#35)
- Greek and Turkish for the remote desktop and the overview.

### Thanks

To reinauer, midwan and AmanitaHouse for the pull requests in this release.

## 1.4.0 (2026-11-18)

### After a crash

- `amiga_status` puts the guru in words: part of the system, kind of error,
  dead end or not, and the task or address (`last_alert_where`, protocol 6).
- The PC keeps the agent's last calls for each Amiga. After a restart or a
  guru, `amiga_status` lists the last ones before the Amiga went away and the
  programs that ran then but don't now.

### What runs, memory and code

- amigentd 1.4.0 speaks protocol 6: LOADED lists libraries, devices and
  resources with version, open count and base, the hunks of running programs
  and the resident modules; PEEK reads up to 64 KB of RAM exec manages or of
  the Kickstart ROM, never custom chips, CIAs or boards.
- `amiga_loaded` shows what is in memory, such as the AHI driver that really
  runs. `amiga_where` names an address: program, hunk and offset; library
  function through its jump table; resident module or ROM.
- `amiga_memory` reads memory as hex, text or 68k code; calls through a
  library base come with their names (`jsr -132(a6)` is `exec Forbid`), from
  tables of 76 libraries, devices and resources. Addresses can be given as
  `dos.library/Write`. Needs the capstone disassembler, now a dependency.

### Jobs

- `amiga_job` numbers its jobs, and several run at once. `amiga_jobs` lists
  them with their return codes, `amiga_job_output` reads what one printed so
  far, `amiga_break(job=n)` stops one. A return code other than 0 is said.
- With amigentd 1.4.0 a job's output is readable while it runs:
  `amigentd FOLLOW` copies it from a pipe into its file piece by piece.
- A job of several lines runs as a script of its own, so all of its output
  is caught, not only the last line's.
- Without `PIPE:` (a bare Workbench disk has no queue-handler) jobs run as
  before; a job whose output helper could not start still ends.

### Debugging programs

- `amiga_trace` sets tracepoints in a running program: when it gets to the
  address, amigentd keeps its registers and the top of its stack, puts the
  instruction back and the program runs on. A TRAP #15 with a trap handler of
  amigentd's own for that task; at most 8, each fires once, one per address.
  Tested on a 68040 (PiStorm) and a 68000.
- `amiga_tasks` lists every task with priority, state and the stack it uses
  now, warning near full; `amiga_task` changes a priority or sends Ctrl-C to F.
- `amiga_memory_write` patches RAM, refused unless amigentd runs with
  `ALLOWPOKE`.
- `amiga_debug_log` names the code at addresses in Enforcer, MuForce and
  CacheCop hits: program and hunk, or library function.
- `amiga_gurus` explains guru codes, the last one and those in MCP's
  S:GuruHistory, with MCP's own texts where it has them.
- `amiga_state` saves memory, open counts, tasks and ports and later says what
  changed: what a program left behind.
- `amiga_screen_diff` compares the screen with a saved picture: share of
  changed pixels, boxes of the changed areas, a picture of them.
- `amiga_create_project` writes a C program and a vbcc build script onto the
  Amiga, `amiga_build` compiles it there.
- `amiga_everywhere` (and `amigent-fleet --run`) runs one command on every
  known Amiga and compares the results.
- `amigent-doctor` checks protocol 6, the disassembler and an emulator's GDB
  server too.

### Hangs, stutter and requesters

Wishes from measuring window dragging on a real A1200:

- `amiga_loaded("programs", name)` lists every hunk of that program with its
  address and size; addresses take `prog hunk 4 +$10`, `prog:hunk4+0x10` and
  `prog hunk 4`.
- `amiga_task(name, stack=N)` says which signals a task waits for and has, and
  names up to N return addresses on its stack: only longwords right behind a
  JSR or BSR, read in one go.
- `amiga_locks` shows who holds the layer locks of a screen and its windows
  and who waits for them, looked at under Forbid only (LOCKS, protocol 6).
- `amiga_cpu` measures the CPU load per task on the Amiga itself, sampled at
  priority 30 with no network traffic meanwhile (CPU).
- `amiga_drag_measure` drags a window by its title bar at priority 21 and
  times every step: median, p95 and max per step, steps the window did not
  follow, how far it lagged (DRAG).
- amigent-monitor draws only when something changed, and nothing at all while
  amigentd measures; `amiga_quiet_monitor` keeps it still by hand (QUIET).
  Its drawing held its layer, and Intuition waited for it.
- `amiga_drag` says which window moved, or that none did and which one was
  frontmost at the start point.
- `amiga_ui_click` finds buttons whose label is drawn as text, such as those
  of system requesters, and clicks the text when no gadget carries it.
  `amiga_software_failure` reads a Software Failure requester, puts the guru
  in words and clicks Suspend or Entfernen, never Reboot.
- `amiga_memory` reads the vectors below $400, ExecBase at 4 among them, and
  `amiga_status` gives `execbase`.
- `amiga_start(..., unique=True)` starts nothing when the program runs
  already, and `amiga_tasks` marks programs that run twice.

### Remote desktop

- When the remote desktop cannot reach the Amiga, the page says why (a key
  that doesn't match, no answer at the address, ...) and where it connects
  to, and `amigent-viewer` prints each change in the terminal. Before, every
  failure looked like a hang
  ([#4](https://github.com/akustikrausch/amigent/issues/4)).
- Restart on an Amiga older than OS 3.0 without `C:Reboot`: the viewer
  flushes the disks and holds Ctrl and both Amiga keys; amigentd sees the
  three keys down within five seconds and calls ColdReboot(). Needs the 1.4.0
  amigentd. (#14)

### Emulators

- `amiga_emulator` talks to WinUAE's GDB server (WinUAE 6.1): status, pause,
  resume, registers with the PC named, memory read by the emulator even when
  the Amiga hangs, a postmortem, and saving or restoring the whole machine.
  Set `"gdb": "host:port"` in the Amiga's entry in `amigas.json`.
- With it set, `amiga_install_begin` saves the whole machine as well.
- `amiga_emulator` also starts WinUAE with a configuration and its GDB server
  (and quits only the one it started), puts a disk into DF0:, and shows the
  custom chips as the emulator keeps them: Paula's four channels with sample,
  length, rate and volume, the copper list decoded, sprites and DMA.

### README and help

- Set up in three steps at the top, and a diagram of how the parts fit.
- The Amiga archive has an AmigaGuide help, `Amigent.guide`, next to the
  ReadMe: installation, updating, tool types, ARexx, the monitor, what to
  check when it doesn't work.

### Building

- amigentd also builds with GCC (`m68k-amigaos-gcc -noixemul`), next to vbcc.
  The library calls amigentd declares itself (AmiSSL) and `cmp_longs()` have
  GCC versions; vbcc builds as before. See GUIDE.md, Building amigentd. (#7)

### Updating

- Replacing a running amigentd (Amigent-Update, `amigent-setup --update`)
  failed when the old one had served many connections: the TCP stack
  (AmiNetXDuo here) keeps the port taken for about a minute after it quits,
  while the new amigentd tried for 60 s and the script waited 15 s for it,
  then put the old one back. The new amigentd now tries for 90 s, the script
  waits 100 s and `amigent-setup --update` 180 s. (#8)

### Packing

- A packing mode set with `amiga_link` (or `set_mode`) did not stay when
  another amigent process ran for the same Amiga, such as a second session or
  the remote desktop: each one kept the mode it had read at its start and
  wrote it back into link.json with every line measurement, so `best` set
  earlier came back minutes after `auto` replaced it. Saving now keeps the
  mode link.json has, and a running process goes by it from its next save
  on, unless its mode came from `AMIGENT_COMPRESS` or amigas.json. (#10)
- Packing could switch itself on for good on a fast line. Screens counted as
  line samples, but a screen arrives as fast as the Amiga turns it into tiles
  (a whole one at about 235 KB/s on a 68060 with a ZZ9000, on a line of
  1.7 MB/s). Slow samples could pull the estimate below twice the Amiga's
  packing speed (this PC had it at 152 KB/s); from then on every reply came
  packed, and packed replies never measured the line again: downloads ran at
  0.58 MB/s and whole looks took 3.0 s. (#9)
- Screens no longer guess from the line: they measure. How fast a screen's
  tiles arrive is timed both ways, packed and not, and the faster way wins;
  the other gets one screen in thirty, in case things changed. A packed reply
  on the command channel, timed from its request, can raise the line estimate
  but never lower it. The same session as above recovered after its first
  download (1.75 MB/s) and after one packed look (2.2 s). (#9)
- The line estimate in link.json is written whole, also when the screen and
  command connections save it at once. (#9)

### ZZ9000

- amigentd reads a ZZ9000's screen through the card's own encoder instead of
  over the Zorro bus: the card compares the screen with what it told amigentd
  last and sends the changed tiles only. On a 68060 at 1280×720 a look at a
  screen where little changed went from 0.73 s to 55 ms, a whole picture from
  2.0 to 0.9 s. Needs zz9k.library 2 and ZZ9000 firmware 2.9.0 or newer (the
  console encoder, service 0x8200); without them, or on any other screen,
  nothing changes.
  SYSINFO says `zz9000=1` when the last look went through the card. Numbers in
  PERFORMANCE.md. (#6)

### Monitor

- amigent-monitor draws its updates into a bitmap of its own and copies only
  what changed into the window, so the side panel no longer flickers when it
  is redrawn. Without the memory for it, it draws directly as before. (#11)

### Fixes

- `amiga_break(job=n)` stops a job of several lines as a whole. Ctrl-C alone
  only ended the line that ran, and on a slow Amiga the job went on with the
  next one.
- `amiga_status` also recognizes a second kind of AI development bridge on the
  Amiga, by its message port, task, TCP port, files and S:User-Startup line,
  and says so before the first click, as for the others.
- For an emulator on this PC, the TCP check for other bridges is skipped:
  there the port belongs to the PC, and only the Amiga's own names count.
- amigentd gives the memory of its screen pictures back when nobody looks at
  the screen any more: when the screen link closes, breaks off or is dropped
  after 120 seconds of silence and no other client takes its place. Until now
  they stayed until amigentd quit: two copies of the bitplanes of a chipset
  screen, two bytes a pixel for a graphics card screen or the classic frame,
  and up to 325 KB for packing tiles. With all three in use, a 640x256
  Workbench in 4 colours held 767 KB in WinUAE's A1200. The next picture
  starts from scratch, as after a change of screen size: every tile is sent
  once and CLIENT answers 1. A client that takes over from another still gets
  only the changes. (#5)
- QUIT and Ctrl-C free the planar picture (the bitplanes of a chipset screen)
  as well; it was left behind. (#5)

### Thanks

To kaffeine1, midwan, reinauer and AmanitaHouse for the pull requests in this
release.

## 1.3.0 (2026-11-09)

### Text instead of pictures

- amigentd records what programs draw as text, window by window, and
  `amiga_screen_text` hands it to the AI agent with positions: Shell output,
  requester messages, lists, status lines. A few hundred bytes instead of a
  screenshot. Rows behind other windows are left out, and it says plainly
  when the text is not enough (buttons drawn as pictures, games, windows
  open before amigentd started), so the agent takes a picture of just that
  part. `amiga_screenshot(text=True)` gives both. The remote desktop stays
  a picture.
- amigent-monitor's own log lines are not part of the screen text, so
  waiting for or clicking on a text never finds the monitor's copy of it.
- `amiga_click_text` clicks on visible text, such as a button label that
  `amiga_ui_tree` can't name.
- Gadget labels that Intuition draws itself (an IntuiText in the gadget, as
  most programs without GadTools have) appear in the screen text at their
  place. GadTools button labels on OS 3.2 sit in a private image class and
  stay invisible to it: take a picture of that part.
- `amiga_drag` moves and sizes windows. It goes the way as mouse movement
  in small steps with the button held, as a hand on the mouse would; a jump
  of the pointer left drag bars and size gadgets where they were, and
  programs that follow the mouse themselves, such as ProTracker 4's window,
  ignored it. Before it presses the button it walks the way once with the
  button up and measures where the pointer really went, so the Amiga's
  mouse acceleration doesn't make it overshoot. On chipset screens the
  distance is converted to Intuition's mouse units (lores, superhires, no
  interlace). `relative=False` jumps as before.
- `amiga_mouse_relative` moves the mouse by a distance, says where the
  pointer is afterwards and with `exact=True` lands on the spot. UITREE's
  screen line carries the pointer position (`mousex`, `mousey`).
- `amiga_ui_tree(screen_id=...)` looks at a screen behind the front one
  without bringing it forward.
- `amiga_mouse_move` and the clicks put a point off the screen on its edge
  instead of failing, as a window partly outside the screen gives such points.
- `amiga_ui_click` with a window title that several windows share takes the
  frontmost one.
- `amiga_wait_window` and `amiga_wait_text` wait on the Amiga itself until a
  window opens or closes, or a text shows up or goes; the Amiga looks ten
  times a second and the line stays quiet.
- `amiga_screenshot(changed=True)` shows only the parts of the screen that
  changed since the last look, each with its place.
- `amiga_do` carries out several steps in one call (clicks, keys, typing,
  menus, waits, commands) and ends with one look: text, the changed parts or
  a screenshot. Saves a round trip per step.

### Watching the agent on the Amiga

- amigent-monitor opens a window on the Amiga that shows, line by line, what
  the agent is doing: each tool it calls and the commands, files, clicks and
  keys that reach amigentd, with the time. Beside it the link: data rates
  with the last minute as a graph, totals, how much the agent did, free
  memory. Dark green on RTG screens, the Workbench's own colours on a 4 or 8
  colour screen; it fits itself to a 640x256 Workbench and runs on OS 2.04
  and a 68000. The window never takes the input focus. NOTE (37) carries
  the tool names; it has no answer and costs no round trip.
- The amigent-monitor window can be sized; the log and the side panel
  follow the new size, and below 56 columns the side panel gives way to the
  log. WIDTH and HEIGHT set the size it opens with. The zoom gadget switches
  to a compact size in place, and the window never ends up partly off the
  screen.

### Another agent on the same Amiga

- `amiga_status` says when other remote control software for AI agents runs
  on the Amiga too, such as amimcp's amiagent, or is installed there; while
  one runs, the first click or key of a session carries a note that two
  agents would share one mouse and keyboard. Nothing is stopped or removed.
  amigentd's SYSINFO lists the public ports and tasks for it (`ports=`,
  `tasks=`).
- The viewer no longer says the Amiga is not answering while an agent works
  on it at the same time. Only one screen connection can exist, so each agent
  action pushes the viewer out for a moment; it now checks on the command
  line that the Amiga is there and comes back a second later.

### Faster on slow networks

- Replies, file transfers, command output and screen tiles travel packed
  (deflate) when the Amiga packs clearly faster than its network carries,
  such as a PiStorm or a 68080 behind a plipbox. amigentd measures its own
  speed once, the PC measures the line, and a slow CPU on a fast network
  stays unpacked. With a PiStorm accelerator behind a plipbox: command
  output 11 times as fast, writing 4.6 times, a whole 1920x1080 screen 2.4
  times. `amiga_link` shows the numbers and sets it by hand (auto, off, fast,
  best), as does `AMIGENT_COMPRESS` or `"compress"` in amigas.json.

### Installing and developing

- `amiga_install_begin`, `amiga_install_end` and `amiga_install_undo` make
  an installation undoable: the system folders (and the program's own) are
  recorded and copied aside on the Amiga, what came, changed and went is
  listed afterwards, and undo puts everything back. A repair module and a
  copy of the new files are written for the program store.
- `amiga_aminet_search`, `amiga_aminet_readme` and `amiga_aminet_install`
  fetch from Aminet on the PC; the archive travels packed and the Amiga's own
  LhA, UnLZX or UnZip unpacks it (the PC does it for .lha and .zip when the
  Amiga lacks the tool). Disk images (.adf, .adz) are read on the PC, OFS and
  FFS, and their files sent; .dms is refused with a hint.
- `amiga_debug_log` shows what went through exec's RawPutChar: kprintf
  output and Enforcer or MuForce hits, as Sashimi catches them.
- `amiga_run` uploads a program if it is local, runs it and reports return
  code, output, its debug output, requesters that came up and, if the Amiga
  dropped off, whether it restarted or left a guru.
- `amiga_clipboard` reads and sets the Amiga's clipboard for the AI agent.
- `amiga_note` and `amiga_notes` keep what the agent learned about a program
  on this Amiga (the stack it needs, the requester that comes up) for the
  next session; `amiga_start` shows them when it starts that program.

### Scripts on the Amiga

- amigentd's ARexx port brings windows to the front and types into them:
  `ACTIVATEWINDOW <pattern>` finds a window by its title (AmigaDOS patterns,
  or a part of the title) and gives it the keys, `TYPE <text>` types through
  the Amiga's keymap with keys in angle brackets (`<return>`, `<ctrl c>`,
  `<lamiga q>`), `KEY <name>` presses one key, `BUSY` tells whether a menu
  or a popup holds Intuition up.

### Crashes and things that hold the Amiga up

- `amiga_status` tells whether the Amiga started again since the last look
  and how long ago, or only amigentd did, and the guru code exec kept from
  before the last reset. After a lost connection that tells a crash from a
  network fault. amigentd's SYSINFO has `uptime`, `daemon_uptime` and
  `last_alert` for it.
- An open menu, and a popup left open as a short right click leaves it on a
  Directory Opus desktop, hold back every new window until they close.
  amigentd now notices both (UITREE's new `held` field); `amiga_ui_tree`
  says so, and `amiga_start` closes such a popup with Esc before it starts
  the program, or lets go of a right button it holds itself.
- `amiga_type` with several lines types them one at a time and waits after
  each Return until the window has been still for a moment (up to `settle`
  seconds, 10 by default), so a Shell shows each command's output before the
  next one comes.
- `amiga_follow` copies a growing log to the PC while it grows, a file or the
  debug output, so it survives a hang: the copy holds everything up to that
  moment, also what the filesystem had not yet written to disk, and marks
  where the Amiga stopped answering. READ can start at an offset for it.

### Fixes

- `amiga_status` names the system: AmigaOS 3.x, AmigaOS 4 or MorphOS, the CPU,
  and the PowerPC software of a WarpOS or PowerUP board, read from the
  libraries' version strings without opening them. On AmigaOS 4 and MorphOS
  it adds that amigentd runs there under 68k emulation and is untested. The
  remote desktop shows the PowerPC software next to the CPU.
- The PC notices when the Amiga was updated on its own, with a newer amigentd
  than it knows: the agent's next answer starts with a note, `amiga_status`
  has it under `update_pc`, and the remote desktop shows a message. The
  update instructions say in every place that both halves need it.
- A screen without a title, such as SysInfo's, is listed in the remote
  desktop as "Untitled screen" instead of "?".
- Errors from AmigaDOS carry their number (`Objekt ist in Gebrauch [202]` on
  the wire), so the PC explains the common ones in any language: a file
  another program has open for writing, a volume or assign that is gone
  after a restart.
- `amiga_button` says that programs reading the mouse buttons straight from
  the hardware (ProTracker, many games) don't see them.
- A volume that isn't there makes a command or a file transfer fail at once.
  Before, AmigaDOS opened an "insert volume" requester that waited for
  someone at the Amiga and held up the command until then. Programs started
  through amigentd get the same: they see an error instead of the requester.
- `amiga_wait_change` said the link was slow when its time ran out on a quiet
  screen over a fast link; now it says there was no change.
- Writing a file that a program watches or keeps locked, such as
  `ENV:Sys/ahi.prefs` while AHI runs, failed with "object already exists";
  now the new content goes into the file in place.
- Reading a file that opens but can't be read gives an error instead of
  dropping the connection.
- `amigent-setup --update` goes on when the Amigent folder can't take
  amigent-status or amigent-monitor (gone, full or write-protected) and says
  so; before, that stopped the update. Amigent-Update on the Amiga now also
  brings the two windows into the Amigent folder.
- Copying a folder to the Amiga failed when a new folder held only other new
  folders (`a/b/file` with neither `a` nor `a/b` there yet).
- Archives unpacked on the PC keep their folders: LhA names with
  backslashes became single files named `Dir\File` before. They can't
  write outside their temporary folder,
  also on Windows with backslashes or drive letters in member names; a disk
  image whose directory contains itself ends with an error.
- Repair modules written after an installation also put back files it
  changed (when they are missing or of another size), and restore new folders
  as a whole.
- 256-colour graphics card screens, as games open them, come through in their
  real colours. They came out as a few shades of blue or black: some RTG
  drivers convert such screens through a palette other than the one on
  display. amigentd now reads the pens itself and looks them up in the
  screen's palette.

### For developers

- `scripts/regress.py HOST` runs every tool against a real Amiga or an
  emulator before a release and prints PASS, FAIL or SKIP per check;
  `scripts/pointer_test.py` waits for slow Amigas and skips screen modes the
  chipset doesn't have.
- Protocol 5: command channels get TEXT, WAIT, COMPRESS, TREE (a whole
  folder in one answer, with CRCs) and DEBUGLOG; FRAME may deflate tiles;
  SYSINFO tells the packing speeds. amigentd patches Text, RectFill,
  EraseRect, SetRast, ScrollRaster(BF), DeleteLayer and RawPutChar through
  small stubs that stay valid after it quits; `NOTEXT` and `NODEBUG` leave
  them out. See docs/PROTOCOL.md.
- `tests/test_deflate_c.py` builds amigentd's deflate and inflate with gcc
  and checks them against zlib both ways.

## 1.2.0 (2026-11-05)

### Pause the picture

- The Amiga can stop reading its screen for a while, so a test, a benchmark or
  a demo has the CPU and the chip bus to itself: *Pause the picture* in the
  remote desktop (1, 5 or 15 minutes, *Resume* ends it), `amiga_pause_screen`
  for the AI agent, and `PAUSE <seconds>` / `RESUME` on the ARexx port
  `AMIGENT` for scripts on the Amiga.
- While paused every frame comes back empty without touching the screen, for
  every client; the remote desktop keeps its last picture and shows the time
  left, screenshots and `amiga_wait_change` say the screen is paused. Mouse,
  keys, commands and files carry on as usual.
- amigentd 1.2.0, protocol 4: the PAUSE command (19) on the screen connection
  and on command channels, the seconds left in INFO, SYSINFO (`screen_paused`)
  and the ARexx STATUS (`paused`). Older clients work unchanged; the pause
  needs the new amigentd.

### Updating the Amiga

- `amigent-setup --update` puts the new amigentd on an Amiga that already runs
  one, by network and with nobody at the Amiga. Key, certificate and the start
  line (`TLSONLY` too) stay; if the new amigentd does not start, the Amiga
  starts the old one again.
- On the Amiga, *Amigent-Update* in the archive's drawer does the same with a
  double-click. Both run the same script, `amigent-update.rexx`.
- amigentd started a second time on the same port says at once that one runs
  already and points to *Amigent-Update*, instead of trying for a minute.

## 1.1.1 (2026-11-03)

The first release of Amigent: complete remote control for a real Amiga from a
PC or Mac, by hand or by an AI agent, tuned for slow Amigas and slow networks.
The measurements behind the speed are in
[docs/PERFORMANCE.md](docs/PERFORMANCE.md).

### Remote desktop, like TeamViewer or VNC

- The Amiga's screen live in a window, your own mouse and keyboard on it,
  typing through the Amiga's keymap (umlauts and AltGr included) or as direct
  key presses for games, and a mouse mode for games that need movement.
- A side panel with the Amiga keys, sticky modifiers and common shortcuts, and
  a list of all screens to bring one to the front.
- Files in both directions: drop them on the window or pick a folder on the
  Amiga; transfers are checked with a checksum. The clipboard is shared both
  ways.
- The machine's details at a glance: OS, CPU, FPU, memory, network stack and
  the free space of every volume. Twelve languages.
- A program of its own: Start menu and *Installed apps* on Windows, a signed
  and notarized `Amigent.app` on macOS, a browser window on Linux.

### AI agent over MCP

- Claude Code, Codex or any MCP client gets the Amiga's Shell, files, long
  jobs, ARexx, screenshots, mouse and keyboard, plus windows, gadgets and menus
  as text so it clicks by name instead of by pixel. Gadgets without a readable
  label come as small numbered pictures.
- Whole folders in one stream in both directions, unchanged files skipped,
  screenshots kept small, and waiting for a change without sending pictures.
- You see every click the agent makes in the remote desktop and can take over
  at any moment.

### Made for slow machines and slow wires

- Chipset screens go out as the bitplanes the Amiga keeps anyway, graphics-card
  screens as tiles with their own small palette, and only the tiles that
  changed, packed as the difference to the last picture, the row above or the
  same picture scrolled.
- Mouse, clicks and keys are carried out at once, even while a picture is still
  on its way, and the area around the pointer comes first.
- On a 7 MHz 68000 a whole 640×256 screen takes under a second and an unchanged
  one 80 ms, at under 10 % of the CPU while the PC watches; a 14 MHz 68020
  spends 2–3 %. A 1920×1080 graphics-card screen over a plipbox takes about
  3 seconds.

### On the Amiga

- One small service, `amigentd`, for screen, commands and files, from
  Kickstart 2.04 on and any CPU from the 68000 (`amigentd.000`) up; a Vampire's
  68080 runs the plain `amigentd`. Starts from the Shell or Workbench, with
  its settings as tool types.
- The ARexx port `AMIGENT` (STATUS, CLIENTS, VERSION, HELP, QUIT) and the window
  `amigent-status` showing who is connected.
- `amigent-repair` puts back what a big OS update removed, with a small module
  per installed program; a version scan compares installed programs with the
  last scan.

### Security

- Every connection needs a key, one per Amiga, created by `amigent-setup`.
- With AmiSSL on the Amiga the connection is encrypted with TLS, pinned to the
  certificate made for that Amiga, and the plain port is closed to other
  computers (`--allow-plain` keeps it open).
- The remote desktop and the overview listen only on the PC itself.

### Several Amigas

- Each Amiga is remembered under a name and found again on the home network
  when its address changes, recognised by its certificate or key.
- `amigent-fleet` shows them side by side with a preview, runs one command on
  all of them and restarts each with its disks written first.

### Installation

- `pipx install amigent` on the PC or Mac; the Amiga programs ride inside the
  package. `amigent-setup` finds the Amiga, installs amigentd over the network
  and picks the 68000 build where needed; `--serve` hands amigentd to the
  Amiga's browser when there is no other way to get it there.
- Windows works with WSL or a plain Windows Python, encryption with the
  `openssl` of Git for Windows; macOS with Homebrew Python and its own LibreSSL.
- `amiga_restart` writes the disks first, makes sure the Amiga really went
  down (Workbench 2.04 has no `C:Reboot`, which it now says), and with a smart
  plug cycles the power by itself if the network does not come back.

Tested on a real A1200 (PiStorm, RTG, plipbox), in WinUAE on a 68000 with
Kickstart 3.1 and 2.04 and on a 14 MHz 68020, with Claude Code and Codex, and
on Windows, macOS and Linux for every change.
