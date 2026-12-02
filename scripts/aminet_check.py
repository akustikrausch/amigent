"""Check a release for Aminet before it is uploaded.

Usage: aminet_check.py [DIST] [--offline] [--timeout SECONDS] [--upload]

Reads DIST/amigent.lha and DIST/amigent.readme (DIST defaults to dist/) and
prints one list of findings, each with its reason and the fix. Errors stop the
upload; warnings and notes do not. Without --offline it also reads what Aminet
has published now (package and readme page) and says whether this version is
newer. make_release.py runs the same check after it made the archive.

--upload sends both files to ftp://main.aminet.net/new/ after a check without
errors, and only after you typed "upload" on a terminal.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from amigent import __version__, lzh  # noqa: E402

ARCHIVE = "amigent.lha"
README = "amigent.readme"
DRAWER = "Amigent"
NEEDED = ("Amigent.info", f"{DRAWER}/amigentd", f"{DRAWER}/amigentd.info", f"{DRAWER}/ReadMe",
          f"{DRAWER}/Amigent.guide", f"{DRAWER}/LICENSE")
UPLOAD = "ftp://main.aminet.net/new/"
SITE = "https://aminet.net"
TIMEOUT = 8.0

# The rules, from wiki.aminet.net "Uploading instructions" and "The Readme file"
SHORT_MAX = 40
LINE_MAX = 78
NAME_MAX = 30
REQUIRED = ("Short", "Uploader", "Type", "Architecture")
RECOMMENDED = ("Author", "Version")
FIELDS = {"Short", "Author", "Uploader", "Type", "Version", "Replaces", "Requires", "Architecture",
          "Distribution", "Kurz"}
DISTRIBUTION = {"Aminet", "NoCD"}
ARCHITECTURES = {"m68k-amigaos", "ppc-amigaos", "ppc-morphos", "ppc-powerup", "ppc-warpup",
                 "i386-aros", "i386-amithlon", "generic"}
# Aminet's directories (aminet.net/tree, December 2026); a new one there is only a warning here
TYPES = {
    "biz": "dbase misc spread",
    "comm": "ambos amiex bbs cnet dlg fido irc mail maxs mebbs misc mmgr net news tcp term thor ums uucp www xeno yam",
    "demo": "40k aga bse disk ecs euro file funet intro mag mega misc slide sound sp96 ta95 ta96 ta97 tg93 "
            "tg95 tg96 tg97 tp92 tp94 tp95 tp96 track",
    "dev": "amos asm basic blitz c cross debug e gcc gg gui hwood lang lib m2 misc moni mui obero src",
    "disk": "bakup cache cdrom misc moni optim salv",
    "docs": "anno hard help hyper lists misc rview",
    "driver": "audio input media moni net other print video",
    "game": "2play actio board data demo edit gag hint jump misc patch race role shoot strat text think wb",
    "gfx": "3d arteff conv edit fract ifx misc pbm ppaint show",
    "misc": "amag antiq edu emu fish imdb kids math misc os sci unix x11",
    "mus": "edit midi misc play",
    "pix": "3dani 3dobj addic anim art astro back bill boot clip eps eric fauna fract gicon glenn guard "
           "heiko henz icon illu imagi irc jake jason map mark misc mpg mwb nevil nicon park picon real3 "
           "sport textu theme tp96 trace unrl vehic views wb",
    "text": "bfont dtp edit font fwrit hyper ifont misc pfont print show tex tfont",
    "util": "app arc batch blank boot cdity cli conv crypt dir dopus dtype libs misc moni mouse pack rexx "
            "shell sys time virus wb",
}
ARCHIVE_SUFFIXES = (".lha", ".run", ".zip", ".adf", ".adz")
# never in a release: keys, certificates, PC leftovers
FORBIDDEN = re.compile(r"(\.key|\.pem|\.pyc|\.orig|\.bak|~|/\.DS_Store|__pycache__/.*|/\._.*|Thumbs\.db)$", re.I)
VERSIONED = re.compile(r"amigent[-_](\d+\.\d+(?:\.\d+)?)\.(?:lha|readme)", re.I)


@dataclass
class Finding:
    level: str  # "error", "warning" or "note"
    what: str
    reason: str
    fix: str = ""

    def __str__(self) -> str:
        text = f"{self.level.upper():8} {self.what}\n         why: {self.reason}"
        return text + (f"\n         fix: {self.fix}" if self.fix else "")


def version_key(text: str) -> tuple | None:
    if not re.fullmatch(r"\d+(\.\d+)*", text or ""):
        return None
    parts = [int(p) for p in text.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def fields(text: str) -> tuple[dict[str, str], int]:
    """The header fields and the line number of the first body line."""
    out: dict[str, str] = {}
    lines = text.split("\n")
    for number, line in enumerate(lines):
        if not line.strip():
            return out, number + 1
        match = re.match(r"([A-Za-z]+):\s*(.*)$", line)
        if not match:
            return out, number
        out.setdefault(match.group(1).capitalize(), match.group(2).rstrip())
    return out, len(lines)


def section(text: str, title: str) -> str:
    """The text under an upper-case heading line, up to the next one."""
    match = re.search(rf"^{re.escape(title)}\n(.*?)(?=^[A-Z][A-Z ,.'-]+$|\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else ""


def check_readme(raw: bytes, version: str = __version__, name: str = README) -> list[Finding]:
    found: list[Finding] = []
    add = lambda *a: found.append(Finding(*a))  # noqa: E731
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
        bad = sorted({c for c in raw.decode("utf-8", "replace") if ord(c) > 127})
        if b"\xc3" in raw or b"\xe2" in raw:
            add("error", f"{name} looks like UTF-8 ({''.join(bad[:8])})",
                "Aminet and the Amiga read readmes as Latin-1; UTF-8 shows as two odd characters each.",
                "Write the readme with encoding iso-8859-1, or keep it to plain ASCII.")
        else:
            add("note", f"{name} has Latin-1 characters", "Fine for Aminet; some mirrors show only ASCII.")
    if "\r" in text:
        add("error", f"{name} has CR characters", "Aminet wants lines ended by a linefeed only.",
            "Write it with newline='\\n'.")
    if "\t" in text:
        add("warning", f"{name} has tabs", "Tab widths differ between viewers; columns fall apart.",
            "Use spaces.")
    for number, line in enumerate(text.split("\n"), 1):
        if len(line) > LINE_MAX:
            add("error", f"{name} line {number} has {len(line)} characters",
                f"Aminet allows {LINE_MAX} per line.", "Wrap the line.")
    head, _ = fields(text)
    if not text.startswith("Short:"):
        add("error", f"{name} does not start with Short:", "Short: must be the first line.",
            "Put the Short: field first.")
    for key in REQUIRED:
        if not head.get(key):
            add("error", f"{name} has no {key}: field", "Aminet needs Short, Uploader, Type and Architecture.",
                f"Add '{key}:' to the head of the readme.")
    for key in RECOMMENDED:
        if not head.get(key):
            add("warning", f"{name} has no {key}: field", "Aminet recommends it.", f"Add '{key}:'.")
    for key in head:
        if key not in FIELDS:
            add("warning", f"{name} has an unknown field {key}:", "Aminet ignores it or reads the body from there.",
                "Leave an empty line after the fields, or use a known field.")
    short = head.get("Short", "")
    if len(short) > SHORT_MAX:
        add("error", f"Short: has {len(short)} characters", f"Aminet allows {SHORT_MAX}.", "Shorten it.")
    if version and version in short:
        add("warning", "Short: carries the version", "Aminet asks for the version in Version: only.",
            "Take the number out of Short:.")
    uploader = head.get("Uploader", "")
    if uploader and not re.search(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", uploader):
        add("error", "Uploader: has no readable e-mail address",
            "Aminet writes to that address when something is wrong with the upload.",
            "Use 'name@example.org (Your Name)'; Aminet hides it on the site.")
    kind = head.get("Type", "")
    if kind:
        top, _, sub = kind.partition("/")
        if not re.fullmatch(r"[a-z0-9]+/[a-z0-9]+", kind):
            add("error", f"Type: {kind!r} is not a directory like comm/net", "Aminet files the upload by it.",
                "Pick a directory from aminet.net/tree.")
        elif top not in TYPES:
            add("error", f"Type: {kind} has an unknown main directory {top}", "Aminet has no such directory.",
                "Pick one from aminet.net/tree.")
        elif sub not in TYPES[top].split():
            add("warning", f"Type: {kind} is not in the list this check knows",
                "The list here is a snapshot of aminet.net/tree.", "Look it up on aminet.net/tree.")
    found += check_architecture(head.get("Architecture", ""))
    have = head.get("Version", "")
    if have and version_key(have) is None:
        add("error", f"Version: {have!r} is not a number like 1.7.0", "Aminet compares versions by it.",
            "Write only the number.")
    elif have and version and have != version:
        add("error", f"Version: {have} but the release is {version}",
            "Readme and archive must carry the same version.", "Make both from the same source again.")
    dist = head.get("Distribution", "")
    if dist and dist not in DISTRIBUTION:
        add("error", f"Distribution: {dist!r}", "Only 'Aminet' and 'NoCD' are allowed.", "Use one of them.")
    if "Requires" in head and not head["Requires"]:
        add("warning", "Requires: is empty", "An empty field says nothing.", "Fill it in or leave it out.")
    replaces = head.get("Replaces", "")
    for item in filter(None, (p.strip() for p in replaces.split(";"))):
        if not re.fullmatch(r"[a-z0-9]+/[a-z0-9]+/[\w.*?-]+", item):
            add("error", f"Replaces: {item!r} is not a full path like comm/net/old.lha",
                "Aminet removes files only by their path.", "Give type/directory/file.")
        elif Path(item).name.lower() in (ARCHIVE.lower(), name.lower()):
            add("warning", f"Replaces: names {item}, the file this upload overwrites anyway",
                "An upload with the same name replaces the old one by itself.", "Leave Replaces: out.")
    for old in sorted(set(VERSIONED.findall(text)) - {version}):
        if not any(old in r for r in replaces.split(";")):
            add("error", f"{name} still names the file of release {old}",
                "A file name of an earlier release left in the readme points to something gone.",
                "Name the current file, or move the old name into Replaces:.")
    return found


def check_architecture(value: str) -> list[Finding]:
    found = []
    for item in filter(None, (p.strip() for p in value.split(";"))):
        match = re.fullmatch(r"([a-z0-9]+-[a-z0-9]+|generic)(?:\s*(>=|<=|=|>|<)\s*(\d+(?:\.\d+)*))?", item)
        if not match:
            found.append(Finding("error", f"Architecture: {item!r} is not like 'm68k-amigaos >= 2.0.4'",
                                 "Aminet reads ARCH [MODIFIER VERSION], parts separated by ';'.",
                                 "Write it in that form."))
        elif match.group(1) not in ARCHITECTURES:
            found.append(Finding("error", f"Architecture: unknown {match.group(1)}",
                                 "Aminet knows " + ", ".join(sorted(ARCHITECTURES)) + ".",
                                 "Name the platform the binaries were built for."))
    return found


def _stamp(m: lzh.Member) -> tuple:
    if m.level == 2:
        return tuple(time.gmtime(m.stamp)[:6])
    s = m.stamp
    return (1980 + (s >> 25), s >> 21 & 15, s >> 16 & 31, s >> 11 & 31, s >> 5 & 63, (s & 31) * 2)


def check_archive(data: bytes, version: str = __version__, name: str = ARCHIVE,
                  now: float | None = None) -> list[Finding]:
    found: list[Finding] = []
    add = lambda *a: found.append(Finding(*a))  # noqa: E731
    if not data:
        return [Finding("error", f"{name} is empty", "Nothing to upload.", "Run make_release.py.")]
    try:
        members = list(lzh.members(data))
    except (ValueError, IndexError, struct.error) as exc:
        return [Finding("error", f"{name} cannot be read: {exc}", "The archive is damaged or not LHA.",
                        "Make it again with make_release.py.")]
    files: dict[str, bytes] = {}
    latest = time.localtime((time.time() if now is None else now) + 86400)[:3]  # a day for time zones
    for m in members:
        try:
            body = lzh.unpack(m.method, m.body, m.size)
        except Exception as exc:  # noqa: BLE001 - any failure is a finding
            add("error", f"{m.name} does not unpack: {exc}", "Every file must come out again.",
                "Make the archive again.")
            continue
        if len(body) != m.size or lzh.crc16(body) != m.crc:
            add("error", f"{m.name} fails its CRC", "The file would come out damaged.", "Make the archive again.")
        files[m.name] = body
        if m.os and m.os != "A":
            add("warning", f"{m.name} has OS '{m.os}' in its header", "Made on another system: the Amiga's LhA "
                "may drop the protection bits.", "Pack with make_release.py.")
        stamp = _stamp(m)
        if stamp[0] < 1990 or stamp[:3] > latest:
            add("error", f"{m.name} is dated {stamp}", "A date before 1990 or in the future means a wrong clock.",
                "Give make_release.py --date, or check the clock.")
        if FORBIDDEN.search("/" + m.name):
            add("error", f"{m.name} must not be in a release", "Keys, certificates and PC leftovers stay home.",
                "Take it out of the file list.")
        if not (m.name == f"{DRAWER}.info" or m.name.startswith(f"{DRAWER}/")):
            add("error", f"{m.name} is outside the {DRAWER} drawer", "Unpacking would spill it into the "
                "target directory.", f"Put it under {DRAWER}/.")
        for old in VERSIONED.findall(m.name):
            if old != version:
                add("error", f"{m.name} carries the file name of release {old}", "A leftover of an earlier release.",
                    "Take it out.")
    for need in NEEDED:
        if need not in files:
            add("error", f"{need} is missing", "The archive is not usable without it.", "Make it again.")
    for member, body in files.items():
        if not body and not member.endswith("/"):
            add("warning", f"{member} is empty", "An empty file is usually a mistake.", "Check the source.")
    versions = {}
    if f"{DRAWER}/ReadMe" in files:
        first = files[f"{DRAWER}/ReadMe"].split(b"\n", 1)[0].decode("latin-1")
        versions["ReadMe"] = first.rsplit(" ", 1)[-1]
    for member in (f"{DRAWER}/amigentd", f"{DRAWER}/amigentd.000", f"{DRAWER}/Amigent.guide"):
        match = re.search(rb"\$VER: \S+ (\d+(?:\.\d+)+)", files.get(member, b""))
        if match:
            versions[member.split("/")[-1]] = match.group(1).decode()
    for where, have in versions.items():
        if have != version:
            add("error", f"{where} says {have}, the release is {version}",
                "Readme and archive must carry the same version.",
                "Build amigentd with the new number, or make the archive again.")
    return found


def check_names(archive: str = ARCHIVE, readme: str = README) -> list[Finding]:
    found = []
    for name in (archive, readme):
        if len(name) > NAME_MAX:
            found.append(Finding("error", f"{name} is longer than {NAME_MAX} characters", "Aminet's limit.",
                                 "Shorten it."))
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            found.append(Finding("error", f"{name} has characters Aminet does not take",
                                 "Letters, digits, dots, '_' and '-' only.", "Rename it."))
    if Path(archive).stem != Path(readme).stem:
        found.append(Finding("error", f"{archive} and {readme} have different base names",
                             "Aminet pairs them by name, case included.", "Name them alike."))
    if not archive.lower().endswith(ARCHIVE_SUFFIXES):
        found.append(Finding("error", f"{archive} is not a type Aminet takes", "Aminet takes .lha, .zip, .adf ...",
                             "Upload the .lha."))
    if VERSIONED.search(archive) or VERSIONED.search(readme):
        found.append(Finding("warning", f"{archive} carries a version in its name",
                             "Aminet wants the version in the readme; a new name leaves the old file there.",
                             f"Upload {ARCHIVE} and {README}."))
    return found


def fetch(url: str, timeout: float = TIMEOUT) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "release-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:  # nosec: fixed site
            return answer.status, answer.read(1 << 20)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def check_published(readme: bytes, version: str = __version__, get=fetch) -> list[Finding]:
    """What Aminet has now under the readme's Type, and whether this one is newer."""
    found: list[Finding] = []
    text = readme.decode("latin-1")
    head, _ = fields(text)
    kind = head.get("Type", "")
    if not kind:
        return found
    base = Path(README).stem
    try:
        status, page = get(f"{SITE}/{kind}/{README}")
    except (OSError, ValueError) as exc:
        return [Finding("warning", f"Aminet could not be read ({exc})", "Without it this check cannot say "
                        "whether the version is newer.", "Run it again, or pass --offline to skip.")]
    if status == 404:
        found.append(Finding("note", f"Aminet has no {kind}/{README} yet", "This would be the first upload there."))
        return found
    if status != 200:
        return [Finding("warning", f"Aminet answered {status} for {kind}/{README}", "Cannot compare versions.",
                        "Run it again later, or pass --offline.")]
    published = page.decode("latin-1")
    pub_head, _ = fields(published)
    have = pub_head.get("Version", "")
    found.append(Finding("note", f"Aminet has {kind}/{ARCHIVE} {have or '(no version)'}",
                         "What the upload replaces."))
    new, old = version_key(version), version_key(have)
    if new is not None and old is not None and new <= old:
        found.append(Finding("error", f"{version} is not newer than {have} on Aminet",
                             "Aminet wants a new version number for every update.",
                             "Raise __version__ and make the release again."))
    news = section(text, "NEW IN THIS VERSION")
    if news and news == section(published, "NEW IN THIS VERSION") and have != version:
        found.append(Finding("error", f"'NEW IN THIS VERSION' is the same as in {have}",
                             "Aminet asks to mark the changes clearly in every update.",
                             "Write what is new in this version into AMINET_BODY in make_release.py."))
    try:
        status, listing = get(f"{SITE}/search?query={base}")
    except (OSError, ValueError):
        return found
    if status == 200:
        others = sorted(set(re.findall(rb'href="/([a-z0-9]+/[a-z0-9]+/' + re.escape(base.encode())
                                       + rb'[^"/]*\.(?:lha|zip|adf|run))"', listing)))
        replaces = head.get("Replaces", "")
        for other in (o.decode() for o in others):
            if other != f"{kind}/{ARCHIVE}" and other not in replaces:
                found.append(Finding("warning", f"Aminet still has {other}",
                                     "An older upload under another name stays unless the readme replaces it.",
                                     f"Add 'Replaces: {other}' to the readme head."))
    return found


def run(dist: Path, version: str = __version__, offline: bool = False, get=fetch,
        changelog: Path | None = ROOT / "CHANGELOG.md") -> list[Finding]:
    found = check_names()
    archive, readme = dist / ARCHIVE, dist / README
    for path in (archive, readme):
        if not path.exists():
            found.append(Finding("error", f"{path} is missing", "Nothing to check.", "Run make_release.py first."))
    if found and any(f.level == "error" and "missing" in f.what for f in found):
        return found
    found += check_readme(readme.read_bytes(), version)
    found += check_archive(archive.read_bytes(), version)
    if changelog and changelog.exists():
        match = re.search(rf"^## {re.escape(version)} \((.*?)\)", changelog.read_text(encoding="utf-8"), re.M)
        if not match:
            found.append(Finding("error", f"CHANGELOG.md has no entry for {version}",
                                 "Every release names its changes.", f"Add '## {version} (date)'."))
        elif not re.fullmatch(r"\d{4}-\d{2}-\d{2}", match.group(1)):
            found.append(Finding("warning", f"CHANGELOG.md says {version} is {match.group(1)}",
                                 "A released version carries its date.", "Put the release date in."))
    if offline:
        found.append(Finding("note", "Aminet not asked (--offline)", "Whether this version is newer stays open."))
    else:
        found += check_published(readme.read_bytes(), version, get)
    return found


def report(found: list[Finding]) -> bool:
    """Print the findings; True when there is no error."""
    order = {"error": 0, "warning": 1, "note": 2}
    for f in sorted(found, key=lambda f: order[f.level]):
        print(f)
    errors = sum(f.level == "error" for f in found)
    warnings = sum(f.level == "warning" for f in found)
    print(f"\n{errors} error(s), {warnings} warning(s): " + ("ready for Aminet" if not errors else "do not upload"))
    return not errors


def upload(dist: Path, ask=input, tty: bool | None = None) -> bool:
    """Send the archive and the readme to Aminet's upload directory, after a typed yes."""
    files = [dist / ARCHIVE, dist / README]
    if not (sys.stdin.isatty() if tty is None else tty):
        print("The upload asks on a terminal; not started.")
        return False
    for path in files:
        print(f"  {path.name}  {path.stat().st_size} bytes  sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}")
    if ask(f"Upload these to {UPLOAD}? Type 'upload' to go on: ").strip() != "upload":
        print("Not uploaded.")
        return False
    for path in files:  # the way it has been done by hand: curl's own anonymous login
        result = subprocess.run(["curl", "-sS", "--connect-timeout", "30", "-T", str(path), UPLOAD])
        if result.returncode:
            print(f"curl said {result.returncode} for {path.name}; Aminet has not got everything.")
            return False
    listing = subprocess.run(["curl", "-sS", "--list-only", "--connect-timeout", "30", UPLOAD],
                             capture_output=True, text=True)
    names = set(listing.stdout.split())
    for path in files:
        state = "there" if path.name in names else "not listed (the directory may hide uploads)"
        print(f"  {path.name}: {state}")
    print("Aminet checks the upload and mails the Uploader: address; it shows on aminet.net/recent once it is in.")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a release for Aminet before the upload.")
    parser.add_argument("dist", nargs="?", default=str(ROOT / "dist"))
    parser.add_argument("--offline", action="store_true", help="do not ask aminet.net")
    parser.add_argument("--timeout", type=float, default=TIMEOUT, help="seconds per aminet.net request")
    parser.add_argument("--upload", action="store_true", help="upload after a passing check (asks first)")
    args = parser.parse_args(argv)
    ok = report(run(Path(args.dist), offline=args.offline, get=lambda url: fetch(url, args.timeout)))
    if args.upload:
        if not ok:
            print("The check found errors; not uploaded.")
            return 1
        return 0 if upload(Path(args.dist)) else 1
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
