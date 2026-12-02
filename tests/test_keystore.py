"""Keys in the system's own store (#76): stand-ins for keychain, Secret Service and DPAPI."""

import subprocess

import pytest

from amigent import secret


class FakeStore:
    """Plays /usr/bin/security and secret-tool; remembers every command line it saw."""

    def __init__(self, locked=False):
        self.items, self.argv, self.locked = {}, [], locked

    def __call__(self, args, input="", **kw):
        self.argv.append(list(args))
        fail = subprocess.CompletedProcess(args, 1, "", "User interaction is not allowed.")
        if self.locked:
            return fail
        if args[1:] == ["-i"]:  # security -i: commands on stdin
            words = input.split()
            self.items[words[words.index("-a") + 1]] = words[words.index("-w") + 1]
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1] == "find-generic-password":
            account = args[args.index("-a") + 1]
            return subprocess.CompletedProcess(args, 0, self.items[account] + "\n", "") if account in self.items else fail
        if args[1] == "delete-generic-password":
            return subprocess.CompletedProcess(args, 0 if self.items.pop(args[args.index("-a") + 1], None) else 44, "", "")
        if args[1] == "store":
            self.items[args[-1]] = input
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1] == "lookup":
            return subprocess.CompletedProcess(args, 0, self.items.get(args[-1], ""), "")
        if args[1] == "clear":
            self.items.pop(args[-1], None)
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(args)


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(secret, "_run", fake)
    monkeypatch.setattr(secret, "_cache", {})
    monkeypatch.delenv("AMIGENT_KEY", raising=False)
    return fake


@pytest.mark.parametrize("kind", ["keychain", "secret-service"])
def test_a_new_key_goes_into_the_store_and_never_onto_a_command_line(store, private_config, monkeypatch, kind):
    monkeypatch.setenv("AMIGENT_KEY_STORE", kind)
    path = secret.save_key("s3cret-value", "10.0.0.1")
    assert "s3cret-value" not in path.read_text()
    assert path.read_text().startswith(secret.PREFIX + kind + ":")
    assert not any("s3cret-value" in " ".join(a) for a in store.argv)
    secret._cache.clear()
    assert secret.load_key("10.0.0.1") == "s3cret-value"
    assert "the file" in secret.where(path) and "s3cret" not in secret.where(path)


def test_dpapi_keeps_the_blob_in_the_file(store, private_config, monkeypatch):
    monkeypatch.setenv("AMIGENT_KEY_STORE", "dpapi")
    monkeypatch.setattr(secret, "_windows", lambda: True)
    monkeypatch.setattr(secret, "_dpapi", lambda data, protect: data[::-1])  # stands in for the real thing
    path = secret.save_key("abc-key", "10.0.0.2")
    assert "abc-key" not in path.read_text()
    secret._cache.clear()
    assert secret.load_key("10.0.0.2") == "abc-key"


def test_a_dpapi_key_seen_from_wsl_says_where_it_is(store, private_config, monkeypatch):
    private_config.mkdir()
    monkeypatch.setattr(secret, "_windows", lambda: False)  # as WSL or Linux sees it
    (private_config / "key").write_text(secret.PREFIX + "dpapi:AAAA\n")
    with pytest.raises(secret.KeyStoreError, match="Windows Python") as e:
        secret.load_key("10.0.0.3")
    assert "--keys file" in str(e.value) and "AMIGENT_KEY" in str(e.value)


def test_existing_files_move_once_after_the_read_back(store, private_config, monkeypatch):
    secret.save_key("first", "10.0.0.1")  # AMIGENT_KEY_STORE=file from conftest
    secret.save_key("second", "10.0.0.2")
    said = secret.move_to("keychain")
    assert all("now in the macOS login keychain" in line for line in said)
    for path in secret.key_files():
        assert path.read_text().startswith(secret.PREFIX)
    assert secret.preference() == "keychain"
    monkeypatch.delenv("AMIGENT_KEY_STORE")
    secret._cache.clear()
    assert secret.load_key("10.0.0.1") == "first" and secret.load_key("10.0.0.2") == "second"
    assert "already" in secret.move_to("keychain")[0]
    # and back into files: the store items go only after the files are written
    said = secret.move_to("file")
    assert (private_config / "key-10.0.0.2").read_text().strip() == "second"
    assert store.items == {}
    assert secret.preference() == "file"


def test_a_store_that_does_not_read_back_leaves_the_file(store, private_config, monkeypatch):
    secret.save_key("keep-me", "10.0.0.1")
    real = store.__call__

    def forgetful(args, input="", **kw):
        if args[1:] == ["-i"]:
            return subprocess.CompletedProcess(args, 0, "", "")  # says yes, keeps nothing
        return real(args, input, **kw)
    monkeypatch.setattr(secret, "_run", forgetful)
    said = secret.move_to("keychain")
    assert any("stays where it was" in line for line in said)
    assert (private_config / "key-10.0.0.1").read_text().strip() == "keep-me"


def test_a_locked_store_says_what_to_do(store, private_config, monkeypatch):
    monkeypatch.setenv("AMIGENT_KEY_STORE", "keychain")
    secret.save_key("k-1", "10.0.0.1")
    secret._cache.clear()
    store.locked = True
    with pytest.raises(secret.KeyStoreError) as e:
        secret.load_key("10.0.0.1")
    text = str(e.value)
    assert "keychain" in text and "Unlock" in text and "--keys file" in text and "k-1" not in text


def test_save_falls_back_to_the_file_when_the_store_refuses(store, private_config, monkeypatch):
    monkeypatch.setenv("AMIGENT_KEY_STORE", "secret-service")
    store.locked = True
    path = secret.save_key("fallback", "10.0.0.1")
    assert path.read_text().strip() == "fallback"
    assert "--keys store" in secret.last_note


def test_channel_reports_a_locked_store_not_a_dead_network(store, private_config, monkeypatch):
    from amigent.errors import AmigaError
    monkeypatch.setenv("AMIGENT_KEY_STORE", "keychain")
    secret.save_key("k", "10.0.0.1")
    secret._cache.clear()
    store.locked = True
    with pytest.raises(AmigaError, match="keychain"):
        secret.load_key("10.0.0.1")


def test_relocate_treats_a_locked_store_as_no_key(store, private_config, monkeypatch):
    from amigent import machines
    monkeypatch.setenv("AMIGENT_KEY_STORE", "keychain")
    machines.remember("A1200", "10.0.0.5")
    secret.save_key("k", "A1200")
    secret._cache.clear()
    store.locked = True
    monkeypatch.setattr(machines, "scan", lambda: ["10.0.0.9"])
    monkeypatch.setattr(machines, "_proves_key", lambda *a: pytest.fail("no key, no proof"))
    assert machines.relocate("A1200") is None


def test_export_and_import_for_a_second_pc(store, private_config, tmp_path, monkeypatch):
    from amigent import machines
    machines.remember("A1200", "10.0.0.5")
    secret.save_key("the-key", "A1200")
    (private_config / "tls-A1200.pem").write_text("-----BEGIN CERTIFICATE-----\nx\n")
    out = tmp_path / "keys.amigent"
    assert secret.export_keys(out, "correct horse battery") == 2
    blob = out.read_bytes()
    assert b"the-key" not in blob and b"A1200" not in blob
    with pytest.raises(ValueError, match="pass phrase"):
        secret.import_keys(out, "wrong horse battery")
    tampered = bytearray(blob)
    tampered[40] ^= 1
    (tmp_path / "bad").write_bytes(bytes(tampered))
    with pytest.raises(ValueError):
        secret.import_keys(tmp_path / "bad", "correct horse battery")

    other = tmp_path / "other-pc"
    monkeypatch.setattr(secret, "FOLDER", other)
    from amigent import paths
    monkeypatch.setattr(paths, "FOLDER", other)
    said = secret.import_keys(out, "correct horse battery")
    assert any("saved Amiga A1200" in line for line in said)
    assert secret.load_key("A1200") == "the-key"
    assert (other / "tls-A1200.pem").exists()
    assert not any("the-key" in line for line in said)


def test_a_short_pass_phrase_is_refused(private_config, tmp_path):
    with pytest.raises(ValueError, match="at least"):
        secret.export_keys(tmp_path / "x", "short")


def test_seal_round_trip_and_fresh_salt():
    a, b = secret.seal(b"hello world", "pass phrase 1"), secret.seal(b"hello world", "pass phrase 1")
    assert a != b
    assert secret.unseal(a, "pass phrase 1") == b"hello world"
    assert secret.unseal(secret.seal(b"", "pass phrase 1"), "pass phrase 1") == b""


def test_setup_says_where_and_never_prints_a_key(store, private_config, monkeypatch, capsys):
    from amigent import setup
    monkeypatch.setenv("AMIGENT_KEY_STORE", "keychain")
    secret.save_key("never-shown", "10.0.0.1")
    assert setup.keys_command("show", None, None) == 0
    out = capsys.readouterr().out
    assert "keychain" in out and "never-shown" not in out


def test_wsl_and_plain_linux_keep_files(monkeypatch):
    from amigent import platform_util
    monkeypatch.setattr(secret, "_windows", lambda: False)
    monkeypatch.setattr(secret.sys, "platform", "linux")
    monkeypatch.setattr(platform_util, "in_wsl", lambda: True)
    assert secret.available() == "file"
    monkeypatch.setattr(platform_util, "in_wsl", lambda: False)
    monkeypatch.setattr(secret.shutil, "which", lambda name: None)
    assert secret.available() == "file"
    monkeypatch.setattr(secret.shutil, "which", lambda name: "/usr/bin/secret-tool")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1/bus")
    assert secret.available() == "secret-service"
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS")
    assert secret.available() == "file"  # a background process without a session keeps files
