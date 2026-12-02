"""A report about a problem: one file the user sees before it is saved, and hands over themselves.

collect() gathers the facts: versions, the connection, the last calls with their
errors and times, the Amiga's system data and, on request, a picture of the
screen. render() turns them into text and hides what the user did not choose
to show: names, addresses and PC paths become placeholders that stay the same
throughout the report (<amiga-1>, <address-2>, <home>), so "the same machine"
can still be followed and the error texts around them stay as they were.
Keys, tokens, passwords and private keys are never in it, whatever is chosen.
Nothing is sent anywhere: save() writes a file and that is all.

Other parts of Amigent add their own facts with add_section(); the flight
recorder (amiga_flight) is meant to put what happened before a freeze there.
"""

from __future__ import annotations

import getpass
import io
import ipaddress
import os
import platform
import re
import socket
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

GROUPS = ("names", "addresses", "paths", "pictures")
SECRET = "<hidden secret>"
# Settings whose value is shown; any other AMIGENT_* variable only says "set".
SHOWN_SETTINGS = {"AMIGENT_HOST", "AMIGENT_TLS", "AMIGENT_REQUIRE_TLS", "AMIGENT_READ_ONLY",
                  "AMIGENT_KEY_STORE", "AMIGENT_AMIGA_DIR", "AMIGENT_FLUSH_VOLUMES",
                  "AMIGENT_VIEWER_PORT", "AMIGENT_FLEET_PORT", "AMIGENT_NO_UPDATE_CHECK"}

# --- the hook for other parts ------------------------------------------------

SECTIONS: dict[str, Callable[[str], object]] = {}


def add_section(title: str, fetch: Callable[[str], object]) -> None:
    """fetch(machine) -> dict, list or text, put into every report under title.

    It runs when a report is made; an exception becomes a line in the report.
    Its text is filtered like everything else."""
    SECTIONS[title] = fetch


# --- collecting --------------------------------------------------------------

def _when(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))


def _settings() -> dict:
    return {k: (v if k in SHOWN_SETTINGS else "set") for k, v in sorted(os.environ.items())
            if k.startswith("AMIGENT_")}


def _versions() -> dict:
    from . import __version__
    from .platform_util import in_wsl
    return {"amigent": __version__, "python": platform.python_version(),
            "system": platform.platform(), "wsl": in_wsl()}


def _try(fetch: Callable[[], object]):
    try:
        return fetch()
    except Exception as e:  # noqa: BLE001 - a report about a problem must survive the problem
        return f"not available: {e}"


def _journal(machine: str) -> list[dict]:
    from . import server
    return server.diary.recent(machine, most=40)


def _calls(entries: list[dict]) -> list[str]:
    lines = []
    for e in entries:
        line = f"{_when(e.get('at', 0))}  {'FAILED ' if e.get('failed') else ''}{e.get('did', '?')}"
        if e.get("error"):
            line += f"\n    error: {e['error']}"
        lines.append(line)
    return lines


def _connection(host: str, link: dict | None) -> dict:
    from . import machines, pack, secret, tls
    entry = _try(lambda: machines.find(host)) or {}
    out = {"machine": (entry.get("name") if isinstance(entry, dict) else "") or host,
           "id": entry.get("id", "") if isinstance(entry, dict) else "",
           "address": _try(lambda: machines.address(host)),
           "earlier_addresses": [a for a in entry.get("seen", []) if a != entry.get("host")] if isinstance(entry, dict) else [],
           "tls_pinned": _try(lambda: tls.pinned(host).exists()),
           "key_kept_in": _try(lambda: secret.where(secret.key_file(host))),
           "packing": _try(lambda: pack.policy_for(host).describe())}
    if link:
        out.update(link)
    return out


@dataclass
class Facts:
    machine: str
    made: float
    sections: dict = field(default_factory=dict)
    picture: bytes | None = None  # PNG
    secrets: set = field(default_factory=set)


def _known_secrets(extra: tuple = ()) -> set[str]:
    """Every key this PC holds, the viewer's tokens and secret-looking settings: never shown."""
    from . import secret
    found = {s for s in extra if s}
    for path in secret.key_files():
        try:
            key = secret._read(path)
        except Exception:  # noqa: BLE001 - a locked store: its key cannot be in the report either
            key = None
        if key:
            found.add(key)
    for k, v in os.environ.items():
        if k.startswith("AMIGENT_") and k not in SHOWN_SETTINGS and v and len(v) >= 6:
            found.add(v)
    return {s for s in found if len(s) >= 4}


def collect(host: str, *, sysinfo: Callable[[], dict] | None = None,
            volumes: Callable[[], list] | None = None, link: dict | None = None,
            picture: Callable[[], bytes] | None = None, secrets: tuple = ()) -> Facts:
    """Everything for a report about host. Each source may fail; the failure goes in instead."""
    from . import machines, serial_log
    machine = _try(lambda: machines.identity(host)) or host or "amiga"
    facts = Facts(machine=str(machine), made=time.time())
    s = facts.sections
    s["Versions"] = _versions()
    s["Settings"] = _settings() or "none"
    s["Connection"] = _connection(host, link)
    calls = _try(lambda: _journal(facts.machine))
    if isinstance(calls, list):
        s["Recent calls"] = _calls(calls) or "none recorded"
        s["Errors"] = _calls([e for e in calls if e.get("failed")]) or "none recorded"
    else:
        s["Recent calls"] = calls
    if sysinfo:
        info = _try(sysinfo)
        if isinstance(info, dict):
            info = {k: v for k, v in info.items() if k not in ("ports", "tasks")} | (
                {"tasks": " ".join(str(info["tasks"]).split())[:2000]} if info.get("tasks") else {})
        s["Amiga"] = info
    if volumes:
        found = _try(volumes)
        s["Volumes"] = ([f"{v.get('name')} {v.get('free', '?')} free of {v.get('capacity', v.get('size', '?'))}"
                         for v in found] if isinstance(found, list) else found)
    serial = _try(lambda: serial_log.tail(host, 20))
    if serial:
        s["Serial line (Pi)"] = serial
    for title, fetch in list(SECTIONS.items()):
        s[title] = _try(lambda: fetch(host))
    if picture:
        shot = _try(picture)
        if isinstance(shot, bytes):
            facts.picture = shot
        else:
            s["Picture"] = shot
    facts.secrets = _known_secrets(secrets)
    return facts


# --- hiding ------------------------------------------------------------------

PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
SECRET_WORDS = re.compile(r"(?i)\b(password|passwd|passphrase|pass phrase|token|secret|api[_-]?key|"
                          r"authorization|bearer|key)\b(\s*[=:]\s*|(?<=bearer)\s+)(?!<)([^\s,;\"'&]{6,})")
URL_TOKEN = re.compile(r"([?&](?:t|token|key|auth)=)[^&\s\"']+")
JWT = re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")
IPV4 = re.compile(r"(?<![\w.-])(?:\d{1,3}\.){3}\d{1,3}(?![\w.-])")  # not 6.1.2.3-generic
IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%\w+)?(?![\w:])")
HOME = re.compile(r"(?i)(?:[A-Z]:\\Users\\|/home/|/Users/)[^\\/\s:\"']+")


def _public(address: str) -> bool:
    """Loopback, 'any' and documentation addresses tell nothing about anybody."""
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return True
    return ip.is_loopback or ip.is_unspecified


def _ipv6(text: str) -> bool:
    # times (10:11:12) and plain numbers look like this too: only real IPv6 or MAC addresses count
    if "::" not in text and text.count(":") < 5 and not re.search(r"[A-Fa-f]", text):
        return False
    if re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", text):
        return True  # a MAC address
    try:
        ipaddress.ip_address(text.split("%")[0])
        return True
    except ValueError:
        return False


GENERIC = re.compile(r"(?i)(amiga[\s_-]*)?(a?\d{3,4}\w{0,2}|cd32|cdtv)?")  # model names say nothing about anybody


class Hider:
    """Replaces what is to be hidden by placeholders that stay the same in one report."""

    def __init__(self, keep: set[str], secrets: set[str]):
        self.keep, self.secrets = keep, secrets
        self.table: dict[str, str] = {}  # value -> placeholder
        self.counts = {g: 0 for g in GROUPS}
        self.found = {g: set() for g in GROUPS}
        self._numbers: dict[str, int] = {}

    def _placeholder(self, kind: str, value: str) -> str:
        if value not in self.table:
            self._numbers[kind] = self._numbers.get(kind, 0) + 1
            self.table[value] = f"<{kind}-{self._numbers[kind]}>"
        return self.table[value]

    def learn_machines(self, amigas: list[dict]) -> None:
        """Saved Amigas first, in their order: the first is <amiga-1> in every report."""
        for entry in amigas:
            names = [entry.get("name", ""), entry.get("id", ""), *entry.get("previous_names", [])]
            label = None
            for name in names:
                if name and len(name) >= 2 and not GENERIC.fullmatch(name):
                    label = label or self._placeholder("amiga", name)
                    self.table.setdefault(name, label)
                    self.found["names"].add(name)
            for address in [entry.get("host", ""), *entry.get("seen", [])]:
                if address and not _public(address):
                    self._placeholder("address", address)
                    self.found["addresses"].add(address)

    def learn_pc(self) -> None:
        for value, label in ((_try(socket.gethostname), "<pc>"), (_try(getpass.getuser), "<user>")):
            if isinstance(value, str) and len(value) >= 3 and value not in ("root", "localhost"):
                self.table.setdefault(value, label)
                self.found["names"].add(value)

    def hide(self, text: str) -> str:
        text = PRIVATE_KEY.sub(SECRET, text)
        for value in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(value, SECRET)
        text = URL_TOKEN.sub(lambda m: m.group(1) + SECRET, text)
        text = JWT.sub(SECRET, text)
        text = SECRET_WORDS.sub(lambda m: m.group(1) + m.group(2) + SECRET, text)
        if "paths" not in self.keep:
            home = str(Path.home())
            if len(home) > 3:
                self.found["paths"].update([home] if home in text else [])
                text = text.replace(home, "<home>")
            text, n = HOME.subn("<home>", text)
            if n:
                self.found["paths"].add("home folder")
        if "addresses" not in self.keep:
            for value in IPV4.findall(text) + [m for m in IPV6.findall(text) if _ipv6(m)]:
                if not _public(value):
                    self._placeholder("address", value)
                    self.found["addresses"].add(value)
        replace = {v: p for v, p in self.table.items()
                   if (p.startswith("<address") and "addresses" not in self.keep)
                   or (not p.startswith("<address") and "names" not in self.keep)}
        for value in sorted(replace, key=len, reverse=True):
            if re.fullmatch(r"[\w.-]+", value):
                text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(value)}(?![A-Za-z0-9])", replace[value], text)
            else:
                text = text.replace(value, replace[value])
        return text


# --- the text ----------------------------------------------------------------

def _lines(value, indent: str = "") -> list[str]:
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            if isinstance(v, (dict, list)) and v:
                out.append(f"{indent}{k}:")
                out += _lines(v, indent + "  ")
            else:
                out.append(f"{indent}{k}: {'' if v is None else v}")
        return out
    if isinstance(value, list):
        out = []
        for v in value:
            if isinstance(v, (dict, list)):
                out += _lines(v, indent + "  ")
            else:
                out += [indent + line for line in str(v).splitlines() or [""]]
        return out
    return [indent + line for line in str(value).splitlines() or [""]]


@dataclass
class Rendered:
    text: str
    picture: bytes | None
    found: dict  # group -> how many different values were found

    @property
    def suffix(self) -> str:
        return ".zip" if self.picture else ".txt"

    def name(self, made: float | None = None) -> str:
        return time.strftime("amigent-report-%Y%m%d-%H%M%S", time.localtime(made or time.time())) + self.suffix

    def data(self) -> bytes:
        if not self.picture:
            return self.text.encode("utf-8")
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("report.txt", self.text)
            z.writestr("screen.png", self.picture)
        return out.getvalue()


def render(facts: Facts, keep: set[str] | frozenset = frozenset()) -> Rendered:
    """The report as text; keep names the groups to show as they are (GROUPS)."""
    from . import roster
    keep = set(keep) & set(GROUPS)
    hider = Hider(keep, facts.secrets)
    amigas = _try(roster.load)
    hider.learn_machines(amigas if isinstance(amigas, list) else [])
    hider.learn_pc()
    shown = [g for g in GROUPS if g in keep] or ["nothing"]
    hidden = [g for g in GROUPS[:3] if g not in keep]
    head = [
        "Amigent problem report",
        f"Made {time.strftime('%Y-%m-%d %H:%M:%S %z', time.localtime(facts.made))} on this PC. Nothing was "
        "sent anywhere; attach this file where you want.",
        "Keys, tokens, passwords and private keys are never included.",
        f"Shown as they are: {', '.join(shown)}."
        + (f" Replaced by placeholders: {', '.join(hidden)}." if hidden else ""),
    ]
    body = []
    for title, value in facts.sections.items():
        body += ["", f"== {title} ==", *_lines(value)]
    if facts.picture and "pictures" in keep:
        body += ["", "== Picture ==", "screen.png, next to this text in the same file"]
    text = hider.hide("\n".join(head + body)) + "\n"
    found = {g: len(hider.found[g]) for g in GROUPS}
    found["pictures"] = 1 if facts.picture else 0
    return Rendered(text, facts.picture if "pictures" in keep else None, found)


def save(rendered: Rendered, target: str | Path | None = None, made: float | None = None) -> Path:
    """Write the report; with no target, into the reports folder on this PC. Nothing else happens."""
    from . import paths
    path = Path(target).expanduser() if target else paths.FOLDER / "reports" / rendered.name(made)
    if path.is_dir():
        path = path / rendered.name(made)
    if rendered.picture and path.suffix.lower() != ".zip":
        path = path.with_suffix(".zip")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(rendered.data())
    return path
