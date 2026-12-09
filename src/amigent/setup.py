"""One-shot installer, run from the PC once amigentd is up on the Amiga.

Usage: amigent-setup [HOST] [--home DIR] [--with-amigactld [--allow IP | --no-allow]]
       amigent-setup --update [HOST] [--home DIR]

Start `amigentd SETUP` on the Amiga first. This finds the machine, drops
amigentd and the scripts in place, hooks it into S:User-Startup and hands it a
key. amigentd does commands and files on its own; older versions of it, or
--with-amigactld, also pull amigactld from its project page and let it
accept only this PC.

--update swaps the amigentd that already runs for the one in this package, over
the usual key and TLS, with nobody at the Amiga. Should the new one not come up,
the Amiga starts the old one again.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import tempfile
from pathlib import Path
import sys
import time
import zlib

from . import __version__, machines, paths, roster, tls
from .amigentd import Amigentd, AmigentdError
from .channel import CHANNEL_PROTOCOL, AmigaChannel
from .daemons import (CPU_68000, CPU_68020, CPU_68080, Machine, available_names, choose,
                      consider_replacement, detect_cpu, embedded_version)
from .errors import AmigaError
from .legacy import (UNDO_ALLOW, allow_script, fetch_amigactld,  # noqa: F401 (allow_script: old address)
                     reach_amigactld, same_network, startup_script)
from .net import lan_address
from .paths import AMIGA
from . import secret
from .secret import new_key, own_key, save_key

SCRIPTS = ("amigent-repair", "amigent-scan", "menu-add.rexx")
AFF_68080 = 1 << 10  # exec's AttnFlags bit for the 68080 (AFB_68080 10 in ApolloOS's cpu_m68k.h)


def find_amiga() -> str | None:
    """Find the only amigentd on the local /24; require an address if ambiguous."""
    hits = machines.scan()
    if len(hits) > 1:
        print("Several Amigas found: " + ", ".join(hits) + ". Give setup an explicit address.")
        return None
    return hits[0] if hits else None


def run_script(link: Amigentd, text: str) -> None:
    link.put("T:amigent-step", text.encode("iso-8859-1"))
    run(link, "Execute T:amigent-step")


def run(link: Amigentd, command: str) -> None:
    code = link.run(command)
    if code > 5:
        raise SystemExit(f"Amiga said {code} to: {command}")


def apollo_os(info: dict | None = None, version_text: str = "") -> bool:
    """ApolloOS, as opposed to AmigaOS on the same Vampire.

    The public ApolloOS tree calls the system ApolloOS, its exec is version 51
    and sets the 68080 attention bit. AmigaOS on a Vampire runs exec 40 to 47
    and keeps the plain amigentd.
    """
    info = info or {}
    if info.get("os") == "ApolloOS" or "ApolloOS" in (version_text or ""):
        return True
    try:
        major = int(str(info.get("exec_version", "0")).split(".", 1)[0])
    except ValueError:
        major = 0
    try:
        flags = int(str(info.get("attn_flags", "0") or "0"), 0)
    except ValueError:
        flags = 0
    return major >= 51 and bool(flags & AFF_68080)


def _chosen(machine: Machine) -> str:
    """The packaged daemon for ``machine``, or a stop when none can run there."""
    chosen = choose(machine, available_names(AMIGA / "bin"))
    if chosen is None:
        raise SystemExit("this package has no compatible amigentd for this Amiga, so nothing was changed.")
    return chosen.name


def amigaos4(info: dict | None = None) -> bool:
    """AmigaOS 4, by what a running amigentd says: a native build (arch=ppc), or the
    68k one with exec 52 or later. MorphOS (exec 50) and AROS (up to 51) stay below."""
    info = info or {}
    if info.get("arch") == "ppc":
        return True
    try:
        return int(str(info.get("exec_version", "0")).split(".", 1)[0]) >= 52
    except ValueError:
        return False


def _os4_packaged() -> bool:
    return (AMIGA / "bin" / "amigentd.os4").is_file()


def _os4_machine() -> Machine:
    """AmigaOS 4 runs the 68k builds under emulation too; the CPU number does not matter."""
    return Machine(CPU_68020, os4=True)


def _machine(cpu: int | None, apollo: bool) -> Machine:
    """ApolloOS only runs on a 68080; CPU CHECK 68020 tells no more than 68020 or better."""
    if apollo and cpu is not None and cpu >= CPU_68020:
        return Machine(CPU_68080, apollo=True)
    return Machine(cpu)


def select_build(cpu_rc: int, info: dict | None = None, version_text: str = "") -> str:
    """amigentd.000 on a 68000, amigentd.apollo on ApolloOS, amigentd otherwise.

    amigentd.apollo is optional. When this package does not contain it, an
    ApolloOS machine gets the same amigentd a 68020 gets today.
    """
    if cpu_rc not in (0, 5):
        raise SystemExit(f"C:CPU answered {cpu_rc}, so the CPU is unknown. Copy C:CPU from the "
                         "Workbench disk and try again.")
    cpu = CPU_68000 if cpu_rc == 5 else CPU_68020
    return _chosen(_machine(cpu, apollo_os(info, version_text)))


def amigentd_build(link: Amigentd) -> str:
    """The best packaged daemon that can run on this Amiga.

    A missing 68020 build falls back to the 68000 build when that file is
    packaged. An unknown CPU may take only the 68000 build on a fresh install.
    ApolloOS is selected only when the probe says so and the Apollo daemon is
    already in this package. AmigaOS 4 gets its native build when the package
    has it: Version answers 0 for exec 52 or later.
    """
    if _os4_packaged() and link.run("Version >NIL: exec.library 52") == 0:
        return _chosen(_os4_machine())
    cpu = detect_cpu(link.run)
    if cpu is None:
        print("C:CPU did not say whether this is a 68020 or better (it may be missing), so the "
              "68000 build of amigentd goes on; it runs on every Amiga. amigent-setup --update "
              "--force puts the faster one on once C:CPU answers.")
    apollo = cpu is not None and cpu >= CPU_68020 and _apollo_by_probe(link)
    return _chosen(_machine(cpu, apollo))


def build_for_channel(channel) -> str:
    """The build an Amiga that already runs amigentd should get.

    An unknown CPU keeps the installed daemon. A fresh install may still use the
    68000 build, because there is no installed daemon to preserve. AmigaOS 4
    gets the native build when the package has it.
    """
    if _os4_packaged() and _os4_by_channel(channel):
        return _chosen(_os4_machine())
    cpu = detect_cpu(lambda command: channel.exec(command).rc)
    if cpu is None:
        raise SystemExit("the CPU could not be identified, so the installed amigentd was left in place.")
    apollo = cpu >= CPU_68020 and _apollo_packaged() and _apollo_by_channel(channel)
    return _chosen(_machine(cpu, apollo))


APOLLO_KEPT = ("{name} runs ApolloOS, and this package has no amigentd.apollo, so the amigentd "
               "there (likely a build for the 68080) was left in place; the scripts were renewed. "
               "--force puts the classic amigentd on all the same.")


def apollo_without_build(channel) -> bool:
    """ApolloOS, but no Apollo daemon in this package: an update must not swap the one there."""
    return not _apollo_packaged() and _apollo_by_channel(channel)


def _os4_by_channel(channel) -> bool:
    """AmigaOS 4 by what the running amigentd says, else by exec's version."""
    try:
        info = channel.sysinfo() or {}
    except (AmigaError, AttributeError):
        info = {}
    if _reported(info):
        return amigaos4(info)
    try:
        text = channel.exec("Version exec.library").output
    except (AmigaError, AttributeError):
        return False
    found = re.search(r"exec\.library (\d+)\.", text or "")
    return bool(found) and int(found.group(1)) >= 52


def _apollo_packaged() -> bool:
    """Only an Apollo build makes ApolloOS matter; without one nothing is asked."""
    return (AMIGA / "bin" / "amigentd.apollo").is_file()


def _apollo_by_channel(channel) -> bool:
    """ApolloOS by what the running amigentd says, else exec's version text, else the probe."""
    try:
        info = channel.sysinfo() or {}
    except (AmigaError, AttributeError):
        info = {}
    if _reported(info):  # a daemon that already described itself is trusted
        return apollo_os(info)
    try:
        version_text = channel.exec("Version FULL exec.library").output
    except (AmigaError, AttributeError):
        version_text = ""
    # The probe reads exec's version and AttnFlags. A probe that is missing or
    # does not succeed leaves the classic choice in place.
    return apollo_os({}, version_text) or apollo_os({}, _probe_output(channel))


def _probe_output(channel) -> str:
    """What the small ApolloOS probe printed, or '' when it cannot be run."""
    probe = AMIGA / "bin" / "amigent-apollo-probe"
    if not probe.is_file():
        return ""
    try:
        channel.write_file("T:amigent-apollo-probe", probe.read_bytes())
        channel.exec("Protect T:amigent-apollo-probe +e")
        return channel.exec("T:amigent-apollo-probe").output
    except (AmigaError, AttributeError, OSError):
        return ""


def _reported(info: dict) -> bool:
    return bool(info.get("os") or info.get("exec_version") or info.get("attn_flags"))


def _apollo_by_probe(link: Amigentd) -> bool:
    """SETUP only returns a program's exit code.

    An Apollo probe returns 0 only when ApolloOS and the FPGA core bit are both
    present. A missing probe is an unsuccessful probe: the caller keeps the
    classic binary. Without an Apollo build in the package the probe is not
    even sent.
    """
    probe = AMIGA / "bin" / "amigent-apollo-probe"
    if not _apollo_packaged() or not probe.is_file():
        return False
    link.put("T:amigent-apollo-probe", probe.read_bytes())
    link.run("Protect T:amigent-apollo-probe +e")
    return link.run("T:amigent-apollo-probe") == 0


def monitor_file(build: str) -> str:
    """The packaged monitor for a build ``select_build`` already returned.

    The installed name stays ``amigent-monitor``. ApolloOS uses the Apollo
    monitor when that file is in the package, and the general-purpose
    monitor when it is not. Every other build keeps the general-purpose one.
    """
    if build == "amigentd.apollo" and (AMIGA / "bin" / "amigent-monitor.apollo").is_file():
        return "amigent-monitor.apollo"
    return "amigent-monitor"


def window_source(name: str, build: str):
    """Local file to store as ``name``, or None when that window is not packaged."""
    packaged = monitor_file(build) if name == "amigent-monitor" else name
    path = AMIGA / "bin" / packaged
    return path if path.is_file() else None


def install(link: Amigentd, home: str, key: str, allow: str | None, with_actld: bool) -> None:
    build = amigentd_build(link)
    if with_actld:
        binary = fetch_amigactld()
        print("uploading amigactld")
        link.put("C:amigactld", binary)
    print(f"uploading {build}")
    link.put("C:amigentd.new", (AMIGA / "bin" / build).read_bytes())
    run(link, f"MakeDir >NIL: {home}")
    print("uploading scripts")
    for name in SCRIPTS:
        text = (AMIGA / name).read_text(encoding="iso-8859-1").replace("SYS:amigent", home)
        link.put(f"{home}/{name}", text.encode("iso-8859-1"))
    link.put(f"{home}/amigent-repair.info", (AMIGA / "amigent-repair.info").read_bytes())
    for name in WINDOWS:  # the little windows on the Amiga's side
        local = window_source(name, build)
        if local is not None:
            link.put(f"{home}/{name}", local.read_bytes())
    print("setting the key")
    link.put("S:amigent.key", (key + "\n").encode())
    link.put(f"{home}/amigent.key", (key + "\n").encode())
    if with_actld and allow:
        print(f"amigactld will accept only {allow}")
        run_script(link, allow_script(allow, home))
    script = f"""FailAt 21
Protect {home}/amigent-repair +s
Protect >NIL: {home}/amigent-status +rwed
Protect >NIL: {home}/amigent-monitor +rwed
Copy C:amigentd.new C:amigentd QUIET
Protect C:amigentd rwed
Delete >NIL: C:amigentd.new QUIET
Copy C:amigentd {home}/ QUIET
Echo >ENVARC:amigent-home "{home}"
Copy >NIL: ENVARC:amigent-home ENV:
MakeDir >NIL: {home}/repair.d
MakeDir >NIL: {home}/apps
Search >NIL: S:User-Startup "C:amigentd" QUIET
If WARN
  Echo >>S:User-Startup "RUN >NIL: C:amigentd"
EndIf
"""
    if with_actld:
        script += startup_script(home)
    link.put("T:amigent-setup", script.encode("iso-8859-1"))
    run(link, "Execute T:amigent-setup")


UPDATE_TROUBLE = {
    b"old": "The new amigentd did not start, so the Amiga runs the old one again.",
    b"busy": "The running amigentd did not stop, so nothing was changed.",
    b"reboot": "This amigentd is too old to restart itself. The new one is in C:amigentd now; "
               "restart the Amiga to start it.",
    b"newbusy": "The new amigentd did not prove itself but did not stop either. The previous one is in "
                "C:amigentd again; restart the Amiga.",
    b"saved": "Running the saved executable. Restore it to C:amigentd before rebooting.",
    b"restore": "Automatic restoration failed. Use the saved recovery binary.",
    b"backup": "The updater could not save the installed binary on the Amiga.",
    b"missing": "The new amigentd did not arrive, so nothing was changed.",
}
WINDOWS = ("amigent-status", "amigent-status.info", "amigent-monitor", "amigent-monitor.info")
# seconds for the old amigentd to go and the new one to answer: the script waits up to 2 + 15 + 100 s,
# then 120 s for this PC to confirm; if it falls back, the old amigentd may retry its port for 60 s
UPDATE_WAIT = 300.0


def _noted(channel, name: str) -> str:
    """A folder name amigent-setup left in ENVARC: (amigent-home, amigent-spare), or ''."""
    try:
        return channel.read_file(f"ENVARC:{name}").decode("iso-8859-1").strip()
    except AmigaError:
        return ""


def _put_if_new(channel, target: str, data: bytes) -> bool:
    try:
        if channel.read_file(target) == data:
            return False
    except AmigaError:
        pass
    channel.write_file(target, data)
    return True


def update_scripts(channel, folder: str) -> None:
    """amigent-repair and its helpers as this version has them, for this folder.

    They used to stay as the first installation left them: a repair after a
    system update then ran a script that knew nothing of what came since.
    """
    changed = []
    for name in SCRIPTS:
        text = (AMIGA / name).read_text(encoding="iso-8859-1").replace("SYS:amigent", folder)
        if _put_if_new(channel, f"{folder}/{name}", text.encode("iso-8859-1")):
            changed.append(name)
    if "amigent-repair" in changed:
        channel.exec(f"Protect {folder}/amigent-repair +s")
    if changed:
        print(f"renewed in {folder}: {', '.join(changed)}")


SPARE_COPIES = ("amigent.key", "amigent-tls.pem", "amigent.tlsonly")


def update_spare(channel, home: str, spare: str, amigentd: bytes) -> None:
    """A second Amigent folder on another disk, for when the first is gone: the same
    scripts (repairing from there), this amigentd, key, certificate and repair modules."""
    try:
        channel.exec(f"MakeDir >NIL: {spare}")
        update_scripts(channel, spare)
        if _put_if_new(channel, f"{spare}/amigentd", amigentd):
            print(f"renewed in {spare}: amigentd")
        channel.exec(f"Protect >NIL: {spare}/amigentd +rwed")
        channel.exec(f"Copy >NIL: {home}/amigent-repair.info {spare}/ CLONE QUIET")
        for name in SPARE_COPIES:
            channel.exec(f"Copy >NIL: {home}/{name} {spare}/ CLONE QUIET")
        channel.exec(f"MakeDir >NIL: {spare}/repair.d")
        channel.exec(f"Copy >NIL: {home}/repair.d/#? {spare}/repair.d/ CLONE QUIET")
    except AmigaError as e:  # a disk that is away or full must not stop the update
        print(f"  the spare folder {spare} was not renewed: {e}")


def update_folders(channel, home: str | None, spare: str | None, amigentd: bytes) -> None:
    """Everything next to C:amigentd: the Amigent folder and, if there is one, its spare."""
    home = home or _noted(channel, "amigent-home") or "SYS:amigent"
    if spare:
        channel.exec(f'Echo >ENVARC:amigent-spare "{spare}"')
    spare = spare or _noted(channel, "amigent-spare")
    try:
        update_scripts(channel, home)
    except AmigaError as e:
        print(f"  the scripts in {home} were not renewed: {e}")
    if spare and spare.rstrip("/").lower() != home.rstrip("/").lower():
        update_spare(channel, home, spare, amigentd)


def update_windows(channel, home: str | None, build: str = "amigentd") -> None:
    """amigent-status and amigent-monitor into the Amigent folder, where they differ."""
    home = home or _noted(channel, "amigent-home") or "SYS:amigent"
    for name in WINDOWS:
        local = window_source(name, build)
        if local is None:
            continue
        target = f"{home}/{name}"
        try:
            there = channel.read_file(target)
        except AmigaError:
            there = None
        # an icon that is there stays: it holds the user's tool types and place
        if there == local.read_bytes() or (there is not None and name.endswith(".info")):
            continue
        print(f"uploading {name}")
        try:
            channel.write_file(target, local.read_bytes())
        except AmigaError as e:  # a missing or full folder must not stop the update itself
            print(f"  {name} not copied to {home}: {e}")
            return


TRIAL_TAG = "amigent-trial/1"


def verify_candidate(channel, host: str, candidate: bytes, staged: str, nonce: str) -> None:
    """Check the staged executable through the still-running production daemon."""
    if embedded_version(candidate) is None:
        raise AmigaError("candidate has no amigentd version")
    if channel.read_file(staged) != candidate:
        raise AmigaError("staged amigentd differs from the selected executable")
    if TRIAL_TAG.encode() not in candidate:
        print("Staged bytes verified. This build predates the network self-test.")
        return
    result = channel.exec(f"{staged} SELFTEST {nonce}", timeout=15)
    if result.rc or result.output.strip() != f"{TRIAL_TAG} {nonce}":
        raise AmigaError("candidate failed its executable self-test")
    if not getattr(channel, "keyed", True):  # the trial only talks to someone with the key
        print("Executable verified. This Amiga has no key, so the trial over the network is left out.")
        return
    port = 49152 + secrets.randbelow(16382)
    peer = channel._sock.getpeername()[0]
    secure = hasattr(channel._sock, "version")
    record = f"T:ag-{nonce[:16]}.rexx"
    channel.write_file(record, (AMIGA / "amigent-update.rexx").read_bytes())
    channel.exec("Run >NIL: RexxMast >NIL:")
    flags = " TRIALTLS" if secure else ""
    started = channel.exec(f"rx {record} TRIAL {nonce} {port}{flags}")
    if started.rc:  # RexxMast may need a moment when it was not running
        time.sleep(3)
        started = channel.exec(f"rx {record} TRIAL {nonce} {port}{flags}")
    if started.rc:
        raise AmigaError("failed to start the update trial")
    trial = AmigaChannel(host, port=port, timeout=tls.HANDSHAKE_WAIT if secure else 3,
                         address=peer, trial_nonce=nonce, trial_tls=secure)
    deadline = time.monotonic() + 60
    try:
        while True:
            try:
                trial.connect()
                break
            except AmigaError as exc:
                if exc.code is not None or time.monotonic() >= deadline:
                    raise AmigaError(f"candidate on port {port} did not authenticate: {exc}; its key "
                                     "must come from S:amigent.key or the line in S:User-Startup") from exc
                time.sleep(1)
        if secure != hasattr(trial._sock, "version") or trial.sysinfo().get("trial") != nonce:
            raise AmigaError("candidate answered with the wrong transport or identity")
        try:
            trial.ping()  # ends the trial, which may take the answer with it
        except (AmigaError, OSError):
            pass
    finally:
        trial.close()


def keep_recovery(host: str, data: bytes) -> Path:
    folder = paths.FOLDER / "recovery" / paths.safe(roster.identity(host))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / hashlib.sha256(data).hexdigest()
    stream = tempfile.NamedTemporaryFile(dir=folder, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def update(host: str, home: str | None, spare: str | None = None, force: bool = False) -> int:
    """Put this package's amigentd on an Amiga that runs an older one, by network."""
    channel = AmigaChannel(host, timeout=30)
    shown = roster.name_of(host)  # host may be the saved ID; people know the name
    try:
        channel.connect()
        try:
            build = build_for_channel(channel)
            new = (AMIGA / "bin" / build).read_bytes()
        except SystemExit as e:
            print(e)
            channel.close()
            return 1
        try:
            installed = channel.read_file("C:amigentd")
        except AmigaError as e:
            if e.code is None:
                raise  # the line went dead; that says nothing about C:amigentd
            installed = None  # the Amiga answered: there is no C:amigentd to read
        if force and installed != new:
            replace, reason = True, ""
        elif installed is not None and installed != new and apollo_without_build(channel):
            replace, reason = False, APOLLO_KEPT.format(name=shown)
        else:
            replace, reason = consider_replacement(installed, new, build, AMIGA / "bin")
        if not replace:
            if home:  # else the script takes the folder from ENVARC:amigent-home, or SYS:amigent
                channel.exec(f'Echo >ENVARC:amigent-home "{home}"')  # for Amigent-Update on the Amiga too
            update_windows(channel, home, build)
            # the scripts are renewed all the same; the folders get the amigentd that runs
            update_folders(channel, home, spare, installed or new)
            if installed == new:
                print(f"amigentd on {shown} is already the one from Amigent {__version__}.")
            else:
                print(reason)
            channel.close()
            return 0
        print(f"uploading {build} to {shown}")
        if installed:
            print(f"Saved the previous executable to {keep_recovery(host, installed)}")
        channel.exec("Delete >NIL: C:ag-????????????????.new QUIET")  # left by an update that broke off
        nonce = secrets.token_hex(16) if TRIAL_TAG.encode() in new else ""
        staged = f"C:ag-{nonce[:16]}.new" if nonce else "C:amigentd.new"
        record = f"T:ag-{nonce[:16]}" if nonce else "T:amigent-update"
        try:
            channel.write_file(staged, new)
            verify_candidate(channel, host, new, staged, nonce)
        except (AmigaError, OSError) as exc:
            print(f"Candidate verification failed before restart: {exc}")
            try:
                channel.close()
                channel.connect()
                if nonce:  # it may not be there yet
                    channel.exec(f"Delete >NIL: {record}.rexx QUIET")
                if channel.exec(f"Delete >NIL: {staged} QUIET").rc:
                    print(f"Check {staged} for a leftover staging file.")
            except (AmigaError, OSError) as cleanup:
                print(f"Could not clean up {staged}: {cleanup}")
            channel.close()
            return 1
        if home:  # else the script takes the folder from ENVARC:amigent-home, or SYS:amigent
            channel.exec(f'Echo >ENVARC:amigent-home "{home}"')  # for Amigent-Update on the Amiga too
        update_windows(channel, home, build)
        channel.exec(f"Delete >NIL: {record}.done QUIET")
        if not nonce:
            channel.write_file(f"{record}.rexx", (AMIGA / "amigent-update.rexx").read_bytes())
            channel.exec("Run >NIL: RexxMast >NIL:")
        args = f"VERIFY {nonce} " if nonce else ""
        channel.exec(f"Run >NIL: rx {record}.rexx {args}{home or ''}".rstrip())
        channel.close()
    except (AmigaError, OSError) as e:
        channel.close()
        print(f"Update preparation failed: {e}")
        if getattr(channel, "protocol", 0) == 0:
            print("Without a working connection the update needs `amigentd SETUP` on the Amiga "
                  "and amigent-setup without --update.")
        return 1
    print("restarting amigentd on the Amiga", end="", flush=True)
    time.sleep(6)
    deadline = time.monotonic() + UPDATE_WAIT
    while time.monotonic() < deadline:
        channel = AmigaChannel(host, timeout=30)
        try:
            channel.connect()
            done = channel.read_file(f"{record}.done").strip()  # AmigaError until then
            if not done:
                channel.close()
                time.sleep(1)
                continue
            if nonce and done == b"verify":
                if channel.checksum("C:amigentd", len(new)) == zlib.crc32(new):
                    channel.write_file(f"{record}.ack", nonce.encode("ascii"))
                else:
                    channel.write_file(f"{record}.ack", b"rollback")
                channel.close()
                time.sleep(2)
                continue
            if done != b"new":
                channel.close()
                print("\n" + UPDATE_TROUBLE.get(done, f"The update script said {done!r}."))
                return 0 if done == b"reboot" else 1
            if not nonce and channel.read_file("C:amigentd") != new:
                channel.close()
                print("Restarted daemon answers but C:amigentd differs from the verified executable.")
                return 1
            version = channel.exec("Version C:amigentd").output.strip()
            channel.exec(f"Delete >NIL: {record}.done {record}.rexx QUIET")
            print()
            update_folders(channel, home, spare, new)  # only now: the new amigentd has proved itself
            channel.close()
            print(f"Done: {version}, protocol {channel.protocol}.")
            return 0
        except AmigaError:
            channel.close()
            print(".", end="", flush=True)
            time.sleep(3)
    saved = f"C:ag-{nonce[:16]}.old" if nonce else "C:amigentd.old"
    print(f"\namigentd on {shown} has not confirmed the update for {UPDATE_WAIT:.0f} s. "
          f"Check {saved} for the previous version.")
    return 1


DISKS_SWITCH = "ALLOWDISKS"
DISKS_CONSENT = """Reading disks block by block (amiga_disks, amiga_disk_image, disk backups)
lets the AI agent read every block of every disk on this Amiga, past file
permissions, and copy whole disks to this PC. Nothing is ever written to a disk.
It stays off unless you allow it here, and AMIGENT_READ_ONLY keeps it off on the PC."""


def _split_comment(line: str) -> tuple[str, str]:
    """A User-Startup line into its command and a trailing ';' comment (outside quotes)."""
    quoted = False
    for i, c in enumerate(line):
        if c == '"':
            quoted = not quoted
        elif c == ";" and not quoted:
            return line[:i], line[i:]
    return line, ""


def _is_daemon_line(line: str) -> bool:
    """The line that starts amigentd, as amigent-update.rexx finds it."""
    bare = line.strip()
    words = bare.split()
    return ("C:AMIGENTD" in bare.upper() and not bare.startswith(";")
            and bool(words) and words[0].upper() != "IF")


def startup_switch(text: str, switch: str, on: bool) -> tuple[str, bool]:
    """S:User-Startup with switch added to or taken off amigentd's line: (text, changed).

    Everything else stays byte for byte, a comment after the line too."""
    lines = text.split("\n")
    found = changed = False
    for n, line in enumerate(lines):
        if not _is_daemon_line(line):
            continue
        found = True
        code, comment = _split_comment(line)
        end = code[len(code.rstrip()):]  # spaces or a CR before the comment or line end
        words = code.rstrip().split(" ")
        has = any(w.upper() == switch for w in words)
        if on and not has:
            code = code.rstrip() + " " + switch
        elif not on and has:
            code = " ".join(w for w in words if w.upper() != switch)
        else:
            continue
        lines[n] = code + end + comment
        changed = True
    if not found:
        raise AmigaError("S:User-Startup has no line that starts C:amigentd; run amigent-setup first")
    return "\n".join(lines), changed


def disks_switch(host: str, on: bool, ask=input, interactive: bool | None = None) -> int:
    """--allow-disks / --no-disks: ALLOWDISKS on amigentd's line in S:User-Startup.

    Turning it on asks the person at the keyboard first and needs a typed 'yes'."""
    shown = roster.name_of(host) if host else "the Amiga"
    if on:
        if interactive is None:
            interactive = sys.stdin.isatty()
        if not interactive:
            print("Allowing disk reads needs a person to agree at the keyboard; run this in a terminal.")
            return 1
        print(DISKS_CONSENT)
        if ask(f"Allow it on {shown}? Type yes: ").strip().lower() != "yes":
            print("Left off.")
            return 1
    channel = AmigaChannel(host, timeout=30)
    try:
        channel.connect()
        text = channel.read_file("S:User-Startup").decode("iso-8859-1")
        fixed, changed = startup_switch(text, DISKS_SWITCH, on)
        if changed:
            channel.write_file("S:User-Startup.pre-allowdisks", text.encode("iso-8859-1"))
            channel.write_file("S:User-Startup", fixed.encode("iso-8859-1"))
        running = channel.sysinfo().get("disks")
    except (AmigaError, OSError) as e:
        print(f"Could not change the start line on {shown}: {e}")
        return 1
    finally:
        channel.close()
    state = "on" if on else "off"
    if not changed:
        print(f"ALLOWDISKS is already {state} in the start line on {shown}.")
    else:
        print(f"ALLOWDISKS is {state} in the start line on {shown} (the old S:User-Startup is in "
              "S:User-Startup.pre-allowdisks).")
    if running is None:
        print("The amigentd running there does not know disk reads yet: amigent-setup --update brings it.")
    elif (running == "1") != on:
        print("The amigentd running now still has it " + ("off" if on else "on")
              + "; it changes when amigentd starts again (restart the Amiga, or amiga_restart).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("host", nargs="?")
    parser.add_argument("--home", help="folder for the Amigent scripts (default SYS:amigent; "
                        "--update takes the one setup used)")
    parser.add_argument("--with-amigactld", action="store_true",
                        help="also install amigactld (automatic for amigentd before protocol 3)")
    parser.add_argument("--allow", help="the PC address amigactld should accept (default: this PC)")
    parser.add_argument("--no-allow", action="store_true", help="let amigactld accept any address")
    parser.add_argument("--serve", nargs="?", const=8001, type=int, metavar="PORT",
                        help="first step: offer amigentd to the Amiga over the network (port 8001)")
    parser.add_argument("--name", help="what to call this Amiga (default: Amiga, or the name it has)")
    parser.add_argument("--allow-plain", action="store_true",
                        help="keep unencrypted connections from other computers even when TLS works")
    parser.add_argument("--spare", metavar="FOLDER",
                        help="with --update: keep a second Amigent folder on another disk (scripts, amigentd, "
                        "key, repair modules), to repair from when the first is gone; remembered")
    parser.add_argument("--update", action="store_true",
                        help="replace the amigentd that already runs with this version's, by network")
    parser.add_argument("--force", action="store_true",
                        help="with --update: put this version's amigentd on even when the one there "
                        "looks newer or is a build of its own")
    parser.add_argument("--keys", choices=("show", "store", "file"),
                        help="show where the keys are, move them into the system's own store, or back "
                        "into files")
    parser.add_argument("--export-keys", metavar="FILE",
                        help="write all keys, pinned certificates and saved Amigas into FILE, encrypted "
                        "with a pass phrase, for a second PC")
    parser.add_argument("--import-keys", metavar="FILE", help="take keys from an --export-keys file")
    disk = parser.add_mutually_exclusive_group()
    disk.add_argument("--allow-disks", action="store_true",
                      help="let amigentd read disks block by block (disk map, images, backups); asks first")
    disk.add_argument("--no-disks", action="store_true",
                      help="take ALLOWDISKS off amigentd's start line again")
    args = parser.parse_args()
    if args.keys or args.export_keys or args.import_keys:
        return keys_command(args.keys, args.export_keys, args.import_keys)
    if args.update:
        target = machines.identity(machines.pick(args.host or ""))
        done = update(target, args.home, args.spare, args.force)
        if done == 0 and (args.allow_disks or args.no_disks):
            return disks_switch(target, args.allow_disks)
        return done
    if args.allow_disks or args.no_disks:
        return disks_switch(machines.identity(machines.pick(args.host or "")), args.allow_disks)
    args.home = args.home or "SYS:amigent"
    if args.serve:
        from .serve import serve
        return serve(args.serve)

    host = args.host or find_amiga()
    if not host:
        print("No Amiga in sight. Is `amigentd SETUP` running over there?")
        return 1
    known = machines.find(host)
    name = args.name or (known["name"] if known else machines.unique_name("Amiga", machines.load()))
    # Reject a conflicting name before installing anything on the Amiga.
    named = machines.find(name)
    if named and (not known or named["id"] != known["id"]):
        print(f"{name!r} already belongs to another Amiga. Choose another name.")
        return 1
    if known and name != known["name"]:
        print("Rename the saved Amiga in Your Amigas before running setup.")
        return 1
    host = machines.address(host)
    print(f"Amiga at {host}")
    allow = None if args.no_allow else args.allow
    if not allow and not args.no_allow:
        mine = lan_address(host)
        if same_network(mine, host):
            allow = mine
        else:
            print(f"This PC talks to the Amiga as {mine}, which looks translated (NAT); amigactld "
                  "stays open to the whole network. Use --allow with the PC's LAN address to change that.")
    link = Amigentd(host, timeout=60)
    try:
        link.connect()
        # Asks for a key? Then it was set up before, and the key that just got us in stays.
        key = link.key if link.flags & 1 else own_key(host) or new_key()
        link.key = key
        with_actld = args.with_amigactld or link.protocol < CHANNEL_PROTOCOL
        install(link, args.home, key, allow, with_actld)
        encrypted = bool(link.flags & 2) and tls.provision(link, host, args.home)
        if not with_actld:
            channel = AmigaChannel(host, key=key)
            channel.connect()
            channel.sysinfo()
            if encrypted and not args.allow_plain and tls.lock_plain(channel, args.home):
                print("From the next start amigentd takes only encrypted connections from other "
                      "computers (--allow-plain keeps the plain port open).")
            link.end_setup()
            path = save_key(key, host)
            print("Done. amigentd handles screen, commands and files, and starts with the machine.")
            _key_said(path)
            return _named(name, host)
        ctl = reach_amigactld(host)
        if ctl is None and allow:
            # The Amiga sees us under another address: pull the ALLOW while the door is still open.
            print("amigactld turns this PC away; removing the ALLOW line again")
            run_script(link, UNDO_ALLOW)
            ctl = reach_amigactld(host)
        if ctl is None:
            print("amigactld does not answer yet. A reboot of the Amiga should sort that out.")
            return 1
        link.end_setup()
    except secret.KeyStoreError as e:
        print(e)
        return 1
    except (AmigentdError, AmigaError) as e:
        print(f"{e}\nStart `amigentd SETUP` on the Amiga and try again.")
        return 1
    path = save_key(key, host)
    print(f"Done. {ctl.banner} and amigentd are up, and both start with the machine.")
    _key_said(path)
    return _named(name, host)


def _key_said(path) -> None:
    """Where the new key went; once, the keys still in files move to the system's store too."""
    print(f"The key is in {secret.where(path)} and in S:amigent.key; amigentd asks for it from now on.")
    if secret.last_note:
        print(secret.last_note)
    kind = secret.chosen()
    if kind in secret.STORES and not secret.preference():
        moved = [line for line in secret.move_to(kind) if "already" not in line]
        if moved:
            print("Keys on this PC: " + "; ".join(moved))


def keys_command(keys: str | None, export: str | None, source: str | None) -> int:
    """--keys, --export-keys, --import-keys: never prints a key."""
    import getpass
    from pathlib import Path

    try:
        if keys == "show":
            print(f"New keys go to {secret.STORE_NAMES.get(secret.chosen())}.")
            print("\n".join(secret.overview()))
        elif keys in ("store", "file"):
            kind = secret.available() if keys == "store" else "file"
            if kind == "file" and keys == "store":
                print("This system has no store Amigent can use without extra programs; the keys "
                      "stay in files readable only by you.")
                return 1
            print("\n".join(secret.move_to(kind)))
        if export:
            phrase = getpass.getpass("Pass phrase for the export: ")
            if phrase != getpass.getpass("The same again: "):
                print("The two pass phrases differ; nothing was written.")
                return 1
            count = secret.export_keys(Path(export), phrase)
            print(f"{count} keys written to {export}, encrypted. Take it to the other PC and run "
                  f"amigent-setup --import-keys there; delete it afterwards.")
        if source:
            phrase = getpass.getpass("Pass phrase of the export: ")
            print("\n".join(secret.import_keys(Path(source), phrase)))
    except (secret.KeyStoreError, ValueError, OSError) as e:
        print(e)
        return 1
    return 0


def _named(name: str, host: str) -> int:
    machines.remember(name, host)
    print(f'This Amiga is "{name}" now. Should its address change, Amigent finds it again.')
    print(f"AMIGENT_HOST={name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
