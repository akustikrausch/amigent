from types import SimpleNamespace

import pytest

from amigent import server
from amigent.errors import AmigaError


def test_wait_file_distinguishes_missing_from_disk_error(machine_session, monkeypatch):
    code = 205
    def stat(path):
        raise AmigaError("DOS error", 1, dos_code=code)
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(stat=stat))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    assert server.amiga_wait_file("RAM:test", gone=True, timeout=0) == "RAM:test is absent"
    code = 218
    with pytest.raises(AmigaError, match="DOS error"):
        server.amiga_wait_file("RAM:test", gone=True, timeout=0)


def test_wait_crc_polls_selected_file(machine_session, monkeypatch):
    values = iter([0, 1])
    def checksum(path, size):
        assert path == "RAM:out" and size == 3
        return next(values)
    dates = iter(["a", "b"])
    ctl = SimpleNamespace(stat=lambda path: {"type": "file", "size": 3, "date": next(dates)}, checksum=checksum)
    monkeypatch.setattr(machine_session, "ctl", ctl)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    assert "matches CRC-32 00000001" in server.amiga_wait_file("RAM:out", crc32="00000001")
    with pytest.raises(ValueError):
        server.amiga_wait_file("RAM:out", crc32="invalid")


def test_wait_up_uses_pinned_port_and_requires_a_greeting(machine_session, monkeypatch):
    seen = []
    def greet(host, port, *args, **kwargs):
        seen.append((host, port))
        return b"not an Amigent greeting"
    monkeypatch.setattr(server.tls, "wanted", lambda host: True)
    monkeypatch.setattr(server.tls, "greet", greet)
    monkeypatch.setattr(server.net, "greet", lambda *a, **kw: pytest.fail("used plain port"))
    assert "timed out" in server.amiga_wait_up(timeout=0)
    assert seen == [(machine_session.host, machine_session.screen.port)]


def test_channel_keeps_numeric_dos_error_in_any_language():
    from amigent.channel import AmigaChannel
    from fakeamiga import FakeAmiga
    class Missing(FakeAmiga):
        def _dir(self, path, stat):
            return self.fail("Objekt nicht gefunden [205]")
    fake = Missing()
    channel = AmigaChannel("127.0.0.1", fake.port, timeout=3)
    try:
        with pytest.raises(AmigaError, match="Objekt nicht gefunden") as failure:
            channel.stat("RAM:missing")
        assert failure.value.code == 1 and failure.value.dos_code == 205
    finally:
        channel.close()
        fake.close()


@pytest.mark.parametrize("gone", [False, True])
def test_wait_file_treats_a_file_in_use_as_not_ready(machine_session, monkeypatch, gone):
    def stat(path):
        raise AmigaError("object is in use", 1, dos_code=202)
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(stat=stat))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    assert "timed out" in server.amiga_wait_file("RAM:test", gone=gone, timeout=0.05)


def test_wait_file_with_an_old_daemon_says_which_version_it_needs(machine_session, monkeypatch):
    def stat(path):
        raise AmigaError("object not found", 1)  # no DOS error number
    monkeypatch.setattr(machine_session, "ctl", SimpleNamespace(stat=stat))
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    with pytest.raises(AmigaError, match="1.3.0"):
        server.amiga_wait_file("RAM:test", timeout=0)


def test_wait_file_rereads_an_unchanged_file_only_after_a_while(machine_session, monkeypatch):
    calls = []
    ctl = SimpleNamespace(stat=lambda path: {"type": "file", "size": 3, "date": "x"},
                          checksum=lambda path, size: calls.append(path) or 0)
    monkeypatch.setattr(machine_session, "ctl", ctl)
    monkeypatch.setattr(server, "_with_ctl", lambda fn: fn())
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    server.amiga_wait_file("RAM:out", crc32="00000001", timeout=0.2)
    assert len(calls) == 1


def test_wait_up_says_why_a_plain_closed_amiga_is_no_use(machine_session, monkeypatch):
    hello = b"AMGT" + b"\x00\x00" + (server.tls.PLAIN_CLOSED).to_bytes(2, "big")
    monkeypatch.setattr(server.tls, "wanted", lambda host: False)
    monkeypatch.setattr(server.net, "greet", lambda *a, **kw: hello)
    with pytest.raises(AmigaError):
        server.amiga_wait_up(timeout=0)
