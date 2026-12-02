"""A test twin: a copy of an Amiga in WinUAE, made from what Amigent knows about it (#68).

The configuration comes from SYSINFO (CPU, FPU, chip and fast memory), the
front screen (a graphics card or the chipset) and a disk image (#65, read by
hdimage). The twin always runs on a working copy of the image in its own folder,
so the backup stays as it was; reset copies the backup again, discard removes
the twin. The Kickstart is a file the user names, or one read from their own
Amiga in a separate, explicit step; nothing is shipped or downloaded.

What a twin cannot be is said with it: expansion boards, a PiStorm and Emu68,
network and sound hardware, and the machine's real speed.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import struct
import subprocess
import time
from pathlib import Path

from . import hdimage, paths

ROM_BASE, ROM_SIZE = 0xF80000, 0x80000
STARTUP_FILES = ("S/Startup-Sequence", "S/User-Startup", "S/Network-Startup", "S/Startup-Network",
                 "WBStartup")  # WBStartup: a folder, its programs are compared as files
Z3_MOST = 1024  # MB of Zorro III fast memory WinUAE gives a 32-bit CPU
CHIP_MOST = 2 * 1024 * 1024


class TwinError(ValueError):
    pass


def folder(machine: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", machine) or "amiga"
    return paths.FOLDER / "twins" / safe


def kickstart_folder() -> Path:
    return paths.FOLDER / "kickstart"


# ---- the Kickstart ----------------------------------------------------------

def rom_checksum_ok(rom: bytes) -> bool:
    """A Kickstart's longs add up, with carry, to $FFFFFFFF."""
    total = 0
    for (v,) in struct.iter_unpack(">I", rom):
        total += v
        if total > 0xFFFFFFFF:
            total = (total & 0xFFFFFFFF) + 1
    return total == 0xFFFFFFFF


def rom_version(rom: bytes) -> str:
    """'47.115' from the ROM header (version and revision at offsets 12 and 14)."""
    if len(rom) < 16:
        return ""
    return f"{struct.unpack_from('>H', rom, 12)[0]}.{struct.unpack_from('>H', rom, 14)[0]}"


def trim_rom(rom: bytes) -> bytes:
    """A 256 KB ROM shows twice in the 512 KB window at $F80000; keep it once."""
    half = len(rom) // 2
    if len(rom) == ROM_SIZE and rom[:half] == rom[half:]:
        return rom[half:]
    return rom


def save_kickstart(machine: str, rom: bytes) -> Path:
    rom = trim_rom(rom)
    if len(rom) not in (0x40000, 0x80000) or rom[:2] not in (b"\x11\x11", b"\x11\x14"):
        raise TwinError("what was read at $F80000 does not look like a Kickstart ROM")
    if not rom_checksum_ok(rom):
        raise TwinError("the Kickstart read from the Amiga fails its checksum (a patched or "
                        "remapped ROM?); name a ROM file instead")
    out = kickstart_folder() / f"{folder(machine).name}-{rom_version(rom)}.rom"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(rom)
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return out


def known_kickstart(machine: str) -> Path | None:
    found = sorted(kickstart_folder().glob(f"{folder(machine).name}-*.rom")) \
        if kickstart_folder().is_dir() else []
    return found[-1] if found else None


# ---- the configuration ------------------------------------------------------

def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def hardware(info: dict, screen: dict | None = None) -> dict:
    """CPU, FPU, memory and graphics for WinUAE from SYSINFO and the front screen."""
    cpu = _int(info.get("cpu"), 68020)
    notes = []
    if cpu == 68080:
        notes.append("a 68080 (Apollo) becomes a 68060; its own instructions and SAGA are missing")
        cpu = 68060
    if cpu not in (68000, 68010, 68020, 68030, 68040, 68060):
        cpu = 68020
    flags = _int(info.get("attn_flags"))
    fpu = 0
    if cpu in (68040, 68060) and flags & 0x40:  # AFF_FPU40
        fpu = cpu
    elif flags & 0x20:  # AFF_68882
        fpu = 68882
    elif flags & 0x10:  # AFF_68881
        fpu = 68881
    chip = _int(info.get("chip_total"), 2 * 1024 * 1024)
    chip = max(512 * 1024, min(CHIP_MOST, chip))
    fast_mb = _int(info.get("fast_total")) // (1024 * 1024)
    if cpu <= 68010:
        fast_mb, z3 = min(fast_mb, 8), 0
    else:
        z3 = fast_mb
        if z3 > Z3_MOST:
            notes.append(f"{fast_mb} MB fast memory become {Z3_MOST} MB")
            z3 = Z3_MOST
        fast_mb = 0
    rtg = bool(screen and screen.get("rtg"))
    return {"cpu": cpu, "fpu": fpu, "chip": chip, "fast_mb": fast_mb, "z3_mb": z3,
            "chipset": "aga" if cpu >= 68020 else "ecs_agnus", "rtg": rtg,
            "screen": (screen or {}), "notes": notes}


def hardfile_line(unit: int, host_path: str, part: hdimage.Partition | None,
                  whole_disk: bool) -> str:
    """One hardfile2 line: a whole disk lets WinUAE read the RDB, a partition gets a geometry."""
    if whole_disk:
        return f"hardfile2=rw,DH{unit}:{host_path},0,0,0,512,0,,uae{unit}"
    bs = part.block_size if part else 512
    return f"hardfile2=rw,{part.name if part else f'DH{unit}'}:{host_path},32,1,2,{bs},0,,uae{unit}"


def config(name: str, hw: dict, kickstart: str, hardfiles: list[str]) -> str:
    """The .uae text for WinUAE."""
    lines = [f"config_description=Amigent twin of {name}", "config_hardware=true", "config_host=true",
             "use_gui=no", f"kickstart_rom_file={kickstart}", f"chipset={hw['chipset']}",
             f"cpu_type={hw['cpu']}", f"cpu_model={hw['cpu']}",
             "cpu_compatible=false", "cpu_cycle_exact=false", "cpu_speed=max"]
    if hw["cpu"] >= 68020:
        lines += ["cpu_24bit_addressing=false", "cachesize=16384"]
    if hw["fpu"]:
        lines.append(f"fpu_model={hw['fpu']}")
    lines.append(f"chipmem_size={hw['chip'] // (512 * 1024)}")
    if hw["fast_mb"]:
        lines.append(f"fastmem_size={hw['fast_mb']}")
    if hw["z3_mb"]:
        lines.append(f"z3mem_size={hw['z3_mb']}")
    if hw["rtg"]:
        lines += ["gfxcard_type=ZorroIII", "gfxcard_size=32"]
        scr = hw["screen"]
        if scr.get("width") and scr.get("height"):
            lines += [f"gfx_width_windowed={scr['width']}", f"gfx_height_windowed={scr['height']}"]
    lines += ["bsdsocket_emu=true", "nr_floppies=1", "floppy0="]
    lines += hardfiles
    return "\n".join(lines) + "\n"


def limits(info: dict, hw: dict) -> list[str]:
    """What this twin does not have of the real machine; said with every result."""
    out = ["no expansion boards: accelerator and graphics card firmware, sound cards (AmiGUS, "
           "Toccata...), PowerPC boards and their drivers are missing or replaced",
           "no network hardware: the copy's own TCP/IP setup will not find its interface; "
           "WinUAE's bsdsocket emulation stands in for programs that only need sockets",
           "speed and timing are the emulator's, not the machine's"]
    if info.get("emu68") == "1":
        out.insert(0, "a PiStorm with Emu68 is not emulated: no Pi, no VideoCore graphics, "
                      "no Pi WiFi, no Emu68 JIT or its options; the copy runs a WinUAE 680x0")
    if hw["rtg"]:
        out.append("the graphics card is WinUAE's (uaegfx); screen modes of the real card's "
                   "driver need setting again in the copy")
    return out + hw["notes"]


# ---- the twin folder ------------------------------------------------------

def state(machine: str) -> dict:
    p = folder(machine) / "twin.json"
    if not p.is_file():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _save_state(machine: str, data: dict) -> None:
    p = folder(machine) / "twin.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    manifest = Path(str(src) + ".json")
    if manifest.is_file():
        shutil.copyfile(manifest, Path(str(dst) + ".json"))


def create(machine: str, name: str, info: dict, screen: dict | None, image: str, kickstart: str,
           host_path=lambda p: p) -> dict:
    """Working copy of the image and the .uae file in the twin folder; nothing starts yet."""
    src = Path(image).expanduser()
    if not src.is_file():
        raise TwinError(f"{src} is not a file on this PC")
    rom = Path(kickstart).expanduser() if kickstart else known_kickstart(machine)
    if rom is None:
        raise TwinError("which Kickstart? kickstart= a ROM file of yours, or "
                        "amiga_twin(action='read_kickstart') reads it from this Amiga first")
    if not rom.is_file():
        raise TwinError(f"{rom} is not a file on this PC")
    with hdimage.Image(src) as img:
        parts = img.partitions
        whole = any(p.source == "rdb" for p in parts) or (
            img.manifest is not None and img.manifest.get("scope") == "disk")
        floppy = all(p.source == "floppy" for p in parts)
    if floppy:
        raise TwinError("that is a floppy image; a twin needs the system's hard disk image")
    here = folder(machine)
    if running(machine):
        raise TwinError("the twin runs; amiga_twin(action='stop') first")
    work = here / ("work" + (src.suffix or ".hdf"))
    _copy(src, work)
    hw = hardware(info, screen)
    line = hardfile_line(0, host_path(str(work)), None if whole else parts[0], whole)
    cfg = here / "twin.uae"
    cfg.write_text(config(name, hw, host_path(str(rom)), [line]), encoding="utf-8")
    data = {"original": str(src), "work": str(work), "config": str(cfg), "kickstart": str(rom),
            "created": time.strftime("%Y-%m-%d %H:%M:%S"), "hardware": {k: v for k, v in hw.items()
                                                                        if k != "screen"},
            "limits": limits(info, hw)}
    _save_state(machine, data)
    return data


def reset(machine: str) -> dict:
    if running(machine):
        raise TwinError("the twin runs; amiga_twin(action='stop') first")
    data = state(machine)
    if not data:
        raise TwinError("there is no twin of this Amiga; amiga_twin(action='create') makes one")
    _copy(Path(data["original"]), Path(data["work"]))
    data["reset"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_state(machine, data)
    return data


def discard(machine: str) -> bool:
    stop(machine)
    _started.pop(machine, None)
    here = folder(machine)
    if not here.is_dir():
        return False
    shutil.rmtree(here)
    return True


# ---- running it ---------------------------------------------------------

_running: dict[str, subprocess.Popen] = {}
_started: dict[str, float] = {}  # time.monotonic() when WinUAE was started


def start(machine: str, winuae: str, host_path=lambda p: p, popen=subprocess.Popen) -> int:
    data = state(machine)
    if not data:
        raise TwinError("there is no twin of this Amiga; amiga_twin(action='create') makes one")
    old = _running.get(machine)
    if old and old.poll() is None:
        raise TwinError(f"the twin runs already (pid {old.pid})")
    proc = popen([winuae, "-f", host_path(data["config"]), "-s", "use_gui=no"],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _running[machine] = proc
    _started[machine] = time.monotonic()
    data["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data.pop("booted", None)
    _save_state(machine, data)
    return proc.pid


def running(machine: str) -> int | None:
    proc = _running.get(machine)
    return proc.pid if proc and proc.poll() is None else None


def stop(machine: str) -> int | None:
    proc = _running.pop(machine, None)
    if not proc or proc.poll() is not None:
        return None
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return proc.pid


# ---- booting and what got loaded --------------------------------------------

def wait_boot(machine: str, probe, timeout: float, clock=None, sleep=None):
    """Seconds from WinUAE's start to the first answer of the copy's amigentd, and probe's result.

    probe() returns something once amigentd answers and raises OSError (or returns
    None) while it does not. (None, None) when the time runs out first."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    if not running(machine):
        raise TwinError("the twin is not running; amiga_twin(action='start') first")
    began = _started.get(machine, clock())
    deadline = clock() + max(0.0, timeout)
    while True:
        try:
            said = probe()
        except OSError:
            said = None
        if said is not None:
            seconds = round(clock() - began, 1)
            data = state(machine)
            if "booted" not in data:
                data["booted"] = seconds
                data.setdefault("boot_times", []).append(seconds)
                _save_state(machine, data)
            return data["booted"], said
        if clock() >= deadline or not running(machine):
            return None, None
        sleep(2)


def loaded_names(lines: list[str]) -> dict[str, str]:
    """LOADED lines as {'library exec.library': '47.5', 'resident ...': '47'}."""
    from . import memory
    found = memory.parse(lines)
    out = {}
    for lib in found.libraries:
        out[f"{memory.KINDS[lib.kind]} {lib.name}"] = f"{lib.version}.{lib.revision}"
    for res in found.residents:
        out[f"resident {res.name}"] = str(res.version)
    for hunk in found.hunks:
        if hunk.number == 0:
            out[f"program {hunk.command or hunk.task}"] = ""
    return out


def note_loaded(machine: str, names: dict[str, str]) -> str:
    """Keep the first look after the twin's first boot as the baseline; '' or what changed since."""
    data = state(machine)
    if "loaded_baseline" not in data:
        data["loaded_baseline"] = names
        _save_state(machine, data)
        return ""
    return "\n".join(loaded_diff(data["loaded_baseline"], names))


def loaded_diff(before: dict[str, str], after: dict[str, str]) -> list[str]:
    lines = []
    for k in sorted(set(before) | set(after), key=str.lower):
        if k not in before:
            lines.append(f"+ {k} {after[k]}".rstrip())
        elif k not in after:
            lines.append(f"- {k} {before[k]}".rstrip())
        elif before[k] != after[k]:
            lines.append(f"~ {k} {before[k]} -> {after[k]}")
    return lines


# ---- what changed in the copy ---------------------------------------------

ASSIGN = re.compile(r"^\s*(?:C:)?Assign\s+(.*)$", re.IGNORECASE)


def assigns(text: str) -> list[str]:
    return [" ".join(m.group(1).split()) for line in text.splitlines() if (m := ASSIGN.match(line))]


def _text(vol: hdimage.Volume, path: str) -> str | None:
    try:
        e = vol.lookup(path)
    except hdimage.ImageError:
        return None
    if e.kind != "file":
        return None
    return vol.read(e).decode("iso-8859-1")


def diff(machine: str) -> list[str]:
    """Files, startup scripts and assigns: the working copy against the backup it came from."""
    data = state(machine)
    if not data:
        raise TwinError("there is no twin of this Amiga")
    if running(machine):
        lines = ["Note: the twin still runs; files it has not written out yet are missing below."]
    else:
        lines = []
    with hdimage.Image(data["original"]) as old, hdimage.Image(data["work"]) as new:
        for part in old.partitions:
            if not hdimage.readable(part.dostype):
                lines.append(f"{part.name}: {part.fs} is not read yet, not compared")
                continue
            try:
                a, b = old.volume(part.name), new.volume(part.name)
                changes = hdimage.compare(hdimage.snapshot(a), hdimage.snapshot(b))
            except hdimage.ImageError as e:
                lines.append(f"{part.name}: {e}")
                continue
            lines += [f"{part.name}:"] + ["  " + x for x in hdimage.report(changes, "the backup", "the twin")]
            for path in STARTUP_FILES:
                was, now = _text(a, path), _text(b, path)
                if was == now or (was is None and now is None):
                    continue
                lines.append(f"  {path}:")
                lines += ["    " + x.rstrip("\n") for x in difflib.unified_diff(
                    (was or "").splitlines(), (now or "").splitlines(), "backup", "twin", lineterm="", n=1)]
                gone = [x for x in assigns(was or "") if x not in assigns(now or "")]
                new_ = [x for x in assigns(now or "") if x not in assigns(was or "")]
                if gone or new_:
                    lines.append("  assigns: " + ", ".join([f"+ {x}" for x in new_] + [f"- {x}" for x in gone]))
    times = data.get("boot_times") or []
    if times:
        lines.append("time to boot (to amigentd's first answer): " + ", ".join(f"{t} s" for t in times)
                     + (" (first, ..., last)" if len(times) > 1 else ""))
    else:
        lines.append("time to boot: not measured; amiga_twin(action='boot') after a start measures it")
    return lines
