"""Tracking an Amiga down after DHCP moved it; the roll call itself lives in roster.py.

When the address goes silent, the network is asked for the Amiga that holds
our key (finder.py, amigentd 1.8.0): it answers with proof, and the key never
leaves the PC. An older amigentd is found by a sweep for amigentd, and only the
Amiga that proves it is ours gets picked: its pinned certificate must match,
or, without TLS, it must accept our key. A neighbour's Amiga on the same wire is
never mistaken for yours. The new address is remembered; an address nobody knew
yet is filed under the name "Amiga" the first time it is found this way.

The roster names are re-exported here, so machines.find & co. keep working.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import socket
import struct
import threading
import time

from . import finder, net, safety, secret, tls
from .roster import (address, aliases, default, find, forget, list_file, load, name_of,  # noqa: F401
                     pick, remember, rename, save, stems, unique_name, identity, edit,
                     conflicts, found_again, is_id, validate_address, RegistryError)

GREETING_PORT = net.PORT
SEARCH_EVERY = 30.0  # seconds between two sweeps for the same Amiga; a /24 scan is no free lunch
_lock = threading.Lock()
_searched: dict[str, float] = {}
_busy = threading.local()


def move(host: str, new: str) -> dict:
    """The Amiga known as host now lives at new."""
    entry = find(host)
    if not entry:  # pre-name address: keep it as an alias so its key/cert files still match
        entry = remember(unique_name("Amiga", load()), host)
    forget_search(host)
    return edit(entry["id"], address=new, proven=True)


def forget_search(host: str) -> None:
    """Lift the cool-down: the next relocate(host) sweeps at once."""
    with _lock:
        _searched.pop(host, None)


# ---------------------------------------------------------------- searching

def local_networks() -> list[ipaddress.IPv4Network]:
    """The /24 this PC sits in (the one its default route leaves from)."""
    try:
        mine = net.lan_address()
    except OSError:
        return []
    return [ipaddress.ip_network(f"{mine}/24", strict=False)]


def _greets(host: str) -> bool:
    return net.greet(host, GREETING_PORT, 2, connect_timeout=1)[:4] == b"AMGT"


def scan() -> list[str]:
    """Every address on the local /24 where amigentd says AMGT; 64 knocks at a time."""
    hosts = [str(h) for lan in local_networks() for h in lan.hosts()]
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        return [h for h, ok in zip(hosts, pool.map(_greets, hosts)) if ok]


def _proves_certificate(candidate: str, host: str) -> bool:
    """candidate shows host's pinned certificate; tls.wrap is the bouncer, as on every dial."""
    try:
        with socket.create_connection((candidate, GREETING_PORT + 1), 3) as raw:
            with tls.wrap(raw, host) as s:
                s.settimeout(3)
                return s.recv(4) == b"AMGT"
    except OSError:  # ssl.SSLError included, it is an OSError too
        return False


def _proves_key(candidate: str, key: str) -> bool:
    """amigentd swallows this key (command 17, see docs/PROTOCOL.md)."""
    try:
        with socket.create_connection((candidate, GREETING_PORT), 3) as s:
            s.settimeout(3)
            hello = b""
            while len(hello) < 8:
                chunk = s.recv(8 - len(hello))
                if not chunk:
                    return False
                hello += chunk
            if hello[:4] != b"AMGT":
                return False
            if not struct.unpack(">H", hello[6:8])[0] & 1:
                return False  # no key asked for: any Amiga would pass, so this proves nothing
            raw = key.encode()
            s.sendall(struct.pack(">BBHHHH", 17, 0, len(raw), 0, 0, 0) + raw)
            return s.recv(1) == b"\0"
    except OSError:
        return False


def proves_at(host: str, candidate: str) -> str:
    """'' when the Amiga known as host answers at candidate and proves it is that one,
    else why not. The same proof as the sweep: its pinned certificate, else our key."""
    try:
        candidate = validate_address(candidate)
    except RegistryError as e:
        return str(e)
    pinned, key = tls.pinned(host).exists(), secret.load_key(host)
    if not _greets(candidate) and not (pinned and _proves_certificate(candidate, host)):
        return f"no amigentd answers at {candidate}"
    if pinned:
        return "" if _proves_certificate(candidate, host) else \
            f"the Amiga at {candidate} does not show this Amiga's certificate"
    if safety.require_tls():
        return "AMIGENT_REQUIRE_TLS is set and there is no pinned certificate to check against"
    if key:
        return "" if _proves_key(candidate, key) else f"the Amiga at {candidate} does not take this Amiga's key"
    return f"nothing to prove the Amiga at {candidate} is this one (no key, no certificate)"


def asked(host: str, key: str | None, current: str = "") -> str | None:
    """Where the Amiga with this key answers the question of finder.py, if anywhere;
    the proof travels, the key does not. None for no answer (or an older amigentd)."""
    if not key:
        return None
    hits = finder.search({host: key}, extra=[current] if current else None, first=True)
    return hits[0].address if hits else None


def find_all() -> list[dict]:
    """Every saved Amiga with a key, and where it answers on this network now.

    One dict per saved Amiga: id, name, address (as saved) and found (where it
    answered, "" for nowhere), plus what it told: screen size, version, TLS."""
    keys, out = {}, []
    for entry in load():
        try:
            key = secret.load_key(entry["id"])
        except secret.KeyStoreError:
            key = None
        row = {"id": entry["id"], "name": entry.get("name", ""), "address": entry.get("address", ""),
               "found": "", "key": bool(key)}
        out.append(row)
        if key:
            keys[entry["id"]] = key
    hits = finder.search(keys, extra=[r["address"] for r in out if r["address"]]) if keys else []
    for row in out:
        for hit in hits:
            if hit.label == row["id"]:
                row.update(found=hit.address, width=hit.width, height=hit.height, version=hit.version,
                           tls=bool(hit.tls_port), name_on_amiga=hit.name)
                if hit.address == row["address"]:
                    break  # where it was saved wins when one key answers twice
    return out


def relocate(host: str) -> str | None:
    """Find this Amiga on the network; returns and remembers its new address, if any.

    First by asking for its key (amigentd 1.8.0), which proves it without the
    key leaving the PC. Then, for an older amigentd, by a sweep: never under
    AMIGENT_REQUIRE_TLS, where it greets plain ports and without a pin would
    hand our key to whoever answers there."""
    if getattr(_busy, "on", False) or not host:  # no nesting either
        return None
    now = time.monotonic()
    with _lock:
        if now - _searched.get(host, -SEARCH_EVERY) < SEARCH_EVERY:
            return None
        _searched[host] = now
    _busy.on = True
    try:
        current = address(host)
        try:
            key = secret.load_key(host)
        except secret.KeyStoreError:
            key = None  # a locked store: no proof by key, the connect says why
        match = asked(host, key, current)
        if match:
            if match == current:
                return None  # it answers where it was: nothing moved, the line is the trouble
            move(host, match)
            return match
        if safety.require_tls():
            return None
        pinned = tls.pinned(host).exists()
        found = [h for h in scan() if h != current]
        if pinned:
            match = next((h for h in found if _proves_certificate(h, host)), None)
        elif key:
            match = next((h for h in found if _proves_key(h, key)), None)
        else:
            match = None  # no credentials means no proof of machine identity
        if match:
            move(host, match)
        return match
    finally:
        _busy.on = False
