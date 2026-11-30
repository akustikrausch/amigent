"""Opt-in native update test on a disposable copy of a bootable AmigaOS drawer.

Set AMIGENT_TEST_UAE, AMIGENT_TEST_ROM, AMIGENT_TEST_SYSTEM and
AMIGENT_TEST_DAEMON (candidate built from this checkout) to run it.
"""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import time

import pytest

from amigent import setup
from amigent.channel import AmigaChannel


@pytest.mark.parametrize("outcome", ["new", "old", "saved"])
def test_native_update(tmp_path, monkeypatch, capsys, outcome):
    settings = [os.environ.get("AMIGENT_TEST_" + key) for key in ("UAE", "ROM", "SYSTEM", "DAEMON")]
    if not all(settings):
        pytest.skip("requires the opt-in scratch AmigaOS guest")
    uae, rom, template, binary = settings
    system = tmp_path / "System"
    shutil.copytree(template, system)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    key = secrets.token_hex(32)
    monkeypatch.setenv("AMIGENT_KEY", key)
    monkeypatch.setenv("AMIGENT_TLS", "off")
    (system / "S/amigent.key").write_text("wrong-default-key\n")
    (system / "S/update key").write_text(key + "\n")
    args = f'PORT {port} KEY "S:update key" QUIET'
    startup = next((p for p in (system / "S").iterdir() if p.name.lower() == "user-startup"),
                   system / "S/User-Startup")
    startup.write_text(f"Run >NIL: C:amigentd {args}\n")
    (system / "S/Startup-Sequence").write_text(
        "FailAt 21\nMakeDir RAM:T RAM:ENV\nAssign T: RAM:T\nAssign ENV: RAM:ENV\n"
        "Assign ENVARC: SYS:Prefs/Env-Archive\nPath SYS:Rexxc SYS:System ADD\n"
        f"Run >NIL: SYS:System/RexxMast\nStack 65536\nC:amigentd {args} >SYS:daemon-output\nEcho $RC >SYS:daemon-exit\nEndCLI >NIL:\n")
    installed = setup.AMIGA / "bin/amigentd"
    shutil.copy2(installed, system / "C/amigentd")
    (system / "C/amigentd").chmod(0o755)
    package = tmp_path / "package"
    shutil.copytree(setup.AMIGA, package)
    shutil.copyfile(binary, package / "bin/amigentd")
    monkeypatch.setattr(setup, "AMIGA", package)
    config = tmp_path / "guest.uae"
    config.write_text(f"use_gui=no\nkickstart_rom_file={rom}\ncpu_model=68020\n"
                      "cpu_24bit_addressing=false\ncpu_speed=max\nchipset=aga\nchipmem_size=4\n"
                      f"z3mem_size=32\nsound_output=none\nbsdsocket_emu=true\n"
                      f"filesystem2=rw,DH0:System:{system},0\nuaehf0=dir,rw,DH0:System:{system},0\n")

    class Guest(AmigaChannel):
        def __init__(self, host, port=port, **kwargs):
            kwargs.setdefault("address", "127.0.0.1")
            super().__init__(host, port=port, **kwargs)

        def write_file(self, path, data, append=False):
            if path.endswith(".ack") and outcome != "new":
                if outcome == "saved":
                    # Remove Copy only after the live swap. Rollback must start
                    # the saved executable even when the copy command fails.
                    self.rename("C:Copy", "C:guest-copy")
                data = b"rollback"
            super().write_file(path, data, append)

    monkeypatch.setattr(setup, "AmigaChannel", Guest)
    ch = Guest("127.0.0.1", timeout=2)
    with (tmp_path / "uae.log").open("wb") as log:
        proc = subprocess.Popen([uae, "-f", str(config)], stdout=log, stderr=log,
                                env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
        try:
            for _ in range(45):
                assert proc.poll() is None
                try:
                    ch.connect()
                    break
                except setup.AmigaError:
                    if (system / "daemon-exit").exists():
                        pytest.fail((system / "daemon-output").read_text("latin1"))
                    time.sleep(1)
            assert ch.sysinfo()
            ch.close()
            assert setup.update("127.0.0.1", None, force=True) == int(outcome != "new")
            ch.connect()
            assert ch.sysinfo()
            active = ch.read_file("C:amigentd")
            if outcome == "old":
                assert active == installed.read_bytes()
            else:
                assert active == Path(binary).read_bytes()
            if outcome == "saved":
                assert "Running the saved executable" in capsys.readouterr().out
                saved, = (system / "C").glob("ag-*.old")
                assert saved.read_bytes() == installed.read_bytes()
        finally:
            ch.close()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
