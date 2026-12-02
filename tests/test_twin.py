"""Disk image tools (#67) and the test twin (#68), with made-up images and no WinUAE."""

import os
import struct
import zlib
from types import SimpleNamespace

import pytest

from amigent import hdimage, server, twin
from amigent.errors import AmigaError
from diskimages import Volume, rdb_disk

DAY = (17500, 600, 0)


def system_disk(user_startup=b"Assign Foo: SYS:Foo\n", extra=None):
    v = Volume(1, 1760, 512, "System")
    s = v.mkdir(v.root, "S", DAY)
    v.add(s, "Startup-Sequence", b"C:SetPatch\nExecute S:User-Startup\n", DAY)
    v.add(s, "User-Startup", user_startup, DAY, comment="mine", protection=0x40)
    c = v.mkdir(v.root, "C", DAY)
    v.add(c, "Tool", b"tool v1", DAY)
    for name, body in (extra or {}).items():
        v.add(c, name, body, DAY)
    return rdb_disk([("DH0", 0x444F5301, v.bytes())])


@pytest.fixture
def backup(tmp_path):
    path = tmp_path / "A1200.hdf"
    path.write_bytes(system_disk())
    return path


def test_list_shows_partitions_files_and_searches(backup):
    said = server.amiga_image_list(str(backup))
    assert 'DH0: FFS' in said and 'volume "System"' in said and "S/User-Startup" not in said
    said = server.amiga_image_list(str(backup), folder="S")
    assert "-s--rwed 2025-11-30 10:00:00  User-Startup  ; mine" in said
    said = server.amiga_image_list(str(backup), pattern="#?Startup#?")
    assert "S/Startup-Sequence" in said and "S/User-Startup" in said and "C/Tool" not in said
    with pytest.raises(AmigaError, match="not in DH0"):
        server.amiga_image_list(str(backup), folder="Nope")


def test_get_writes_files_with_their_date_and_never_overwrites_another(backup, tmp_path):
    out = tmp_path / "out"
    said = server.amiga_image_get(str(backup), "System:S/User-Startup", local_folder=str(out))
    f = out / "User-Startup"
    assert f.read_bytes() == b"Assign Foo: SYS:Foo\n"
    assert "comment 'mine'" in said and "-s--rwed" in said
    assert f"{zlib.crc32(f.read_bytes()):08x}" in said
    assert int(os.path.getmtime(f)) == int(__import__("datetime").datetime(2025, 11, 30, 10, 0).timestamp())
    said = server.amiga_image_get(str(backup), "S", local_folder=str(out))
    assert (out / "S" / "Startup-Sequence").is_file()
    f.write_bytes(b"changed here")
    said = server.amiga_image_get(str(backup), "S/User-Startup", local_folder=str(out))
    assert "not overwritten" in said and f.read_bytes() == b"changed here"


def test_get_defaults_to_amigents_folder(backup, private_config):
    server.amiga_image_get(str(backup), "C/Tool")
    assert (private_config / "images" / "A1200" / "DH0" / "Tool").read_bytes() == b"tool v1"


class TreeAmiga:
    """TREE as amigentd answers it, for a changed system."""

    def __init__(self, files):
        self.files, self.asked = files, []

    def tree(self, path, crc=False, most=0):
        self.asked.append((path, crc))
        out = []
        for name, body in self.files.items():
            if body is None:
                out.append({"type": "DIR", "name": name, "size": 0, "protection": "00000000",
                            "date": "2025-11-30 10:00:00"})
            else:
                e = {"type": "FILE", "name": name, "size": len(body), "protection": "00000000",
                     "date": "2025-12-01 10:00:00"}
                if crc:
                    e["crc"] = zlib.crc32(body)
                out.append(e)
        return out


def test_compare_with_the_amiga_now(backup, machine_session, monkeypatch):
    amiga = TreeAmiga({"S": None, "S/Startup-Sequence": b"C:SetPatch\nExecute S:User-Startup\n",
                       "C": None, "C/Tool": b"tool v2", "C/New": b"new"})
    monkeypatch.setattr(machine_session, "ctl", amiga)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    said = server.amiga_image_compare(str(backup))
    assert amiga.asked == [("System:", True)]
    assert said.startswith("1 new, 1 changed, 1 removed")
    assert "  C/New" in said and "C/Tool: content" in said and "  S/User-Startup" in said
    assert "amiga_replace_file(that file, 'System:C/Tool'" in said
    said = server.amiga_image_compare(str(backup), amiga_path="Work:Copy", crc=False)
    assert amiga.asked[-1] == ("Work:Copy", False)
    assert "C/Tool: size 7 -> 7" not in said and "C/Tool: date" in said


def test_diff_of_two_backups(backup, tmp_path):
    newer = tmp_path / "later.hdf"
    newer.write_bytes(system_disk(b"Assign Foo: SYS:Bar\n", {"Patch": b"p"}))
    said = server.amiga_image_diff(str(backup), str(newer))
    assert said.startswith("1 new, 1 changed, 0 removed")
    assert "C/Patch" in said and "S/User-Startup: content" in said


def test_image_tools_need_no_amiga():
    for name in ("amiga_image_list", "amiga_image_get", "amiga_image_diff"):
        assert name in server.UNTARGETED
    assert "amiga_image_compare" not in server.UNTARGETED


# ---- the twin -------------------------------------------------------------

def rom(version=47, revision=115, size=0x80000):
    data = bytearray(size)
    data[:4] = b"\x11\x14\x4e\xf9" if size == 0x80000 else b"\x11\x11\x4e\xf9"
    struct.pack_into(">HH", data, 12, version, revision)
    total = 0
    for (v,) in struct.iter_unpack(">I", bytes(data)):
        total += v
        if total > 0xFFFFFFFF:
            total = (total & 0xFFFFFFFF) + 1
    struct.pack_into(">I", data, size - 24, 0xFFFFFFFF - total)  # the checksum long
    assert twin.rom_checksum_ok(bytes(data))
    return bytes(data)


SYSINFO = {"cpu": "68040", "attn_flags": str(0x40 | 0x0F), "chip_total": str(2 * 1024 * 1024),
           "fast_total": str(860 * 1024 * 1024), "emu68": "1", "kickstart": "47.115"}


def test_hardware_from_sysinfo():
    hw = twin.hardware(SYSINFO, {"rtg": True, "width": 1920, "height": 1080})
    assert (hw["cpu"], hw["fpu"], hw["chip"], hw["z3_mb"], hw["rtg"]) == (68040, 68040, 2 << 20, 860, True)
    cfg = twin.config("A1200", hw, "C:\\roms\\ks.rom", ["hardfile2=rw,DH0:x,0,0,0,512,0,,uae0"])
    for line in ("cpu_type=68040", "fpu_model=68040", "chipmem_size=4", "z3mem_size=860",
                 "kickstart_rom_file=C:\\roms\\ks.rom", "gfxcard_type=ZorroIII", "chipset=aga",
                 "hardfile2=rw,DH0:x,0,0,0,512,0,,uae0", "bsdsocket_emu=true"):
        assert line in cfg.splitlines()
    a500 = twin.hardware({"cpu": "68000", "attn_flags": "0", "chip_total": str(512 << 10),
                          "fast_total": str(512 << 10)})
    cfg = twin.config("A500", a500, "k.rom", [])
    assert "cpu_type=68000" in cfg and "chipset=ecs_agnus" in cfg and "fpu_model" not in cfg
    assert "z3mem_size" not in cfg and "chipmem_size=1" in cfg
    big = twin.hardware({"cpu": "68080", "fast_total": str(2000 << 20)})
    assert big["cpu"] == 68060 and big["z3_mb"] == 1024 and len(big["notes"]) == 2


def test_limits_name_the_pistorm():
    said = twin.limits(SYSINFO, twin.hardware(SYSINFO, {"rtg": True}))
    assert any("PiStorm" in x for x in said) and any("network" in x for x in said)
    assert any("uaegfx" in x for x in said)


def test_kickstart_read_from_the_amiga_is_checked_and_kept_on_this_pc(machine_session, monkeypatch,
                                                                      private_config):
    data = rom()
    read = []

    class Amiga:
        def peek(self, address, size):
            read.append(address)
            off = address - twin.ROM_BASE
            return data[off:off + size]

    monkeypatch.setattr(machine_session, "ctl", Amiga())
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    said = server.amiga_twin("read_kickstart")
    assert "Kickstart 47.115 saved" in said and len(read) == 8
    saved = list((private_config / "kickstart").glob("*.rom"))
    assert len(saved) == 1 and saved[0].read_bytes() == data
    small = rom(34, 5, 0x40000)
    assert twin.trim_rom(small + small) == small
    with pytest.raises(twin.TwinError, match="checksum"):
        twin.save_kickstart("x", data[:100] + b"\x01" + data[101:])
    with pytest.raises(twin.TwinError, match="does not look like"):
        twin.save_kickstart("x", bytes(0x80000))


@pytest.fixture
def made(backup, machine_session, monkeypatch, tmp_path):
    ks = tmp_path / "kick.rom"
    ks.write_bytes(rom())
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(sysinfo=lambda: dict(SYSINFO)))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "_screens_or_none", lambda: [{"rtg": True, "front": True,
                                                               "width": 1920, "height": 1080}])
    monkeypatch.setattr(server, "_host_path", lambda p: "W:" + p)
    started = []

    class Proc:
        pid = 4242
        alive = True

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.alive = False

        def wait(self, t=None):
            return 0

    def popen(args, **kw):
        started.append(args)
        return Proc()

    monkeypatch.setattr(twin.subprocess, "Popen", popen)
    monkeypatch.setattr(twin, "start", lambda m, w, h, popen=popen, _s=twin.start: _s(m, w, h, popen))
    monkeypatch.setattr(server, "_winuae", lambda: "winuae64.exe")
    twin._running.clear()
    said = server.amiga_twin("create", image=str(backup), kickstart=str(ks))
    return SimpleNamespace(said=said, started=started, backup=backup, name=server._amiga_name())


def test_create_writes_a_config_on_a_copy(made, private_config):
    assert "twin ready" in made.said and "PiStorm" in made.said and "68040 with 68040 FPU" in made.said
    data = twin.state(made.name)
    cfg = open(data["config"]).read()
    assert f"hardfile2=rw,DH0:W:{data['work']},0,0,0,512,0,,uae0" in cfg
    assert "kickstart_rom_file=W:" in cfg and "gfx_width_windowed=1920" in cfg
    assert data["work"] != str(made.backup)
    assert open(data["work"], "rb").read() == made.backup.read_bytes()
    assert str(private_config) in data["work"]


def test_create_needs_a_kickstart_and_a_hard_disk(backup, machine_session, monkeypatch, tmp_path):
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(sysinfo=lambda: dict(SYSINFO)))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server, "_screens_or_none", lambda: [])
    with pytest.raises(AmigaError, match="which Kickstart"):
        server.amiga_twin("create", image=str(backup))
    ks = tmp_path / "k.rom"
    ks.write_bytes(rom())
    floppy = tmp_path / "f.adf"
    floppy.write_bytes(Volume(1).bytes())
    with pytest.raises(AmigaError, match="floppy"):
        server.amiga_twin("create", image=str(floppy), kickstart=str(ks))


def test_start_stop_diff_reset_discard(made):
    said = server.amiga_twin("start")
    assert "pid 4242" in said and "It cannot be" in said
    assert made.started[0][:2] == ["winuae64.exe", "-f"] and made.started[0][2].startswith("W:")
    with pytest.raises(AmigaError, match="runs already"):
        server.amiga_twin("start")
    with pytest.raises(AmigaError, match="stop"):
        server.amiga_twin("reset")
    assert '"running": true' in server.amiga_twin("status")
    assert "ended" in server.amiga_twin("stop")

    # the agent worked on the twin: a changed User-Startup and a new command
    data = twin.state(made.name)
    with open(data["work"], "wb") as f:
        f.write(system_disk(b"Assign Foo: SYS:Foo\nAssign Libs: SYS:MoreLibs ADD\n", {"NewTool": b"n"}))
    said = server.amiga_twin("diff")
    assert "1 new, 1 changed, 0 removed" in said
    assert "+Assign Libs: SYS:MoreLibs ADD" in said
    assert "assigns: + Libs: SYS:MoreLibs ADD" in said
    assert "time to boot: not measured" in said and "what got loaded: not compared" in said

    assert "fresh copy" in server.amiga_twin("reset")
    assert open(data["work"], "rb").read() == made.backup.read_bytes()
    assert "0 new, 0 changed, 0 removed" in server.amiga_twin("diff")
    assert "removed" in server.amiga_twin("discard")
    assert made.backup.is_file() and not os.path.exists(data["work"])
    assert "no twin" in server.amiga_twin("status")


LOADED_1 = ["L\texec.library\t47\t5\t20\t00000400\t0\t0", "D\tscsi.device\t47\t3\t1\t00001000\t0\t0",
            "M\tbsdsocket.library\t4\t00f00000\t00f00100"]
LOADED_2 = ["L\texec.library\t47\t5\t20\t00000400\t0\t0", "D\tscsi.device\t47\t4\t1\t00001000\t0\t0",
            "L\tnew.library\t1\t0\t1\t00002000\t0\t0"]


def test_boot_time_and_what_got_loaded(made, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(twin.time, "monotonic", lambda: clock[0])
    server.amiga_twin("start")
    answers = iter([None, None, ("ok", LOADED_1)])

    def look(port=0):
        clock[0] += 20
        return next(answers)

    monkeypatch.setattr(server, "_twin_look", look)
    monkeypatch.setattr(twin.time, "sleep", lambda s: None)
    said = server.amiga_twin("boot", wait=300)
    assert "answered 60.0 s after" in said and "baseline" in said
    assert twin.state(made.name)["loaded_baseline"]["resident bsdsocket.library"] == "4"

    monkeypatch.setattr(server, "_twin_look", lambda port=0: ("ok", LOADED_2))
    said = server.amiga_twin("diff")
    assert "time to boot (to amigentd's first answer): 60.0 s" in said
    assert "+ library new.library 1.0" in said and "~ device scsi.device 47.3 -> 47.4" in said
    assert "- resident bsdsocket.library 4" in said


def test_boot_without_an_answer(made, monkeypatch):
    server.amiga_twin("start")
    clock = [0.0]

    def tick():
        clock[0] += 1
        return clock[0]

    monkeypatch.setattr(twin.time, "monotonic", tick)
    monkeypatch.setattr(twin.time, "sleep", lambda s: None)
    monkeypatch.setattr(server, "_twin_look", lambda port=0: None)
    assert "no answer" in server.amiga_twin("boot", wait=5)
    monkeypatch.setattr(server, "_twin_look", lambda port=0: ("said", ["amigentd refused the key"]))
    assert "refused the key" in server.amiga_twin("boot", wait=5)


def test_boot_needs_a_running_twin(made):
    with pytest.raises(AmigaError, match="not running"):
        server.amiga_twin("boot", wait=1)
