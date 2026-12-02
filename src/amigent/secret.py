"""The handshake secret between PC and amigentd. No key, no party.

amigent-setup rolls one per Amiga, drops it there as S:amigent.key and keeps a
copy on the PC under ~/.config/amigent/key-<id> (also found under the Amiga's
name or an old address, see roster.py). The first one doubles as
~/.config/amigent/key, the fallback for any address without a key of its own.
AMIGENT_KEY trumps everything.

Where the system has a store of its own, the key lives there and the file only
says where to find it (one line, "amigent-store:<kind>:<where>"):

- Windows (a Windows Python): DPAPI for this Windows user. The file holds the
  encrypted blob, which only this user on this PC can open.
- macOS: the login keychain, through /usr/bin/security.
- Linux: the desktop's Secret Service through secret-tool, when it is installed
  and a session bus is there. Otherwise the key stays in the file, readable
  only by the user, as before.
- WSL: the file. A Windows store cannot be reached from inside WSL reliably,
  and WSL keeps its own config folder anyway; a key a Windows Python moved into
  DPAPI is opened by that Windows Python only.

The file names stay as they were, so everything that finds a key by name,
address or ID (roster.py) keeps working; it copies the reference instead of
the key. AMIGENT_KEY_STORE=file (or `amigent-setup --keys file`) keeps keys in
files. The pinned TLS certificates stay files: they are public, and ssl wants
a file to verify against.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from . import roster
from .errors import AmigaError
from .paths import FOLDER, safe  # FOLDER stays patchable here: tests point it at a sandbox

PREFIX = "amigent-store:"
SERVICE = "Amigent"
STORES = ("dpapi", "keychain", "secret-service")
STORE_NAMES = {"dpapi": "the Windows store of this user (DPAPI)", "keychain": "the macOS login keychain",
               "secret-service": "the desktop's Secret Service", "file": "a file readable only by you"}
TIMEOUT = 30  # a keychain may ask the user to unlock it first
SECURITY = "/usr/bin/security"
_run = subprocess.run  # tests replace this; nothing of a key ever goes on a command line
_cache: dict[str, str] = {}  # reference -> key, so a background server asks the store once


class KeyStoreError(AmigaError):
    """The store that holds a key is locked, missing or refused."""


def _way_back(kind: str) -> str:
    return (f"Unlock {STORE_NAMES.get(kind, kind)} and try again, set AMIGENT_KEY for this run, "
            "or run `amigent-setup --keys file` where the store works to put the keys back into files.")


# --- the stores -------------------------------------------------------------

def _dpapi(data: bytes, protect: bool) -> bytes:
    """CryptProtectData/CryptUnprotectData for this Windows user, never with a prompt."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes):
        buf = ctypes.create_string_buffer(raw, len(raw))
        return Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    source, keep = blob(data)
    entropy, keep2 = blob(b"Amigent key")
    out = Blob()
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    call.restype = wintypes.BOOL
    ui_forbidden = 0x1
    if not call(ctypes.byref(source), None, ctypes.byref(entropy), None, None, ui_forbidden, ctypes.byref(out)):
        raise KeyStoreError(f"DPAPI refused (Windows error {ctypes.get_last_error()}).")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))
        del keep, keep2


def _windows() -> bool:
    return os.name == "nt"


def _tool(args: list[str], stdin: str = "") -> str:
    try:
        done = _run(args, input=stdin, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise KeyStoreError(f"{Path(args[0]).name} did not run ({e.__class__.__name__}).") from None
    if done.returncode:
        said = " ".join((done.stderr or "").split())[:200]
        raise KeyStoreError(f"{Path(args[0]).name} said: {said or 'exit ' + str(done.returncode)}")
    return done.stdout


def _secret_tool() -> str:
    return shutil.which("secret-tool") or "secret-tool"


def _plain_token(text: str) -> bool:
    return bool(text) and all(c.isalnum() or c in "-_.=" for c in text)


def _put(kind: str, account: str, key: str) -> str:
    """Store key; the reference that goes into the file."""
    if kind == "dpapi":
        return "dpapi:" + base64.b64encode(_dpapi(key.encode(), True)).decode()
    if kind == "keychain":
        # security -i reads its commands from stdin: the key never shows in a process list.
        if not _plain_token(key) or not _plain_token(account):
            raise KeyStoreError("this key has characters the keychain's command line cannot carry")
        _tool([SECURITY, "-i"], f"add-generic-password -U -s {SERVICE} -a {account} "
                                f"-l {SERVICE}-{account} -w {key}\n")
        return "keychain:" + account
    if kind == "secret-service":
        _tool([_secret_tool(), "store", f"--label={SERVICE} {account}",
               "application", "amigent", "account", account], key)
        return "secret-service:" + account
    raise KeyStoreError(f"unknown key store {kind!r}")


def _get(reference: str) -> str:
    kind, _, where_ = reference.partition(":")
    if kind == "dpapi":
        if not _windows():
            raise KeyStoreError("only the Windows Python of the user who stored it can open it, "
                                "not WSL or another system.")
        try:
            raw = base64.b64decode(where_, validate=True)
        except ValueError:
            raise KeyStoreError("the reference in the key file is damaged.") from None
        return _dpapi(raw, False).decode()
    if kind == "keychain":
        return _tool([SECURITY, "find-generic-password", "-s", SERVICE, "-a", where_, "-w"])
    if kind == "secret-service":
        found = _tool([_secret_tool(), "lookup", "application", "amigent", "account", where_])
        if not found:
            raise KeyStoreError("it has no such key, or it is locked.")
        return found
    raise KeyStoreError(f"unknown key store {kind!r} in a key file")


def _drop(reference: str) -> None:
    kind, _, where_ = reference.partition(":")
    try:
        if kind == "keychain":
            _tool([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", where_])
        elif kind == "secret-service":
            _tool([_secret_tool(), "clear", "application", "amigent", "account", where_])
    except KeyStoreError:
        pass  # already gone or locked: at worst an orphaned item, never a lost key


def _resolve(text: str) -> str:
    reference = text[len(PREFIX):]
    if reference not in _cache:
        try:
            _cache[reference] = _get(reference).strip()
        except KeyStoreError as e:
            kind = reference.partition(":")[0]
            raise KeyStoreError(f"The Amigent key is kept in {STORE_NAMES.get(kind, kind)}, which did not "
                                f"give it: {e} {_way_back(kind)}") from None
    return _cache[reference]


# --- which store ------------------------------------------------------------

def _settings() -> Path:
    return FOLDER / "keystore.json"


def preference() -> str:
    """What the user chose with --keys (file or a store), or ''."""
    try:
        value = json.loads(_settings().read_text(encoding="utf-8")).get("store", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return value if value in (*STORES, "file") else ""


def _remember(kind: str) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    _settings().write_text(json.dumps({"store": kind}) + "\n", encoding="utf-8")


def available() -> str:
    """The system's own store on this PC, or 'file' when there is none to use."""
    from .platform_util import in_wsl

    if _windows():
        return "dpapi"
    if sys.platform == "darwin":
        return "keychain" if os.access(SECURITY, os.X_OK) else "file"
    if in_wsl():
        return "file"
    if shutil.which("secret-tool") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return "secret-service"
    return "file"


def chosen() -> str:
    """Where a new key goes: AMIGENT_KEY_STORE, then the choice saved by --keys, then the system."""
    env = os.environ.get("AMIGENT_KEY_STORE", "").strip().lower()
    if env in (*STORES, "file"):
        return env
    return preference() or available()


def where(path: Path) -> str:
    """Where the key behind this file really is, for amigent-setup's messages. Never the key."""
    try:
        text = path.read_text().strip()
    except OSError:
        return "nowhere (no key)"
    if text.startswith(PREFIX):
        kind = text[len(PREFIX):].partition(":")[0]
        return f"{STORE_NAMES.get(kind, kind)} (the file {path} only points there)"
    return f"{path} ({STORE_NAMES['file']})"


# --- the key files ----------------------------------------------------------

def _own(host: str) -> Path | None:
    """This Amiga's own key file: by name, by any address it ever had, or by what DNS says."""
    for name in roster.aliases(host):
        path = FOLDER / f"key-{safe(name)}"
        if path.exists():
            return path
    return None


def key_file(host: str = "") -> Path:
    """The key for this host: its own, one filed under an old address, or the common key.

    The common key belongs to the first Amiga set up. With several Amigas on
    file it only covers a host that matches none of them.
    """
    own = _own(host) if host else None
    if own:
        return own
    entry = roster.find(str(host))
    return FOLDER / (f"key-{entry['id']}" if entry else "key")


def _read(path: Path | None) -> str | None:
    """The key a file holds or points to; KeyStoreError when its store will not give it."""
    if path is None:
        return None
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    if text.startswith(PREFIX):
        return _resolve(text) or None
    return text or None


def load_key(host: str = "") -> str | None:
    if os.environ.get("AMIGENT_KEY"):
        return os.environ["AMIGENT_KEY"].strip()
    return _read(key_file(host))


def own_key(host: str) -> str | None:
    """The key filed for exactly this host; the common one doesn't count."""
    return _read(_own(host))


def _write(path: Path, text: str) -> None:
    """Replace path in one step: the old content stays until the new one is complete."""
    tmp = path.with_name(path.name + ".tmp")
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as out:
        out.write(text + "\n")
    os.chmod(tmp, 0o600)  # O_CREAT's mode only bites on new files
    os.replace(tmp, path)


def _store(path: Path, key: str, kind: str) -> str:
    """Put key into the store kind for path and read it back; the line for the file."""
    line = PREFIX + _put(kind, path.name, key)
    _cache.pop(line[len(PREFIX):], None)
    if _resolve(line) != key:
        raise KeyStoreError(f"{STORE_NAMES[kind]} gave back another key than it was given")
    return line


last_note = ""  # why the last save fell back to a file, for amigent-setup to say


def _save(path: Path, key: str) -> None:
    global last_note
    kind = chosen()
    if kind in STORES:
        try:
            _write(path, _store(path, key, kind))
            return
        except KeyStoreError as e:
            last_note = (f"{STORE_NAMES[kind]} could not take the key ({e}); it is kept in "
                         f"{path} instead. `amigent-setup --keys store` tries again.")
    _write(path, key)


def save_key(key: str, host: str) -> Path:
    FOLDER.mkdir(parents=True, exist_ok=True)
    path = FOLDER / f"key-{safe(roster.identity(host))}"
    _save(path, key)
    if not (FOLDER / "key").exists():
        _save(FOLDER / "key", key)
    return path


def new_key() -> str:
    return secrets.token_urlsafe(24)


def key_files() -> list[Path]:
    """Every key file in the config folder, the common one included."""
    if not FOLDER.is_dir():
        return []
    return sorted(p for p in FOLDER.iterdir()
                  if p.is_file() and (p.name == "key" or p.name.startswith("key-")) and not p.name.endswith(".tmp"))


def overview() -> list[str]:
    """One line per key file: where its key is. Never the key."""
    return [f"{p.name}: {where(p)}" for p in key_files()] or ["No keys on this PC yet."]


def move_to(kind: str) -> list[str]:
    """Move every key into kind ('file' or a store), each read back before its file changes.

    A plain file is replaced only after the store gave the key back; a store
    item is removed only after the plain file is written. Returns what happened.
    """
    if kind not in (*STORES, "file"):
        raise ValueError(f"unknown key store {kind!r}")
    said, dropped = [], []
    for path in key_files():
        text = path.read_text().strip()
        stored = text.startswith(PREFIX)
        current = text[len(PREFIX):].partition(":")[0] if stored else "file"
        if not text:
            continue
        if current == kind:
            said.append(f"{path.name}: already in {STORE_NAMES.get(kind, kind)}")
            continue
        try:
            key = _resolve(text) if stored else text
            _write(path, key if kind == "file" else _store(path, key, kind))
        except (KeyStoreError, OSError) as e:
            said.append(f"{path.name}: stays where it was: {e}")
            continue
        if stored:
            dropped.append(text[len(PREFIX):])
        said.append(f"{path.name}: now in {STORE_NAMES[kind]}")
    still = set()
    for path in key_files():
        try:
            still.add(path.read_text().strip()[len(PREFIX):])
        except OSError:
            pass
    for reference in dict.fromkeys(dropped):
        if reference not in still:  # a copy under another name may still point there
            _drop(reference)
    _remember(kind)
    return said or ["No keys on this PC yet."]


# --- export for a second PC -------------------------------------------------
#
# The standard library has no authenticated cipher, so the export is built from
# what it has, encrypt-then-MAC:
#   scrypt(pass phrase, 16-byte random salt, n=2**15, r=8, p=1) -> 64 bytes,
#     the first 32 for the cipher, the last 32 for the MAC;
#   keystream = SHAKE-256(cipher key || 16-byte random nonce), as long as the data;
#   ciphertext = data XOR keystream;
#   tag = HMAC-SHA256(MAC key, header || salt || nonce || ciphertext).
# SHAKE-256 with a secret key in front is a pseudorandom function (a sponge has
# no length extension; KMAC is built the same way), so the keystream works as a
# stream cipher; salt and nonce are fresh for every export, so a keystream is
# never used twice. The tag is checked in constant time before anything is
# decrypted. scrypt makes each guess at the pass phrase slow.

EXPORT_HEADER = b"AMIGENT-KEYS 1\n"
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 2**20, "dklen": 64}
MIN_PHRASE = 10


def _derive(phrase: str, salt: bytes) -> tuple[bytes, bytes]:
    raw = hashlib.scrypt(phrase.encode(), salt=salt, **SCRYPT)
    return raw[:32], raw[32:]


def _xor(data: bytes, stream: bytes) -> bytes:
    return (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(len(data), "big")


def seal(data: bytes, phrase: str) -> bytes:
    salt, nonce = os.urandom(16), os.urandom(16)
    cipher_key, mac_key = _derive(phrase, salt)
    body = salt + nonce + _xor(data, hashlib.shake_256(cipher_key + nonce).digest(len(data)))
    tag = hmac.new(mac_key, EXPORT_HEADER + body, hashlib.sha256).digest()
    return EXPORT_HEADER + base64.encodebytes(body + tag)


def unseal(blob: bytes, phrase: str) -> bytes:
    if not blob.startswith(EXPORT_HEADER):
        raise ValueError("This is not an Amigent key export.")
    try:
        raw = base64.decodebytes(blob[len(EXPORT_HEADER):])
    except ValueError:
        raise ValueError("The key export is damaged.") from None
    if len(raw) < 64:
        raise ValueError("The key export is damaged.")
    body, tag = raw[:-32], raw[-32:]
    salt, nonce, data = body[:16], body[16:32], body[32:]
    cipher_key, mac_key = _derive(phrase, salt)
    if not hmac.compare_digest(tag, hmac.new(mac_key, EXPORT_HEADER + body, hashlib.sha256).digest()):
        raise ValueError("Wrong pass phrase, or the file was changed.")
    return _xor(data, hashlib.shake_256(cipher_key + nonce).digest(len(data)))


def export_keys(target: Path, phrase: str) -> int:
    """Every key, the pinned certificates and the saved Amigas, sealed with phrase."""
    if len(phrase) < MIN_PHRASE:
        raise ValueError(f"Take a pass phrase of at least {MIN_PHRASE} characters.")
    keys = {}
    for path in key_files():
        key = _read(path)  # a locked store stops the export: half an export helps nobody
        if key:
            keys[path.name] = key
    pins = {p.name: p.read_text() for p in sorted(FOLDER.glob("tls-*.pem"))} if FOLDER.is_dir() else {}
    data = json.dumps({"keys": keys, "pins": pins, "amigas": roster.load()}).encode()
    blob = seal(data, phrase)
    handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "wb") as out:
        out.write(blob)
    return len(keys)


def import_keys(source: Path, phrase: str) -> list[str]:
    """What export_keys wrote, into this PC's store; nothing that exists here is overwritten."""
    found = json.loads(unseal(source.read_bytes(), phrase))
    said = []
    FOLDER.mkdir(parents=True, exist_ok=True)
    for name, key in found.get("keys", {}).items():
        if (name != "key" and not name.startswith("key-")) or safe(name) != name or name.endswith(".tmp"):
            continue
        path = FOLDER / name
        if path.exists():
            said.append(f"{name}: kept the one already on this PC")
            continue
        _save(path, str(key))
        said.append(f"{name}: {where(path)}")
    for name, pem in found.get("pins", {}).items():
        if not (name.startswith("tls-") and name.endswith(".pem")) or safe(name) != name:
            continue
        path = FOLDER / name
        if not path.exists():
            path.write_text(pem)
            said.append(f"{name}: certificate pinned")
    amigas = roster.load()
    known = {a["id"] for a in amigas} | {a["name"].casefold() for a in amigas}
    added = []
    for entry in found.get("amigas", []):
        if (isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("name"), str)
                and isinstance(entry.get("host"), str) and entry["id"] not in known
                and entry["name"].casefold() not in known):
            entry = {k: v for k, v in entry.items() if k != "default"}
            added.append(entry)
            said.append(f"saved Amiga {entry['name']}")
    if added:
        roster.save(amigas + added)
    return said
