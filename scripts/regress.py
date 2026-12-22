"""Regression test of a real Amiga (or an emulator) through the MCP tools, before a release.

Usage: regress.py HOST [--port 6801] [--rexx AMIGENT] [--report FILE] [--only NAMES]
                       [--pointer RAM:pointer-test] [--kprintf PATH] [--aminet PATH]

Runs every tool an AI agent uses against the Amiga at HOST and prints PASS,
FAIL or SKIP per check, with the time it took. Leaves nothing behind but
RAM:amigent-regress while it runs; that is deleted at the end. Opens one
Shell window of its own and closes it again; keep the mouse off the Amiga
meanwhile.

--port      amigentd's port; another one tests a second amigentd started next
            to the installed one (amigentd PORT 6811 KEY S:amigent.key QUIET)
--rexx      its ARexx port, when not AMIGENT or AMIGENT.<port>; STATUS tells which
--report    also write the results as Markdown to FILE
--only      comma separated check names, e.g. files,typing
--pointer   also run scripts/pointer_test.py with this test program
            (tests/native/amiga/pointer-test.c, built on the Amiga)
--kprintf   a program that writes through RawPutChar (tests/native/amiga/kprintf-test.c,
            built for the Amiga), here or on the Amiga, for the debug check
--aminet    a small Aminet archive to install into RAM:amigent-regress

Exit code 0 when nothing failed. What it learned over earlier releases:
- long commands go through amiga_job, never amiga_exec; nothing lists a
  big volume recursively;
- a short right click on a Directory Opus desktop leaves a popup that holds
  every new window back: the hold check uses a held right button instead;
- typing ahead of a busy Shell is fine, it waits in the type-ahead;
- after a crash amiga_status tells the restart; run it again after a power cycle;
- from 1.9.0: with a pinned certificate, the tls check opens up to six encrypted
  connections at once and sends a broken handshake; release builds must pass it,
  the native AmigaOS 4 build included (AmiSSL 5 needed there);
- from 1.3.0: text first, pictures when the text says it is not enough; packing
  pays only when the Amiga packs faster than its line carries, so it is
  forced both ways here and must give the same bytes.
"""

from __future__ import annotations

import argparse
import os
import random
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIR = "RAM:amigent-regress"
TITLE = "amigent-regress"


def setup(args):
    os.environ["AMIGENT_HOST"] = args.host
    os.environ["AMIGENT_SCREEN_PORT"] = str(args.port)
    sys.path.insert(0, str(ROOT / "src"))
    import amigent.server as server  # noqa: E402  reads the variables above
    from amigent.sessions import active
    session, _ = server.sessions.resolve("")
    active.set(session)  # the checks reach into this Amiga's connections themselves
    server.session = session
    return server


# What the native AmigaOS 4 amigentd does not have (GUIDE.md), or reads at 68k addresses
NOT_ON_OS4 = {
    "trace": "no tracepoints",
    "memory": "no 68k jump tables to read",
    "probes": "the page of the 68k vectors is not there",
    "screen_text": "no screen text",
    "wait": "no screen text",
    "debug": "no debug log",
}

# Checks that need the text or debug hooks. Only the first amigentd on an Amiga holds
# them; a second copy (another PORT, or started with NOTEXT/NODEBUG) says text 0 or
# debug 0 in SYSINFO. Then these checks say so instead of failing on the copy;
# --hooks makes them fail as before, for a run against the daemon that must have them.
NEED_TEXT = ("screen_text", "monitor_text", "paint", "wait")
NEED_DEBUG = ("debug",)


class Run:
    def __init__(self, server, args):
        self.s, self.args, self.results = server, args, []
        self.session = server.session

    def native_os4(self) -> bool:
        try:
            return self.session.ctl.sysinfo().get("arch") == "ppc"
        except Exception:  # noqa: BLE001  the checks tell what is wrong
            return False

    def without_hooks(self, name) -> str:
        """Why this check cannot run on this amigentd, or "" when it can."""
        if self.args.hooks or name not in NEED_TEXT + NEED_DEBUG:
            return ""
        try:
            info = self.session.ctl.sysinfo()
        except Exception:  # noqa: BLE001  the check itself tells what is wrong
            return ""
        flag = "text" if name in NEED_TEXT else "debug"
        if info.get(flag) == "0":
            return (f"skip: this amigentd has no {flag} hooks ({flag} 0: a second copy or "
                    f"started with NO{flag.upper()}); run against the first amigentd, or --hooks")
        return ""

    def check(self, name, fn):
        if self.args.only and name not in self.args.only:
            return
        start = time.monotonic()
        try:
            detail = fn() or ""
            verdict = "SKIP" if str(detail).startswith("skip") else "PASS"
        except Exception as e:  # a failed check must not stop the others
            verdict, detail = "FAIL", f"{type(e).__name__}: {e}"
            if os.environ.get("REGRESS_TRACE"):
                traceback.print_exc()
        took = time.monotonic() - start
        self.results.append((verdict, name, took, str(detail)))
        print(f"{verdict:4} {name:14} {took:6.1f} s  {str(detail)[:150]}", flush=True)

    # ---- the checks ------------------------------------------------------

    def status(self):
        import json
        info = json.loads(self.s.amiga_status())
        sysinfo = info["sysinfo"]
        assert int(sysinfo["chip_total"]) > 0 and sysinfo.get("kickstart"), sysinfo
        notes = "; ".join(info.get("notes", []))
        return (f"Kickstart {sysinfo['kickstart']}, {sysinfo['cpu']}, up "
                f"{info.get('running_for', '?')}{', ' + notes if notes else ''}")

    def version(self):
        # the running amigentd may live elsewhere than C: (an emulator's own folder)
        where = self.s._with_ctl(lambda: self.session.ctl.sysinfo()).get("self", "") or "C:amigentd"
        out = self.s.amiga_exec(f'Version "{where}"')
        if not out.startswith("rc=0"):
            try:
                self.s._with_ctl(lambda: self.session.ctl.stat(where))
            except Exception:  # noqa: BLE001
                raise AssertionError(f"amigentd reports self={where}, which is not there; "
                                     "jobs then run without FOLLOW") from None
        assert out.startswith("rc=0"), out
        return f"running {where}: {out.splitlines()[-1]}"

    def exec(self):
        out = self.s.amiga_exec("Echo \"Grüße aus Amigent\"")
        assert out == "rc=0\nGrüße aus Amigent\n", repr(out)
        bad = self.s.amiga_exec("Assign NOSUCHASSIGN: EXISTS")
        assert not bad.startswith("rc=0"), bad
        return "output, umlauts and return codes"

    def missing_volume(self):
        start = time.monotonic()
        out = self.s.amiga_exec("Dir NOSUCHVOLUME:", timeout=20)
        took = time.monotonic() - start
        assert not out.startswith("rc=0") and took < 10, f"{took:.1f} s: {out}"
        return f"fails in {took:.1f} s instead of a requester"

    def job(self):
        out = self.s.amiga_job("Echo job-done", wait=60)
        assert "job-done" in out, out
        bad = self.s.amiga_job("Search NOSUCHVOLUME: x", wait=60)
        assert "ended with rc" in bad, bad
        started = time.monotonic()
        said = self.s.amiga_job("List SYS:C ALL >NIL:\nWait 30\nEcho not-reached", wait=1)
        number = int(said.split()[1])
        said = self.s.amiga_break(job=number)
        assert "sent Ctrl-C" in said, said
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            output = self.s.amiga_job_output(number)
            if "ended with rc" in output:
                assert "not-reached" not in output, output  # the whole script stopped, not one line
                listed = self.s.amiga_jobs(clear_finished=True)
                assert f"{number:4}" in listed, listed
                return (f"numbered jobs, return codes, break of job {number} after "
                        f"{time.monotonic() - started:.1f} s, list and clean up")
            time.sleep(1)
        raise AssertionError("the job did not end after Ctrl-C")

    def live_output(self):
        if not self.s._amigentd_path():
            return ("skip: amigentd before 1.4.0, or no PIPE: on this Amiga; "
                    "a job's output then waits until it ends")
        # the Shell hands output on in blocks of a few KB: List SYS:C fills some
        said = self.s.amiga_job("List SYS:C\nWait 5\nEcho omega", wait=1)
        number = int(said.split()[1])
        time.sleep(2.5)
        early = self.s.amiga_job_output(number, 0)
        assert "rwed" in early and "omega" not in early and "still running" in early, early[-300:]
        end = time.monotonic() + 40  # a busy or throttled Amiga lists SYS:C slowly
        while True:
            time.sleep(2)
            late = self.s.amiga_job_output(number)
            if "ended" in late or time.monotonic() > end:
                break
        assert "omega" in late and "ended" in late, late[-300:]
        return "output of a running job read while it ran"

    def loaded(self):
        libs = self.s.amiga_loaded("libraries", "exec")
        assert "exec.library" in libs, libs
        progs = self.s.amiga_loaded("programs", "amigentd")
        assert "amigentd" in progs and "hunks" in progs, progs
        res = self.s.amiga_loaded("residents")
        devs = self.s.amiga_loaded("devices")
        return (f"{libs.split()[2]} exec, {devs.count(chr(10)) + 1} devices, "
                f"{res.count(chr(10)) + 1} residents, amigentd with {progs.split('hunks')[0].split()[-1]} hunks")

    def memory(self):
        where = self.s.amiga_where("dos.library/Write")
        assert "dos.library Write +$0" in where, where
        code = self.s.amiga_memory("exec.library/Forbid", 16, "code")
        assert len(code.splitlines()) > 1, code
        rom = self.s.amiga_memory("$00F80000", 32)
        assert rom.startswith("$00F80000"), rom
        try:
            self.s.amiga_memory("$00DFF000", 16)
        except Exception as e:  # noqa: BLE001
            assert "only RAM" in str(e), e
        else:
            raise AssertionError("custom chips were read")
        me = self.s._with_ctl(lambda: self.session.ctl.sysinfo()).get("self", "") or "amigentd"
        # the program itself, not a job helper (amigentd FOLLOW) of another copy
        base = me.replace(":", "/").split("/")[-1].lower()
        listed = self.s.amiga_loaded("programs", "amigentd")
        mine = next((line.split("first at ")[1].split()[0] for line in listed.splitlines()
                     if "first at " in line
                     and line.split()[1].replace(":", "/").split("/")[-1].lower() == base),
                    None) or listed.split("first at ")[1].split()[0]
        named = self.s.amiga_where("$" + mine)
        assert f"{base} hunk 0" in named.lower(), named
        return f"{where}; ROM and code read, custom chips refused"

    def journal(self):
        last = self.s.diary.recent(self.s._amiga_name(), most=5)
        assert last and any("job" in e["did"] for e in last), last
        return f"{len(last)} last calls kept on the PC, e.g. {last[-1]['did']!r}"

    def _new_wait(self, before: set) -> str:
        """The address of the Wait task the test just started: other Waits may run (a
        network start script, say), so the name alone is not enough."""
        for line in self.s.amiga_tasks("Wait").splitlines():
            address = line.split()[0] if line.strip() else ""
            if address and address not in before and ")  Wait" in line:
                return "$" + address
        return "Wait"

    def _waits(self) -> set:
        listed = self.s.amiga_tasks("Wait")
        return {line.split()[0] for line in listed.splitlines() if line.strip() and "Wait" in line}

    def tasks(self):
        listed = self.s.amiga_tasks("amigentd")
        assert "amigentd" in listed and "stack" in listed, listed
        before = self._waits()
        said = self.s.amiga_job("Wait 20", wait=1)
        number = int(said.split()[1])
        time.sleep(1)
        changed = self.s.amiga_task(self._new_wait(before), priority=-2)
        assert "-> -2" in changed, changed
        self.s.amiga_break(job=number)
        return f"{listed.count(chr(10)) + 1} amigentd tasks; priority of a job changed, then stopped"

    def trace(self):
        if not self.args.trace:
            return "skip: give --trace with tests/native/amiga/trace-test built for the Amiga (on a fast CPU with a loop count, e.g. \"RAM:trace-test 15000000\")"
        import re
        said = self.s.amiga_job(self.args.trace, wait=3)
        assert said.startswith("job "), ("the program ended within 3 s; give a larger loop count "
                                         f"for this CPU (--trace \"{self.args.trace.split()[0]} 400000000\"): {said}")
        number = int(said.split()[1])
        time.sleep(1)
        at = re.search(r"tick at (?:0x)?([0-9a-fA-F]+)", self.s.amiga_job_output(number)).group(1)
        self.s.amiga_trace("set", "$" + at)
        time.sleep(2.5)
        hits = self.s.amiga_trace()
        self.s.amiga_trace("clear")
        assert "HIT" in hits and "D0=" in hits, hits
        self.s.amiga_break(job=number)
        return "tracepoint fired, registers caught, the program ran on"

    def probes(self):
        hunks = self.s.amiga_loaded("programs", "amigentd")
        assert "hunk 0" in hunks, hunks
        vec = self.s.amiga_memory("$00000004", 4)
        assert vec.startswith("$00000004"), vec
        before = self._waits()
        said = self.s.amiga_job("Wait 60", wait=1)  # outlasts the slow look below on a 68000
        number = int(said.split()[1])
        for _ in range(8):  # a 68000 may take a few seconds to start the job's task
            time.sleep(1)
            stack = self.s.amiga_task(self._new_wait(before), stack=6)
            if "waits for" in stack:
                break
        twice = self.s.amiga_start("Wait 1", unique=True)
        self.s.amiga_break(job=number)
        assert twice.startswith("not started"), twice
        assert "waits for" in stack, stack
        locks = self.s.amiga_locks()
        assert "layerinfo" in locks, locks
        load = self.s.amiga_cpu(2)
        assert "idle" in load, load
        return (f"hunks, vectors, {stack.count(chr(10)) - 2} stack lines, "
                f"{locks.count(chr(10))} locks, {load.splitlines()[0]}")

    def drag_measure(self):
        before = self.session.screen.ui_tree()
        w = next(i for i in before if i["kind"] == "window" and i["title"] == TITLE)
        said = self.s.amiga_drag(w["x"] + 60, w["y"] + 4, w["x"] + 100, w["y"] + 24)
        assert "moved from" in said, said
        self.s.amiga_drag(w["x"] + 100, w["y"] + 24, w["x"] + 60, w["y"] + 4)
        measured = self.s.amiga_drag_measure(TITLE, steps=32, step=4)
        assert "median" in measured, measured
        return measured.splitlines()[2]

    def state(self):
        self.s.amiga_state("save", "regress")
        said = self.s.amiga_state("compare", "regress")
        assert said.startswith("since the save"), said
        return said.splitlines()[0]

    def gurus(self):
        said = self.s.amiga_gurus()
        assert "alert" in said, said
        return said.splitlines()[0]

    def screen_diff(self):
        self.s.amiga_screen_diff("save", "regress", 0, 0, 320, 64)
        report = __import__("json").loads(self.s.amiga_screen_diff("compare", "regress", 0, 0, 320, 64)[0])
        assert report["size"] == [320, 64], report
        return f"{report['changed_percent']} % changed in a 320x64 region"

    def emulator(self):
        try:
            emu = self.s._emulator()
        except Exception:  # noqa: BLE001
            return "skip: no \"gdb\" set for this Amiga (WinUAE 6.1)"
        regs = emu.registers()
        return f"PC {regs['pc']:08X} through the emulator's GDB server"

    def files(self):
        self.s.amiga_mkdir(DIR)
        text = "Zeile 1: äöü ÄÖÜ ß\nZeile 2: <>&\"'\n"
        self.s.amiga_write_text(f"{DIR}/Umlaut äöü.txt", text)
        assert self.s.amiga_read_text(f"{DIR}/Umlaut äöü.txt") == text
        data = random.Random(7).randbytes(150_000)
        with tempfile.TemporaryDirectory() as tmp:
            src, back = Path(tmp) / "blob.bin", Path(tmp) / "back.bin"
            src.write_bytes(data)
            start = time.monotonic()
            self.s.amiga_put(str(src), f"{DIR}/blob.bin")
            put = time.monotonic() - start
            self.s.amiga_move(f"{DIR}/blob.bin", f"{DIR}/moved.bin")
            self.s.amiga_get(f"{DIR}/moved.bin", str(back))
            assert back.read_bytes() == data, "file came back different"
        listing = self.s.amiga_list(DIR)
        assert "moved.bin" in listing and "Umlaut äöü.txt" in listing, listing
        self.s.amiga_delete(f"{DIR}/moved.bin")
        assert "moved.bin" not in self.s.amiga_list(DIR)
        return f"150 KB there in {put:.1f} s ({150 / max(put, 0.01):.0f} KB/s) and back the same"

    def staged(self):
        """#54: a file of STAGE_FROM or more goes through a staging folder, is checked and
        only then replaces the target; comment and protection stay, nothing is left over."""
        from amigent import files, transfer
        ch = self.s._with_ctl(lambda: files.channel_of(self.session.ctl))
        if not transfer.can_stage(ch):
            return "skip: amigentd without publish, appendat and readrange (before 1.9.0)"
        target = f"{DIR}/staged.bin"
        rnd = random.Random(54)
        first = rnd.randbytes(files.STAGE_FROM + 344_000)
        second = first[:300_000] + rnd.randbytes(len(first) - 300_000)
        self.s.amiga_mkdir(DIR)
        with tempfile.TemporaryDirectory() as tmp:
            src, back = Path(tmp) / "staged.bin", Path(tmp) / "back.bin"
            took = []
            for n, data in enumerate((first, second)):
                src.write_bytes(data)
                start = time.monotonic()
                said = self.s.amiga_put(str(src), target)
                took.append(time.monotonic() - start)
                assert "copied 1 file(s)" in said, said
                self.s.amiga_get(target, str(back))
                assert back.read_bytes() == data, f"upload {n + 1} came back different"
                if n == 0:  # what the replacement must keep
                    out = self.s.amiga_exec(f'FileNote "{target}" "regress 54"\nProtect "{target}" +s ADD')
                    assert out.startswith("rc=0"), out
        listing = self.s.amiga_exec(f'List "{target}"')
        assert "regress 54" in listing and "s" in listing.split("staged.bin", 1)[1].split()[1], listing
        left = self.s.amiga_list(DIR)
        assert "ag-" not in left and "staged.bin.old" not in left, left
        self.s.amiga_delete(target)
        kb = len(first) // 1024
        return (f"{kb} KB staged and checked in {took[0]:.1f} s, replaced in {took[1]:.1f} s; "
                "same bytes back, comment and protection kept, no staging folder left")

    def screen(self):
        shot = self.s.amiga_screenshot()
        assert len(shot) == 2 and shot[1].data[:4] == b"\x89PNG", shot[0]
        colour = self.s.amiga_screenshot_color(0, 0, 64, 32)
        assert colour[1].data[:4] == b"\x89PNG"
        screens = self.s.amiga_screens()
        assert " front" in screens, screens
        quiet = self.s.amiga_wait_change(0, 0, 64, 16, timeout=5)
        assert "slow" not in quiet, quiet
        return f"{shot[0].split(';')[0]}; {len(screens.splitlines())} screen(s); wait_change: {quiet}"

    def open_shell(self):
        # A Shell opens on Workbench; a screen left in front would hide it.
        if "workbench" in self.s.amiga_screens() and " front workbench" not in self.s.amiga_screens():
            self.s.amiga_screen_front("Workbench")
            time.sleep(1)
        said = self.s.amiga_start(f"NewShell WINDOW CON:40/60/560/160/{TITLE}/CLOSE")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            tree = self.session.screen.ui_tree()
            win = [w for w in tree if w["kind"] == "window" and w["title"] == TITLE]
            if win:
                w = win[0]
                self.s.amiga_click(w["x"] + w["w"] // 2, w["y"] + w["h"] // 2)
                time.sleep(0.5)
                return f"{said}; window at ({w['x']},{w['y']})"
            time.sleep(1)
        raise AssertionError("the Shell window did not open")

    def _shell_active(self):
        """Our Shell gets the keys again: something else may have opened in between."""
        for _ in range(3):
            tree = self.session.screen.ui_tree()
            ours = [w for w in tree if w["kind"] == "window" and w["title"] == TITLE]
            if not ours:
                self.open_shell()
                continue
            if ours[0]["active"]:
                return
            w = ours[0]
            self.s.amiga_click(w["x"] + w["w"] // 2, w["y"] + w["h"] // 2)
            time.sleep(0.5)
        raise AssertionError("cannot get our Shell window active")

    def typing(self):
        self._shell_active()
        self.s.amiga_type(f"Echo >{DIR}/typed.txt \"äöüß ÄÖÜ @{{}}[]\"\n", settle=0)
        time.sleep(2)
        got = self.s.amiga_read_text(f"{DIR}/typed.txt").strip()
        assert got == "äöüß ÄÖÜ @{}[]", repr(got)
        self._shell_active()  # AmiKit's Live Update window may have taken the keys meanwhile
        start = time.monotonic()
        said = self.s.amiga_type(f"Echo >{DIR}/l1.txt eins\nWait 2\nEcho >{DIR}/l2.txt zwei\n")
        took = time.monotonic() - start
        time.sleep(4)
        assert self.s.amiga_read_text(f"{DIR}/l2.txt").strip() == "zwei", "the last line got lost"
        self.s.amiga_key("ctrl+c")
        return f"keymap characters; {said} in {took:.1f} s"

    def ui(self):
        self._shell_active()
        tree = self.s.amiga_ui_tree(pictures=False)[0]
        assert TITLE in tree and "active" in tree, tree[:300]
        menus = self.s.amiga_menus()
        return f"{len(tree.splitlines())} lines; menus: {menus.splitlines()[0][:40] if menus else '-'}"

    def hold(self):
        self._shell_active()
        if self.session.screen.held() == "" and self.session.screen.protocol < 4:
            return "skip: amigentd too old"
        tree = self.session.screen.ui_tree()
        top = next(w for w in tree if w["kind"] == "window" and w["title"] == TITLE)
        self.s.amiga_mouse_move(top["x"] + 40, 2)  # over the screen's title bar
        self.s.amiga_button("right", True)
        try:
            time.sleep(0.8)
            state = self.session.screen.held()
        finally:
            self.s.amiga_button("right", False)
        time.sleep(0.5)
        after = self.session.screen.held()
        if state == "" and after == "":
            return "skip: amigentd says nothing (before 1.3.0?)"
        assert state in ("menu", "held") and after == "", (state, after)
        return f"right button held: {state}; let go: nothing"

    def _rexx_port(self):
        """The ARexx port of the amigentd under test: STATUS tells its TCP port."""
        ports = self.s.amiga_rexx_ports().split()
        names = [self.args.rexx] if self.args.rexx else [f"AMIGENT.{self.args.port}", "AMIGENT"]
        for name in names:
            if name in ports and f"port={self.args.port}" in self.s.amiga_arexx("STATUS", port=name):
                return name
        return ""

    def arexx(self):
        port = self._rexx_port()
        if not port:
            return "skip: no ARexx port of this amigentd (RexxMast not running?)"
        out = self.s.amiga_arexx("VERSION", port=port)
        assert out.startswith("rc=0") and "amigentd" in out, out
        status = self.s.amiga_arexx("STATUS", port=port)
        assert "protocol=" in status, status
        help_ = self.s.amiga_arexx("HELP", port=port)
        if "ACTIVATEWINDOW" not in help_:
            return f"{out.splitlines()[-1]}; no typing commands (before 1.3.0)"
        busy = self.s.amiga_arexx("BUSY", port=port) if "BUSY" in help_ else "rc=0\n"
        assert busy.startswith("rc=0") and busy.strip().endswith(("rc=0", "")), busy
        typed = self.s.amiga_arexx(f'ACTIVATEWINDOW "{TITLE}"\n'
                                   f'TYPE "Echo >{DIR}/rexx.txt Grüße<return>"', port=port)
        assert typed.startswith("rc=0"), typed
        time.sleep(2)
        got = self.s.amiga_read_text(f"{DIR}/rexx.txt").strip()
        assert got == "Grüße", repr(got)
        missing = self.s.amiga_arexx('ACTIVATEWINDOW "no such window here"', port=port)
        assert missing.startswith("rc=5"), missing
        return f"{out.splitlines()[-1]}; ACTIVATEWINDOW, TYPE, BUSY"

    def pause(self):
        try:
            said = self.s.amiga_pause_screen(5)
        except Exception as e:
            return f"skip: {e}"
        try:
            note = self.s.amiga_screenshot()[0]
            assert "paused" in note, note
        finally:
            self.s.amiga_pause_screen(0)
        assert len(self.s.amiga_screenshot(0, 0, 32, 32)) == 2
        return said

    def takeover(self):
        from amigent.amigentd import Amigentd
        other = Amigentd(self.args.host, self.args.port)
        other.connect()
        other.ping()
        other.close()
        start = time.monotonic()
        for _ in range(20):
            probe = Amigentd(self.args.host, self.args.port)
            probe.connect()
            probe.close()
        self.s.amiga_screenshot(0, 0, 32, 32)  # the server's own client takes over again
        assert self.s.amiga_exec("Echo still").endswith("still\n")
        return f"second client, then 20 connections in {time.monotonic() - start:.1f} s; all fine"

    def close_shell(self):
        for _ in range(4):  # one EndShell per Shell of ours, should there be more
            tree = self.session.screen.ui_tree()
            if not any(w["kind"] == "window" and w["title"] == TITLE for w in tree):
                break
            self._shell_active()
            self.s.amiga_type("EndShell\n", settle=0)
            time.sleep(2)
        self.s.amiga_exec(f"Delete {DIR} ALL QUIET FORCE")
        deadline = time.monotonic() + 15  # a 68000 takes a while to close a window
        while time.monotonic() < deadline:
            tree = self.session.screen.ui_tree()
            if not any(w["kind"] == "window" and w["title"] == TITLE for w in tree):
                return "Shell closed, RAM:amigent-regress deleted"
            time.sleep(1)
        raise AssertionError("the Shell window is still open: " +
                             repr([w["title"] for w in tree if w["kind"] == "window"]))

    # ---- 1.3.0 part two -------------------------------------------------

    def _new(self):
        info = self.s._with_ctl(lambda: self.session.ctl.sysinfo())
        return "text" in info

    def screen_text(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        self._shell_active()
        word = f"regress{random.randint(1000, 9999)}"
        self.s.amiga_type(f"Echo {word}-out\n", settle=0)
        waited = self.s.amiga_wait_text(f"{word}-out", timeout=15)
        assert waited.startswith("text"), waited
        text = self.s.amiga_screen_text(window=TITLE)
        assert f"{word}-out" in text, text[-400:]
        found = self.s.amiga_screen_text(find=word)
        assert TITLE in found, found
        clicked = self.s.amiga_click_text(f"{word}-out", window=TITLE)
        return f"{len(text.splitlines())} lines from our Shell; {clicked}"

    def monitor_text(self):
        """amigent-monitor draws off-screen and copies to its window (#41): its
        window must still read as text, with figures that match amigentd's."""
        import re
        if not self._new():
            return "skip: amigentd before protocol 5"
        home = self.s.amiga_exec("GetEnv amigent-home")
        if not home.startswith("rc=0"):
            return "skip: no ENV:amigent-home, amigent-monitor not installed by amigent-setup"
        title = "Amigent Monitor"
        ours = not self.s.amiga_wait_window(title, timeout=1).startswith("window")
        if ours:
            self.s.amiga_start(f'"{home.splitlines()[1].strip()}/amigent-monitor"')
            got = self.s.amiga_wait_window(title, timeout=20)
            assert got.startswith("window"), got
        try:
            word = f"regress{random.randint(1000, 9999)}"
            self.s.amiga_exec(f"Echo {word}-mon")  # the monitor logs the command
            deadline = time.monotonic() + 15
            while True:
                text = self.s.amiga_screen_text(window=title, hidden=True)
                chip = re.search(r"chip free\s+([\d.]+) (B|KB|MB|GB)", text)
                if (f"{word}-mon" in text and chip) or time.monotonic() > deadline:
                    break
                time.sleep(1)
            assert f"{word}-mon" in text, text[-600:]
            if chip:
                unit = {"B": 1, "KB": 1 << 10, "MB": 1 << 20, "GB": 1 << 30}[chip.group(2)]
                real = int(self.s._with_ctl(lambda: self.session.ctl.sysinfo())["chip_free"])
                assert abs(float(chip.group(1)) * unit - real) <= max(64 << 10, real // 20), (
                    chip.group(0), real)
                figures = f"{chip.group(1)} {chip.group(2)} Chip free there, {real >> 10} KB by SYSINFO"
            else:  # a 256 line screen leaves no room for the AMIGA part of the panel
                assert "TRAFFIC" in text, text[-600:]
                figures = "panel read; no room for its Chip free row on this screen"
            fast = re.search(r"fast free\s+([\d.]+) (B|KB|MB|GB)", text)
            if fast:
                unit = {"B": 1, "KB": 1 << 10, "MB": 1 << 20, "GB": 1 << 30}[fast.group(2)]
                real = int(self.s._with_ctl(lambda: self.session.ctl.sysinfo())["fast_free"])
                assert abs(float(fast.group(1)) * unit - real) <= max(256 << 10, real // 20), (
                    fast.group(0), real)
                figures += f"; {fast.group(1)} {fast.group(2)} Fast free there, {real >> 10} KB by SYSINFO"
            pi = re.search(r"Emu68\s+(\S.*)", text) if "PISTORM" in text else None
            if pi and pi.group(1).strip() not in ("not found", "unknown"):
                # what the monitor reads from devicetree.resource against amigentd's own reading
                said = self.s.amiga_emu68()
                version = pi.group(1).split()[0]
                assert version in said, (pi.group(0), said[:300])
                model = re.search(r"\bPi\s+(\S.*)", text.split("PISTORM", 1)[1])
                if model and model.group(1).strip() != "unknown":
                    assert model.group(1).split()[0] in said, (model.group(0), said[:300])
                figures += f"; PiStorm part: Emu68 {version} as amiga_emu68 says"
            elif "PISTORM" in text:
                figures += f"; PiStorm part shows {pi.group(1).strip() if pi else 'no Emu68 row'}"
            # the log repeats the agent's own calls: waiting for a text skips it
            waited = self.s.amiga_wait_text(f"{word}-mon", timeout=2)
            assert waited.startswith("timeout"), waited
        finally:
            if ours:
                self.s.amiga_task("amigent-monitor", signal="C")
                gone = self.s.amiga_wait_window(title, timeout=10, gone=True)
                assert gone.endswith("is gone"), gone
        return f"{len(text.splitlines())} lines from the monitor; {figures}"

    def paint(self):
        """#93 and #41: a program that paints its window off-screen, Amigram
        style (tests/native/amiga/paint-test). After each paint every cell must
        read as text with the newest number, never an older one. Times are
        reported, not judged: how long a paint takes, an Echo and a key while
        it paints without a pause."""
        import re
        if not self.args.paint:
            return ("skip: give --paint with tests/native/amiga/paint-test built for the Amiga, "
                    "e.g. \"RAM:paint-test 40 8\"")
        if not self._new():
            return "skip: amigentd before protocol 5"
        cmd = self.args.paint
        cells = int(cmd.split()[1]) * int(cmd.split()[2])
        text_on = str(self.s._with_ctl(lambda: self.session.ctl.sysinfo()).get("text", "?"))

        def last_paint():
            try:
                log = self.s.amiga_read_text("RAM:paint-test.log")
            except Exception:  # not written yet
                log = ""
            assert "too big" not in log, f"{cmd}: the window does not fit on this screen, give fewer rows or columns"
            found = re.findall(r"paint (\d+) ms (\d+)", log)
            return (int(found[-1][0]), int(found[-1][1])) if found else (0, 0)

        def wait_paint(n, timeout):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                got = last_paint()
                if got[0] >= n:
                    return got
                time.sleep(0.5)
            raise AssertionError(f"paint {n} not done within {timeout} s: {last_paint()}")

        # paint-test appends to its log: a log left from an earlier run would say a
        # paint is done before this one has drawn anything
        self.s.amiga_exec("Delete >NIL: RAM:paint-test.log QUIET")
        assert last_paint() == (0, 0), "RAM:paint-test.log could not be deleted"
        self.s.amiga_start(cmd)
        got = self.s.amiga_wait_window("paint-test", timeout=30)
        if not got.startswith("window"):
            last_paint()  # says so when the window did not fit
        assert got.startswith("window"), got
        times = []
        try:
            first = wait_paint(1, 120)
            times.append(first[1])
            for n in range(2, 5):
                self.s.amiga_task("paint-test", signal="F")
                times.append(wait_paint(n, 120)[1])
                text = self.s.amiga_screen_text(window="paint-test", hidden=True)
                seen = re.findall(r"[A-Z](\d+)\.(\d+)=(\d+)", text)
                old = [c for c in seen if int(c[2]) != n]
                cur = {(c[0], c[1]) for c in seen if int(c[2]) == n}
                assert not old, f"paint {n}: older values shown: {old[:5]}"
                assert len(cur) == cells, f"paint {n}: {len(cur)} of {cells} cells read"
            # painting without a pause: an Echo, and a key the program writes into its window
            self.s.amiga_task("paint-test", signal="E")
            time.sleep(1)
            start = time.monotonic()
            assert self.s.amiga_exec("Echo painting").endswith("painting\n")
            echo = time.monotonic() - start
            start = time.monotonic()
            self.s.amiga_type("k", settle=0)
            shown = self.s.amiga_wait_text("key k after paint", timeout=120)
            key = time.monotonic() - start
            assert shown.startswith("text"), shown
            self.s.amiga_task("paint-test", signal="E")
        finally:
            from amigent.errors import AmigaError
            try:
                self.s.amiga_task("paint-test", signal="C")
            except AmigaError:  # gone already: it ends by itself when its window does not fit
                pass
            self.s.amiga_wait_window("paint-test", timeout=60, gone=True)
        return (f"text recording {text_on}; {cells} cells; paints {times} ms (20 ms steps), every cell "
                f"at the newest value; while painting: Echo {echo * 1000:.0f} ms, key shown "
                f"after {key * 1000:.0f} ms")

    def wait(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        start = time.monotonic()
        got = self.s.amiga_wait_window(TITLE, timeout=5)
        assert got.startswith("window") and TITLE in got, got
        quick = time.monotonic() - start
        start = time.monotonic()
        none = self.s.amiga_wait_window("no such window title here", timeout=3)
        took = time.monotonic() - start
        assert none.startswith("timeout") and 2.5 < took < 12, (none, took)
        gone = self.s.amiga_wait_text("no such text anywhere 4711", timeout=2, gone=True)
        assert "gone" in gone, gone
        return f"window found in {quick:.1f} s, timeout after {took:.1f} s"

    def steps(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        self._shell_active()
        out = self.s.amiga_do([{"type": f"Echo steps-done >{DIR}/steps.txt\n", "settle": 0},
                               {"wait": 1},
                               {"exec": f"Type {DIR}/steps.txt"}], look="text")
        assert "step" not in out[0] or "failed" not in out[0], out[0]
        assert "steps-done" in out[0], out[0]
        changed = self.s.amiga_screenshot(changed=True)
        assert changed[0].startswith(("changed", "no change")), changed[0]
        return f"3 steps, look=text {len(out[1].splitlines())} lines; {changed[0][:60]}"

    def packing(self):
        from amigent import pack
        if not self._new():
            return "skip: amigentd before protocol 5"
        policy = pack.policy_for(self.session.host)
        before = policy.chosen
        data = random.Random(3).randbytes(20_000) + b"Workbench text that packs " * 2000
        results = {}
        try:
            for mode in ("off", "fast", "best"):
                policy.mode = mode
                start = time.monotonic()
                self.s._with_ctl(lambda: self.session.ctl.write_file(f"{DIR}/pack-{mode}.bin", data))
                back = self.s._with_ctl(lambda: self.session.ctl.read_file(f"{DIR}/pack-{mode}.bin"))
                out = self.s.amiga_exec(f"List {DIR}")
                results[mode] = time.monotonic() - start
                assert back == data, f"{mode}: the file came back different"
                assert f"pack-{mode}.bin" in out, out
        finally:
            policy.mode = before or "auto"
        auto = policy.describe()
        return (", ".join(f"{m} {t:.1f} s" for m, t in results.items()) +
                f"; auto picks {auto['from_amiga']} (Amiga packs {auto['amiga_packs_kbs']} KB/s, "
                f"line {auto['line_kbs']} KB/s)")

    def tree(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        self.s.amiga_mkdir(f"{DIR}/tree/sub")
        self.s.amiga_write_text(f"{DIR}/tree/sub/a.txt", "abc")
        entries = self.s._with_ctl(lambda: self.session.ctl.tree(f"{DIR}/tree", crc=True))
        names = {e["name"]: e for e in entries}
        import zlib
        assert names["sub/a.txt"]["crc"] == zlib.crc32(b"abc"), names
        assert names["sub"]["type"] == "DIR"
        return f"{len(entries)} entries with CRC in one answer"

    def install_undo(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        base = f"{DIR}/inst"
        self.s.amiga_mkdir(base)
        self.s.amiga_write_text(f"{base}/keep.txt", "same")
        self.s.amiga_write_text(f"{base}/change.txt", "old")
        self.s.amiga_write_text(f"{base}/gone.txt", "bye")
        name = f"regress{random.randint(100, 999)}"
        home = self.s.AMIGA_DIR
        self.s.AMIGA_DIR = f"{DIR}/home"
        try:
            self.s.amiga_install_begin(name, folders=base, system=False)
            self.s.amiga_write_text(f"{base}/new.txt", "new")
            self.s.amiga_write_text(f"{base}/change.txt", "changed!")
            self.s.amiga_delete(f"{base}/gone.txt")
            ended = self.s.amiga_install_end(name)
            assert "1 added, 1 changed, 1 removed" in ended, ended
            undone = self.s.amiga_install_undo(name)
            assert "taken back" in undone and "except" not in undone, undone
        finally:
            self.s.AMIGA_DIR = home
        assert self.s.amiga_read_text(f"{base}/change.txt") == "old"
        assert self.s.amiga_read_text(f"{base}/gone.txt") == "bye"
        assert "new.txt" not in self.s.amiga_list(base)
        return f"added, changed and removed, then all taken back ({name})"

    def debug(self):
        if not self._new():
            return "skip: amigentd before protocol 5"
        self.s.amiga_debug_log()  # what is old
        if not self.args.kprintf:
            said = self.s.amiga_debug_log()
            return f"skip: no --kprintf program; debug log answers ({said[:40]!r})"
        report = self.s.amiga_run(self.args.kprintf)
        assert "rc=0" in report and "hello from kprintf" in report, report
        return "amiga_run: rc and kprintf output reported"

    def clipboard(self):
        old = self.s.amiga_clipboard()
        try:
            self.s.amiga_clipboard("Grüße aus der Regression")
            assert self.s.amiga_clipboard() == "Grüße aus der Regression"
        finally:
            if old and not old.startswith(("the clipboard is empty", "the clipboard holds")):
                self.s.amiga_clipboard(old)
        return "set and read back, then restored"

    def notes(self):
        topic = "amigent-regress"
        self.s.amiga_note(topic, "a note for the regression")
        assert "a note for the regression" in self.s.amiga_notes(topic)
        assert "amigent-regress" in self.s.amiga_notes(search="regression")
        self.s.amiga_note(topic, remove="*")
        assert "no notes" in self.s.amiga_notes(topic)
        return "written, found, removed"

    def aminet(self):
        found = self.s.amiga_aminet_search("lha", limit=5)
        assert "/" in found, found
        if not self.args.aminet:
            return f"search: {found.splitlines()[0][:70]}; skip install (no --aminet)"
        said = self.s.amiga_aminet_install(self.args.aminet, f"{DIR}/aminet")
        assert "into" in said, said
        return said[:140]

    def tls(self):
        """Encrypted connections: several at once, then a broken handshake, then one more.

        amigentd makes each connection's SSL object in its own process (1.9.0); a
        failed handshake must leave the listener working and, from 1.9.0, its
        reason in T:amigent-tls.err. Four at once is what amigentd keeps: a fifth
        command channel takes the place of the one idle longest."""
        import socket
        import ssl
        from concurrent.futures import ThreadPoolExecutor

        from amigent import tls
        from amigent.channel import AmigaChannel, AmigaError
        host, port = self.session.ctl.host, self.args.port
        if not tls.wanted(host):
            return "skip: no certificate pinned for this Amiga, the commands go in plain"

        def one(_):
            channel = AmigaChannel(host, port, 60)
            try:
                try:
                    channel.connect()
                except AmigaError as e:  # an emulator's port forward takes connections slowly
                    if "Connection refused" not in str(e):
                        raise
                    time.sleep(0.5)
                    channel.connect()
                assert isinstance(channel._sock, ssl.SSLSocket), "the connection is not encrypted"
                assert channel.sysinfo().get("chip_total"), "no SYSINFO over TLS"
                return channel._sock.version()
            finally:
                channel.close()

        versions = set()
        for together in (1, 3, 4):
            with ThreadPoolExecutor(together) as pool:
                versions |= set(pool.map(one, range(together)))
        err = "T:amigent-tls.err"
        there_before = err in self.s.amiga_list("T:")
        address = tls.roster.address(host)
        with socket.create_connection((address, port + 1), 20) as raw:
            raw.settimeout(20)
            raw.sendall(b"GET / HTTP/1.0\r\n\r\n")  # no TLS at all: the handshake must fail
            try:
                while raw.recv(4096):
                    pass
            except OSError:
                pass  # a reset is a fine answer to rubbish
        after = one(0)
        detail = f"{', '.join(sorted(versions))}: 1, 3 and 4 at once, then rubbish refused, then {after} again"
        if there_before:
            return detail + f"; {err} was already there, left alone"
        where = self.s._with_ctl(lambda: self.session.ctl.sysinfo()).get("self", "") or "C:amigentd"
        said = self.s.amiga_exec(f'Version "{where}"')
        if "amigentd 1." in said and tuple(int(x) for x in said.split("amigentd ")[1].split()[0].split(".")[:2]) < (1, 9):
            return detail + f"; amigentd before 1.9.0 keeps no {err}"
        why = self.s.amiga_read_text(err)
        self.s.amiga_delete(err)
        assert "ssl=" in why, f"{err}: {why!r}"
        return detail + f"; {err}: {why.strip()[:60]}"

    def pointer(self):
        if not self.args.pointer:
            return "skip: no --pointer test program given"
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "pointer_test.py"),
                               self.args.host, str(self.args.port), self.args.pointer],
                              capture_output=True, text=True, timeout=600)
        last = (done.stdout.strip().splitlines() or ["no output"])[-1]
        assert done.returncode == 0, done.stdout[-500:] + done.stderr[-500:]
        return last


ORDER = ["status", "version", "exec", "missing_volume", "job", "live_output", "loaded", "memory",
         "journal", "tasks", "trace", "probes", "state", "gurus", "screen_diff", "emulator", "files", "staged", "screen", "open_shell",
         "drag_measure", "typing", "ui", "hold", "arexx", "screen_text", "monitor_text", "paint", "wait", "steps", "packing", "tree",
         "install_undo", "debug", "clipboard", "notes", "aminet", "pause", "takeover", "tls", "pointer",
         "close_shell"]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("host")
    p.add_argument("--port", type=int, default=6801)
    p.add_argument("--rexx", default="")
    p.add_argument("--report")
    p.add_argument("--only", type=lambda v: set(v.split(",")))
    p.add_argument("--pointer", default="")
    p.add_argument("--kprintf", default="")
    p.add_argument("--aminet", default="")
    p.add_argument("--trace", default="")
    p.add_argument("--paint", default="")
    p.add_argument("--hooks", action="store_true",
                   help="fail the text and debug checks on an amigentd without those hooks")
    args = p.parse_args()
    run = Run(setup(args), args)
    print(f"Amigent regression against {args.host}:{args.port}, {time.strftime('%Y-%m-%d %H:%M')}")
    native = run.native_os4()
    for name in ORDER:
        missing = NOT_ON_OS4.get(name) if native else None
        hooks = "" if missing else run.without_hooks(name)
        run.check(name, (lambda why=missing: f"skip: native AmigaOS 4 build, {why}") if missing
                  else (lambda why=hooks: why) if hooks else getattr(run, name))
    failed = [r for r in run.results if r[0] == "FAIL"]
    summary = (f"{sum(r[0] == 'PASS' for r in run.results)} passed, {len(failed)} failed, "
               f"{sum(r[0] == 'SKIP' for r in run.results)} skipped")
    print(summary)
    if args.report:
        lines = [f"# Regression {args.host}:{args.port}, {time.strftime('%Y-%m-%d %H:%M')}", "",
                 summary, "", "| result | check | s | detail |", "|---|---|---|---|"]
        lines += [f"| {v} | {n} | {t:.1f} | {d.replace('|', '/')} |" for v, n, t, d in run.results]
        Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
