"""Finding your Amigas on the network without giving anything away (amigentd 1.8.0).

The PC sends one small UDP question per key it holds, to the broadcast
addresses and, if nobody answers, to every address of its /24: "AMGT?", a
version byte, 16 random bytes, and the first 16 bytes of their HMAC-SHA-256
under the key. amigentd answers only when that HMAC is right, so a stranger's
PC learns nothing, not even that an Amiga is there, and the key never travels.
The answer repeats the 16 bytes and carries its own HMAC: proof that it comes
from the Amiga with that key, and that it is fresh. See docs/PROTOCOL.md "find".

    answer: "AMGT!" 1, nonce[16], u16 port, u16 TLS port (0: none), u8 protocol,
            u8 flags (1: TLS only), u16 width, u16 height, u8 n, name[n],
            u8 n, version[n], HMAC[16] of all before it
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import select
import socket
import struct
import time
from dataclasses import dataclass

from . import net

ASK = b"AMGT?\x01"
ANSWER = b"AMGT!\x01"
TAG = 16
BROADCAST_WAIT = 0.8  # s to wait for answers to the broadcast before knocking on every address
WAIT = 2.0  # s in all; a plipbox Amiga answers well within it


@dataclass(frozen=True)
class Found:
    label: str  # whose key it took: what search() was given
    address: str
    port: int
    tls_port: int
    protocol: int
    tls_only: bool
    width: int
    height: int
    name: str
    version: str


def _mac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()[:TAG]


def question(key: bytes, nonce: bytes) -> bytes:
    head = ASK + nonce
    return head + _mac(key, head)


def answer(key: bytes, nonce: bytes, port: int = net.PORT, tls_port: int = 0, protocol: int = 7,
           tls_only: bool = False, width: int = 640, height: int = 256, name: str = "",
           version: str = "1.8.0") -> bytes:
    """What amigentd sends back; for tests and for anyone writing another daemon."""
    raw_name, raw_version = name.encode("latin-1")[:32], version.encode("latin-1")[:32]
    body = (ANSWER + nonce + struct.pack(">HHBBHH", port, tls_port, protocol, int(tls_only), width, height)
            + bytes([len(raw_name)]) + raw_name + bytes([len(raw_version)]) + raw_version)
    return body + _mac(key, body)


def read_answer(data: bytes, key: bytes, nonce: bytes) -> dict | None:
    """The answer's fields if it is one, to this question, under this key; else None."""
    if len(data) < 6 + 16 + 10 + 2 + TAG or data[:6] != ANSWER or data[6:22] != nonce:
        return None
    body, tag = data[:-TAG], data[-TAG:]
    if not hmac.compare_digest(_mac(key, body), tag):
        return None
    port, tls_port, protocol, flags, width, height = struct.unpack(">HHBBHH", body[22:32])
    at = 32
    n = body[at]
    name = body[at + 1:at + 1 + n].decode("latin-1")
    at += 1 + n
    if at >= len(body):
        return None
    n = body[at]
    version = body[at + 1:at + 1 + n].decode("latin-1")
    if at + 1 + n != len(body):
        return None
    return {"port": port, "tls_port": tls_port, "protocol": protocol, "tls_only": bool(flags & 1),
            "width": width, "height": height, "name": name, "version": version}


def networks() -> list[ipaddress.IPv4Network]:
    """The /24 networks this PC sits in: the default route's, and those of its other addresses."""
    found = []
    try:
        found.append(net.lan_address())
    except OSError:
        pass
    try:
        found += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    nets = []
    for a in found:
        ip = ipaddress.ip_address(a)
        if ip.is_loopback or ip.is_link_local:
            continue
        lan = ipaddress.ip_network(f"{a}/24", strict=False)
        if lan not in nets:
            nets.append(lan)
    return nets


def search(keys: dict[str, str | bytes], port: int = net.PORT, wait: float = WAIT,
           sweep: bool = True, extra: list[str] | None = None, first: bool = False) -> list[Found]:
    """Ask the network for the Amigas that hold these keys (label -> key).

    Broadcast first; if that brings nothing within BROADCAST_WAIT (Wi-Fi access
    points and WSL tend to drop broadcasts), every address of the local /24s
    once. extra: addresses to ask as well, such as where an Amiga was last.
    One Found per answer that proves itself; a label may turn up more than once
    when one key sits on two Amigas. first: return with the first one."""
    asks = {}
    for label, key in keys.items():
        if not key:
            continue
        raw = key.encode() if isinstance(key, str) else key
        nonce = os.urandom(16)
        asks[nonce] = (label, raw, question(raw, nonce))
    if not asks:
        return []
    found: dict[tuple, Found] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.setblocking(False)
        lans = networks()
        first = ["255.255.255.255"] + [str(lan.broadcast_address) for lan in lans] + list(extra or [])
        _send(s, asks, first, port)
        start = time.monotonic()
        swept = not sweep
        while True:
            left = wait - (time.monotonic() - start)
            if not swept and time.monotonic() - start >= BROADCAST_WAIT:
                swept = True
                if not found:
                    _send(s, asks, [str(h) for lan in lans for h in lan.hosts()], port)
                    start = time.monotonic() - BROADCAST_WAIT  # the sweep gets its own full wait
                    left = wait - BROADCAST_WAIT
            if left <= 0:
                break
            ready, _, _ = select.select([s], [], [], min(left, 0.1))
            if not ready:
                continue
            try:
                data, (address, _) = s.recvfrom(512)
            except OSError:
                continue
            nonce = data[6:22]
            if nonce not in asks:
                continue
            label, raw, _ = asks[nonce]
            info = read_answer(data, raw, nonce)
            if info:
                found[(label, address)] = Found(label, address, **info)
                if first:
                    break
    return list(found.values())


def _send(s: socket.socket, asks: dict, addresses: list[str], port: int) -> None:
    for address in addresses:
        for _, _, packet in asks.values():
            for _ in range(3):  # a full send buffer on a sweep: give it a moment
                try:
                    s.sendto(packet, (address, port))
                    break
                except BlockingIOError:
                    select.select([], [s], [], 0.05)
                except OSError:
                    break  # unreachable, not allowed to broadcast: the others may still work
